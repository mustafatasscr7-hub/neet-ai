// Tests for admin-dashboard.html's "Usage & Cost" tab Failed / Fail rate / Last failure columns
// (ucFailureRateClass/ucFormatFailed/ucFormatFailureRate/ucFormatLastFailure, plus
// ucRenderProviderTable/ucRenderEndpointTable rendering them alongside the existing columns).
// Covers: the color thresholds (neutral < 2%, amber 2-<5%, red >= 5%), the missing-status-column
// fallback (null fields render as "-", never "0" or "none" -- those mean something different),
// "none" for a row that really did have zero failures, and that the pre-existing columns
// (Calls/In/Out/Cached/Cost/Fallback/Capped for providers; Calls/In/Out/Cost for endpoints)
// still render correctly once the three new columns are added.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-ncert-content-card-save.js/test-usage-reset-formatter.js -- no copy-pasted duplicate of
// the rendering logic to drift out of sync with the real file. Fully offline: no fetch, no
// Supabase, no admin key.
//
// Run with: node test-admin-dashboard-failed-calls.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-dashboard.html'), 'utf8');
const startMarker = '    function ucRupeeRate() {';
const endMarker = '    function ucRenderUsersPanel(users) {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
  'could not locate the Usage & Cost render block in admin-dashboard.html -- did the surrounding markers move?');
const block = html.slice(startIdx, endIdx);

function fakeDocument() {
  const els = {};
  return {
    els,
    getElementById(id) {
      if (!els[id]) els[id] = { value: '', innerHTML: '', textContent: '' };
      return els[id];
    },
  };
}

