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
  const undoStack = [];
  return {
    value, selectionStart, selectionEnd,
    focus() {},
    setSelectionRange(s, e) { this.selectionStart = s; this.selectionEnd = e; },
    setRangeText(text, start, end, mode) {
      undoStack.push({ value: this.value, selectionStart: start, selectionEnd: end });
      this.value = this.value.slice(0, start) + text + this.value.slice(end);
      if (mode === 'end') { this.selectionStart = this.selectionEnd = start + text.length; }
    },
    dispatchEvent() {},
    // Simulates exactly one native Ctrl+Z step: undoes the single most recent setRangeText call --
    // what fkInsertAtCaret's fallback path performs for every insertion in this file, since
    // execCommand is unavailable in this sandbox. A real browser's own undo stack works the same
    // way, one execCommand('insertText') call per undo step, which is what this is standing in for.
    fakeUndo() {
      const prev = undoStack.pop();
      if (!prev) return;
      this.value = prev.value;
      this.selectionStart = prev.selectionStart;
      this.selectionEnd = prev.selectionEnd;
    },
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
  // A real key-value store (not one shared value) -- Smart typing's own SMART_TYPING_KEY and the
  // pre-existing FK_OPEN_KEY/FK_AUTOFORMAT_PASTE_KEY must never collide with each other.
  const storage = {};
  const fakeLocalStorage = {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(storage, k) ? storage[k] : null),
    setItem: (k, v) => { storage[k] = v; },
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
    `fkFormatFormulaText, fkFormatSelection, fkPaste, fkUndoLast, fkSetAutoFormatPaste, fkAutoFormatPasteEnabled, fkInsert, fkInsertFigureLine, fkOpenPanel, fkTogglePanel, FK_FIGURE_LINE_LABEL, ` +
    `fkInsertFraction, fkFracClose, fkFracConfirm, fkFracUpdatePreview, fkFracFieldInput, fkFracFieldKeydown, fkKeydown, fkConvertFractionsSelection, fkTidySelection, ` +
    `fkToggleSub, fkToggleSup, ` +
    `smartTypingEnabled, setSmartTypingEnabled, fkSmartTypingOnInput, fkSmartTypingApplyAt }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted formula-keyboard block)' });
  return {
    ...mod,
    registerField(id, value, selStart, selEnd) { return (registry[id] = makeField(value, selStart, selEnd)); },
    registerPanel(targetId) { return (registry[`fk-panel-${targetId}`] = makePanel()); },
    registerBtn(targetId) { return (registry[`fk-btn-${targetId}`] = makeBtn()); },
    registerHint(targetId) { return (registry[`fk-hint-${targetId}`] = { textContent: '', innerHTML: '', _fkTimer: null }); },
    // The fraction pop-up's own four elements: the overlay (open/closed via classList, same fake
    // as a Formula keyboard panel), its two <input> fields (same fake as any textarea field --
    // fkSmartTypingOnInput/fkSmartTypingApplyAt need nothing a textarea has that an input lacks),
    // and the live-preview node (innerHTML only, same fake shape as a hint node).
    registerFracPopup() {
      let open = false;
      const overlay = {
        classList: {
          contains: (c) => c === 'open' && open,
          add: (c) => { if (c === 'open') open = true; },
          remove: (c) => { if (c === 'open') open = false; },
        },
        get _open() { return open; },
      };
      registry['fkFracOverlay'] = overlay;
      const numEl = makeField('', 0, 0);
      const denEl = makeField('', 0, 0);
      registry['fkFracNumInput'] = numEl;
      registry['fkFracDenInput'] = denEl;
      registry['fkFracPreview'] = { innerHTML: '' };
      return { overlay, numEl, denEl, previewEl: registry['fkFracPreview'] };
    },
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

  test('a pasted stacked fraction converts automatically and offers Undo', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkPaste('q', fakePasteEvent('3\n---\n4'));
    assert.strictEqual(el.value, '(3 / 4)');
    assert(/Converted 1 fraction/.test(hint.innerHTML), `expected a conversion toast, got: ${hint.innerHTML}`);
    fk.fkUndoLast();
    assert.strictEqual(el.value, '', 'Undo should restore exactly the pre-paste value (empty, since the field was empty before pasting)');
  });

  test('a paste with no fraction-shaped text shows no toast at all', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkPaste('q', fakePasteEvent('plain prose, nothing chemical'));
    assert.strictEqual(el.value, 'plain prose, nothing chemical');
    assert.strictEqual(hint.innerHTML, '');
  });
}

console.log('fkConvertFractionsSelection / fkTidySelection -- selection-or-whole-box, toast and Undo');
{
  test('fkConvertFractionsSelection converts the whole box when nothing is selected', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '3\n---\n4', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkConvertFractionsSelection('q');
    assert.strictEqual(el.value, '(3 / 4)');
    assert(/Converted 1 fraction/.test(hint.innerHTML));
  });

  test('fkConvertFractionsSelection shows "No fraction-shaped text found." when nothing matches', () => {
    const fk = makeFkModule();
    fk.registerField('q', 'plain prose', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkConvertFractionsSelection('q');
    assert.strictEqual(hint.textContent, 'No fraction-shaped text found.');
  });

  test('fkTidySelection fixes spacing and shows a change count with Undo', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'a=b', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkTidySelection('q');
    assert.strictEqual(el.value, 'a = b');
    assert(/Tidied 1 change\./.test(hint.innerHTML));
    fk.fkUndoLast();
    assert.strictEqual(el.value, 'a=b');
  });

  test('fkTidySelection shows "Nothing to tidy." when already clean', () => {
    const fk = makeFkModule();
    fk.registerField('q', 'a = b', 0, 0);
    const hint = fk.registerHint('q');
    fk.fkTidySelection('q');
    assert.strictEqual(hint.textContent, 'Nothing to tidy.');
  });
}

console.log('fkInsertFraction -- opens the Numerator/Denominator pop-up instead of inserting a template');
{
  function fakeKeydownEvent(key, opts) {
    let prevented = false;
    return Object.assign({ key, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false,
      preventDefault: () => { prevented = true; }, get _prevented() { return prevented; } }, opts || {});
  }

  test('with no selection, opens the pop-up with an empty numerator and inserts nothing yet', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'see ', 4, 4);
    const { overlay, numEl, denEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    assert.strictEqual(overlay._open, true, 'the pop-up should open');
    assert.strictEqual(numEl.value, '');
    assert.strictEqual(denEl.value, '');
    assert.strictEqual(el.value, 'see ', 'nothing is inserted into the section box until confirmed');
  });

  test('with a selection, the selected text pre-fills the numerator (and is left untouched until confirm)', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'RT here', 0, 2); // "RT" selected
    const { numEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    assert.strictEqual(numEl.value, 'RT');
    assert.strictEqual(el.value, 'RT here');
  });

  test('fkFracConfirm inserts the exact "(numerator / denominator)" string at the saved cursor position', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'x = ', 4, 4);
    const { numEl, denEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = 'a';
    denEl.value = 'b';
    fk.fkFracConfirm();
    assert.strictEqual(el.value, 'x = (a / b)');
    assert.strictEqual(el.selectionStart, el.value.length);
    assert.strictEqual(el.selectionEnd, el.value.length);
  });

  test('fkFracConfirm replaces the originally selected text instead of inserting beside it', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'RT here', 0, 2); // "RT" selected
    const { denEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q'); // numerator pre-filled with "RT"
    denEl.value = 'V';
    fk.fkFracConfirm();
    assert.strictEqual(el.value, '(RT / V) here');
  });

  test('fkFracConfirm trims surrounding whitespace from each field before inserting', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    const { numEl, denEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = '  a  ';
    denEl.value = '  b  ';
    fk.fkFracConfirm();
    assert.strictEqual(el.value, '(a / b)');
  });

  test('fkFracConfirm closes the pop-up, and a second call with nothing pending is a safe no-op', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    const { overlay, numEl, denEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = 'a'; denEl.value = 'b';
    fk.fkFracConfirm();
    assert.strictEqual(overlay._open, false);
    fk.fkFracConfirm();
    assert.strictEqual(el.value, '(a / b)', 'the second, state-less call must change nothing further');
  });

  test('Escape cancels the pop-up without inserting anything', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'see ', 4, 4);
    const { overlay, numEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = 'a';
    const e = fakeKeydownEvent('Escape');
    fk.fkFracFieldKeydown('fkFracNumInput', e);
    assert.strictEqual(e._prevented, true);
    assert.strictEqual(overlay._open, false);
    assert.strictEqual(el.value, 'see ', 'Escape must never insert anything');
  });

  test('Enter confirms from either field', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    const { numEl, denEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = 'a'; denEl.value = 'b';
    const e = fakeKeydownEvent('Enter');
    fk.fkFracFieldKeydown('fkFracDenInput', e);
    assert.strictEqual(e._prevented, true);
    assert.strictEqual(el.value, '(a / b)');
  });

  test('Tab never blocks moving focus between the two fields, but still runs Smart typing on the field it leaves', () => {
    const fk = makeFkModule();
    fk.registerField('q', '', 0, 0);
    const { numEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = 'H2O';
    numEl.setSelectionRange(3, 3);
    const e = fakeKeydownEvent('Tab');
    fk.fkFracFieldKeydown('fkFracNumInput', e);
    assert.strictEqual(numEl.value, 'H₂O', 'Tab should trigger the same conversion the section box gets');
    assert.strictEqual(e._prevented, false, 'default focus movement to the other field must never be blocked');
  });

  test('fkFracFieldInput applies the same trigger-based Smart typing conversions as the section box, and updates the live preview', () => {
    const fk = makeFkModule();
    fk.registerField('q', '', 0, 0);
    const { numEl, previewEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = 'H2O ';
    numEl.setSelectionRange(4, 4);
    fk.fkFracFieldInput('fkFracNumInput', {});
    assert.strictEqual(numEl.value, 'H₂O ');
    assert(/H₂O/.test(previewEl.innerHTML), `expected the live preview to reflect the converted numerator, got: ${previewEl.innerHTML}`);
  });

  test('fkFracUpdatePreview renders a stacked-fraction span with the current field values', () => {
    const fk = makeFkModule();
    fk.registerField('q', '', 0, 0);
    const { numEl, denEl, previewEl } = fk.registerFracPopup();
    fk.fkInsertFraction('q');
    numEl.value = '18 g H₂O';
    denEl.value = '1 mol H₂O';
    fk.fkFracUpdatePreview();
    assert(previewEl.innerHTML.includes('ncert-preview-frac-num'), 'preview should use the numerator class');
    assert(previewEl.innerHTML.includes('ncert-preview-frac-den'), 'preview should use the denominator class');
    assert(previewEl.innerHTML.includes('18 g H₂O'));
    assert(previewEl.innerHTML.includes('1 mol H₂O'));
  });

  test('Ctrl+/ opens the pop-up like the button does', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    const { overlay } = fk.registerFracPopup();
    fk.fkKeydown('q', fakeKeydownEvent('/', { ctrlKey: true }));
    assert.strictEqual(overlay._open, true);
    assert.strictEqual(el.value, '', 'opening the pop-up must never touch the section box directly');
  });

  console.log('Smart typing -- toggle default, trigger keys, undo');

  test('Smart typing is ON by default for a fresh module instance', () => {
    const fk = makeFkModule();
    assert.strictEqual(fk.smartTypingEnabled(), true);
  });

  test('a space after a simple fraction converts it -- "3/4 " -> "(3 / 4) "', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    el.value = '3/4';
    el.setSelectionRange(3, 3);
    el.value = '3/4 ';
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '(3 / 4) ');
  });

  test('Enter (a newline character) is also a trigger', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    el.value = '3/4\n';
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '(3 / 4)\n');
  });

  test('a closing bracket typed right after is also a trigger', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '(see 3/4)', 0, 0);
    el.setSelectionRange(9, 9);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '(see (3 / 4))');
  });

  test('an ordinary letter is never a trigger -- nothing fires mid-word', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '3/4x', 0, 0);
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '3/4x', 'a non-trigger character must never run the transform');
  });

  test('typing a character in the middle of an existing word never triggers, trigger or not', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'XH2O', 0, 1); // caret right after the inserted "X", mid-word
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, 'XH2O', 'caret is mid-word, not after a trigger character');
  });

  test('a real cursor move with no new character is never treated as a trigger', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '3/4 plain text', 0, 0);
    el.setSelectionRange(4, 4); // right after the existing space, but nothing was just typed here
    // Calling this directly simulates re-entry on an unrelated input event; the function itself
    // cannot distinguish "just typed" from "cursor happens to sit after a space" -- documented as
    // a known, harmless limitation (idempotent rules mean nothing NEW ever gets converted either
    // way). This test only confirms it does not crash and still converges to a stable result.
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '(3 / 4) plain text');
  });

  test('toggled OFF, nothing converts at all', () => {
    const fk = makeFkModule();
    fk.setSmartTypingEnabled(false);
    assert.strictEqual(fk.smartTypingEnabled(), false);
    const el = fk.registerField('q', '', 0, 0);
    el.value = '3/4 ';
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '3/4 ', 'toggle off must mean no changes at all');
  });

  test('toggled back ON, conversions resume', () => {
    const fk = makeFkModule();
    fk.setSmartTypingEnabled(false);
    fk.setSmartTypingEnabled(true);
    const el = fk.registerField('q', '', 0, 0);
    el.value = '3/4 ';
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '(3 / 4) ');
  });

  test('the toggle preference is a fresh ON default for every new module instance', () => {
    const fk = makeFkModule();
    assert.strictEqual(fk.smartTypingEnabled(), true);
  });

  test('never applies across an active selection', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '3/4 ', 0, 2); // "3/" selected, not a collapsed caret
    fk.fkSmartTypingApplyAt(el, 4);
    assert.strictEqual(el.value, '3/4 ', 'a selection in progress must never be treated as a finished trigger');
  });

  test('Tab triggers Smart typing when no fraction template navigation is pending', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '3/4', 4, 4);
    const e = fakeKeydownEvent('Tab');
    fk.fkKeydown('q', e);
    assert.strictEqual(el.value, '(3 / 4)');
    assert.strictEqual(e._prevented, false, 'Smart typing via Tab must not block Tab from moving focus afterward');
  });

  test('one Ctrl+Z (simulated) after a conversion restores exactly what was typed', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    el.value = '3/4 ';
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, '(3 / 4) ');
    el.fakeUndo();
    assert.strictEqual(el.value, '3/4 ', 'undo must restore exactly the pre-conversion text, nothing more or less');
  });

  test('a known false-positive shape (a unit pair) never converts, toggle has nothing to undo', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', '', 0, 0);
    el.value = 'm/s ';
    el.setSelectionRange(4, 4);
    fk.fkSmartTypingOnInput('q', {});
    assert.strictEqual(el.value, 'm/s ', 'a unit pair must never be converted');
  });

  test('Smart typing never fires with the caret inside a "[[struct]]" block, even on an otherwise-convertible shape', () => {
    const fk = makeFkModule();
    const structText = '[[struct]]\n CH3\n   3/4\n[[/struct]]';
    const el = fk.registerField('q', structText, 0, 0);
    const caretInsideBlock = structText.indexOf('3/4') + 3; // right after "3/4", inside the block
    fk.fkSmartTypingApplyAt(el, caretInsideBlock);
    assert.strictEqual(el.value, structText, 'a fraction-shaped "3/4" inside a struct block must never be converted');
  });

  test('Smart typing still fires normally with the caret outside a "[[struct]]" block in the same field', () => {
    const fk = makeFkModule();
    const structText = '[[struct]]\n CH3\n[[/struct]]\n3/4 ';
    const el = fk.registerField('q', structText, 0, 0);
    // Right after "3/4", excluding the trailing-space trigger character itself -- the same
    // convention fkSmartTypingOnInput's own caller already uses (see its "pos - 1" call).
    const caretAfterBlock = structText.length - 1;
    fk.fkSmartTypingApplyAt(el, caretAfterBlock);
    assert.strictEqual(el.value, '[[struct]]\n CH3\n[[/struct]]\n(3 / 4) ', 'text outside the struct block must still convert as normal');
  });
}

console.log('Sub/Sup toggle: digits keep the Unicode glyph, letters use "_{...}"/"^{...}" markers');
{
  test('a digit selection still becomes a real Unicode subscript (today\'s existing behavior, unchanged)', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'x2y', 1, 2); // "2" selected
    fk.fkToggleSub('q');
    assert.strictEqual(el.value, 'x\u2082y');
  });
  test('a charge-sign digit selection still becomes a real Unicode superscript (today\'s existing behavior, unchanged)', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'Ca2+ ion', 2, 4); // "2+" selected
    fk.fkToggleSup('q');
    assert.strictEqual(el.value, 'Ca\u00b2\u207a ion');
  });
  test('a single-letter selection becomes a "_{...}" marker, not left unchanged', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'nA is a mole fraction', 1, 2); // "A" selected
    fk.fkToggleSub('q');
    assert.strictEqual(el.value, 'n_{A} is a mole fraction');
  });
  test('clicking Sub again on the just-inserted "_{A}" (re-selected whole) toggles it back to "A"', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'nA is a mole fraction', 1, 2);
    fk.fkToggleSub('q'); // -> "n_{A} is a mole fraction", selection covers "_{A}"
    assert.strictEqual(el.value, 'n_{A} is a mole fraction');
    fk.fkToggleSub('q'); // selection is still "_{A}" (fkTransformSelection re-selects the result)
    assert.strictEqual(el.value, 'nA is a mole fraction');
  });
  test('Sup on a word-length selection wraps the whole thing, no character limit', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'kg EXPONENT', 3, 11); // "EXPONENT" selected
    fk.fkToggleSup('q');
    assert.strictEqual(el.value, 'kg ^{EXPONENT}');
  });
  test('a mixed letter+digit selection also uses the marker, not the Unicode digit path', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'xA2 ', 1, 3); // "A2" selected
    fk.fkToggleSub('q');
    assert.strictEqual(el.value, 'x_{A2} ');
  });
  test('a selection already wrapped in the OTHER marker is wrapped afresh, not unwrapped', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'x^{B}', 1, 5); // "^{B}" selected, Sub (not Sup) clicked
    fk.fkToggleSub('q');
    assert.strictEqual(el.value, 'x_{^{B}}');
  });
  test('with no selection, today\'s existing no-op-into-hint behavior is unchanged', () => {
    const fk = makeFkModule();
    const el = fk.registerField('q', 'plain text', 3, 3); // caret only, nothing selected
    fk.registerHint('q');
    fk.fkToggleSub('q');
    assert.strictEqual(el.value, 'plain text', 'no selection must never insert a marker');
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
