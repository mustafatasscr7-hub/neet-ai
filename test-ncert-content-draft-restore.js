// Unit tests for admin-ncert-content.html's unsaved-preview draft safety net (saveDraft,
// findLatestDraft, checkForDraftRestore, restoreDraft, discardDraft, clearDraft). Run with:
// node test-ncert-content-draft-restore.js
//
// There's no test framework/build step in this repo (see package.json), so this loads the draft
// functions straight out of the real HTML file (extracted from the same block described below)
// via Node's `vm` module and asserts against them directly -- no copy-pasted duplicate of the
// logic to drift out of sync with the real file. currentPreview is a module-level `let` in the
// real file; it's declared the same way here and reached through accessors, same pattern as
// test-chat-sync-client.js uses for chatSyncUserId etc. document/localStorage/escapeHtml/
// renderPreview/setUploadStatus (everything this block reads but doesn't declare itself) are
// supplied as fake sandbox globals -- synthetic text only, never a real NCERT chapter.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-ncert-content.html'), 'utf8');
const startMarker = '  // ---------------- Unsaved-preview draft safety net ----------------';
const endMarker = '  function authHeaders(extra) {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx, 'could not locate the draft-safety-net block in admin-ncert-content.html -- did the surrounding markers move?');
const draftSource = html.slice(startIdx, endIdx);

const exportNames = [
  'draftKey', 'saveDraft', 'clearDraft', 'findLatestDraft',
  'checkForDraftRestore', 'restoreDraft', 'discardDraft',
];
const accessors = `
  getCurrentPreview: () => currentPreview,
  setCurrentPreview: (v) => { currentPreview = v; },
`;

function makeFakeLocalStorage() {
  const store = new Map();
  return {
    get length() { return store.size; },
    key(i) { return Array.from(store.keys())[i]; },
    getItem(k) { return store.has(k) ? store.get(k) : null; },
    setItem(k, v) { store.set(k, String(v)); },
    removeItem(k) { store.delete(k); },
    _store: store, // test-only escape hatch, not part of the real Storage interface
  };
}

function fakeEl() {
  return { style: {}, innerHTML: '', value: '' };
}