function escapeHtml(str) {
  if (str == null) return '';
  return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Each call gets its own sandbox/document -- ucRenderProviderTable/ucRenderEndpointTable always
// target a fixed element id, so a shared instance across tests would let one test's rendered
// HTML leak into the next.
function loadModule() {
  const fakeDoc = fakeDocument();
  const sandbox = { console, Math, Number, String, Array, Date, JSON, document: fakeDoc, escapeHtml };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${block}\nreturn { ucFailureRateClass, ucFormatFailed, ucFormatFailureRate, ucFormatLastFailure, ucRenderProviderTable, ucRenderEndpointTable, formatCost, formatTokens }; })()`;
  const fns = vm.runInContext(wrapped, sandbox, { filename: 'admin-dashboard.html (extracted Usage & Cost render block)' });
  fns._els = fakeDoc.els;
  return fns;
}

const mod = loadModule();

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

console.log('=== ucFailureRateClass: color thresholds (neutral < 2%, amber 2-<5%, red >= 5%) ===');
test('null (status column missing) -> no color class', () => {
  assert.strictEqual(mod.ucFailureRateClass(null), '');
});
test('undefined -> no color class', () => {
  assert.strictEqual(mod.ucFailureRateClass(undefined), '');
});
test('0% -> neutral', () => { assert.strictEqual(mod.ucFailureRateClass(0), ''); });
test('1.9% -> still neutral, just under the amber threshold', () => {
  assert.strictEqual(mod.ucFailureRateClass(1.9), '');
});
test('exactly 2.0% -> amber (threshold is inclusive)', () => {
  assert.strictEqual(mod.ucFailureRateClass(2.0), 'uc-fail-warn');
});
test('4.9% -> still amber, just under the red threshold', () => {
  assert.strictEqual(mod.ucFailureRateClass(4.9), 'uc-fail-warn');
});
test('exactly 5.0% -> red (threshold is inclusive)', () => {
  assert.strictEqual(mod.ucFailureRateClass(5.0), 'uc-fail-danger');
});
test('100% -> red', () => { assert.strictEqual(mod.ucFailureRateClass(100), 'uc-fail-danger'); });

console.log('\n=== ucFormatFailed / ucFormatFailureRate: "-" only for the missing-column case ===');
test('failed null -> "-"', () => { assert.strictEqual(mod.ucFormatFailed({ failed: null }), '–'); });
test('failed 0 -> "0", not "-"', () => { assert.strictEqual(mod.ucFormatFailed({ failed: 0 }), '0'); });
test('failed 5 -> "5"', () => { assert.strictEqual(mod.ucFormatFailed({ failed: 5 }), '5'); });
test('rate null -> "-"', () => { assert.strictEqual(mod.ucFormatFailureRate(null), '–'); });
test('rate 0 -> "0.0%", not "-" (there were attempts, none failed)', () => {
  assert.strictEqual(mod.ucFormatFailureRate(0), '0.0%');
});
test('rate 6.3 -> "6.3%" (one decimal)', () => { assert.strictEqual(mod.ucFormatFailureRate(6.3), '6.3%'); });

console.log('\n=== ucFormatLastFailure: "-" (unavailable) vs "none" (really zero) vs a real failure ===');
test('failed null (missing status column) -> "-"', () => {
  assert.strictEqual(mod.ucFormatLastFailure({ failed: null, last_failure_at: null, last_failure_type: null }), '–');
});
test('failed 0 -> "none"', () => {
  assert.strictEqual(mod.ucFormatLastFailure({ failed: 0, last_failure_at: null, last_failure_type: null }), 'none');
});
test('a real failure includes the error type', () => {
  const out = mod.ucFormatLastFailure({ failed: 2, last_failure_at: '2026-12-30T10:15:00+00:00', last_failure_type: 'TimeoutError' });
  assert.ok(out.includes('TimeoutError'), `expected the error type in: ${out}`);
  assert.notStrictEqual(out, 'none');
  assert.notStrictEqual(out, '–');
});
test('a missing error type falls back to "error", not a blank', () => {
  const out = mod.ucFormatLastFailure({ failed: 1, last_failure_at: '2026-12-30T10:15:00+00:00', last_failure_type: null });
  assert.ok(out.includes('error'), `expected a fallback label in: ${out}`);
});
test('the error type is HTML-escaped', () => {
  const out = mod.ucFormatLastFailure({ failed: 1, last_failure_at: '2026-12-30T10:15:00+00:00', last_failure_type: '<b>X</b>' });
  assert.ok(!out.includes('<b>'), `expected escaped markup, got: ${out}`);
  assert.ok(out.includes('&lt;b&gt;'), `expected escaped markup, got: ${out}`);
});

console.log('\n=== ucRenderProviderTable: new columns alongside the existing ones, mix of ok/failed/fallback rows ===');
const PROVIDER_ROWS = [
  { provider: 'deepseek-flash', calls: 30, input_tokens: 1500, output_tokens: 700, cache_hit_tokens: 100,
    cost: 0.12, peak_count: 5, output_capped_count: 1,
    failed: 2, failure_rate: 6.3, last_failure_at: '2026-12-30T10:15:00+00:00', last_failure_type: 'TimeoutError' },
  { provider: 'qwen-flash', calls: 10, input_tokens: 500, output_tokens: 300, cache_hit_tokens: 100,
    cost: 0.08, peak_count: 10, output_capped_count: 0,
    failed: 0, failure_rate: 0.0, last_failure_at: null, last_failure_type: null },
  // Pre-migration row: the status column doesn't exist yet in this environment.
  { provider: 'gemini-3.5-flash-lite', calls: 12, input_tokens: 600, output_tokens: 300, cache_hit_tokens: 0,
    cost: 0.03, peak_count: 0, output_capped_count: 0,
    failed: null, failure_rate: null, last_failure_at: null, last_failure_type: null },
];

test('header row has the 3 new columns alongside every existing one', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ rows: PROVIDER_ROWS });
  const out = m._els['ucProviderTable'].innerHTML;
  for (const h of ['Provider / model', 'Calls', 'In', 'Out', 'Cached', 'Cost', 'Fallback', 'Capped', 'Failed', 'Fail rate', 'Last failure']) {
    assert.ok(out.includes(`<th>${h}</th>`), `missing header "${h}" in:\n${out}`);
  }
});

test('existing columns (Calls/In/Out/Cached/Cost/Fallback/Capped) are unchanged by the new ones', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ rows: PROVIDER_ROWS });
  const out = m._els['ucProviderTable'].innerHTML;
  // deepseek-flash: calls=30, 5/30 peak -> Fallback 17%, 1/30 capped -> Capped 3%.
  assert.ok(out.includes('<td>deepseek-flash</td><td>30</td><td>1.5K</td><td>700</td><td>100</td>'),
    `provider/calls/in/out/cached cells wrong in:\n${out}`);
  assert.ok(/<td>17%<\/td><td>3%<\/td>/.test(out), `fallback/capped % cells wrong in:\n${out}`);
});

test('mixed row: failed count, red fail-rate cell (6.3% >= 5%), and a real last-failure', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ rows: PROVIDER_ROWS });
  const out = m._els['ucProviderTable'].innerHTML;
  assert.ok(out.includes('<td>2</td><td class="uc-fail-danger">6.3%</td>'), `deepseek-flash failed/rate cells wrong in:\n${out}`);
  assert.ok(out.includes('TimeoutError'), `expected the last-failure error type in:\n${out}`);
});

test('fallback-provider row with zero real failures: "0" and "none", not "-"', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ rows: PROVIDER_ROWS });
  const out = m._els['ucProviderTable'].innerHTML;
  assert.ok(out.includes('<td>qwen-flash</td>'), out);
  assert.ok(/qwen-flash[\s\S]*?<td>0<\/td><td class="">0\.0%<\/td><td class="uc-last-failure">none<\/td>/.test(out),
    `qwen-flash failed/rate/last-failure cells wrong in:\n${out}`);
});

test('missing-status-column row: "-" for failed/rate/last-failure, Calls/Cost still shown', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ rows: PROVIDER_ROWS });
  const out = m._els['ucProviderTable'].innerHTML;
  assert.ok(out.includes('<td>gemini-3.5-flash-lite</td><td>12</td>'), `calls still shown in:\n${out}`);
  assert.ok(/gemini-3\.5-flash-lite[\s\S]*?<td>–<\/td><td class="">–<\/td><td class="uc-last-failure">–<\/td>/.test(out),
    `expected "-" for failed/rate/last-failure in:\n${out}`);
});

test('empty rows still render "No calls in this range" (regression check)', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ rows: [] });
  assert.ok(m._els['ucProviderTable'].innerHTML.includes('No calls in this range'));
});

test('unavailable (SQL not run) still renders the pre-existing message', () => {
  const m = loadModule();
  m.ucRenderProviderTable({ available: false });
  assert.ok(m._els['ucProviderTable'].innerHTML.includes('Not available yet'));
});

console.log('\n=== ucRenderEndpointTable: same 3 new columns, same behavior ===');
const ENDPOINT_ROWS = [
  { endpoint: '/chat', calls: 35, input_tokens: 1800, output_tokens: 900, cost: 0.18,
    failed: 1, failure_rate: 2.8, last_failure_at: '2026-12-30T09:00:00+00:00', last_failure_type: 'APIError' },
  { endpoint: '/solve', calls: 20, input_tokens: 900, output_tokens: 400, cost: 0.09,
    failed: null, failure_rate: null, last_failure_at: null, last_failure_type: null },
];

test('endpoint header row has the 3 new columns', () => {
  const m = loadModule();
  m.ucRenderEndpointTable({ rows: ENDPOINT_ROWS });
  const out = m._els['ucEndpointTable'].innerHTML;
  for (const h of ['Endpoint', 'Calls', 'In', 'Out', 'Cost', 'Failed', 'Fail rate', 'Last failure']) {
    assert.ok(out.includes(`<th>${h}</th>`), `missing header "${h}" in:\n${out}`);
  }
});

test('/chat: 2.8% is amber (2-<5%), with its error type shown', () => {
  const m = loadModule();
  m.ucRenderEndpointTable({ rows: ENDPOINT_ROWS });
  const out = m._els['ucEndpointTable'].innerHTML;
  assert.ok(out.includes('<td>/chat</td><td>35</td>'), `existing columns wrong in:\n${out}`);
  assert.ok(out.includes('<td>1</td><td class="uc-fail-warn">2.8%</td>'), `/chat failed/rate cells wrong in:\n${out}`);
  assert.ok(out.includes('APIError'), out);
});

test('/solve: missing-column row renders "-", not "0"', () => {
  const m = loadModule();
  m.ucRenderEndpointTable({ rows: ENDPOINT_ROWS });
  const out = m._els['ucEndpointTable'].innerHTML;
  assert.ok(/\/solve[\s\S]*?<td>–<\/td><td class="">–<\/td><td class="uc-last-failure">–<\/td>/.test(out),
    `expected "-" for /solve's failed/rate/last-failure in:\n${out}`);
});

console.log('\n' + `${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
