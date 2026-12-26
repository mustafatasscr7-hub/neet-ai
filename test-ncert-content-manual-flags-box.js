// Tests for admin-ncert-content.html's renderManualFlagsBox -- the "New chapter (manual)" editor's
// own flags box. A section under MIN_SECTION_WORDS words is now a warning there, not a block (the
// chapter still saves -- see ncert_ingest_core.py's short_section_headings/validate_sections'
// short_sections_warn_only param and /admin/ncert-content/chapter/create's own comment). Every
// other structural flag (duplicate heading, too few headings, an empty section, ...) still blocks
// exactly as before; this box can show a blocking flag and the short-section warning at once.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-flags-box.js.
//
// Run with: node test-ncert-content-manual-flags-box.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-ncert-content.html'), 'utf8');
const startMarker = '  function renderFlagsBox(elId, flags, blocking = true) {';
const endMarker = '// Every section carries _dirty/_origHeading/_origText';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
  'could not locate renderManualFlagsBox in admin-ncert-content.html -- did the surrounding markers move?');
const source = html.slice(startIdx, endIdx);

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

function fakeEl() { return { style: {}, innerHTML: '' }; }

function escapeHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function render(flags, shortSections) {
  const el = fakeEl();
  const sandbox = {
    document: { getElementById: (id) => (id === 'box' ? el : fakeEl()) },
    escapeHtml,
    NCERT_MIN_SECTION_WORDS: 3,
  };
  vm.createContext(sandbox);
  vm.runInContext(source + '\nthis.renderManualFlagsBox = renderManualFlagsBox;', sandbox);
  sandbox.renderManualFlagsBox('box', flags, shortSections);
  return el;
}

console.log('No flags and no short sections: box stays hidden');
{
  test('both empty arrays', () => {
    const el = render([], []);
    assert.strictEqual(el.style.display, 'none');
    assert.strictEqual(el.innerHTML, '');
  });
  test('both null/undefined', () => {
    const el = render(null, undefined);
    assert.strictEqual(el.style.display, 'none');
  });
}

console.log('\nOnly a short-section warning: never blocking, never says "disabled"');
{
  test('shows the warning wording and names the section', () => {
    const el = render([], ['9.1 One']);
    assert.strictEqual(el.style.display, 'block');
    assert.ok(el.innerHTML.includes('Warning: section(s) under 3 words: 9.1 One'), el.innerHTML);
    assert.ok(el.innerHTML.toLowerCase().includes('fix them when convenient'), el.innerHTML);
  });
  test('never says "disabled" or shows the Edit-a-section line', () => {
    const el = render([], ['9.1 One']);
    assert.ok(!el.innerHTML.toLowerCase().includes('disabled'), el.innerHTML);
    assert.ok(!el.innerHTML.includes('Edit a section below to fix it.'), el.innerHTML);
  });
  test('lists every short section together, escaped', () => {
    const el = render([], ['9.1 <bad>', '9.2 Two']);
    assert.ok(el.innerHTML.includes('9.1 &lt;bad&gt;, 9.2 Two'), el.innerHTML);
  });
}

console.log('\nOnly a blocking flag: still shows the "disabled" wording exactly as before');
{
  test('shows the disabled wording and the <li> list', () => {
    const el = render(['duplicate heading(s): 9.1 One'], []);
    assert.strictEqual(el.style.display, 'block');
    assert.ok(el.innerHTML.includes('Apply/Save is disabled until this is fixed'), el.innerHTML);
    assert.ok(el.innerHTML.includes('<li>duplicate heading(s): 9.1 One</li>'), el.innerHTML);
    assert.ok(el.innerHTML.includes('Edit a section below to fix it.'), el.innerHTML);
  });
  test('no warning text when there are no short sections', () => {
    const el = render(['duplicate heading(s): 9.1 One'], []);
    assert.ok(!el.innerHTML.toLowerCase().includes('warning'), el.innerHTML);
  });
}

console.log('\nBoth at once: a blocking flag and a short-section warning show together');
{
  test('shows both the disabled block and the warning', () => {
    const el = render(['duplicate heading(s): 9.1 One'], ['9.2 Two']);
    assert.ok(el.innerHTML.includes('Apply/Save is disabled until this is fixed'), el.innerHTML);
    assert.ok(el.innerHTML.includes('Warning: section(s) under 3 words: 9.2 Two'), el.innerHTML);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) process.exit(1);
