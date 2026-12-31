// Tests for chat.html's "welcome screen vs. conversation" view state -- a reported live bug
// (Safari, Mac) where the empty-chat welcome screen showed together with an old answer still
// visible below it. Root cause: several async operations that eventually write into #chatWindow
// (the /chat stream, the background remote-update poll) had no way to notice, once their own
// await resolved, that the student had since clicked New Chat / opened a different chat / the
// open chat was deleted elsewhere -- they just appended into whatever chatWindow now held. The
// fix is chatViewToken (see chat.html): bumped by showWelcome/loadConversation/
// loadConversationFromSupabase (the only three places that change what chatWindow shows), and
// checked by everything async before it touches the DOM or persists an answer, so a late
// response for a chat the student has already left is ignored instead of leaking into the new
// view (or corrupting a DIFFERENT chat's saved messages, if the student switched to a real chat
// rather than New Chat -- see the "two chats quickly" case below).
//
// Unlike this repo's other test-*.js files (node vm + a hand-rolled fake DOM), these drive a
// REAL browser via Playwright against the actual chat.html, because the bug is a timing race
// between real async callbacks and real DOM state that a fake DOM can't reproduce faithfully.
// No real network is used anywhere -- Supabase calls are monkey-patched on `client` and the
// /chat endpoint is intercepted via page.route, both from inside each test, so this needs no
// login, no backend and no Supabase project reachable.
//
// Requires the `playwright` package with at least one browser installed. If it isn't a
// dependency of this repo, point PLAYWRIGHT_REQUIRE_PATH at an existing install, e.g.:
//   PLAYWRIGHT_REQUIRE_PATH=~/.tools/playwright-shared/node_modules/playwright node test-chat-welcome-view-state.js
// Set PW_BROWSER=webkit to run under WebKit (the engine the live bug was reported on) instead of
// the Chromium default.
//
// Run with: node test-chat-welcome-view-state.js
'use strict';
const fs = require('fs');
const path = require('path');
const http = require('http');

function requirePlaywright() {
  const candidates = [process.env.PLAYWRIGHT_REQUIRE_PATH, 'playwright'].filter(Boolean);
  for (const c of candidates) {
    try { return require(c); } catch (e) { /* try the next candidate */ }
  }
  throw new Error('Could not load the "playwright" package. Install it as a devDependency, or ' +
    'set PLAYWRIGHT_REQUIRE_PATH to an existing install (see this file\'s header comment).');
}
const playwright = requirePlaywright();
const browserType = playwright[process.env.PW_BROWSER || 'chromium'];

const ROOT = __dirname;
const MIME = { '.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' };

function startStaticServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const urlPath = decodeURIComponent(req.url.split('?')[0]);
      const filePath = path.join(ROOT, urlPath === '/' ? '/chat.html' : urlPath);
      fs.readFile(filePath, (err, data) => {
        if (err) { res.writeHead(404); res.end(); return; }
        res.writeHead(200, { 'Content-Type': MIME[path.extname(filePath)] || 'application/octet-stream' });
        res.end(data);
      });
    });
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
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

function assertNoDualState(welcomeVisible, bodyText, forbiddenSnippets, label) {
  if (welcomeVisible !== 1) throw new Error(`${label}: expected the welcome screen to be visible, got welcomeVisible=${welcomeVisible}`);
  for (const snippet of forbiddenSnippets) {
    if (bodyText.includes(snippet)) {
      throw new Error(`${label}: welcome screen is showing together with a leftover answer ("${snippet}" found in chatWindow: ${JSON.stringify(bodyText)})`);
    }
  }
}

