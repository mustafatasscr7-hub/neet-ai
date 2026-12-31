// Tests for chat.html's "unfinished answer" handling: a dropped/cut-off stream (client
// disconnect, provider error after some chunks, a deliberate Stop click) that DID manage to
// stream some real text before failing is saved as an honest unfinished message instead of
// being silently thrown away -- see saveUnfinishedAnswer and addMessageRow's own
// msgObj.unfinished branch in chat.html, and server.py's own "Dropped-answer billing" header for
// the matching server-side half (the student is never charged for it either).
//
// Run with: node test-chat-unfinished-answer.js
// Same no-framework, vm-extraction convention as test-chat-ncert-figures.js/
// test-chat-sync-client.js: loads the real functions straight out of chat.html. No real DOM
// available in plain Node, so this uses a small hand-rolled fake element/document -- just enough
// className/dataset/innerHTML/appendChild/querySelector support for what these functions touch,
// not a general-purpose DOM.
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
  const endIdx = html.indexOf(endMarker, startIdx);
  assert(startIdx !== -1 && endIdx !== -1 && endIdx > startIdx,
    `could not locate block in chat.html -- did a surrounding comment/signature move? start=${startIdx} end=${endIdx}`);
  return html.slice(startIdx, endIdx);
}

const addMessageRowBlock = extractBlock(
  'function addMessageRow(role, text, userQuestion, msgIndex, diagram, msgObj, beforeNode) {',
  'function plainTextFromMarkdown(text) {'
);
const saveUnfinishedBlock = extractBlock(
  "    // Shared tail of streamAIResponse's own persistence block",
  '    function editMessage(btn) {'
);

// ---------------- minimal fake DOM: just enough for these two blocks ----------------

function parseSimpleSelector(sel) {
  const classes = [];
  const classRe = /\.([a-zA-Z0-9_-]+)/g;
  let m;
  while ((m = classRe.exec(sel))) classes.push(m[1]);
  const attrM = sel.match(/\[([a-zA-Z0-9_-]+)="([^"]*)"\]/);
  return { classes, attr: attrM ? attrM[1] : null, attrVal: attrM ? attrM[2] : null };
}

function elementMatches(el, parsed) {
  const elClasses = (el.className || '').split(/\s+/).filter(Boolean);
  if (!parsed.classes.every(c => elClasses.includes(c))) return false;
  if (parsed.attr !== null && (el.attrs || {})[parsed.attr] !== parsed.attrVal) return false;
  return true;
}

class FakeElement {
  constructor(tag) {
    this.tag = tag;
    this.className = '';
    this.attrs = {};
    this.dataset = {};
    this.style = {};
    this.children = [];
    this.parentElement = null;
    this._innerHTML = '';
    this.onclick = null;
  }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(v) {
    // Simplistic on purpose: real innerHTML parsing isn't needed here, only (a) the raw string
    // for assertions and (b) clearing any previously-appended children, same observable effect
    // as a real innerHTML overwrite.
    this._innerHTML = v;
    this.children = [];
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  appendChild(child) { this.children.push(child); child.parentElement = this; return child; }
  insertBefore(child) { this.children.push(child); child.parentElement = this; return child; }
  removeChild(child) { const i = this.children.indexOf(child); if (i !== -1) this.children.splice(i, 1); }
  remove() { if (this.parentElement) this.parentElement.removeChild(this); }
  querySelector(sel) {
    const parsed = parseSimpleSelector(sel);
    const stack = [...this.children];
    while (stack.length) {
      const el = stack.shift();
      if (elementMatches(el, parsed)) return el;
      stack.push(...el.children);
    }
    return null;
  }
}

function fakeDocument() {
  return { createElement: tag => new FakeElement(tag) };
}

// Builds the exact small DOM tree saveUnfinishedAnswer expects to find for an existing message
// row: .message-row.ai[data-msg-index="N"] > .message-content > [.message-bubble, .message-actions?]
function buildFakeAiRow(aiIndex, { withActions = false } = {}) {
  const row = new FakeElement('div');
  row.className = 'message-row ai';
  row.attrs['data-msg-index'] = String(aiIndex);
  const contentWrapper = new FakeElement('div');
  contentWrapper.className = 'message-content ai';
  const bubble = new FakeElement('div');
  bubble.className = 'message-bubble ai';
  bubble.innerHTML = '<div class="bubble-text">old content</div>';
  contentWrapper.appendChild(bubble);
  if (withActions) {
    const actions = new FakeElement('div');
    actions.className = 'message-actions';
    contentWrapper.appendChild(actions);
  }
  row.appendChild(contentWrapper);
  return { row, contentWrapper, bubble };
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
    console.log('    ' + e.stack);
  }
}

// ---------------- addMessageRow's own msgObj.unfinished branch ----------------

