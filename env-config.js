// Picks the backend/Supabase config by hostname, so every page that used to hardcode the
// production values can read them from window.NEET_ENV instead. Production behaviour is
// byte-for-byte unchanged: any host that isn't a staging host still gets exactly the same
// literal values that used to be hardcoded everywhere. Same staging-host check as theme.js's
// own STAGING badge (host.startsWith('dev.') or host.includes('staging')), so the two never
// disagree about which host counts as staging.
//
// Must be the first script tag on every page (before sentry-init.js and api-device.js, which
// also read window.NEET_ENV) and has no dependency of its own.
(function () {
  var host = window.location.hostname;
  var isStaging = host.startsWith('dev.') || host.includes('staging');
  window.NEET_ENV = isStaging ? {
    API_BASE: 'https://neet-ai-staging-production.up.railway.app',
    SUPABASE_URL: 'https://hyejyrvxkbvjecfapryj.supabase.co',
    SUPABASE_KEY: 'sb_publishable_BK_wP2t-qWV_lqysWG8lMw_5CAkRmbt' // pragma: allowlist secret -- publishable key, public by design
  } : {
    API_BASE: 'https://neet-ai-production.up.railway.app',
    SUPABASE_URL: 'https://hvhnfttrfouajlyhvunq.supabase.co',
    SUPABASE_KEY: 'sb_publishable_MhYQksUcHaJur_Yzf5Dj2w_GNPUisxB' // pragma: allowlist secret -- publishable key, public by design
  };
})();
