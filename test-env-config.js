// Unit tests for env-config.js's host-based switch between the production and staging
// backend/Supabase config. Same no-framework convention as test-paste-parser.js: runs the real
// file straight out of disk via Node's `vm` module (not a copy-pasted duplicate of the host
// check), with a throwaway `window` object standing in for the browser global, so a change to
// the file's actual logic is what this test exercises. Run with: node test-env-config.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const SOURCE = fs.readFileSync(path.join(__dirname, 'env-config.js'), 'utf8');

const PRODUCTION = {
  API_BASE: 'https://neet-ai-production.up.railway.app',
  SUPABASE_URL: 'https://hvhnfttrfouajlyhvunq.supabase.co',
  SUPABASE_KEY: 'sb_publishable_MhYQksUcHaJur_Yzf5Dj2w_GNPUisxB', // pragma: allowlist secret -- publishable key, public by design
};

const STAGING = {
  API_BASE: 'https://neet-ai-staging-production.up.railway.app',
  SUPABASE_URL: 'https://hyejyrvxkbvjecfapryj.supabase.co',
  SUPABASE_KEY: 'sb_publishable_BK_wP2t-qWV_lqysWG8lMw_5CAkRmbt', // pragma: allowlist secret -- publishable key, public by design
};

function runFor(hostname) {
  const windowStub = { location: { hostname } };
  const sandbox = { window: windowStub };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox, { filename: 'env-config.js' });
  // Copied into a plain object literal (this realm's Object.prototype, not the vm context's) so
  // assert.deepStrictEqual's prototype check doesn't fail the comparison on its own.
  return Object.assign({}, sandbox.window.NEET_ENV);
}

let failures = 0;
function check(label, actual, expected) {
  try {
    assert.deepStrictEqual(actual, expected);
    console.log(`  PASS: ${label}`);
  } catch (e) {
    failures++;
    console.log(`  FAIL: ${label} -- got ${JSON.stringify(actual)}, expected ${JSON.stringify(expected)}`);
  }
}

// A dev. host (the staging frontend's real hostname) gets the staging config.
check('dev.neet-ai.com uses the staging config', runFor('dev.neet-ai.com'), STAGING);

// Any hostname containing "staging" also counts, per the task's own rule -- covers a Vercel
// preview/staging subdomain that isn't literally "dev.*".
check('neet-ai-staging.vercel.app uses the staging config', runFor('neet-ai-staging.vercel.app'), STAGING);
check('something-staging-preview.example.com uses the staging config', runFor('something-staging-preview.example.com'), STAGING);

// The real production hosts must keep exactly the production config -- byte-for-byte the same
// values that used to be hardcoded on every page.
check('neet-ai.com (bare apex, no "dev." prefix) uses the production config', runFor('neet-ai.com'), PRODUCTION);
check('www.neet-ai.com uses the production config', runFor('www.neet-ai.com'), PRODUCTION);
check('neet-ai-jet.vercel.app (the real deployed frontend) uses the production config', runFor('neet-ai-jet.vercel.app'), PRODUCTION);

// An unknown/arbitrary host (local dev on a plain IP, a typo'd domain, anything not recognized)
// must fall back to production, never staging -- staging is the opt-in case, not the default.
check('127.0.0.1 (local dev/test) uses the production config', runFor('127.0.0.1'), PRODUCTION);
check('localhost uses the production config', runFor('localhost'), PRODUCTION);
check('some-unknown-host.example.com uses the production config', runFor('some-unknown-host.example.com'), PRODUCTION);

// A host that merely contains "dev" without the "dev." prefix (e.g. a developer's own domain)
// must NOT be treated as staging -- only an exact "dev." prefix counts, same as theme.js's badge.
check('developer-blog.com (contains "dev" but not as a "dev." prefix) uses the production config', runFor('developer-blog.com'), PRODUCTION);

if (failures) {
  console.log(`\n${failures} check(s) FAILED`);
  process.exit(1);
} else {
  console.log('\nAll checks passed');
}
