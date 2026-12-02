// Tests for admin-ncert-content.html's fully client-side preview-mode section editor
// (jsApplySectionEditAction, jsValidateSectionsLocal, runLocalSectionEdit) and the explicit
// "Verify against PDF" action (verifyPreviewAgainstPdf) -- the fix for Save/Delete/Merge/Move/
// Insert on the upload preview showing "This preview has expired or was not found" once the
// server's in-memory preview cache is gone (30-minute TTL, 5-session eviction, or a Railway
// restart/redeploy). Section edits now run entirely in the browser against synthetic text only
// (never real NCERT content) and never touch the network; only the final Apply and the explicit
// "Verify against PDF" action still call the server, and the latter re-sends the PDF's own bytes
// instead of depending on a stored preview_id.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-draft-restore.js -- no copy-pasted duplicate of the logic to drift out of
// sync with the real file.
//
// Run with: node test-ncert-content-local-edit.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-ncert-content.html'), 'utf8');

function extract(startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block between "${startMarker}" and "${endMarker}" -- did the surrounding markers move?`);
  return html.slice(startIdx, endIdx);
}

const wordCountSource = extract('  function wordCount(text) {', '  function renderFlagsBox(elId, flags) {');
const editSource = extract(
  '  // ---------------- Preview-mode section edits: fully client-side ----------------',
  '  async function postSectionEdit(mode, action, index, heading, text) {',
);
const verifySource = extract(
  '  // Explicit "Verify against PDF" for the upload preview',
  '  function renderPreview(data) {',
);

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

// ---------------------------------------------------------------------------
// Part 1: jsApplySectionEditAction / jsValidateSectionsLocal / runLocalSectionEdit -- pure, no
// DOM, no fetch, no module-level state. If any of these ever reached for the network, referencing
// `fetch` here would throw ReferenceError (it is deliberately not provided).
// ---------------------------------------------------------------------------

function makePureModule() {
  const sandbox = { console };
  vm.createContext(sandbox);
  const wrapped = `(function() {\n${wordCountSource}\n${editSource}\nreturn { jsApplySectionEditAction, jsValidateSectionsLocal, runLocalSectionEdit }; })()`;
  return vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted edit block)' });
}

const S = (heading, text) => ({ heading, text });
const THREE_GOOD_SECTIONS = [
  S('1.1 First Topic', 'This is the first synthetic section with plainly enough words in it.'),
  S('1.2 Second Topic', 'This is the second synthetic section with plainly enough words in it.'),
  S('1.3 Third Topic', 'This is the third synthetic section with plainly enough words in it.'),
];

(async () => {
  console.log('jsApplySectionEditAction');
  const mod = makePureModule();

  await test('save updates heading and text at the given index', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'save', 0, '1.1 Edited', 'Brand new synthetic body text.');
    assert.strictEqual(err, null);
    assert.strictEqual(sections[0].heading, '1.1 Edited');
    assert.strictEqual(sections[0].text, 'Brand new synthetic body text.');
    assert.strictEqual(sections.length, 3);
  });

  await test('save rejects a blank heading with a plain string error', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'save', 0, '   ', 'text');
    assert.strictEqual(sections, null);
    assert.strictEqual(typeof err, 'string');
    assert(err.length > 0);
  });

  await test('delete removes exactly the section at the given index', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'delete', 1);
    assert.strictEqual(err, null);
    assert.strictEqual(sections.length, 2);
    assert.strictEqual(sections[0].heading, '1.1 First Topic');
    assert.strictEqual(sections[1].heading, '1.3 Third Topic');
  });

  await test('delete refuses to remove the only remaining section', () => {
    const [sections, err] = mod.jsApplySectionEditAction([S('1.1 Only', 'text')], 'delete', 0);
    assert.strictEqual(sections, null);
    assert(typeof err === 'string' && /only remaining/i.test(err));
  });

  await test('merge_next combines the current section with the next one', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'merge_next', 0);
    assert.strictEqual(err, null);
    assert.strictEqual(sections.length, 2);
    assert(sections[0].text.includes('first synthetic') && sections[0].text.includes('second synthetic'));
  });

  await test('merge_prev on the first section is refused', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'merge_prev', 0);
    assert.strictEqual(sections, null);
    assert.strictEqual(typeof err, 'string');
  });

  await test('move_down swaps the section with the next one', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'move_down', 0);
    assert.strictEqual(err, null);
    assert.strictEqual(sections[0].heading, '1.2 Second Topic');
    assert.strictEqual(sections[1].heading, '1.1 First Topic');
  });

  await test('move_up at the very top is refused', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'move_up', 0);
    assert.strictEqual(sections, null);
    assert.strictEqual(typeof err, 'string');
  });

  await test('insert_above adds a new section before the given index', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'insert_above', 0, '1.0 Inserted', 'Freshly typed synthetic text.');
    assert.strictEqual(err, null);
    assert.strictEqual(sections.length, 4);
    assert.strictEqual(sections[0].heading, '1.0 Inserted');
  });

  await test('insert_below adds a new section after the given index', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'insert_below', 2, '1.4 Inserted Last', 'Freshly typed synthetic text.');
    assert.strictEqual(err, null);
    assert.strictEqual(sections.length, 4);
    assert.strictEqual(sections[3].heading, '1.4 Inserted Last');
  });

  await test('insert with no heading is rejected with a plain string error', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'insert_above', 0, '', 'text');
    assert.strictEqual(sections, null);
    assert.strictEqual(typeof err, 'string');
  });

  await test('an unknown action is rejected with a plain string error', () => {
    const [sections, err] = mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'explode', 0);
    assert.strictEqual(sections, null);
    assert.strictEqual(typeof err, 'string');
  });

  await test('the caller\'s own array is never mutated', () => {
    const before = JSON.stringify(THREE_GOOD_SECTIONS);
    mod.jsApplySectionEditAction(THREE_GOOD_SECTIONS, 'save', 0, '1.1 Changed', 'changed text');
    assert.strictEqual(JSON.stringify(THREE_GOOD_SECTIONS), before);
  });

  console.log('jsValidateSectionsLocal');

  await test('a clean 3-section chapter has no flags', () => {
    assert.strictEqual(mod.jsValidateSectionsLocal(THREE_GOOD_SECTIONS).length, 0);
  });

  await test('too few headings is flagged', () => {
    const flags = mod.jsValidateSectionsLocal([S('1.1 Only', 'enough words right here for this one')]);
    assert(flags.some(f => /only 1 heading/.test(f)), flags);
  });

  await test('an empty section is flagged by heading', () => {
    const sections = [THREE_GOOD_SECTIONS[0], S('1.2 Empty One', '   '), THREE_GOOD_SECTIONS[2]];
    const flags = mod.jsValidateSectionsLocal(sections);
    assert(flags.some(f => f.includes('empty section') && f.includes('1.2 Empty One')), flags);
  });

  await test('a too-short section is flagged', () => {
    const sections = [THREE_GOOD_SECTIONS[0], S('1.2 Too Short', 'two words'), THREE_GOOD_SECTIONS[2]];
    const flags = mod.jsValidateSectionsLocal(sections);
    assert(flags.some(f => f.includes('under 3 words') && f.includes('1.2 Too Short')), flags);
  });

  await test('a duplicate heading is flagged', () => {
    const sections = [THREE_GOOD_SECTIONS[0], THREE_GOOD_SECTIONS[0], THREE_GOOD_SECTIONS[2]];
    const flags = mod.jsValidateSectionsLocal(sections);
    assert(flags.some(f => f.includes('duplicate heading') && f.includes('1.1 First Topic')), flags);
  });

  await test('out-of-order numbered headings are flagged', () => {
    const sections = [
      S('1.3 Third Topic', THREE_GOOD_SECTIONS[2].text),
      S('1.1 First Topic', THREE_GOOD_SECTIONS[0].text),
      S('1.2 Second Topic', THREE_GOOD_SECTIONS[1].text),
    ];
    const flags = mod.jsValidateSectionsLocal(sections);
    assert(flags.some(f => f.startsWith('section order:')), flags);
  });

  await test('fixing all the problems clears every flag', () => {
    assert.strictEqual(mod.jsValidateSectionsLocal(THREE_GOOD_SECTIONS).length, 0);
  });

  await test('an oversized chapter is flagged as too large', () => {
    const big = THREE_GOOD_SECTIONS.map(s => ({ heading: s.heading, text: 'x'.repeat(1000001) }));
    const flags = mod.jsValidateSectionsLocal(big);
    assert(flags.some(f => f.includes('too large to apply directly')), flags);
  });

  console.log('runLocalSectionEdit (no fetch provided -- any network attempt throws ReferenceError)');

  await test('a successful edit returns {sections, flags, words, section_count}, no error', () => {
    const state = { sections: THREE_GOOD_SECTIONS.map(s => ({ ...s })) };
    const result = mod.runLocalSectionEdit(state, 'save', 0, '1.1 Edited', 'New synthetic text right here, plenty of words.');
    assert.strictEqual(result.error, undefined);
    assert.strictEqual(result.sections[0].heading, '1.1 Edited');
    assert.strictEqual(result.section_count, 3);
    assert.strictEqual(typeof result.words, 'number');
    assert(Array.isArray(result.flags));
  });

  await test('a failing edit returns only {error}, a plain string', () => {
    const state = { sections: THREE_GOOD_SECTIONS.map(s => ({ ...s })) };
    const result = mod.runLocalSectionEdit(state, 'delete', 99);
    assert.strictEqual(typeof result.error, 'string');
    assert.strictEqual(result.sections, undefined);
  });

  await test('deleting down to 2 sections surfaces the min-headings flag live', () => {
    const state = { sections: THREE_GOOD_SECTIONS.map(s => ({ ...s })) };
    const result = mod.runLocalSectionEdit(state, 'delete', 0);
    assert.strictEqual(result.error, undefined);
    assert.strictEqual(result.section_count, 2);
    assert(result.flags.some(f => /only 2 heading/.test(f)), result.flags);
  });

  // -------------------------------------------------------------------------
  // Part 2: verifyPreviewAgainstPdf -- the one preview-mode action that DOES call the server, and
  // must re-send the PDF's own bytes (currentPreview.pdfBase64) plus the current sections, rather
  // than depending solely on a preview_id the server may have long since lost.
  // -------------------------------------------------------------------------

  console.log('verifyPreviewAgainstPdf');

  await test('sends the PDF\'s own bytes and current sections, not just a preview_id', async () => {
    let captured = null;
    const { mod } = makeVerifyModule(async (url, opts) => {
      captured = { url, body: JSON.parse(opts.body) };
      return { ok: true, status: 200, json: async () => ({ preview_id: 'stale-id', verify: { status: 'PASS' } }) };
    });
    mod.setCurrentPreview({
      preview_id: 'stale-id', pdfBase64: 'ZmFrZS1wZGYtYnl0ZXM=', // "fake-pdf-bytes", never a real PDF
      class: '11', subject: 'Biology', chapter_title: 'A Synthetic Chapter',
      sections: [{ heading: '1.1 X', text: 'y' }],
    });

    await mod.verifyPreviewAgainstPdf();

    assert(captured, 'fetch was never called');
    assert(captured.url.endsWith('/admin/ncert-content/preview/reverify'));
    assert.strictEqual(captured.body.data, 'ZmFrZS1wZGYtYnl0ZXM=');
    assert.strictEqual(captured.body.preview_id, 'stale-id');
    assert.deepStrictEqual(captured.body.sections, [{ heading: '1.1 X', text: 'y' }]);
    assert.strictEqual(mod.getCurrentPreview().verify.status, 'PASS');
  });

  await test('still works (sends data+sections) even when the preview_id is already known-gone', async () => {
    // Simulates the stub-server contract from the task: "a stub server that returns 404 for every
    // preview id" -- the server-side cache is treated as already gone before this call is even
    // made, so the only thing that can make this succeed is the client's own data/sections.
    let captured = null;
    const { mod } = makeVerifyModule(async (url, opts) => {
      captured = JSON.parse(opts.body);
      // A real server would use captured.data/sections here since no preview exists for this id.
      return { ok: true, status: 200, json: async () => ({ preview_id: '', verify: { status: 'PASS' } }) };
    });
    mod.setCurrentPreview({
      preview_id: 'this-id-is-404-on-the-server', pdfBase64: 'cGRmLWJ5dGVz',
      class: '12', subject: 'Chemistry', chapter_title: 'Another Synthetic Chapter',
      sections: [{ heading: '2.1 Y', text: 'z' }],
    });
    await mod.verifyPreviewAgainstPdf();
    assert.strictEqual(captured.data, 'cGRmLWJ5dGVz');
    assert.strictEqual(captured.sections.length, 1);
  });

  await test('a plain server error is shown and does not throw', async () => {
    const { mod, statusEl } = makeVerifyModule(async () => ({ ok: true, status: 200, json: async () => ({ error: 'This preview has expired or was not found. Upload and preview the PDF again.' }) }));
    mod.setCurrentPreview({ preview_id: '', pdfBase64: '', class: '11', subject: 'Biology', chapter_title: 'X', sections: [] });
    await mod.verifyPreviewAgainstPdf();
    assert.strictEqual(statusEl.textContent, 'This preview has expired or was not found. Upload and preview the PDF again.');
  });
})().then(() => {
  console.log(`\n${passed} passed, ${failed} failed`);
  if (failed) process.exit(1);
});

function makeVerifyModule(fetchImpl) {
  const calls = { logout: 0, refreshPreviewBanner: 0 };
  const statusEl = { textContent: '' };
  const sandbox = {
    console, JSON,
    fetch: fetchImpl,
    API_BASE: 'https://stub.test',
    document: { getElementById(id) { return id === 'previewVerifyStatus' ? statusEl : { textContent: '' }; } },
    authHeaders(extra) { return Object.assign({ 'X-Admin-Key': 'stub-key' }, extra || {}); },
    describeHttpError: async (res) => `HTTP ${res.status}`,
    logout() { calls.logout++; },
    refreshPreviewBanner() { calls.refreshPreviewBanner++; },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { let currentPreview = null;\n${verifySource}\nreturn { verifyPreviewAgainstPdf, getCurrentPreview: () => currentPreview, setCurrentPreview: (v) => { currentPreview = v; } }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted verify block)' });
  return { mod, calls, statusEl };
}

