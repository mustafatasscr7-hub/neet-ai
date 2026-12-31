// Shared Sentry setup for every page (user-facing, admin and contractor). Loaded right after
// sentry-bundle.min.js (a vendored, pinned copy of Sentry's own CDN bundle -- vendored instead of
// pointed at browser.sentry-cdn.com because that host isn't in vercel.json's script-src allowlist,
// and vendoring also means the SDK itself never depends on a third-party CDN being reachable; only
// the actual event upload, to the DSN's own ingest host, is external, and that's allowlisted in
// connect-src below).
//
// window.Sentry is undefined if sentry-bundle.min.js didn't load for any reason (CSP block, ad
// blocker, offline first load before the service worker/cache has it). Every helper below checks
// for that and no-ops instead of throwing, and this file is loaded before anything else touches
// the page, so a missing Sentry never breaks or delays the rest of the site.
(function () {
  "use strict";

  // Bumped by hand to the commit actually being deployed (see the repo's own release process) --
  // there's no build step here to inject it automatically. Falls back to no release tag rather
  // than a stale one if this ever drifts, which only affects how Sentry groups events by deploy,
  // nothing user-facing.
  var RELEASE = "a5ed3f10a797ed58fbc313cec993b50561f66242"; // pragma: allowlist secret -- a git commit sha, not a credential

  var DSN = "https://7092525c27d5abde0daaed70a71bc553@o4512124002762752.ingest.de.sentry.io/4512624702586960";
  // Falls back to the production origin if env-config.js (loaded right before this file on
  // every page) didn't run for any reason -- same "must never break the page" rule as the rest
  // of this file.
  var API_ORIGIN = (window.NEET_ENV && window.NEET_ENV.API_BASE) || "https://neet-ai-production.up.railway.app";

  // Which deploy this page is actually being served from -- the frontend's real-user hosts
  // first, the two staging hosts next, everything else (other Vercel preview URLs, localhost,
  // file://) as "preview" so it never gets mixed into either real bucket. Decided once at load
  // time from the page's own host, independent of which backend API_ORIGIN above happens to
  // point at.
  function detectEnvironment() {
    var host = (window.location && window.location.hostname || "").toLowerCase();
    if (host === "neet-ai-jet.vercel.app" || host === "neet-ai.com" || host === "www.neet-ai.com") return "production";
    if (host === "neet-ai-staging.vercel.app" || host === "dev.neet-ai.com") return "staging";
    return "preview";
  }

  // Collapses a path segment that's just an id (a UUID, or a plain numeric id) down to ":id" so
  // /shares/<uuid>/invites and /feedback/<uuid> group as "the same endpoint" regardless of which
  // row they happened to fail on -- used for the API-failure title/fingerprint below, never for
  // the raw "endpoint" tag (which keeps the real path so a specific failing request is still
  // searchable).
  var ID_SEGMENT_RE = /\/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=\/|$)|\/\d+(?=\/|$)/g;
  function normalizeEndpoint(endpoint) {
    return String(endpoint == null ? "" : endpoint).replace(ID_SEGMENT_RE, "/:id");
  }

  // Any field with one of these names is dropped outright wherever it shows up in extra/context/
  // breadcrumb data -- these are exactly the shapes a doubt, an answer or a login field take
  // across this app's own payloads, so no actual chat/account content ever reaches an event even
  // if some future call site attaches one of these as a tag or extra by mistake.
  var SENSITIVE_KEYS = ["message", "text", "content", "answer", "question", "prompt", "password"];
  var EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
  var PHONE_RE = /(?:\+?\d[\d\s-]{7,}\d)/g;
  var TOKEN_RE = /Bearer\s+[A-Za-z0-9._-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g;

  function scrubString(s) {
    return String(s)
      .replace(TOKEN_RE, "[redacted-token]")
      .replace(EMAIL_RE, "[redacted-email]")
      .replace(PHONE_RE, "[redacted-phone]");
  }

  function scrub(value) {
    if (value == null) return value;
    if (Array.isArray(value)) return value.map(scrub);
    if (typeof value === "object") {
      var out = {};
      for (var k in value) {
        if (!Object.prototype.hasOwnProperty.call(value, k)) continue;
        out[k] = SENSITIVE_KEYS.indexOf(k.toLowerCase()) !== -1 ? "[redacted]" : scrub(value[k]);
      }
      return out;
    }
    if (typeof value === "string") return scrubString(value);
    return value;
  }

  function stripUrl(url) {
    if (typeof url !== "string") return url;
    return url.split("?")[0];
  }

  // Deterministic but one-way enough that the raw id never travels as-is -- this isn't a security
  // boundary (user ids aren't secret), it's just what "anonymous hash" means for Sentry's "user"
  // field: identifies the same student across events without the id being readable at a glance in
  // the Sentry UI, and with no email/name/phone ever attached alongside it.
  function hashId(id) {
    var h = 0;
    for (var i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) | 0;
    return "u" + Math.abs(h).toString(36);
  }

  function pageName() {
    var path = window.location.pathname;
    if (/^\/share\//.test(path)) return "share";
    var file = path.split("/").pop();
    return (file || "index").replace(/\.html$/, "") || "index";
  }

  function knownPlan() {
    try { return localStorage.getItem("lastKnownPlan") || undefined; } catch (e) { return undefined; }
  }

  var SHARE_MODE = /^\/share\//.test(window.location.pathname);

  var HAS_SENTRY = !!window.Sentry;

  if (HAS_SENTRY) {
    try {
      Sentry.init({
        dsn: DSN,
        environment: detectEnvironment(),
        release: RELEASE || undefined,
        sendDefaultPii: false,
        tracesSampleRate: 0.05,
        // bundle.tracing.min.js (the variant loaded here) never ships Replay or Feedback code at
        // all, so there's nothing to disable there; this only turns off the one default
        // integration that *is* present and does capture page activity (console calls, raw fetch/
        // xhr events) -- kept to dom clicks and history navigation, which carry no request/response
        // content.
        integrations: function (defaults) {
          return defaults
            .filter(function (i) { return i.name !== "Breadcrumbs"; })
            .concat([Sentry.breadcrumbsIntegration({ console: false, fetch: false, xhr: false, dom: true, history: true, sentry: true })]);
        },
        ignoreErrors: [
          /ResizeObserver loop/i,
          /Failed to fetch/i,
          /NetworkError when attempting to fetch resource/i,
          /Load failed/i,
          /The user aborted a request/i,
          /AbortError/i,
          "Script error.",
        ],
        denyUrls: [
          /^chrome-extension:\/\//i,
          /^moz-extension:\/\//i,
          /^safari-extension:\/\//i,
          /^extension:\/\//i,
        ],
        // Both callbacks below run on every breadcrumb/event the SDK ever sees, so a throw
        // inside one isn't just a missed scrub: the SDK's own try/catch around the callback
        // call counts it as a "callback_error" drop and discards the breadcrumb/event outright,
        // with nothing surfacing to our own code or the console. Each is wrapped in its own
        // try/catch so a scrub bug degrades to stripping the variable data instead of losing
        // the event, and beforeSend in particular must always return the event object itself --
        // returning null/undefined there (not just throwing) is what tells the SDK to drop it.
        beforeBreadcrumb: function (breadcrumb) {
          try {
            if (!breadcrumb) return breadcrumb;
            if (breadcrumb.category === "console" || breadcrumb.category === "fetch" || breadcrumb.category === "xhr") return null;
            if (breadcrumb.data) breadcrumb.data = scrub(breadcrumb.data);
            if (breadcrumb.message) breadcrumb.message = scrubString(breadcrumb.message);
            return breadcrumb;
          } catch (e) {
            try { delete breadcrumb.data; } catch (e2) {}
            try { delete breadcrumb.message; } catch (e2) {}
            return breadcrumb;
          }
        },
        beforeSend: function (event) {
          try {
            if (event.request) {
              delete event.request.data;
              delete event.request.cookies;
              delete event.request.headers;
              delete event.request.query_string;
              if (event.request.url) event.request.url = stripUrl(event.request.url);
            }
            if (event.extra) event.extra = scrub(event.extra);
            if (event.contexts) event.contexts = scrub(event.contexts);
            if (event.message) event.message = scrubString(event.message);
            if (event.exception && event.exception.values) {
              event.exception.values.forEach(function (v) {
                if (v && v.value) v.value = scrubString(v.value);
              });
            }
            if (event.breadcrumbs && event.breadcrumbs.values) {
              event.breadcrumbs.values.forEach(function (b) {
                if (b.data) b.data = scrub(b.data);
                if (b.message) b.message = scrubString(b.message);
              });
            }
            return event;
          } catch (e) {
            try { delete event.request; } catch (e2) {}
            try { delete event.user; } catch (e2) {}
            try { delete event.extra; } catch (e2) {}
            try { delete event.contexts; } catch (e2) {}
            try { delete event.breadcrumbs; } catch (e2) {}
            return event;
          }
        },
      });

      Sentry.setTag("page", pageName());
      var plan = knownPlan();
      if (plan) Sentry.setTag("plan", plan);
      if (SHARE_MODE) Sentry.setTag("share_mode", "true");
    } catch (e) { /* must never break the page */ }
  }

  // Called from each page's own auth code once a real session is known (see chat.html's
  // client.auth.getSession() handler) -- never automatic, since sentry-init.js runs before any
  // page has looked up its session.
  window.__sentrySetUser = function (userId) {
    if (!HAS_SENTRY || !userId) return;
    try { Sentry.setUser({ id: hashId(String(userId)) }); } catch (e) {}
  };

  window.__sentryTest = function () {
    if (!HAS_SENTRY) { console.warn("Sentry is not loaded on this page."); return; }
    try { Sentry.captureException(new Error("Sentry test exception (manual trigger via window.__sentryTest())")); } catch (e) {}
  };

  // Read-only access to the two pure helpers above, for automated testing only -- nothing in the
  // real UI uses this (same convention as admin-pyq-preview.html's own window.__test).
  window.__sentryTestHelpers = { detectEnvironment: detectEnvironment, normalizeEndpoint: normalizeEndpoint };

  // Failed API call: status + endpoint path only, never the response body or the request that
  // caused it. Fired by the fetch wrapper below for every non-2xx response from the API origin,
  // so no page needs its own call site for this.
  //
  // 401 (an expired/invalid session -- the app's own refresh/redirect-to-login flow already
  // handles this, it's expected traffic, not a bug) and 429 (a rate limit, also expected -- the
  // caller either already shows the student a friendly message or backs off silently) are never
  // worth an event: capturing every one would bury real failures (5xx, 413, ...) under routine
  // noise. Still breadcrumbed, so a real error moments later still shows what led up to it.
  //
  // Every other status gets a message with a readable title and an explicit fingerprint, both
  // built from the endpoint with any id segment collapsed to ":id" -- without this, every event
  // grouped under the SDK's own internal "Gt.withScope" (there is no useful call-site name once
  // minified) regardless of which endpoint or status actually failed, merging unrelated problems
  // into one unreadable issue.
  window.__sentryCaptureApiError = function (endpoint, status) {
    if (!HAS_SENTRY) return;
    if (status === 401 || status === 429) {
      try {
        Sentry.addBreadcrumb({
          category: "api", level: "info", message: "API call skipped (status " + status + ")",
          data: { endpoint: normalizeEndpoint(endpoint), status: String(status) },
        });
      } catch (e) {}
      return;
    }
    try {
      var normalized = normalizeEndpoint(endpoint);
      Sentry.withScope(function (scope) {
        scope.setTag("endpoint", endpoint);
        scope.setTag("status", String(status));
        scope.setLevel("warning");
        scope.setFingerprint(["api-call-failed", normalized, String(status)]);
        Sentry.captureMessage("API call failed: " + normalized + " " + status);
      });
    } catch (e) {}
  };

  // Sync/share failures that are today caught and swallowed silently (retried next tick, or just
  // left stale) -- area names the feature (e.g. "chat_sync", "share_list"), never any chat/share
  // content. err is whatever the catch block already has; only its message/name travel, same as
  // any other captured exception.
  window.__sentryCaptureHandled = function (err, area) {
    if (!HAS_SENTRY) return;
    try {
      Sentry.withScope(function (scope) {
        if (area) scope.setTag("area", area);
        scope.setLevel("warning");
        Sentry.captureException(err instanceof Error ? err : new Error(String(err)));
      });
    } catch (e) {}
  };

  // Math/diagram rendering crash -- rendererName only (e.g. "katex"), never the formula or
  // question text that was being rendered.
  window.__sentryCaptureRenderer = function (rendererName, err) {
    if (!HAS_SENTRY) return;
    try {
      Sentry.withScope(function (scope) {
        scope.setTag("renderer", rendererName);
        scope.setLevel("warning");
        Sentry.captureException(err instanceof Error ? err : new Error("Renderer crash: " + rendererName));
      });
    } catch (e) {}
  };

  // Generic failed-API-call capture, independent of any particular page's own fetch call sites.
  // Composes fine with api-device.js's own fetch wrap (loaded after this on the pages that have
  // it) -- each wrapper closes over whatever window.fetch already was when it ran and reassigns
  // it, so it doesn't matter which one wraps first.
  if (typeof window.fetch === "function") {
    var nativeFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      var isApi = url.indexOf(API_ORIGIN + "/") === 0;
      var result = nativeFetch(input, init);
      if (isApi) {
        result = result.then(function (res) {
          if (!res.ok) window.__sentryCaptureApiError(stripUrl(url.slice(API_ORIGIN.length)), res.status);
          return res;
        });
      }
      return result;
    };
  }
})();
