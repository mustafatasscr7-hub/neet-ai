// Tests for admin-pyq-preview.html's stemNeedsTextCheck -- the client-side JS port of
// server.py's stem_has_ocr_math_wrap_issue (question_math_repair.py), used by computeFlags'
// "Check text" badge for the views that never fetch the server's own warnings=true pass.
//
// Built from the real 2026-12-31 Thermodynamics batch (10 pending Physics rows, one contractor)
// whose stems were saved wrapped in $$...$$ with every word run together -- same real fixtures
// test_pyq_stem_check.py uses for the Python side, so both ports agree on the same 3 examples.
//
// Extracted straight out of the real file via Node's vm module, same pattern as
// test-mock-reasons-text.js -- no copy-pasted duplicate of the logic to drift out of sync.
//
// Run with: node test-pyq-stem-check-badge.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-pyq-preview.html'), 'utf8');

function extract(text, startMarker, endMarker) {
  const startIdx = text.indexOf(startMarker);
  const endIdx = text.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block between "${startMarker}" and "${endMarker}" -- did the surrounding markers move?`);
  return text.slice(startIdx, endIdx);
}

const source = extract(
  html,
  '    const STEM_LONG_NO_SPACE_RUN_LENGTH = 35;',
  '    function computeFlags(q) {',
);

const sandbox = { console };
vm.createContext(sandbox);
vm.runInContext(source, sandbox);
const { stemNeedsTextCheck, hasAiLeakArtifacts } = sandbox;

let passed = 0;
function check(name, actual, expected) {
  assert.strictEqual(actual, expected, `${name}\n  got:      ${JSON.stringify(actual)}\n  expected: ${JSON.stringify(expected)}`);
  passed++;
  console.log(`ok - ${name}`);
}

// The 3 real stems from the 2026-12-31 batch -- same fixtures as test_pyq_stem_check.py.
const REAL_STEM_1 = '$$Anidealgasundergoingadiabaticchangehasthefollowingpressure-temperaturerelationship$$';
const REAL_STEM_2 = '$$AsampleofgasexpandsfromvolumeV_1toV_2.Theamountofworkdonebythegasisgreatestwhentheexpansionis$$';
const REAL_STEM_3 = '$$Iftheratioofspecificheatofagasatconstantpressuretothatatconstantvolumeis\\gamma,thechangeininternalenergyiszero$$';

check('real stem 1 flagged', stemNeedsTextCheck(REAL_STEM_1), true);
check('real stem 2 flagged', stemNeedsTextCheck(REAL_STEM_2), true);
check('real stem 3 flagged', stemNeedsTextCheck(REAL_STEM_3), true);

check('ordinary stem with real inline math -- not flagged',
  stemNeedsTextCheck('A particle moves with velocity $v$ in a straight line. What is its acceleration?'), false);

check('whole-stem $$ wrap with spacing intact -- still flagged (badge shown; server-side repair is what actually fixes it)',
  stemNeedsTextCheck('$$ This is a perfectly normal sentence with spaces in it $$'), true);

check('two separate legit $$ spans with prose between -- not flagged',
  stemNeedsTextCheck('Given $$E=mc^2$$ find the value of $$F=ma$$ for this system please explain'), false);

check('35+ char no-space run with no $$ wrapper at all -- still flagged',
  stemNeedsTextCheck('Thisisaveryverylongrunonwordwithnospacesatallinsideit and the rest is fine'), true);

check('empty/short text never flagged', stemNeedsTextCheck(''), false);
check('null never flagged', stemNeedsTextCheck(null), false);
check('bare $$$$ (len<=4) not treated as a wrap', stemNeedsTextCheck('$$$$'), false);

// hasAiLeakArtifacts -- JS port of server.py's has_ai_leak_artifacts (question_math_repair.py),
// same leaked citation-marker/code-fence pattern. Real example seen in the data: an option
// stored as "$$Internal energy\n```[cite: 18]$$".
check('the real leaked example is detected', hasAiLeakArtifacts('$$Internal energy\n```[cite: 18]$$'), true);
check('a citation mid-sentence is detected', hasAiLeakArtifacts('Normal text [cite: 42] with a citation.'), true);
check('a bare code fence is detected', hasAiLeakArtifacts('before ``` after'), true);
check('case-insensitive citation marker is detected', hasAiLeakArtifacts('Something [CITE: 9] here'), true);
check('clean text (including real math) is never flagged', hasAiLeakArtifacts('A normal question with $x^2$ math.'), false);
check('empty/null never flagged', hasAiLeakArtifacts('') === false && hasAiLeakArtifacts(null) === false, true);

console.log(`\n${passed} passed`);
