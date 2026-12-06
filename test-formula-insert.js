// Tests for admin-pdf-review.html's "∑ Formula" button / MathLive modal
// (openFormulaEditor/confirmFormulaInsert) -- inserting a formula must always land at the
// cursor of the exact field whose button was clicked, never a different field or a different
// card, and must leave the field's native 'input' event firing so autosave/dirty-tracking
// (addEventListener('input', scheduleAutoSave) on #blocksContainer) still notices the edit.
// contractor-pdf-review.html carries an exact copy of this same code -- fixed identically, not
// re-tested here to avoid a duplicate suite.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-local-edit.js -- no copy-pasted duplicate of the logic to drift out of
// sync with the real file. A hand-rolled fake DOM (not jsdom) stands in for the handful of
// element methods (focus/setSelectionRange/dispatchEvent/closest/querySelector/getElementById)
// these two functions actually touch.
//
// Run with: node test-formula-insert.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-pdf-review.html'), 'utf8');

function extract(startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block between "${startMarker}" and "${endMarker}" -- did the surrounding markers move?`);
  return html.slice(startIdx, endIdx);
}

const formulaSource = extract(
  '  // ---------------- Formula editor (MathLive) ----------------',
  '  // ---------------- Live math preview ----------------',
);

// ---------------------------------------------------------------------------
// Minimal fake DOM -- just the surface openFormulaEditor/confirmFormulaInsert touch. No jsdom,
// same no-DOM-framework convention the rest of this repo's tests already follow.
// ---------------------------------------------------------------------------

function makeTextarea(id, value, selectionStart, selectionEnd) {
  return {
    id, value,
    selectionStart: selectionStart || 0,
    selectionEnd: selectionEnd != null ? selectionEnd : (selectionStart || 0),
    focused: false,
    dispatchedEvents: [],
    focus() { this.focused = true; },
    setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; },
    dispatchEvent(ev) { this.dispatchedEvents.push(ev); },
  };
}
// A field wrapper + its "∑ Formula" button, mirroring one <div class="q-field"> card field --
// the button's .closest('.q-field').querySelector('textarea') lookup real admin-pdf-review.html
// code performs, done here by hand instead of a real class-selector match.
function makeField(textarea) {
  const field = { querySelector() { return textarea; } };
  const button = { closest() { return field; } };
  return { field, button };
}

function makeModule(elements) {
  const registry = Object.assign({}, elements);
  const sandbox = {
    document: { getElementById(id) { return registry[id] || null; } },
    setTimeout: () => {}, // modal auto-focus isn't under test here
    Event: class { constructor(type, opts) { this.type = type; Object.assign(this, opts); } },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() {\n${formulaSource}\nreturn { openFormulaEditor, closeFormulaEditor, confirmFormulaInsert, getTarget: () => formulaEditorTarget }; })()`;
  return vm.runInContext(wrapped, sandbox, { filename: 'admin-pdf-review.html (extracted formula-editor block)' });
}

// A fresh module + a fresh formulaMathfield/formulaModalOverlay pair, since formulaEditorTarget
// is module-scoped (one shared instance for the whole page, same as the real code).
function setup(extraElements) {
  const mathfield = { value: '' };
  const overlay = { style: { display: 'none' } };
  const mod = makeModule(Object.assign({ formulaMathfield: mathfield, formulaModalOverlay: overlay }, extraElements));
  return { mod, mathfield, overlay };
}

let passed = 0, failed = 0;
function test(name, fn) {
  try {
    fn();
    passed++;
    console.log(`  ok - ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL - ${name}`);
    console.log('    ' + e.message);
  }
}

console.log('openFormulaEditor / confirmFormulaInsert');

