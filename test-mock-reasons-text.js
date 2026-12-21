// Tests for admin-pyq-preview.html's Mocks-table status line (mockReasonsParts/mockReasonsText/
// mockReasonsHtml) -- the line that used to read e.g. "105 positions missing . 45 duplicated
// positions" for a mock whose rows were simply saved at the wrong position numbers, which reads
// as questions being missing when they are not. It is rebuilt from the same per-subject
// MockSubjectTabs.classifySubjectPositions the Missing positions panel (renderMockScopeGaps)
// already uses, so the two can never disagree for the same mock.
//
// Extracted straight out of the real files via Node's vm module, same pattern as
// test-formula-insert.js -- no copy-pasted duplicate of the logic to drift out of sync with the
// real files.
//
// Run with: node test-mock-reasons-text.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

function extract(html, startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block between "${startMarker}" and "${endMarker}" -- did the surrounding markers move?`);
  return html.slice(startIdx, endIdx);
}

// classifySubjectPositions (+ its compactRanges/POSITION_RANGES helpers) from mock-question-add.js
// -- pure functions, no DOM touched, so no stub needed for this part.
const mockQuestionAddJs = fs.readFileSync(path.join(__dirname, 'mock-question-add.js'), 'utf8');
const classifySource = extract(
  mockQuestionAddJs,
  '  // Physics 1-45, Chemistry 46-90, Biology 91-180',
  '  // A subject with a misplaced row or a duplicate position touching it',
);

// mockReasonsParts/mockReasonsText/mockReasonsHtml from admin-pyq-preview.html.
const html = fs.readFileSync(path.join(__dirname, 'admin-pyq-preview.html'), 'utf8');
const reasonsSource = extract(
  html,
  "    // Mocks panel -- publish gate for pyq.source='mock' papers (mock_exams.sql). Fetched up",
  '    // Clickable subject segment / No answer / Not approved cell --',
);

// Minimal fake DOM -- just enough for escapeHtml's createElement('div').textContent/.innerHTML
// round-trip (mockReasonsHtml's only DOM touch), same no-jsdom convention as the rest of this
// repo's tests.
function fakeEscapingDiv() {
  let text = '';
  return {
    set textContent(v) { text = v; },
    get textContent() { return text; },
    get innerHTML() {
      return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    },
  };
}

const sandbox = {
  document: { createElement: fakeEscapingDiv },
  console,
};
vm.createContext(sandbox);
vm.runInContext(classifySource, sandbox);
// classifySubjectPositions/compactRanges are plain `function` declarations in that extracted
// block, so they land as sandbox globals -- wire up the MockSubjectTabs.classifySubjectPositions
// surface mockReasonsParts actually calls, same shape mock-question-add.js exports as
// window.MockSubjectTabs.
vm.runInContext('var MockSubjectTabs = { classifySubjectPositions: classifySubjectPositions };', sandbox);
vm.runInContext('function escapeHtml(str) { var div = document.createElement("div"); div.textContent = str == null ? "" : String(str); return div.innerHTML; }', sandbox);
vm.runInContext(reasonsSource, sandbox);

const { mockReasonsParts, mockReasonsText, mockReasonsHtml } = sandbox;

// ---------------------------------------------------------------------------
// Fixture builder -- mirrors _mock_exam_stats' shape (server.py) closely enough for these
// functions' own needs (ready/approved/subject_targets/subject_totals/missing_answer/rows).
// `rows` entries only need subject+position; classifySubjectPositions ignores review_status.
// ---------------------------------------------------------------------------
const TARGETS = { Physics: 45, Chemistry: 45, Biology: 90 };

function rowsFor(spec) {
  // spec: { Physics: [1,2,...], Chemistry: [...], Biology: [...] } -- explicit positions.
  const rows = [];
  let id = 0;
  Object.keys(spec).forEach(function (subject) {
    spec[subject].forEach(function (position) {
      rows.push({ id: 'r' + (id++), subject: subject, position: position });
    });
  });
  return rows;
}

function mock(overrides) {
  const base = {
    ready: false,
    approved: 180,
    missing_answer: 0,
    subject_targets: TARGETS,
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 90 },
    rows: rowsFor({
      Physics: range(1, 45), Chemistry: range(46, 90), Biology: range(91, 180),
    }),
  };
  return Object.assign(base, overrides);
}

function range(a, b) {
  const out = [];
  for (let i = a; i <= b; i++) out.push(i);
  return out;
}

let passed = 0;
function check(name, actual, expected) {
  assert.strictEqual(actual, expected, `${name}\n  got:      ${JSON.stringify(actual)}\n  expected: ${JSON.stringify(expected)}`);
  passed++;
  console.log(`ok - ${name}`);
}

// 1) Complete mock: nothing to say, status line stays empty.
(function () {
  const m = mock({ ready: true, approved: 180 });
  check('complete mock -> empty text', mockReasonsText(m), '');
  check('complete mock -> empty html', mockReasonsHtml(m), '');
  // Cross-realm vm arrays don't satisfy assert.deepStrictEqual's prototype check against a
  // main-realm [], so compare by length instead.
  assert.strictEqual(mockReasonsParts(m).length, 0, 'complete mock -> no parts');
  passed++;
})();

// 2) Subject short of its target, rows sitting cleanly in range (no misplaced rows anywhere) --
//    a true content gap, so this is the "missing" wording, not "short".
(function () {
  const m = mock({
    ready: false, approved: 163,
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 73 },
    rows: rowsFor({ Physics: range(1, 45), Chemistry: range(46, 90), Biology: range(91, 163) }),
  });
  check(
    'truly missing positions -> per-subject "missing", no renumbering flag',
    mockReasonsText(m),
    '163/180 approved · Physics 45/45 · Chemistry 45/45 · Biology 73/90 (17 missing)',
  );
  const biologyPart = mockReasonsParts(m).find(p => p.text.indexOf('Biology') === 0);
  assert.strictEqual(biologyPart.flag, true, 'the short Biology segment is flagged for the blue accent');
})();

// 3) Same shortfall, but some of the subject's own rows are misplaced outside its range -- the
//    gap can't be trusted as truly empty, so this reads "short" instead of "missing", and the
//    mock-wide "positions need renumbering" statement appears once instead of a raw position
//    count.
(function () {
  const biologyRows = range(91, 163); // 73 in-range
  biologyRows.push(181, 182, 183); // 3 more, misplaced past 180 -- added=76, still short of 90
  const m = mock({
    ready: false, approved: 163,
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 76 },
    rows: rowsFor({ Physics: range(1, 45), Chemistry: range(46, 90), Biology: biologyRows }),
  });
  check(
    'misplaced rows -> per-subject "short" (ambiguous) + one renumbering statement',
    mockReasonsText(m),
    '163/180 approved · Physics 45/45 · Chemistry 45/45 · Biology 76/90 (14 short) · positions need renumbering',
  );
})();

// 4) A subject with more rows than its target (e.g. 4 re-scanned duplicates added but not yet
//    placed at a position -- subject_totals counts every row of the subject, mock.rows only
//    ones with a mock_position, see _mock_exam_stats in server.py) but no misplaced rows and no
//    shared positions among the ones that do have a position -- "extra rows", not "positions
//    need renumbering" (the 94-target/90-range mismatch would force either a duplicate or a
//    misplaced row if all 94 actually held positions, so this is the one real way "extra" shows
//    up on its own).
(function () {
  const m = mock({
    ready: false, approved: 176,
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 94 },
    rows: rowsFor({ Physics: range(1, 45), Chemistry: range(46, 90), Biology: range(91, 180) }),
  });
  check(
    'extra rows -> per-subject "extra rows", no renumbering statement',
    mockReasonsText(m),
    '176/180 approved · Physics 45/45 · Chemistry 45/45 · Biology 94/90 (4 extra rows)',
  );
})();

// 5) Extra rows that land as literal duplicate positions (two rows sharing one position) --
//    "positions need renumbering" fires even though no row is technically "misplaced".
(function () {
  const biologyRows = range(91, 179); // 89 rows, one position (180) short
  biologyRows.push(179); // re-scanned duplicate at an already-used position -- added=90, matches target
  const m = mock({
    ready: false, approved: 179,
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 90 },
    rows: rowsFor({ Physics: range(1, 45), Chemistry: range(46, 90), Biology: biologyRows }),
  });
  check(
    'duplicate position (no misplaced row) -> renumbering statement, no per-subject suffix',
    mockReasonsText(m),
    '179/180 approved · Physics 45/45 · Chemistry 45/45 · Biology 90/90 · positions need renumbering',
  );
})();

// 6) A subject name the fixed Physics/Chemistry/Biology position ranges don't cover --
//    classifySubjectPositions returns null; the segment still shows added/target, with no
//    suffix and no contribution to the renumbering flag.
(function () {
  const m = mock({
    ready: false, approved: 160,
    subject_targets: { Physics: 45, Chemistry: 45, Biology: 90, Botany: 10 },
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 90, Botany: 5 },
    // Botany's positions deliberately don't overlap 1-180 -- classifySubjectPositions' own
    // "duplicates" check looks at shared positions across every subject in mock.rows, and this
    // case is specifically testing that an unclassified subject contributes nothing else.
    rows: rowsFor({ Physics: range(1, 45), Chemistry: range(46, 90), Biology: range(91, 180), Botany: [201, 202, 203, 204, 205] }),
  });
  check(
    'unclassified subject -> plain added/target, no suffix',
    mockReasonsText(m),
    '160/180 approved · Physics 45/45 · Chemistry 45/45 · Biology 90/90 · Botany 5/10',
  );
})();

// 7) "No answer" statement is unchanged and keeps its place at the end of the line.
(function () {
  const m = mock({ ready: false, approved: 180, missing_answer: 3 });
  check(
    'missing answers -> unchanged wording, appended last',
    mockReasonsText(m),
    'Physics 45/45 · Chemistry 45/45 · Biology 90/90 · 3 questions with no answer',
  );
})();

// 8) HTML form wraps only the flagged segments in the blue-accent span -- the subject count
//    that actually needs fixing and the "positions need renumbering" statement. The total
//    approved count and the no-answer count already have their own columns in this row, so
//    they stay plain here even though the mock isn't ready; 'Biology 73/90 (17 missing)' is the
//    only new, actionable number on this line.
(function () {
  const m = mock({
    ready: false, approved: 163, missing_answer: 2,
    subject_totals: { Physics: 45, Chemistry: 45, Biology: 73 },
    rows: rowsFor({ Physics: range(1, 45), Chemistry: range(46, 90), Biology: range(91, 163) }),
  });
  check(
    'html form -- only the actionable subject/renumbering segments are flagged, not totals',
    mockReasonsHtml(m),
    '163/180 approved · Physics 45/45 · Chemistry 45/45 · '
    + '<span class="mock-reasons-flag">Biology 73/90 (17 missing)</span> · 2 questions with no answer',
  );
})();

console.log(`\n${passed} passed`);