(async () => {
  const server = await startStaticServer();
  const baseUrl = `http://127.0.0.1:${server.address().port}`;
  const browser = await browserType.launch();

  console.log(`chat.html welcome/conversation view-state tests (${browserType.name()})`);

  // Path: New Chat clicked while an answer is still streaming -- the /chat fetch resolves AFTER
  // New Chat was clicked, so ensureAiRow's own chatViewToken check (not the fetch's success/
  // failure) is what has to stop the answer from rendering.
  await test('New Chat while an answer is streaming never shows the answer under the welcome screen', async () => {
    const page = await browser.newPage();
    let fulfillRoute;
    const routeArrived = new Promise((resolve) => { fulfillRoute = resolve; });
    await page.route('**/chat', (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      fulfillRoute(route);
    });
    try {
      await page.goto(baseUrl + '/chat.html', { waitUntil: 'load' });
      await page.fill('#welcomeInput', 'what is photosynthesis');
      await page.click('#welcomeSend');
      const route = await routeArrived; // the request is in flight -- not fulfilled yet
      await page.click('#newChatBtn');
      await route.fulfill({
        status: 200, contentType: 'text/plain',
        body: 'VISUAL_INTENT: no\nChapter: Test Chapter\n\nLEAKED_STREAMED_ANSWER_BODY',
      });
      await page.waitForTimeout(400);
      const welcomeVisible = await page.locator('#welcome').count();
      const bodyText = await page.locator('#chatWindow').innerText();
      assertNoDualState(welcomeVisible, bodyText, ['LEAKED_STREAMED_ANSWER_BODY'], 'streaming-then-new-chat');
    } finally {
      await page.close();
    }
  });

  // Path: the background remote-update poll (applyRemoteMessagesUpdate, see chat.html) for the
  // chat the student just left resolves after New Chat was clicked. Covers both "New Chat while
  // an answer is shown" (the poll can fire for an already-finished answer too) and "Recent chat
  // then New Chat".
  await test('New Chat clicked while a remote-update poll for the left chat is in flight', async () => {
    const page = await browser.newPage();
    try {
      await page.goto(baseUrl + '/chat.html', { waitUntil: 'load' });
      await page.evaluate(() => {
        window.__resolveFakeChats = null;
        const fakeRow = {
          messages: [
            { role: 'user', text: 'hi', time: new Date().toISOString() },
            { role: 'ai', text: 'old answer', time: new Date().toISOString() },
            { role: 'ai', text: 'LATE_SURFACED_ANSWER', time: new Date().toISOString() },
          ],
          title: 'Chat A', updated_at: 't1',
        };
        client.auth.getSession = async () => ({ data: { session: { user: { id: 'u1' }, access_token: 'fake' } } });
        client.from = (table) => {
          if (table !== 'chats') throw new Error('unexpected table ' + table);
          return {
            select() { return this; }, eq() { return this; },
            async single() {
              await new Promise((resolve) => { window.__resolveFakeChats = resolve; });
              return { data: fakeRow, error: null };
            },
          };
        };
        conversations = [{
          id: 'chatA', supabaseId: 'chatA', title: 'Chat A',
          messages: [
            { role: 'user', text: 'hi', time: new Date().toISOString() },
            { role: 'ai', text: 'old answer', time: new Date().toISOString() },
          ],
          isPinned: false, updatedAt: 't0',
        }];
        loadConversation('chatA');
        lastSeenOpenChatUpdatedAt = 't0';
      });
      await page.evaluate(() => { applyRemoteMessagesUpdate(); });
      await page.waitForTimeout(100);
      await page.click('#newChatBtn'); // left the chat before the poll resolved
      await page.evaluate(() => { window.__resolveFakeChats && window.__resolveFakeChats(); });
      await page.waitForTimeout(300);
      const welcomeVisible = await page.locator('#welcome').count();
      const bodyText = await page.locator('#chatWindow').innerText();
      assertNoDualState(welcomeVisible, bodyText, ['LATE_SURFACED_ANSWER', 'old answer'], 'remote-update-then-new-chat');
    } finally {
      await page.close();
    }
  });

  // Path: Safari (and other browsers) can restore this whole page from the back-forward cache on
  // Back/Forward instead of reloading it -- JS execution resumes exactly where it was frozen,
  // including whatever chatWindow happened to show. The pageshow/persisted handler must re-sync
  // the view to the real current chat rather than trust what's left on screen.
  await test('pageshow with event.persisted re-syncs the view to the real current chat', async () => {
    const page = await browser.newPage();
    try {
      await page.goto(baseUrl + '/chat.html', { waitUntil: 'load' });
      await page.evaluate(() => {
        conversations = [{
          id: 'chatB', supabaseId: 'chatB', title: 'Chat B',
          messages: [
            { role: 'user', text: 'q', time: new Date().toISOString() },
            { role: 'ai', text: 'REAL_CHAT_B_ANSWER', time: new Date().toISOString() },
          ],
          isPinned: false, updatedAt: 't0',
        }];
        // Simulate the drift a bfcache restore could resume into: currentId still points at the
        // chat that was open before the freeze, but chatWindow is stuck on the empty welcome
        // screen (as if something had left it that way right before the freeze).
        currentId = 'chatB';
        currentConversation = conversations[0].messages;
        if (!document.getElementById('welcome')) showWelcome();
      });
      await page.evaluate(() => {
        const ev = new Event('pageshow');
        Object.defineProperty(ev, 'persisted', { value: true });
        window.dispatchEvent(ev);
      });
      await page.waitForTimeout(200);
      const welcomeVisible = await page.locator('#welcome').count();
      const bodyText = await page.locator('#chatWindow').innerText();
      if (welcomeVisible !== 0) throw new Error(`expected the welcome screen to be gone after resync, got welcomeVisible=${welcomeVisible}`);
      if (!bodyText.includes('REAL_CHAT_B_ANSWER')) throw new Error(`expected chat B's real messages to render after resync, got ${JSON.stringify(bodyText)}`);
    } finally {
      await page.close();
    }
  });

  // Path: opening two real chats quickly in a row -- chat A's own late remote-update response
  // must never leak into chat B's view, and must never overwrite chat B's in-memory messages
  // (which the stale pre-fix code did: it read/wrote the live currentConversation/currentId,
  // which had already moved on to chat B by the time the late response arrived).
  await test('opening chat B while chat A\'s remote-update poll is still in flight never leaks into or corrupts chat B', async () => {
    const page = await browser.newPage();
    try {
      await page.goto(baseUrl + '/chat.html', { waitUntil: 'load' });
      await page.evaluate(() => {
        window.__resolveFakeChats = null;
        const fakeRowA = {
          messages: [
            { role: 'user', text: 'hi A', time: new Date().toISOString() },
            { role: 'ai', text: 'old A answer', time: new Date().toISOString() },
            { role: 'ai', text: 'LATE_A_ANSWER', time: new Date().toISOString() },
          ],
          title: 'Chat A', updated_at: 't1',
        };
        client.auth.getSession = async () => ({ data: { session: { user: { id: 'u1' }, access_token: 'fake' } } });
        client.from = () => ({
          select() { return this; }, eq() { return this; }, update() { return this; },
          async single() {
            await new Promise((resolve) => { window.__resolveFakeChats = resolve; });
            return { data: fakeRowA, error: null };
          },
          then(resolve) { resolve({ data: null, error: null }); },
        });
        conversations = [
          { id: 'chatA', supabaseId: 'chatA', title: 'Chat A', messages: [
            { role: 'user', text: 'hi A', time: new Date().toISOString() },
            { role: 'ai', text: 'old A answer', time: new Date().toISOString() },
          ], isPinned: false, updatedAt: 't0' },
          { id: 'chatB', supabaseId: 'chatB', title: 'Chat B', messages: [
            { role: 'user', text: 'hi B', time: new Date().toISOString() },
            { role: 'ai', text: 'REAL_B_ANSWER', time: new Date().toISOString() },
          ], isPinned: false, updatedAt: 't0' },
        ];
        loadConversation('chatA');
        lastSeenOpenChatUpdatedAt = 't0';
      });
      await page.evaluate(() => { applyRemoteMessagesUpdate(); });
      await page.waitForTimeout(100);
      await page.evaluate(() => { loadConversation('chatB'); }); // opened chat B before A's fetch resolved
      await page.evaluate(() => { window.__resolveFakeChats && window.__resolveFakeChats(); });
      await page.waitForTimeout(300);
      const bodyText = await page.locator('#chatWindow').innerText();
      if (bodyText.includes('LATE_A_ANSWER') || bodyText.includes('old A answer')) {
        throw new Error(`chat A's late answer leaked into chat B's view: ${JSON.stringify(bodyText)}`);
      }
      const chatBCorrupted = await page.evaluate(() =>
        conversations.find(c => c.id === 'chatB').messages.some(m => m.text && m.text.includes('LATE_A_ANSWER')));
      if (chatBCorrupted) throw new Error("chat A's late answer was pushed onto chat B's own in-memory messages");
    } finally {
      await page.close();
    }
  });

  // Regression: a normal send with no race at all still streams in and renders the real answer.
  await test('regression: a normal send with no interruption still streams the answer in', async () => {
    const page = await browser.newPage();
    try {
      await page.route('**/chat', async (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        await route.fulfill({
          status: 200, contentType: 'text/plain',
          body: 'VISUAL_INTENT: no\nChapter: Test Chapter\n\nNORMAL_ANSWER_BODY',
        });
      });
      await page.goto(baseUrl + '/chat.html', { waitUntil: 'load' });
      await page.fill('#welcomeInput', 'normal question');
      await page.click('#welcomeSend');
      // Waits for the real text, not just the bubble element -- ensureAiRow creates the (still
      // empty) bubble the instant the first chunk arrives, and renderStreamingText fills it in
      // a beat later, so asserting on the element alone is a test-timing race, not a fix race.
      await page.waitForFunction(
        () => document.querySelector('.message-bubble.ai')?.innerText.includes('NORMAL_ANSWER_BODY'),
        { timeout: 5000 }
      );
      if (await page.locator('#welcome').count() !== 0) throw new Error('welcome screen should be gone once a real conversation exists');
    } finally {
      await page.close();
    }
  });

  // Regression: opening a chat from the sidebar still renders its messages with no welcome
  // screen left behind.
  await test('regression: opening a chat renders its messages with no welcome screen left behind', async () => {
    const page = await browser.newPage();
    try {
      await page.goto(baseUrl + '/chat.html', { waitUntil: 'load' });
      await page.evaluate(() => {
        conversations = [{
          id: 'chatC', supabaseId: 'chatC', title: 'Chat C',
          messages: [
            { role: 'user', text: 'hello', time: new Date().toISOString() },
            { role: 'ai', text: 'OPENED_CHAT_ANSWER', time: new Date().toISOString() },
          ],
          isPinned: false, updatedAt: 't0',
        }];
        loadConversation('chatC');
      });
      const welcomeVisible = await page.locator('#welcome').count();
      const bodyText = await page.locator('#chatWindow').innerText();
      if (welcomeVisible !== 0) throw new Error('welcome screen should not show once a real chat is open');
      if (!bodyText.includes('OPENED_CHAT_ANSWER')) throw new Error(`expected the opened chat's messages to render, got ${JSON.stringify(bodyText)}`);
    } finally {
      await page.close();
    }
  });

  await browser.close();
  server.close();

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
