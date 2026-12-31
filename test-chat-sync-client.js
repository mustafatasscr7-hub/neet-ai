// Unit tests for chat.html's cross-device chat sync client (GET /chats/sync polling). Run with:
// node test-chat-sync-client.js
//
// There's no test framework/build step in this repo (see package.json), so this loads the sync
// module straight out of the real HTML file (extracted from the same block described below) via
// Node's `vm` module and asserts against it directly -- no copy-pasted duplicate of the sync logic
// to drift out of sync with the real file. The module's own internal state (chatSyncUserId,
// lastSeenOpenChatUpdatedAt, pendingOpenChatAction) is reached through small accessor closures
// returned alongside its public functions, rather than by rewriting any of its `let`s -- the
// extracted source is used completely verbatim. Everything it reads/writes but doesn't declare
// itself (document, client, fetch, isStreaming, currentId, currentConversation, conversations,
// userScrolled, input, and the render/DOM helper functions) is supplied as fake sandbox globals.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

// chat.html's big inline <script>/<style> blocks now live in chat.app.js/chat.app.css (see
// tools/extract_chat_inline.py) -- this stitches them back in at the same positions so every
// marker below still finds the same text it always did.
const html = require('./test-html-helpers').readChatHtmlCombined(__dirname);
const startMarker = '// ---------- Cross-device chat sync (GET /chats/sync, polling) ----------';
const endMarker = 'function dismissDeviceWarningBanner() {';
const startIdx = html.indexOf(startMarker);
const endIdx = html.indexOf(endMarker, startIdx);
assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx, 'could not locate the chat-sync block in chat.html -- did the surrounding markers move?');
const syncSource = html.slice(startIdx, endIdx);

const exportNames = [
  'doChatSync', 'scheduleNextChatSync', 'startChatSync', 'stopChatSync',
  'applyRemoteMessagesUpdate', 'applyOpenChatDeletedElsewhere', 'refreshChatListDiff',
  'tryApplyPendingOpenChatAction', 'hasUnsentDraft', 'canApplyOpenChatChangeNow',
];
const accessors = `
  getPendingAction: () => pendingOpenChatAction,
  setPendingAction: (v) => { pendingOpenChatAction = v; },
  getLastSeenOpenChatUpdatedAt: () => lastSeenOpenChatUpdatedAt,
  setLastSeenOpenChatUpdatedAt: (v) => { lastSeenOpenChatUpdatedAt = v; },
  getChatSyncUserId: () => chatSyncUserId,
  setChatSyncUserId: (v) => { chatSyncUserId = v; },
  getChatViewToken: () => chatViewToken,
  setChatViewToken: (v) => { chatViewToken = v; },
`;

function fakeEl() {
  return { remove() {}, querySelector() { return null; }, appendChild() {}, classList: { add() {}, remove() {} } };
}

