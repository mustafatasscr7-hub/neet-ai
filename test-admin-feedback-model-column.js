// Tests for admin-dashboard.html's Feedback tab model column/filter (the admin-side half of the
// feedback-model-attribution fix): each row in the Answer ratings list now shows which
// provider/model produced the rated answer (or "Unknown" when response_feedback.model is null --
// an older row, or one the fallback inference couldn't match), and GET /admin/feedback accepts a
// `model` filter alongside rating/reviewed/dates.
//
// Extracted straight out of the real HTML via Node's vm module, same pattern as
// test-admin-dashboard-failed-calls.js -- no copy-pasted duplicate of the rendering logic to drift
// out of sync with the real file. Fully offline: no fetch, no Supabase, no admin key.
//
// Run with: node test-admin-feedback-model-column.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'admin-dashboard.html'), 'utf8');
const startMarker = '    const FB_ICONS = {';
const endMarker = '    function fbRenderDetail() {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
  'could not locate the Feedback-tab list render block in admin-dashboard.html -- did the surrounding markers move?');
const block = html.slice(startIdx, endIdx);

function escapeHtml(str) {
  if (str == null) return '';
  return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fakeDocument() {
  const els = {};
  const fakeEl = () => ({ innerHTML: '', onclick: null, querySelectorAll: () => [] });
  return {
    els,
    getElementById(id) {
      if (!els[id]) els[id] = fakeEl();
      return els[id];
    },
    querySelectorAll() { return []; },
  };
}

// Each call gets its own sandbox/document/fbState -- fbRenderList always targets a fixed element
// id and reads the shared fbState object, so one test's state must never leak into the next.
function loadModule(items) {
  const fakeDoc = fakeDocument();
  const sandbox = {
    console, Math, String, Array, Date, JSON, document: fakeDoc, escapeHtml,
    katex: { renderToString: () => '' }, DOMPurify: { sanitize: (s) => s }, marked: { parse: (s) => s },
    addFracSpacing: (s) => s, renderMathInText: (s) => s, loadFeedback: () => {},
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${block}\n fbState.items = ${JSON.stringify(items)}; fbState.total = fbState.items.length; return { fbRenderList, fbState }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'admin-dashboard.html (extracted Feedback list render block)' });
  mod.getList = () => fakeDoc.els.fbList;
  return mod;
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

const BASE_ITEM = { id: 'fb-1', rating: 'down', question_text: 'why is the sky blue', created_at: '2026-12-31T00:00:00Z', reviewed: false };

test('a null model renders as "Unknown" in the row list', () => {
  const mod = loadModule([{ ...BASE_ITEM, model: null }]);
  mod.fbRenderList();
  assert.ok(mod.getList().innerHTML.includes('fb-row-model">Unknown<'), mod.getList().innerHTML);
});

test('a recognized model renders its human label, not the raw provider string', () => {
  const mod = loadModule([{ ...BASE_ITEM, model: 'deepseek-flash' }]);
  mod.fbRenderList();
  assert.ok(mod.getList().innerHTML.includes('fb-row-model">DeepSeek Flash<'), mod.getList().innerHTML);
  assert.ok(!mod.getList().innerHTML.includes('>deepseek-flash<'));
});

test('the "cached" sentinel renders a human label too, not the raw sentinel', () => {
  const mod = loadModule([{ ...BASE_ITEM, model: 'cached' }]);
  mod.fbRenderList();
  assert.ok(mod.getList().innerHTML.includes('fb-row-model">Shared cache<'), mod.getList().innerHTML);
});

test('an unrecognized-but-non-null model string still renders (defensive, never blank)', () => {
  const mod = loadModule([{ ...BASE_ITEM, model: 'some-future-provider' }]);
  mod.fbRenderList();
  assert.ok(mod.getList().innerHTML.includes('fb-row-model">some-future-provider<'), mod.getList().innerHTML);
});

test('an empty item list never crashes and shows the empty state, not a stale model tag', () => {
  const mod = loadModule([]);
  mod.fbRenderList();
  assert.ok(mod.getList().innerHTML.includes('No ratings match these filters.'));
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
