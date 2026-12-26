// Tests for admin-ncert-content.html's fully client-side preview-mode section editor
// (jsApplySectionEditAction, jsValidateSectionsLocal, runLocalSectionEdit) -- the fix for
// Save/Delete/Merge/Move/Insert on the upload preview showing "This preview has expired or was
// not found" once the server's in-memory preview cache is gone (30-minute TTL, 5-session
// eviction, or a Railway restart/redeploy). Section edits now run entirely in the browser against
// synthetic text only (never real NCERT content) and never touch the network; only the final
// Apply still calls the server.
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

const wordCountSource = extract('  function wordCount(text) {', '  function renderFlagsBox(elId, flags, blocking = true) {');
const editSource = extract(
  '  // ---------------- Preview-mode section edits: fully client-side ----------------',
  '  async function postSectionEdit(mode, action, index, heading, text) {',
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
  const wrapped = `(function() {\n${wordCountSource}\n${editSource}\nreturn { jsApplySectionEditAction, jsValidateSectionsLocal, runLocalSectionEdit, recomputeDirtyTracking }; })()`;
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

  await test('saving a section via the local "save" action twice never duplicates it', () => {
    const state = { sections: THREE_GOOD_SECTIONS.map(s => ({ ...s })) };
    const once = mod.runLocalSectionEdit(state, 'save', 0, '1.1 Edited', 'New synthetic text right here, plenty of words.');
    const twice = mod.runLocalSectionEdit({ sections: once.sections }, 'save', 0, '1.1 Edited', 'New synthetic text right here, plenty of words.');
    assert.strictEqual(once.section_count, 3);
    assert.strictEqual(twice.section_count, 3);
  });

  console.log('recomputeDirtyTracking -- the fix for a bug added/changed elsewhere silently clearing an unrelated section\'s "Unsaved" marker');

  await test('a brand-new section (no _origHeading yet) is dirty by default', () => {
    const tracked = mod.recomputeDirtyTracking([{ heading: '1.4 New', text: 'Just typed.' }]);
    assert.strictEqual(tracked[0]._dirty, true);
  });

  await test('a section with matching heading/text and orig stays clean', () => {
    const tracked = mod.recomputeDirtyTracking([{ heading: 'H', text: 'T', _origHeading: 'H', _origText: 'T' }]);
    assert.strictEqual(tracked[0]._dirty, false);
  });

  await test('a section whose current value differs from its own orig is dirty', () => {
    const tracked = mod.recomputeDirtyTracking([{ heading: 'H2', text: 'T', _origHeading: 'H', _origText: 'T' }]);
    assert.strictEqual(tracked[0]._dirty, true);
  });

  await test('inserting a new section via runLocalSectionEdit leaves a pre-existing dirty section untouched and marks the new one Unsaved', () => {
    const sections = THREE_GOOD_SECTIONS.map(s => ({ ...s, _origHeading: s.heading, _origText: s.text }));
    sections[1] = { ...sections[1], heading: 'Edited but not yet saved', _origHeading: sections[1]._origHeading, _origText: sections[1]._origText };
    const state = { sections };
    const result = mod.runLocalSectionEdit(state, 'insert_below', 2, '1.4 Freshly Added', 'Brand new content just typed in.');
    assert.strictEqual(result.error, undefined);
    assert.strictEqual(result.section_count, 4);
    const stillDirty = result.sections.find(s => s.heading === 'Edited but not yet saved');
    assert(stillDirty, 'the pre-existing edited section must survive the insert');
    assert.strictEqual(stillDirty._dirty, true, 'a structural edit elsewhere must not silently clear an unrelated section\'s dirty flag');
    const fresh = result.sections.find(s => s.heading === '1.4 Freshly Added');
    assert(fresh, 'the newly inserted section must be present');
    assert.strictEqual(fresh._dirty, true, 'a newly added section must start Unsaved, not silently clean');
    const untouched = result.sections.find(s => s.heading === THREE_GOOD_SECTIONS[0].heading);
    assert.strictEqual(untouched._dirty, false, 'a section nobody touched must stay clean');
  });

  await test('moving a dirty section keeps it dirty (tracking travels with its content, not its position)', () => {
    const sections = THREE_GOOD_SECTIONS.map(s => ({ ...s, _origHeading: s.heading, _origText: s.text }));
    sections[0] = { ...sections[0], text: 'Edited text, not yet saved.' };
    const state = { sections };
    const result = mod.runLocalSectionEdit(state, 'move_down', 0);
    assert.strictEqual(result.error, undefined);
    const moved = result.sections.find(s => s.text === 'Edited text, not yet saved.');
    assert(moved, 'the edited section must still be present after the move');
    assert.strictEqual(moved._dirty, true);
  });
})().then(() => {
  console.log(`\n${passed} passed, ${failed} failed`);
  if (failed) process.exit(1);
});

