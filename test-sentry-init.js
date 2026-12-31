// Unit tests for sentry-init.js: the host -> environment mapping, the API-failure title/
// fingerprint, and skipping 401/429 as events (still breadcrumbed).
//
// Same no-framework convention as test-error-formatter.js: loads the real file via Node's `vm`
// module, but as a whole standalone script (not extracted from inside an HTML <script> tag --
// sentry-init.js is already its own file) against a fake `window`/`Sentry` sandbox so each
// assertion runs against the real, unmodified source. A fresh sandbox per host, since
// environment is decided once at load time from window.location.hostname.
//
// Run with: node test-sentry-init.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const SOURCE = fs.readFileSync(path.join(__dirname, 'sentry-init.js'), 'utf8');

function makeFakeSentry() {
  const state = { initArgs: null, tags: {}, messages: [], exceptions: [], breadcrumbs: [] };
  let currentScope = null;
  const sentry = {
    init(opts) { state.initArgs = opts; },
    setTag(k, v) { state.tags[k] = v; },
    setUser() {},
    breadcrumbsIntegration(opts) { return { name: 'Breadcrumbs', opts }; },
    withScope(fn) {
      const scope = {
        tags: {}, level: null, fingerprint: null,
        setTag(k, v) { this.tags[k] = v; },
        setLevel(l) { this.level = l; },
        setFingerprint(f) { this.fingerprint = f; },
      };
      currentScope = scope;
      fn(scope);
      currentScope = null;
    },
    captureMessage(msg) { state.messages.push({ msg, scope: currentScope }); },
    captureException(err) { state.exceptions.push({ err, scope: currentScope }); },
    addBreadcrumb(b) { state.breadcrumbs.push(b); },
  };
  return { state, sentry };
}

function load(hostname, pathname) {
  const { state, sentry } = makeFakeSentry();
  const sandbox = {};
  sandbox.window = sandbox; // window === the global object, same as a real classic <script>
  sandbox.Sentry = sentry;
  sandbox.location = { hostname: hostname || '', pathname: pathname || '/chat.html' };
  sandbox.localStorage = { getItem: () => null };
  sandbox.console = console;
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox, { filename: 'sentry-init.js' });
  return { sandbox, state };
}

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

console.log('detectEnvironment: host -> environment mapping');
test('neet-ai-jet.vercel.app is production', () => {
  const { state } = load('neet-ai-jet.vercel.app');
  assert.strictEqual(state.initArgs.environment, 'production');
});
test('neet-ai.com is production', () => {
  const { state } = load('neet-ai.com');
  assert.strictEqual(state.initArgs.environment, 'production');
});
test('www.neet-ai.com is production', () => {
  const { state } = load('www.neet-ai.com');
  assert.strictEqual(state.initArgs.environment, 'production');
});
test('neet-ai-staging.vercel.app is staging', () => {
  const { state } = load('neet-ai-staging.vercel.app');
  assert.strictEqual(state.initArgs.environment, 'staging');
});
test('dev.neet-ai.com is staging', () => {
  const { state } = load('dev.neet-ai.com');
  assert.strictEqual(state.initArgs.environment, 'staging');
});
test('some other Vercel preview URL is preview, not production', () => {
  const { state } = load('neet-ai-git-feature-xyz-someteam.vercel.app');
  assert.strictEqual(state.initArgs.environment, 'preview');
});
test('localhost is preview', () => {
  const { state } = load('localhost');
  assert.strictEqual(state.initArgs.environment, 'preview');
});
test('empty hostname (file://) is preview, never throws', () => {
  const { state } = load('');
  assert.strictEqual(state.initArgs.environment, 'preview');
});
test('host matching is case-insensitive', () => {
  const { state } = load('DEV.NEET-AI.COM');
  assert.strictEqual(state.initArgs.environment, 'staging');
});

console.log('\ndetectEnvironment: release tag behavior is untouched');
test('release is still the hand-bumped commit sha, same as before this fix', () => {
  const { state } = load('neet-ai.com');
  assert.strictEqual(typeof state.initArgs.release, 'string');
  assert(state.initArgs.release.length > 0);
});

