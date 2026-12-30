// Unit tests for admin-pdf-review.html's save-time row validity gate (computeRowBlockingIssue),
// part of the 2026-12-31 PDF-extraction regression fix. Run with: node test-admin-pdf-review-row-validity.js
//
// Same technique as test-paste-parser.js: loads the function straight out of the real HTML file
// via Node's `vm` module (no copy-pasted duplicate to drift out of sync), between the
// "Row validity gate" boundary comments added for exactly this purpose.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-pdf-review.html'), 'utf8');
const startMarker = '// ---------------- Row validity gate (shared by PDF-scan and paste-parsed blocks) ----------------';
const endMarker = '// ---------------- Block actions ----------------';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx, 'could not locate the row-validity block in admin-pdf-review.html -- did the surrounding comments move?');
const source = html.slice(startIdx, endIdx);

const sandbox = { document: { getElementById: () => null } }; // autoClearAnswerPointingToEmptyOption touches document; a no-op stub is enough since every test below passes fields objects it never needs to re-read from a live DOM
vm.createContext(sandbox);
const wrapped = `(function() { ${source}\nreturn { computeRowBlockingIssue, autoClearAnswerPointingToEmptyOption }; })()`;
const gate = vm.runInContext(wrapped, sandbox, { filename: 'admin-pdf-review.html (extracted row-validity block)' });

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

function cleanRow(overrides) {
  return Object.assign({
    question: 'What is the SI unit of force?',
    option_a: 'Newton', option_b: 'Joule', option_c: 'Pascal', option_d: 'Watt',
    correct_answer: '',
  }, overrides);
}

console.log('computeRowBlockingIssue');

test('a normal, complete MCQ row has no issue', () => {
  assert.strictEqual(gate.computeRowBlockingIssue(cleanRow()), null);
});

test('no question text at all is blocked', () => {
  const issue = gate.computeRowBlockingIssue(cleanRow({ question: '' }));
  assert(issue && /no question text/i.test(issue), 'expected a "no question text" issue, got ' + issue);
});

test('a worked-solution paragraph mistaken for a question stem is blocked', () => {
  const issue = gate.computeRowBlockingIssue(cleanRow({
    question: 'Solution: R_P(t) = 2R_0(1/2)^{t/20} and R_Q(t) = R_0(1/2)^{t/10}, so after 40 s the two become equal.',
  }));
  assert(issue && /worked solution/i.test(issue), 'expected a solution-leak issue, got ' + issue);
});

test('"Explanation:" is also recognized as a solution leak', () => {
  const issue = gate.computeRowBlockingIssue(cleanRow({ question: 'Explanation: this follows directly from the definition.' }));
  assert(issue && /worked solution/i.test(issue), 'expected a solution-leak issue, got ' + issue);
});

test('an ordinary question that happens to contain the word "explain" is NOT flagged as a solution leak', () => {
  assert.strictEqual(gate.computeRowBlockingIssue(cleanRow({ question: 'Which of the following best explains Newton\'s third law?' })), null);
});

test('fewer than 2 non-empty options is blocked (likely a fragment)', () => {
  const issue = gate.computeRowBlockingIssue(cleanRow({ option_b: '', option_c: '', option_d: '' }));
  assert(issue && /fewer than 2 options/i.test(issue), 'expected a "fewer than 2 options" issue, got ' + issue);
});

test('exactly one empty option (3 of 4 present) is blocked as an empty option, not the fragment case', () => {
  const issue = gate.computeRowBlockingIssue(cleanRow({ option_c: '' }));
  assert(issue && /came back empty/i.test(issue) && /C/.test(issue), 'expected an empty-option issue naming C, got ' + issue);
});

test('two identical options are blocked as scrambled', () => {
  const issue = gate.computeRowBlockingIssue(cleanRow({ option_b: 'Newton' })); // same as option_a
  assert(issue && /identical/i.test(issue), 'expected a duplicate-option issue, got ' + issue);
});

test('identical options are still caught once $...$ math wrapping and whitespace differ', () => {
  // Same normalization rule as process_pyq_vision.py's _normalize_option_for_dedupe: strips only
  // "$" and whitespace before comparing (not braces), so this checks exactly that cosmetic gap --
  // a bare $...$ wrapper and extra spacing around otherwise-identical text -- not a wider notion
  // of "mathematically equivalent".
  const issue = gate.computeRowBlockingIssue(cleanRow({
    option_a: '$Newton$', option_b: 'N e w t o n', option_c: 'Pascal', option_d: 'Watt',
  }));
  assert(issue && /identical/i.test(issue), 'expected a duplicate-option issue across differently-formatted but equal text, got ' + issue);
});

console.log('\nautoClearAnswerPointingToEmptyOption');

test('clears the answer when it points at an empty option, and reports true', () => {
  const fields = cleanRow({ option_c: '', correct_answer: 'c' });
  const cleared = gate.autoClearAnswerPointingToEmptyOption('b1', fields);
  assert.strictEqual(cleared, true);
  assert.strictEqual(fields.correct_answer, '');
});

test('leaves a correct, non-empty-pointing answer untouched', () => {
  const fields = cleanRow({ correct_answer: 'a' });
  const cleared = gate.autoClearAnswerPointingToEmptyOption('b1', fields);
  assert.strictEqual(cleared, false);
  assert.strictEqual(fields.correct_answer, 'a');
});

test('a blank answer is left alone (nothing to clear)', () => {
  const fields = cleanRow({ correct_answer: '' });
  const cleared = gate.autoClearAnswerPointingToEmptyOption('b1', fields);
  assert.strictEqual(cleared, false);
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed > 0 ? 1 : 0);