// Builds one fresh sandbox + module instance per test -- the sync module keeps module-level
// state (chatSyncUserId, timers, etag, ...), so tests must never share one.
function makeModule({ session, fetchImpl, supabaseFrom }) {
  const calls = { fetch: [], alerts: [], renderedRanges: [], scrollBottoms: 0, showWelcomeCalls: 0 };
  const state = {
    isStreaming: false,
    currentConversation: [],
    currentId: null,
    conversations: [],
    userScrolled: false,
    input: { value: '' },
    // Bumped by showWelcome/loadConversation/loadConversationFromSupabase in the real file
    // (none of which this extracted block declares or calls) whenever the view actually
    // changes -- applyRemoteMessagesUpdate compares against it to ignore a response that
    // arrives after the student has moved on. Stays at a fixed value for every test here except
    // the one that explicitly bumps it mid-poll, matching every other test's implicit "the
    // student stayed on the same chat the whole time" setup.
    chatViewToken: 0,
  };
  const sandbox = {
    console, Date, Math, Set, URL, encodeURIComponent, setTimeout, clearTimeout,
    document: {
      hidden: false,
      addEventListener() {},
      getElementById() { return fakeEl(); },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    },
    window: { addEventListener() {} },
    alert(msg) { calls.alerts.push(msg); },
    fetch(url, opts) { calls.fetch.push({ url, opts }); return fetchImpl(url, opts); },
    // doChatSync calls this (not fetch directly) for its one-retry-on-a-transient-blip behavior
    // (502/503/504 or a dropped connection -- see fetchWithSingleRetry's own comment in
    // chat.html, just above the extracted sync block's own start marker, which is why it isn't
    // part of syncSource and has to be supplied here same as every other outside dependency).
    // None of these tests' fetchImpl stubs return a 502/503/504 or throw a network TypeError, so
    // a plain passthrough to the sandbox's own fetch (still recorded in calls.fetch) is exactly
    // equivalent to the real function for everything exercised here.
    fetchWithSingleRetry(url, opts) { return sandbox.fetch(url, opts); },
    API_BASE: 'https://api.test',
    client: {
      auth: { getSession: async () => ({ data: { session } }) },
      from(table) { return supabaseFrom(table); },
    },
    get isStreaming() { return state.isStreaming; }, set isStreaming(v) { state.isStreaming = v; },
    get currentConversation() { return state.currentConversation; }, set currentConversation(v) { state.currentConversation = v; },
    get currentId() { return state.currentId; }, set currentId(v) { state.currentId = v; },
    get conversations() { return state.conversations; }, set conversations(v) { state.conversations = v; },
    get userScrolled() { return state.userScrolled; }, set userScrolled(v) { state.userScrolled = v; },
    get chatViewToken() { return state.chatViewToken; }, set chatViewToken(v) { state.chatViewToken = v; },
    input: state.input,
    renderMessageRange(messages, start, end) { calls.renderedRanges.push({ start, end }); },
    scrollBottom() { calls.scrollBottoms++; },
    displayableTitle(t) { return t; },
    updateHeaderTitle() {},
    createHistoryItem() { return fakeEl(); },
    refreshPinnedSectionVisibility() {},
    showWelcome() { calls.showWelcomeCalls++; },
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${syncSource}\nreturn { ${exportNames.join(', ')},\n${accessors} }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted chat-sync block)' });
  // Mirrors what startChatSync(userId) sets in real usage, without its side effect of also
  // firing an immediate, unawaited doChatSync() -- every test below exercises an
  // already-logged-in, already-started sync loop unless it explicitly says otherwise.
  if (session) mod.setChatSyncUserId(session.user.id);
  return { mod, state, calls };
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

const SESSION = { access_token: 'tok-a', user: { id: 'u-a' } };
const tableStub = (overrides = {}) => Object.assign({
  select() { return this; },
  eq() { return this; },
  in() { return this; },
  order: async () => ({ data: [], error: null }),
  single: async () => ({ data: null, error: null }),
}, overrides);

(async () => {
  console.log('chat_id query param: present only when a chat is open');
  await test('no open chat -> no chat_id in the URL; open chat -> chat_id included', async () => {
    const { mod, state, calls } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({ status: 304, ok: false, headers: { get: () => null } }),
      supabaseFrom: () => tableStub(),
    });
    state.currentId = null;
    await mod.doChatSync();
    assert(!calls.fetch[0].url.includes('chat_id'), calls.fetch[0].url);

    state.currentId = 'chat-123';
    await mod.doChatSync();
    assert(calls.fetch[1].url.includes('chat_id=chat-123'), calls.fetch[1].url);
  });

  console.log('304: nothing reconciled');
  await test('a 304 response never touches Supabase', async () => {
    let fromCalls = 0;
    const { mod, state } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({ status: 304, ok: false, headers: { get: () => null } }),
      supabaseFrom: () => { fromCalls++; return tableStub(); },
    });
    state.currentId = null;
    await mod.doChatSync();
    assert.strictEqual(fromCalls, 0);
  });

  console.log('changed token (200): the chat list is refetched');
  await test('a 200 response triggers refreshChatListDiff', async () => {
    let listFetched = false;
    const { mod, state } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({
        status: 200, ok: true, headers: { get: (h) => (h === 'ETag' ? '"etag-1"' : null) },
        json: async () => ({ latest_updated_at: 't1', chat_count: 1, chat: null }),
      }),
      supabaseFrom: () => tableStub({ select() { listFetched = true; return this; } }),
    });
    state.currentId = null;
    await mod.doChatSync();
    assert(listFetched);
  });

  console.log('open chat modified elsewhere');
  await test('applied immediately when not streaming and no draft', async () => {
    const freshMessages = [{ role: 'user', text: 'q' }, { role: 'ai', text: 'a' }, { role: 'user', text: 'q2' }, { role: 'ai', text: 'a2' }];
    const { mod, state, calls } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({
        status: 200, ok: true, headers: { get: (h) => (h === 'ETag' ? '"etag-2"' : null) },
        json: async () => ({ latest_updated_at: 't2', chat_count: 1, chat: { id: 'chat-1', updated_at: 't2' } }),
      }),
      supabaseFrom: (table) => table === 'chats'
        ? tableStub({ single: async () => ({ data: { messages: freshMessages, title: 'Chat', updated_at: 't2' }, error: null }) })
        : tableStub(),
    });
    state.currentId = 'chat-1';
    // Already known to the sidebar -- an existing open chat getting a new message, not a brand
    // new chat appearing, so refreshChatListDiff's new-chat path is never exercised here.
    state.conversations = [{ id: 'chat-1', title: 'Chat', messages: freshMessages.slice(0, 2), supabaseId: 'chat-1' }];
    state.currentConversation = freshMessages.slice(0, 2);
    mod.setLastSeenOpenChatUpdatedAt('t1');
    await mod.doChatSync();
    assert.strictEqual(calls.renderedRanges.length, 1);
    assert.deepStrictEqual(calls.renderedRanges[0], { start: 2, end: 4 });
    assert.strictEqual(state.currentConversation.length, 4);
    assert.strictEqual(mod.getPendingAction(), null);
  });

  console.log('open chat modified elsewhere, but the student already moved to another chat');
  await test('a response that arrives after chatViewToken changed is ignored, not applied', async () => {
    const freshMessages = [{ role: 'user', text: 'q' }, { role: 'ai', text: 'a' }, { role: 'user', text: 'q2' }, { role: 'ai', text: 'a2' }];
    let resolveSingle;
    let singleCalledResolve;
    const singleCalled = new Promise((r) => { singleCalledResolve = r; });
    const { mod, state, calls } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({
        status: 200, ok: true, headers: { get: (h) => (h === 'ETag' ? '"etag-2b"' : null) },
        json: async () => ({ latest_updated_at: 't2', chat_count: 1, chat: { id: 'chat-1', updated_at: 't2' } }),
      }),
      supabaseFrom: (table) => table === 'chats'
        ? tableStub({ single: () => { singleCalledResolve(); return new Promise((resolve) => { resolveSingle = resolve; }); } })
        : tableStub(),
    });
    state.currentId = 'chat-1';
    state.conversations = [{ id: 'chat-1', title: 'Chat', messages: freshMessages.slice(0, 2), supabaseId: 'chat-1' }];
    state.currentConversation = freshMessages.slice(0, 2);
    mod.setLastSeenOpenChatUpdatedAt('t1');
    const syncPromise = mod.doChatSync();
    // Waits for applyRemoteMessagesUpdate to actually be blocked on its own `chats` select
    // (not just assumed to be, which would race against doChatSync's own earlier awaits) before
    // simulating the student clicking New Chat (or opening a different chat) while that select
    // is still pending -- real usage bumps chatViewToken from inside showWelcome/
    // loadConversation; mirrored directly here since this sandbox's own stubs for those don't
    // touch the real one.
    await singleCalled;
    mod.setChatViewToken(mod.getChatViewToken() + 1);
    state.currentId = null;
    state.currentConversation = [];
    resolveSingle({ data: { messages: freshMessages, title: 'Chat', updated_at: 't2' }, error: null });
    await syncPromise;
    assert.strictEqual(calls.renderedRanges.length, 0, 'a late response must never render into whatever chat is open now');
    assert.strictEqual(state.currentConversation.length, 0, 'must never overwrite the chat the student switched to');
  });

  console.log('deferred while streaming / with a draft');
  await test('deferred while streaming, applied right as the stream ends', async () => {
    const freshMessages = [{ role: 'user', text: 'q' }, { role: 'ai', text: 'a' }, { role: 'user', text: 'q2' }, { role: 'ai', text: 'a2' }];
    const { mod, state, calls } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({
        status: 200, ok: true, headers: { get: (h) => (h === 'ETag' ? '"etag-3"' : null) },
        json: async () => ({ latest_updated_at: 't2', chat_count: 1, chat: { id: 'chat-1', updated_at: 't2' } }),
      }),
      supabaseFrom: (table) => table === 'chats'
        ? tableStub({ single: async () => ({ data: { messages: freshMessages, title: 'Chat', updated_at: 't2' }, error: null }) })
        : tableStub(),
    });
    state.currentId = 'chat-1';
    state.conversations = [{ id: 'chat-1', title: 'Chat', messages: freshMessages.slice(0, 2), supabaseId: 'chat-1' }];
    state.currentConversation = freshMessages.slice(0, 2);
    state.isStreaming = true;
    mod.setLastSeenOpenChatUpdatedAt('t1');
    await mod.doChatSync();
    assert.strictEqual(calls.renderedRanges.length, 0, 'nothing should apply mid-stream');
    assert.strictEqual(mod.getPendingAction(), 'modified');

    state.isStreaming = false;
    await mod.tryApplyPendingOpenChatAction();
    assert.strictEqual(calls.renderedRanges.length, 1, 'applies as soon as streaming stops');
    assert.strictEqual(state.currentConversation.length, 4);
    assert.strictEqual(mod.getPendingAction(), null);
  });

  await test('deferred while an unsent draft sits in the input box, applied once cleared', async () => {
    const freshMessages = [{ role: 'user', text: 'q' }, { role: 'ai', text: 'a' }, { role: 'user', text: 'q2' }, { role: 'ai', text: 'a2' }];
    const { mod, state, calls } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({
        status: 200, ok: true, headers: { get: (h) => (h === 'ETag' ? '"etag-4"' : null) },
        json: async () => ({ latest_updated_at: 't2', chat_count: 1, chat: { id: 'chat-1', updated_at: 't2' } }),
      }),
      supabaseFrom: (table) => table === 'chats'
        ? tableStub({ single: async () => ({ data: { messages: freshMessages, title: 'Chat', updated_at: 't2' }, error: null }) })
        : tableStub(),
    });
    state.currentId = 'chat-1';
    state.conversations = [{ id: 'chat-1', title: 'Chat', messages: freshMessages.slice(0, 2), supabaseId: 'chat-1' }];
    state.currentConversation = freshMessages.slice(0, 2);
    state.input.value = 'typing a follow-up...';
    mod.setLastSeenOpenChatUpdatedAt('t1');
    await mod.doChatSync();
    assert.strictEqual(calls.renderedRanges.length, 0, 'nothing should apply with an unsent draft');
    assert.strictEqual(mod.getPendingAction(), 'modified');

    state.input.value = '';
    await mod.tryApplyPendingOpenChatAction();
    assert.strictEqual(calls.renderedRanges.length, 1, 'applies once the draft is gone');
  });

  console.log('open chat deleted elsewhere');
  await test('plain notice and move to a new chat, deferred the same way', async () => {
    const { mod, state, calls } = makeModule({
      session: SESSION,
      fetchImpl: async () => ({
        status: 200, ok: true, headers: { get: (h) => (h === 'ETag' ? '"etag-5"' : null) },
        json: async () => ({ latest_updated_at: null, chat_count: 0, chat: null }),
      }),
      supabaseFrom: () => tableStub(),
    });
    state.currentId = 'chat-1';
    state.conversations = [{ id: 'chat-1', title: 'Chat', messages: [], supabaseId: 'chat-1' }];
    state.currentConversation = [{ role: 'user', text: 'q' }];
    state.isStreaming = true; // mid-stream: must not navigate away yet
    mod.setLastSeenOpenChatUpdatedAt('t1');
    await mod.doChatSync();
    assert.strictEqual(calls.alerts.length, 0, 'no notice while still streaming');
    assert.strictEqual(state.currentId, 'chat-1', 'chat not cleared yet');

    state.isStreaming = false;
    await mod.tryApplyPendingOpenChatAction();
    assert.strictEqual(calls.alerts.length, 1, 'plain notice shown once safe');
    assert.strictEqual(state.currentId, null, 'moved to a new chat');
    assert.strictEqual(state.currentConversation.length, 0);
    assert.strictEqual(calls.showWelcomeCalls, 1);
  });

  console.log('logged out');
  await test('no session mid-poll stops the sync loop', async () => {
    const { mod } = makeModule({
      session: null,
      fetchImpl: async () => { throw new Error('fetch should never be called once logged out'); },
      supabaseFrom: () => tableStub(),
    });
    mod.setChatSyncUserId('u-a');
    await mod.doChatSync();
    assert.strictEqual(mod.getChatSyncUserId(), null, 'stopChatSync ran once the session came back empty');
  });

  console.log(`\n${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
