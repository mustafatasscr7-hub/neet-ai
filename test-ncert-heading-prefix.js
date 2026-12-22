// Tests for admin-ncert-content.html's heading-prefix toggles (fkToggleHeadingPrefix /
// HEADING_PREFIXES) -- the "Box" and "Solved Example" buttons beside a section heading's Formula
// keyboard button that insert, remove or swap a plain-text prefix at the start of that heading.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-local-edit.js -- no copy-pasted duplicate of the logic to drift out of sync
// with the real file. A hand-rolled fake DOM (not jsdom) stands in for the handful of element/
// document methods (focus/setSelectionRange/dispatchEvent/getElementById/execCommand)
// fkInsertAtCaret and fkToggleHeadingPrefix actually touch -- there is no real document.execCommand
// in Node, so this fake one performs the same selection-replace a browser's "insertText" command
// does, which is also what keeps the real insert on the browser's native Ctrl/Cmd+Z undo stack.
//
// Run with: node test-ncert-heading-prefix.js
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

const prefixSource = extract(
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
  const wrapped = `(function() {\n${prefixSource}\nreturn { fkToggleHeadingPrefix, HEADING_PREFIXES, headingPrefixTagsHtml }; })()`;
  return vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted heading-prefix block)' });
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

console.log('fkToggleHeadingPrefix / HEADING_PREFIXES');

// --- Per-prefix cases, run for both "box" and "solved" ---
const CASES = [
  { key: 'box', prefix: 'Box - ', looseIn: 'box   -  Title', noSpaceIn: 'BOX-Title', wordHeading: 'Boxing and reflex arcs', wordPrefixed: 'Box - Boxing and reflex arcs' },
  { key: 'solved', prefix: 'Solved Example - ', looseIn: 'solved   example   -  Title', noSpaceIn: 'SOLVED EXAMPLE-Title', wordHeading: 'Solved examples of this kind appear later', wordPrefixed: 'Solved Example - Solved examples of this kind appear later' },
];

for (const c of CASES) {
  test(`[${c.key}] empty heading: toggling on inserts the exact "${c.prefix}" prefix`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', '');
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, c.prefix);
    assert.strictEqual(el.selectionStart, el.value.length);
    assert.strictEqual(el.selectionEnd, el.value.length);
  });

  test(`[${c.key}] existing text is kept, prefixed, and the caret lands at the very end`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', '6.1 Something');
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, c.prefix + '6.1 Something');
    assert.strictEqual(el.selectionStart, el.value.length);
  });

  test(`[${c.key}] clicking again on an already-prefixed heading removes the prefix (toggle off)`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', c.prefix + '6.1 Something');
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, '6.1 Something');
  });

  test(`[${c.key}] toggling twice on empty text returns to empty, never doubling the prefix`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', '');
    mod.fkToggleHeadingPrefix('h', c.key);
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, '');
  });

  test(`[${c.key}] removal tolerates case and extra spaces around the hyphen`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', c.looseIn);
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, 'Title');
  });

  test(`[${c.key}] removal tolerates no spaces at all around the hyphen`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', c.noSpaceIn);
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, 'Title');
  });

  test(`[${c.key}] a heading merely starting with the bare word is left alone (insert path, not a false removal)`, () => {
    const doc = makeDocument();
    const mod = makeModule(doc);
    const el = doc.register('h', c.wordHeading);
    mod.fkToggleHeadingPrefix('h', c.key);
    assert.strictEqual(el.value, c.wordPrefixed);
  });
}

test('BOX prefix regex matches are anchored to the start only', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const boxDef = mod.HEADING_PREFIXES.find(p => p.key === 'box');
  assert.strictEqual(boxDef.re.test('Title - Box - not a prefix'), false);
  assert.strictEqual(boxDef.re.test('Box - Title'), true);
});

test('SOLVED EXAMPLE prefix regex matches are anchored to the start only', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const solvedDef = mod.HEADING_PREFIXES.find(p => p.key === 'solved');
  assert.strictEqual(solvedDef.re.test('Title - Solved Example - not a prefix'), false);
  assert.strictEqual(solvedDef.re.test('Solved Example - Title'), true);
});

// --- Mutual exclusion: the two prefixes never stack ---

test('clicking Solved Example on a Box-prefixed heading replaces Box, does not stack', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'Box - 6.1 Something');
  mod.fkToggleHeadingPrefix('h', 'solved');
  assert.strictEqual(el.value, 'Solved Example - 6.1 Something');
});

test('clicking Box on a Solved-Example-prefixed heading replaces it, does not stack', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'Solved Example - 6.1 Something');
  mod.fkToggleHeadingPrefix('h', 'box');
  assert.strictEqual(el.value, 'Box - 6.1 Something');
});

test('swap tolerates case and extra spaces in the prefix being replaced', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'box  -  Title');
  mod.fkToggleHeadingPrefix('h', 'solved');
  assert.strictEqual(el.value, 'Solved Example - Title');
});

test('repeated swapping back and forth never stacks either prefix', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const el = doc.register('h', 'Title');
  mod.fkToggleHeadingPrefix('h', 'box');
  mod.fkToggleHeadingPrefix('h', 'solved');
  mod.fkToggleHeadingPrefix('h', 'box');
  mod.fkToggleHeadingPrefix('h', 'solved');
  assert.strictEqual(el.value, 'Solved Example - Title');
});

// --- Tag rendering ---

test('headingPrefixTagsHtml shows only the Box tag for a Box-prefixed heading', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const htmlOut = mod.headingPrefixTagsHtml('Box - Title', 'row-0');
  const boxSpan = htmlOut.match(/<span class="heading-prefix-tag" id="row-0-box"[^>]*>/)[0];
  const solvedSpan = htmlOut.match(/<span class="heading-prefix-tag" id="row-0-solved"[^>]*>/)[0];
  assert(!boxSpan.includes('display:none;'));
  assert(solvedSpan.includes('display:none;'));
});

test('headingPrefixTagsHtml shows only the Solved Example tag for that prefix', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const htmlOut = mod.headingPrefixTagsHtml('Solved Example - Title', 'row-0');
  const solvedSpan = htmlOut.match(/<span class="heading-prefix-tag" id="row-0-solved"[^>]*>/)[0];
  const boxSpan = htmlOut.match(/<span class="heading-prefix-tag" id="row-0-box"[^>]*>/)[0];
  assert(!solvedSpan.includes('display:none;'));
  assert(boxSpan.includes('display:none;'));
});

test('headingPrefixTagsHtml hides both tags for a plain heading', () => {
  const doc = makeDocument();
  const mod = makeModule(doc);
  const htmlOut = mod.headingPrefixTagsHtml('6.1 Something', 'row-0');
  assert(htmlOut.includes('id="row-0-box" style="display:none;"'));
  assert(htmlOut.includes('id="row-0-solved" style="display:none;"'));
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) process.exit(1);
