// Tests for admin-ncert-content.html's renderFlagsBox -- the fix for the reported bug "the Save
// all button does not save the chapter": /chapter/save-all (and /chapter/edit, and the initial
// chapter-detail load) never actually gate anything on validate_sections flags, but this function
// used to show the exact same "Structural validation failed -- Apply/Save is disabled until this
// is fixed" wording for those too, reused verbatim from the one place (the upload-preview Apply
// button) that really is flag-gated. An admin who saved successfully and was told in the same
// breath that saving was "disabled" had no way to tell their edit actually went through -- see
// each call site's own comment in admin-ncert-content.html for which ones are genuinely gated
// (blocking, the default) and which never were (blocking: false).
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-draft-restore.js.
//
// Run with: node test-ncert-content-flags-box.js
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
  'could not locate renderFlagsBox in admin-ncert-content.html -- did the surrounding markers move?');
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

function render(flags, blocking) {
  const el = fakeEl();
  const sandbox = {
    document: { getElementById: (id) => (id === 'box' ? el : fakeEl()) },
    escapeHtml,
  };
  vm.createContext(sandbox);
  vm.runInContext(source + '\nthis.renderFlagsBox = renderFlagsBox;', sandbox);
  if (blocking === undefined) sandbox.renderFlagsBox('box', flags);
  else sandbox.renderFlagsBox('box', flags, blocking);
  return el;
}

console.log('No flags: box is always hidden, regardless of blocking');
{
  test('empty array, blocking default', () => {
    const el = render([]);
    assert.strictEqual(el.style.display, 'none');
    assert.strictEqual(el.innerHTML, '');
  });
  test('null, blocking: false', () => {
    const el = render(null, false);
    assert.strictEqual(el.style.display, 'none');
  });
}

console.log('\nblocking (default/true) -- the upload-preview Apply flow, genuinely gated');
{
  test('shows the "disabled" wording', () => {
    const el = render(['only 2 heading(s) found (minimum 3)']);
    assert.strictEqual(el.style.display, 'block');
    assert.ok(el.innerHTML.includes('Apply/Save is disabled until this is fixed'), el.innerHTML);
    assert.ok(el.innerHTML.includes('Edit a section below to fix it.'), el.innerHTML);
  });
  test('lists every flag as its own <li>, escaped', () => {
    const el = render(['first <bad> flag', 'second flag']);
    assert.ok(el.innerHTML.includes('<li>first &lt;bad&gt; flag</li>'), el.innerHTML);
    assert.ok(el.innerHTML.includes('<li>second flag</li>'), el.innerHTML);
  });
}

console.log('\nblocking: false -- Save all (chapter and manual editors), never actually gated');
{
  test('never says "disabled"', () => {
    const el = render(['duplicate heading(s): 9.1 One'], false);
    assert.strictEqual(el.style.display, 'block');
    assert.ok(!el.innerHTML.toLowerCase().includes('disabled'), el.innerHTML);
  });
  test('says it was saved anyway', () => {
    const el = render(['duplicate heading(s): 9.1 One'], false);
    assert.ok(el.innerHTML.toLowerCase().includes('saved'), el.innerHTML);
  });
  test('still lists every actual flag', () => {
    const el = render(['flag one', 'flag two'], false);
    assert.ok(el.innerHTML.includes('<li>flag one</li>'), el.innerHTML);
    assert.ok(el.innerHTML.includes('<li>flag two</li>'), el.innerHTML);
  });
  test('never shows the blocking-only "Edit a section below to fix it." line', () => {
    const el = render(['flag one'], false);
    assert.ok(!el.innerHTML.includes('Edit a section below to fix it.'), el.innerHTML);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
if (failed) process.exit(1);
