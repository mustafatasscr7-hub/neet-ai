// Tests for chat.html's NCERT figure rendering: resolveNcertFigureUrl/flushNcertFigureSignQueue
// (batched /ncert-figures/sign calls, same shape as resolveChatUpload/flushChatUploadQueue),
// renderNcertFigureHtml/renderNcertFiguresHtml, hydrateNcertFigureImages, and their wiring into
// renderNcertSectionsCardHtml's own quoteHtml (figures_above/figures_below around the quote).
// Run with: node test-chat-ncert-figures.js
//
// Same no-framework, vm-extraction convention as test-chat-ncert-struct-block.js: loads the real
// functions straight out of chat.html rather than a hand-copied duplicate.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const html = fs.readFileSync(path.join(__dirname, 'chat.html'), 'utf8');

function extractBlock(startMarker, endMarker) {
  const startIdx = html.indexOf(startMarker);
  const endIdx = html.indexOf(endMarker);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block in chat.html -- did a surrounding comment move? start=${startIdx} end=${endIdx}`);
  return html.slice(startIdx, endIdx);
}

const figureBlock = extractBlock(
  '// ---------- NCERT figure images (shown automatically with "From NCERT" quotes) ----------',
  '// Fetches an attachment URL and resolves it to a base64 data-URL body (no MIME prefix) --'
);
const mainBlock = extractBlock(
  '// For short inline labels (like the chapter pill below) that may contain $...$ math --',
  '// Parses the CLARIFY_TYPE/QUESTION/OPTION lines that follow an AMBIGUOUS: yes first line'
);
const escapeHtmlBlock = extractBlock(
  '    function escapeHtml(str) {',
  '    // ---------------- Match List-I / List-II formatting ----------------'
);

const exportNames = [
  'renderNcertFigureHtml', 'renderNcertFiguresHtml', 'hydrateNcertFigureImages',
  'resolveNcertFigureUrl', 'renderNcertSectionsCardHtml', 'getActiveNcertQuotes',
];

function fakeImg(figurePath, alt) {
  return {
    _src: '', _onerror: null, alt: alt || '', _replacement: null,
    get src() { return this._src; }, set src(v) { this._src = v; },
    get onerror() { return this._onerror; }, set onerror(fn) { this._onerror = fn; },
    getAttribute(name) { return name === 'data-ncert-figure-path' ? figurePath : null; },
    replaceWith(el) { this._replacement = el; },
  };
}

function fakeContainer(imgs) {
  return { querySelectorAll: sel => (sel.includes('img') ? imgs : []) };
}

// One fresh module instance per test -- ncertFigureUrlCache/ncertFigureSignQueue are module-level
// state, same reason test-chat-sync-client.js rebuilds its own module per test.
function makeModule({ session, fetchImpl } = {}) {
  const calls = { fetch: [] };
  const sandbox = {
    console, Date, Math, setTimeout, clearTimeout,
    document: {
      createElement() {
        let text = '';
        return {
          className: '',
          set textContent(v) { text = v == null ? '' : String(v); },
          get textContent() { return text; },
          get innerHTML() { return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); },
        };
      },
    },
    fetch(url, opts) { calls.fetch.push({ url, opts }); return fetchImpl ? fetchImpl(url, opts) : Promise.resolve({ ok: false }); },
    API_BASE: 'https://api.test',
    client: { auth: { getSession: async () => ({ data: { session: session === undefined ? { access_token: 'tok' } : session } }) } },
    showImageLightbox() {},
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${escapeHtmlBlock}\n${figureBlock}\n${mainBlock}\nreturn { ${exportNames.join(', ')} }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted NCERT figure block)' });
  return { mod, calls };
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
  console.log('renderNcertFigureHtml / renderNcertFiguresHtml -- pure string building');
  await test('one figure: block + lazy img + data-path + escaped caption as alt and caption line', () => {
    const { mod } = makeModule();
    const htmlOut = mod.renderNcertFigureHtml({ path: 'ncert-figures/abc.webp', caption: 'A <diagram> & its parts' });
    assert(htmlOut.includes('class="ncert-figure-block"'), htmlOut);
    assert(htmlOut.includes('data-ncert-figure-path="ncert-figures/abc.webp"'), htmlOut);
    assert(htmlOut.includes('loading="lazy"'), htmlOut);
    assert(htmlOut.includes('alt="A &lt;diagram&gt; &amp; its parts"'), htmlOut);
    assert(htmlOut.includes('class="ncert-figure-caption">A &lt;diagram&gt; &amp; its parts<'), htmlOut);
  });

  await test('no path -> empty string (never a broken <img> with no src attribute at all)', () => {
    const { mod } = makeModule();
    assert.strictEqual(mod.renderNcertFigureHtml({ path: '', caption: 'x' }), '');
    assert.strictEqual(mod.renderNcertFigureHtml(null), '');
  });

  await test('empty caption -> img still renders, no caption line, alt is empty', () => {
    const { mod } = makeModule();
    const htmlOut = mod.renderNcertFigureHtml({ path: 'ncert-figures/x.png', caption: '' });
    assert(htmlOut.includes('alt=""'), htmlOut);
    assert(!htmlOut.includes('ncert-figure-caption'), htmlOut);
  });

  await test('renderNcertFiguresHtml: empty/absent list -> empty string', () => {
    const { mod } = makeModule();
    assert.strictEqual(mod.renderNcertFiguresHtml([]), '');
    assert.strictEqual(mod.renderNcertFiguresHtml(null), '');
    assert.strictEqual(mod.renderNcertFiguresHtml(undefined), '');
  });

  await test('renderNcertFiguresHtml: several figures wrapped in one group, in order', () => {
    const { mod } = makeModule();
    const htmlOut = mod.renderNcertFiguresHtml([
      { path: 'ncert-figures/a.png', caption: 'First' },
      { path: 'ncert-figures/b.png', caption: 'Second' },
    ]);
    assert(htmlOut.startsWith('<div class="ncert-figure-group">'), htmlOut);
    assert(htmlOut.indexOf('a.png') < htmlOut.indexOf('b.png'), htmlOut);
  });

  console.log('\nrenderNcertSectionsCardHtml: figures render around their quote, open by default');
  await test('a quote with figures_below only: figure group comes right after the quote', () => {
    const { mod } = makeModule();
    const out = mod.renderNcertSectionsCardHtml([
      { quote: 'A gas expands to fill its container.', citation: 'Ch 1, States of Matter', figures_below: [{ path: 'ncert-figures/a.webp', caption: 'Expansion diagram' }] },
    ]);
    const quoteIdx = out.indexOf('ncert-sections-card-quote');
    const figIdx = out.indexOf('ncert-figure-group');
    assert(figIdx !== -1 && figIdx > quoteIdx, out);
  });

  await test('a quote with figures_above only: figure group comes right before the quote', () => {
    const { mod } = makeModule();
    const out = mod.renderNcertSectionsCardHtml([
      { quote: 'A gas expands to fill its container.', citation: 'Ch 1, States of Matter', figures_above: [{ path: 'ncert-figures/a.webp', caption: 'Setup' }] },
    ]);
    const quoteIdx = out.indexOf('ncert-sections-card-quote');
    const figIdx = out.indexOf('ncert-figure-group');
    assert(figIdx !== -1 && figIdx < quoteIdx, out);
  });

  await test('a quote with both figures_above and figures_below: both render, in order', () => {
    const { mod } = makeModule();
    const out = mod.renderNcertSectionsCardHtml([
      { quote: 'Middle paragraph quote.', citation: 'Ch 1, Heading', figures_above: [{ path: 'ncert-figures/above.webp', caption: 'Above' }], figures_below: [{ path: 'ncert-figures/below.webp', caption: 'Below' }] },
    ]);
    const aboveIdx = out.indexOf('above.webp');
    const quoteIdx = out.indexOf('ncert-sections-card-quote');
    const belowIdx = out.indexOf('below.webp');
    assert(aboveIdx !== -1 && quoteIdx !== -1 && belowIdx !== -1 && aboveIdx < quoteIdx && quoteIdx < belowIdx, out);
  });

  await test('a quote with no figures renders exactly as before (no figure markup at all)', () => {
    const { mod } = makeModule();
    const out = mod.renderNcertSectionsCardHtml([{ quote: 'Plain quote, no diagram nearby.', citation: 'Ch 1, Heading' }]);
    assert(!out.includes('ncert-figure'), out);
    assert(out.includes('&ldquo;Plain quote, no diagram nearby.&rdquo;'), out);
  });

  console.log('\nresolveNcertFigureUrl / flushNcertFigureSignQueue -- batched sign calls');
  await test('two paths requested in the same tick -> one /ncert-figures/sign call with both paths', async () => {
    const { mod, calls } = makeModule({
      fetchImpl: async () => ({ ok: true, json: async () => ({ urls: { 'ncert-figures/a.webp': 'https://signed/a', 'ncert-figures/b.webp': 'https://signed/b' }, expires_in: 3600 }) }),
    });
    const [urlA, urlB] = await Promise.all([
      mod.resolveNcertFigureUrl('ncert-figures/a.webp'),
      mod.resolveNcertFigureUrl('ncert-figures/b.webp'),
    ]);
    assert.strictEqual(urlA, 'https://signed/a');
    assert.strictEqual(urlB, 'https://signed/b');
    assert.strictEqual(calls.fetch.length, 1, `expected exactly one batched call, got ${calls.fetch.length}`);
    assert(calls.fetch[0].url.endsWith('/ncert-figures/sign'), calls.fetch[0].url);
    const body = JSON.parse(calls.fetch[0].opts.body);
    assert.deepStrictEqual(body.paths.sort(), ['ncert-figures/a.webp', 'ncert-figures/b.webp']);
  });

  await test('a cached, still-fresh URL is reused without a second fetch', async () => {
    const { mod, calls } = makeModule({
      fetchImpl: async () => ({ ok: true, json: async () => ({ urls: { 'ncert-figures/c.webp': 'https://signed/c' }, expires_in: 3600 }) }),
    });
    await mod.resolveNcertFigureUrl('ncert-figures/c.webp');
    assert.strictEqual(calls.fetch.length, 1);
    const again = await mod.resolveNcertFigureUrl('ncert-figures/c.webp');
    assert.strictEqual(again, 'https://signed/c');
    assert.strictEqual(calls.fetch.length, 1, 'no second network call for a fresh cache hit');
  });

  await test('a path the server could not sign (deleted/unsafe) resolves to null, not a crash', async () => {
    const { mod } = makeModule({
      fetchImpl: async () => ({ ok: true, json: async () => ({ urls: { 'ncert-figures/missing.webp': null }, expires_in: 3600 }) }),
    });
    const url = await mod.resolveNcertFigureUrl('ncert-figures/missing.webp');
    assert.strictEqual(url, null);
  });

  await test('no session (logged out): resolves null, Storage is never asked', async () => {
    const { mod, calls } = makeModule({
      session: null,
      fetchImpl: async () => { throw new Error('fetch should never be called while logged out'); },
    });
    const url = await mod.resolveNcertFigureUrl('ncert-figures/d.webp');
    assert.strictEqual(url, null);
    assert.strictEqual(calls.fetch.length, 0);
  });

  await test('network error: resolves null for every waiter instead of rejecting', async () => {
    const { mod } = makeModule({ fetchImpl: async () => { throw new Error('network down'); } });
    const url = await mod.resolveNcertFigureUrl('ncert-figures/e.webp');
    assert.strictEqual(url, null);
  });

  console.log('\nhydrateNcertFigureImages -- sets src on success, falls back to caption on failure');
  await test('a real signed URL is set as the <img> src', async () => {
    const { mod } = makeModule({
      fetchImpl: async () => ({ ok: true, json: async () => ({ urls: { 'ncert-figures/f.webp': 'https://signed/f' }, expires_in: 3600 }) }),
    });
    const img = fakeImg('ncert-figures/f.webp', 'caption f');
    mod.hydrateNcertFigureImages(fakeContainer([img]));
    await new Promise(r => setTimeout(r, 10));
    assert.strictEqual(img.src, 'https://signed/f');
    assert.strictEqual(img._replacement, null);
  });

  await test('a figure that cannot be signed falls back to a caption-only box, no broken <img> left behind', async () => {
    const { mod } = makeModule({
      fetchImpl: async () => ({ ok: true, json: async () => ({ urls: { 'ncert-figures/g.webp': null }, expires_in: 3600 }) }),
    });
    const img = fakeImg('ncert-figures/g.webp', 'caption g');
    mod.hydrateNcertFigureImages(fakeContainer([img]));
    await new Promise(r => setTimeout(r, 10));
    assert.strictEqual(img.src, '');
    assert(img._replacement && img._replacement.className === 'ncert-figure-fallback', img._replacement);
    assert.strictEqual(img._replacement.textContent, 'caption g');
  });

  await test('a container with no figure <img> elements is a no-op', () => {
    const { mod } = makeModule();
    assert.doesNotThrow(() => mod.hydrateNcertFigureImages(fakeContainer([])));
    assert.doesNotThrow(() => mod.hydrateNcertFigureImages(null));
  });

  console.log('\ngetActiveNcertQuotes -- reload and shared-chat views read the SAVED figures, not a live stream');
  await test('a saved message with versions[]: active version\'s ncertQuotes (figures included) comes back', () => {
    const { mod } = makeModule();
    const savedQuotes = [{ quote: 'A gas expands to fill its container.', citation: 'Ch 1, States of Matter', figures_below: [{ path: 'ncert-figures/a.webp', caption: 'Expansion diagram' }] }];
    const msgObj = { role: 'ai', text: 'answer text', versions: [{ text: 'answer text', ncertQuotes: savedQuotes }], activeVersionIndex: 0 };
    assert.deepStrictEqual(mod.getActiveNcertQuotes(msgObj), savedQuotes);
  });

  await test('a retried message: switching activeVersionIndex switches which saved figures come back', () => {
    const { mod } = makeModule();
    const v0Quotes = [{ quote: 'First try quote.', citation: 'Ch 1, A', figures_below: [{ path: 'ncert-figures/v0.webp', caption: 'v0 fig' }] }];
    const msgObj = { role: 'ai', versions: [{ text: 'first', ncertQuotes: v0Quotes }, { text: 'retry', ncertQuotes: null }], activeVersionIndex: 0 };
    assert.deepStrictEqual(mod.getActiveNcertQuotes(msgObj), v0Quotes);
    msgObj.activeVersionIndex = 1;
    assert.strictEqual(mod.getActiveNcertQuotes(msgObj), null, 'a retry with no "From NCERT" block of its own carries no quotes/figures, independent of version 0');
  });

  await test('a message saved before version history shipped (no versions[] at all) falls back to its own ncertQuotes', () => {
    const { mod } = makeModule();
    const legacyQuotes = [{ quote: 'Legacy saved quote.', citation: 'Ch 2, B' }];
    assert.deepStrictEqual(mod.getActiveNcertQuotes({ role: 'ai', text: 'x', ncertQuotes: legacyQuotes }), legacyQuotes);
    assert.strictEqual(mod.getActiveNcertQuotes({ role: 'ai', text: 'x' }), null);
    assert.strictEqual(mod.getActiveNcertQuotes(null), null);
  });

  console.log('\nFull reload/shared-view chain: saved msgObj -> getActiveNcertQuotes -> card HTML -> hydrated <img> src');
  await test('a reloaded/shared message with a saved figure renders and hydrates exactly like a live one', async () => {
    const { mod } = makeModule({
      fetchImpl: async () => ({ ok: true, json: async () => ({ urls: { 'ncert-figures/reload.webp': 'https://signed/reload' }, expires_in: 604800 }) }),
    });
    // This is exactly the three-step chain addMessageRow/renderMessageRange and renderSharedChat
    // (chat.html) run per message on reload/share: look up this version's saved quotes, render
    // the card HTML (figures included), then hydrate whatever <img data-ncert-figure-path>
    // landed in the DOM -- nothing here is specific to the live-stream path.
    const msgObj = { role: 'ai', text: 'answer', versions: [{ text: 'answer', ncertQuotes: [
      { quote: 'A reloaded quote.', citation: 'Ch 3, C', figures_below: [{ path: 'ncert-figures/reload.webp', caption: 'Reloaded figure' }] },
    ] }], activeVersionIndex: 0 };
    const quotes = mod.getActiveNcertQuotes(msgObj);
    const cardHtml = mod.renderNcertSectionsCardHtml(quotes);
    assert(cardHtml.includes('data-ncert-figure-path="ncert-figures/reload.webp"'), cardHtml);
    const img = fakeImg('ncert-figures/reload.webp', 'Reloaded figure');
    mod.hydrateNcertFigureImages(fakeContainer([img]));
    await new Promise(r => setTimeout(r, 10));
    assert.strictEqual(img.src, 'https://signed/reload', 'the figure reference survived reload and resolved to a real image, not just a caption fallback');
  });

  console.log(`\nTOTAL: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
