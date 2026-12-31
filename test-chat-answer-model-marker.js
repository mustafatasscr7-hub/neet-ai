// Tests for chat.html's decodeAnswerModelMarker (the client-side half of the feedback-model-
// attribution fix): server.py now appends a trailing, never-rendered \u0000AIMODEL\u0000<base64>
// marker after a /chat answer, carrying whichever provider actually produced the visible text
// (or "cached" for a shared-answer-cache hit). This decodes it the same way the pre-existing
// RSUM/NCSEC/PDFINFO/CAPPED markers already do, out of the same shared trailer buffer.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-chat-sync-client.js -- no copy-pasted duplicate of the marker-parsing logic to drift out
// of sync with the real file. Fully offline: no fetch, no Supabase, no real stream.
//
// Run with: node test-chat-answer-model-marker.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

// chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
// tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
// marker below still finds the same text it always did.
const html = require('./test-html-helpers').readChatHtmlCombined(__dirname);
const startMarker = '        let inRunningSummaryMarker = false;';
const endMarker = '        // Writes a refreshed uri/expiry onto every message in requestConversation whose own .pdf';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
  'could not locate the trailer-marker decode block in chat.html -- did the surrounding markers move?');
const block = html.slice(startIdx, endIdx);

function loadModule() {
  const sandbox = { console, atob, TextDecoder, Uint8Array };
  vm.createContext(sandbox);
  const wrapped = `(function() {
    let fullText = '';
    ${block}
    return {
      appendToFullText,
      decodeAnswerModelMarker, decodeRunningSummaryMarker, decodeNcertSectionsMarker, decodeOutputCappedMarker,
      getFullText: () => fullText,
      getBuffer: () => runningSummaryMarkerBuffer,
      setBuffer: (v) => { runningSummaryMarkerBuffer = v; },
    };
  })()`;
  return vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted trailer-marker decode block)' });
}

function encodeMarker(tag, payload) {
  const b64 = Buffer.from(payload, 'utf8').toString('base64');
  return `\u0000${tag}\u0000${b64}\u0000`;
}

let passed = 0, failed = 0;
function test(name, fn) {
  try {
    fn();
    passed++;
    console.log(`  ok - ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL - ${name}\n    ${e.message}`);
  }
}

test('decodes a well-formed AIMODEL marker', () => {
  const mod = loadModule();
  mod.setBuffer(encodeMarker('AIMODEL', 'deepseek-flash'));
  assert.strictEqual(mod.decodeAnswerModelMarker(), 'deepseek-flash');
});

test('decodes the "cached" sentinel the same way as a real provider name', () => {
  const mod = loadModule();
  mod.setBuffer(encodeMarker('AIMODEL', 'cached'));
  assert.strictEqual(mod.decodeAnswerModelMarker(), 'cached');
});

test('returns null when no AIMODEL marker is present at all', () => {
  const mod = loadModule();
  mod.setBuffer(encodeMarker('RSUM', 'some running summary'));
  assert.strictEqual(mod.decodeAnswerModelMarker(), null);
});

test('returns null on an empty buffer (no trailer this turn)', () => {
  const mod = loadModule();
  mod.setBuffer('');
  assert.strictEqual(mod.decodeAnswerModelMarker(), null);
});

test('returns null on malformed base64 instead of throwing', () => {
  const mod = loadModule();
  mod.setBuffer('\u0000AIMODEL\u0000***not-base64***\u0000');
  assert.strictEqual(mod.decodeAnswerModelMarker(), null);
});

test('AIMODEL coexists with RSUM/NCSEC/CAPPED in the same trailer -- each decodes independently', () => {
  const mod = loadModule();
  const quotes = JSON.stringify([{ quote: 'x', citation: 'y' }]);
  mod.setBuffer(
    encodeMarker('NCSEC', quotes) +
    encodeMarker('RSUM', 'updated summary') +
    '\u0000CAPPED\u0000' +
    encodeMarker('AIMODEL', 'qwen-flash')
  );
  assert.strictEqual(mod.decodeAnswerModelMarker(), 'qwen-flash');
  assert.strictEqual(mod.decodeRunningSummaryMarker(), 'updated summary');
  // JSON.stringify compare, not deepStrictEqual -- the decoded array/object come from the vm
  // sandbox's own Array/Object realm, so a strict prototype check would fail despite being
  // structurally identical.
  assert.strictEqual(JSON.stringify(mod.decodeNcertSectionsMarker()), JSON.stringify([{ quote: 'x', citation: 'y' }]));
  assert.strictEqual(mod.decodeOutputCappedMarker(), true);
});

test('order does not matter -- AIMODEL emitted before RSUM still decodes correctly', () => {
  const mod = loadModule();
  mod.setBuffer(encodeMarker('AIMODEL', 'gemini-3.5-flash-lite') + encodeMarker('RSUM', 'summary'));
  assert.strictEqual(mod.decodeAnswerModelMarker(), 'gemini-3.5-flash-lite');
  assert.strictEqual(mod.decodeRunningSummaryMarker(), 'summary');
});

test('full round trip through appendToFullText: streamed chunks split mid-marker', () => {
  const mod = loadModule();
  // Simulates a real stream: answer text arrives first, then the NUL byte flips the buffer into
  // marker-accumulation mode (see appendToFullText's own comment), split across two chunks the
  // way a real network read could deliver them.
  mod.appendToFullText('The answer is 42.');
  mod.appendToFullText('\u0000AIMO');
  mod.appendToFullText('DEL\u0000ZGVlcHNlZWstZmxhc2g=\u0000'); // base64("deepseek-flash")
  assert.strictEqual(mod.getFullText(), 'The answer is 42.');
  assert.strictEqual(mod.decodeAnswerModelMarker(), 'deepseek-flash');
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
