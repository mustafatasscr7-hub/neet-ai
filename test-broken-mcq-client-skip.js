// Unit tests for the client-side "broken MCQ" last line of defence: isRenderableMcq(q), mirrored
// identically (modulo pyqbank.html's canonical comment header vs. the other four files' own) into
// pyqbank.html, mocktest.html, personalised-test.html, savedquestions.html and chat.html.
// Run with: node test-broken-mcq-client-skip.js
//
// No test framework/build step in this repo (see package.json), so -- same approach as
// test-match-pair-split.js/test-paste-parser.js -- this loads each file's own real copy of the
// function straight out of the HTML via Node's `vm` module, rather than keeping a separate
// hand-written duplicate that could silently drift from what's actually shipped. Running the exact
// same behavioral cases against all five extracted copies also catches the copies drifting out of
// sync with each other, which nothing else in this repo currently checks for this function.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

function extractIsRenderableMcq(filename, endMarker) {
  // chat.html's big inline <script> block now lives in chat.app.js (see
  // tools/extract_chat_inline.py) -- stitched back in at the same position so the marker below
  // still finds the same text it always did. The other 4 files are untouched by that move.
  const html = filename === 'chat.html'
    ? require('./test-html-helpers').readChatHtmlCombined(__dirname)
    : fs.readFileSync(path.join(__dirname, filename), 'utf8');
  const startMarker = 'function isRenderableMcq(q)';
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate isRenderableMcq in ${filename} -- did it move or get renamed?`);
  const source = html.slice(startIdx, endIdx);
  const sandbox = {};
  vm.createContext(sandbox);
  const wrapped = `(function() { ${source}\nreturn isRenderableMcq; })()`;
  return vm.runInContext(wrapped, sandbox, { filename: `${filename} (extracted isRenderableMcq)` });
}

const FILES = {
  'pyqbank.html (canonical)': extractIsRenderableMcq('pyqbank.html', 'let selectedSubject = null;'),
  'mocktest.html': extractIsRenderableMcq('mocktest.html', 'let questions = [];'),
  'personalised-test.html': extractIsRenderableMcq('personalised-test.html', "// ---------- Setup state ----------"),
  'savedquestions.html': extractIsRenderableMcq('savedquestions.html', 'let allQuestions = [];'),
  'chat.html': extractIsRenderableMcq('chat.html', '// Read-only shared-chat view'),
};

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

const base = () => ({
  question_type: 'mcq',
  option_a: 'Spermatogonia', option_b: 'Oogonia', option_c: 'Sertoli cells', option_d: 'Leydig cells',
  option_a_diagram_url: null, option_b_diagram_url: null, option_c_diagram_url: null, option_d_diagram_url: null,
});

for (const [label, isRenderableMcq] of Object.entries(FILES)) {
  console.log(`\nisRenderableMcq -- ${label}`);

  test('all four options present -> renderable', () => {
    assert.strictEqual(isRenderableMcq(base()), true);
  });

  test('blank option_a text, no diagram -> NOT renderable', () => {
    const q = base(); q.option_a = '';
    assert.strictEqual(isRenderableMcq(q), false);
  });

  test('whitespace-only option_b, no diagram -> NOT renderable', () => {
    const q = base(); q.option_b = '   ';
    assert.strictEqual(isRenderableMcq(q), false);
  });

  test('blank option_c text but WITH a diagram -> still renderable', () => {
    const q = base(); q.option_c = ''; q.option_c_diagram_url = 'https://x/img.png';
    assert.strictEqual(isRenderableMcq(q), true);
  });

  test('whitespace-only option_d but WITH a diagram -> still renderable', () => {
    const q = base(); q.option_d = '   '; q.option_d_diagram_url = 'https://x/img.png';
    assert.strictEqual(isRenderableMcq(q), true);
  });

  test('non-MCQ question_type with a blank option -> exempt, still renderable', () => {
    const q = base(); q.question_type = 'match_column'; q.option_a = '';
    assert.strictEqual(isRenderableMcq(q), true);
  });

  test('missing question_type entirely with a blank option -> treated as MCQ, NOT renderable', () => {
    const q = base(); delete q.question_type; q.option_a = '';
    assert.strictEqual(isRenderableMcq(q), false);
  });

  test("uppercase/mixed-case 'MCQ' question_type still recognized as MCQ", () => {
    const q = base(); q.question_type = 'MCQ'; q.option_a = '';
    assert.strictEqual(isRenderableMcq(q), false);
  });

  test('a missing diagram-url key entirely (not just null) reads as blank, same as null', () => {
    const q = base(); q.option_a = ''; delete q.option_a_diagram_url;
    assert.strictEqual(isRenderableMcq(q), false);
  });

  test('two blank options at once -> still just NOT renderable (not a crash)', () => {
    const q = base(); q.option_a = ''; q.option_b = '';
    assert.strictEqual(isRenderableMcq(q), false);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
if (failed > 0) process.exit(1);
