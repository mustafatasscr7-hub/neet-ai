// Tests for admin-ncert-content.html's Formula keyboard (fk*) -- the required-character list
// (arrows, bond-dash, parens/R, Greek letters) and the Figure-line button's cursor-insertion
// behavior (fkInsertFigureLine). Extracted straight out of the real HTML via Node's vm module,
// same pattern as test-ncert-content-local-edit.js -- no copy-pasted duplicate of the logic to
// drift out of sync with the real file. Synthetic strings only throughout, never real NCERT text.
//
// Run with: node test-ncert-formula-keyboard.js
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

const fkSource = extract(
  '  // ---------------- Formula keyboard ----------------',
  '  // ---------------- Editable section rows (preview + loaded chapter) ----------------',
);

// A minimal fake <textarea>/<input> -- just enough of the real element API (value,
// selectionStart/End, setSelectionRange, setRangeText, focus, dispatchEvent) for
// fkInsertAtCaret's fallback path (document.execCommand is left undefined below, so the real
// file's own `document.execCommand && ...` check short-circuits straight to this fallback --
// exactly what a non-browser test environment should exercise).
function makeField(value, selectionStart, selectionEnd) {
  return {
    value, selectionStart, selectionEnd,
    focus() {},
    setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; },
    setRangeText(text, start, end, mode) {
      this.value = this.value.slice(0, start) + text + this.value.slice(end);
      if (mode === 'end') { this.selectionStart = this.selectionEnd = start + text.length; }
    },
    dispatchEvent() {},
  };
}

// A minimal fake panel/button pair for fkOpenPanel/fkTogglePanel -- just enough of
// classList.add/contains and setAttribute to observe whether the panel ends up open.
function makePanel() {
  let open = false;
  return {
    classList: {
      contains(c) { return c === 'fk-open' && open; },
      add(c) { if (c === 'fk-open') open = true; },
      toggle(c, force) { if (c === 'fk-open') open = (force !== undefined ? force : !open); },
    },
    setAttribute() {},
    get _open() { return open; },
  };
}
function makeBtn() {
  let expanded = null;
  return { setAttribute(name, v) { if (name === 'aria-expanded') expanded = v; }, get _expanded() { return expanded; } };
}

