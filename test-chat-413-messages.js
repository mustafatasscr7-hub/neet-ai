// Unit tests for chat.html's chat413ErrorMessage (the message shown for a /chat 413 that isn't
// the PDF-plan-limit case) and the i18n keys it uses.
//
// Real end-to-end: loads the actual i18n.js (its real t()/localizeNum(), real TRANSLATIONS
// dictionary) together with the real chat413ErrorMessage extracted out of chat.html, in one
// shared vm context -- so this exercises the exact same translated strings a student would see,
// in both English and Hindi, not a re-implementation of either.
//
// Run with: node test-chat-413-messages.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

function extractBlock(html, startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block in chat.html -- did the surrounding comments move? (start=${startIdx}, end=${endIdx})`);
  return html.slice(startIdx, endIdx);
}

const I18N_SOURCE = fs.readFileSync(path.join(__dirname, 'i18n.js'), 'utf8');
// chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
// tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
// marker below still finds the same text it always did.
const CHAT_HTML = require('./test-html-helpers').readChatHtmlCombined(__dirname);
const MESSAGE_FN_SOURCE = extractBlock(
  CHAT_HTML,
  '// ---------------- /chat 413 message ----------------',
  '// Short, specific reason line for the error chip'
);

const HINDI_DIGITS = ['०', '१', '२', '३', '४', '५', '६', '७', '८', '९'];
function num(lang, n) {
  // Matches localizeNum's own Devanagari conversion, so an assertion can check for the actual
  // digits a Hindi-language student would see, not the raw ASCII ones.
  return lang === 'hi' ? String(n).replace(/[0-9]/g, (d) => HINDI_DIGITS[d]) : String(n);
}

function load(lang) {
  const sandbox = {};
  sandbox.window = sandbox;
  sandbox.localStorage = { getItem: (k) => (k === 'neet_lang' ? lang : null), setItem: () => {} };
  sandbox.document = {
    createElement: () => ({ textContent: '' }), head: { appendChild: () => {} }, documentElement: {},
    addEventListener: () => {}, removeEventListener: () => {},
  };
  sandbox.CustomEvent = function () {};
  sandbox.console = console;
  vm.createContext(sandbox);
  vm.runInContext(I18N_SOURCE + '\n' + MESSAGE_FN_SOURCE, sandbox, { filename: 'i18n.js + chat.html (extracted 413-message block)' });
  return sandbox;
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

for (const lang of ['en', 'hi']) {
  console.log(`\n=== lang=${lang} ===`);
  const sandbox = load(lang);
  const call = (detail) => vm.runInContext('chat413ErrorMessage', sandbox)(detail);

  test('a too-long doubt names both the actual length and the max, never a generic message', () => {
    const msg = call({ max_chars: 1000, length: 1234 });
    assert(msg.includes(num(lang, 1234)), msg);
    assert(msg.includes(num(lang, 1000)), msg);
    assert.notStrictEqual(msg, call({})); // must not fall back to the generic retry message
  });

  test('an unreadable PDF shows the dedicated translated message, not raw English server text', () => {
    const msg = call({ unreadable: true, message: 'This PDF could not be read. It may be corrupted or password-protected.' });
    if (lang === 'hi') {
      // The real bug this fixes: Hindi previously still saw the server's raw English text.
      assert(!/[A-Za-z]{4,}/.test(msg), `Hindi message still contains English words: ${msg}`);
    }
    assert(msg.length > 0);
  });

  test('too many images names the actual plan limit, not a generic retry message', () => {
    const msg = call({ max_images: 3, count: 5 });
    assert(msg.includes(num(lang, 3)), msg);
    assert.notStrictEqual(msg, call({}));
  });

  test('the raw request-body cap names the file size limit', () => {
    const msg = call({ request_too_large: true, max_file_mb: 20, max_mb: 28 });
    assert(msg.includes(num(lang, 20)), msg); // prefers max_file_mb over max_mb
  });

  test('request_too_large falls back to max_mb when max_file_mb is absent', () => {
    const msg = call({ request_too_large: true, max_mb: 28 });
    assert(msg.includes(num(lang, 28)), msg);
  });

  test('an unrecognized detail shape falls back to the generic retry message, never a blank/raw one', () => {
    const msg = call({});
    assert(msg.length > 0);
    assert.strictEqual(msg, call(undefined)); // detail=undefined is handled the same as {}
  });

  test('precedence: max_chars is checked before max_images/request_too_large even if several fields are somehow present', () => {
    const msg = call({ max_chars: 1000, length: 1234, max_images: 3, request_too_large: true });
    assert(msg.includes(num(lang, 1234)));
  });
}

console.log('\n=== i18n.js: pdfUnreadable / imageLimitReached exist in both languages ===');
test('both new keys exist in English', () => {
  const sandbox = load('en');
  const translations = vm.runInContext('TRANSLATIONS', sandbox);
  assert(typeof translations.chat.en.pdfUnreadable === 'string' && translations.chat.en.pdfUnreadable.length > 0);
  assert(typeof translations.chat.en.imageLimitReached === 'string' && translations.chat.en.imageLimitReached.length > 0);
});
test('both new keys exist in Hindi, not just English (no silent fallback)', () => {
  const sandbox = load('en');
  const translations = vm.runInContext('TRANSLATIONS', sandbox);
  assert(typeof translations.chat.hi.pdfUnreadable === 'string' && translations.chat.hi.pdfUnreadable.length > 0);
  assert(typeof translations.chat.hi.imageLimitReached === 'string' && translations.chat.hi.imageLimitReached.length > 0);
  // The Hindi string must actually look like Hindi, not be an accidental copy of the English one.
  assert.notStrictEqual(translations.chat.hi.pdfUnreadable, translations.chat.en.pdfUnreadable);
  assert.notStrictEqual(translations.chat.hi.imageLimitReached, translations.chat.en.imageLimitReached);
});
test('imageLimitReached carries the {max} placeholder in both languages', () => {
  const sandbox = load('en');
  const translations = vm.runInContext('TRANSLATIONS', sandbox);
  assert(translations.chat.en.imageLimitReached.includes('{max}'));
  assert(translations.chat.hi.imageLimitReached.includes('{max}'));
});
test('none of the site-text strings added for this fix use an em dash', () => {
  const sandbox = load('en');
  const translations = vm.runInContext('TRANSLATIONS', sandbox);
  for (const key of ['pdfUnreadable', 'imageLimitReached']) {
    assert(!translations.chat.en[key].includes('\u2014'), `chat.en.${key} contains an em dash`);
    assert(!translations.chat.hi[key].includes('\u2014'), `chat.hi.${key} contains an em dash`);
  }
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