// Builds one fresh sandbox + module instance per test -- currentPreview is module-level state,
// so tests must never share one.
function makeModule() {
  const calls = { renderPreview: [], setUploadStatus: [] };
  const els = { draftRestoreNotice: fakeEl(), uploadClass: fakeEl(), uploadSubject: fakeEl() };
  const sandbox = {
    console, JSON, Date, Array, Map,
    localStorage: makeFakeLocalStorage(),
    document: { getElementById(id) { return els[id] || fakeEl(); } },
    escapeHtml(s) { return s == null ? '' : String(s); },
    renderPreview(data) { calls.renderPreview.push(data); },
    setUploadStatus(text, cls) { calls.setUploadStatus.push({ text, cls }); },
    // Not the subject of this file (see test-ncert-content-local-edit.js for its own real,
    // extracted copy) -- faked here the same way escapeHtml/renderPreview are, so restoreDraft's
    // call to it doesn't require a 3-section-minimum fixture just to satisfy validation.
    jsValidateSectionsLocal(sections) { return []; },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { let currentPreview = null;\n${draftSource}\nreturn { ${exportNames.join(', ')},\n${accessors} }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted draft block)' });
  return { mod, calls, els, localStorage: sandbox.localStorage };
}

let passed = 0, failed = 0;
async function test(name, fn) {
  try {
    await fn();
    passed++;
    console.log(`  ok - ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL - ${name}`);
    console.log('    ' + e.message);
  }
}

const SYNTHETIC_SECTIONS = [
  { heading: '1.1 Synthetic Heading One', text: 'Synthetic body text for section one, never real NCERT content.', ordinal: 0, word_count: 10 },
  { heading: '1.2 Synthetic Heading Two', text: 'Synthetic body text for section two, never real NCERT content.', ordinal: 1, word_count: 10 },
];

(async () => {
  console.log('saveDraft');
  await test('no-op with no currentPreview set', async () => {
    const { mod, localStorage } = makeModule();
    mod.saveDraft();
    assert.strictEqual(localStorage._store.size, 0);
  });

  await test('writes exactly one key, keyed by class/subject/chapter', async () => {
    const { mod, localStorage } = makeModule();
    mod.setCurrentPreview({
      class: '11', subject: 'Biology', chapter_title: 'Synthetic Test Chapter',
      preview_id: 'preview-abc', sections: SYNTHETIC_SECTIONS,
    });
    mod.saveDraft();
    assert.strictEqual(localStorage._store.size, 1);
    const key = mod.draftKey('11', 'Biology', 'Synthetic Test Chapter');
    const raw = localStorage.getItem(key);
    assert(raw, 'draft was not saved under the expected key');
    const draft = JSON.parse(raw);
    assert.strictEqual(draft.class, '11');
    assert.strictEqual(draft.subject, 'Biology');
    assert.strictEqual(draft.chapter_title, 'Synthetic Test Chapter');
    assert.strictEqual(draft.preview_id, 'preview-abc');
    assert.strictEqual(JSON.stringify(draft.sections), JSON.stringify(SYNTHETIC_SECTIONS));
    assert(typeof draft.saved_at === 'number' && draft.saved_at > 0);
  });

  await test('never throws when localStorage.setItem throws (quota/unavailable)', async () => {
    const { mod, localStorage } = makeModule();
    localStorage.setItem = () => { throw new Error('quota exceeded'); };
    mod.setCurrentPreview({ class: '11', subject: 'Biology', chapter_title: 'X', sections: SYNTHETIC_SECTIONS });
    assert.doesNotThrow(() => mod.saveDraft());
  });

  console.log('findLatestDraft / clearDraft');
  await test('returns null when nothing is saved', async () => {
    const { mod } = makeModule();
    assert.strictEqual(mod.findLatestDraft(), null);
  });

  await test('returns the most recently saved draft across multiple chapters', async () => {
    const { mod, localStorage } = makeModule();
    localStorage.setItem(mod.draftKey('11', 'Biology', 'Older Chapter'), JSON.stringify({
      class: '11', subject: 'Biology', chapter_title: 'Older Chapter', sections: SYNTHETIC_SECTIONS, saved_at: 100,
    }));
    localStorage.setItem(mod.draftKey('12', 'Physics', 'Newer Chapter'), JSON.stringify({
      class: '12', subject: 'Physics', chapter_title: 'Newer Chapter', sections: SYNTHETIC_SECTIONS, saved_at: 200,
    }));
    const latest = mod.findLatestDraft();
    assert.strictEqual(latest.chapter_title, 'Newer Chapter');
  });

  await test('ignores a draft with no sections (malformed/empty)', async () => {
    const { mod, localStorage } = makeModule();
    localStorage.setItem(mod.draftKey('11', 'Biology', 'Empty'), JSON.stringify({
      class: '11', subject: 'Biology', chapter_title: 'Empty', sections: [], saved_at: 999,
    }));
    assert.strictEqual(mod.findLatestDraft(), null);
  });

  await test('clearDraft removes exactly that chapter\'s key', async () => {
    const { mod, localStorage } = makeModule();
    mod.setCurrentPreview({ class: '11', subject: 'Biology', chapter_title: 'A', sections: SYNTHETIC_SECTIONS });
    mod.saveDraft();
    mod.setCurrentPreview({ class: '12', subject: 'Chemistry', chapter_title: 'B', sections: SYNTHETIC_SECTIONS });
    mod.saveDraft();
    assert.strictEqual(localStorage._store.size, 2);
    mod.clearDraft('11', 'Biology', 'A');
    assert.strictEqual(localStorage._store.size, 1);
    assert(localStorage.getItem(mod.draftKey('12', 'Chemistry', 'B')));
  });

  console.log('checkForDraftRestore');
  await test('shows the notice with the chapter name when a draft exists', async () => {
    const { mod, localStorage, els } = makeModule();
    localStorage.setItem(mod.draftKey('11', 'Biology', 'Synthetic Test Chapter'), JSON.stringify({
      class: '11', subject: 'Biology', chapter_title: 'Synthetic Test Chapter', sections: SYNTHETIC_SECTIONS, saved_at: 1,
    }));
    mod.checkForDraftRestore();
    assert.strictEqual(els.draftRestoreNotice.style.display, 'block');
    assert(els.draftRestoreNotice.innerHTML.includes('Synthetic Test Chapter'));
    assert(els.draftRestoreNotice.innerHTML.includes('Restore'));
    assert(els.draftRestoreNotice.innerHTML.includes('Discard'));
  });

  await test('hides the notice when there is no draft', async () => {
    const { mod, els } = makeModule();
    els.draftRestoreNotice.style.display = 'block'; // pre-dirty, to prove checkForDraftRestore resets it
    mod.checkForDraftRestore();
    assert.strictEqual(els.draftRestoreNotice.style.display, 'none');
  });

  console.log('restoreDraft');
  await test('repopulates currentPreview from the saved draft and renders it', async () => {
    const { mod, localStorage, els, calls } = makeModule();
    localStorage.setItem(mod.draftKey('12', 'Chemistry', 'Synthetic Restore Chapter'), JSON.stringify({
      class: '12', subject: 'Chemistry', chapter_title: 'Synthetic Restore Chapter',
      preview_id: 'preview-xyz', sections: SYNTHETIC_SECTIONS, saved_at: 5,
    }));
    els.draftRestoreNotice.style.display = 'block';

    mod.restoreDraft();

    const restored = mod.getCurrentPreview();
    assert.strictEqual(restored.class, '12');
    assert.strictEqual(restored.subject, 'Chemistry');
    assert.strictEqual(restored.chapter_title, 'Synthetic Restore Chapter');
    assert.strictEqual(restored.preview_id, 'preview-xyz');
    assert.strictEqual(JSON.stringify(restored.sections), JSON.stringify(SYNTHETIC_SECTIONS));
    assert.strictEqual(restored.flags.length, 0);
    assert.strictEqual(restored.exists, null, 'exists must be the unknown tri-state, not false');
    assert.strictEqual(restored.verify, null);
    assert.strictEqual(restored.section_count, SYNTHETIC_SECTIONS.length);

    assert.strictEqual(els.uploadClass.value, '12');
    assert.strictEqual(els.uploadSubject.value, 'Chemistry');
    assert.strictEqual(els.draftRestoreNotice.style.display, 'none');

    assert.strictEqual(calls.renderPreview.length, 1);
    assert.strictEqual(calls.renderPreview[0].chapter_title, 'Synthetic Restore Chapter');
    assert.strictEqual(calls.setUploadStatus.length, 1);
    assert.strictEqual(calls.setUploadStatus[0].cls, 'info');
  });

  await test('is a no-op when there is nothing to restore', async () => {
    const { mod, calls } = makeModule();
    mod.restoreDraft();
    assert.strictEqual(mod.getCurrentPreview(), null);
    assert.strictEqual(calls.renderPreview.length, 0);
  });

  console.log('discardDraft');
  await test('removes the draft and hides the notice without touching currentPreview', async () => {
    const { mod, localStorage, els } = makeModule();
    const key = mod.draftKey('11', 'Biology', 'Synthetic Discard Chapter');
    localStorage.setItem(key, JSON.stringify({
      class: '11', subject: 'Biology', chapter_title: 'Synthetic Discard Chapter', sections: SYNTHETIC_SECTIONS, saved_at: 1,
    }));
    els.draftRestoreNotice.style.display = 'block';

    mod.discardDraft();

    assert.strictEqual(localStorage.getItem(key), null);
    assert.strictEqual(els.draftRestoreNotice.style.display, 'none');
    assert.strictEqual(mod.getCurrentPreview(), null, 'discard never populates currentPreview');
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