function makeAddMessageRowModule() {
  const sandbox = {
    console,
    document: fakeDocument(),
    t: (ns, key) => `T:${ns}.${key}`,
    parseWithMath: s => `PWM(${s})`,
    SHARE_MODE: false,
    chatWindow: new FakeElement('div'),
    scrollBottom: () => {},
  };
  vm.createContext(sandbox);
  const wrapped = `(function() { ${addMessageRowBlock}\nreturn { addMessageRow }; })()`;
  const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted addMessageRow)' });
  return { mod, sandbox };
}

(async () => {
  console.log('addMessageRow -- msgObj.unfinished renders partial text + the "didn\'t finish" notice, no normal actions row');

  await test('shows the partial text and the unanswered-notice (text + Retry button), not the normal actions row', () => {
    const { mod } = makeAddMessageRowModule();
    const msgObj = { role: 'ai', text: 'Osmosis is the movement of', unfinished: true, time: new Date().toISOString() };
    const bubble = mod.addMessageRow('ai', msgObj.text, 'explain osmosis', 3, undefined, msgObj);
    assert(bubble.innerHTML.includes('PWM(Osmosis is the movement of)'), bubble.innerHTML);
    const row = bubble.parentElement.parentElement; // bubble -> contentWrapper -> row
    const notice = row.querySelector('.unanswered-notice');
    assert(notice, 'expected an .unanswered-notice element');
    assert(notice.innerHTML.includes('T:chat.answerDidntFinish'), notice.innerHTML);
    assert(notice.innerHTML.includes('T:chat.retry'), notice.innerHTML);
    assert(notice.innerHTML.includes("onclick=\"retryMessage(this)\""), notice.innerHTML);
    assert(!row.querySelector('.message-actions'), 'an unfinished message must never get the normal Copy/Share/thumbs actions row');
  });

  await test('SHARE_MODE: the partial text still shows, but no Retry affordance at all', () => {
    const sandbox = {
      console,
      document: fakeDocument(),
      t: (ns, key) => `T:${ns}.${key}`,
      parseWithMath: s => `PWM(${s})`,
      SHARE_MODE: true,
      chatWindow: new FakeElement('div'),
      scrollBottom: () => {},
    };
    vm.createContext(sandbox);
    const wrapped = `(function() { ${addMessageRowBlock}\nreturn { addMessageRow }; })()`;
    const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted addMessageRow, SHARE_MODE)' });
    const msgObj = { role: 'ai', text: 'partial', unfinished: true };
    const bubble = mod.addMessageRow('ai', msgObj.text, 'q', 3, undefined, msgObj);
    assert(bubble.innerHTML.includes('PWM(partial)'), bubble.innerHTML);
    const row = bubble.parentElement.parentElement;
    assert(!row.querySelector('.unanswered-notice'), 'a shared read-only snapshot must never show a Retry button');
  });

  await test('a normal (non-unfinished) ai message is completely unaffected by this branch', () => {
    const { mod, sandbox } = makeAddMessageRowModule();
    // Past the unfinished early-return, the real addMessageRow continues into its normal
    // metaHtml/NCERT-card/actions-row logic -- outside this test's scope, so stubbed minimally
    // just to let that path run without throwing.
    sandbox.getActiveNcertQuotes = () => null;
    sandbox.extractAnswerMeta = text => ({ cleanText: text, metaHtml: '', chapterText: '' });
    sandbox.renderNcertSectionsCardHtml = () => '';
    sandbox.hydrateNcertFigureImages = () => {};
    sandbox.renderMermaidBlocksIn = () => {};
    sandbox.buildActionsDiv = () => new FakeElement('div');
    sandbox.buildShareActionsDiv = () => new FakeElement('div');
    const msgObj = { role: 'ai', text: 'VISUAL_INTENT: no\n\nAnswer:\n- real complete answer' };
    const bubble = mod.addMessageRow('ai', msgObj.text, 'q', 3, undefined, msgObj);
    const row = bubble.parentElement.parentElement;
    assert(!row.querySelector('.unanswered-notice'), 'a real answer must never show the unfinished notice');
  });

  // ---------------- saveUnfinishedAnswer ----------------

  console.log('\nsaveUnfinishedAnswer -- saves the partial text, renders it, never destroys a real existing answer');

  function makeSaveModule({ currentConversation, chatWindowRow, client, conversations, currentId } = {}) {
    const calls = { persist: 0 };
    const fakeChatWindow = new FakeElement('div');
    if (chatWindowRow) fakeChatWindow.appendChild(chatWindowRow);
    const sandbox = {
      console, Date,
      document: fakeDocument(),
      currentConversation: currentConversation || [],
      chatWindow: fakeChatWindow,
      t: (ns, key) => `T:${ns}.${key}`,
      parseWithMath: s => `PWM(${s})`,
      conversations: conversations || [],
      currentId: currentId || 'chat1',
      client: client || { auth: { getSession: async () => ({ data: { session: null } }) } },
    };
    vm.createContext(sandbox);
    const wrapped = `(function() { ${saveUnfinishedBlock}\nreturn { saveUnfinishedAnswer, persistConversationSilently }; })()`;
    const mod = vm.runInContext(wrapped, sandbox, { filename: 'chat.html (extracted saveUnfinishedAnswer)' });
    return { mod, sandbox, fakeChatWindow };
  }

  await test('a fresh slot (no prior message) saves the partial text and renders the bubble + notice', async () => {
    const currentConversation = [{ role: 'user', text: 'explain osmosis' }];
    const { row, bubble, contentWrapper } = buildFakeAiRow(1);
    const { mod, sandbox } = makeSaveModule({ currentConversation, chatWindowRow: row });
    mod.saveUnfinishedAnswer(1, 'Osmosis is the movement', null);
    // Field-by-field, not a whole-object deepStrictEqual -- the saved message object is
    // constructed inside the vm sandbox's own realm, so it structurally matches but isn't
    // prototype-identical to a plain object literal written out here.
    assert.strictEqual(currentConversation[1].role, 'ai');
    assert.strictEqual(currentConversation[1].text, 'Osmosis is the movement');
    assert.strictEqual(currentConversation[1].unfinished, true);
    assert(typeof currentConversation[1].time === 'string' && currentConversation[1].time, currentConversation[1].time);
    assert(bubble.innerHTML.includes('PWM(Osmosis is the movement)'), bubble.innerHTML);
    assert(contentWrapper.querySelector('.unanswered-notice'), 'expected the notice to be appended');
  });

  await test('a retry target (existing row/bubble passed directly) is reused, not duplicated', async () => {
    const currentConversation = [{ role: 'user', text: 'q' }];
    const { row, bubble, contentWrapper } = buildFakeAiRow(1, { withActions: true });
    const { mod } = makeSaveModule({ currentConversation });
    mod.saveUnfinishedAnswer(1, 'partial retry text', { row, bubble });
    assert(bubble.innerHTML.includes('PWM(partial retry text)'), bubble.innerHTML);
    assert(!contentWrapper.querySelector('.message-actions'), 'the old actions row must be removed -- none of it applies to a fragment');
    assert(contentWrapper.querySelector('.unanswered-notice'), 'expected the notice to be appended');
  });

  await test('never overwrites a REAL complete answer already at that index -- the exact showErrorBubble protection', async () => {
    const realAnswer = { role: 'ai', text: 'A complete, good answer', versions: [{ text: 'A complete, good answer' }], activeVersionIndex: 0 };
    const currentConversation = [{ role: 'user', text: 'q' }, realAnswer];
    const { row, bubble } = buildFakeAiRow(1, { withActions: true });
    const { mod } = makeSaveModule({ currentConversation });
    mod.saveUnfinishedAnswer(1, 'a new partial fragment from a failed retry', { row, bubble });
    assert.strictEqual(currentConversation[1], realAnswer, 'the real answer object must be left completely untouched');
    assert(bubble.innerHTML.includes('old content'), 'the bubble must still show the original answer, not the discarded fragment');
  });

  await test('DOES overwrite an existing message that was ALREADY unfinished (nothing good to protect)', async () => {
    const currentConversation = [{ role: 'user', text: 'q' }, { role: 'ai', text: 'first partial try', unfinished: true }];
    const { row, bubble } = buildFakeAiRow(1);
    const { mod } = makeSaveModule({ currentConversation });
    mod.saveUnfinishedAnswer(1, 'second, different partial try', { row, bubble });
    assert.strictEqual(currentConversation[1].text, 'second, different partial try', currentConversation[1]);
    assert(currentConversation[1].unfinished === true);
    assert(bubble.innerHTML.includes('PWM(second, different partial try)'), bubble.innerHTML);
  });

  await test('persists to Supabase when logged in with a saved chat (same mechanism a complete answer already uses)', async () => {
    const currentConversation = [{ role: 'user', text: 'q' }];
    const { row, bubble } = buildFakeAiRow(1);
    const updateCalls = [];
    const fakeConv = { id: 'chat1', supabaseId: 'sb-1', messages: [] };
    const client = {
      auth: { getSession: async () => ({ data: { session: { user: { id: 'u1' } } } }) },
      from: table => ({
        update: data => ({
          eq: () => ({ eq: () => { updateCalls.push({ table, data }); return Promise.resolve({}); } }),
        }),
      }),
    };
    const { mod } = makeSaveModule({ currentConversation, client, conversations: [fakeConv], currentId: 'chat1' });
    mod.saveUnfinishedAnswer(1, 'partial', { row, bubble });
    await new Promise(r => setTimeout(r, 10));
    assert.strictEqual(fakeConv.messages, currentConversation, 'conv.messages is repointed at the live array, same as persistConversationSilently always does');
    assert.strictEqual(updateCalls.length, 1, updateCalls);
    assert.strictEqual(updateCalls[0].data.messages, currentConversation);
  });

  console.log(`\nTOTAL: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();
