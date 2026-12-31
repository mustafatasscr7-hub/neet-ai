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

// chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
// tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
// marker below still finds the same text it always did.
const html = require('./test-html-helpers').readChatHtmlCombined(__dirname);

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
const lightboxBlock = extractBlock(
  "    // Full-size overlay -- today only reached by tapping/clicking an NCERT figure (a student's",
  '    // Claude-style document side panel -- opened by clicking a sent/own PDF card (never in'
);

const exportNames = [
  'renderNcertFigureHtml', 'renderNcertFiguresHtml', 'hydrateNcertFigureImages',
  'resolveNcertFigureUrl', 'renderNcertSectionsCardHtml', 'getActiveNcertQuotes',
];
// showImageLightbox/closeImageLightbox/_imageLightboxEscHandler are a separate, self-contained
// block (no dependency on escapeHtmlBlock/figureBlock/mainBlock) -- loaded into their OWN module
// via makeLightboxModule below, with a fuller fake document (getElementById/appendChild/
// addEventListener) than makeModule's minimal one needs for the figure-rendering tests above.
const lightboxExportNames = ['showImageLightbox', 'closeImageLightbox', '_imageLightboxEscHandler'];

function fakeImg(figurePath, caption) {
  return {
    _src: '', _onerror: null, alt: caption || '', _replacement: null,
    get src() { return this._src; }, set src(v) { this._src = v; },
    get onerror() { return this._onerror; }, set onerror(fn) { this._onerror = fn; },
    // data-ncert-figure-caption (not .alt, which now always has a generic "NCERT figure"
    // fallback baked in -- see renderNcertFigureHtml's own comment) is what the real
    // hydrateNcertFigureImages reads for its fallback box's text.
    getAttribute(name) {
      if (name === 'data-ncert-figure-path') return figurePath;
      if (name === 'data-ncert-figure-caption') return caption || '';
      return null;
    },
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
    // Same deterministic placeholder convention as the lightbox sandbox below (and
    // test-chat-unfinished-answer.js etc.) -- a stable, i18n-wording-independent string to
    // assert against, not the real English/Hindi text.
    t(ns, key) { return `T:${ns}.${key}`; },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${escapeHtmlBlock}\n${figureBlock}\n${mainBlock}\nreturn { ${exportNames.join(', ')} }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted NCERT figure block)' });
  return { mod, calls };
}

// A minimal but real enough fake `document` for showImageLightbox/closeImageLightbox: elements
// support style.cssText/setAttribute/getAttribute/appendChild/remove, document.body.appendChild
// registers by id (what closeImageLightbox's own getElementById('image-lightbox') needs), and
// addEventListener/removeEventListener on 'keydown' are tracked in a plain array a test can
// invoke directly to simulate Escape -- no real jsdom, just what these two functions touch.
function makeFakeDocument() {
  const byId = new Map();
  const bodyChildren = [];
  const keydownListeners = [];
  function makeElement() {
    const attrs = {};
    const children = [];
    let text = '';
    const el = {
      id: '', className: '', style: { cssText: '' }, onclick: null, children,
      get textContent() { return text; },
      set textContent(v) { text = v == null ? '' : String(v); },
      setAttribute(name, value) { attrs[name] = String(value); },
      getAttribute(name) { return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null; },
      appendChild(child) { children.push(child); if (child.id) byId.set(child.id, child); return child; },
      remove() { if (el.id) byId.delete(el.id); const i = bodyChildren.indexOf(el); if (i !== -1) bodyChildren.splice(i, 1); },
    };
    return el;
  }
  return {
    createElement: makeElement,
    getElementById: id => byId.get(id) || null,
    body: { appendChild(el) { bodyChildren.push(el); if (el.id) byId.set(el.id, el); return el; } },
    addEventListener(type, fn) { if (type === 'keydown') keydownListeners.push(fn); },
    removeEventListener(type, fn) {
      if (type !== 'keydown') return;
      const i = keydownListeners.indexOf(fn);
      if (i !== -1) keydownListeners.splice(i, 1);
    },
    _keydownListeners: keydownListeners,
  };
}

