// Shared helper for test-*.js files that extract real functions/blocks out of chat.html via
// marker strings (the same convention test-match-pair-split.js/test-paste-parser.js use for other
// pages). chat.html's own big inline <script> and <style> blocks now live in external files
// (chat.app.js, chat.app.css -- see tools/extract_chat_inline.py), so a plain
// fs.readFileSync('chat.html') no longer contains the code most of these markers point at.
// readChatHtmlCombined() reads chat.html and splices chat.app.js/chat.app.css's content back in
// at the exact tag positions that replaced them, in the same order -- every existing marker
// string still finds the same text at the same relative position, unchanged.
'use strict';
const fs = require('fs');
const path = require('path');

const SCRIPT_TAG = '<script src="/chat.app.js"></script>';
const STYLE_TAG = '<link rel="stylesheet" href="/chat.app.css">';

function readChatHtmlCombined(dir) {
  dir = dir || __dirname;
  const html = fs.readFileSync(path.join(dir, 'chat.html'), 'utf8');
  const js = fs.readFileSync(path.join(dir, 'chat.app.js'), 'utf8');
  const css = fs.readFileSync(path.join(dir, 'chat.app.css'), 'utf8');
  if (!html.includes(SCRIPT_TAG)) {
    throw new Error(`readChatHtmlCombined: chat.html no longer has ${SCRIPT_TAG} -- did it move or get renamed?`);
  }
  if (!html.includes(STYLE_TAG)) {
    throw new Error(`readChatHtmlCombined: chat.html no longer has ${STYLE_TAG} -- did it move or get renamed?`);
  }
  return html
    .replace(SCRIPT_TAG, `<script>\n${js}</script>`)
    .replace(STYLE_TAG, `<style>\n${css}</style>`);
}

module.exports = { readChatHtmlCombined };
