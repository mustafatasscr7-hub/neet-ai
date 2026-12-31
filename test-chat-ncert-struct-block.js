// Tests for chat.html's own hand-kept-in-sync struct-block renderer (renderNcertStructBlockHtml /
// renderNcertQuoteBodyHtml) -- the student-facing "From NCERT" quote card's counterpart to
// admin-ncert-content.html's ffRenderStructBlockHtml in formula-format.js. Run with:
//   node test-chat-ncert-struct-block.js
//
// Same no-framework, vm-extraction convention as test-chat-ncert-source-grouping.js: loads the
// real functions straight out of chat.html rather than a hand-copied duplicate of them.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

// chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
// tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
// marker below still finds the same text it always did.
const html = require('./test-html-helpers').readChatHtmlCombined(__dirname);

function extractBlock(startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block in chat.html -- did a surrounding comment move? start=${startIdx} end=${endIdx}`);
  return html.slice(startIdx, endIdx);
}

const mainBlock = extractBlock(
  '// For short inline labels (like the chapter pill below) that may contain $...$ math --',
  '// Parses the CLARIFY_TYPE/QUESTION/OPTION lines that follow an AMBIGUOUS: yes first line'
);
const escapeHtmlBlock = extractBlock(
  '    function escapeHtml(str) {',
  '    // ---------------- Match List-I / List-II formatting ----------------'
);

const exportNames = ['renderNcertStructBlockHtml', 'renderNcertQuoteBodyHtml', 'renderNcertSectionsCardHtml'];
const sandbox = {
  // renderNcertFiguresHtml is a real function elsewhere in chat.html (see
  // test-chat-ncert-figures.js for its own tests) -- stubbed as a no-op here since this file's
  // own fixtures carry no figures_above/figures_below and this file's tests aren't about figures.
  renderNcertFiguresHtml() { return ''; },
  document: {
    createElement() {
      let text = '';
      return {
        set textContent(v) { text = v == null ? '' : String(v); },
        get textContent() { return text; },
        get innerHTML() { return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
      };
    }
  }
};
vm.createContext(sandbox);
const wrapped = `(function() { ${escapeHtmlBlock}\n${mainBlock}\nreturn { ${exportNames.join(', ')} }; })()`;
const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted struct-block block)' });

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

console.log('renderNcertStructBlockHtml: fixed-width per-character grid');
{
  test('one row, each character gets its own fixed-width span', () => {
    const html = mod.renderNcertStructBlockHtml('C\\');
    assert.strictEqual(html,
      '<div class="ncert-struct-block"><div class="ncert-struct-row">'
      + '<span class="ncert-struct-char">C</span>'
      + '<span class="ncert-struct-char">\\</span>'
      + '</div></div>');
  });
  test('a literal space uses &nbsp; so it never collapses away', () => {
    const html = mod.renderNcertStructBlockHtml(' C');
    assert(html.startsWith('<div class="ncert-struct-block"><div class="ncert-struct-row"><span class="ncert-struct-char">&nbsp;</span>'));
  });
  test('multiple lines become multiple row divs', () => {
    const html = mod.renderNcertStructBlockHtml('A\nB');
    assert.strictEqual((html.match(/ncert-struct-row/g) || []).length, 2);
  });
  test('HTML-significant characters are escaped', () => {
    const html = mod.renderNcertStructBlockHtml('<');
    assert(html.includes('&lt;'));
  });
}

console.log('renderNcertQuoteBodyHtml: splits a quote on a "[[struct]]" block, renders the rest normally');
{
  test('plain text with no struct block renders through the ordinary marker path, hasStruct false', () => {
    const r = mod.renderNcertQuoteBodyHtml('n_{A} is a mole');
    assert.strictEqual(r.hasStruct, false);
    assert.strictEqual(r.html, 'n<sub>A</sub> is a mole');
  });
  test('a struct block is rendered as the fixed-width grid, hasStruct true', () => {
    const text = 'Ethane is:\n[[struct]]\n CH3\n   \\\n      CH3\n[[/struct]]';
    const r = mod.renderNcertQuoteBodyHtml(text);
    assert.strictEqual(r.hasStruct, true);
    assert(r.html.includes('ncert-struct-block'));
    assert(r.html.startsWith('Ethane is:'));
  });
  test('the struct-bearing quote skips the curly-quote decoration in the card', () => {
    const html = mod.renderNcertSectionsCardHtml([{ quote: '[[struct]]\n CH3\n[[/struct]]', citation: 'Class 11, Chemistry' }]);
    assert(!html.includes('&ldquo;'), html);
    assert(html.includes('ncert-struct-block'), html);
  });
  test('an ordinary quote (no struct block) still gets the curly-quote decoration as before', () => {
    const html = mod.renderNcertSectionsCardHtml([{ quote: 'Plain NCERT text', citation: 'Class 11, Chemistry' }]);
    assert(html.includes('&ldquo;Plain NCERT text&rdquo;'), html);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
