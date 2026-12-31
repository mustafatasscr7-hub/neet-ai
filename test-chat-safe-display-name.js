// Reproduces and guards against the "Cannot read properties of undefined (reading 'full_name')"
// console error seen on a staging account that signed up by email: Supabase does NOT guarantee
// session.user.user_metadata exists at all (an email signup with no profile fields ever set has
// none), but chat.html and sidebar.js both used to read user.user_metadata.full_name directly,
// with no optional chaining on user_metadata itself. Fixed by safeDisplayName (one copy per file
// -- see each file's own header comment on why they're not a shared module) -- never throws,
// and falls back to the part of the email before the @ (then the phone number, then the word
// "Student") instead of the raw full_name lookup.
//
// Run with: node test-chat-safe-display-name.js
// Same no-framework, vm-extraction convention as this repo's other test-chat-*.js files. No DOM
// needed at all here -- safeDisplayName is a pure function of the `user` object.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

function loadSafeDisplayName(filename) {
  // chat.html's big inline <script> block now lives in chat.app.js (see
  // tools/extract_chat_inline.py) -- stitched back in at the same position so the marker below
  // still finds the same text it always did. sidebar.js is untouched by that move.
  const src = filename === 'chat.html'
    ? require('./test-html-helpers').readChatHtmlCombined(__dirname)
    : fs.readFileSync(path.join(__dirname, filename), 'utf8');
  const startMarker = 'function safeDisplayName(user) {';
  const startIdx = src.indexOf(startMarker);
  assert(startIdx !== -1, `could not find safeDisplayName in ${filename} -- did it move/get renamed?`);
  // Body ends at the matching closing brace -- a simple depth count from the opening one found
  // just after startMarker is enough here (the function body itself has no nested braces).
  let depth = 0, i = src.indexOf('{', startIdx), end = -1;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert(end !== -1, `could not find the end of safeDisplayName in ${filename}`);
  const fnSource = src.slice(startIdx, end);
  const sandbox = { console };
  vm.createContext(sandbox);
  vm.runInContext(`${fnSource}\nthis.safeDisplayName = safeDisplayName;`, sandbox, { filename: `${filename} (extracted safeDisplayName)` });
  return sandbox.safeDisplayName;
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
    console.log('    ' + e.stack);
  }
}

function runSuite(label, safeDisplayName) {
  console.log(`\n${label}`);

  test('the exact repro: user_metadata is undefined entirely (email signup, no profile set) -- does not throw, falls back to the email name', () => {
    const user = { email: 'jane.doe@example.com' }; // no user_metadata key at all
    const name = safeDisplayName(user);
    assert.strictEqual(name, 'jane.doe', name);
  });

  test('user_metadata exists but is an empty object (no full_name key) -- same safe fallback', () => {
    const user = { user_metadata: {}, email: 'jane.doe@example.com' };
    assert.strictEqual(safeDisplayName(user), 'jane.doe');
  });

  test('user_metadata.full_name is null (explicitly cleared) -- falls back the same way', () => {
    const user = { user_metadata: { full_name: null }, email: 'jane.doe@example.com' };
    assert.strictEqual(safeDisplayName(user), 'jane.doe');
  });

  test('a real full_name IS used when present', () => {
    const user = { user_metadata: { full_name: 'Jane Doe' }, email: 'jane.doe@example.com' };
    assert.strictEqual(safeDisplayName(user), 'Jane Doe');
  });

  test('no email, but a phone (OTP/phone-only account) -- falls back to the phone number', () => {
    const user = { phone: '+911234567890' }; // no user_metadata, no email
    assert.strictEqual(safeDisplayName(user), '+911234567890');
  });

  test('nothing at all (no metadata, no email, no phone) -- falls back to the word "Student", never throws', () => {
    const user = {};
    assert.strictEqual(safeDisplayName(user), 'Student');
  });

  test('user itself is null/undefined -- defensive, never throws', () => {
    assert.strictEqual(safeDisplayName(null), 'Student');
    assert.strictEqual(safeDisplayName(undefined), 'Student');
  });

  test('an email with no local part before @ falls back to the raw email rather than an empty string', () => {
    const user = { email: '@example.com' };
    assert.strictEqual(safeDisplayName(user), '@example.com');
  });

  test('the result is always a non-empty string -- name[0].toUpperCase() (used right after this call at every real call site) is always safe', () => {
    for (const user of [{}, null, { email: 'a@b.com' }, { phone: '123' }, { user_metadata: { full_name: 'X' } }]) {
      const name = safeDisplayName(user);
      assert(typeof name === 'string' && name.length > 0, name);
      assert.doesNotThrow(() => name[0].toUpperCase());
    }
  });
}

runSuite('chat.html: safeDisplayName', loadSafeDisplayName('chat.html'));
runSuite('sidebar.js: safeDisplayName', loadSafeDisplayName('sidebar.js'));

console.log(`\nTOTAL: ${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
