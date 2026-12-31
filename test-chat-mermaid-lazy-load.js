// Unit tests for chat.html's on-demand mermaid loading (perf task 1): loadMermaid() injects the
// CDN script only when actually needed instead of on every page visit, renderMermaidBlocksIn
// awaits it before calling mermaid.initialize/render and never throws on a load failure, and the
// idle-time background warm-up is skipped on a metered/slow connection.
// Run with: node test-chat-mermaid-lazy-load.js
//
// No test framework/build step in this repo -- same vm-extraction convention as
// test-chat-ncert-figures.js etc. chat.html's big inline <script> now lives in chat.app.js (see
// tools/extract_chat_inline.py); readChatHtmlCombined() stitches it back in so the same marker
// strings still work.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');
const { readChatHtmlCombined } = require('./test-html-helpers');

const CHAT_HTML_RAW = fs.readFileSync(path.join(__dirname, 'chat.html'), 'utf8');
const html = readChatHtmlCombined(__dirname);

function extractBlock(startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate the mermaid block -- did the surrounding comments move? (start=${startIdx}, end=${endIdx})`);
  return html.slice(startIdx, endIdx);
}

const MERMAID_SOURCE = extractBlock(
  '    // ---------------- Mermaid flowchart rendering ----------------',
  "    // Mermaid's own SVG ships width=\"100%\""
);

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
async function testAsync(name, fn) {
  try {
    await fn();
    passed++;
    console.log(`  ok - ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL - ${name}`);
    console.log('    ' + e.stack);
  }
}

// Minimal fake DOM: just enough for loadMermaid/renderMermaidBlocksIn/getMermaidThemeVariables.
function makeSandbox() {
  const appendedScripts = [];
  const loadListeners = [];
  const fakeDocument = {
    createElement: (tag) => {
      const el = { tagName: tag, onload: null, onerror: null, src: null };
      return el;
    },
    head: {
      appendChild: (el) => { appendedScripts.push(el); },
    },
    body: { classList: { contains: () => false } },
    addEventListener: () => {},
  };
  const fakeWindow = {
    mermaid: undefined,
    addEventListener: (type, cb) => { if (type === 'load') loadListeners.push(cb); },
    requestIdleCallback: undefined, // test the setTimeout(4000) fallback path by default
  };
  const sandbox = {
    document: fakeDocument,
    window: fakeWindow,
    navigator: { connection: undefined },
    console,
    // Fires immediately rather than after a real 4000ms delay -- tests that care about the exact
    // delay value override this themselves (still firing immediately) to capture it.
    setTimeout: (fn) => fn(),
    clearTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(MERMAID_SOURCE, sandbox, { filename: 'chat.html (extracted mermaid block)' });
  return { sandbox, appendedScripts, loadListeners, fakeWindow, fakeDocument };
}

async function main() {
console.log('chat.html: the eager mermaid <script> tag is gone');
test('no eager mermaid@11 <script ... defer> tag anywhere in chat.html', () => {
  assert(!/<script[^>]*mermaid[^>]*>/i.test(CHAT_HTML_RAW), 'an eager mermaid script tag is still present');
});
test('the exact same CDN URL/version is still referenced (by loadMermaid, not a <head> tag)', () => {
  assert(html.includes('https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js'));
});

console.log('\nloadMermaid()');
test('injects exactly one <script> tag into <head>, with the right src', () => {
  const { sandbox, appendedScripts } = makeSandbox();
  sandbox.loadMermaid();
  sandbox.loadMermaid();
  sandbox.loadMermaid();
  assert.strictEqual(appendedScripts.length, 1, 'injected the script tag more than once');
  assert.strictEqual(appendedScripts[0].src, 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js');
});
test('repeated calls return the exact same (cached) Promise', () => {
  const { sandbox } = makeSandbox();
  const p1 = sandbox.loadMermaid();
  const p2 = sandbox.loadMermaid();
  assert.strictEqual(p1, p2);
});
await testAsync('resolves to window.mermaid once the injected script "loads"', async () => {
  const { sandbox, appendedScripts, fakeWindow } = makeSandbox();
  const p = sandbox.loadMermaid();
  fakeWindow.mermaid = { fake: true };
  appendedScripts[0].onload();
  const resolved = await p;
  assert.strictEqual(resolved, fakeWindow.mermaid);
});
await testAsync('if window.mermaid already exists, resolves immediately without injecting a script', async () => {
  const { sandbox, appendedScripts, fakeWindow } = makeSandbox();
  fakeWindow.mermaid = { already: true };
  const resolved = await sandbox.loadMermaid();
  assert.strictEqual(resolved, fakeWindow.mermaid);
  assert.strictEqual(appendedScripts.length, 0);
});
await testAsync('a script load failure rejects the Promise, never throws synchronously', async () => {
  const { sandbox, appendedScripts } = makeSandbox();
  const p = sandbox.loadMermaid();
  appendedScripts[0].onerror(new Error('network error'));
  await assert.rejects(p);
});
await testAsync('a cached failure stays rejected -- a later call never re-injects the script', async () => {
  const { sandbox, appendedScripts } = makeSandbox();
  const p1 = sandbox.loadMermaid();
  appendedScripts[0].onerror(new Error('offline'));
  await assert.rejects(p1);
  const p2 = sandbox.loadMermaid();
  assert.strictEqual(p1, p2);
  assert.strictEqual(appendedScripts.length, 1, 'retried by injecting a second script tag');
});

console.log('\nrenderMermaidBlocksIn: load failure leaves the plain-text code block in place');
await testAsync('no mermaid code blocks -> returns immediately, never touches loadMermaid at all', async () => {
  const { sandbox, appendedScripts } = makeSandbox();
  const containerEl = { querySelectorAll: () => [] };
  await sandbox.renderMermaidBlocksIn(containerEl);
  assert.strictEqual(appendedScripts.length, 0);
});
await testAsync('a load failure never throws out of renderMermaidBlocksIn, and the code block is left untouched', async () => {
  const { sandbox, appendedScripts } = makeSandbox();
  const preEl = { replaceWith: () => { throw new Error('should never be called'); } };
  const codeEl = { textContent: 'graph TD; A-->B;', closest: () => preEl };
  const containerEl = { querySelectorAll: () => [codeEl] };
  const resultPromise = sandbox.renderMermaidBlocksIn(containerEl);
  // Fail the load right after renderMermaidBlocksIn's own loadMermaid() call kicks it off.
  appendedScripts[0].onerror(new Error('CDN blocked'));
  await resultPromise; // must resolve (not reject), proving the try/catch swallowed it
});

console.log('\nIdle warm-up (registered on window "load")');
test('warm-up is registered exactly once on the "load" event', () => {
  const { loadListeners } = makeSandbox();
  assert.strictEqual(loadListeners.length, 1);
});
test('normal connection, no requestIdleCallback support: schedules via setTimeout(fn, 4000)', () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  let scheduledDelay = null;
  sandbox.setTimeout = (fn, delay) => { scheduledDelay = delay; fn(); };
  loadListeners[0]();
  assert.strictEqual(scheduledDelay, 4000);
  assert.strictEqual(appendedScripts.length, 1, 'loadMermaid was not called on "load"');
});
test('navigator.connection.saveData=true -> warm-up skipped entirely (no script injected)', () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  sandbox.navigator.connection = { saveData: true, effectiveType: '4g' };
  loadListeners[0]();
  assert.strictEqual(appendedScripts.length, 0);
});
test("navigator.connection.effectiveType='2g' -> warm-up skipped", () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  sandbox.navigator.connection = { saveData: false, effectiveType: '2g' };
  loadListeners[0]();
  assert.strictEqual(appendedScripts.length, 0);
});
test("navigator.connection.effectiveType='slow-2g' -> warm-up skipped", () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  sandbox.navigator.connection = { saveData: false, effectiveType: 'slow-2g' };
  loadListeners[0]();
  assert.strictEqual(appendedScripts.length, 0);
});
test("navigator.connection.effectiveType='3g' (not saveData, not 2g) -> warm-up still runs", () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  sandbox.navigator.connection = { saveData: false, effectiveType: '3g' };
  loadListeners[0]();
  assert.strictEqual(appendedScripts.length, 1);
});
test('no navigator.connection at all (unsupported browser) -> warm-up still runs', () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  sandbox.navigator.connection = undefined;
  loadListeners[0]();
  assert.strictEqual(appendedScripts.length, 1);
});
test('requestIdleCallback is used instead of setTimeout when the browser supports it', () => {
  const { loadListeners, appendedScripts, sandbox } = makeSandbox();
  let usedIdleCallback = false;
  sandbox.window.requestIdleCallback = (fn) => { usedIdleCallback = true; fn(); };
  loadListeners[0]();
  assert(usedIdleCallback, 'requestIdleCallback was not used even though the fake window provides one');
  assert.strictEqual(appendedScripts.length, 1);
});

console.log(`\n${passed} passed, ${failed} failed`);
if (failed > 0) process.exitCode = 1;
}

main();
