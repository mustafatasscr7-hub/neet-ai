// Tests for admin-ncert-content.html's per-section-card dirty tracking (stampOriginals,
// onFieldEdited, saveSectionCard) -- the fix for a newly added section in the upload-preview or
// manual-chapter editor silently losing content typed after it was inserted: a field edit must
// commit into state.sections[i] on every keystroke (not require an explicit "Save" click first)
// and a per-card "Save" must never touch any OTHER section's dirty/"Unsaved" state.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-draft-restore.js -- no copy-pasted duplicate of the logic to drift out of
// sync with the real file.
//
// Run with: node test-ncert-content-card-save.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-ncert-content.html'), 'utf8');
const startMarker = '  function stampOriginals(sections, mode) {';
const endMarker = '  function updateSaveAllButtons(containerId) {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
  'could not locate the section-card block in admin-ncert-content.html -- did the surrounding markers move?');
const cardSource = html.slice(startIdx, endIdx);

function fakeEl() {
  return { style: {}, textContent: '', className: '' };
}

// Builds one fresh sandbox + module instance per test -- window._editState and currentPreview are
// module-level state, so tests must never share one.
function makeModule(initialEls) {
  const els = Object.assign({}, initialEls);
  const calls = { saveDraft: 0, saveManualDraft: 0, refreshPreviewBanner: 0, updateApplyButtonState: 0, flagsBoxes: [] };
  const sandbox = {
    console, Object,
    window: { _editState: {} },
    // onFieldEdited reads this module-level constant (see HEADING_PREFIXES in
    // admin-ncert-content.html, test-ncert-heading-prefix.js) to toggle the live heading tags --
    // not part of this extracted block, so it has to be supplied the same way wordCount/
    // updateLiveWc etc. are below.
    HEADING_PREFIXES: [
      { key: 'box', label: 'Box', prefix: 'Box - ', re: /^\s*box\s*-\s*/i },
      { key: 'solved', label: 'Solved Example', prefix: 'Solved Example - ', re: /^\s*solved\s+example\s*-\s*/i },
    ],
    document: {
      getElementById(id) {
        if (!els[id]) els[id] = fakeEl();
        return els[id];
      },
    },
    wordCount(text) { const t = (text || '').trim(); return t ? t.split(/\s+/).length : 0; },
    updateLiveWc() {},
    updateSaveAllButtons() {},
    jsValidateSectionsLocal(sections) { return sections.some(s => !(s.heading || '').trim()) ? ['empty heading'] : []; },
    saveDraft() { calls.saveDraft++; },
    saveManualDraft() { calls.saveManualDraft++; },
    refreshPreviewBanner() { calls.refreshPreviewBanner++; },
    updateApplyButtonState() { calls.updateApplyButtonState++; },
    renderFlagsBox(id, flags) { calls.flagsBoxes.push({ id, flags }); },
    get currentPreview() { return sandbox._currentPreview; },
    set currentPreview(v) { sandbox._currentPreview = v; },
    _currentPreview: null,
  };
  vm.createContext(sandbox);
  const wrapped = `(function() {\n${cardSource}\nreturn { stampOriginals, onFieldEdited, saveSectionCard, recomputeDirtyTracking: typeof recomputeDirtyTracking !== 'undefined' ? recomputeDirtyTracking : undefined }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted section-card block)' });
  return { mod, sandbox, els, calls };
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

(async () => {
  console.log('stampOriginals');

  await test('a freshly loaded section starts clean (not Unsaved)', () => {
    const { mod } = makeModule();
    const sections = mod.stampOriginals([{ heading: 'H', text: 'T' }], { type: 'preview' });
    assert.strictEqual(sections[0]._dirty, false);
  });

  await test('stamps preview mode too, not just chapter/manual (the original bug: preview never got tracking at all)', () => {
    const { mod } = makeModule();
    const sections = mod.stampOriginals([{ heading: 'H', text: 'T' }], { type: 'preview' });
    assert.strictEqual(sections[0]._origHeading, 'H');
    assert.strictEqual(sections[0]._origText, 'T');
  });

  console.log('onFieldEdited -- edits to a newly added card must commit live, in every mode');

  function openCard(containerId, modeType, sections) {
    const { mod, sandbox, els, calls } = makeModule({
      [`${containerId}-heading-0`]: { value: sections[0].heading },
      [`${containerId}-text-0`]: { value: sections[0].text },
    });
    sandbox.window._editState[containerId] = {
      sections: mod.stampOriginals(sections, { type: modeType }),
      mode: { type: modeType }, openIndex: 0, insertAt: null,
    };
    if (modeType === 'preview') {
      sandbox.currentPreview = { sections: sandbox.window._editState[containerId].sections };
    }
    return { mod, sandbox, els, calls, containerId };
  }

  await test('typing in a newly inserted preview section (no Save click) commits into state.sections immediately', () => {
    const { mod, sandbox, els, containerId } = openCard('previewSections', 'preview', [{ heading: '1.4 New', text: 'typed via insert form' }]);
    els[`${containerId}-text-0`].value = 'typed via insert form, then MORE typed after insert, before any Save click';
    mod.onFieldEdited(containerId, 0);
    const state = sandbox.window._editState[containerId];
    assert.strictEqual(state.sections[0].text, 'typed via insert form, then MORE typed after insert, before any Save click');
    // This is the actual bug: Apply reads currentPreview.sections, not the DOM -- if onFieldEdited
    // didn't sync it, the extra typing above would be silently dropped at Apply time.
    assert.strictEqual(sandbox.currentPreview.sections[0].text, state.sections[0].text,
      'currentPreview must reflect the latest typed content, or Apply would silently drop it');
  });

  await test('editing a field marks the card dirty ("Unsaved")', () => {
    const { mod, sandbox, els, containerId } = openCard('manualSections', 'manual', [{ heading: 'H', text: 'T' }]);
    els[`${containerId}-text-0`].value = 'Edited.';
    mod.onFieldEdited(containerId, 0);
    assert.strictEqual(sandbox.window._editState[containerId].sections[0]._dirty, true);
  });

  await test('editing back to the original value clears the Unsaved marker', () => {
    const { mod, sandbox, els, containerId } = openCard('manualSections', 'manual', [{ heading: 'H', text: 'T' }]);
    els[`${containerId}-text-0`].value = 'Edited.';
    mod.onFieldEdited(containerId, 0);
    assert.strictEqual(sandbox.window._editState[containerId].sections[0]._dirty, true);
    els[`${containerId}-text-0`].value = 'T';
    mod.onFieldEdited(containerId, 0);
    assert.strictEqual(sandbox.window._editState[containerId].sections[0]._dirty, false, 'Unsaved must clear and return correctly, not get stuck');
  });

  console.log('saveSectionCard -- the new per-card Save for preview/manual');

  await test('Save clears the Unsaved marker for that card and shows "Saved."', () => {
    const { mod, sandbox, els, containerId } = openCard('previewSections', 'preview', [{ heading: '1.4 New', text: 'typed' }]);
    els[`${containerId}-text-0`].value = 'typed, now edited';
    mod.onFieldEdited(containerId, 0);
    assert.strictEqual(sandbox.window._editState[containerId].sections[0]._dirty, true);

    mod.saveSectionCard(containerId, 0);

    const state = sandbox.window._editState[containerId];
    assert.strictEqual(state.sections[0]._dirty, false);
    assert.strictEqual(els[`${containerId}-status-0`].textContent, 'Saved.');
    assert.strictEqual(els[`${containerId}-status-0`].className, 'edit-section-status success');
  });

  await test('Save on a blank heading keeps the card Unsaved and shows the error, drops nothing', () => {
    const { mod, sandbox, els, containerId } = openCard('manualSections', 'manual', [{ heading: 'H', text: 'T' }]);
    els[`${containerId}-heading-0`].value = '   ';
    mod.onFieldEdited(containerId, 0);
    assert.strictEqual(sandbox.window._editState[containerId].sections[0]._dirty, true);

    mod.saveSectionCard(containerId, 0);

    const state = sandbox.window._editState[containerId];
    assert.strictEqual(state.sections[0]._dirty, true, 'a failed save must stay Unsaved');
    assert.strictEqual(state.sections[0].heading, '   ', 'nothing must be silently dropped on a failed save');
    assert.strictEqual(els[`${containerId}-status-0`].className, 'edit-section-status error');
  });

  await test('saving the same card twice in a row is a no-op the second time, not a duplicate', () => {
    const { mod, sandbox, containerId } = openCard('previewSections', 'preview', [{ heading: '1.4 New', text: 'typed' }]);
    mod.saveSectionCard(containerId, 0);
    const afterFirst = JSON.stringify(sandbox.window._editState[containerId].sections);
    mod.saveSectionCard(containerId, 0);
    const afterSecond = JSON.stringify(sandbox.window._editState[containerId].sections);
    assert.strictEqual(afterFirst, afterSecond);
    assert.strictEqual(sandbox.window._editState[containerId].sections.length, 1);
  });

  await test('Save on card 1 does not clear card 0\'s Unsaved marker (no wholesale reset)', () => {
    const { mod, sandbox, els, containerId } = makeModule({});
    const m = mod;
    const state0 = m.stampOriginals([{ heading: 'A', text: 'one' }, { heading: 'B', text: 'two' }], { type: 'manual' });
    sandbox.window._editState['manualSections'] = { sections: state0, mode: { type: 'manual' }, openIndex: null, insertAt: null };
    els['manualSections-heading-0'] = { value: 'A' };
    els['manualSections-text-0'] = { value: 'one EDITED' };
    m.onFieldEdited('manualSections', 0);
    els['manualSections-heading-1'] = { value: 'B' };
    els['manualSections-text-1'] = { value: 'two' };

    assert.strictEqual(sandbox.window._editState['manualSections'].sections[0]._dirty, true);

    m.saveSectionCard('manualSections', 1);

    assert.strictEqual(sandbox.window._editState['manualSections'].sections[0]._dirty, true, 'card 0 must still be Unsaved');
    assert.strictEqual(sandbox.window._editState['manualSections'].sections[1]._dirty, false, 'card 1 must now be Saved');
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  if (failed) process.exit(1);
})();
