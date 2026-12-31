// Unit tests for admin-dashboard.html's "Questions without embedding" counter and its
// "Fill now" button (loadStats -> loadEmbeddingStatus, fillMissingEmbeddings). Run with:
// node test-pyq-embeddings-dashboard.js
//
// Same no-jsdom, extract-the-real-source-via-vm convention as the rest of this repo's JS tests
// (e.g. test-chat-sync-client.js) -- no copy-pasted duplicate of the real functions to drift out
// of sync with admin-dashboard.html. authHeaders/logout aren't part of the extracted block (the
// real logout() touches gate/password DOM this test has no reason to fake); stubs are supplied
// instead and asserted on directly.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-dashboard.html'), 'utf8');
const startMarker = '    async function loadStats() {';
const endMarker = '    async function onSubjectChange() {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
  'could not locate loadStats/loadEmbeddingStatus/fillMissingEmbeddings in admin-dashboard.html -- did the surrounding markers move?');
const source = html.slice(startIdx, endIdx);

// The CSS carries the counter's own id + the Fill-now button's id -- a quick check that the
// markup this test drives against still actually exists in the real page (catches the id being
// renamed in one place but not the other).
assert(html.includes('id="statMissingEmbedding"'), 'statMissingEmbedding counter element missing from admin-dashboard.html');
assert(html.includes('id="fillEmbeddingsBtn"'), 'fillEmbeddingsBtn button missing from admin-dashboard.html');

function fakeEl() {
  return { textContent: '', disabled: false };
}

function makeModule({ fetchImpl }) {
  const calls = { fetch: [], logoutCalls: 0 };
  const els = { statMissingEmbedding: fakeEl(), fillEmbeddingsBtn: fakeEl() };
  const sandbox = {
    console,
    document: { getElementById(id) { return els[id] || fakeEl(); } },
    fetch(url, opts) { calls.fetch.push({ url, opts }); return fetchImpl(url, opts); },
    authHeaders() { return { 'X-Admin-Key': 'test-admin-key' }; },
    logout() { calls.logoutCalls++; },
    API_BASE: 'https://api.test',
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${source}\nreturn { loadStats, loadEmbeddingStatus, fillMissingEmbeddings }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-dashboard.html (extracted embeddings-counter block)' });
  return { mod, els, calls };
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
  console.log('loadEmbeddingStatus: renders missing_total into the counter');
  await test('renders the count from the status endpoint', async () => {
    const { mod, els, calls } = makeModule({
      fetchImpl: async () => ({ status: 200, json: async () => ({ missing_total: 42, missing_by_subject: { Physics: 20, Chemistry: 22, Biology: 0 } }) }),
    });
    await mod.loadEmbeddingStatus();
    assert.strictEqual(els.statMissingEmbedding.textContent, 42);
    assert(calls.fetch[0].url.includes('/admin/pyq-embeddings/status'), calls.fetch[0].url);
  });

  console.log('loadEmbeddingStatus: zero is a real value, not treated as missing (?? not ||)');
  await test('renders 0, not the dash placeholder', async () => {
    const { mod, els } = makeModule({
      fetchImpl: async () => ({ status: 200, json: async () => ({ missing_total: 0 }) }),
    });
    await mod.loadEmbeddingStatus();
    assert.strictEqual(els.statMissingEmbedding.textContent, 0);
  });

  console.log('loadEmbeddingStatus: a 401 logs out instead of rendering stale/wrong data');
  await test('calls logout() on 401 and leaves the counter untouched', async () => {
    const { mod, els, calls } = makeModule({
      fetchImpl: async () => ({ status: 401 }),
    });
    els.statMissingEmbedding.textContent = '–';
    await mod.loadEmbeddingStatus();
    assert.strictEqual(calls.logoutCalls, 1);
    assert.strictEqual(els.statMissingEmbedding.textContent, '–');
  });

  console.log('loadEmbeddingStatus: a network failure is swallowed, never throws');
  await test('does not throw when fetch rejects', async () => {
    const { mod } = makeModule({ fetchImpl: async () => { throw new Error('network down'); } });
    await mod.loadEmbeddingStatus(); // would throw out of the test if unhandled
  });

  console.log('fillMissingEmbeddings: disables the button, calls the backfill endpoint, refreshes, re-enables');
  await test('full fill-now round trip', async () => {
    const { mod, els, calls } = makeModule({
      fetchImpl: async (url) => {
        if (url.includes('/backfill')) return { status: 200, json: async () => ({ filled: 7, failed: 0, candidates: 7 }) };
        // The one status call fillMissingEmbeddings makes is the REFRESH after backfill, so this
        // is the post-fill count -- there is no separate "before" call in the real flow.
        return { status: 200, json: async () => ({ missing_total: 43 }) };
      },
    });
    await mod.fillMissingEmbeddings();
    assert.strictEqual(els.fillEmbeddingsBtn.disabled, false, 'button re-enabled after the call finishes');
    assert.strictEqual(els.fillEmbeddingsBtn.textContent, 'Fill now', 'button label restored');
    assert(calls.fetch.some(c => c.url.includes('/admin/pyq-embeddings/backfill') && c.opts.method === 'POST'), calls.fetch);
    assert.strictEqual(els.statMissingEmbedding.textContent, 43, 'counter refreshed from the post-fill status call');
  });

  console.log('fillMissingEmbeddings: a 401 during backfill logs out without crashing');
  await test('calls logout() on 401 from the backfill call itself', async () => {
    const { mod, calls } = makeModule({ fetchImpl: async () => ({ status: 401 }) });
    await mod.fillMissingEmbeddings();
    assert.strictEqual(calls.logoutCalls, 1);
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
