// Tests for admin-ncert-content.html's "Box" heading-prefix toggle (fkToggleBoxPrefix /
// BOX_PREFIX_RE) -- the button beside a section heading's Formula keyboard button that inserts or
// removes the exact "Box - " prefix at the start of that heading.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-local-edit.js -- no copy-pasted duplicate of the logic to drift out of sync
// with the real file. A hand-rolled fake DOM (not jsdom) stands in for the handful of element/
// document methods (focus/setSelectionRange/dispatchEvent/getElementById/execCommand)
// fkInsertAtCaret and fkToggleBoxPrefix actually touch -- there is no real document.execCommand in
// Node, so this fake one performs the same selection-replace a browser's "insertText" command does,
// which is also what keeps the real insert on the browser's native Ctrl/Cmd+Z undo stack.
//
// Run with: node test-ncert-box-prefix.js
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

const boxSource = extract(
  '  function fkInsertAtCaret(el, text) {',
  '  // For a yellow figure box the ingest strips on purpose',
);

function makeDocument() {
  const elements = {};
  const doc = {
    _focused: null,
    getElementById(id) { return elements[id] || null; },
    execCommand(cmd, showUi, text) {
      const el = doc._focused;
      if (!el || cmd !== 'insertText') return false;
      const { selectionStart: s, selectionEnd: e, value } = el;
      el.value = value.slice(0, s) + text + value.slice(e);
      el.selectionStart = el.selectionEnd = s + text.length;
      return true;
    },
  };
  doc.register = (id, value) => {
    const el = {
      value: value || '',
      selectionStart: 0,
      selectionEnd: 0,
      focus() { doc._focused = el; },
      setSelectionRange(s, e) { el.selectionStart = s; el.selectionEnd = e; },
      dispatchEvent() { return true; },
    };
    elements[id] = el;
    return el;
  };
  return doc;
}

function makeModule(doc) {
  const sandbox = { console, document: doc, Event: function Event(type, opts) { this.type = type; Object.assign(this, opts || {}); } };
  vm.createContext(sandbox);
  const wrapped = `(function() {\n${boxSource}\nreturn { fkToggleBoxPrefix, BOX_PREFIX, BOX_PREFIX_RE }; })()`;
  return vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted box-prefix block)' });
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

console.log('fkToggleBoxPrefix / BOX_PREFIX_RE');

test('empty heading: toggling on inserts the exact "Box - " prefix', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', '');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, 'Box - ');
  assert.strictEqual(el.selectionStart, el.value.length);
  assert.strictEqual(el.selectionEnd, el.value.length);
});

test('existing text is kept, prefixed, and the caret lands at the very end', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', '6.1 Something');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, 'Box - 6.1 Something');
  assert.strictEqual(el.selectionStart, el.value.length);
});

test('clicking again on an already-prefixed heading removes the prefix (toggle off)', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'Box - 6.1 Something');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, '6.1 Something');
});

test('toggling twice on empty text returns to empty, never doubling the prefix', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', '');
  mod.fkToggleBoxPrefix('h');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, '');
});

test('removal tolerates case and extra spaces around the hyphen', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'box   -  Title');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, 'Title');
});

test('removal tolerates no spaces at all around the hyphen', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'BOX-Title');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, 'Title');
});

test('a heading merely starting with "box" as a real word is left alone (insert path, not a false removal)', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'Boxing and reflex arcs');
  mod.fkToggleBoxPrefix('h');
  assert.strictEqual(el.value, 'Box - Boxing and reflex arcs');
});

test('BOX_PREFIX_RE matches are anchored to the start only', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  assert.strictEqual(mod.BOX_PREFIX_RE.test('Title - Box - not a prefix'), false);
  assert.strictEqual(mod.BOX_PREFIX_RE.test('Box - Title'), true);
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) process.exit(1);
