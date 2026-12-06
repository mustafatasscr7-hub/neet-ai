// Unit tests for admin-ncert-content.html's "Loaded chapters" grouping/ordering and the
// Subject/Class filter row (renderChapterRow, renderChapterGroupHeader, renderChapters). Run with:
// node test-ncert-content-chapters-grouping.js
//
// Same extraction pattern as test-ncert-content-draft-restore.js: no test framework/build step in
// this repo, so this loads the real functions straight out of admin-ncert-content.html via Node's
// `vm` module instead of keeping a copy-pasted duplicate that could drift out of sync. document/
// escapeHtml/formatDate are supplied as fake sandbox globals. Only synthetic chapter data is used.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-ncert-content.html'), 'utf8');
const startMarker = '  // Group order for the "Loaded chapters" table';
const endMarker = '  async function deleteChapter(clsEnc, subjectEnc, chapterEnc) {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx > startIdx, 'could not locate the chapters-grouping block in admin-ncert-content.html -- did the surrounding markers move?');
const groupingSource = html.slice(startIdx, endIdx);

function fakeSelect(value) {
  return { value };
}

// Builds one fresh sandbox + module instance per test -- the filter <select> elements are faked
// per call via `els`, same as the real page reads them from the DOM on every render.
function makeModule(els) {
  const sandbox = {
    console,
    document: { getElementById(id) { return (els && els[id]) || null; } },
    escapeHtml(s) { return s == null ? '' : String(s); },
    formatDate(iso) { return iso ? `fmt(${iso})` : '—'; },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() {\n${groupingSource}\nreturn { renderChapterRow, renderChapterGroupHeader, renderChapters, CHAPTER_GROUP_SUBJECTS, CHAPTER_GROUP_CLASSES }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-ncert-content.html (extracted chapters-grouping block)' });
  return mod;
}

function fakeTbody() {
  return { innerHTML: '' };
}

// Synthetic chapters, already in the server's newest-first order (as admin_ncert_content_list
// returns them) -- note Biology appears before Physics/Chemistry here on purpose, so a test that
// only checked "nothing crashed" couldn't pass without the grouping actually reordering them.
function syntheticChapters() {
  return [
    { class: '11', subject: 'Biology', chapter: 'Newest Biology 11', section_count: 2, total_words: 100, keywords_done: 2, created_at: '2026-12-05' },
    { class: '12', subject: 'Chemistry', chapter: 'Newer Chemistry 12', section_count: 3, total_words: 300, keywords_done: 1, created_at: '2026-12-04' },
    { class: '11', subject: 'Physics', chapter: 'Mid Physics 11', section_count: 4, total_words: 400, keywords_done: 4, created_at: '2026-12-03' },
    { class: '11', subject: 'Biology', chapter: 'Older Biology 11', section_count: 1, total_words: 50, keywords_done: 0, created_at: '2026-12-02' },
    { class: '12', subject: 'Physics', chapter: 'Oldest Physics 12', section_count: 5, total_words: 500, keywords_done: 5, created_at: '2026-12-01' },
  ];
}

// Extracts just the chapter names in the order they appear as <tr onclick="openChapterDetail(...
// rows (skipping group-header rows) from a rendered tbody.innerHTML string.
function renderedChapterOrder(innerHTML) {
  const names = [];
  const re = /<tr onclick="openChapterDetail\([^)]*\)">[\s\S]*?<td>[\s\S]*?<\/td>\s*<td><span class="subject-chip[^>]*>[^<]*<\/span><\/td>\s*<td>([^<]*)<\/td>/g;
  let m;
  while ((m = re.exec(innerHTML))) names.push(m[1]);
  return names;
}

function groupHeaderTitles(innerHTML) {
  const titles = [];
  const re = /<span class="group-title">([^<]*)<\/span>/g;
  let m;
  while ((m = re.exec(innerHTML))) titles.push(m[1]);
  return titles;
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

console.log('renderChapters: grouping + ordering');

test('orders groups Physics, Chemistry, Biology with Class 11 before Class 12', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody });
  mod.renderChapters(syntheticChapters());
  assert.deepStrictEqual(groupHeaderTitles(tbody.innerHTML), [
    'Physics - Class 11', 'Physics - Class 12', 'Chemistry - Class 12', 'Biology - Class 11',
  ]);
});