function makeLightboxModule() {
  const tCalls = [];
  const fakeDocument = makeFakeDocument();
  const sandbox = {
    console,
    document: fakeDocument,
    t(ns, key) { tCalls.push([ns, key]); return `T:${ns}.${key}`; },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${lightboxBlock}\nreturn { ${lightboxExportNames.join(', ')} }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted image lightbox block)' });
  return { mod, fakeDocument, tCalls };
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
    // alt combines the generic (i18n'd) "NCERT figure" label with the caption -- a screen
    // reader always has at least the label to announce, even when a figure has no caption.
    assert(htmlOut.includes('alt="T:common.ncertFigureAlt: A &lt;diagram&gt; &amp; its parts"'), htmlOut);
    assert(htmlOut.includes('class="ncert-figure-caption">A &lt;diagram&gt; &amp; its parts<'), htmlOut);
    // The overlay's caption comes from the element's own data-ncert-figure-caption attribute
    // (browser-decoded), never a second string literal concatenated into the onclick attribute
    // -- see this call site's own comment for why. Carried separately from .alt now (which
    // always has the generic label baked in too) so the lightbox never shows that label as a
    // caption line for a figure that never had a real one.
    assert(htmlOut.includes("onclick=\"if(this.src) showImageLightbox(this.src, this.getAttribute('data-ncert-figure-caption'))\""), htmlOut);
  });

  await test('no path -> empty string (never a broken <img> with no src attribute at all)', () => {
    const { mod } = makeModule();
    assert.strictEqual(mod.renderNcertFigureHtml({ path: '', caption: 'x' }), '');
    assert.strictEqual(mod.renderNcertFigureHtml(null), '');
  });

  await test('empty caption -> img still renders, no caption line, alt falls back to the generic label', () => {
    const { mod } = makeModule();
    const htmlOut = mod.renderNcertFigureHtml({ path: 'ncert-figures/x.png', caption: '' });
    assert(htmlOut.includes('alt="T:common.ncertFigureAlt"'), htmlOut);
    assert(htmlOut.includes('data-ncert-figure-caption=""'), htmlOut);
    assert(!htmlOut.includes('class="ncert-figure-caption"'), htmlOut);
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

  console.log('\nCSS: .ncert-figure-img -- natural size, capped, never upscaled past its own real pixel size');
  await test('width/height are auto (not a flat 100%), so a small stored image is never stretched up', () => {
    const m = html.match(/\.ncert-figure-img\s*\{([^}]*)\}/);
    assert(m, 'could not find the .ncert-figure-img rule in chat.html -- did it move/get renamed?');
    const rule = m[1];
    assert(/width\s*:\s*auto\s*;/.test(rule), rule);
    assert(/height\s*:\s*auto\s*;/.test(rule), rule);
    assert(!/(?<!max-)width\s*:\s*100%/.test(rule), `width:100% (not max-width) would stretch a small image past its real size -- ${rule}`);
  });

  await test('max-height caps the desktop size at ~280px, max-width at 100% of the card', () => {
    const m = html.match(/\.ncert-figure-img\s*\{([^}]*)\}/);
    const rule = m[1];
    assert(/max-height\s*:\s*280px/.test(rule), rule);
    assert(/max-width\s*:\s*100%/.test(rule), rule);
  });

  await test('a 620px-and-under (phone) breakpoint tightens max-height to ~220px', () => {
    const m = html.match(/@media \(max-width:\s*620px\)\s*\{\s*\.ncert-figure-img\s*\{([^}]*)\}/);
    assert(m, 'no phone-width override found for .ncert-figure-img');
    assert(/max-height\s*:\s*220px/.test(m[1]), m[1]);
  });

  console.log('\nrenderNcertSectionsCardHtml -- never renders leaked figure-tag text (server strips it; this is a regression guard)');
  await test('a card built from clean quotes carries no "[Figure:"/"[[figure" text anywhere in the DOM', () => {
    const { mod } = makeModule();
    const out = mod.renderNcertSectionsCardHtml([
      { quote: 'Diffusion is the movement of particles from high to low concentration.', citation: 'Ch 1, States of Matter', figures_below: [{ path: 'ncert-figures/a.webp', caption: 'Diffusion setup' }] },
    ]);
    assert(!out.includes('[Figure'), out);
    assert(!out.toLowerCase().includes('[[figure'), out);
  });

  console.log('\nshowImageLightbox / closeImageLightbox -- the overlay a tapped/clicked figure opens');
  await test('shows the image and, when given one, a caption underneath -- all three close paths wired up', () => {
    const { mod, fakeDocument, tCalls } = makeLightboxModule();
    mod.showImageLightbox('https://signed/fig.webp', 'Diffusion setup');
    const modal = fakeDocument.getElementById('image-lightbox');
    assert(modal, 'modal was appended to document.body under id="image-lightbox"');
    const img = modal.children.find(c => c.src === 'https://signed/fig.webp');
    assert(img, 'the image itself is in the overlay with the right src');
    const captionEl = modal.children.find(c => c.textContent === 'Diffusion setup');
    assert(captionEl, 'the caption is shown as plain text (textContent, never innerHTML) underneath the image');
    // Close label comes from t('chat', 'imageLightboxClose') -- never a hardcoded English string
    // -- so it reads correctly in every language the site supports.
    const closeBtn = modal.children.find(c => typeof c.getAttribute === 'function' && c.getAttribute('aria-label'));
    assert(closeBtn, 'a close button with an aria-label is present');
    assert.strictEqual(closeBtn.getAttribute('aria-label'), 'T:chat.imageLightboxClose');
    assert.deepStrictEqual(tCalls, [['chat', 'imageLightboxClose']]);
    // Close path 1: the close button's own click.
    closeBtn.onclick();
    assert.strictEqual(fakeDocument.getElementById('image-lightbox'), null, 'closing removes the modal from the DOM');
  });

  await test('no caption passed -> just the image and the close button, no stray caption element', () => {
    const { mod, fakeDocument } = makeLightboxModule();
    mod.showImageLightbox('https://signed/fig.webp');
    const modal = fakeDocument.getElementById('image-lightbox');
    assert.strictEqual(modal.children.length, 2, `expected exactly [img, closeBtn], got ${modal.children.length}`);
    assert(modal.children.some(c => c.src === 'https://signed/fig.webp'));
    assert(modal.children.some(c => c.getAttribute && c.getAttribute('aria-label') === 'T:chat.imageLightboxClose'));
  });

  await test('backdrop click (tap, on touch too -- it is a plain click handler) closes the overlay', () => {
    const { mod, fakeDocument } = makeLightboxModule();
    mod.showImageLightbox('https://signed/fig.webp', 'cap');
    const modal = fakeDocument.getElementById('image-lightbox');
    modal.onclick({ target: modal }); // tapping the dark backdrop itself
    assert.strictEqual(fakeDocument.getElementById('image-lightbox'), null);
  });

  await test('clicking the image itself (inside the backdrop) does NOT close the overlay', () => {
    const { mod, fakeDocument } = makeLightboxModule();
    mod.showImageLightbox('https://signed/fig.webp', 'cap');
    const modal = fakeDocument.getElementById('image-lightbox');
    const img = modal.children.find(c => c.src === 'https://signed/fig.webp');
    let stopped = false;
    img.onclick({ stopPropagation: () => { stopped = true; } });
    assert(stopped, 'the image\'s own click stops propagation so it never reaches the backdrop handler');
    assert(fakeDocument.getElementById('image-lightbox'), 'overlay is still open');
  });

  await test('Escape closes the overlay, and stops listening once closed', () => {
    const { mod, fakeDocument } = makeLightboxModule();
    mod.showImageLightbox('https://signed/fig.webp');
    assert.strictEqual(fakeDocument._keydownListeners.length, 1, 'one keydown listener registered while open');
    fakeDocument._keydownListeners[0]({ key: 'Escape' });
    assert.strictEqual(fakeDocument.getElementById('image-lightbox'), null, 'Escape closed it');
    assert.strictEqual(fakeDocument._keydownListeners.length, 0, 'the listener is removed on close, not left as a permanent global handler');
  });

  await test('a non-Escape key is ignored, overlay stays open', () => {
    const { mod, fakeDocument } = makeLightboxModule();
    mod.showImageLightbox('https://signed/fig.webp');
    fakeDocument._keydownListeners[0]({ key: 'Enter' });
    assert(fakeDocument.getElementById('image-lightbox'), 'overlay is still open');
  });

  await test('opening a second figure replaces the first overlay, never stacks two', () => {
    const { mod, fakeDocument } = makeLightboxModule();
    mod.showImageLightbox('https://signed/first.webp', 'First');
    mod.showImageLightbox('https://signed/second.webp', 'Second');
    assert.strictEqual(fakeDocument._keydownListeners.length, 1, 'still exactly one keydown listener, not one per open');
    const modal = fakeDocument.getElementById('image-lightbox');
    const img = modal.children.find(c => c.src);
    assert.strictEqual(img.src, 'https://signed/second.webp');
  });

  console.log(`\nTOTAL: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