console.log('\n__sentryCaptureApiError: title and fingerprint');
test('title names the endpoint and status, never the old generic shape', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares', 500);
  assert.strictEqual(state.messages.length, 1);
  assert.strictEqual(state.messages[0].msg, 'API call failed: /shares 500');
});
test('an id segment in the endpoint is stripped from the title (groups with other ids)', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares/d59c591e-1111-2222-3333-444455556666/invites', 500);
  assert.strictEqual(state.messages[0].msg, 'API call failed: /shares/:id/invites 500');
});
test('a purely numeric id segment is also stripped', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/feedback/12345', 500);
  assert.strictEqual(state.messages[0].msg, 'API call failed: /feedback/:id 500');
});
test('fingerprint is ["api-call-failed", normalized endpoint, status] -- different ids group together', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares/aaaaaaaa-1111-2222-3333-444455556666', 500);
  sandbox.window.__sentryCaptureApiError('/shares/bbbbbbbb-1111-2222-3333-444455556666', 500);
  assert.strictEqual(state.messages.length, 2);
  // Array.from here (this file's own realm, not the vm sandbox's) -- otherwise deepStrictEqual
  // sees two different Array constructors across the vm/Node realm boundary and treats
  // identical-looking arrays as unequal.
  const fp0 = Array.from(state.messages[0].scope.fingerprint);
  const fp1 = Array.from(state.messages[1].scope.fingerprint);
  assert.deepStrictEqual(fp0, ['api-call-failed', '/shares/:id', '500']);
  assert.deepStrictEqual(fp0, fp1);
});
test('a different status produces a different fingerprint', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares', 500);
  sandbox.window.__sentryCaptureApiError('/shares', 503);
  assert.notDeepStrictEqual(
    Array.from(state.messages[0].scope.fingerprint),
    Array.from(state.messages[1].scope.fingerprint)
  );
});
test('the endpoint tag keeps the raw, un-stripped path (still searchable by exact id)', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares/d59c591e-1111-2222-3333-444455556666', 500);
  assert.strictEqual(state.messages[0].scope.tags.endpoint, '/shares/d59c591e-1111-2222-3333-444455556666');
  assert.strictEqual(state.messages[0].scope.tags.status, '500');
});
test('page/plan tags set at init time are untouched by a later API-error capture', () => {
  const { sandbox, state } = load('neet-ai.com', '/chat.html');
  assert.strictEqual(state.tags.page, 'chat');
  sandbox.window.__sentryCaptureApiError('/shares', 500);
  assert.strictEqual(state.tags.page, 'chat');
});

console.log('\n__sentryCaptureApiError: 401/429 are skipped as events, still breadcrumbed');
test('401 captures no event', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/me/context', 401);
  assert.strictEqual(state.messages.length, 0);
  assert.strictEqual(state.exceptions.length, 0);
});
test('429 captures no event', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares', 429);
  assert.strictEqual(state.messages.length, 0);
});
test('401/429 still leave a breadcrumb naming the status and normalized endpoint', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/shares/aaaaaaaa-1111-2222-3333-444455556666', 429);
  assert.strictEqual(state.breadcrumbs.length, 1);
  assert.strictEqual(state.breadcrumbs[0].data.status, '429');
  assert.strictEqual(state.breadcrumbs[0].data.endpoint, '/shares/:id');
});
test('a real failure (500) is still captured as an event, not swallowed like 401/429', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/chat', 500);
  assert.strictEqual(state.messages.length, 1);
  assert.strictEqual(state.breadcrumbs.length, 0);
});
test('413 is captured (an unexpected status), not skipped', () => {
  const { sandbox, state } = load('neet-ai.com');
  sandbox.window.__sentryCaptureApiError('/chat', 413);
  assert.strictEqual(state.messages.length, 1);
  assert.strictEqual(state.messages[0].msg, 'API call failed: /chat 413');
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