test('keeps each group\'s chapters in the existing newest-first order', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody });
  mod.renderChapters(syntheticChapters());
  assert.deepStrictEqual(renderedChapterOrder(tbody.innerHTML), [
    'Mid Physics 11',       // Physics - Class 11
    'Oldest Physics 12',    // Physics - Class 12
    'Newer Chemistry 12',   // Chemistry - Class 12
    'Newest Biology 11', 'Older Biology 11', // Biology - Class 11, newest first
  ]);
});

test('hides groups with no matching chapters (no Chemistry - Class 11 header)', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody });
  mod.renderChapters(syntheticChapters());
  assert(!tbody.innerHTML.includes('Chemistry - Class 11'));
});

test('group header shows correct chapter/section/word counts', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody });
  mod.renderChapters(syntheticChapters());
  // Biology - Class 11 group: 2 chapters, 2+1=3 sections, 100+50=150 words.
  assert(tbody.innerHTML.includes('Biology - Class 11'));
  const bioSection = tbody.innerHTML.slice(tbody.innerHTML.indexOf('Biology - Class 11'));
  assert(bioSection.includes('2 chapters, 3 sections, 150 words'), 'unexpected Biology - Class 11 group meta');
});

test('renders "No NCERT chapters loaded yet." when the full list is empty', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody });
  mod.renderChapters([]);
  assert(tbody.innerHTML.includes('No NCERT chapters loaded yet.'));
});

console.log('\nrenderChapters: Subject/Class filter row');

test('Subject filter narrows to exactly that subject\'s groups', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody, chapterFilterSubject: fakeSelect('Biology'), chapterFilterClass: fakeSelect('All') });
  mod.renderChapters(syntheticChapters());
  assert.deepStrictEqual(groupHeaderTitles(tbody.innerHTML), ['Biology - Class 11']);
  assert.deepStrictEqual(renderedChapterOrder(tbody.innerHTML), ['Newest Biology 11', 'Older Biology 11']);
});

test('Class filter narrows to exactly that class\'s groups across subjects', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody, chapterFilterSubject: fakeSelect('All'), chapterFilterClass: fakeSelect('12') });
  mod.renderChapters(syntheticChapters());
  assert.deepStrictEqual(groupHeaderTitles(tbody.innerHTML), ['Physics - Class 12', 'Chemistry - Class 12']);
});

test('Subject + Class filters combine (AND, not OR)', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody, chapterFilterSubject: fakeSelect('Physics'), chapterFilterClass: fakeSelect('12') });
  mod.renderChapters(syntheticChapters());
  assert.deepStrictEqual(groupHeaderTitles(tbody.innerHTML), ['Physics - Class 12']);
  assert.deepStrictEqual(renderedChapterOrder(tbody.innerHTML), ['Oldest Physics 12']);
});

test('renders "No chapters match this filter." when a filter excludes everything but the list is non-empty', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody, chapterFilterSubject: fakeSelect('Chemistry'), chapterFilterClass: fakeSelect('11') });
  mod.renderChapters(syntheticChapters());
  assert(tbody.innerHTML.includes('No chapters match this filter.'));
  assert(!tbody.innerHTML.includes('No NCERT chapters loaded yet.'));
});

test('missing filter <select> elements default to "All" (initial load before they exist)', () => {
  const tbody = fakeTbody();
  const mod = makeModule({ chaptersTableBody: tbody }); // no chapterFilterSubject/Class at all
  mod.renderChapters(syntheticChapters());
  assert.strictEqual(groupHeaderTitles(tbody.innerHTML).length, 4);
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
