// Unit tests for matchChapterFromFilename (admin-pdf-review.html) -- the whole-PDF filename ->
// chapter matcher used by PART A of the "fix wrong/missing chapters" task. Loads the real
// function straight out of the HTML file via Node's `vm` module (same no-framework convention as
// test-error-formatter.js/test-paste-parser.js), so this can never silently drift from what the
// page actually runs. Run with: node test-chapter-filename-match.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

function extractBlock(html, startMarker, endMarker, file) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block in ${file} -- did the surrounding comments move? (start=${startIdx}, end=${endIdx})`);
  return html.slice(startIdx, endIdx);
}

function loadPage(file) {
  const html = fs.readFileSync(path.join(__dirname, file), 'utf8');
  const source = extractBlock(
    html,
    "// Same source of truth as pyqbank.html's neetSyllabus",
    '// e.g. 20261018-1432-Cell-the-Unit-of-Life-PYQ-k3f9',
    file
  );
  const sandbox = {};
  vm.createContext(sandbox);
  // allChaptersForSubject also merges in chapterList (already-tagged chapters from the DB) --
  // empty here, same as a fresh page load before any subject's classifier data has arrived.
  const wrapped = `(function() { const chapterList = [];\n${source}\nreturn { matchChapterFromFilename, allChaptersForSubject, NEET_SYLLABUS }; })()`;
  return vm.runInContext(wrapped, sandbox, { filename: `${file} (extracted chapter-match block)` });
}

const mod = loadPage('admin-pdf-review.html');
const FILENAME_MATCH_THRESHOLD = 0.6;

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

// A confident, unambiguous match: what scanPdf() itself actually checks before trusting a
// whole-PDF filename match (score >= threshold AND not tied between two different chapters).
function confidentMatch(filename, subject) {
  const chapters = mod.allChaptersForSubject(subject);
  const m = mod.matchChapterFromFilename(filename, chapters);
  if (!m || m.score < FILENAME_MATCH_THRESHOLD || m.tied) return null;
  return m.chapter;
}

console.log('=== matchChapterFromFilename ===');

test('"28 Semiconductor Electronics.pdf" matches Semiconductor Electronics (Physics) -- the exact bug report', () => {
  assert.strictEqual(
    confidentMatch('28 Semiconductor Electronics.pdf', 'Physics'),
    'Semiconductor Electronics: Materials, Devices and Simple Circuits'
  );
});

test('"04 Laws of Motion.pdf" matches Laws of Motion (Physics), not Motion in a Plane/Straight Line', () => {
  assert.strictEqual(confidentMatch('04 Laws of Motion.pdf', 'Physics'), 'Laws of Motion');
});

test('"03 Motion in a Plane.pdf" matches Motion in a Plane (Physics), not Motion in a Straight Line', () => {
  assert.strictEqual(confidentMatch('03 Motion in a Plane.pdf', 'Physics'), 'Motion in a Plane');
});

test('"Cell the Unit of Life - PYQ.pdf" matches Cell: The Unit of Life (Biology)', () => {
  assert.strictEqual(confidentMatch('Cell the Unit of Life - PYQ.pdf', 'Biology'), 'Cell: The Unit of Life');
});

test('"Organism and Population PYQ.pdf" matches Organisms and Populations (Biology) despite singular/plural', () => {
  assert.strictEqual(confidentMatch('Organism and Population PYQ.pdf', 'Biology'), 'Organisms and Populations');
});

test('"Chapter 13 - Photosynthesis (Pages 127-135).pdf" matches Photosynthesis in Higher Plants (Biology)', () => {
  assert.strictEqual(confidentMatch('Chapter 13 - Photosynthesis (Pages 127-135).pdf', 'Biology'), 'Photosynthesis in Higher Plants');
});

test('"AMINES - 20 Years Specialized Pyq By Garima Goel.pdf" matches Amines (Chemistry) past the author credit', () => {
  assert.strictEqual(confidentMatch('AMINES - 20 Years Specialized Pyq By Garima Goel.pdf', 'Chemistry'), 'Amines');
});

test('"Human Health and Disease PYQ.pdf" matches Human Health and Disease (Biology)', () => {
  assert.strictEqual(confidentMatch('Human Health and Disease PYQ.pdf', 'Biology'), 'Human Health and Disease');
});

test('"Diversity in Living Organism DPP.pdf" does NOT force a single-chapter guess (combined/ambiguous)', () => {
  assert.strictEqual(confidentMatch('Diversity in Living Organism DPP.pdf', 'Biology'), null);
});

test('a generic full mock-test filename does not force a guess', () => {
  assert.strictEqual(confidentMatch('NEET 2024 Full Mock Test 3.pdf', 'Physics'), null);
});

test('an empty/symbols-only filename returns no match at all (not a crash)', () => {
  const chapters = mod.allChaptersForSubject('Physics');
  assert.strictEqual(mod.matchChapterFromFilename('--- .pdf', chapters), null);
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
