// Unit test for i18n.js's TRANSLATIONS dictionary: every namespace's English and Hindi key sets
// must stay identical, so a language switch never silently falls back to a missing Hindi string
// (or vice versa). Also checks that the new accessibility-labelling keys this audit added are
// actually present with non-empty values in both languages, and that none of them contain an
// em dash.
// Run with: node test-i18n-key-parity.js
//
// No test framework/build step in this repo -- extracts just the `const TRANSLATIONS = {...}`
// object literal (brace-matched, not a naive string slice) and evaluates it in a bare vm context,
// since i18n.js's own top-level code calls document.createElement at module load and can't run
// outside a real page.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const src = fs.readFileSync(path.join(__dirname, 'i18n.js'), 'utf8');
const startIdx = src.indexOf('const TRANSLATIONS = {');
assert(startIdx !== -1, 'could not find "const TRANSLATIONS = {" in i18n.js -- did it move or get renamed?');
let depth = 0, i = src.indexOf('{', startIdx), endIdx = -1;
for (; i < src.length; i++) {
  if (src[i] === '{') depth++;
  else if (src[i] === '}') { depth--; if (depth === 0) { endIdx = i + 1; break; } }
}
assert(endIdx !== -1, 'could not find the end of the TRANSLATIONS object literal in i18n.js');
const block = src.slice(startIdx, endIdx);

const sandbox = {};
vm.createContext(sandbox);
vm.runInContext(block + '\nthis.TRANSLATIONS = TRANSLATIONS;', sandbox, { filename: 'i18n.js (extracted TRANSLATIONS)' });
const TRANSLATIONS = sandbox.TRANSLATIONS;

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

console.log(`i18n.js: TRANSLATIONS has ${Object.keys(TRANSLATIONS).length} namespace(s)`);

for (const ns of Object.keys(TRANSLATIONS)) {
  test(`${ns}: English and Hindi have the exact same key set`, () => {
    const enKeys = Object.keys(TRANSLATIONS[ns].en || {}).sort();
    const hiKeys = Object.keys(TRANSLATIONS[ns].hi || {}).sort();
    const enOnly = enKeys.filter(k => !hiKeys.includes(k));
    const hiOnly = hiKeys.filter(k => !enKeys.includes(k));
    assert.deepStrictEqual(enOnly, [], `keys only in en.${ns}: ${enOnly.join(', ')}`);
    assert.deepStrictEqual(hiOnly, [], `keys only in hi.${ns}: ${hiOnly.join(', ')}`);
  });
}

// The specific keys this accessibility audit added -- pinned by name so a future refactor that
// silently drops or empties one of them (rather than removing it from both languages together,
// which the generic key-parity check above would still catch) still fails loudly here.
const NEW_KEYS = [
  ['common', 'openCloseSidebar'],
  ['common', 'selectLanguage'],
  ['common', 'stemDiagramAlt'],
  ['common', 'optionDiagramAlt'],
  ['common', 'ncertFigureAlt'],
  ['chat', 'send'],
  ['chat', 'sendMessage'],
  ['chat', 'stopGenerating'],
  ['chat', 'removeAttachment'],
  ['chat', 'shareChatAction'],
  ['chat', 'mermaidModalClose'],
  ['chat', 'pyqModalClose'],
  ['chat', 'diagramModalClose'],
  ['chat', 'settingsModalClose'],
];

console.log('\nNew accessibility-labelling keys: present, non-empty, no em dash, in both languages');
for (const [ns, key] of NEW_KEYS) {
  test(`${ns}.${key}`, () => {
    const en = TRANSLATIONS[ns].en[key];
    const hi = TRANSLATIONS[ns].hi[key];
    assert(typeof en === 'string' && en.trim().length > 0, `en.${ns}.${key} is missing or empty`);
    assert(typeof hi === 'string' && hi.trim().length > 0, `hi.${ns}.${key} is missing or empty`);
    assert(!en.includes('\u2014') && !hi.includes('\u2014'), `${ns}.${key} contains an em dash`);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
if (failed > 0) process.exitCode = 1;