function makeFkModule() {
  const registry = {};
  const fakeDocument = { execCommand: undefined, getElementById: (id) => registry[id] || null };
  let storedOpen = null;
  const fakeLocalStorage = {
    getItem: () => storedOpen,
    setItem: (k, v) => { storedOpen = v; },
  };
  class FakeEvent { constructor(type, opts) { this.type = type; Object.assign(this, opts); } }
  // escapeHtml is defined elsewhere in the real page (outside the extracted fk block) -- a plain
  // pass-through is enough here since these tests aren't exercising HTML-escaping itself.
  const fakeEscapeHtml = (s) => (s == null ? '' : String(s));
  const sandbox = { console, document: fakeDocument, localStorage: fakeLocalStorage, Event: FakeEvent, setTimeout, clearTimeout, escapeHtml: fakeEscapeHtml };
  vm.createContext(sandbox);
  const formulaFormatSource = fs.readFileSync(path.join(__dirname, 'formula-format.js'), 'utf8');
  vm.runInContext(formulaFormatSource, sandbox, { filename: 'formula-format.js' });
  const wrapped = `(function() {\n${fkSource}\nreturn { FK_ARROWS, FK_SYMBOLS, FK_SUB_DIGIT_MAP, FK_SUP_DIGIT_MAP, ` +
    `fkFormatFormulaText, fkFormatSelection, fkPaste, fkUndoLast, fkSetAutoFormatPaste, fkAutoFormatPasteEnabled, fkInsert, fkInsertFigureLine, fkOpenPanel, fkTogglePanel, FK_FIGURE_LINE_LABEL }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted formula-keyboard block)' });
  return {
    ...mod,
    registerField(id, value, selStart, selEnd) { return (registry[id] = makeField(value, selStart, selEnd)); },
    registerPanel(targetId) { return (registry[`fk-panel-${targetId}`] = makePanel()); },
    registerBtn(targetId) { return (registry[`fk-btn-${targetId}`] = makeBtn()); },
    registerHint(targetId) { return (registry[`fk-hint-${targetId}`] = { textContent: '', innerHTML: '', _fkTimer: null }); },
  };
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

console.log('Formula keyboard required characters');
{
  const fk = makeFkModule();
  test('arrows include the double-headed and dual-half-arrow equilibrium forms', () => {
    for (const ch of ['→', '←', '↔', '⇌', '⇄']) assert(fk.FK_ARROWS.includes(ch), `missing ${ch}`);
  });
  test('symbols include both the minus sign and the bond-line en dash as distinct entries', () => {
    assert(fk.FK_SYMBOLS.includes('−'), 'missing minus sign U+2212');
    assert(fk.FK_SYMBOLS.includes('–'), 'missing en dash U+2013');
    assert.notStrictEqual(fk.FK_SYMBOLS.indexOf('−'), fk.FK_SYMBOLS.indexOf('–'), 'the two dashes must be distinct entries');
  });
  test('symbols include parentheses and the R group placeholder', () => {
    for (const ch of ['(', ')', 'R']) assert(fk.FK_SYMBOLS.includes(ch), `missing ${ch}`);
  });
  test('symbols include Delta plus the sigma/delta Greek letters alongside the existing ones', () => {
    for (const ch of ['Δ', 'α', 'β', 'γ', 'δ', 'σ', 'μ', 'π']) assert(fk.FK_SYMBOLS.includes(ch), `missing ${ch}`);
  });
  test('superscript/subscript digit maps still cover 0-9 and the charge signs', () => {
    for (const d of '0123456789+-') {
      assert(fk.FK_SUB_DIGIT_MAP[d], `sub map missing ${d}`);
      assert(fk.FK_SUP_DIGIT_MAP[d], `sup map missing ${d}`);
    }
  });
  test('a compound charge (digit+sign) still formats to a single superscript token', () => {
    assert.strictEqual(fk.fkFormatFormulaText('SO4 2-'), 'SO₄²⁻');
  });
}

console.log('fkInsert / fkInsertFigureLine -- cursor insertion');
{
  test('fkInsert places text at the caret, not at the end of the field', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'AB', 1, 1); // caret between A and B
    fk.fkInsert('q', '⇌');
    assert.strictEqual(el.value, 'A⇌B');
    assert.strictEqual(el.selectionStart, 2);
    assert.strictEqual(el.selectionEnd, 2);
  });

  test('fkInsert replaces an active selection instead of inserting beside it', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'A2+B', 1, 2); // "2" selected
    fk.fkInsert('q', '⁺');
    assert.strictEqual(el.value, 'A⁺+B');
  });

  test('figure line on an empty field inserts the label with no leading blank line', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    fk.registerPanel('q'); fk.registerBtn('q');
    fk.fkInsertFigureLine('q');
    assert.strictEqual(el.value, fk.FK_FIGURE_LINE_LABEL);
    assert.strictEqual(el.value, '(A) ');
    assert.strictEqual(el.selectionStart, el.value.length);
  });

  test('figure line mid-text (not already at a line start) starts a new line first', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'Some existing text', 18, 18); // caret at the very end
    fk.registerPanel('q'); fk.registerBtn('q');
    fk.fkInsertFigureLine('q');
    assert.strictEqual(el.value, 'Some existing text\n(A) ');
    assert.strictEqual(el.selectionStart, el.value.length, 'caret should land right after the label, ready to type over');
  });

  test('figure line right after an existing newline does not add a second blank line', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'Line one\n', 9, 9); // caret right after the \n
    fk.registerPanel('q'); fk.registerBtn('q');
    fk.fkInsertFigureLine('q');
    assert.strictEqual(el.value, 'Line one\n(A) ');
  });

  test('figure line inserted mid-document keeps the rest of the text intact and in order', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'Before.\nAfter.', 7, 7); // right after "Before."
    fk.registerPanel('q'); fk.registerBtn('q');
    fk.fkInsertFigureLine('q');
    assert.strictEqual(el.value, 'Before.\n(A) \nAfter.');
  });

  test('figure line forces the Formula keyboard panel open', () => {
    const fk = makeFkModule();
    fk.registerField('q', '', 0, 0);
    const panel = fk.registerPanel('q');
    const btn = fk.registerBtn('q');
    assert.strictEqual(panel._open, false);
    fk.fkInsertFigureLine('q');
    assert.strictEqual(panel._open, true);
    assert.strictEqual(btn._expanded, 'true');
  });

  test('figure line never closes an already-open panel', () => {
    const fk = makeFkModule();
    fk.registerField('q', '', 0, 0);
    const panel = fk.registerPanel('q');
    fk.registerBtn('q');
    fk.fkOpenPanel('q');
    assert.strictEqual(panel._open, true);
    fk.fkInsertFigureLine('q'); // must stay open, never toggle closed
    assert.strictEqual(panel._open, true);
  });
}

console.log('fkFormatSelection -- selection-or-whole-box, toast and Undo');
{
  test('formats only the selection when one exists', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'see H2O and CO2 here', 4, 7); // "H2O" selected
    fk.registerHint('q');
    fk.fkFormatSelection('q');
    assert.strictEqual(el.value, 'see H₂O and CO2 here', 'only the selected H2O changes, CO2 stays ASCII');
  });

  test('formats the whole box when nothing is selected', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'see H2O and CO2 here', 5, 5); // caret only, no selection
    fk.registerHint('q');
    fk.fkFormatSelection('q');
    assert.strictEqual(el.value, 'see H₂O and CO₂ here');
  });

  test('shows "Nothing to format." when no rule matches', () => {
    const fk = makeFkModule();
    fk.registerField('q', 'plain prose, nothing chemical', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkFormatSelection('q');
    assert.strictEqual(hint.textContent, 'Nothing to format.');
  });

  test('shows a "Formatted N item(s)." toast with an Undo link on a real change', () => {
    const fk = makeFkModule();
    fk.registerField('q', 'see H2O and CO2 here', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkFormatSelection('q');
    assert(/Formatted 2 items\./.test(hint.innerHTML), `expected a 2-item toast, got: ${hint.innerHTML}`);
    assert(/fkUndoLast/.test(hint.innerHTML), 'toast should offer an Undo link');
  });

  test('Undo restores the exact previous value and selection', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'see H2O and CO2 here', 0, 0);
    fk.registerHint('q');
    fk.fkFormatSelection('q');
    assert.notStrictEqual(el.value, 'see H2O and CO2 here');
    fk.fkUndoLast();
    assert.strictEqual(el.value, 'see H2O and CO2 here');
  });
}

console.log('fkPaste -- cleanup always, smart formatting only when opted in');
{
  function fakePasteEvent(text) {
    let prevented = false;
    return { clipboardData: { getData: () => text }, preventDefault: () => { prevented = true; }, get _prevented() { return prevented; } };
  }

  test('paste cleanup strips invisible marks and collapses odd whitespace', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    fk.fkPaste('q', fakePasteEvent('wo​rd   here'));
    assert.strictEqual(el.value, 'word here');
  });

  test('auto-format-on-paste is off by default -- a pasted formula stays ASCII', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    fk.fkPaste('q', fakePasteEvent('H2O'));
    assert.strictEqual(el.value, 'H2O');
  });

  test('enabling the toggle makes a pasted formula auto-format', () => {
    const fk = makeFkModule();
    fk.fkSetAutoFormatPaste(true);
    assert.strictEqual(fk.fkAutoFormatPasteEnabled(), true);
    const el = fk.registerField('q', '', 0, 0);
    fk.fkPaste('q', fakePasteEvent('H2O'));
    assert.strictEqual(el.value, 'H₂O');
  });

  test('the toggle preference is a fresh default (off) for every new module instance', () => {
    const fk = makeFkModule();
    assert.strictEqual(fk.fkAutoFormatPasteEnabled(), false);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
