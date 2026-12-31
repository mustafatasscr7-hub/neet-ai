// Unit tests for chat.html's GET /shares cache/backoff (refreshShareList and friends).
//
// Regression test for a real incident (Sentry: one account's GET /shares hit 429 nineteen times
// over ~13 minutes): a failed fetch never updated shareListLastFetchedAt (that only moves on
// success), so until the FIRST ever call succeeded, shareListEverLoaded stayed false and the
// "already fresh enough" throttle (gated on shareListEverLoaded) never engaged -- every hover/
// focus/chat-switch in between fired a brand new, un-throttled request.
//
// Same no-framework convention as test-error-formatter.js: extracts the real block out of
// chat.html via Node's `vm` module (by the marker comments around it) and runs it against a fake
// client/fetch/Date, so this is the actual shipped logic, not a re-implementation of it.
//
// Run with: node test-chat-shares-backoff.js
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

// chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
// tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
// marker below still finds the same text it always did.
const HTML = require('./test-html-helpers').readChatHtmlCombined(__dirname);
const SOURCE = extractBlock(
  HTML,
  '// ---------- Share status cache: instant Share popover, no loading spinner once warm ----------',
  'async function refreshInvitesForChat(chatId) {'
);

// Fresh module per test: load() returns a sandbox whose clock and fetch responses the test
// controls, plus the real extracted functions to call.
function load() {
  const calls = []; // { url, opts }
  let nextResponses = []; // shift()ed one per fetch call; each a function returning a response
  let now = 1_000_000_000_000; // arbitrary fixed start -- real wall-clock time would make a
  // flaky test out of anything timing-dependent, which this whole file is about.

  const sandbox = {};
  sandbox.window = { __sentryCaptureHandled: null };
  sandbox.API_BASE = 'https://test-api.example'; // a real outer-scope const in chat.html, missing once this block is extracted alone
  sandbox.client = {
    auth: { getSession: async () => ({ data: { session: { access_token: 'tok' } } }) },
  };
  sandbox.fetch = async (url, opts) => {
    calls.push({ url, opts });
    const make = nextResponses.shift();
    if (!make) throw new Error('test bug: no mock response queued for this fetch call');
    return make();
  };
  sandbox.console = console;
  vm.createContext(sandbox);
  // Date.now() is called bare inside the extracted code -- override the sandbox realm's own
  // Date, not the outer Node process's, so nothing here depends on real wall-clock timing.
  vm.runInContext('Date.now = () => __now;', sandbox);
  Object.defineProperty(sandbox, '__now', { get: () => now });
  vm.runInContext(SOURCE, sandbox, { filename: 'chat.html (extracted share-cache block)' });

  return {
    calls,
    advance(ms) { now += ms; },
    queueOk(shares) { nextResponses.push(() => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => ({ shares: shares || [] }) })); },
    queue429(retryAfterSeconds) {
      nextResponses.push(() => ({
        ok: false, status: 429,
        headers: { get: (name) => (name === 'Retry-After' && retryAfterSeconds != null ? String(retryAfterSeconds) : null) },
        json: async () => ({ error: 'rate limited' }),
      }));
    },
    queueThrow(err) {
      nextResponses.push(() => { throw err; });
    },
    refreshShareList: (force) => vm.runInContext('refreshShareList', sandbox)(force),
    shareListEverLoaded: () => vm.runInContext('shareListEverLoaded', sandbox),
  };
}

let passed = 0, failed = 0;
async function test(name, fn) {
  try {
    await fn();
    passed++;
    console.log(`  ok - ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL - ${name}`);
    console.log('    ' + e.message);
  }
}

(async () => {
  console.log('The original bug: a failed first call used to be retried on every single trigger');
  await test('before the fix this would have been N calls for N triggers -- now a 429 is followed by backoff, not an immediate retry', async () => {
    const m = load();
    m.queue429();
    await m.refreshShareList(false); // simulates the idle-time prefetch's first-ever call, failing
    assert.strictEqual(m.calls.length, 1);
    // Immediately after, more hover/focus/chat-switch triggers (all force=false, all within the
    // same instant) must NOT fire new requests -- this is exactly the un-throttled-retry bug.
    await m.refreshShareList(false);
    await m.refreshShareList(false);
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 1, 'no new request should have fired while backing off');
  });

  console.log('\nBackoff after a failure');
  await test('a 429 with no Retry-After backs off for at least 2x the normal refresh window', async () => {
    const m = load();
    m.queue429();
    await m.refreshShareList(false);
    m.advance(10_000); // past the normal 8s "fresh enough" throttle, but not past a real backoff
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 1, 'still backing off 10s after a 429 with no Retry-After');
  });
  await test('a 429 WITH Retry-After honors that exact value instead of guessing', async () => {
    const m = load();
    m.queue429(5); // Retry-After: 5
    await m.refreshShareList(false);
    m.advance(4_000);
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 1, 'must not retry before the server-given Retry-After elapses');
    m.advance(2_000); // now 6s since the 429, past the 5s Retry-After
    m.queueOk([]);
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 2, 'should retry once Retry-After has elapsed');
  });
  await test('`force` does not bypass an active backoff -- a server-imposed cooldown wins', async () => {
    const m = load();
    m.queue429();
    await m.refreshShareList(false);
    await m.refreshShareList(true); // e.g. scheduleShareListPrefetch's own force=true call
    assert.strictEqual(m.calls.length, 1, 'force must not ignore a live backoff window');
  });
  await test('repeated failures double the backoff each time (capped), not a fixed wait', async () => {
    const m = load();
    m.queue429();
    await m.refreshShareList(false); // backoff #1: 16s (2x the 8s refresh window)
    m.advance(16_000);
    m.queue429();
    await m.refreshShareList(false); // backoff #2: should be longer than 16s this time
    m.advance(16_000); // same wait as last time -- should NOT be enough now
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 2, 'the second backoff must be longer than the first (16s should not be enough this time)');
  });

  console.log('\nRecovery');
  await test('a success resets the backoff back to zero -- the next failure starts small again', async () => {
    const m = load();
    m.queue429();
    await m.refreshShareList(false);
    m.advance(5 * 60 * 1000 + 1); // well past even the max backoff
    m.queueOk([]);
    await m.refreshShareList(false); // succeeds
    assert.strictEqual(m.calls.length, 2);
    assert.strictEqual(m.shareListEverLoaded(), true);
    // Immediately after a success, the normal (not backoff) throttle still applies.
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 2, 'the normal post-success throttle should still suppress this one');
  });

  console.log('\nNetwork-level failure (fetch itself throws) backs off the same as a bad status');
  await test('a thrown fetch error also sets a backoff, not an infinite tight retry', async () => {
    const m = load();
    m.queueThrow(new TypeError('Failed to fetch'));
    await m.refreshShareList(false); // the mocked fetch throws -- exercises the catch path
    assert.strictEqual(m.calls.length, 1);
    m.advance(5_000); // well under the backoff this should have set
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 1, 'no retry yet -- still backing off from the thrown error');
    m.advance(16_000);
    m.queueOk([]);
    await m.refreshShareList(false);
    assert.strictEqual(m.calls.length, 2, 'should retry once the backoff window has passed');
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