test('inserts in the middle of the text at the saved cursor position', () => {
  const ta = makeTextarea('q-text-1', 'Hello World', 5, 5);
  const { field, button } = makeField(ta);
  const { mod, mathfield } = setup();
  mod.openFormulaEditor(button);
  mathfield.value = 'x^2';
  mod.confirmFormulaInsert();
  assert.strictEqual(ta.value, 'Hello$$x^2$$ World');
  assert.strictEqual(ta.selectionStart, 'Hello$$x^2$$'.length);
  assert.strictEqual(ta.selectionEnd, 'Hello$$x^2$$'.length);
  assert.strictEqual(ta.focused, true);
});

test('inserts into an option field, not the question field', () => {
  const qText = makeTextarea('q-text-1', 'the question', 0, 0);
  const optB = makeTextarea('opt-b-1', 'Option B text', 3, 3);
  const { button } = makeField(optB);
  const { mod, mathfield } = setup();
  mod.openFormulaEditor(button);
  mathfield.value = 'y+1';
  mod.confirmFormulaInsert();
  assert.strictEqual(optB.value, 'Opt$$y+1$$ion B text');
  assert.strictEqual(qText.value, 'the question'); // untouched
});

test('replacing a selection removes the selected text instead of just inserting', () => {
  const ta = makeTextarea('opt-c-1', 'Option C text', 0, 'Option C text'.length); // whole thing selected
  const { button } = makeField(ta);
  const { mod, mathfield } = setup();
  mod.openFormulaEditor(button);
  mathfield.value = 'z';
  mod.confirmFormulaInsert();
  assert.strictEqual(ta.value, '$$z$$');
});

test('two cards open: inserting into card 2 never touches card 1\'s field', () => {
  const card1Question = makeTextarea('q-text-1', 'First card question', 2, 2);
  const card2Question = makeTextarea('q-text-2', 'Second card question', 6, 6);
  const card2 = makeField(card2Question);
  const { mod, mathfield } = setup();
  // Card 1's field was focused/selected earlier in the session but its button was never
  // clicked -- only card 2's Formula button is clicked here.
  mod.openFormulaEditor(card2.button);
  mathfield.value = 'CARD2MARK';
  mod.confirmFormulaInsert();
  assert.strictEqual(card1Question.value, 'First card question', 'card 1 must be untouched');
  assert.strictEqual(card2Question.value, 'Second$$CARD2MARK$$ card question');
});

test('a plain field-id string is still accepted (mock-question-add.js compatibility)', () => {
  const ta = makeTextarea('q-text-7', 'manual card text', 0, 0);
  const { mod, mathfield } = setup({ 'q-text-7': ta });
  mod.openFormulaEditor('q-text-7');
  mathfield.value = 'w';
  mod.confirmFormulaInsert();
  assert.strictEqual(ta.value, '$$w$$manual card text');
});

test('a real input event is dispatched so autosave/dirty-tracking notices the edit', () => {
  const ta = makeTextarea('opt-d-1', 'Option D text', 0, 0);
  const { button } = makeField(ta);
  const { mod, mathfield } = setup();
  mod.openFormulaEditor(button);
  mathfield.value = 'w';
  mod.confirmFormulaInsert();
  assert(ta.dispatchedEvents.some(e => e.type === 'input' && e.bubbles === true),
    'expected a bubbling input event, got: ' + JSON.stringify(ta.dispatchedEvents));
});

test('an empty formula is a no-op and leaves the field untouched', () => {
  const ta = makeTextarea('q-text-1', 'Hello World', 5, 5);
  const { button } = makeField(ta);
  const { mod, mathfield } = setup();
  mod.openFormulaEditor(button);
  mathfield.value = '   '; // trims to empty
  mod.confirmFormulaInsert();
  assert.strictEqual(ta.value, 'Hello World');
  assert.strictEqual(ta.dispatchedEvents.length, 0);
});

test('confirming with no editor open is a safe no-op', () => {
  const { mod } = setup();
  assert.doesNotThrow(() => mod.confirmFormulaInsert());
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) process.exit(1);
