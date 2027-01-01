    if (!window.NEET_ENV) {
      // env-config.js must always run before this script and set window.NEET_ENV (see its own
      // comment) -- if it didn't, the most likely cause is a one-off failed/slow fetch of that
      // separate file, not a code bug: confirmed in production as Sentry issue NEET-AI-WEB-K, a
      // ReferenceError on this exact line from exactly this. Never guess which backend/Supabase
      // project to fall back to -- staging must never silently start talking to production's
      // database, or vice versa. Reload once instead (most such failures are transient), rather
      // than leaving every feature on the page dead behind one uncaught exception with nothing
      // telling the student or Sentry why. sessionStorage (not a module-scope flag) survives the
      // reload itself, so a second, still-missing NEET_ENV stops retrying and throws for real.
      if (!sessionStorage.getItem('neetEnvReloadedOnce')) {
        sessionStorage.setItem('neetEnvReloadedOnce', '1');
        window.location.reload();
        // reload() schedules a navigation but doesn't stop this script -- throw (the only way to
        // halt the rest of this top-level file before the navigation actually happens) with a
        // message that says what's really going on, so Sentry can tell an in-progress self-heal
        // apart from the one below, which means the reload didn't actually fix it.
        throw new Error('window.NEET_ENV missing -- reloading once to recover (env-config.js likely failed to load)');
      }
      throw new Error('window.NEET_ENV is still missing after one reload -- env-config.js did not run');
    }
    sessionStorage.removeItem('neetEnvReloadedOnce');
    const SUPABASE_URL = NEET_ENV.SUPABASE_URL
    const SUPABASE_KEY = NEET_ENV.SUPABASE_KEY
    const API_BASE = NEET_ENV.API_BASE
    const { createClient } = supabase
    const client = createClient(SUPABASE_URL, SUPABASE_KEY)

    // Mirrors server.py's is_renderable_mcq -- kept identical here and in pyqbank.html (the
    // canonical copy), mocktest.html, personalised-test.html and savedquestions.html. Last line
    // of defence: the server already filters a broken MCQ (an approved MCQ row with a blank
    // option and no diagram for it either) out of every search_pyq result, but a question that
    // still somehow reaches a PYQ card here must never be rendered with an empty option box.
    function isRenderableMcq(q) {
      const qtype = String(q.question_type || 'mcq').trim().toLowerCase()
      if (qtype !== 'mcq') return true
      for (const opt of ['a', 'b', 'c', 'd']) {
        const text = String(q['option_' + opt] || '').trim()
        const diagram = String(q['option_' + opt + '_diagram_url'] || '').trim()
        if (!text && !diagram) return false
      }
      return true
    }

    // Read-only shared-chat view (/share/<id>, rewritten to this same file by vercel.json) --
    // reuses the real app shell/stylesheet/renderer instead of a second copy. Everything that
    // needs to behave differently in this mode checks this one flag rather than forking any
    // function; see initShareMode() near the bottom of this script for where it's driven from.
    const SHARE_PATH_MATCH = window.location.pathname.match(/^\/share\/([^/?#]+)/);
    const SHARE_MODE = !!SHARE_PATH_MATCH;
    const SHARE_ID = SHARE_MODE ? decodeURIComponent(SHARE_PATH_MATCH[1]) : null;

    // Session feedback strip ("How is NEET-AI doing this session?" above the input): every
    // tunable number in one place. The logic is in the "Session feedback strip" section below.
    const SESSION_FEEDBACK_CONFIG = {
      minAiReplies: 5,          // AI replies received in this page session before it may show
      ratedCooldownDays: 14,    // after Bad/Fine/Good, don't ask again for this long (all devices)
      dismissedCooldownDays: 7, // after X / Escape, don't ask again for this long (this browser)
      showDelayMs: 1500,        // settle time after a reply ends or a banner clears before it shows
      thanksVisibleMs: 2000,    // how long the thank-you stays before fading out
      commentMaxChars: 500,     // must match server.py's SESSION_FEEDBACK_COMMENT_MAX
    };
    async function updateStreak() {
  const { data: { session } } = await client.auth.getSession();
  if (!session) return;
  const userId = session.user.id;
  const today = new Date().toISOString().split('T')[0];
  const { data: streak } = await client.from('user_streaks').select('*').eq('user_id', userId).single();
  if (!streak) {
    await client.from('user_streaks').insert({ user_id: userId, last_activity_date: today, current_streak: 1, longest_streak: 1 });
    return;
  }
  if (streak.last_activity_date === today) return;
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  const yesterdayStr = yesterday.toISOString().split('T')[0];
  const newStreak = streak.last_activity_date === yesterdayStr ? streak.current_streak + 1 : 1;
  const longest = Math.max(newStreak, streak.longest_streak);
  await client.from('user_streaks').update({ last_activity_date: today, current_streak: newStreak, longest_streak: longest }).eq('user_id', userId);
}

    const input = document.getElementById('userInput');
    const chatWindow = document.getElementById('chatWindow');
    const sendBtn = document.getElementById('sendBtn');
    const inputArea = document.getElementById('inputArea');

    // Single source of truth for the composer's auto-grow cap, used by every place that resizes
    // #userInput/#welcomeInput (typing, paste, voice results, draft restores, window resize) so
    // they can't drift out of sync the way five separate copies of "scrollHeight vs max-height"
    // once did. One line up to ~8 lines, or 40% of the viewport height, whichever is smaller --
    // derived from the element's own line-height (not a hardcoded pixel count) so it stays
    // correct for both the desktop and the larger mobile font-size set in chat.app.css.
    function composerMaxHeight(el) {
      const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 22;
      return Math.max(lineHeight, Math.min(lineHeight * 8, window.innerHeight * 0.4));
    }
    function autoResizeComposer(el) {
      el.style.height = 'auto';
      el.style.height = Math.min(el.scrollHeight, composerMaxHeight(el)) + 'px';
    }
    // The cap above is viewport-relative, so a resize (rotating a phone, a desktop window
    // getting shorter) can shrink it out from under text that's already grown past one line --
    // re-clamp whichever composer textarea is on screen and already taller than its one-line
    // default. A still-empty/one-line textarea has no inline height yet and nothing to reclamp.
    (function () {
      let pending = null;
      window.addEventListener('resize', function () {
        if (pending) return;
        pending = requestAnimationFrame(function () {
          pending = null;
          [input, document.getElementById('welcomeInput')].forEach(function (el) {
            if (el && el.style.height) autoResizeComposer(el);
          });
        });
      });
    })();

    // #sendBtn shows one of two icons (#sendIcon/#stopIcon) depending on isStreaming -- its
    // aria-label has to track that same switch, or a screen-reader user would be told "Send
    // message" while the button is actually wired to abort the in-flight stream. Centralized
    // here so every place that flips the icons (streamAIResponse start/end, the Stop click
    // handler, retryMessage) can't update one half and forget the other.
    function setSendButtonStreaming(streaming) {
      document.getElementById('sendIcon').style.display = streaming ? 'none' : 'block';
      document.getElementById('stopIcon').style.display = streaming ? 'block' : 'none';
      sendBtn.setAttribute('aria-label', t('chat', streaming ? 'stopGenerating' : 'sendMessage'));
      sendBtn.setAttribute('data-i18n-aria-label', streaming ? 'chat.stopGenerating' : 'chat.sendMessage');
    }

    // Clicking/tapping anywhere inside a message-box container focuses its textarea and puts
    // the caret at the end -- previously only a click exactly on the text line did anything.
    // "Anywhere inside" means the whole container, not just .input-wrapper's own rounded box:
    // on the open-chat composer, #inputArea (not .input-wrapper) is what's matched, because
    // .input-wrapper is inset inside #inputArea's own 16/24px padding and capped at an 820px
    // max-width with auto side margins -- that surrounding strip is still the same flat dark
    // background with nothing else in it, so a click there reads as "inside the box" even
    // though it's outside .input-wrapper's border. Matching #inputArea covers that strip (and
    // .input-wrapper, nested inside it, same as before) in one go. The welcome screen has no
    // such strip around .welcome-search -- it sits in the open welcome-page background instead
    // -- so it's matched on its own. Buttons (plus/mic/send/sfb), attachment/quote chips, the
    // disclaimer hint and the session-feedback banner keep their own behavior, so they're
    // excluded; clicking the textarea itself is left alone so the native
    // caret-at-click-position behavior still applies. Delegated on document rather than bound
    // to these elements directly, because showWelcome() tears down and rebuilds #welcome from
    // scratch on every "New chat" (#inputArea/.input-wrapper are never replaced, but delegating
    // both from one handler is simplest). Plain click (not pointerdown/mousedown) so a
    // drag-to-scroll doesn't pop the mobile keyboard and so button clicks aren't pre-empted.
    function handleComposerContainerClick(e) {
      const container = e.target.closest('#inputArea, .welcome-search');
      if (!container) return;
      if (e.target.closest('button, a, input, textarea, select, .input-hint, #sessionFeedback, #attachment-preview-inner, #welcome-attachment-preview-inner, #quotedContextPreview')) return;
      const textarea = container.querySelector('textarea');
      if (!textarea) return;
      textarea.focus();
      const len = textarea.value.length;
      try { textarea.setSelectionRange(len, len); } catch (err) {}
    }
    document.addEventListener('click', handleComposerContainerClick);

    // ---------------- Embed mode (?embed=1): hosts just the conversation inside pyqbank.html's
    // Ask AI slide-in panel. Chrome that assumes a full tab (sidebar/header/welcome) is hidden via
    // the body.embed-mode CSS above; this shows the input area immediately instead of waiting for
    // a first message, since there's no welcome screen to click through in a narrow panel. A
    // normal chat.html load (no query param) never sets this class and is unaffected below.
    const isEmbedMode = new URLSearchParams(window.location.search).get('embed') === '1';
    if (isEmbedMode) {
      document.body.classList.add('embed-mode');
      const embedWelcome = document.getElementById('welcome');
      if (embedWelcome) embedWelcome.remove();
      inputArea.style.display = 'block';

      // Handoff from pyqbank.html's Ask AI chip, delivered via postMessage into this iframe
      // instead of the old sessionStorage+navigation handoff (see pyqbank.html's
      // sendPyqSelectionAsDoubt) -- this embed IS the iframe, so the doubt can be handed straight
      // to the already-running page instead of round-tripped through storage plus a reload. Does
      // NOT auto-send -- same as that old handoff, this only seeds a dismissible quote card and
      // focuses the input; the student still types and sends their own doubt. quotedContexts is
      // an array (same one the AI-message selection toolbar's multi-quote support pushes onto),
      // so picking a second bit of text while the panel is already open adds a second card
      // instead of replacing the first.
      // Fetches the handed-off question's figure (if any) and attaches it exactly like a
      // student's own image upload (same addImageFiles path: compression, maxImages room,
      // upload-for-persistence), so Gemini sees it alongside the doubt. Best-effort only: a
      // fetch failure (CORS, a dead URL, offline) just leaves the doubt as text-only, same as
      // if there'd been no figure. Shared by both postMessage handoff shapes below.
      function attachHandoffFigure(quoteEntry, figureUrl) {
        if (!figureUrl) return;
        fetch(figureUrl).then(function(res) {
          if (!res.ok) throw new Error('figure fetch failed: ' + res.status);
          return res.blob();
        }).then(function(blob) {
          const file = new File([blob], 'figure.jpg', { type: blob.type || 'image/jpeg' });
          return addImageFiles([file]);
        }).then(function() {
          if (selectedImages.length) {
            quoteEntry.figureThumb = selectedImages[selectedImages.length - 1].data;
            renderQuotedContextPreview();
          }
        }).catch(function() {});
      }

      window.addEventListener('message', function(event) {
        if (event.origin !== window.location.origin) return;
        const data = event.data;
        if (!data || data.type !== 'neet-ai-ask-doubt') return;

        // Whole-question handoff from pyqbank.html's "Ask NEET-AI" button on the question card
        // itself (as opposed to the text-selection chip's payload below) -- seeds a quote card
        // for the whole question (stem + options) instead of a selected line. Same
        // no-auto-send behavior: the student still types and sends their own doubt.
        if (data.mode === 'pyq_question') {
          if (!data.stem) return;
          const welcomeNow = document.getElementById('welcome');
          if (welcomeNow) welcomeNow.remove();
          inputArea.style.display = 'block';
          const quoteEntry = {
            id: ++quotedContextIdCounter,
            text: String(data.stem).slice(0, 400),
            mode: 'pyq_question',
            options: data.options || {},
            correct: data.correct || '',
            questionNumber: data.questionNumber || null
          };
          quotedContexts.push(quoteEntry);
          renderQuotedContextPreview();
          input.focus();
          attachHandoffFigure(quoteEntry, data.figureUrl);
          return;
        }

        if (!data.selected) return;
        const welcomeNow = document.getElementById('welcome');
        if (welcomeNow) welcomeNow.remove();
        inputArea.style.display = 'block';
        const quoteEntry = {
          id: ++quotedContextIdCounter,
          text: String(data.selected).slice(0, 600),
          mode: 'pyq_doubt',
          stem: data.stem ? String(data.stem).slice(0, 400) : '',
          correct: data.correct || ''
        };
        quotedContexts.push(quoteEntry);
        renderQuotedContextPreview();
        input.focus();
        attachHandoffFigure(quoteEntry, data.figureUrl);
      });
    }

    // Keeps exactly one .message-row tagged .is-latest -- the CSS above uses that to keep its
    // action row permanently visible (Claude.ai's own pattern), while every older message falls
    // back to hover-to-reveal. A MutationObserver instead of calling this from every place a row
    // gets added (addMessageRow, the image-attachment row, ensureAiRow's streaming bubble, loading
    // a past conversation) so a future new call site can't silently forget to update it -- this
    // fires on any childList change to #chatWindow regardless of which code path caused it. Retry/
    // version-switch mutate an EXISTING row's content in place rather than adding/removing a row,
    // so they don't fire this and don't need to -- the last row stays the last row either way.
    function markLatestMessageRow() {
      const rows = chatWindow.querySelectorAll('.message-row');
      rows.forEach(r => r.classList.remove('is-latest'));
      if (rows.length) rows[rows.length - 1].classList.add('is-latest');
    }
    new MutationObserver(markLatestMessageRow).observe(chatWindow, { childList: true });

    // ---------------- Auto-focus (matches Claude.ai's chat input always being ready to type
    // into, rather than needing a click first) ----------------
    // 768px is this file's only real "mobile" breakpoint (there are no @media queries anywhere
    // else in it) -- used here specifically to gate stealing focus on arrival at a view, since
    // popping the on-screen keyboard open on a phone-sized screen before the student has done
    // anything is a well-known disruptive pattern. Not used for the post-send refocus below --
    // by that point the student already had the keyboard up to type and send in the first
    // place, so returning focus there isn't "unexpected" the same way a cold auto-focus is.
    function isMobileViewport() {
      return window.innerWidth <= 768;
    }

    // Auto-focus is meant to be the default/starting state, not a forced lock -- skip stealing
    // focus if the student is already actively in some OTHER real text field (editing a past
    // message, a search box, a modal's input, etc.), so a response finishing mid-edit doesn't
    // yank their cursor out from under them.
    function isFocusElsewhereIntentional(exceptEl) {
      const active = document.activeElement;
      if (!active || active === document.body || active === exceptEl) return false;
      return active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable;
    }

    // Focuses whichever input is actually on screen right now -- the welcome screen's own
    // #welcomeInput (present before the first message, and rebuilt fresh by showWelcome() on
    // "New Chat") before inputArea is shown, or the real #userInput textarea once a
    // conversation is underway. inputArea's display style is what the rest of the file already
    // uses as the source of truth for which state it's in (see showWelcome() and every
    // send/load path that flips it to 'block').
    function focusMessageInput({ skipOnMobile = false } = {}) {
      if (skipOnMobile && isMobileViewport()) return;
      const target = inputArea.style.display !== 'none' ? input : document.getElementById('welcomeInput');
      if (!target || isFocusElsewhereIntentional(target)) return;
      // caret-hidden goes on right alongside the programmatic focus() call, never independently
      // -- see the class's own CSS comment for why a click never gets this treatment. Removed
      // again the instant a real keystroke lands, via the single delegated listener below
      // (delegated on document, not bound per-element, so it keeps working across #welcomeInput
      // getting torn down and rebuilt by showWelcome() with no rebinding needed).
      target.classList.add('caret-hidden');
      target.focus();
    }

    // The two places caret-hidden ever comes off. Delegated on document (not addEventListener'd
    // directly on #welcomeInput/#userInput) specifically because #welcomeInput is rebuilt from
    // scratch by showWelcome() every "New Chat" -- a listener bound to today's element would be
    // gone with it; this one keeps working regardless of how many times that happens.
    // keydown covers typing into an already-focused input (e.g. right after page load, before
    // any click). pointerdown covers a mouse/touch click landing on an input that's ALREADY
    // focused from focusMessageInput()'s programmatic auto-focus: the browser fires no new focus
    // event in that case (focus doesn't change), so without this a real click left the caret
    // invisible even though the input had been focused the whole time -- exactly the "click does
    // nothing" bug this exists to fix. One shared handler for both events.
    function unhideCaretOnInteraction(e) {
      if (e.target && e.target.classList && e.target.classList.contains('caret-hidden')) {
        e.target.classList.remove('caret-hidden');
      }
    }
    document.addEventListener('keydown', unhideCaretOnInteraction);
    document.addEventListener('pointerdown', unhideCaretOnInteraction);

    let isStreaming = false;
    // Set the instant sendMessage() is entered for a real send (text/image/PDF), BEFORE any of
    // its image/PDF upload awaits -- isStreaming alone doesn't start covering a double
    // click/Enter until streamAIResponse actually begins, which left the whole upload window in
    // between with no guard at all (a second send landed as a real second /chat call + duplicate
    // user message). Reset in sendMessage's own finally, so it always clears even if an upload
    // throws or a slash command returns early.
    let sendInProgress = false;
    // Same race, same fix shape, for Retry: performAnswerRetry's getResendAttachments() await
    // (a real network re-fetch after a reload -- see its own comment) runs before streamAIResponse
    // ever sets isStreaming, so a second Retry click landing in that window used to bypass the
    // `if (isStreaming) return` guard entirely and append a second .inline-regen-spinner onto the
    // same bubble. Set the instant retryMessage/retryUserMessage are entered, cleared in
    // performAnswerRetry's own finally.
    let retryInProgress = false;
    let streamController = null;
    let userScrolled = false;
    let conversations = [];
    let currentConversation = [];
    let currentId = null;
    // Bumped every time chatWindow's "what's currently shown" state actually changes -- a new
    // empty chat, a different chat opened, the open chat deleted elsewhere, or a reload/bfcache
    // resync (see showWelcome/loadConversation/loadConversationFromSupabase, the only three
    // places that do). Anything async that still wants to touch chatWindow for a PARTICULAR view
    // once it resumes after an await (a stream in flight, the remote-update poll) snapshots this
    // at the moment it starts and compares again right before writing to the DOM; a mismatch
    // means the view has since moved on, so it skips the write instead of rendering stale content
    // into whatever's on screen now -- the actual bug behind "welcome screen + an old answer both
    // visible at once" (New Chat clicked mid-stream, or clicked while a slow remote-update fetch
    // for the chat just left was still in flight).
    let chatViewToken = 0;
    // Long-chat load perf (2026-11-01): a saved chat's full `messages` array already sits in
    // memory (fetched in bulk for the whole sidebar at login -- there's no per-chat paged
    // endpoint to call), but building a DOM row for every single one of possibly thousands of
    // messages on every chat switch was the actual slow part. Only the latest CHAT_PAGE_SIZE are
    // rendered up front; scrolling to the top renders the next batch backwards from
    // oldestRenderedIndex, which stays null for a short/fresh chat where no paging applies.
    const CHAT_PAGE_SIZE = 40;
    let oldestRenderedIndex = null;
    let loadingOlderMessages = false;
    // saveToSidebar (title generation + the initial Supabase insert that gives a new chat its
    // supabaseId) is deliberately fire-and-forget where it's called -- awaiting it there would
    // block the AI response from even starting until title generation finishes, which measured
    // 5+ real seconds in one live run (a slow /title response, not rare). But streamAIResponse's
    // own final save (the update that actually persists the AI's message) needs that id to
    // exist first. Tracked here so streamAIResponse can await the SAME in-flight promise right
    // before it needs the result, instead of just checking conv.supabaseId synchronously and
    // silently skipping the save if the insert hasn't landed yet -- confirmed live as a real bug,
    // not theoretical: a short/fast AI answer finishing before saveToSidebar's title+insert
    // sequence resolved caused the entire AI message (not just a diagram) to never reach Supabase.
    let pendingSidebarSave = null;
    let isLoggedIn = false;
    let userPlan = 'free'; // kept in sync by refreshUsageBanner() whenever it re-fetches user_plan
    // The plan's end date (IST calendar date, "YYYY-MM-DD"), from GET /plan/status -- kept in
    // sync alongside userPlan by the same refreshUsageBanner() call. null until that first fetch
    // resolves (guest, or before the first load completes), or when the plan has no end date.
    // Used only for Settings > Plan's "Active until <date>" line.
    let planExpiresOn = null;
    // The plan's real PDF attachment limits (max_mb/max_pages), from server.py's own PDF_LIMITS --
    // never hardcoded here. Kept in sync by refreshUsageBanner() alongside userPlan; null until its
    // first real fetch resolves, so addPdfFile's own check below simply skips the plan-limit check
    // (never blocks an attach) until a real number is actually known.
    let pdfLimits = null;

    chatWindow.addEventListener('scroll', function() {
      const atBottom = chatWindow.scrollHeight - chatWindow.scrollTop - chatWindow.clientHeight < 50;
      // Only ever RESETS userScrolled here, never sets it true -- setting it from scroll
      // POSITION alone (the old "!atBottom && isStreaming" check) was confirmed live to fire from
      // two non-user sources: (a) scrollBottom()'s own smooth-scroll animation reports
      // atBottom=false on every intermediate frame before it arrives, and (b) the browser's own
      // scroll-bound re-clamp fires a tiny 'scroll' event (a few px, zero user input) when
      // streamed content grows the container out from under a stationary scrollTop. Case (b)
      // especially would stick userScrolled=true for the rest of the response -- confirmed via a
      // live scroll-event trace, screen instantly stopped following mid-stream, and the final
      // catch-up scrollBottom() at stream-end silently no-opped because it read that same wrongly-
      // true flag. See the wheel/touchmove listener below for the actual, input-based signal.
      if (atBottom) { userScrolled = false; }
      // Independent of userScrolled/isStreaming above -- that flag only tracks "did the student
      // scroll away DURING a live response", not "are they at the bottom right now" in general
      // (e.g. reading old messages with nothing streaming). The button's own visibility is based
      // purely on real scroll position, computed fresh here on every scroll event.
      updateScrollToBottomBtn(false);
      // Scrolling near the top of a chat that still has older, un-rendered messages loads the
      // next batch -- see CHAT_PAGE_SIZE above. Synchronous (the data's already in memory, this
      // is pure DOM insertion) so there's no spinner/network wait to show.
      if (chatWindow.scrollTop < 100 && oldestRenderedIndex !== null && oldestRenderedIndex > 0 && !loadingOlderMessages) {
        loadOlderMessages();
      }
    });

    // The only place userScrolled is set true -- gated on real physical input (wheel/touch),
    // never inferred from scroll position/direction, so a programmatic scrollBottom() animation
    // or a content-growth-triggered browser scroll-bound reclamp (neither is the student doing
    // anything) can never be mistaken for the student deliberately scrolling away mid-response.
    ['wheel', 'touchmove'].forEach(function(evt) {
      chatWindow.addEventListener(evt, function() {
        if (isStreaming) userScrolled = true;
      }, { passive: true });
    });

    // highlightNew: true when called because new content just arrived while the student is
    // scrolled away (see scrollBottom()'s else-branch below) -- gives the button the same
    // pulsing accent color as a "new message" indicator, distinct from a student just idly
    // scrolled up with nothing new below.
    function updateScrollToBottomBtn(highlightNew) {
      const btn = document.getElementById('scrollToBottomBtn');
      if (!btn) return;
      const atBottom = chatWindow.scrollHeight - chatWindow.scrollTop - chatWindow.clientHeight < 50;
      if (atBottom) {
        btn.style.display = 'none';
        btn.classList.remove('has-new');
      } else {
        btn.style.display = 'flex';
        if (highlightNew) btn.classList.add('has-new');
      }
    }

    function scrollToBottomManual() {
      userScrolled = false; // resumes auto-follow for whatever streams next, matches clicking
                             // this button meaning "I'm back to following the conversation"
      chatWindow.scrollTo({ top: chatWindow.scrollHeight, behavior: 'smooth' });
      updateScrollToBottomBtn(false);
    }

    // Rotating welcome-screen greeting -- one random pick per render, not a fixed string.
    // name/countdown variants are functions (not plain strings) so they're only built once we
    // actually have a real value to interpolate, keeping the "skip if unavailable" check in
    // renderWelcomeGreeting() the single place that decides whether they're eligible at all.
    const GREETING_POOLS = {
      en: {
        generic: ["What's confusing you today?", "Where do you want to start?", "What's the doubt today?", "Ready when you are."],
        name: name => [`${name}, what's on your mind?`, `Hey ${name}, what are we studying today?`],
        countdown: days => [`${days} days left - what are we tackling?`, `${days} days to go. Let's make today count.`]
      },
      hi: {
        generic: ["आज क्या समझ नहीं आ रहा?", "कहाँ से शुरू करना चाहेंगे?", "आज का संदेह क्या है?", "जब आप तैयार हों।"],
        name: name => [`${name}, आपके मन में क्या है?`, `नमस्ते ${name}, आज क्या पढ़ेंगे?`],
        countdown: days => [`${days} दिन बचे हैं - आज क्या करें?`, `${days} दिन बाकी हैं। आज को सार्थक बनाते हैं।`]
      }
    };

    // Called on initial load, again once the async session check resolves the student's real
    // name (so a logged-in student can pick up a name-personalized variant they weren't
    // eligible for on the very first synchronous render), on "New Chat", and on language switch.
    // No-ops once a real conversation is showing (#welcomeGreeting no longer in the DOM).
    function renderWelcomeGreeting() {
      const el = document.getElementById('welcomeGreeting');
      if (!el) return;
      const pool = GREETING_POOLS[getLang()] || GREETING_POOLS.en;
      const name = document.querySelector('.profile-name')?.textContent?.trim();
      const hasRealName = !!name && name !== 'Student';
      const countdownText = document.getElementById('countdownDays')?.textContent?.trim();
      const hasCountdown = !!countdownText && countdownText !== '--';

      let variants = pool.generic.slice();
      if (hasRealName) variants = variants.concat(pool.name(name));
      if (hasCountdown) variants = variants.concat(pool.countdown(countdownText));

      el.textContent = variants[Math.floor(Math.random() * variants.length)];
    }

  function updateCountdown() {
      const neetDate = new Date('2027-05-04T00:00:00');
      const now = new Date();
      const diff = neetDate - now;
      if (diff <= 0) {
        document.getElementById('countdownDays').textContent = localizeNum(0);
        return;
      }
      const days = Math.floor(diff / (1000 * 60 * 60 * 24));
      const hours = Math.floor((diff % (1000 * 60 * 60 * 24)) / (1000 * 60 * 60));
      const mins = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
      const secs = Math.floor((diff % (1000 * 60)) / 1000);
      const el = document.getElementById('countdownDays');
      if (el) el.textContent = localizeNum(days);
      const td = document.getElementById('ttDays');
      if (td) {
        document.getElementById('ttDays').textContent = localizeNum(days);
        document.getElementById('ttHours').textContent = localizeNum(String(hours).padStart(2,'0'));
        document.getElementById('ttMins').textContent = localizeNum(String(mins).padStart(2,'0'));
        document.getElementById('ttSecs').textContent = localizeNum(String(secs).padStart(2,'0'));
      }
    }
    updateCountdown();
    setInterval(updateCountdown, 1000);
    renderWelcomeGreeting();

    document.getElementById('countdownWrapper').addEventListener('mouseenter', function() {
      if (window.innerWidth <= 768) return; // phone width uses tap-to-toggle below instead
      document.getElementById('countdownTooltip').style.display = 'block';
    });
    document.getElementById('countdownWrapper').addEventListener('mouseleave', function() {
      if (window.innerWidth <= 768) return;
      document.getElementById('countdownTooltip').style.display = 'none';
    });
    // Touchscreens (phone width) have no real hover -- browsers still fire a compatibility
    // mouseenter/click pair after a tap, which would fight the handlers above, so those are
    // guarded off at this width and tap-to-toggle is the only thing driving the tooltip here.
    document.getElementById('countdownWrapper').addEventListener('click', function(e) {
      if (window.innerWidth > 768) return;
      e.stopPropagation();
      const tooltip = document.getElementById('countdownTooltip');
      tooltip.style.display = tooltip.style.display === 'block' ? 'none' : 'block';
    });
    document.addEventListener('click', function(e) {
      if (window.innerWidth > 768) return;
      if (!document.getElementById('countdownWrapper').contains(e.target)) {
        document.getElementById('countdownTooltip').style.display = 'none';
      }
    });

function toggleSearchChats() {
      const box = document.getElementById('searchChatsBox');
      const input = document.getElementById('searchChatsInput');
      const isVisible = box.style.display !== 'none';
      box.style.display = isVisible ? 'none' : 'block';
      if (!isVisible) input.focus();
    }

    document.addEventListener('DOMContentLoaded', function() {
      const searchInput = document.getElementById('searchChatsInput');
      if (searchInput) {
        searchInput.addEventListener('input', function() {
          const query = this.value.toLowerCase().trim();
          const items = document.querySelectorAll('.history-item');
          items.forEach(item => {
            const title = item.querySelector('.item-title');
            if (!title) return;
            const match = title.textContent.toLowerCase().includes(query);
            item.style.display = match || query === '' ? 'flex' : 'none';
          });
        });
      }
    });

    // Quiet nudge (2026-11-01) shown once a chat reaches LONG_CHAT_NUDGE_THRESHOLD messages --
    // never blocks sending, just a hint above the input that a fresh chat answers faster (less
    // history for the server to resend/summarize each turn). Dismissal is per-chat (keyed by
    // currentId in localStorage) so closing it on one long chat doesn't hide it on another.
    const LONG_CHAT_NUDGE_THRESHOLD = 80;
    function updateLongChatNudge() {
      const nudge = document.getElementById('longChatNudge');
      if (!nudge) return;
      if (!currentId || currentConversation.length < LONG_CHAT_NUDGE_THRESHOLD) {
        nudge.style.display = 'none';
        return;
      }
      let dismissed = false;
      try { dismissed = localStorage.getItem('longChatNudgeDismissed_' + currentId) === '1'; } catch(e) {}
      nudge.style.display = dismissed ? 'none' : 'flex';
    }

    function scrollBottom() {
      updateLongChatNudge();
      if (!userScrolled) {
        chatWindow.scrollTo({ top: chatWindow.scrollHeight, behavior: 'smooth' });
      } else {
        // New content landed while the student is reading older messages further up -- don't
        // yank them down to it, just flag the button so they know it's there.
        updateScrollToBottomBtn(true);
      }
    }

   // Resize and collapse are two independent mechanisms, same as most sidebar implementations
    // (VSCode, Slack) -- dragging to a narrow width never auto-collapses into the icon rail, and
    // collapsing doesn't forget the width you'd resized to. The only coupling between them is
    // this: an inline `sidebar.style.width` (set below by the drag handler, and read back on
    // every page load) outranks the ".sidebar.collapsed { width: 56px }" stylesheet rule the same
    // way pinnedList's inline display style used to outrank ".sidebar.collapsed .history-list"
    // (see refreshPinnedSectionVisibility) -- so toggling collapsed has to clear that inline width
    // going in, and restore it coming back out, or collapsing would leave the icon rail stuck at
    // whatever custom width was last dragged to instead of actually shrinking to 56px.
    const SIDEBAR_MIN_WIDTH = 200;
    const SIDEBAR_MAX_WIDTH = 400;
    const SIDEBAR_DEFAULT_WIDTH = 260;
    function getSavedSidebarWidth() {
      const saved = parseInt(localStorage.getItem('sidebarWidth'), 10);
      return (saved >= SIDEBAR_MIN_WIDTH && saved <= SIDEBAR_MAX_WIDTH) ? saved : SIDEBAR_DEFAULT_WIDTH;
    }

   // Mobile (<=768px) drawer: a separate mechanism from desktop's collapse/expand (`.collapsed`,
    // 56px icon rail) -- the sidebar is fully off-canvas by default there (see the phone-width
    // media query above) and `.mobile-open` slides it in as a full overlay instead. Not
    // persisted across reloads/navigation (ChatGPT's own behavior: closed every fresh load),
    // unlike desktop's `sidebarCollapsed` localStorage preference below.
    function isMobileSidebarWidth() {
      return window.innerWidth <= 768;
    }

    function closeMobileSidebar() {
      const sidebar = document.querySelector('.sidebar');
      if (!sidebar) return;
      sidebar.classList.remove('mobile-open');
      const backdrop = document.getElementById('sidebarBackdrop');
      if (backdrop) backdrop.classList.remove('visible');
    }

    function toggleSidebar() {
      const sidebar = document.querySelector('.sidebar');
      if (isMobileSidebarWidth()) {
        const opening = !sidebar.classList.contains('mobile-open');
        sidebar.classList.toggle('mobile-open', opening);
        const backdrop = document.getElementById('sidebarBackdrop');
        if (backdrop) backdrop.classList.toggle('visible', opening);
        hideSidebarTooltip();
        return;
      }
      const collapsing = !sidebar.classList.contains('collapsed');
      sidebar.classList.toggle('collapsed');
      sidebar.style.width = collapsing ? '' : (getSavedSidebarWidth() + 'px');
      // Remembered across reloads/navigation by initSidebarWidth below -- without this, every
      // desktop visit would start back at whatever the hardcoded expanded default is until the
      // user re-toggles, every single time.
      localStorage.setItem('sidebarCollapsed', collapsing ? '1' : '0');
      // Re-sync pinnedList/pinnedLabel's inline display with the new collapsed state --
      // see refreshPinnedSectionVisibility for why that inline style has to track it.
      if (typeof refreshPinnedSectionVisibility === 'function') refreshPinnedSectionVisibility();
      hideSidebarTooltip();
    }

    (function initSidebarWidth() {
      const sidebar = document.querySelector('.sidebar');
      // Mobile: always starts closed (no `.collapsed` rail -- see toggleSidebar's own comment),
      // never reads/writes the desktop-only `sidebarCollapsed` preference below.
      if (isMobileSidebarWidth()) {
        sidebar.classList.remove('collapsed');
        sidebar.style.width = '';
        return;
      }
      const collapsed = localStorage.getItem('sidebarCollapsed') === '1';
      if (collapsed) sidebar.classList.add('collapsed');
      sidebar.style.width = collapsed ? '' : getSavedSidebarWidth() + 'px';
    })();

    // Tapping a nav link/chat/new-chat inside the drawer closes it, same as ChatGPT -- everything
    // else inside the sidebar (profile menu, search box, resize handle) is excluded since those
    // open their own UI in place rather than navigating/loading a chat.
    (function setupMobileSidebarAutoClose() {
      const sidebar = document.querySelector('.sidebar');
      sidebar.addEventListener('click', function(e) {
        if (!isMobileSidebarWidth()) return;
        if (e.target.closest('#navSearch') || e.target.closest('.profile-btn') || e.target.closest('.sidebar-resize-handle')) return;
        if (e.target.closest('.history-item') || e.target.closest('.nav-item') || e.target.closest('.new-chat-btn')) {
          closeMobileSidebar();
        }
      });
    })();

    // Collapsed-sidebar icon tooltips -- just each item's own label (identifying an icon-only
    // button, not a keyboard-shortcut hint), shown only while the sidebar is actually collapsed --
    // an expanded sidebar already shows each item's label as text, so a tooltip would be
    // redundant there. The element is created once and repositioned/relabeled per hover rather
    // than one tooltip per nav item, matching the single-shared-flyout pattern .item-menu already
    // uses.
    let sidebarTooltipEl = null;
    function hideSidebarTooltip() {
      if (sidebarTooltipEl) sidebarTooltipEl.classList.remove('visible');
    }
    (function initSidebarTooltips() {
      const sidebar = document.querySelector('.sidebar');
      sidebarTooltipEl = document.createElement('div');
      sidebarTooltipEl.className = 'sidebar-tooltip';
      sidebarTooltipEl.innerHTML = '<span class="sidebar-tooltip-label"></span>';
      document.body.appendChild(sidebarTooltipEl);
      const labelEl = sidebarTooltipEl.querySelector('.sidebar-tooltip-label');

      const TOOLTIP_ITEMS = [
        { id: 'newChatBtn', ns: 'chat', key: 'newChat' },
        { id: 'navSearch', ns: 'chat', key: 'searchChats' },
        { id: 'navChats', ns: 'chat', key: 'chatsHeading' },
        { id: 'navPYQ', ns: 'chat', key: 'pyqBank' },
        { id: 'navSaved', ns: 'chat', key: 'savedQuestions' },
        { id: 'navDiagramLibrary', ns: 'chat', key: 'diagramLibrary' },
        { id: 'navMockTests', ns: 'chat', key: 'mockTests' },
        { id: 'navScoreboard', ns: 'chat', key: 'scoreboard' },
      ];
      TOOLTIP_ITEMS.forEach(({ id, ns, key }) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener('mouseenter', () => {
          if (!sidebar.classList.contains('collapsed')) return;
          labelEl.textContent = t(ns, key);
          const rect = el.getBoundingClientRect();
          sidebarTooltipEl.style.top = (rect.top + rect.height / 2) + 'px';
          sidebarTooltipEl.style.left = (rect.right + 10) + 'px';
          sidebarTooltipEl.classList.add('visible');
        });
        el.addEventListener('mouseleave', hideSidebarTooltip);
        el.addEventListener('click', hideSidebarTooltip);
      });
    })();

    // Ctrl+K / Cmd+K opens search -- makes the shortcut shown in navSearch's tooltip above
    // actually real rather than decorative. preventDefault stops the browser's own default
    // Ctrl+K behavior (e.g. Firefox's address-bar search) from firing alongside it.
    document.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        toggleSearchChats();
      }
    });

    // New chat / focus doubt input (keyboard-shortcuts audit/rollout, 2026-09-20). Ctrl+Shift+O
    // matches the binding most chat apps already use for "new conversation" -- picked specifically
    // to avoid Ctrl+N (browser new window) and Ctrl+T (new tab), both reserved. "/" is guarded by
    // isTypingTarget (shortcuts.js) same as every other shortcut in this rollout, so it only ever
    // focuses the input from OUTSIDE it -- once focus actually lands there, a literal "/" types
    // normally and can go on to open the existing slash-command menu exactly as it already does,
    // this never intercepts that.
    document.addEventListener('keydown', e => {
      if (isTypingTarget(document.activeElement)) return;
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'o') {
        e.preventDefault();
        // A shared link's "New chat" shortcut must leave the read-only view the same way the
        // footer bar's own button does, not quietly reveal the normal composer underneath it.
        if (SHARE_MODE) { window.location.href = isLoggedIn ? '/chat.html' : '/login.html'; return; }
        document.getElementById('newChatBtn').click();
        return;
      }
      if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        focusMessageInput();
      }
    });

    window.PAGE_SHORTCUTS = [
      { keys: 'Enter', desc: 'Send message' },
      { keys: '/', desc: 'Focus doubt input' },
      { keys: 'Ctrl+Shift+O', desc: 'New chat' },
      { keys: 'Ctrl+K', desc: 'Search chats' },
      { keys: 'Escape', desc: 'Close diagram / popup' },
    ];

    (function setupSidebarResize() {
      const handle = document.getElementById('sidebarResizeHandle');
      const sidebar = document.querySelector('.sidebar');
      let startX = 0;
      let startWidth = 0;
      let dragging = false;

      // Plain fixed-anchor delta math (start position + total movement so far), not the
      // fragile running-delta/reanchor scheme the chat-row drag-to-pin work had to move away
      // from -- that one broke because reordering mid-drag invalidated the anchor; nothing here
      // ever reparents or reorders anything, so there's no anchor to go stale. Applied straight
      // to sidebar.style.width on every single pointermove, no throttling, so it tracks the
      // cursor exactly.
      function onPointerMove(e) {
        if (!dragging) return;
        const next = Math.max(SIDEBAR_MIN_WIDTH, Math.min(SIDEBAR_MAX_WIDTH, startWidth + (e.clientX - startX)));
        sidebar.style.width = next + 'px';
      }
      function endDrag(e) {
        if (!dragging) return;
        dragging = false;
        sidebar.classList.remove('resizing');
        handle.classList.remove('active');
        handle.removeEventListener('pointermove', onPointerMove);
        handle.removeEventListener('pointerup', endDrag);
        handle.removeEventListener('pointercancel', endDrag);
        try { handle.releasePointerCapture(e.pointerId); } catch (err) {}
        localStorage.setItem('sidebarWidth', parseInt(sidebar.style.width, 10));
      }
      handle.addEventListener('pointerdown', function(e) {
        if (sidebar.classList.contains('collapsed')) return; // nothing to resize -- toggleSidebar owns width while collapsed
        dragging = true;
        startX = e.clientX;
        startWidth = sidebar.getBoundingClientRect().width;
        sidebar.classList.add('resizing');
        handle.classList.add('active');
        handle.setPointerCapture(e.pointerId);
        handle.addEventListener('pointermove', onPointerMove);
        handle.addEventListener('pointerup', endDrag);
        handle.addEventListener('pointercancel', endDrag);
        e.preventDefault(); // matches the pinned-popup/slash-menu mousedown guards -- keep this from stealing focus or starting a text selection
      });
    })();
    // #plusMenu is a single shared, position:fixed overlay (see its markup right after <body>) --
    // btn is whichever "+" actually triggered this (#plusBtn in the real input bar, or
    // #welcomePlusBtn on the empty-chat welcome screen), used only to position the menu just
    // above it. Positioning it here rather than opening it in-place is what lets the SAME menu
    // serve both screens without moving/showing/hiding anything else on the page -- previously
    // the welcome screen had no menu of its own and had to transition to the real input area
    // just to reveal one, which silently discarded the welcome screen underneath it (see the old
    // openPlusMenuFromWelcome, removed in favor of this).
    function togglePlusMenu(btn) {
      const menu = document.getElementById('plusMenu');
      const opening = menu.style.display !== 'block';
      if (opening && btn) {
        const rect = btn.getBoundingClientRect();
        menu.style.left = rect.left + 'px';
        menu.style.bottom = (window.innerHeight - rect.top + 8) + 'px';
      }
      menu.style.display = opening ? 'block' : 'none';
    }
    // Unconditional close, not a toggle -- each option below calls this BEFORE triggering its
    // own action (opening the file picker / addURL's prompt), rather than toggling AFTER like
    // this used to. That order used to backfire specifically for the file-input options: calling
    // .click() on a hidden <input type="file"> fires a real click event that bubbles to document,
    // which the outside-click listener below (correctly) treats as an outside click and closes
    // the menu with -- but since that happened INSIDE the option's own onclick handler, BEFORE
    // the old trailing togglePlusMenu() call ran, that trailing toggle then read the
    // already-closed state and flipped it back OPEN, net result: menu stays open no matter what
    // was clicked. Closing unconditionally and closing FIRST sidesteps the ordering entirely --
    // confirmed live via instrumented Playwright tracing before writing this fix.
    function closePlusMenu() {
      document.getElementById('plusMenu').style.display = 'none';
    }
let selectedImages = [];
    let selectedPDF = null;
    let selectedPDFName = null;
    let selectedPDFSize = null;
    // 'uploading' while selectedPDFUploadPromise is in flight, then 'ok' or 'error' once it
    // settles -- drives the composer card's spinner/error look in renderAttachmentPreview. Never
    // blocks sending either way (see uploadChatPdfForPersistence's own comment); purely cosmetic.
    // 'ok' covers a guest's own "nothing to persist" skip too, not just a real successful upload
    // -- see kickOffPdfUpload's own comment for why that's not an error.
    let selectedPDFStatus = null;
    // Set alongside selectedPDFStatus = 'error' -- a short reason string (see
    // uploadChatPdfForPersistence's own return shape) the error chip and its Retry button key
    // off of; null whenever selectedPDFStatus isn't 'error'.
    let selectedPDFErrorReason = null;
    // Kicked off the moment a PDF is attached (see the pdfInput change handler below), same
    // timing as each image's own entry.uploadPromise -- resolves to a Storage URL or null.
    let selectedPDFUploadPromise = null;
    // Mirrors server.py's MAX_CHAT_PDF_BYTES -- checked before reading the file into memory at
    // all, so an oversized pick fails instantly instead of after a slow FileReader pass only to
    // be rejected by /chat-pdf-upload's own identical cap.
    const MAX_CHAT_PDF_BYTES = 20 * 1024 * 1024;
    // Page count: read client-side with pdf.js before the file attaches at all (see
    // getPdfPageCountWithTimeout/addPdfFile). Thumbnail: rendered AFTER the chip already shows
    // ready, from the same open document (see renderPdfThumbnailFromDoc) -- selectedPDFPages/
    // selectedPDFThumbLocalUrl drive the live composer card as each one settles;
    // selectedPDFMetaPending just tells the card whether a thumbnail is still coming.
    let selectedPDFPages = null;
    let selectedPDFMetaPending = false;
    let selectedPDFThumbLocalUrl = null;
    // Resolves once extraction AND (if a thumbnail came out of it) the thumbnail's own upload to
    // the private bucket have both settled, to {pages, thumbRef}. sendMessage awaits this the
    // same way it awaits selectedPDFUploadPromise -- see its own comment for why that never
    // meaningfully delays a send: both start together, the instant the file is attached.
    let selectedPDFMetaPromise = null;

    // Claude-style compact file card, shared by the composer preview, a sent message's own card
    // and a shared-chat snapshot's read-only card -- same markup everywhere, just with different
    // affordances layered on by the caller (a remove button, a click-to-view handler, or neither).
    // Document icon mirrors .chat-img-unavailable's sibling comment: built fresh, no prior art.
    const CHAT_PDF_ICON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg>';

    // Truncates in the MIDDLE (keeping the start and the extension visible) rather than CSS
    // text-overflow's end-only ellipsis -- "thermodynamics_ch...pdf" tells you less than
    // "thermodynam…napter12.pdf" once a real filename runs past the card's fixed width.
    function truncateMiddle(name, maxChars) {
      name = name || '';
      if (name.length <= maxChars) return name;
      const keep = maxChars - 1; // reserve 1 char for the ellipsis itself
      const head = Math.ceil(keep * 0.6);
      const tail = keep - head;
      return tail > 0 ? name.slice(0, head) + '…' + name.slice(name.length - tail) : name.slice(0, keep) + '…';
    }

    function formatFileSize(bytes) {
      if (!bytes && bytes !== 0) return '';
      if (bytes < 1024) return bytes + ' B';
      if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
      return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    }

    // "1 page" vs "{n} pages" -- localizeNum (i18n.js) gives the count itself Devanagari digits
    // in Hindi the same way every other on-screen number does; t()'s own digit pass only ever
    // touches the STATIC template text, never a value substituted in afterward.
    function formatPdfPages(n) {
      return t('chat', n === 1 ? 'pdfPageSingular' : 'pdfPagesPlural').replace('{n}', localizeNum(n));
    }

    // Swaps a card's generic icon for the real first-page thumbnail once it's resolved -- ref is
    // either a chat-upload:// reference (a persisted/sent card, needs a signed URL first, see
    // resolveChatUpload) or a plain data: URL (the live composer preview, already resolved,
    // passed straight through by resolveChatUpload unchanged). Unlike setChatUploadImage, a
    // thumbnail is purely decorative: on any failure the icon already in `thumbEl` just stays,
    // no "unavailable" box, no retry -- the card is never worse than it was before this ran.
    function setChatPdfCardThumb(thumbEl, ref) {
      resolveChatUpload(ref).then(url => {
        if (!url || !thumbEl.isConnected) return;
        const img = document.createElement('img');
        img.alt = '';
        img.onload = function() { thumbEl.innerHTML = ''; thumbEl.appendChild(img); };
        img.src = url;
      });
    }

    // opts: { name, size, status: 'uploading'|'error'|undefined, errorMessage,
    //         pages: number|undefined, pagesPending: boolean, thumbRef: string|undefined,
    //         onClick, onRemove }
    function buildPdfCardEl(opts) {
      const chip = document.createElement('div');
      chip.className = 'chat-pdf-chip';
      if (opts.status === 'uploading') chip.classList.add('chat-pdf-chip-uploading');
      if (opts.status === 'error') chip.classList.add('chat-pdf-chip-error');
      if (opts.onClick) {
        chip.classList.add('chat-pdf-chip-clickable');
        chip.onclick = opts.onClick;
        // A plain <div> never gets Tab/Enter/Space for free -- buildActionsDiv-style buttons do,
        // this card doesn't have that luxury since it also needs to not look like a button.
        chip.tabIndex = 0;
        chip.setAttribute('role', 'button');
        chip.addEventListener('keydown', function(e) {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); opts.onClick(); }
        });
        // Any clickable card means the panel's pdf.js dependency is going to be needed sooner or
        // later -- scheduled in idle time now, and kicked off immediately (no idle wait) the
        // moment a hover/touch suggests a click is actually imminent. See schedulePdfJsPreload's
        // own comment.
        schedulePdfJsPreload();
        chip.addEventListener('mouseenter', loadPdfJsLib, { once: true });
        chip.addEventListener('touchstart', loadPdfJsLib, { once: true, passive: true });
      }

      const fullName = opts.name || t('chat', 'pdfAttachment');
      const sizeStr = opts.size != null ? formatFileSize(opts.size) : '';
      // Full filename + size live here instead of on the card face (see the CSS comment).
      chip.title = sizeStr ? `${fullName} · ${sizeStr}` : fullName;
      chip.setAttribute('aria-label', fullName);

      const thumb = document.createElement('div');
      thumb.className = 'chat-pdf-chip-thumb';
      if (opts.status === 'uploading') {
        thumb.classList.add('chat-pdf-chip-thumb-loading');
        const spinner = document.createElement('div');
        spinner.className = 'chat-pdf-chip-spinner';
        thumb.appendChild(spinner);
      } else {
        const iconWrap = document.createElement('span');
        iconWrap.innerHTML = CHAT_PDF_ICON_SVG;
        thumb.appendChild(iconWrap.firstChild);
        if (opts.thumbRef) setChatPdfCardThumb(thumb, opts.thumbRef);
      }
      chip.appendChild(thumb);

      const meta = document.createElement('div');
      meta.className = 'chat-pdf-chip-meta';
      const nameSpan = document.createElement('span');
      nameSpan.className = 'chat-pdf-chip-name';
      // Extension dropped -- the card's own icon/thumbnail already says "this is a PDF", so the
      // name line can spend its width on the part that actually distinguishes one file from
      // another.
      const displayName = opts.name ? fullName.replace(/\.pdf$/i, '') : fullName;
      nameSpan.textContent = truncateMiddle(displayName, 26);
      // No real filename known (a message sent before filenames were tracked, or a shared
      // snapshot of one) -- the fallback is short enough it's never truncated, so a language
      // switch can safely re-translate it in place like every other data-i18n element.
      if (!opts.name) nameSpan.setAttribute('data-i18n', 'chat.pdfAttachment');
      meta.appendChild(nameSpan);

      const sub = document.createElement('span');
      sub.className = 'chat-pdf-chip-sub';
      if (opts.status === 'uploading') sub.textContent = [t('chat', 'pdfAttachment'), t('chat', 'pdfUploading')].join(' · ');
      else if (opts.status === 'error') sub.textContent = [t('chat', 'pdfAttachment'), opts.errorMessage || t('chat', 'pdfUploadFailed')].join(' · ');
      else if (typeof opts.pages === 'number') sub.textContent = formatPdfPages(opts.pages);
      // Page count never came through (pdf.js still working on it, or it tried and failed, or
      // this is older data from before page counts existed) -- the size shown in that last case
      // is the one place this card's face falls back to it, since there is nothing better to say.
      else if (!opts.pagesPending && sizeStr) sub.textContent = [t('chat', 'pdfAttachment'), sizeStr].join(' · ');
      else sub.textContent = t('chat', 'pdfAttachment');
      meta.appendChild(sub);
      // A real upload failure (never the plan-limit reject above, which never attaches at all)
      // leaves the file itself perfectly usable for this turn -- see uploadChatPdfForPersistence's
      // own comment -- so retrying just needs to re-run the same persistence upload, not the
      // attach itself. On its own row under the error text (meta is a column flexbox) so it's
      // never clipped by the chip's fixed width the way a second inline chunk of text could be.
      if (opts.status === 'error' && opts.onRetry) {
        const retryBtn = document.createElement('button');
        retryBtn.type = 'button';
        retryBtn.className = 'chat-pdf-chip-retry';
        retryBtn.textContent = t('chat', 'retry');
        retryBtn.onclick = function(e) { e.stopPropagation(); opts.onRetry(); };
        meta.appendChild(retryBtn);
      }
      chip.appendChild(meta);

      if (opts.onRemove) {
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'chat-pdf-chip-remove';
        rm.textContent = '✕';
        rm.setAttribute('aria-label', 'Remove');
        rm.onclick = function(e) { e.stopPropagation(); opts.onRemove(); };
        chip.appendChild(rm);
      }
      return chip;
    }

    // A rejected pick (wrong type / too large) never touches selectedPDF -- nothing is attached,
    // so sendMessage can't accidentally send it -- it's just a few-second error card dropped into
    // whichever attachment-preview container is currently visible (same onWelcome idiom as
    // renderAttachmentPreview itself), self-dismissing so it doesn't linger after the student
    // moves on.
    function flashPdfError(name, errorMessage) {
      const onWelcome = !!document.getElementById('welcome');
      const container = document.getElementById(onWelcome ? 'welcome-attachment-preview-inner' : 'attachment-preview-inner');
      container.style.cssText = 'display:flex;align-items:center;gap:8px;padding:4px 0;flex-wrap:wrap;' + (onWelcome ? 'width:100%;' : '');
      const card = buildPdfCardEl({ name, status: 'error', errorMessage, onRemove: function() { card.remove(); } });
      container.appendChild(card);
      setTimeout(function() { if (card.isConnected) card.remove(); }, 5000);
    }

    // Same idea as flashPdfError, for a rejected image pick (wrong type / too large) -- a rejected
    // non-image file previously had NO check at all (see addImageFiles) and could silently attach
    // and send as if it were a photo. Reuses the same chip classes/container as the PDF error card
    // for visual consistency, just without a thumbnail/icon (an image-shaped icon for a file that
    // was JUST rejected as not-really-an-image would be misleading).
    const CHAT_IMAGE_ICON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>';
    function flashImageError(name, errorMessage) {
      const onWelcome = !!document.getElementById('welcome');
      const container = document.getElementById(onWelcome ? 'welcome-attachment-preview-inner' : 'attachment-preview-inner');
      container.style.cssText = 'display:flex;align-items:center;gap:8px;padding:4px 0;flex-wrap:wrap;' + (onWelcome ? 'width:100%;' : '');
      const chip = document.createElement('div');
      chip.className = 'chat-pdf-chip chat-pdf-chip-error';
      const fullName = name || t('chat', 'imageAttachment');
      chip.title = fullName;
      const thumb = document.createElement('div');
      thumb.className = 'chat-pdf-chip-thumb';
      const iconWrap = document.createElement('span');
      iconWrap.innerHTML = CHAT_IMAGE_ICON_SVG;
      thumb.appendChild(iconWrap.firstChild);
      chip.appendChild(thumb);
      const meta = document.createElement('div');
      meta.className = 'chat-pdf-chip-meta';
      const nameSpan = document.createElement('span');
      nameSpan.className = 'chat-pdf-chip-name';
      nameSpan.textContent = truncateMiddle(fullName, 26);
      meta.appendChild(nameSpan);
      const sub = document.createElement('span');
      sub.className = 'chat-pdf-chip-sub';
      sub.textContent = errorMessage;
      meta.appendChild(sub);
      chip.appendChild(meta);
      const rm = document.createElement('button');
      rm.type = 'button';
      rm.className = 'chat-pdf-chip-remove';
      rm.textContent = '✕';
      rm.setAttribute('aria-label', 'Remove');
      rm.onclick = function() { chip.remove(); };
      chip.appendChild(rm);
      container.appendChild(chip);
      setTimeout(function() { if (chip.isConnected) chip.remove(); }, 5000);
    }

    // Shared wording for a file rejected on the student's own plan limit -- used both by
    // addPdfFile's attach-time check (always exactly one reason, since it checks size before even
    // reading the file for pages) and by streamAIResponse's own file-limit 413 fallback (the
    // server's validate_pdf_limits can fail both at once), so a rejected PDF reads identically no
    // matter which side actually caught it. Deliberately short and names only the limit that
    // failed -- no upgrade nudge, unlike the old pdfLimitExceeded* strings this replaces.
    function pdfLimitNoticeLine(exceedsSize, exceedsPages, maxMb, maxPages) {
      if (exceedsSize && exceedsPages) {
        return t('chat', 'fileLimitNoticeBoth').replace('{size}', localizeNum(maxMb)).replace('{pages}', localizeNum(maxPages));
      }
      if (exceedsPages) return t('chat', 'fileLimitNoticePages').replace('{pages}', localizeNum(maxPages));
      return t('chat', 'fileLimitNoticeSize').replace('{size}', localizeNum(maxMb));
    }

    // ---------------- /chat 413 message ----------------
    // Picks the one friendly, translated message for a /chat 413 that isn't the PDF-plan-limit
    // case (streamAIResponse handles that one separately, via pdfLimitNoticeLine above, since it
    // also has to undo the optimistic user row). Distinguished by which fields the backend's own
    // detail object actually carries -- see server.py's validate_doubt_length/validate_pdf_limits
    // (the "unreadable" branch)/validate_image_limits/_send_413, each of which raises this same
    // status with a different detail shape. Checked in this order since request_too_large and the
    // PDF-plan-limit case both carry max_mb.
    function chat413ErrorMessage(detail) {
      detail = detail || {};
      if (detail.max_chars !== undefined) {
        return t('chat', 'doubtTooLong')
          .replace('{length}', localizeNum(detail.length ?? ''))
          .replace('{max}', localizeNum(detail.max_chars ?? ''));
      }
      // detail.message is the server's own (English-only) text -- shown directly here once, but
      // never translated for a Hindi-language student. A dedicated, translated key instead, same
      // as every other case here.
      if (detail.unreadable) return t('chat', 'pdfUnreadable');
      if (detail.max_images !== undefined) return t('chat', 'imageLimitReached').replace('{max}', localizeNum(detail.max_images ?? ''));
      if (detail.request_too_large) return t('chat', 'fileTooLarge').replace('{size}', localizeNum(detail.max_file_mb ?? detail.max_mb ?? ''));
      return t('chat', 'genericErrorRetry');
    }

    // Short, specific reason line for the error chip (see kickOffPdfUpload/buildPdfCardEl) --
    // same "always exactly one reason, named plainly" spirit as pdfLimitNoticeLine just above.
    // 'network' is the one reason common enough to deserve its own localized string (a dropped
    // connection partway through a multi-MB upload); anything else is a short message
    // /chat-pdf-upload itself already returned (e.g. "PDF too large"), so there's nothing to
    // localize -- shown verbatim rather than guessed at. reason is never 'guest' here --
    // kickOffPdfUpload never sets selectedPDFStatus to 'error' for that case.
    function pdfUploadErrorMessage(reason) {
      if (reason === 'network') return t('chat', 'pdfUploadFailedNetwork');
      return reason && reason !== 'server' ? t('chat', 'pdfUploadFailed') + ': ' + reason : t('chat', 'pdfUploadFailed');
    }

    // The small transient banner shown directly above the composer for a file rejected on size/
    // page-count -- NEVER a chat message (no assistant bubble, no retry icon): the rejected file
    // never touches the conversation at all, same as Claude's own chat treats an oversized upload.
    // lines: one short string per rejected file (see pdfLimitNoticeLine above) -- a mixed pick
    // that rejects more than one file at once lists every reason in this same banner instead of
    // popping up a separate one per file. Same onWelcome idiom as flashPdfError/flashImageError so
    // it renders in whichever composer is actually on screen; inserted as a sibling right before
    // that composer's own attachment-preview row, so it always sits above it either way.
    let fileLimitNoticeTimer = null;
    function showFileLimitNotice(lines) {
      clearTimeout(fileLimitNoticeTimer);
      const onWelcome = !!document.getElementById('welcome');
      const container = document.getElementById(onWelcome ? 'welcome-attachment-preview-inner' : 'attachment-preview-inner');
      if (!container || !container.parentNode) return;
      const existing = document.getElementById('fileLimitNotice');
      if (existing) existing.remove();
      const notice = document.createElement('div');
      notice.id = 'fileLimitNotice';
      notice.className = 'file-limit-notice';
      const text = document.createElement('span');
      text.className = 'file-limit-notice-text';
      text.textContent = lines.join(' ');
      notice.appendChild(text);
      const close = document.createElement('button');
      close.type = 'button';
      close.className = 'file-limit-notice-close';
      close.setAttribute('aria-label', t('chat', 'sfbClose'));
      close.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
      close.onclick = function() { notice.remove(); clearTimeout(fileLimitNoticeTimer); };
      notice.appendChild(close);
      container.parentNode.insertBefore(notice, container);
      fileLimitNoticeTimer = setTimeout(function() { if (notice.isConnected) notice.remove(); }, 6000);
    }

    // Must match server.py's own IMAGE_ONLY_PLACEHOLDER_TEXT constant exactly -- sendMessage's
    // own questionForModel fallback already uses this literal; retryMessage needs the same
    // fallback (see its own comment) since userMsg.text for an image-only turn is the raw, often
    // empty, typed caption, never this placeholder.
    const IMAGE_ONLY_PLACEHOLDER_TEXT = 'Describe this image and answer any NEET related content in it.';

    // Retry/Edit need to resend the ORIGINAL image/PDF bytes, not just whatever's visible on the
    // message object -- .images/.pdf there only ever hold Storage URLs (deliberately lightweight,
    // since the whole currentConversation array gets persisted verbatim to chats.messages on
    // every save; stashing raw base64 there would bloat every saved chat row). This holds the raw
    // base64 payload actually sent, but ONLY for the current browser session -- a WeakMap keyed
    // by the message object itself, so entries vanish naturally once a message is edited away.
    // See getResendAttachments for the fallback used when this cache is empty (e.g. after a
    // reload) -- it re-fetches from the persisted Storage URL instead.
    const rawAttachmentCache = new WeakMap();

    // Chat attachments live in a private bucket (since 2026-10-16). msg.images / msg.pdf hold a
    // chat-upload:// reference -- or, in older chats, the old public URL, or a signed URL an old
    // app build saved -- never a link anyone can open. resolveChatUpload turns one into a 1-hour
    // signed URL from /chat-uploads/sign (server.py, own files only). Every request made in the
    // same tick (all the thumbnails of a conversation being rendered) goes out as ONE batched call,
    // and URLs are reused until 5 minutes before they expire. If signing fails or the file isn't in
    // the private bucket, an https value is used as-is: an old public link keeps working for as
    // long as its public copy exists. Anything else that isn't a reference (a just-sent message's
    // local data: URL) passes straight through.
    const CHAT_UPLOAD_REF_RE = /^chat-upload:\/\/|\/storage\/v1\/object\/(?:public\/ncert-daigrams\/chat-uploads\/|sign\/chat-uploads\/)/;
    const chatUploadUrlCache = new Map(); // ref -> { url, expiresAt }
    let chatUploadQueue = new Map();      // ref -> [resolve, ...], sent with the next batch
    let chatUploadFlushTimer = null;

    function isChatUploadRef(value) {
      return typeof value === 'string' && CHAT_UPLOAD_REF_RE.test(value);
    }

    function resolveChatUpload(ref, force) {
      if (!isChatUploadRef(ref)) return Promise.resolve(ref || null);
      const hit = chatUploadUrlCache.get(ref);
      if (!force && hit && hit.expiresAt - Date.now() > 5 * 60 * 1000) return Promise.resolve(hit.url);
      return new Promise(resolve => {
        if (!chatUploadQueue.has(ref)) chatUploadQueue.set(ref, []);
        chatUploadQueue.get(ref).push(resolve);
        if (!chatUploadFlushTimer) chatUploadFlushTimer = setTimeout(flushChatUploadQueue, 0);
      });
    }

    async function flushChatUploadQueue() {
      const batch = chatUploadQueue;
      chatUploadQueue = new Map();
      chatUploadFlushTimer = null;
      const refs = [...batch.keys()];
      const signed = {};
      try {
        const { data: { session } } = await client.auth.getSession();
        if (session) {
          for (let i = 0; i < refs.length; i += 100) {
            const res = await fetch(`${API_BASE}/chat-uploads/sign`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
              body: JSON.stringify({ refs: refs.slice(i, i + 100) })
            });
            if (!res.ok) break;
            const json = await res.json();
            const expiresAt = Date.now() + (json.expires_in || 0) * 1000;
            Object.entries(json.urls || {}).forEach(([ref, url]) => {
              if (!url) return;
              signed[ref] = url;
              chatUploadUrlCache.set(ref, { url, expiresAt });
            });
          }
        }
      } catch (e) {
        // network error -- falls back below, same as an unsigned ref
      }
      batch.forEach((waiters, ref) => {
        const url = signed[ref] || (/^https:\/\//.test(ref) ? ref : null);
        waiters.forEach(resolve => resolve(url));
      });
    }

    // Points a thumbnail <img> at an attachment. On a load error it re-signs once (the URL may
    // have expired while the tab sat open); if that still fails -- the file is gone, e.g. an old
    // public link after the move -- the image is swapped for a small "Image not available" box.
    function setChatUploadImage(img, ref) {
      if (!isChatUploadRef(ref)) { img.src = ref; return; }
      let retried = false;
      const giveUp = () => {
        img.onerror = null;
        const box = document.createElement('div');
        box.className = 'chat-img-unavailable';
        box.setAttribute('data-i18n', 'chat.attachmentUnavailable');
        box.textContent = t('chat', 'attachmentUnavailable');
        img.replaceWith(box);
      };
      img.onerror = async () => {
        if (retried) return giveUp();
        retried = true;
        const fresh = await resolveChatUpload(ref, true);
        if (fresh && fresh !== img.src) img.src = fresh;
        else giveUp();
      };
      resolveChatUpload(ref).then(url => { if (url) img.src = url; else giveUp(); });
    }

    // ---------- NCERT figure images (shown automatically with "From NCERT" quotes) ----------
    // Each shown quote from server.py's _verify_ncert_quotes may carry figures_above/figures_below
    // ({path, caption}, already deduplicated across the whole card server-side -- see
    // _ncert_dedupe_card_figures) -- the association rule itself (which paragraph a figure
    // belongs to) is entirely a server decision; this side just renders whatever it's handed.
    // Signing is the exact same batched/cached/retry-on-error shape as resolveChatUpload/
    // setChatUploadImage just above, against /ncert-figures/sign instead -- a figure's own `path`
    // is always a bare "ncert-figures/<hex>.<ext>" key, so there's no ref-format sniff needed.
    const ncertFigureUrlCache = new Map(); // path -> { url, expiresAt }
    let ncertFigureSignQueue = new Map();  // path -> [resolve, ...], sent with the next batch
    let ncertFigureSignFlushTimer = null;

    function resolveNcertFigureUrl(path, force) {
      const hit = ncertFigureUrlCache.get(path);
      if (!force && hit && hit.expiresAt - Date.now() > 5 * 60 * 1000) return Promise.resolve(hit.url);
      return new Promise(resolve => {
        if (!ncertFigureSignQueue.has(path)) ncertFigureSignQueue.set(path, []);
        ncertFigureSignQueue.get(path).push(resolve);
        if (!ncertFigureSignFlushTimer) ncertFigureSignFlushTimer = setTimeout(flushNcertFigureSignQueue, 0);
      });
    }

    async function flushNcertFigureSignQueue() {
      const batch = ncertFigureSignQueue;
      ncertFigureSignQueue = new Map();
      ncertFigureSignFlushTimer = null;
      const paths = [...batch.keys()];
      const signed = {};
      try {
        const { data: { session } } = await client.auth.getSession();
        if (session) {
          for (let i = 0; i < paths.length; i += 100) {
            const res = await fetch(`${API_BASE}/ncert-figures/sign`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
              body: JSON.stringify({ paths: paths.slice(i, i + 100) })
            });
            if (!res.ok) break;
            const json = await res.json();
            const expiresAt = Date.now() + (json.expires_in || 0) * 1000;
            Object.entries(json.urls || {}).forEach(([path, url]) => {
              if (!url) return;
              signed[path] = url;
              ncertFigureUrlCache.set(path, { url, expiresAt });
            });
          }
        }
      } catch (e) {
        // network error -- every waiter below just gets null, same fallback as a missing file
      }
      batch.forEach((waiters, path) => waiters.forEach(resolve => resolve(signed[path] || null)));
    }

    // One figure as a stacked, full-width block: a rounded, always-white container (see this
    // class's own CSS comment for why dark mode never inverts it), lazy-loaded but visible with
    // no click needed, caption as both the <img> alt text and a small line underneath. The <img>
    // itself is left without a real src here -- data-ncert-figure-path carries the path instead,
    // resolved once this HTML actually lands in the DOM (see hydrateNcertFigureImages), the same
    // two-phase shape setChatUploadImage already uses for a student's own attachments.
    function renderNcertFigureHtml(fig) {
      const path = fig && fig.path ? String(fig.path) : '';
      if (!path) return '';
      const safeCaption = escapeHtml(fig.caption ? String(fig.caption) : '');
      const figureLabel = escapeHtml(t('common', 'ncertFigureAlt'));
      // alt always has something to announce, even with no caption -- but the lightbox's own
      // caption line (a separate, deliberately unchanged concern) must only ever show when
      // there really is one, so it's carried via its own data attribute now rather than reusing
      // .alt the way this used to (which would otherwise put a never-before-shown "NCERT
      // figure" caption line on screen for every figure that has none).
      const altText = safeCaption ? `${figureLabel}: ${safeCaption}` : figureLabel;
      return `<div class="ncert-figure-block">` +
        `<img class="ncert-figure-img" data-ncert-figure-path="${escapeHtml(path)}" data-ncert-figure-caption="${safeCaption}" alt="${altText}" loading="lazy" onclick="if(this.src) showImageLightbox(this.src, this.getAttribute('data-ncert-figure-caption'))">` +
        (safeCaption ? `<div class="ncert-figure-caption">${safeCaption}</div>` : '') +
        `</div>`;
    }

    function renderNcertFiguresHtml(figures) {
      if (!figures || !figures.length) return '';
      return `<div class="ncert-figure-group">${figures.map(renderNcertFigureHtml).join('')}</div>`;
    }

    // Resolves every data-ncert-figure-path <img> inside `container` (batched via
    // resolveNcertFigureUrl above) -- one retry on load error (the URL may have expired while the
    // tab sat open), then falls back to a caption-only box, same "retry once, then give up"
    // pattern as setChatUploadImage, just with the figure's own caption filling the box instead
    // of a generic "not available" string (always known up front, so always more useful).
    function hydrateNcertFigureImages(container) {
      if (!container || !container.querySelectorAll) return;
      container.querySelectorAll('img[data-ncert-figure-path]').forEach(img => {
        const path = img.getAttribute('data-ncert-figure-path');
        let retried = false;
        const giveUp = () => {
          img.onerror = null;
          const box = document.createElement('div');
          box.className = 'ncert-figure-fallback';
          // The figure's own caption (not img.alt, which now always has a generic "NCERT
          // figure" fallback baked in for accessibility -- reading it here would show that
          // generic text in this box even when there never was a caption, changing what this
          // already-existing fallback renders on screen).
          box.textContent = img.getAttribute('data-ncert-figure-caption') || 'Figure not available';
          img.replaceWith(box);
        };
        img.onerror = async () => {
          if (retried) return giveUp();
          retried = true;
          const fresh = await resolveNcertFigureUrl(path, true);
          if (fresh && fresh !== img.src) img.src = fresh;
          else giveUp();
        };
        resolveNcertFigureUrl(path).then(url => { if (url) img.src = url; else giveUp(); });
      });
    }

    // Fetches an attachment URL and resolves it to a base64 data-URL body (no MIME prefix) --
    // shared by both the image and PDF fallback paths below, which only differ in what they do with
    // the decoded result. Throws on an HTTP error rather than base64-ing Storage's JSON error body
    // and resending THAT as the student's image.
    async function fetchUrlAsBase64(url) {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`attachment fetch ${res.status}`);
      const blob = await res.blob();
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(blob);
      });
      return dataUrl;
    }

    // Shared by retryMessage/editMessage. Tries the current-session cache first (fast, no
    // network, works even for a failed/guest upload); falls back to re-fetching from each
    // attachment's own persisted reference otherwise (the only thing that survives a reload) --
    // images and PDF are resolved independently of each other, not mutually exclusive, since a
    // reload can leave either one (or both) needing the network fallback.
    async function getResendAttachments(userMsg) {
      const cached = rawAttachmentCache.get(userMsg);
      if (cached) return cached;
      const result = { images: [], pdf: null };
      if (userMsg && userMsg.images && userMsg.images.length) {
        try {
          result.images = await Promise.all(userMsg.images.map(async (ref) => {
            const url = await resolveChatUpload(ref);
            if (!url) throw new Error('attachment unavailable');
            const dataUrl = await fetchUrlAsBase64(url);
            return { data: dataUrl.split(',')[1], type: dataUrl.split(';')[0].split(':')[1] };
          }));
        } catch (e) {
          result.images = [];
        }
      }
      if (userMsg && userMsg.pdf) {
        try {
          const url = await resolveChatUpload(userMsg.pdf);
          if (!url) throw new Error('attachment unavailable');
          const dataUrl = await fetchUrlAsBase64(url);
          result.pdf = dataUrl.split(',')[1];
        } catch (e) {
          result.pdf = null;
        }
      }
      return result;
    }

    function isPro() {
      // No self-serve billing yet -- plans are flipped manually via the admin endpoint -- but
      // once a user_plan row says otherwise, the UI should honor it. userPlan is kept in sync
      // by refreshUsageBanner() (the only place that already reads user_plan).
      return !!userPlan && userPlan !== 'free';
    }
    function maxImages() {
      return isPro() ? 3 : 1;
    }

    const COMPRESS_MAX_EDGE = 1600; // longest edge, px
    const COMPRESS_QUALITY = 0.85;  // JPEG quality

    function fileToDataUrl(file) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = event => resolve(event.target.result);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
    }

    function loadImageFromFile(file) {
      return new Promise((resolve, reject) => {
        const img = new Image();
        const url = URL.createObjectURL(file);
        img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
        img.onerror = e => { URL.revokeObjectURL(url); reject(e); };
        img.src = url;
      });
    }

    // Resizes/re-encodes to a capped longest edge + JPEG quality before the image ever gets
    // base64'd into the request -- cuts both upload time and Gemini's per-image input tokens
    // (roughly proportional to pixel count). Skips entirely for images already at or under the
    // target edge -- never upscales, and never re-compresses something already small/optimized.
    async function compressImageFile(file) {
      if (!file.type || !file.type.startsWith('image/')) return fileToDataUrl(file);
      let img;
      try {
        img = await loadImageFromFile(file);
      } catch (e) {
        return fileToDataUrl(file); // not decodable as an image -- send the original file untouched
      }
      const longestEdge = Math.max(img.width, img.height);
      if (longestEdge <= COMPRESS_MAX_EDGE) return fileToDataUrl(file);

      const scale = COMPRESS_MAX_EDGE / longestEdge;
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
      return canvas.toDataURL('image/jpeg', COMPRESS_QUALITY);
    }

    // Uploads a chat image attachment to Storage the moment it's attached (not at send time) so
    // its URL is already resolved -- or very close to it -- by the time the student actually hits
    // Send; the message itself still renders instantly off the in-memory base64 regardless (see
    // sendMessage's imgRow), this only feeds the URL that gets persisted for reload-survival (see
    // userMsgObj.images below). Resolves to null rather than throwing on any failure (logged out,
    // network error, etc.) -- a failed upload must never block sending the message, it just means
    // this one image won't survive a page refresh, same as the pre-existing behavior for everyone.
    async function uploadChatImageForPersistence(dataUrl) {
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return null; // guest chats aren't persisted to Supabase at all -- nothing to upload for
        const media_type = dataUrl.split(';')[0].split(':')[1];
        const base64 = dataUrl.split(',')[1];
        const res = await fetch(`${API_BASE}/chat-image-upload`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ data: base64, media_type, user_id: session.user.id })
        });
        const json = await res.json();
        // json.ref = the private-bucket reference to persist. json.url alone only comes from a
        // backend older than this page (a deploy still rolling out) -- an old public URL, still
        // understood everywhere a reference is.
        return json.ref || json.url || null;
      } catch (e) {
        return null;
      }
    }

    // Mirrors uploadChatImageForPersistence exactly, for PDFs -- see /chat-pdf-upload's own
    // comment in server.py for why this exists (a PDF-based doubt had no persisted reference at
    // all, unlike images, so getResendAttachments's Storage-URL fallback had nothing to fall back
    // to after a reload).
    //
    // Returns { ref, reason }, never throws. reason is null on success, 'guest' when there's
    // simply no session to persist under (expected on the new-chat home screen for a student who
    // hasn't logged in yet -- not a failure, the file still attaches and sends fine, there's just
    // nothing to upload for), or a short string describing a REAL failure (addPdfFile's own
    // caller is what turns the 'guest' case into a non-error chip -- this function only reports
    // what happened, it doesn't decide how that's shown).
    async function uploadChatPdfForPersistence(dataUrl) {
      let session;
      try {
        ({ data: { session } } = await client.auth.getSession());
      } catch (e) {
        console.error('chat-pdf-upload: reading the session failed', e);
        return { ref: null, reason: 'network' };
      }
      if (!session) return { ref: null, reason: 'guest' };
      const base64 = dataUrl.split(',')[1];
      let res;
      try {
        res = await fetch(`${API_BASE}/chat-pdf-upload`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ data: base64, user_id: session.user.id })
        });
      } catch (e) {
        console.error('chat-pdf-upload: fetch itself failed (offline/CORS/DNS)', e);
        return { ref: null, reason: 'network' };
      }
      let json;
      try {
        json = await res.json();
      } catch (e) {
        console.error('chat-pdf-upload: response body was not valid JSON', e, 'status:', res.status);
        return { ref: null, reason: 'server' };
      }
      const ref = json.ref || json.url || null; // see uploadChatImageForPersistence
      if (!ref) {
        console.error('chat-pdf-upload: server rejected the upload', json && json.error, 'status:', res.status);
        return { ref: null, reason: json && json.error ? json.error : 'server' };
      }
      return { ref, reason: null };
    }

    // Mirrors server.py's MAX_CHAT_IMAGE_BYTES -- checked AFTER compression (not against the
    // original file's size the way MAX_CHAT_PDF_BYTES is), since compressImageFile already
    // downscales anything over COMPRESS_MAX_EDGE: a large phone photo that compresses down fine
    // must not be rejected for its original size, only for what actually gets sent.
    const MAX_CHAT_IMAGE_BYTES = 8 * 1024 * 1024;
    async function addImageFiles(files) {
      const room = maxImages() - selectedImages.length;
      if (room <= 0) { renderAttachmentPreview(); return; }
      for (const file of files.slice(0, room)) {
        // Previously nothing checked this: a renamed/non-image file silently fell through
        // compressImageFile's own decode-failure fallback (raw fileToDataUrl) and attached as if
        // it were a photo, with no error shown at all -- now caught here, same as addPdfFile's
        // own type check.
        if (!file.type || !file.type.startsWith('image/')) {
          flashImageError(file.name, t('chat', 'imageInvalidType'));
          continue;
        }
        const data = await compressImageFile(file);
        const approxBytes = Math.ceil((data.length - data.indexOf(',') - 1) * 0.75);
        if (approxBytes > MAX_CHAT_IMAGE_BYTES) {
          flashImageError(file.name, t('chat', 'imageTooLarge'));
          continue;
        }
        const entry = { data, name: file.name || 'Pasted image' };
        entry.uploadPromise = uploadChatImageForPersistence(data);
        selectedImages.push(entry);
        renderAttachmentPreview();
      }
    }

    document.getElementById('imageInput').addEventListener('change', function(e) {
      addImageFiles(Array.from(e.target.files));
      this.value = '';
    });

    // pdf.js, vendored under /vendor/pdfjs (no CDN -- vercel.json's CSP only ever had to allow
    // 'self' for it) and loaded lazily: a student who never attaches a PDF never pays for either
    // file. GlobalWorkerOptions.workerSrc is set exactly once, on the first attach.
    let pdfJsLibPromise = null;
    function loadPdfJsLib() {
      if (!pdfJsLibPromise) {
        pdfJsLibPromise = import('/vendor/pdfjs/pdf.min.mjs').then(function(lib) {
          lib.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.min.mjs';
          return lib;
        });
      }
      return pdfJsLibPromise;
    }

    // Gets pdf.js (library + worker) into pdfJsLibPromise well before a click needs it, so
    // opening the panel skips straight to signing the URL and fetching the document. Called from
    // three places: once a rendered chat message turns out to have a PDF (idle time -- never
    // competes with that message's own paint), and on hover/touchstart of either a PDF card or
    // the header Files button (no idle wait there -- both are a strong signal a click is coming
    // within moments). loadPdfJsLib's own pdfJsLibPromise memoization makes every call after the
    // first a no-op, so none of these three callers need to coordinate with each other.
    let pdfJsIdlePreloadScheduled = false;
    function schedulePdfJsPreload() {
      if (pdfJsIdlePreloadScheduled) return;
      pdfJsIdlePreloadScheduled = true;
      if ('requestIdleCallback' in window) window.requestIdleCallback(loadPdfJsLib, { timeout: 2000 });
      else setTimeout(loadPdfJsLib, 300);
    }

    function dataUrlToBytes(dataUrl) {
      const binary = atob(dataUrl.split(',')[1]);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      return bytes;
    }

    // Page count only -- no page ever loaded or rendered, so this is just pdf.js parsing the
    // document's own xref/structure in its worker (see loadPdfJsLib's own comment: a real
    // Worker, not the main thread). Split out from the thumbnail render below (which USED to run
    // synchronously as part of the same step, before the composer card could appear at all) so
    // the attach-time plan-limit gate (addPdfFile) never waits on anything heavier than this.
    // Hard-capped at timeoutMs: a pathological file that hangs pdf.js's own parse must not hang
    // the attach forever -- addPdfFile's own "never block on an unknown page count" rule already
    // covers a timeout the exact same way it covers a parse failure. The caller owns the
    // returned doc (destroy it once actually done, including the timed-out-but-still-running
    // case below) -- this function never destroys it itself, unlike the old extractPdfPreview,
    // since the doc is reused afterward for the thumbnail rather than reopened a second time.
    async function getPdfPageCountWithTimeout(bytes, timeoutMs) {
      const openPromise = (async function() {
        const pdfjsLib = await loadPdfJsLib();
        const doc = await pdfjsLib.getDocument({ data: bytes }).promise;
        return { doc: doc, pages: doc.numPages };
      })();
      let timedOut = false;
      const result = await Promise.race([
        openPromise,
        new Promise(function(resolve) { setTimeout(function() { timedOut = true; resolve(null); }, timeoutMs); })
      ]);
      if (timedOut) {
        // Still let it finish quietly in the background purely to free its own memory -- nothing
        // else ever touches this doc again, the gate already moved on without it.
        openPromise.then(function(r) { r.doc.destroy(); }).catch(function() {});
        return { doc: null, pages: null };
      }
      return result;
    }

    // First-page thumbnail (rendered to a small JPEG), from a document getPdfPageCountWithTimeout
    // already opened -- called only AFTER the composer card shows the file as attached (see
    // addPdfFile), never before, so a dense/slow page render can no longer delay that first paint
    // the way it used to when this ran as part of the same step as the page count above. Destroys
    // doc itself once done (success or failure) -- this is always the last thing that touches it.
    const PDF_THUMB_WIDTH = 160;        // matches the ~160px-wide thumbnail the task asks to upload
    const PDF_THUMB_MAX_BYTES = 30 * 1024;
    async function renderPdfThumbnailFromDoc(doc) {
      let thumbDataUrl = null, thumbBlob = null;
      try {
        const page = await doc.getPage(1);
        const base = page.getViewport({ scale: 1 });
        const viewport = page.getViewport({ scale: PDF_THUMB_WIDTH / base.width });
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(viewport.width));
        canvas.height = Math.max(1, Math.round(viewport.height));
        await page.render({ canvasContext: canvas.getContext('2d'), viewport: viewport }).promise;
        // A dense textbook page can render heavier than a photo at the same pixel size --
        // step quality down until it fits the upload budget, or give up on uploading it (the
        // local preview below still uses whatever came out of the last attempt either way).
        let blob = null;
        for (const quality of [0.75, 0.55, 0.4, 0.25]) {
          blob = await new Promise(function(resolve) { canvas.toBlob(resolve, 'image/jpeg', quality); });
          if (!blob || blob.size <= PDF_THUMB_MAX_BYTES) break;
        }
        if (blob) {
          thumbDataUrl = await new Promise(function(resolve) {
            const fr = new FileReader();
            fr.onload = function() { resolve(fr.result); };
            fr.onerror = function() { resolve(null); };
            fr.readAsDataURL(blob);
          });
          if (blob.size <= PDF_THUMB_MAX_BYTES) thumbBlob = blob;
        }
      } catch (e) {
        // A page that fails to render (an embedded font/CMap this slim vendored build doesn't
        // carry) just leaves the thumbnail blank -- the page count was already read before this
        // ever ran, so it's unaffected either way.
      } finally {
        doc.destroy();
      }
      return { thumbDataUrl: thumbDataUrl, thumbBlob: thumbBlob };
    }

    // 32KB chunks -- large enough that ~180 chunks covers a whole 5-6MB PDF (vs. the single
    // giant call String.fromCharCode(...bytes) would be, which blows the call-stack argument
    // limit on a file this size), small enough that building `binary` is a few hundred cheap
    // string appends rather than one JS-level loop over every individual byte (what the old
    // dataUrlToBytes decode direction did, and what motivated reading the file as raw bytes
    // once up front instead of round-tripping through a data: URL at all -- see addPdfFile).
    const BASE64_CHUNK_BYTES = 0x8000;
    function bytesToBase64(bytes) {
      let binary = '';
      for (let i = 0; i < bytes.length; i += BASE64_CHUNK_BYTES) {
        binary += String.fromCharCode.apply(null, bytes.subarray(i, i + BASE64_CHUNK_BYTES));
      }
      return btoa(binary);
    }

    // Uploads the rendered thumbnail next to its PDF in the same private bucket -- pdfRef is the
    // chat-upload:// reference /chat-pdf-upload already returned, which /chat-pdf-thumb-upload
    // uses server-side to place this under the SAME hex, just as <hex>.thumb.jpg (see its own
    // comment in server.py). Never awaited before a PDF upload itself resolves -- a reference
    // for a PDF that doesn't exist yet has nothing to attach next to.
    async function uploadChatPdfThumbForPersistence(pdfRef, blob) {
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return null;
        const base64 = await new Promise(function(resolve) {
          const fr = new FileReader();
          fr.onload = function() { resolve(fr.result.split(',')[1]); };
          fr.onerror = function() { resolve(null); };
          fr.readAsDataURL(blob);
        });
        if (!base64) return null;
        const res = await fetch(`${API_BASE}/chat-pdf-thumb-upload`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ pdf_ref: pdfRef, data: base64 })
        });
        const json = await res.json();
        return json.ref || null;
      } catch (e) {
        return null;
      }
    }

    // Bumped on every attach/remove -- guards the awaits inside addPdfFile below against a
    // second pick (or a Remove) landing while the first is still mid-flight (reading the file,
    // parsing it for the page count): whichever attach's own generation no longer matches when it
    // reaches the end must not overwrite whatever the composer now actually holds.
    let pdfAttachGeneration = 0;

    // Hard cap on how long the page-count check (getPdfPageCountWithTimeout) is allowed to take
    // before addPdfFile gives up and lets the file through regardless -- a pathological PDF that
    // hangs pdf.js's own parse must never hang the attach itself. See addPdfFile's own "never
    // block on an unknown page count" rule, which already covers a parse failure the same way.
    const PDF_PAGE_COUNT_TIMEOUT_MS = 3000;

    // Checks raw bytes, not the base64 string -- a base64-prefix check would need to account
    // for group-boundary alignment, and would miss a leading UTF-8 BOM (0xEF 0xBB 0xBF) before
    // "%PDF-", which /chat-pdf-upload's own check (server.py, file_bytes.lstrip(b"\xef\xbb\xbf"))
    // already tolerates -- checking bytes directly matches that exactly with no such edge case.
    // Used as addPdfFile's own corruption guard, see its own comment.
    function looksLikePdfBytes(bytes) {
      let i = 0;
      if (bytes.length >= 3 && bytes[0] === 0xEF && bytes[1] === 0xBB && bytes[2] === 0xBF) i = 3;
      return bytes.length >= i + 5 && bytes[i] === 0x25 && bytes[i + 1] === 0x50 && bytes[i + 2] === 0x44 && bytes[i + 3] === 0x46 && bytes[i + 4] === 0x2D; // % P D F -
    }

    // Shared by addPdfFile's own first kickoff and retryPdfUpload's retry -- runs
    // uploadChatPdfForPersistence and turns its { ref, reason } into the card's status/reason,
    // but only if forPDF is still the attachment actually selected (a stale result from an
    // attach/remove/replace that's since moved on must not repaint an unrelated card). reason
    // 'guest' -- no session, so there's simply nothing to persist under -- is deliberately NOT
    // shown as an error: the file itself attached fine and sends fine, it just won't survive a
    // page refresh, exactly like a guest's image attachment already doesn't. Every OTHER falsy
    // ref (network error, server rejection) is a real failure, surfaced with its own reason and
    // a Retry button (see buildPdfCardEl). Returns the resolved ref (or null), same shape
    // selectedPDFUploadPromise's other caller (sendMessage's persistAttachmentsPromise) expects.
    function kickOffPdfUpload(forPDF) {
      return uploadChatPdfForPersistence(forPDF).then(function(result) {
        if (selectedPDF === forPDF) {
          if (result.ref || result.reason === 'guest') {
            selectedPDFStatus = 'ok';
            selectedPDFErrorReason = null;
          } else {
            selectedPDFStatus = 'error';
            selectedPDFErrorReason = result.reason;
          }
          renderAttachmentPreview();
        }
        return result.ref;
      });
    }

    // Wired to the error chip's own Retry button (buildPdfCardEl) -- re-runs just the
    // persistence upload against the SAME already-attached file (selectedPDF still holds its
    // data: URL; nothing about the attach itself needs redoing), rather than asking the student
    // to pick the file again.
    function retryPdfUpload() {
      if (!selectedPDF || selectedPDFStatus !== 'error') return;
      const forPDF = selectedPDF;
      selectedPDFStatus = 'uploading';
      selectedPDFErrorReason = null;
      renderAttachmentPreview();
      selectedPDFUploadPromise = kickOffPdfUpload(forPDF);
    }

    // Shared by the pdfInput 'change' handler below, pasting a PDF into the composer and
    // dropping one onto the chat area -- same validation, same composer card, same upload
    // kickoff no matter how the file arrived.
    //
    // A file over the student's own plan limit (size, or for a PDF, page count -- real numbers
    // from pdfLimits, server.py's own PDF_LIMITS, fetched by refreshUsageBanner and never
    // hardcoded here) never joins the composer at all: this must look exactly like Claude's own
    // chat, not the old behavior of attaching it anyway with an error card that blocked Send (see
    // showFileLimitNotice's own comment). pdfLimits null (not yet fetched) never blocks here --
    // the server's own validate_pdf_limits stays the real authority either way, same rule the old
    // check already followed.
    //
    // The file's raw bytes are read ONCE (file.arrayBuffer(), not FileReader.readAsDataURL) and
    // reused for everything below -- pdf.js reads them directly (no base64 round-trip at all),
    // and bytesToBase64 derives the data: URL chat.html still needs (for sending, and for the
    // local PDF-panel preview) from that same buffer. The old flow read the file twice in
    // different senses: FileReader encoded it to base64 once, then dataUrlToBytes decoded that
    // same base64 straight back into bytes for pdf.js, one JS-level loop iteration per
    // character -- by far the most expensive step in a 27-page/5MB attach's own profile, and
    // pure waste (the bytes it was decoding FROM a base64 string pdf.js never otherwise needed).
    async function addPdfFile(file) {
      // accept=".pdf" on the input already steers the OS picker, but nothing stopped a renamed
      // non-PDF file or an oversized one from getting this far -- both now fail fast, client-side,
      // the same way /chat-pdf-upload itself would reject them, instead of only surfacing on send.
      if (file.type !== 'application/pdf' && !/\.pdf$/i.test(file.name || '')) {
        flashPdfError(file.name, t('chat', 'pdfInvalidType'));
        return;
      }
      if (file.size > MAX_CHAT_PDF_BYTES) {
        flashPdfError(file.name, t('chat', 'pdfTooLarge'));
        return;
      }
      // The size half of the plan-limit check needs nothing but file.size -- known synchronously,
      // before the file is even read.
      if (pdfLimits && file.size > pdfLimits.max_mb * 1024 * 1024) {
        showFileLimitNotice([pdfLimitNoticeLine(true, false, pdfLimits.max_mb, pdfLimits.max_pages)]);
        return;
      }
      const myGeneration = ++pdfAttachGeneration;
      let bytes;
      try {
        bytes = new Uint8Array(await file.arrayBuffer());
      } catch (e) {
        return; // the file itself vanished/became unreadable mid-pick -- nothing to attach or send
      }
      if (myGeneration !== pdfAttachGeneration) return; // superseded by a newer attach/removal
      // Built from `bytes` BEFORE it is handed to pdf.js below, and pdf.js gets an independent
      // copy (bytes.slice()), never `bytes` itself -- pdf.js's getDocument({ data }) transfers
      // the ArrayBuffer to its own Worker, which DETACHES it: confirmed live, a real Uint8Array
      // passed this way has both .length and .buffer.byteLength become 0 the instant that
      // promise resolves. Computing base64 first and only ever letting pdf.js touch a copy means
      // neither order can regress into sending an empty/corrupt PDF again -- see the guard right
      // after getPdfPageCountWithTimeout below for the belt-and-suspenders check on top of this.
      let base64 = bytesToBase64(bytes);
      // The page-count half needs the file actually opened -- a file that can't even be opened,
      // or whose parse ran past the timeout above, is let through here on purpose: a genuinely
      // unreadable/corrupted PDF (or a pathologically slow one) is not a limits problem, so the
      // server decides that one instead of the client guessing; see validate_pdf_limits' own
      // "unreadable" 413, already handled further down in streamAIResponse. doc stays non-null
      // only on a real success -- it's reused below for the thumbnail, then destroyed once that's
      // done, never reopened a second time.
      let doc = null, pages = null;
      try {
        const r = await getPdfPageCountWithTimeout(bytes.slice(), PDF_PAGE_COUNT_TIMEOUT_MS);
        doc = r.doc; pages = r.pages;
      } catch (e) {
        // doc/pages stay null -- same "let it through" outcome as a timeout.
      }
      if (myGeneration !== pdfAttachGeneration) { if (doc) doc.destroy(); return; }
      if (pdfLimits && typeof pages === 'number' && pages > pdfLimits.max_pages) {
        if (doc) doc.destroy();
        showFileLimitNotice([pdfLimitNoticeLine(false, true, pdfLimits.max_mb, pdfLimits.max_pages)]);
        return;
      }
      // Belt-and-suspenders: re-check bytes/base64 are still intact right before they're ever
      // attached -- looksLikePdfBytes catches an empty OR truncated/garbled result the length
      // check alone could miss. A length mismatch or failed magic-byte check here means
      // something (a future change, not necessarily this one) detached/corrupted `bytes` after
      // all -- rebuild straight from the file rather than ever attaching/sending empty content.
      if (bytes.length !== file.size || !base64 || !looksLikePdfBytes(bytes)) {
        console.error('addPdfFile: PDF bytes were corrupted before attaching, rebuilding from the file', { bytesLength: bytes.length, fileSize: file.size, base64Length: base64 ? base64.length : 0 });
        try {
          bytes = new Uint8Array(await file.arrayBuffer());
          base64 = bytesToBase64(bytes);
        } catch (e) {
          if (doc) doc.destroy();
          return;
        }
        if (myGeneration !== pdfAttachGeneration) { if (doc) doc.destroy(); return; }
        if (bytes.length !== file.size || !base64 || !looksLikePdfBytes(bytes)) {
          // Still broken after a fresh read -- not a transient detach, a genuinely unreadable
          // file. Never attach/send empty content; same silent-bail shape as the unreadable-file
          // catch above (the server's own validate_pdf_limits is the backstop either way).
          console.error('addPdfFile: PDF still corrupted after rebuilding from the file, refusing to attach it');
          if (doc) doc.destroy();
          return;
        }
      }
      // The chip appears HERE -- already "ready" (not pending on anything but the upload below),
      // before any thumbnail has ever been rendered. This is the actual fix for the slow attach:
      // a thumbnail render (canvas draw + JPEG encode, possibly at several quality attempts) used
      // to run as part of this same step, before the card could appear at all; it's now kicked
      // off only after this point, see selectedPDFMetaPromise below.
      selectedPDF = 'data:application/pdf;base64,' + base64;
      selectedPDFName = file.name;
      selectedPDFSize = file.size;
      selectedPDFStatus = 'uploading';
      selectedPDFErrorReason = null;
      selectedPDFPages = pages;
      selectedPDFMetaPending = !!doc; // a thumbnail is still coming iff a document stayed open for it
      selectedPDFThumbLocalUrl = null;
      renderAttachmentPreview();
      // Captures the exact data URL this upload is for -- if the student removes/replaces the
      // attachment before this settles, selectedPDF has already moved on and this stale result
      // must not overwrite its (unrelated) status.
      const forPDF = selectedPDF;
      selectedPDFUploadPromise = kickOffPdfUpload(forPDF);
      selectedPDFMetaPromise = (async function() {
        if (!doc) return { pages: pages, thumbRef: null };
        const thumb = await renderPdfThumbnailFromDoc(doc);
        if (selectedPDF === forPDF) {
          selectedPDFMetaPending = false;
          selectedPDFThumbLocalUrl = thumb.thumbDataUrl;
          renderAttachmentPreview();
        }
        let thumbRef = null;
        if (thumb.thumbBlob) {
          const pdfRef = await selectedPDFUploadPromise;
          if (pdfRef) thumbRef = await uploadChatPdfThumbForPersistence(pdfRef, thumb.thumbBlob);
        }
        return { pages: pages, thumbRef: thumbRef };
      })();
    }

    document.getElementById('pdfInput').addEventListener('change', function(e) {
      const file = e.target.files[0];
      this.value = ''; // same spot every other attachment input resets at -- lets picking the same file twice in a row re-fire 'change'
      if (!file) return;
      addPdfFile(file);
    });

    function getPastedImageFiles(e) {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return [];
      const files = [];
      for (let i = 0; i < items.length; i++) {
        if (items[i].type && items[i].type.startsWith('image/')) {
          const f = items[i].getAsFile();
          if (f) files.push(f);
        }
      }
      return files;
    }

    // A PDF's clipboard entry almost never carries a text/plain sibling, but on the rare source
    // that copies both the file and e.g. its path as text, only the file attach should be
    // intercepted below -- the text itself still needs to reach the input normally.
    function getPastedPdfFile(e) {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return null;
      for (let i = 0; i < items.length; i++) {
        if (items[i].type === 'application/pdf') {
          const f = items[i].getAsFile();
          if (f) return f;
        }
      }
      return null;
    }

    input.addEventListener('paste', function(e) {
      const files = getPastedImageFiles(e);
      if (files.length > 0) {
        e.preventDefault();
        addImageFiles(files);
        return;
      }
      const pdf = getPastedPdfFile(e);
      if (pdf) {
        if (!Array.from(e.clipboardData.types || []).includes('text/plain')) e.preventDefault();
        addPdfFile(pdf);
      }
    });

    function handleWelcomePaste(e) {
      const files = getPastedImageFiles(e);
      if (files.length > 0) {
        e.preventDefault();
        // Same as the plusMenu's Upload Image option -- attaching something is not sending it, so
        // this only adds the preview (see renderAttachmentPreview's own onWelcome branch) and never
        // transitions off the welcome screen. Only sendMessage() does that, on an actual send.
        addImageFiles(files);
        return;
      }
      const pdf = getPastedPdfFile(e);
      if (pdf) {
        if (!Array.from(e.clipboardData.types || []).includes('text/plain')) e.preventDefault();
        addPdfFile(pdf);
      }
    }

    // Drag-and-drop onto the chat area (.main, covering both the welcome screen and the open
    // composer, but never the sidebar) -- mirrors the paste handlers above: same addPdfFile /
    // addImageFiles paths, so it gets the same type/size/plan limits for free. dragCounter
    // tracks nested enter/leave across child elements (the overlay itself is pointer-events:none
    // so it's never the thing being entered/left), the standard workaround for dragleave firing
    // on every boundary crossing rather than only on truly leaving .main.
    (function() {
      const dropZone = document.querySelector('.main');
      const overlay = document.getElementById('chatDropOverlay');
      let dragCounter = 0;

      function isFileDrag(e) {
        return !!(e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files'));
      }
      function hideOverlay() {
        dragCounter = 0;
        overlay.classList.remove('active');
      }

      // Prevents the browser from navigating to the dropped file anywhere on the page (not just
      // inside .main) -- a drop on the sidebar, header, or any other chrome must not blow away
      // the whole app. This is in addition to, not instead of, the .main-scoped handlers below.
      document.addEventListener('dragover', function(e) { if (isFileDrag(e)) e.preventDefault(); });
      document.addEventListener('drop', function(e) { if (isFileDrag(e)) e.preventDefault(); });

      dropZone.addEventListener('dragenter', function(e) {
        if (!isFileDrag(e)) return; // a dragged text selection carries no 'Files' type -- ignored
        e.preventDefault();
        dragCounter++;
        overlay.classList.add('active');
      });
      dropZone.addEventListener('dragover', function(e) {
        if (!isFileDrag(e)) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
      });
      dropZone.addEventListener('dragleave', function(e) {
        if (!isFileDrag(e)) return;
        dragCounter = Math.max(0, dragCounter - 1);
        if (dragCounter === 0) overlay.classList.remove('active');
      });
      dropZone.addEventListener('drop', function(e) {
        if (!isFileDrag(e)) return;
        e.preventDefault();
        hideOverlay();
        const files = Array.from(e.dataTransfer.files || []);
        if (files.length === 0) return;
        const pdfs = files.filter(f => f.type === 'application/pdf' || /\.pdf$/i.test(f.name || ''));
        const images = files.filter(f => f.type && f.type.startsWith('image/'));
        if (pdfs.length) addPdfFile(pdfs[0]); // selectedPDF holds one PDF at a time, same as pdfInput
        if (images.length) addImageFiles(images); // addImageFiles itself caps at the plan's room
        if (pdfs.length === 0 && images.length === 0) {
          flashPdfError(files[0].name, t('chat', 'attachUnsupportedType'));
        }
      });
      document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') hideOverlay();
      });
    })();

   // Renders into whichever attachment-preview container is actually on screen right now -- the
   // welcome screen's own (#welcome-attachment-preview-inner, sitting above its single-line
   // search bar) while #welcome is still present, or the real input bar's
   // (#attachment-preview-inner, inside #inputArea) once it's gone. Same selectedImages/
   // selectedPDF state either way; only WHERE it renders differs, so picking an attachment on the
   // welcome screen shows up right there instead of in a hidden #inputArea the student can't see
   // until they've actually sent something (see the plusMenu options and handleWelcomePaste,
   // neither of which transitions off the welcome screen anymore -- only sendMessage() does, on
   // an actual send). Also clears the OTHER container, defensive against a stale render sitting
   // around from just before a transition.
   function renderAttachmentPreview() {
      const onWelcome = !!document.getElementById('welcome');
      const container = document.getElementById(onWelcome ? 'welcome-attachment-preview-inner' : 'attachment-preview-inner');
      const otherContainer = document.getElementById(onWelcome ? 'attachment-preview-inner' : 'welcome-attachment-preview-inner');
      if (otherContainer) otherContainer.innerHTML = '';
      container.innerHTML = '';
      if (selectedImages.length === 0 && !selectedPDF) {
        container.style.display = 'none';
        // Nothing left that could be rejected -- same guard as the real re-sync point below.
        if (!isStreaming && !sendInProgress) sendBtn.disabled = false;
        return;
      }
      container.style.cssText = 'display:flex;align-items:center;gap:8px;padding:4px 0;flex-wrap:wrap;' + (onWelcome ? 'width:100%;' : '');

      selectedImages.forEach((img, i) => {
        const wrap = document.createElement('div');
        wrap.style.cssText = 'position:relative;display:inline-block;';
        wrap.innerHTML = `
          <img src="${img.data}" style="width:60px;height:60px;object-fit:cover;border-radius:8px;border:1px solid #2a2a2a;display:block;"/>
          <button onclick="removeImageAttachment(${i})" aria-label="${t('chat', 'removeAttachment')}" data-i18n-aria-label="chat.removeAttachment" style="position:absolute;top:-6px;right:-6px;background:#333;border:none;color:#ccc;cursor:pointer;font-size:11px;width:18px;height:18px;border-radius:50%;display:flex;align-items:center;justify-content:center;">✕</button>
        `;
        container.appendChild(wrap);
      });

      if (selectedPDF) {
        container.appendChild(buildPdfCardEl({
          name: selectedPDFName, size: selectedPDFSize,
          status: selectedPDFStatus,
          errorMessage: selectedPDFStatus === 'error' ? pdfUploadErrorMessage(selectedPDFErrorReason) : undefined,
          onRetry: selectedPDFStatus === 'error' ? retryPdfUpload : undefined,
          pages: selectedPDFPages, pagesPending: selectedPDFMetaPending, thumbRef: selectedPDFThumbLocalUrl,
          onRemove: removePdfAttachment,
          // The local file itself, not yet uploaded -- opens straight from its data: URL so the
          // preview works even before selectedPDFUploadPromise settles.
          onClick: function() { openPdfPanelLocal(selectedPDF, selectedPDFName, selectedPDFThumbLocalUrl); }
        }));
      }

      if (!isPro() && selectedImages.length >= maxImages()) {
        const notice = document.createElement('span');
        notice.style.cssText = 'font-size:11px;color:#666;';
        notice.textContent = 'Free plan: 1 image · Pro users can add up to 3';
        container.appendChild(notice);
      }
    }

    function removeImageAttachment(index) {
      selectedImages.splice(index, 1);
      document.getElementById('imageInput').value = '';
      renderAttachmentPreview();
    }

    function removePdfAttachment() {
      pdfAttachGeneration++; // cancels any attach for this slot still mid-flight (see addPdfFile)
      selectedPDF = null;
      selectedPDFName = null;
      selectedPDFSize = null;
      selectedPDFStatus = null;
      selectedPDFErrorReason = null;
      selectedPDFUploadPromise = null;
      selectedPDFPages = null;
      selectedPDFMetaPending = false;
      selectedPDFThumbLocalUrl = null;
      selectedPDFMetaPromise = null;
      document.getElementById('pdfInput').value = '';
      renderAttachmentPreview();
    }

    function clearAttachments() {
      pdfAttachGeneration++; // same as removePdfAttachment's own
      selectedImages = [];
      selectedPDF = null;
      selectedPDFName = null;
      selectedPDFSize = null;
      selectedPDFStatus = null;
      selectedPDFErrorReason = null;
      selectedPDFUploadPromise = null;
      selectedPDFPages = null;
      selectedPDFMetaPending = false;
      selectedPDFThumbLocalUrl = null;
      selectedPDFMetaPromise = null;
      document.getElementById('imageInput').value = '';
      document.getElementById('pdfInput').value = '';
      renderAttachmentPreview();
    }
    function addURL() {
      const url = prompt('Enter website URL:');
      if (url) {
        // Same onWelcome idiom as toggleVoice/renderAttachmentPreview -- write into whichever
        // input is actually visible right now, not always the real (possibly still-hidden)
        // #userInput. Adding a URL is exactly as much "not a send" as picking an image/PDF is.
        const onWelcome = !!document.getElementById('welcome');
        const activeInput = onWelcome ? document.getElementById('welcomeInput') : document.getElementById('userInput');
        activeInput.value = activeInput.value + ' ' + url;
      }
    }

    document.addEventListener('click', function(e) {
      // #welcomePlusBtn is also a legitimate opener (calls togglePlusMenu() itself, same as
      // #plusBtn) -- without excluding it here too, this same click bubbling up to document
      // would immediately close the menu it just opened.
      if (!e.target.closest('#plusBtn') && !e.target.closest('#welcomePlusBtn') && !e.target.closest('#plusMenu')) {
        closePlusMenu();
      }
    });
    let isRecording = false;
    let recognition = null;
    let voiceBaseTranscript = '';

    const voiceMessage = document.createElement('div');
    voiceMessage.className = 'voice-message';
    document.body.appendChild(voiceMessage);

    function showVoiceMessage(text, btn) {
      voiceMessage.textContent = text;
      voiceMessage.classList.add('visible');
      const btnRect = (btn || document.getElementById('voiceBtn')).getBoundingClientRect();
      const msgRect = voiceMessage.getBoundingClientRect();
      let left = btnRect.left + btnRect.width / 2 - msgRect.width / 2;
      left = Math.max(8, Math.min(left, window.innerWidth - msgRect.width - 8));
      voiceMessage.style.left = left + 'px';
      voiceMessage.style.top = (btnRect.top - msgRect.height - 8) + 'px';
      clearTimeout(voiceMessage._hideTimer);
      voiceMessage._hideTimer = setTimeout(() => voiceMessage.classList.remove('visible'), 3500);
    }

    const VOICE_ERROR_MESSAGES = {
      'not-allowed': 'Microphone access denied. Allow microphone permission and try again.',
      'service-not-allowed': 'Microphone access denied. Allow microphone permission and try again.',
      'no-speech': 'No speech detected. Try again.',
      'audio-capture': 'No microphone found.',
      'network': 'Network error during voice recognition.'
    };

    function toggleVoice() {
      const onWelcome = !!document.getElementById('welcome');
      const activeInput = onWelcome ? document.getElementById('welcomeInput') : input;
      const activeBtn = onWelcome ? document.getElementById('welcomeVoiceBtn') : document.getElementById('voiceBtn');

      if (!('webkitSpeechRecognition' in window) && !('SpeechRecognition' in window)) {
        showVoiceMessage('Voice input needs Chrome or Edge - not supported in this browser.', activeBtn);
        return;
      }

      if (isRecording) {
        recognition.stop();
        return;
      }

      const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
      recognition = new SpeechRecognition();
      recognition.lang = getLang() === 'hi' ? 'hi-IN' : 'en-US';
      recognition.continuous = false;
      recognition.interimResults = true;
      voiceBaseTranscript = '';

      recognition.onstart = function() {
        isRecording = true;
        activeBtn.classList.add('recording');
      };

      recognition.onresult = function(event) {
        let finalTranscript = '';
        let interimTranscript = '';
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const transcript = event.results[i][0].transcript;
          if (event.results[i].isFinal) {
            finalTranscript += transcript;
          } else {
            interimTranscript += transcript;
          }
        }
        if (finalTranscript) voiceBaseTranscript += finalTranscript;
        activeInput.value = voiceBaseTranscript + interimTranscript;
        autoResizeComposer(activeInput);
      };

      recognition.onend = function() {
        isRecording = false;
        activeBtn.classList.remove('recording');
      };

      recognition.onerror = function(event) {
        isRecording = false;
        activeBtn.classList.remove('recording');
        showVoiceMessage(VOICE_ERROR_MESSAGES[event.error] || 'Voice input error. Please try again.', activeBtn);
      };

      recognition.start();
    }

    // Pulls the "NEET Importance: N/5" and "Chapter: ..." lines DeepSeek's /chat prompt always
    // puts at the top of a doubt answer out of the raw text, so they can be re-rendered as a
    // compact custom row (muted-gold stars + a chapter pill) instead of showing DeepSeek's raw
    // text verbatim. Real output isn't fully consistent (markdown bold sometimes wraps "Chapter:",
    // brackets are inconsistent) so this matches loosely rather than expecting an exact format.
    // Returns unchanged text with no metaHtml when the lines aren't found (e.g. history rows from
    // before this existed, or a non-doubt AI message like an error string).
    // For short inline labels (like the chapter pill below) that may contain $...$ math --
    // e.g. the model writing "The $p$-Block Elements" -- but shouldn't go through parseWithMath's
    // full markdown parser, which would wrap plain text in a <p> block inside what needs to stay
    // an inline pill. Escapes first so any literal HTML in the surrounding text stays safe, then
    // substitutes the (now-escaped) $...$ segments with real KaTeX.
    function renderInlineMathText(text) {
      // Splits math out BEFORE escaping, same as parseWithMath/parseUserMathText below --
      // escaping the whole string first (as this used to) turns a literal "<", ">" or "&" inside
      // a $...$ pair into "&lt;"/"&gt;"/"&amp;" by the time it reaches KaTeX, which KaTeX then
      // can't parse as TeX at all (a red katex-error, e.g. "$\lambda > 500$"). Only the
      // surrounding plain-text segments get escaped; math goes to KaTeX raw.
      const raw = text == null ? '' : String(text);
      const segRe = /\$([^$\n]+)\$/g;
      let html = '';
      let lastIndex = 0;
      let m;
      while ((m = segRe.exec(raw)) !== null) {
        if (m.index > lastIndex) html += escapeHtml(raw.slice(lastIndex, m.index));
        try {
          html += katex.renderToString(addFracSpacing(m[1].trim()), { displayMode: false, throwOnError: false });
        } catch (e) {
          if (window.__sentryCaptureRenderer) window.__sentryCaptureRenderer('katex', e);
          html += escapeHtml(m[0]);
        }
        lastIndex = m.index + m[0].length;
      }
      if (lastIndex < raw.length) html += escapeHtml(raw.slice(lastIndex));
      return html;
    }

    // Legacy AI-answer formatting-marker emoji (book/check/memo/key/magnifying-glass/warning) --
    // SYSTEM_PROMPT and the /solve prompt used to prefix these section labels with them; both
    // prompts are emoji-free now, but older saved/cached answers (chat history, pyq_solution_cache)
    // still have the literal characters in their stored text. Stripping them here, once, before
    // any of the marker-line regexes below run, means those regexes never need their own
    // emoji-optional variants, and old answers render identically to new emoji-free ones. Written
    // via \u{} escapes rather than literal glyphs so this source file itself stays emoji-free.
    const LEGACY_ANSWER_MARKER_RE = /[\u{2705}\u{1F4DA}\u{1F4DD}\u{1F511}\u{1F50D}\u{26A0}\u{FE0F}]\s?/gu;
    function stripAnswerEmojiMarkers(text) {
      return text ? text.replace(LEGACY_ANSWER_MARKER_RE, '') : text;
    }

    // Render-side safety net for the "Answer:" section heading removed from server.py's SYSTEM_PROMPT/
    // _solve_system_prompt (2026-12-10) -- the model no longer writes one, but this still strips a
    // leading "Answer:"/"**Answer:**"/"Answer -" label (or its old Hindi counterpart "उत्तर:"),
    // case-insensitively, with either markdown-bold placement, so an OLD saved chat/cached PYQ
    // solution generated before that change, or any model that still emits the label despite the
    // instruction, renders exactly as if it had never been there. Anchored at the very start (^)
    // ONLY -- never touches "Answer" anywhere else in real content (mid-sentence, "Answer Key:",
    // etc.), since the separator right after the word must be ':' or '-' for the match to fire at
    // all. Shared by extractAnswerMeta (chat doubts, after NEET Importance/Chapter are stripped --
    // or immediately, for the mnemonic/study-aid shape that has neither) and parseWithMath (the PYQ
    // solve modal's raw text, which never has NEET Importance/Chapter lines to strip first).
    const LEADING_ANSWER_LABEL_RE = /^\s*\*{0,2}\s*(answer|उत्तर)\s*\*{0,2}\s*[:\-]\s*\*{0,2}\s*\n*/i;
    function stripLeadingAnswerLabel(text) {
      return text ? text.replace(LEADING_ANSWER_LABEL_RE, '') : text;
    }

    // suppressChapter: true when a verified "From NCERT" quote card (see renderNcertSectionsCardHtml)
    // is being shown for this same message -- the card already names its own chapter in each
    // quote's citation, so the separate chapter pill this function would otherwise build is
    // dropped rather than risking a second, possibly different-sounding chapter reference next to
    // it. chapterText itself is still returned either way (it only feeds the PYQ-search-query
    // sharpening below, never shown to the student on its own), only chapterHtml is suppressed.
    function extractAnswerMeta(text, suppressChapter) {
      if (!text) return { cleanText: text, metaHtml: '' };
      text = stripAnswerEmojiMarkers(text);
      // Second line of defense for the same "DOUBT_TYPE: conversational" first-line marker the
      // streaming loop above now strips at the source -- catches any message saved to history
      // before that fix existed (or any other path that hands raw text straight here without
      // going through that loop), since every render path (reload, version-switch, retry) funnels
      // through this one function.
      text = text.replace(/^\s*DOUBT_TYPE:\s*conversational\s*\n+/i, '');
      // Same reasoning, same fix shape, for "FILE_SUMMARY: yes" (server.py's file-only-turn
      // marker) -- see isFileSummary's own declaration in the streaming loop for the live case.
      text = text.replace(/^\s*FILE_SUMMARY:\s*yes\s*\n+/i, '');
      // Same reasoning, same fix shape, for "VISUAL_INTENT: yes/no" -- the streaming loop strips
      // this live too (see its own comment, just above where it reads VISUAL_INTENT_BUFFER_CAP),
      // but that only covers a message as it's being freshly generated. Any message saved to
      // history before this function had this line (or any future path that hands this function
      // raw text without going through the streaming loop first) still has the literal marker
      // sitting in its saved text -- this strips it on every render, including a reload of an
      // already-saved message, with no separate database cleanup needed.
      text = text.replace(/^\s*VISUAL_INTENT:\s*(yes|no)\s*\n+/i, '');
      const ratingMatch = text.match(/NEET Importance:\s*\[?(\d)\]?\s*\/\s*5/i);
      const chapterMatch = text.match(/\**\s*Chapter:\**\s*\[?([^\n\]]+)\]?/i);
      // Neither line present -- either a non-doubt reply, or the mnemonic/study-aid/format-
      // follow-up shape (SYSTEM_PROMPT omits both NEET Importance and Chapter there), where the
      // answer content follows VISUAL_INTENT directly. Still worth stripping a leading "Answer:"
      // label here too -- an old saved reply in that shape never had NEET Importance/Chapter to
      // strip in the first place, so this is the only chance to catch it.
      if (!ratingMatch && !chapterMatch) return { cleanText: stripLeadingAnswerLabel(text), metaHtml: '' };

      const cleanText = stripLeadingAnswerLabel(
        text
          .replace(/NEET Importance:\s*\[?\d\]?\s*\/\s*5\s*\n*/i, '')
          .replace(/\**\s*Chapter:\**\s*\[?[^\n\]]+\]?\s*\n*/i, '')
          .replace(/^\s+/, '')
      );

      let starsHtml = '';
      if (ratingMatch) {
        const rating = Math.max(1, Math.min(5, parseInt(ratingMatch[1], 10)));
        const filled = '★'.repeat(rating);
        const empty = '<span class="star-empty">' + '★'.repeat(5 - rating) + '</span>';
        starsHtml = `<span class="answer-stars">${filled}${empty}</span><span class="answer-rating-num">${rating}/5</span>`;
      }

      let chapterHtml = '';
      let chapterText = '';
      if (chapterMatch) {
        // Same "text after the last dash separator" convention server.py's
        // extract_chapter_candidate() already uses for diagram matching, so the pill shows just
        // the chapter name ("Cell: The Unit of Life") rather than the full "NCERT Class 11,
        // Chapter 8 — Cell: The Unit of Life" string.
        let chapter = chapterMatch[1].trim();
        for (const sep of ['—', '–', ' - ']) {
          if (chapter.includes(sep)) { chapter = chapter.split(sep).pop().trim(); break; }
        }
        // A real NCERT chapter name (from NEET_SYLLABUS) is always short -- but the model doesn't
        // always follow the "omit this line entirely if no chapter was retrieved" instruction and
        // sometimes writes a fallback sentence instead ("Not available — answering from general
        // knowledge, not a specific retrieved NCERT chapter."), which the regex above still
        // technically matches as a "Chapter:" line. Length-gating here keeps that prose out of
        // chapterText (used to sharpen the PYQ search query below) without needing to maintain a
        // denylist of fallback phrasings -- any real chapter name comfortably clears this.
        if (chapter && chapter.length <= 60) chapterText = chapter;
        if (chapter && !suppressChapter) chapterHtml = `<span class="answer-chapter-pill">${renderInlineMathText(chapter)}</span>`;
      }

      const metaHtml = (starsHtml || chapterHtml) ? `<div class="answer-meta-row">${chapterHtml}${starsHtml}</div>` : '';
      return { cleanText, metaHtml, chapterText };
    }

    // Sharpens the "Previous Year Questions" button's search query with the answer's own chapter
    // name when available, on top of the student's raw doubt text -- confirmed via a real
    // 6-doubt/2-query comparison against search_pyq() that this measurably helps on short,
    // cross-subject-ambiguous doubts (e.g. "derive the equation for kinetic energy" alone pulled
    // in unrelated Arrhenius-equation chemistry results on the word "energy"; adding "— Work,
    // Energy and Power" dropped them) and is neutral-to-marginally-better everywhere else tested.
    function buildPyqSearchQuery(searchText, chapterText) {
      return chapterText ? `${searchText} — ${chapterText}` : searchText;
    }

    // "From NCERT" test feature card (NCERT_SECTIONS_ENABLED, default off -- see server.py).
    // Builds the small quiet card's HTML, or '' if there's nothing to show. escapeHtml on both
    // fields -- quote/citation are model-generated text flowing straight from server.py's JSON
    // payload, never assumed safe just because they passed the substring-verification check
    // (that check only guarantees the quote's WORDS are real, not that it's free of HTML-special
    // characters). Hoisted to top-level scope (was previously local to streamAIResponse) so
    // addMessageRow/switchVersion can render the same saved card on reload/version-switch --
    // and so this one function, not three separate render sites, is what gives the toggle below
    // identical behavior on a live stream and on a history reload.
    //
    // NCERT_QUOTE_MAX (server.py) raised the card's own ceiling well past what reads well inline
    // -- only the first NCERT_CARD_VISIBLE quotes show by default, with the rest behind a small
    // "Show N more" toggle rather than ever growing the card unbounded. _ncertCardSeq gives each
    // card's hidden block its own id (a message can carry more than one card across its
    // versions), plain incrementing counter rather than Math.random() so it's deterministic.
    const NCERT_CARD_VISIBLE = 5;
    let _ncertCardSeq = 0;
    // Converts a stored "_{...}"/"^{...}" marker (admin-ncert-content.html's own additive
    // subscript/superscript notation, for content a Unicode digit glyph can't cover -- a capital
    // letter, most non-digit content) into a real <sub>/<sup>, escaping everything else exactly
    // like escapeHtml already does. A small, independent duplicate of formula-format.js's own
    // ffRenderMarkersHtml -- chat.html doesn't load that admin-only file, and this is the one
    // place a verbatim NCERT quote (never a formula-format.js-managed text box) reaches a
    // student, so it needs the same marker-to-HTML conversion kept in sync here by hand.
    function renderNcertMarkersHtml(text) {
      const re = /([_^])\{([^{}\n]+)\}/g;
      let out = '', last = 0, m;
      while ((m = re.exec(text))) {
        out += escapeHtml(text.slice(last, m.index));
        const tag = m[1] === '_' ? 'sub' : 'sup';
        out += '<' + tag + '>' + escapeHtml(m[2]) + '</' + tag + '>';
        last = m.index + m[0].length;
      }
      out += escapeHtml(text.slice(last));
      return out;
    }

    // A structure-diagram block (admin-ncert-content.html's own "[[struct]]"/"[[/struct]]"
    // convention -- see formula-format.js's ffRenderStructBlockHtml, which this hand-kept-in-sync
    // duplicate mirrors) as one fixed-width character span per column, so a slanted bond still
    // lines up with its atom here too. `content` is already stripped of its marker lines.
    function renderNcertStructBlockHtml(content) {
      const lines = String(content == null ? '' : content).split('\n');
      const rowsHtml = lines.map(line => {
        let charsHtml = '';
        for (const ch of line) charsHtml += `<span class="ncert-struct-char">${ch === ' ' ? '&nbsp;' : escapeHtml(ch)}</span>`;
        return `<div class="ncert-struct-row">${charsHtml || '<span class="ncert-struct-char">&nbsp;</span>'}</div>`;
      });
      return `<div class="ncert-struct-block">${rowsHtml.join('')}</div>`;
    }

    // One quote can contain a "[[struct]]" block alongside ordinary text (e.g. a sentence
    // introducing a structure, followed by the structure itself) -- splits on it so the diagram
    // gets the monospace grid treatment while the rest still gets the usual marker rendering.
    const NCERT_STRUCT_BLOCK_RE = /\[\[struct\]\]\n?([\s\S]*?)\n?\[\[\/struct\]\]/g;
    function renderNcertQuoteBodyHtml(text) {
      NCERT_STRUCT_BLOCK_RE.lastIndex = 0;
      const hasStruct = NCERT_STRUCT_BLOCK_RE.test(text);
      NCERT_STRUCT_BLOCK_RE.lastIndex = 0;
      let out = '', last = 0, m;
      while ((m = NCERT_STRUCT_BLOCK_RE.exec(text))) {
        out += renderNcertMarkersHtml(text.slice(last, m.index));
        out += renderNcertStructBlockHtml(m[1]);
        last = m.index + m[0].length;
      }
      out += renderNcertMarkersHtml(text.slice(last));
      return { html: out, hasStruct };
    }

    function renderNcertSectionsCardHtml(quotes) {
      if (!quotes || !quotes.length) return '';
      // A quote containing a structure diagram skips the curly-quote decoration -- "&ldquo;...&rdquo;"
      // around a multi-line monospace grid reads as quoted prose, which this isn't. Figures the
      // paragraph is associated with (server-computed, already deduplicated across the whole
      // card -- see server.py's _ncert_dedupe_card_figures) render directly above/below it, open
      // by default, exactly the "comes with its text automatically" requirement this feature is
      // for.
      const quoteHtml = q => {
        const body = renderNcertQuoteBodyHtml(q.quote || '');
        const quoteBlock = body.hasStruct
          ? `<div class="ncert-sections-card-quote">${body.html}</div>`
          : `<div class="ncert-sections-card-quote">&ldquo;${body.html}&rdquo;</div>`;
        return renderNcertFiguresHtml(q.figures_above) + quoteBlock + renderNcertFiguresHtml(q.figures_below);
      };
      const citationHtml = c => `<div class="ncert-sections-card-citation">${escapeHtml(c)}</div>`;
      // Groups consecutive quotes sharing the same citation so the source shows once above the
      // group instead of repeating after every quote. A run-based group (rather than a full
      // group-by) is enough since the quotes already arrive ordered by section. Grouping runs
      // over the FULL list before the NCERT_CARD_VISIBLE cut is applied below, so a group that
      // straddles the visible/hidden boundary still prints its source line exactly once -- in
      // the visible half -- instead of a second time when "Show N more" reveals the rest of
      // that same section.
      const groups = [];
      for (const q of quotes) {
        const citation = q.citation || '';
        const last = groups[groups.length - 1];
        if (last && last.citation === citation) last.quotes.push(q);
        else groups.push({ citation, quotes: [q] });
      }
      let remainingVisible = NCERT_CARD_VISIBLE;
      let visibleHtml = '';
      let restHtml = '';
      let restCount = 0;
      for (const g of groups) {
        const visibleQuotes = g.quotes.slice(0, remainingVisible);
        const hiddenQuotes = g.quotes.slice(remainingVisible);
        remainingVisible -= visibleQuotes.length;
        if (visibleQuotes.length) {
          visibleHtml += citationHtml(g.citation) + visibleQuotes.map(quoteHtml).join('');
        }
        if (hiddenQuotes.length) {
          restCount += hiddenQuotes.length;
          // The citation already printed above (in visibleHtml) for this group -- only repeat
          // it here if the whole group landed past the cut and never showed it there.
          restHtml += (visibleQuotes.length ? '' : citationHtml(g.citation)) + hiddenQuotes.map(quoteHtml).join('');
        }
      }
      if (!restCount) {
        return `<div class="ncert-sections-card"><div class="ncert-sections-card-title">From NCERT</div>${visibleHtml}</div>`;
      }
      const restId = `ncert-sections-rest-${++_ncertCardSeq}`;
      const toggleHtml = `<div class="ncert-sections-card-toggle" onclick="var r=document.getElementById('${restId}');var h=r.style.display==='none';r.style.display=h?'':'none';this.textContent=h?'Show less':'Show ${restCount} more';">Show ${restCount} more</div>`;
      return `<div class="ncert-sections-card"><div class="ncert-sections-card-title">From NCERT</div>${visibleHtml}<div class="ncert-sections-card-rest" id="${restId}" style="display:none">${restHtml}</div>${toggleHtml}</div>`;
    }

    // The saved "From NCERT" quotes for whichever version of `msgObj` is currently active --
    // only ever set on a version object (see streamAIResponse's newVersion), never mirrored onto
    // the message itself, since a message can carry several versions (retries) with different
    // quotes (or none). A message saved before version history shipped (ensureVersions' lazy
    // upgrade path) never had this field either way, so this returns null for it exactly as it
    // would have before the feature existed.
    function getActiveNcertQuotes(msgObj) {
      if (!msgObj) return null;
      if (msgObj.versions && msgObj.versions[msgObj.activeVersionIndex]) {
        return msgObj.versions[msgObj.activeVersionIndex].ncertQuotes || null;
      }
      return msgObj.ncertQuotes || null;
    }

    // Parses the CLARIFY_TYPE/QUESTION/OPTION lines that follow an AMBIGUOUS: yes first line
    // (server.py SYSTEM_PROMPT rule 11, stripped of that first line already by the time this
    // runs -- see the AMBIGUOUS branch in streamAIResponse's buffer loop). Fails safe: a
    // missing question or fewer than 2 options means the model didn't follow the wire format,
    // so the caller falls back to showing the raw text rather than a broken button UI.
    function parseClarification(text) {
      const typeMatch = text.match(/^\s*CLARIFY_TYPE:\s*(topic|format)\s*$/im);
      const questionMatch = text.match(/^\s*QUESTION:\s*(.+)$/im);
      const options = [...text.matchAll(/^\s*OPTION:\s*(.+)$/gim)].map(m => m[1].trim()).filter(Boolean);
      const question = questionMatch ? questionMatch[1].trim() : '';
      if (!question || options.length < 2) {
        return { valid: false, raw: text };
      }
      return { valid: true, type: typeMatch ? typeMatch[1].toLowerCase() : 'topic', question, options: options.slice(0, 4) };
    }

    // Minimal, understated clarifying-question UI -- a plain question line + tappable option
    // buttons, styled to match the app's existing muted elements (quote-box) rather than the
    // brand-blue primary-action buttons used elsewhere. `originalTopicText` is the student's own
    // doubt wording, needed by the format-type "Show me the diagram" branch to search on the
    // real topic rather than the option button's own label text.
    function renderClarifyUI(bubble, textArea, info, originalTopicText) {
      if (!info.valid) {
        textArea.innerHTML = parseWithMath(escapeHtml(info.raw || ''));
        return;
      }
      const block = document.createElement('div');
      block.className = 'clarify-block';

      const q = document.createElement('div');
      q.className = 'clarify-question-text';
      q.textContent = info.question;
      block.appendChild(q);

      const optsWrap = document.createElement('div');
      optsWrap.className = 'clarify-options';

      const buttons = [];
      info.options.forEach(optText => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'clarify-option-btn';
        btn.textContent = optText;
        // Share mode is read-only -- these options would otherwise post a brand-new synthetic
        // follow-up message (sendSyntheticMessage/sendClarifyDiagramChoice) into a live
        // streamAIResponse call, exactly the kind of follow-up/continue action a shared snapshot
        // must never trigger. Left visible (so the real answer still reads the same) but inert.
        if (SHARE_MODE) { btn.disabled = true; buttons.push(btn); optsWrap.appendChild(btn); return; }
        btn.onclick = () => {
          buttons.forEach(b => b.disabled = true);
          if (info.type === 'format') {
            // Fixed wording per SYSTEM_PROMPT rule 11 ("Explain it" / "Show me the diagram") --
            // matched by content, not position, so the UI still degrades sanely if the model
            // ever reorders them.
            if (/diagram/i.test(optText)) {
              sendClarifyDiagramChoice(originalTopicText);
            } else {
              sendSyntheticMessage('Explain it in text, not as a diagram.', { pyqSearchText: originalTopicText });
            }
          } else {
            sendSyntheticMessage(optText);
          }
        };
        buttons.push(btn);
        optsWrap.appendChild(btn);
      });
      block.appendChild(optsWrap);

      textArea.innerHTML = '';
      textArea.appendChild(block);
    }

    // Reusable synthetic user-turn sender -- mirrors runExplainSimplyCommand's own
    // addMessageRow + currentConversation.push + streamAIResponse sequence, generalized to any
    // text (a tapped clarify-option label here; other callers may reuse it later).
    function sendSyntheticMessage(text, options = {}) {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      const userIndex = currentConversation.length;
      const userMsgObj = { role: 'user', text, time: new Date().toISOString() };
      addMessageRow('user', text, undefined, userIndex, undefined, userMsgObj);
      currentConversation.push(userMsgObj);
      streamAIResponse(text, options);
    }

    // "Show me the diagram" skips /chat entirely -- there's no text answer to generate, just the
    // diagram lookup the regular Show Diagram button already does. Never touches the doubt
    // quota, same as that button never has: /diagram-match doesn't run through stream_response's
    // billing_context/log_token_usage path at all, so this needs no client-side quota handling
    // of its own.
    async function sendClarifyDiagramChoice(originalTopicText) {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';

      const userText = 'Show me the diagram';
      const userIndex = currentConversation.length;
      const userMsgObj = { role: 'user', text: userText, time: new Date().toISOString() };
      addMessageRow('user', userText, undefined, userIndex, undefined, userMsgObj);
      currentConversation.push(userMsgObj);

      const aiIndex = currentConversation.length;
      const aiRow = document.createElement('div');
      aiRow.className = 'message-row ai';
      aiRow.dataset.msgIndex = aiIndex;
      aiRow.innerHTML = '<div class="avatar ai"><img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" /></div><div class="message-content ai"><div class="message-bubble ai"><div class="bubble-text"></div></div></div>';
      chatWindow.appendChild(aiRow);
      const bubble = aiRow.querySelector('.message-bubble.ai');
      const textArea = aiRow.querySelector('.bubble-text');
      scrollBottom();

      const pendingEl = showDiagramPendingIndicator(bubble, textArea);
      const diagram = await fetchDiagramMatch(originalTopicText, '');
      pendingEl.remove();

      let savedDiagram;
      let fallbackText = '';
      if (diagram && diagram.matched && diagram.image_url) {
        insertAutoEmbedDiagram(bubble, textArea, diagram);
        savedDiagram = diagram;
      } else {
        fallbackText = 'No diagram available for this topic.';
        textArea.innerHTML = parseWithMath(escapeHtml(fallbackText));
      }

      const aiNow = new Date();
      const aiTimeStr = aiNow.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      aiRow.querySelector('.message-content').appendChild(buildActionsDiv('ai', aiTimeStr));

      currentConversation.push({ role: 'ai', text: fallbackText, diagram: savedDiagram, time: aiNow.toISOString() });

      if (pendingSidebarSave) {
        await pendingSidebarSave;
        pendingSidebarSave = null;
      }
      const conv = conversations.find(c => c.id === currentId || c.supabaseId === currentId);
      if (conv) conv.messages = currentConversation;

      const { data: { session: sessionAfter } } = await client.auth.getSession();
      if (sessionAfter && conv && conv.supabaseId) {
        await client.from('chats').update({ messages: currentConversation }).eq('id', conv.supabaseId).eq('user_id', sessionAfter.user.id);
      }
      refreshUsageBanner();
      scrollBottom();
      focusMessageInput();
    }

    // Wraps the AI's "Solution:" step-by-step block (server.py's numeric-answer template, and
    // the /solve endpoint's own "Solution:" section reused by the PYQ-modal solve box -- both
    // flow through parseWithMath) in a centered container, and renders its LAST math expression
    // -- the final computed result -- at KaTeX's own \Large size instead of the CSS em-scaling
    // every other formula in the answer gets. Called before parseWithMath's generic $$/$ passes
    // below, so by the time those run there's no raw $...$ left inside this span for them to
    // touch -- that's what keeps this scoped to the Solution: block instead of reaching into the
    // rest of the answer.
    function renderSolutionStepsHtml(stepsText) {
      const matches = [];
      const segRe = /\$\$([^$]+)\$\$|\$([^$\n]+)\$/g;
      let sm;
      while ((sm = segRe.exec(stepsText)) !== null) matches.push(sm);

      const parts = [];
      let lastIndex = 0;
      matches.forEach((m, i) => {
        if (m.index > lastIndex) parts.push({ type: 'text', value: stepsText.slice(lastIndex, m.index) });
        const isDisplay = m[1] !== undefined;
        parts.push({ type: isDisplay ? 'display' : 'inline', value: (isDisplay ? m[1] : m[2]).trim(), isLast: i === matches.length - 1 });
        lastIndex = m.index + m[0].length;
      });
      if (lastIndex < stepsText.length) parts.push({ type: 'text', value: stepsText.slice(lastIndex) });

      const rendered = parts.map(p => {
        // **bold** -> <strong> on the escaped text -- this whole function's output gets inserted
        // as a raw HTML block (<div class="solution-steps">...) into the string that parseWithMath
        // then hands to marked.parse, and marked treats an already-HTML block as opaque, never
        // re-scanning its contents for inline markdown. Without this, any "**" the model puts
        // inside a Solution: block (both /chat's own numeric-answer format and
        // /solve's PYQ template route through here) stays literal, unrendered asterisks on screen
        // (confirmed via a real /solve response: "**Seed habit**", "**(A)**" etc never became
        // bold). Same fix as pyqbank.html/savedquestions.html's Show Solution panels and
        // scoreboard.html's renderMathInText -- all hit the same underlying gap independently.
        if (p.type === 'text') return escapeHtml(p.value).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\n/g, '<br>');
        try {
          // \Large REPLACES the chat-math-inline/-display CSS scaling for this one segment
          // rather than stacking with it -- rendering it natively bigger via KaTeX itself,
          // not via an em-scaled wrapper span.
          const source = p.isLast ? '\\Large ' + addFracSpacing(p.value) : addFracSpacing(p.value);
          // output:'html' -- this HTML ends up inside parseWithMath's own string, which runs
          // through marked.parse right after (see parseWithMath below for the full explanation of
          // why that makes KaTeX's default MathML <annotation> dangerous: marked's underscore-
          // emphasis scanning reads straight through it and corrupts DOM structure whenever the
          // raw TeX source it contains has an odd underscore count).
          const katexHtml = katex.renderToString(source, { displayMode: p.type === 'display', throwOnError: false, output: 'html' });
          return p.isLast ? katexHtml : '<span class="' + (p.type === 'display' ? 'chat-math-display' : 'chat-math-inline') + '">' + katexHtml + '</span>';
        } catch (e) {
          if (window.__sentryCaptureRenderer) window.__sentryCaptureRenderer('katex', e);
          return escapeHtml(p.type === 'display' ? '$$' + p.value + '$$' : '$' + p.value + '$');
        }
      }).join('');

      return '<div class="solution-steps">' + rendered + '</div>';
    }

    function parseWithMath(text) {
      let html = stripLeadingAnswerLabel(stripAnswerEmojiMarkers(text));
      // Terminator covers every real "Solution:" shape in this codebase. server.py's /solve PYQ
      // template (reused by the PYQ-modal solve box) has no Final Answer line and ends the block
      // at "Key Concept:". server.py's /chat numeric-answer format moved its "Final Answer:" line
      // BEFORE Given/Formula/Solution (answer-first rewrite) so Solution now ends at "Key
      // Points:" instead -- but "Final Answer:"/"अंतिम उत्तर:" is kept as a terminator too so an
      // OLD saved chat answer (generated before that rewrite, where Final Answer still follows
      // Solution) still renders exactly as it did before. Falls back to end of string if none of
      // these show up. Hindi answers use server.py's fixed Hindi labels for the same templates
      // (HINDI_LANG_CONTEXT): "हल:" ... "अंतिम उत्तर:" ... "मुख्य बिंदु:".
      html = html.replace(/(Solution|हल):\n([\s\S]*?)(?=\n\n(?:Final Answer|अंतिम उत्तर):|\n\nKey Concept:|\n\n(?:Key Points|मुख्य बिंदु):|$)/, function(_, label, stepsText) {
        return label + ':\n' + renderSolutionStepsHtml(stepsText);
      });
      html = html.replace(/\$\$([^$]+)\$\$/g, function(_, math) {
        try {
          // output:'html' -- see the DOMPurify.sanitize(marked.parse(...)) call at the end of this
          // function: KaTeX's default MathML <annotation> holds the raw TeX source verbatim (e.g.
          // "CoCl_{3}"), and marked's underscore-emphasis scanning reads straight through it, not
          // knowing it's inside an already-rendered math tag -- an odd underscore count in that
          // leaked text corrupts <em> tags across arbitrarily far DOM structure, visibly
          // duplicating raw "{3}"/"{5}" fragments next to the real formula (confirmed via a real
          // PYQ, "$CoCl_{3}(NH_{3})_{5}$", where this codebase's marked+DOMPurify+KaTeX pattern is
          // shared verbatim with pyqbank.html/savedquestions.html/admin-pyq-preview.html). The
          // visible glyphs come only from .katex-html, never from .katex-mathml, so dropping the
          // annotation via output:'html' is a no-op for what's actually on screen.
          return '<div class="chat-math-display">' + katex.renderToString(addFracSpacing(math.trim()), { displayMode: true, throwOnError: false, output: 'html' }) + '</div>';
        } catch(e) { if (window.__sentryCaptureRenderer) window.__sentryCaptureRenderer('katex', e); return _; }
      });
      // The optional trailing group matches a single bare line break right after the closing $
      // (with any trailing spaces/tabs before it), never a real paragraph break ($$1\n\n$$,
      // rejected by the (?!\n) lookahead) -- a model answer wrapping a long sentence onto the
      // next line right after an inline equation is common, and marked's breaks:true option
      // below turns that one \n into a bare <br> with no space of its own. Left alone, that
      // merges the equation directly into the next word with nothing between them at all (e.g.
      // "$F = -kx$\nfor springs" rendering as "F=-kx" immediately followed by "for", no gap --
      // confirmed live, textContent literally reads "...kxfor springs..."). Re-emitting that
      // newline as a real space here, before marked ever sees it, fixes it at the source instead
      // of trying to patch marked's own <br> behavior after the fact. An ordinary space already
      // there (the far more common case) is untouched -- this only ever fires for the bare-\n
      // shape, which previously had no separator substituted for it at all.
      html = html.replace(/\$([^$\n]+)\$([ \t]*\n(?!\n))?/g, function(_, math, newlineAfter) {
        try {
          // Wrapped in a class rather than sized via a competing CSS rule on .katex directly --
          // KaTeX's own stylesheet already sets .katex's font-size to a deliberately-tuned ratio
          // (its math font's proportions read too small at a flat 1:1 with body text), so a CSS
          // rule targeting .katex would replace that tuning outright instead of building on it.
          // A wrapper span scales relative to ITS OWN font-size context, which KaTeX's internal
          // em-based sizing then still correctly inherits and scales from. The actual size lives
          // in CSS (.chat-math-inline, scoped to .message-bubble.ai) rather than inline here, so
          // it applies uniformly and stays out of non-bubble contexts like the PYQ solve box.
          return '<span class="chat-math-inline">' + katex.renderToString(addFracSpacing(math.trim()), { displayMode: false, throwOnError: false, output: 'html' }) + '</span>' + (newlineAfter ? ' ' : '');
        } catch(e) { if (window.__sentryCaptureRenderer) window.__sentryCaptureRenderer('katex', e); return _; }
      });
      // breaks:true so a single newline in question/option text (e.g. one option per line)
      // renders as a real line break -- marked's default CommonMark behavior collapses a lone
      // \n into a space, only a blank line (\n\n) becomes a new paragraph, which silently ran
      // multi-line option lists together into one line on display despite being saved correctly.
      return DOMPurify.sanitize(marked.parse(html, { breaks: true }));
    }

    // A bare $...$ pair is ambiguous with plain currency text ("it costs $5 and $10"), unlike
    // \(...\), \[...\] and $$...$$ which the student had to type deliberately. Rejecting any
    // pair whose content starts/ends with whitespace catches the currency case (the regex below
    // always grabs through the word between two unrelated $ signs, e.g. "5 and " trailing into
    // a space before the next $) while still accepting real inline maths like "E = mc^2", which
    // never has a space right against either $.
    function looksLikeUserMathDollar(content) {
      return !!content && !/^\s|\s$/.test(content);
    }

    // Student-typed message bubble equivalent of parseWithMath: same KaTeX call/options/macros
    // (addFracSpacing, throwOnError:false, output:'html') and same .chat-math-inline/-display
    // classes, but never runs the raw text through marked/DOMPurify -- a student's own message
    // isn't trusted markdown source, it's plain text that may happen to contain \( \), \[ \],
    // $ or $$ math. Every non-math segment is escaped via escapeHtml and never touched by
    // innerHTML with raw content, so a pasted <script> or onerror= attribute can only ever end
    // up as literal escaped text, never executed.
    function parseUserMathText(text) {
      const raw = text == null ? '' : String(text);
      const segRe = /\$\$([^$]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$([^$\n]+)\$/g;
      const matches = [];
      let mm;
      while ((mm = segRe.exec(raw)) !== null) matches.push(mm);

      const parts = [];
      let lastIndex = 0;
      matches.forEach(function(m) {
        if (m.index > lastIndex) parts.push({ text: raw.slice(lastIndex, m.index) });
        lastIndex = m.index + m[0].length;
        const isDisplay = m[1] !== undefined || m[2] !== undefined;
        const content = m[1] !== undefined ? m[1] : (m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : m[4]));
        const isBareDollar = m[4] !== undefined;
        if (isBareDollar && !looksLikeUserMathDollar(content)) {
          parts.push({ text: m[0] });
        } else {
          parts.push({ math: content.trim(), display: isDisplay, raw: m[0] });
        }
      });
      if (lastIndex < raw.length) parts.push({ text: raw.slice(lastIndex) });

      return parts.map(function(p) {
        if (p.text !== undefined) return escapeHtml(p.text);
        try {
          const html = katex.renderToString(addFracSpacing(p.math), { displayMode: p.display, throwOnError: false, output: 'html' });
          return p.display
            ? '<div class="chat-math-display">' + html + '</div>'
            : '<span class="chat-math-inline">' + html + '</span>';
        } catch (e) {
          if (window.__sentryCaptureRenderer) window.__sentryCaptureRenderer('katex', e);
          return escapeHtml(p.raw);
        }
      }).join('');
    }

    // Scans for the longest prefix of `text` where every $$...$$, $...$ and **...**
    // pair is fully closed. Streaming text past that point is still mid-delimiter
    // (e.g. "$$\frac{1}{2}mv" with no closing $$ yet) and unsafe to run through
    // parseWithMath - it would render broken/partial KaTeX.
    function findSafeRenderBoundary(text) {
      let i = 0;
      let lastSafe = 0;
      let inDisplay = false, inInline = false, inBold = false;
      while (i < text.length) {
        if (!inInline && !inBold && text.startsWith('$$', i)) {
          inDisplay = !inDisplay;
          i += 2;
        } else if (!inDisplay && !inBold && text[i] === '$') {
          inInline = !inInline;
          i += 1;
        } else if (!inDisplay && !inInline && text.startsWith('**', i)) {
          inBold = !inBold;
          i += 2;
        } else {
          i += 1;
        }
        if (!inDisplay && !inInline && !inBold) lastSafe = i;
      }
      return lastSafe;
    }

    function escapeStreamingTail(text) {
      return text
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/\n/g, '<br>');
    }

    // Renders everything up to the last safe boundary through the real pipeline
    // (KaTeX + markdown), and shows the still-open trailing fragment as escaped
    // plain text so raw "$$" / "**" never flashes on screen mid-stream. Call this
    // on a throttle (see RENDER_THROTTLE_MS in streamAIResponse), not per-character -
    // a per-character cached-safe-HTML/live-tail split was tried and pulled back out
    // (see git history) after it introduced its own repeated/duplicated-content bug
    // that wasn't present in this simpler single-write version.
    // Raw Mermaid syntax (```mermaid ... ```) is wide, multi-line, and meaningless to read as
    // text -- showing it while it streams in (whether the fence is still open or has already
    // closed but the rest of the answer is still coming) looked broken. Masked out to a small
    // placeholder here instead; the real diagram only replaces it once the whole message has
    // finished streaming (see renderMermaidBlocksIn) -- deliberately not attempting to swap in
    // the live diagram mid-stream, since piecemeal DOM patching during streaming is exactly what
    // previously caused a duplicated-content bug here (see git history).
    const MERMAID_FENCE_RE = /```mermaid\b[\s\S]*?(?:```|$)/g;

    function maskMermaidBlocksForStreaming(text) {
      return text.replace(MERMAID_FENCE_RE, '\n<div class="mermaid-placeholder">Generating diagram…</div>\n');
    }

    // Previously rendered fullText completely raw, with the "NEET Importance: N/5"/"Chapter: ..."
    // lines only ever swapped for the stars/pill component in the FINAL render that runs once
    // streaming ends (extractAnswerMeta below is the exact same parse that final render already
    // did) -- so for the whole live-typing duration of every academic answer, the student saw the
    // literal unstyled text sitting at the top of the bubble, then watched it visibly snap to the
    // star component the instant the response finished. Running the same extraction on every
    // throttled render tick means the swap happens the moment the "NEET Importance: N/5" line has
    // fully streamed in -- normally within the first tick or two, since it's always the very first
    // line -- instead of waiting for the entire answer. extractAnswerMeta no-ops safely (returns
    // the text unchanged) both before that line is complete and for any bubble that never has one
    // (e.g. the alternate-method sub-explanation rendered via this same function at solDiv).
    // Prefix server.py adds to a friendly stream error (its STREAM_ERROR_MARKER constant) so this
    // page can tell a failed stream apart from real model output -- used to strip it before
    // display and to skip saving it to currentConversation/Supabase. Must stay in sync with that
    // server-side constant.
    const STREAM_ERROR_MARKER = '[[NEETAI_ERROR]]';
    function stripStreamErrorMarker(text) {
      if (text.startsWith(STREAM_ERROR_MARKER)) return { isError: true, text: text.slice(STREAM_ERROR_MARKER.length) };
      return { isError: false, text };
    }

    function renderStreamingText(bubble, fullText) {
      const { cleanText, metaHtml } = extractAnswerMeta(fullText);
      const safeLen = findSafeRenderBoundary(cleanText);
      const safePrefix = maskMermaidBlocksForStreaming(cleanText.slice(0, safeLen));
      bubble.innerHTML = metaHtml + parseWithMath(safePrefix) + escapeStreamingTail(cleanText.slice(safeLen));
    }

    // ---------------- Mermaid flowchart rendering ----------------
    // marked() already turns a ```mermaid fenced block into <pre><code class="language-mermaid">
    // as part of parseWithMath's normal markdown pass -- this is a separate async post-process
    // step that finds those specific blocks and swaps them for a rendered SVG diagram. Kept
    // fully separate from parseWithMath (which every caller expects to return a plain string
    // synchronously) rather than making that function async everywhere it's used.
    let mermaidBlockSeq = 0;

    // Loads mermaid@11 on demand (exact same CDN URL/version the <head> used to load eagerly on
    // every visit) instead of every page load paying for several hundred KB most chats never
    // need. One shared cached Promise: the first caller (whichever runs first -- an actual
    // mermaid block needing to render, or the idle warm-up below) injects the <script> tag; every
    // other caller, including ones already in flight, awaits that same Promise rather than
    // injecting a second tag. A load failure (offline, CDN blocked) caches a rejected Promise for
    // the rest of this page's lifetime -- renderMermaidBlocksIn's own try/catch below turns that
    // into "leave the plain-text code block in place", never a thrown error or a retry storm.
    let _mermaidLoadPromise = null;
    function loadMermaid() {
      if (_mermaidLoadPromise) return _mermaidLoadPromise;
      _mermaidLoadPromise = new Promise((resolve, reject) => {
        if (window.mermaid) { resolve(window.mermaid); return; }
        const script = document.createElement('script');
        script.src = 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js';
        script.onload = () => resolve(window.mermaid);
        script.onerror = () => reject(new Error('mermaid script failed to load'));
        document.head.appendChild(script);
      });
      return _mermaidLoadPromise;
    }

    // Background warm-up: by the time a student's answer actually contains a diagram, mermaid is
    // then usually already loaded from this, so renderMermaidBlocksIn's own await resolves
    // immediately instead of waiting on a fresh download. Deliberately idle-time, not on 'load'
    // directly -- this must never compete with anything the page itself still needs to finish
    // loading/becoming interactive. Skipped entirely on a metered/slow connection (Save-Data on,
    // or effectiveType 2g/slow-2g): a student on either would rather wait the extra moment only if
    // they actually open an answer with a diagram, not spend data on a library most chats never use.
    window.addEventListener('load', () => {
      const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
      if (conn && (conn.saveData || conn.effectiveType === 'slow-2g' || conn.effectiveType === '2g')) return;
      const schedule = window.requestIdleCallback || (fn => setTimeout(fn, 4000));
      schedule(() => { loadMermaid().catch(() => {}); });
    });

    function getMermaidThemeVariables() {
      const isLight = document.body.classList.contains('light-mode');
      return isLight ? {
        background: '#ffffff',
        primaryColor: '#f5f5f7',
        primaryTextColor: '#0d0d0d',
        primaryBorderColor: '#4f8ef7',
        lineColor: '#4f8ef7',
        secondaryColor: '#e8e8f0',
        secondaryBorderColor: '#d5d5dd',
        tertiaryColor: '#ffffff',
        mainBkg: '#f5f5f7',
        nodeTextColor: '#0d0d0d',
        fontFamily: 'Inter, sans-serif',
        fontSize: '15px'
      } : {
        background: '#0d0d0d',
        primaryColor: '#1e1e2e',
        primaryTextColor: '#ececec',
        primaryBorderColor: '#4f8ef7',
        lineColor: '#4f8ef7',
        secondaryColor: '#2a2a3a',
        secondaryBorderColor: '#3a3a4a',
        tertiaryColor: '#111111',
        mainBkg: '#1e1e2e',
        nodeTextColor: '#ececec',
        fontFamily: 'Inter, sans-serif',
        fontSize: '15px'
      };
    }

    // Only called on a fully-streamed answer (never mid-stream -- partial, unclosed ```mermaid
    // syntax would just fail to parse repeatedly and flash broken states). Each matched block is
    // rendered independently, so one bad diagram in a multi-diagram answer doesn't take the
    // others down with it -- a parse failure just leaves that one block as the plain-text code
    // marked already rendered it as, per the fallback requirement.
    async function renderMermaidBlocksIn(containerEl) {
      const codeBlocks = containerEl.querySelectorAll('pre code.language-mermaid');
      if (codeBlocks.length === 0) return;
      try {
        await loadMermaid();
      } catch (e) {
        // Offline, CDN blocked, etc. -- the plain-text code block marked() already rendered is
        // left exactly as-is; never surfaced to the student as an error.
        console.warn('Mermaid failed to load, leaving plain text in place:', e);
        return;
      }
      mermaid.initialize({
        startOnLoad: false,
        theme: 'base',
        themeVariables: getMermaidThemeVariables(),
        fontFamily: 'Inter, sans-serif',
        securityLevel: 'strict',
        // Mermaid's defaults (16px font, ~50px node/rank spacing, ~15px node padding) produce
        // a noticeably oversized diagram compared to the chat text around it, so these stay
        // below default -- but the FIRST cut of this (25/32/8, 13px font) was tightened too far
        // and made multi-branch diagrams (a 9-branch flowchart, for instance) illegible at
        // inline size. Loosened one notch; the real fix for a genuinely complex diagram is
        // click-to-expand (showMermaidModal below), not trying to make every diagram legible
        // shrunk into a chat bubble.
        flowchart: {
          htmlLabels: true,
          curve: 'basis',
          nodeSpacing: 35,
          rankSpacing: 42,
          padding: 10
        },
        // Without this, a parse failure both rejects our own promise (which the catch below
        // already handles) AND independently injects Mermaid's own floating "Syntax error in
        // text" graphic into the page -- this suppresses that second, uncatchable side effect
        // so a bad diagram falls back to silent plain text, not a stray error banner.
        suppressErrorRendering: true
      });
      for (const codeEl of codeBlocks) {
        const preEl = codeEl.closest('pre') || codeEl;
        // The system prompt tells the model never to add its own style/classDef color
        // directives (they fight this file's own theming and reliably produce illegible
        // text -- e.g. light node text on a light fill the model picked), but that's a prompt
        // instruction, not a guarantee. Stripped here too so a model that ignores it still
        // renders with readable, correctly-themed colors instead of a broken-looking diagram.
        const rawCode = codeEl.textContent
          .split('\n')
          .filter(line => !/^\s*(style|classDef)\s+/i.test(line))
          .join('\n');
        try {
          const id = 'mermaid-diagram-' + (mermaidBlockSeq++);
          const { svg } = await mermaid.render(id, rawCode);
          const wrapper = document.createElement('div');
          wrapper.className = 'mermaid-diagram';
          const scrollEl = document.createElement('div');
          scrollEl.className = 'mermaid-diagram-scroll';
          scrollEl.innerHTML = svg;
          wrapper.appendChild(scrollEl);
          sizeMermaidSvgToNatural(scrollEl.querySelector('svg'));
          wrapper.onclick = () => showMermaidModal(svg);
          preEl.replaceWith(wrapper);
        } catch (e) {
          console.warn('Mermaid render failed, leaving plain text in place:', e);
        }
      }
    }

    // Mermaid's own SVG ships width="100%" plus an inline max-width computed from its layout --
    // combined with this file's width:auto/height:auto CSS (needed so a tiny diagram doesn't
    // stretch to fill the bubble), that "auto" resolution turned out to be unreliable inside an
    // overflow:auto ancestor: measured live, it sometimes rendered a several-hundred-px-wide
    // flowchart correctly and sometimes collapsed a modal copy of the exact same SVG to 0x0.
    // Setting explicit pixel width/height from the SVG's own viewBox is deterministic regardless
    // of ancestor/CSS context -- used for both the inline render (relies on .mermaid-diagram's
    // overflow-x:auto if the natural width exceeds the chat column) and the modal (relies on
    // .mermaid-modal-box's overflow:auto the same way, just with far more room before that
    // matters). maxWidth is cleared too, since otherwise Mermaid's own inline max-width -- higher
    // specificity than any external stylesheet rule -- would still cap the explicit width back
    // down.
    function sizeMermaidSvgToNatural(svgEl) {
      if (!svgEl || !svgEl.viewBox || !svgEl.viewBox.baseVal) return;
      const vb = svgEl.viewBox.baseVal;
      if (!vb.width || !vb.height) return;
      svgEl.style.width = vb.width + 'px';
      svgEl.style.height = vb.height + 'px';
      svgEl.style.maxWidth = 'none';
    }

    // Reuses the exact SVG already rendered inline (no second mermaid.render call needed) --
    // just displayed without the inline view's max-width:100% shrink, at its true natural size,
    // inside a box wide/tall enough that most diagrams need no scrolling at all, and overflow:auto
    // as the fallback for ones that still do (works for pinch-zoom-and-pan on mobile too, since
    // nothing here disables default touch/viewport zoom behavior).
    function showMermaidModal(svg) {
      const existing = document.getElementById('mermaid-modal');
      if (existing) existing.remove();

      const modal = document.createElement('div');
      modal.id = 'mermaid-modal';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.75);z-index:1000;display:flex;align-items:center;justify-content:center;';
      modal.onclick = function(e) { if (e.target === modal) modal.remove(); };

      const box = document.createElement('div');
      box.className = 'mermaid-modal-box';

      const header = document.createElement('div');
      header.style.cssText = 'display:flex;justify-content:flex-end;align-items:center;width:100%;margin-bottom:8px;';
      const closeBtn = document.createElement('button');
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', t('chat', 'mermaidModalClose'));
      closeBtn.setAttribute('data-i18n-aria-label', 'chat.mermaidModalClose');
      closeBtn.setAttribute('title', t('chat', 'mermaidModalClose'));
      closeBtn.setAttribute('data-i18n-title', 'chat.mermaidModalClose');
      closeBtn.style.cssText = 'background:none;border:none;color:#888;font-size:20px;cursor:pointer;flex-shrink:0;';
      closeBtn.onclick = () => modal.remove();
      header.appendChild(closeBtn);
      box.appendChild(header);

      const svgHolder = document.createElement('div');
      svgHolder.innerHTML = svg;
      sizeMermaidSvgToNatural(svgHolder.querySelector('svg'));
      box.appendChild(svgHolder);

      modal.appendChild(box);
      document.body.appendChild(modal);
    }

    function escapeHtml(str) {
      const div = document.createElement('div');
      div.textContent = str == null ? '' : String(str);
      return div.innerHTML;
    }

    // ---------------- Match List-I / List-II formatting ----------------
    // Detects "Match List-I with List-II" style questions and lays the two lists out as
    // side-by-side columns instead of one long wall of text. Only kicks in when parsing is
    // unambiguous (both lists found, equal item counts) -- anything less confident falls back
    // to this file's normal rendering untouched, rather than risk mangling a question.
    function findListMarkers_ML(text) {
      // These questions consistently mention "List I ... List II" TWICE: once in the intro
      // sentence, again as the literal column header right before the real items. Taking the
      // LAST "List I" and the first "List II" after it skips the intro and lands on the pair
      // that actually precedes the content. [-–—\s] covers plain hyphen plus en-dash/em-dash,
      // which PDF extraction frequently substitutes for a typeset dash.
      // Also matches "Column-A ... Column-B" style headers (letters, not just roman numerals) --
      // just as common in real questions as "List I ... List II".
      const re = /(list|column)\s*[-–—\s]*\b(I{1,2}|A|B)\b/gi;
      let m;
      const iPositions = [], iiPositions = [];
      while ((m = re.exec(text)) !== null) {
        const marker = m[2].toUpperCase();
        const entry = { start: m.index, end: m.index + m[0].length };
        if (marker === 'I' || marker === 'A') iPositions.push(entry); else iiPositions.push(entry);
      }
      if (iPositions.length === 0 || iiPositions.length === 0) return null;
      const lastI = iPositions[iPositions.length - 1];
      const firstIIAfter = iiPositions.find(p => p.start > lastI.start);
      if (!firstIIAfter) return null;
      return { listIStart: lastI.start, listIEnd: lastI.end, listIIEnd: firstIIAfter.end };
    }

    // Single unified pass rather than "split the List-I block, then the List-II block"
    // separately -- some questions lay items out sequentially (all of List-I, then all of
    // List-II), many interleave them row by row ("(A) M Phase (I) Proteins... (B) G2 Phase
    // (II) Inactive phase..."). Finding every marker of both types in one pass and bucketing
    // by which type each one was handles both layouts without needing to know which one a
    // given question uses.
    const MATCH_LIST_ITEM_RE = /\(\s*([a-hA-H])\s*\)|\(\s*([ivxIVX]{1,4})\s*\)|(?:^|\s)([a-hA-H]|\d{1,2})\.(?=\s|$)|(?:^|\s)([ivxIVX]{1,4})\.(?=\s|$)/g;

    function findItemMarkers_ML(content) {
      const markers = [];
      let m;
      MATCH_LIST_ITEM_RE.lastIndex = 0;
      while ((m = MATCH_LIST_ITEM_RE.exec(content)) !== null) {
        const type = (m[1] !== undefined || m[3] !== undefined) ? 'A' : 'B';
        const leadingSpace = /^\s/.test(m[0]) ? 1 : 0;
        markers.push({ start: m.index + leadingSpace, type });
      }
      return markers;
    }

    // A few source questions repeat "List-II:" (sometimes with a bracketed annotation, e.g.
    // "List-II [Stage of...]:") a second time after the real header pair -- an extraction
    // duplication artifact, not real content. It doesn't match any item marker, so it silently
    // glues onto whatever the last real item happened to be without this cleanup.
    function stripTrailingListArtifact_ML(itemText) {
      return itemText.replace(/\s*[;,.]?\s*(list|column)\s*[-–—\s]*(I{1,2}|A|B)\s*(\[[^\]]*\])?\s*:?\s*$/i, '').trim();
    }

    function parseMatchList_ML(text) {
      const markers = findListMarkers_ML(text);
      if (!markers) return null;
      let content = text.slice(markers.listIEnd);
      // Cut off a trailing instruction sentence ("Choose the correct answer...") before item
      // splitting -- otherwise it glues onto whatever the last real item happens to be.
      const trailerMatch = content.match(/\b(choose|select|identify)\b/i);
      let trailer = '';
      if (trailerMatch) {
        trailer = content.slice(trailerMatch.index).trim();
        content = content.slice(0, trailerMatch.index);
      }
      const itemMarkers = findItemMarkers_ML(content);
      if (itemMarkers.length === 0) return null;
      const itemsI = [], itemsII = [];
      for (let i = 0; i < itemMarkers.length; i++) {
        const start = itemMarkers[i].start;
        const end = i + 1 < itemMarkers.length ? itemMarkers[i + 1].start : content.length;
        const itemText = stripTrailingListArtifact_ML(content.slice(start, end).trim());
        if (!itemText) continue;
        (itemMarkers[i].type === 'A' ? itemsI : itemsII).push(itemText);
      }
      // Equal counts required -- an imbalance means the parse is confused (a stray "(A)"/"(B)"
      // matched inside ordinary text, a source question genuinely missing an item, etc.), and a
      // mismatched pair of columns would be actively misleading rather than merely unhelpful.
      if (itemsI.length === 0 || itemsII.length === 0 || itemsI.length !== itemsII.length) return null;
      return { preamble: text.slice(0, markers.listIStart).trim(), itemsI, itemsII, trailer };
    }

    // formatFn renders one piece of text (preamble/item/trailer). Passed escapeHtml here (not
    // parseWithMath) since this modal's question text has always been shown as plain escaped
    // text via textContent, never through KaTeX/Markdown -- adding that now would be an
    // unrelated behavior change, not part of this fix.
    function renderMatchListHtml_ML(text, formatFn) {
      if (!text) return null;
      const parsed = parseMatchList_ML(text);
      if (!parsed) return null;
      const colHtml = items => items.map(item => `<div class="match-list-item">${formatFn(item)}</div>`).join('');
      return (parsed.preamble ? `<div class="match-list-preamble">${formatFn(parsed.preamble)}</div>` : '')
        + `<div class="match-list-cols"><div class="match-list-col">${colHtml(parsed.itemsI)}</div><div class="match-list-col">${colHtml(parsed.itemsII)}</div></div>`
        + (parsed.trailer ? `<div class="match-list-trailer">${formatFn(parsed.trailer)}</div>` : '');
    }

    // ---------------- Inline match-the-following pairs (no List-I/List-II header) ----------------
    // Some match-the-following questions never say "List-I"/"List-II" at all -- each line
    // already pairs one alpha marker with one roman marker directly, e.g. "(a) Pila (i) Flame
    // cells". findListMarkers_ML above can't anchor on a header that isn't there, so without
    // this those lines just run together with no visible gap between the two halves. Requires
    // >=2 CONSECUTIVE matching lines so a stray "(a) ... (i) ..." inside normal prose, or the
    // options block below the question, is never mistaken for this layout. Lines that already
    // have the two markers on separate lines don't match this per-line pattern and fall through
    // to this file's normal rendering untouched.
    const MATCH_PAIR_LEFT_RE = /^\s*(?:\(\s*([a-hA-H])\s*\)|([a-hA-H])\.)\s+/;
    const MATCH_PAIR_RIGHT_RE = /\(\s*([ivxIVX]{1,4})\s*\)|(?:^|\s)([ivxIVX]{1,4})\.(?=\s|$)/;

    function parseMatchPairLine_MLP(line) {
      const leftMatch = line.match(MATCH_PAIR_LEFT_RE);
      if (!leftMatch) return null;
      const rest = line.slice(leftMatch[0].length);
      const rightMatch = rest.match(MATCH_PAIR_RIGHT_RE);
      if (!rightMatch) return null;
      // Keep the marker itself in the rendered text (matches how the List-I/List-II column
      // renderer above shows "(a) Pila", not just "Pila") -- students need "(a)"/"(i)" visible
      // to match these columns against lettered answer options like "a-iv, b-i, c-ii, d-iii".
      const leftBody = rest.slice(0, rightMatch.index).trim();
      const rightBody = rest.slice(rightMatch.index + rightMatch[0].length).trim();
      if (!leftBody || !rightBody) return null;
      return { left: leftMatch[0].trim() + ' ' + leftBody, right: rightMatch[0].trim() + ' ' + rightBody };
    }

    function findMatchPairRun_MLP(lines) {
      const parsed = lines.map(parseMatchPairLine_MLP);
      let bestStart = -1, bestLen = 0, curStart = -1, curLen = 0;
      for (let i = 0; i < parsed.length; i++) {
        if (parsed[i]) {
          if (curLen === 0) curStart = i;
          curLen++;
          if (curLen > bestLen) { bestLen = curLen; bestStart = curStart; }
        } else {
          curLen = 0;
        }
      }
      return bestLen >= 2 ? { start: bestStart, rows: parsed.slice(bestStart, bestStart + bestLen) } : null;
    }

    function renderMatchPairsHtml_MLP(text, formatFn) {
      if (!text) return null;
      const lines = text.split(/\n/);
      const run = findMatchPairRun_MLP(lines);
      if (!run) return null;
      const before = lines.slice(0, run.start).join('\n').trim();
      const after = lines.slice(run.start + run.rows.length).join('\n').trim();
      const cellsHtml = run.rows.map(r =>
        `<div class="match-pair-cell">${formatFn(r.left)}</div><div class="match-pair-cell">${formatFn(r.right)}</div>`
      ).join('');
      return (before ? `<div class="match-pair-preamble">${formatFn(before)}</div>` : '')
        + `<div class="match-pair-grid">${cellsHtml}</div>`
        + (after ? `<div class="match-pair-trailer">${formatFn(after)}</div>` : '');
    }

    // ---------------- Assertion-Reason / Statement I-II formatting ----------------
    // Detects "Given below are two statements: Assertion (A): ... Reason (R): ..." (or
    // "Statement I: ... Statement II: ...") style questions and breaks them into separate
    // lines (intro, each labelled part, trailer) instead of one dense paragraph. Falls back
    // to this file's normal rendering whenever fewer than 2 distinct markers are found.
    const AR_MARKER_RE = /\b(?:assertion\s*\(?\s*[a-z]?\s*\)?|reason\s*\(?\s*[a-z]?\s*\)?|statements?\s*[-\s]*(?:[ivx]{1,3}|[a-h]|\d{1,2}))\s*:/gi;

    function findAssertionReasonParts_AR(text) {
      const markers = [];
      let m;
      AR_MARKER_RE.lastIndex = 0;
      while ((m = AR_MARKER_RE.exec(text)) !== null) {
        markers.push({ start: m.index, end: m.index + m[0].length, label: m[0] });
      }
      if (markers.length < 2) return null;

      // Same phenomenon as the Match-List parser's intro-vs-header problem: the intro
      // sentence itself often says "...the other is labelled as Reason (R):", which reads
      // identically to a real marker. A real question never labels two parts with the same
      // marker, so when one repeats, keep only its LAST occurrence (closest to the real
      // content) and drop the earlier one as an intro mention.
      const lastByKind = new Map();
      markers.forEach(mk => {
        const kind = mk.label.toLowerCase().replace(/[^a-z0-9]/g, '');
        lastByKind.set(kind, mk);
      });
      const dedupedMarkers = Array.from(lastByKind.values()).sort((a, b) => a.start - b.start);
      if (dedupedMarkers.length < 2) return null;

      const intro = text.slice(0, dedupedMarkers[0].start).trim();

      const afterLastMarker = text.slice(dedupedMarkers[dedupedMarkers.length - 1].end);
      // "In the light of the above statements," almost always precedes "choose/select/
      // identify" in the same sentence -- catching it here too keeps that whole sentence
      // together as the trailer instead of splitting it mid-clause.
      const trailerMatch = afterLastMarker.match(/\b(in the light of|choose|select|identify)\b/i);
      let trailer = '';
      let lastPartEnd = text.length;
      if (trailerMatch) {
        trailer = afterLastMarker.slice(trailerMatch.index).trim();
        lastPartEnd = dedupedMarkers[dedupedMarkers.length - 1].end + trailerMatch.index;
      }

      const parts = [];
      for (let i = 0; i < dedupedMarkers.length; i++) {
        const end = i + 1 < dedupedMarkers.length ? dedupedMarkers[i + 1].start : lastPartEnd;
        const partText = text.slice(dedupedMarkers[i].start, end).trim();
        if (partText) parts.push(partText);
      }
      if (parts.length < 2) return null;

      return { intro, parts, trailer };
    }

    function renderAssertionReasonHtml_AR(text, formatFn) {
      if (!text) return null;
      const parsed = findAssertionReasonParts_AR(text);
      if (!parsed) return null;
      const partsHtml = parsed.parts.map(p => `<div class="ar-part">${formatFn(p)}</div>`).join('');
      return (parsed.intro ? `<div class="ar-intro">${formatFn(parsed.intro)}</div>` : '')
        + partsHtml
        + (parsed.trailer ? `<div class="ar-trailer">${formatFn(parsed.trailer)}</div>` : '');
    }

    // ---------------- Sequential steps / ordered-list formatting ----------------
    // Detects a stem that lists several (i)/(ii)/(iii)... or (a)/(b)/(c)... or (1)/(2)/(3)...
    // items run together in one paragraph (e.g. "correct sequence of steps is (i) ... (ii) ...
    // (iii) ...") and breaks them into one item per line, same spirit as Match-List/AR above.
    // Requires markers strictly consecutive from the first one in their family (i,ii,iii,... or
    // a,b,c,... or 1,2,3,...), at least 3 of them -- a single incidental "(a)" elsewhere in the
    // stem (or a chemical formula like "(NH4)2SO4") shouldn't be mistaken for the start of a list.
    const SEQ_ITEM_RE = /\(\s*([a-hA-H])\s*\)|\(\s*([ivxIVX]{1,4})\s*\)|\(\s*(\d{1,2})\s*\)/g;
    const SEQ_ROMAN_ORDER = ['i','ii','iii','iv','v','vi','vii','viii','ix','x','xi','xii'];

    function seqMarkerOrder_SEQ(raw, family) {
      if (family === 'alpha') return raw.toLowerCase().charCodeAt(0) - 97;
      if (family === 'digit') return parseInt(raw, 10) - 1;
      return SEQ_ROMAN_ORDER.indexOf(raw.toLowerCase());
    }

    function findSequenceMarkers_SEQ(text) {
      const all = [];
      let m;
      // Scan the LaTeX-masked text (math-format.js) so a compound/row label like "(I)" that
      // sits inside a $...$/$$...$$ span or a \begin{array}...\end{array} (e.g. a basicity-
      // ordering table) is never mistaken for a real "(i)/(ii)/(iii)..." answer-step list --
      // masking is length-preserving, so m.index below still points into the real `text`.
      const masked = maskLatexSpans(text);
      SEQ_ITEM_RE.lastIndex = 0;
      while ((m = SEQ_ITEM_RE.exec(masked)) !== null) {
        const family = m[1] ? 'alpha' : (m[2] ? 'roman' : 'digit');
        const raw = m[1] || m[2] || m[3];
        all.push({ start: m.index, family, order: seqMarkerOrder_SEQ(raw, family) });
      }
      if (all.length < 3) return null;

      const counts = {};
      all.forEach(mk => { counts[mk.family] = (counts[mk.family] || 0) + 1; });
      const dominant = Object.keys(counts).reduce((a, b) => counts[a] >= counts[b] ? a : b);
      const chain = all.filter(mk => mk.family === dominant);

      for (let i = 0; i < chain.length; i++) {
        if (chain[i].order !== i) return null;
      }
      return chain.length >= 3 ? chain : null;
    }

    function parseSequenceList_SEQ(text) {
      const markers = findSequenceMarkers_SEQ(text);
      if (!markers) return null;
      const preamble = text.slice(0, markers[0].start).trim();
      const items = [];
      for (let i = 0; i < markers.length; i++) {
        const end = i + 1 < markers.length ? markers[i + 1].start : text.length;
        const itemText = text.slice(markers[i].start, end).trim();
        if (itemText) items.push(itemText);
      }
      if (items.length < 3) return null;
      // Guards against a compact answer-option like "(i) -> (ii) -> (iii)" (a scrambled/
      // identity-order ordering CHOICE, not a real list of steps) -- real steps always have
      // actual words after the marker; a bare marker/arrow chain never does. Must be EVERY
      // item, not just some -- "(a), (b), (c) Only" used to pass here because the trailing
      // "Only" on the last item alone satisfied a .some() check, wrongly exploding a one-line
      // answer combo like "(b), (c) Only" into a 3-line list. Genuine sequence questions have
      // real words after every marker, not just the last one.
      const hasRealContent = items.every(item => /[a-zA-Z]{2,}/.test(item.replace(SEQ_ITEM_RE, '')));
      return hasRealContent ? { preamble, items } : null;
    }

    function renderSequenceListHtml_SEQ(text, formatFn) {
      if (!text) return null;
      const parsed = parseSequenceList_SEQ(text);
      if (!parsed) return null;
      const itemsHtml = parsed.items.map(item => `<div class="seq-list-item">${formatFn(item)}</div>`).join('');
      return (parsed.preamble ? `<div class="seq-list-preamble">${formatFn(parsed.preamble)}</div>` : '')
        + `<div class="seq-list-items">${itemsHtml}</div>`;
    }

    // ---------------- Report a question ----------------
    // Same block as mocktest.html/pyqbank.html/personalised-test.html (kept identical
    // deliberately -- see those files for the original comments). Popup is appended to
    // document.body rather than nested inside the modal's own markup, since it needs to sit
    // above the PYQ modal's overlay and survive it being re-rendered on a subject-tab switch.
    const REPORT_REASONS = [
      { value: 'wrong_answer', label: 'Wrong answer marked' },
      { value: 'unclear', label: 'Question unclear / incomplete' },
      { value: 'diagram_issue', label: 'Diagram missing or broken' },
      { value: 'duplicate', label: 'Duplicate question' },
      { value: 'other', label: 'Other' }
    ];

    function reportFlagBtnHtml(pyqId) {
      return `<button type="button" class="report-flag-btn" title="Report a problem with this question" onclick="event.stopPropagation(); openReportPopup('${pyqId}', this)">report</button>`;
    }

    // Difficulty badge -- computed once by DeepSeek and cached permanently in the DB, never
    // recomputed. Soft-tag treatment: translucent fill of the color, full-strength color for text.
    // pyqId is only ever passed by metaActionsHtml, which itself only ever runs when q.id is
    // truthy (see its own call site) -- always present in practice, but the empty-string
    // fallback keeps this safe to call standalone too.
    function difficultyBadgeHtml(difficulty, pyqId) {
      const COLORS = { Easy: '52,182,115', Moderate: '201,144,47', Difficult: '217,100,90' };
      if (difficulty && COLORS[difficulty]) {
        const rgb = COLORS[difficulty];
        return `<span class="difficulty-badge" style="background:rgba(${rgb},0.14);color:rgb(${rgb});border:1px solid rgba(${rgb},0.3);">${difficulty}</span>`;
      }
      // Not classified yet -- showPYQModal kicks off ensureDifficulties in the background rather
      // than blocking the modal on it (see that function's own comment), so this placeholder pill
      // stands in until patchPyqDifficultyBadges swaps it for the real badge, or quietly drops it
      // if classification fails. Never blocks, never errors -- just shows nothing extra either way.
      return pyqId ? `<span class="difficulty-badge difficulty-badge-pending" data-diff-pending="${pyqId}"></span>` : '';
    }

    function metaActionsHtml(difficulty, pyqId) {
      return `<span style="margin-left:auto;display:inline-flex;align-items:center;gap:10px;">${difficultyBadgeHtml(difficulty, pyqId)}${reportFlagBtnHtml(pyqId)}</span>`;
    }

    // The on-display trigger: called right after a batch of questions is fetched. Already-
    // classified questions cost zero DeepSeek calls -- the backend only classifies (and caches)
    // the ones that come back with difficulty still null. showPYQModal calls this WITHOUT
    // awaiting it (see its own comment) so a live DeepSeek classify call never blocks the modal
    // itself from appearing -- callers that do want to wait (mocktest.html, pyqbank.html, etc.,
    // which render a results grid rather than a single on-demand modal) are unaffected, since
    // this function's own contract -- resolve once `questions` is patched in place -- hasn't
    // changed, only whether a given caller chooses to await it.
    async function ensureDifficulties(questions, table, idField = 'id') {
      const ids = [...new Set((questions || []).map(q => q[idField]).filter(Boolean).map(String))];
      if (!ids.length) return;
      try {
        const resp = await fetch(`${API_BASE}/classify-difficulty`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ table, ids })
        });
        const data = await resp.json();
        if (data && data.difficulties) {
          questions.forEach(q => { const d = data.difficulties[q[idField]]; if (d) q.difficulty = d; });
        }
      } catch (e) {
        console.error('difficulty classify failed', e);
      }
    }

    // Swaps each pending placeholder pill (data-diff-pending="ID") for the real badge now sitting
    // in `questions` (already patched in place by ensureDifficulties by the time this runs), or
    // quietly removes it if classification failed -- an unrated question shows no badge, not a
    // broken one, same as it always has for genuinely never-classified questions before this
    // feature existed. querySelectorAll (not getElementById) because the same question can be
    // showing in more than one place at once in principle, and because the PYQ modal may have
    // already been closed by the time this resolves -- an empty NodeList is simply a no-op.
    function patchPyqDifficultyBadges(questions) {
      (questions || []).forEach(q => {
        if (!q.id) return;
        document.querySelectorAll(`[data-diff-pending="${q.id}"]`).forEach(el => {
          // Explicit '' (not difficultyBadgeHtml(q.difficulty, q.id)) when still unclassified --
          // that call would just re-emit another pending placeholder with the same data-attribute,
          // leaving the pill pulsing forever on a genuine classify failure instead of degrading to
          // no badge at all. outerHTML = '' removes the element cleanly, same end state
          // difficultyBadgeHtml already produces for any other never-classified question.
          el.outerHTML = q.difficulty ? difficultyBadgeHtml(q.difficulty, q.id) : '';
        });
      });
    }

    // Builds a fully-wired "Previous Year Questions" button -- same fetch, same showPYQModal
    // trigger, same button-state handling (loading/found/empty/error, always re-enabled) -- shared
    // by every place a PYQ button appears: a fresh AI answer, switching between message versions,
    // and the live-streaming completion handler. Previously each of those three had its own
    // byte-for-byte copy of this ~25-line block, so a fix like the chapter-suffix or difficulty-
    // blocking changes elsewhere in this file had to be manually mirrored into all three -- easy
    // to silently miss one. searchText/chapterText are whatever each call site already had on hand
    // (the student's own question text, and the answer's own citation-derived chapter, if any).
    function createPyqButton(searchText, chapterText) {
      const pyqBtn = document.createElement('button');
      pyqBtn.className = 'pyq-btn';
      pyqBtn.innerHTML = 'Previous Year Questions';
      pyqBtn.onclick = async function() {
        pyqBtn.disabled = true;
        pyqBtn.innerHTML = 'Searching PYQs...';
        try {
          const res = await fetch(`${API_BASE}/pyq`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ text: buildPyqSearchQuery(searchText, chapterText), chapter: chapterText || '' })
          });
          const data = await res.json();
          if (data.pyqs && data.pyqs.length > 0) {
            showPYQModal(data.pyqs, data.match_type);
            pyqBtn.innerHTML = 'Previous Year Questions';
          } else {
            pyqBtn.innerHTML = 'No PYQs found for this topic yet';
          }
        } catch(e) {
          pyqBtn.innerHTML = 'Error loading';
        } finally {
          // Re-enable in every outcome (success, no-results, error) -- previously only the
          // success branch reset this, so a "no results"/error click permanently disabled
          // the button with no way to retry.
          pyqBtn.disabled = false;
        }
      };
      return pyqBtn;
    }

    // Shared by the PYQ modal's option-click handler and its Show Solution button --
    // correct_answer is blank for a real chunk of the PYQ bank (never verified during
    // extraction). Resolves it for real via DeepSeek the first time anyone needs it for a given
    // question, caches it server-side permanently -- every call after that (this student,
    // any other student, either entry point) is a pure DB read that returns instantly.
    async function ensureCorrectAnswer(q) {
      if (q && q.correct_answer) return q.correct_answer.toLowerCase().trim();
      try {
        const resp = await fetch(`${API_BASE}/ensure-correct-answer`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pyq_id: q.id })
        });
        const data = await resp.json();
        if (data && data.correct_answer) {
          q.correct_answer = data.correct_answer;
          return data.correct_answer.toLowerCase().trim();
        }
      } catch (e) {
        console.error('ensure-correct-answer failed', e);
      }
      return '';
    }

    // The flag button that opened the currently-open report popup -- submitReport's own btnEl
    // argument is the popup's Submit button (appended straight to document.body, not nested
    // inside the question card), so this is tracked separately to find the actual card afterward.
    let reportOriginBtn = null;
    // The questions array showPYQModal is currently rendering from -- see its own comment above
    // for why removeReportedQuestionFromView needs this exposed rather than just removing a DOM node.
    let currentPyqModalQuestions = null;

    function closeReportPopup() {
      const existing = document.getElementById('reportPopup');
      if (existing) existing.remove();
      document.removeEventListener('click', reportPopupOutsideClick, true);
    }

    function reportPopupOutsideClick(e) {
      const popup = document.getElementById('reportPopup');
      if (popup && !popup.contains(e.target)) closeReportPopup();
    }

    function toggleReportNote(radioEl) {
      const note = document.getElementById('reportNote');
      if (note) note.style.display = radioEl.value === 'other' ? 'block' : 'none';
    }

    function openReportPopup(pyqId, btnEl) {
      closeReportPopup();
      reportOriginBtn = btnEl;
      const popup = document.createElement('div');
      popup.id = 'reportPopup';
      popup.className = 'report-popup';
      popup.innerHTML = `
        <div class="report-popup-title">Report a problem</div>
        ${REPORT_REASONS.map(r => `
          <label class="report-reason-row">
            <input type="radio" name="reportReason" value="${r.value}" onchange="toggleReportNote(this)"/> ${r.label}
          </label>`).join('')}
        <textarea class="report-note" id="reportNote" placeholder="Optional note..." style="display:none;" rows="2"></textarea>
        <div class="report-popup-error" id="reportError"></div>
        <div class="report-popup-actions">
          <button type="button" class="report-cancel-btn" onclick="closeReportPopup()">Cancel</button>
          <button type="button" class="report-submit-btn" onclick="submitReport('${pyqId}', this)">Submit</button>
        </div>`;
      document.body.appendChild(popup);
      const rect = btnEl.getBoundingClientRect();
      const popupRect = popup.getBoundingClientRect();
      let left = Math.max(8, Math.min(rect.right - popupRect.width, document.documentElement.clientWidth - popupRect.width - 8));
      let top = Math.min(rect.bottom + 6, document.documentElement.clientHeight - popupRect.height - 8);
      popup.style.left = left + 'px';
      popup.style.top = top + 'px';
      document.addEventListener('click', reportPopupOutsideClick, true);
    }

    async function submitReport(pyqId, btnEl) {
      const popup = document.getElementById('reportPopup');
      const selected = popup.querySelector('input[name="reportReason"]:checked');
      const errEl = document.getElementById('reportError');
      if (!selected) { errEl.textContent = 'Pick a reason first.'; return; }
      errEl.textContent = '';
      const note = document.getElementById('reportNote').value.trim();
      btnEl.disabled = true;
      btnEl.textContent = 'Submitting...';
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 15000);
      try {
        const abortPromise = new Promise((_, reject) => {
          controller.signal.addEventListener('abort', () => reject(new DOMException('Timed out', 'AbortError')));
        });
        const { data: { session } } = await Promise.race([client.auth.getSession(), abortPromise]);
        if (!session) {
          errEl.textContent = 'Please log in to report a question.';
          btnEl.disabled = false; btnEl.textContent = 'Submit';
          return;
        }
        const res = await fetch(`${API_BASE}/report-question`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ pyq_id: pyqId, user_id: session.user.id, reason: selected.value, optional_note: note }),
          signal: controller.signal
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data.error) {
          errEl.textContent = data.detail || data.error || 'Could not submit - try again.';
          btnEl.disabled = false; btnEl.textContent = 'Submit';
          return;
        }
        popup.innerHTML = '<div class="report-popup-thanks">✓ Reported, thank you</div>';
        setTimeout(closeReportPopup, 1600);
        removeReportedQuestionFromView(pyqId);
      } catch (e) {
        errEl.textContent = e.name === 'AbortError' ? 'Timed out - try again.' : 'Could not reach server.';
        btnEl.disabled = false; btnEl.textContent = 'Submit';
      } finally {
        clearTimeout(timeoutId);
      }
    }

    // Was previously left showing the just-flagged question until the student navigated away or
    // refreshed -- /report-question already deactivates the row server-side on submit, this just
    // brings the view in sync immediately instead of waiting for a reload. Also splices it out of
    // currentPyqModalQuestions (see showPYQModal's own comment) so it can't reappear on a subject-
    // tab switch, not just removed from the currently-visible DOM card.
    function removeReportedQuestionFromView(pyqId) {
      const card = reportOriginBtn && reportOriginBtn.closest('.pyq-q-card');
      if (card) card.remove();
      if (currentPyqModalQuestions) {
        const idx = currentPyqModalQuestions.findIndex(q => q.id === pyqId);
        if (idx !== -1) currentPyqModalQuestions.splice(idx, 1);
      }
    }

    // ---------------- Report a diagram ----------------
    // Separate from the question-report flow above -- these target a standalone `diagrams` row
    // (chat.html's auto-embedded/Show-Diagram diagrams, matched via /diagram-match), not a pyq_id,
    // so they need their own request shape (diagram_id + source) and endpoint (/report-diagram).
    // Reuses the exact same .report-popup/.report-reason-row/etc CSS as the question-report popup
    // for visual consistency -- only the data/wiring differs, not the look. A PYQ-sourced diagram
    // shown in the PYQ modal (renderPYQQuestions) has no diagram_id at all and is already covered
    // by that question's own reportFlagBtnHtml (reason: "Diagram missing or broken"), so this
    // button only ever appears where diagram.diagram_id is actually present.
    const DIAGRAM_REPORT_REASONS = [
      { value: 'wrong_image', label: 'Wrong image for this topic' },
      { value: 'mislabeled', label: 'Mislabeled / incorrect caption' },
      { value: 'low_quality', label: 'Low quality / hard to read' },
      { value: 'incorrect_content', label: 'Incorrect content shown' },
      { value: 'other', label: 'Other' }
    ];

    function diagramReportFlagBtnHtml(diagramId, source) {
      return `<button type="button" class="report-flag-btn" title="Report a problem with this diagram" onclick="event.stopPropagation(); openDiagramReportPopup(${diagramId}, '${source}', this)">report</button>`;
    }

    function closeDiagramReportPopup() {
      const existing = document.getElementById('diagramReportPopup');
      if (existing) existing.remove();
      document.removeEventListener('click', diagramReportPopupOutsideClick, true);
    }

    function diagramReportPopupOutsideClick(e) {
      const popup = document.getElementById('diagramReportPopup');
      if (popup && !popup.contains(e.target)) closeDiagramReportPopup();
    }

    function toggleDiagramReportNote(radioEl) {
      const note = document.getElementById('diagramReportNote');
      if (note) note.style.display = radioEl.value === 'other' ? 'block' : 'none';
    }

    function openDiagramReportPopup(diagramId, source, btnEl) {
      closeDiagramReportPopup();
      closeReportPopup();
      const popup = document.createElement('div');
      popup.id = 'diagramReportPopup';
      popup.className = 'report-popup';
      popup.innerHTML = `
        <div class="report-popup-title">Report a problem with this diagram</div>
        ${DIAGRAM_REPORT_REASONS.map(r => `
          <label class="report-reason-row">
            <input type="radio" name="diagramReportReason" value="${r.value}" onchange="toggleDiagramReportNote(this)"/> ${r.label}
          </label>`).join('')}
        <textarea class="report-note" id="diagramReportNote" placeholder="Optional note..." style="display:none;" rows="2"></textarea>
        <div class="report-popup-error" id="diagramReportError"></div>
        <div class="report-popup-actions">
          <button type="button" class="report-cancel-btn" onclick="closeDiagramReportPopup()">Cancel</button>
          <button type="button" class="report-submit-btn" onclick="submitDiagramReport(${diagramId}, '${source}', this)">Submit</button>
        </div>`;
      document.body.appendChild(popup);
      const rect = btnEl.getBoundingClientRect();
      const popupRect = popup.getBoundingClientRect();
      let left = Math.max(8, Math.min(rect.right - popupRect.width, document.documentElement.clientWidth - popupRect.width - 8));
      let top = Math.min(rect.bottom + 6, document.documentElement.clientHeight - popupRect.height - 8);
      popup.style.left = left + 'px';
      popup.style.top = top + 'px';
      document.addEventListener('click', diagramReportPopupOutsideClick, true);
    }

    async function submitDiagramReport(diagramId, source, btnEl) {
      const popup = document.getElementById('diagramReportPopup');
      const selected = popup.querySelector('input[name="diagramReportReason"]:checked');
      const errEl = document.getElementById('diagramReportError');
      if (!selected) { errEl.textContent = 'Pick a reason first.'; return; }
      errEl.textContent = '';
      const note = document.getElementById('diagramReportNote').value.trim();
      btnEl.disabled = true;
      btnEl.textContent = 'Submitting...';
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 15000);
      try {
        const abortPromise = new Promise((_, reject) => {
          controller.signal.addEventListener('abort', () => reject(new DOMException('Timed out', 'AbortError')));
        });
        const { data: { session } } = await Promise.race([client.auth.getSession(), abortPromise]);
        if (!session) {
          errEl.textContent = 'Please log in to report a diagram.';
          btnEl.disabled = false; btnEl.textContent = 'Submit';
          return;
        }
        const res = await fetch(`${API_BASE}/report-diagram`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ diagram_id: diagramId, user_id: session.user.id, source, reason: selected.value, optional_note: note }),
          signal: controller.signal
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data.error) {
          errEl.textContent = data.detail || data.error || 'Could not submit - try again.';
          btnEl.disabled = false; btnEl.textContent = 'Submit';
          return;
        }
        popup.innerHTML = '<div class="report-popup-thanks">✓ Reported, thank you</div>';
        setTimeout(closeDiagramReportPopup, 1600);
      } catch (e) {
        errEl.textContent = e.name === 'AbortError' ? 'Timed out - try again.' : 'Could not reach server.';
        btnEl.disabled = false; btnEl.textContent = 'Submit';
      } finally {
        clearTimeout(timeoutId);
      }
    }

    async function showPYQModal(questions, matchType = 'exact') {
      const existing = document.getElementById('pyq-modal');
      if (existing) existing.remove();

      // Last line of defence (mirrors server.py's is_renderable_mcq, kept identical here and in
      // pyqbank.html -- the canonical copy --, mocktest.html, personalised-test.html and
      // savedquestions.html): the server already filters a broken MCQ out of every search_pyq
      // result, but a question that still somehow reaches this modal must never be rendered with
      // an empty option box. Filtered before the dominant-subject detection below, not after, so
      // the subject tabs/counts are based on what's actually shown.
      questions = questions.filter(isRenderableMcq);

      // Exposed at module level so removeReportedQuestionFromView (called from outside this
      // closure) can splice a reported question out of the SAME array renderPYQQuestions filters
      // from on every subject-tab switch -- removing only the rendered DOM card would otherwise
      // let the reported question silently reappear the moment the student switches tabs and
      // back, since that re-render re-reads from this array fresh each time.
      currentPyqModalQuestions = questions;

      // Works whether or not the match_pyq RPC's own column list already includes difficulty --
      // already-set values cost zero DeepSeek calls either way, this just fills in anything null.
      // Deliberately NOT awaited: ~37% of the PYQ bank has no cached difficulty yet, and with 5
      // results per search that means most real opens would otherwise block the entire modal on
      // a live DeepSeek classify call (measured ~2s) before a student sees anything at all. The
      // modal now renders immediately with whatever's already cached; each still-unclassified
      // question gets a pulsing placeholder pill (difficultyBadgeHtml) that patchPyqDifficultyBadges
      // swaps for the real badge -- or quietly drops, on failure -- once this resolves in the
      // background. ensureDifficulties already fails open internally (try/catch, never throws),
      // so there's nothing to catch here.
      ensureDifficulties(questions, 'pyq').then(() => patchPyqDifficultyBadges(questions));

      const modal = document.createElement('div');
      modal.id = 'pyq-modal';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.7);z-index:1000;display:flex;align-items:center;justify-content:center;';

    const box = document.createElement('div');
      box.className = 'pyq-modal-box';
      // display:flex column + overflow:hidden here (not overflow-y:auto -- that moved to the new
      // .pyq-modal-scroll wrapper below) is what keeps header a normal, non-scrolling flex child
      // instead of something that scrolls away with the rest of the modal's content: the X button
      // was only ever reachable at scroll-position 0 before, since header lived inside the same
      // scrolling box as everything else.
      box.style.cssText = 'background:#1e1e2e;border-radius:12px;max-width:700px;width:90%;max-height:80vh;display:flex;flex-direction:column;overflow:hidden;color:#fff;';

      // Detect dominant subject from questions
      const subjectCounts = {};
      questions.forEach(q => { if (q.subject) subjectCounts[q.subject] = (subjectCounts[q.subject] || 0) + 1; });
      const dominantSubject = Object.keys(subjectCounts).sort((a,b) => subjectCounts[b]-subjectCounts[a])[0] || 'Biology';
      let activeSubject = dominantSubject;

     const header = document.createElement('div');
      // padding here replaces box's own removed padding for this row specifically -- flex-shrink:0
      // keeps this from ever being compressed by the scroll area below claiming space.
      header.style.cssText = 'display:flex;flex-direction:column;gap:4px;padding:24px 24px 16px 24px;flex-shrink:0;';
      // matchType: 'exact' -- primary threshold search found a direct hit. 'related' -- the
      // relaxed "related, not exact" pass instead (see PYQ_FALLBACK_THRESHOLD in server.py).
      // 'chapter' -- neither semantic pass found anything, these are just every PYQ from the same
      // chapter as the answer's own citation (see PYQ_CARD_COLUMNS/chapter fallback in
      // search_pyq). Each gets its own color/subtitle so a student isn't misled into thinking
      // these directly answer their doubt.
      const titleRow = document.createElement('div');
      titleRow.style.cssText = 'display:flex;justify-content:space-between;align-items:center;';
      const titleByType = {
        exact: `<h3 style="margin:0;color:#4f8ef7;">Related Past Year Questions</h3>`,
        related: `<h3 style="margin:0;color:#f59e0b;">Related Questions</h3>`,
        chapter: `<h3 style="margin:0;color:#60a5fa;">Questions From This Chapter</h3>`,
      };
      titleRow.innerHTML = titleByType[matchType] || titleByType.exact;
      header.appendChild(titleRow);
      if (matchType === 'related') {
        const subtitle = document.createElement('div');
        subtitle.style.cssText = 'font-size:12px;color:#888;';
        subtitle.textContent = `No exact match for this doubt - here are related ${subjectName(dominantSubject) || dominantSubject} questions instead.`;
        header.appendChild(subtitle);
      } else if (matchType === 'chapter') {
        const subtitle = document.createElement('div');
        subtitle.style.cssText = 'font-size:12px;color:#888;';
        subtitle.textContent = `No closely related PYQs found for this doubt - here are other questions from the same chapter instead.`;
        header.appendChild(subtitle);
      }

      const closeBtn2 = document.createElement('button');
      closeBtn2.textContent = '✕';
      closeBtn2.setAttribute('aria-label', t('chat', 'pyqModalClose'));
      closeBtn2.setAttribute('data-i18n-aria-label', 'chat.pyqModalClose');
      closeBtn2.setAttribute('title', t('chat', 'pyqModalClose'));
      closeBtn2.setAttribute('data-i18n-title', 'chat.pyqModalClose');
      closeBtn2.className = 'pyq-modal-close';
      closeBtn2.style.cssText = 'background:none;border:none;color:#888;font-size:20px;cursor:pointer;';
      closeBtn2.onclick = () => modal.remove();
      titleRow.appendChild(closeBtn2);
      box.appendChild(header);

      // Everything below the header (subject tabs + question cards) scrolls inside this wrapper
      // instead of box itself -- box is now just flex chrome around header (fixed) + this (the
      // only part that scrolls), so the X button in header stays visible and clickable at any
      // scroll position instead of scrolling away with the questions underneath it. flex:1 +
      // min-height:0 is what actually lets a flex child scroll at all rather than growing to fit
      // its content and pushing box past max-height.
      const scrollArea = document.createElement('div');
      scrollArea.className = 'pyq-modal-scroll';
      scrollArea.style.cssText = 'overflow-y:auto;overflow-x:hidden;flex:1;min-height:0;padding:0 24px 24px 24px;';
      box.appendChild(scrollArea);

      // Subject tabs
      const tabsDiv = document.createElement('div');
      tabsDiv.style.cssText = 'display:flex;gap:8px;margin-bottom:16px;';
      const subjects = ['Biology', 'Physics', 'Chemistry'];
      // One shared blue accent for all subjects -- the modal previously colored each subject
      // tab/card differently (green/blue/orange), which clashed with the site's single-accent
      // design elsewhere.
      const PYQ_ACCENT = '#4f8ef7';

      function renderPYQQuestions(subject) {
        activeSubject = subject;
        // Update tab styles
        const isLight = getTheme() === 'light';
        tabsDiv.querySelectorAll('button').forEach(btn => {
          const isActive = btn.dataset.subject === subject;
          btn.style.background = isActive ? PYQ_ACCENT + '20' : 'transparent';
          btn.style.borderColor = isActive ? PYQ_ACCENT : (isLight ? '#d5d5dd' : '#2a2a2a');
          btn.style.color = isActive ? PYQ_ACCENT : (isLight ? '#55555f' : '#666');
        });
        // Clear and render questions
        questionsDiv.innerHTML = '';
        const filtered = questions.filter(q => q.subject === subject);
        if (filtered.length === 0) {
          questionsDiv.innerHTML = '<p class="muted-text" style="text-align:center;padding:24px;">No ' + subject + ' questions found.</p>';
          return;
        }
        filtered.forEach(function(q) {
          const card = document.createElement('div');
          card.className = 'pyq-q-card';
          card.style.cssText = 'background:#2a2a3e;border-radius:8px;padding:16px;margin-bottom:12px;border-left:3px solid ' + PYQ_ACCENT + ';overflow:hidden;';
          const meta = document.createElement('div');
          meta.style.cssText = 'color:' + PYQ_ACCENT + ';font-size:12px;margin-bottom:8px;display:flex;align-items:center;';
          meta.innerHTML = `<span>${escapeHtml('NEET ' + localizeNum(q.year || '') + ' • ' + (subjectName(q.subject) || ''))}</span>${q.id ? metaActionsHtml(q.difficulty, q.id) : ''}`;
          const question = document.createElement('div');
          question.className = 'pyq-q-text';
          question.style.cssText = 'line-height:1.6;margin-bottom:12px;color:#e2e8f0;font-size:14px;';
          const matchListHtml = renderMatchListHtml_ML(q.question, escapeHtml);
          const matchPairHtml = matchListHtml === null ? renderMatchPairsHtml_MLP(q.question, escapeHtml) : null;
          const arHtml = (matchListHtml === null && matchPairHtml === null) ? renderAssertionReasonHtml_AR(q.question, escapeHtml) : null;
          const seqHtml = (matchListHtml === null && matchPairHtml === null && arHtml === null) ? renderSequenceListHtml_SEQ(q.question, escapeHtml) : null;
          if (matchListHtml !== null) question.innerHTML = matchListHtml;
          else if (matchPairHtml !== null) question.innerHTML = matchPairHtml;
          else if (arHtml !== null) question.innerHTML = arHtml;
          else if (seqHtml !== null) question.innerHTML = seqHtml;
          else question.textContent = q.question;
          const optionsDiv = document.createElement('div');
          optionsDiv.style.cssText = 'margin-bottom:12px;';
          // Some questions have diagram-only options (no text at all) -- checking only
          // option_a's text to decide whether to show ANY options hid every option (and its
          // diagram) whenever option_a specifically had no text, even if b/c/d did.
          if (['a','b','c','d'].some(opt => q['option_' + opt] || q['option_' + opt + '_diagram_url'])) {
            // correct_answer comes through as either a letter ("b") or a 1-based number
            // string ("2") depending on where the row originated -- normalize once up front.
            const numToLetter = { '1': 'a', '2': 'b', '3': 'c', '4': 'd' };
            const raw = (q.correct_answer || '').toLowerCase().trim();
            const correctOpt = ['a','b','c','d'].includes(raw) ? raw : (numToLetter[raw] || null);
            const optionEls = {};
            ['a','b','c','d'].forEach(function(opt) {
              if (q['option_' + opt] || q['option_' + opt + '_diagram_url']) {
                const optEl = document.createElement('div');
                optEl.className = 'pyq-opt';
                const optImg = q['option_' + opt + '_diagram_url'] ? `<img class="q-opt-img" src="${escapeHtml(q['option_' + opt + '_diagram_url'])}" alt="${escapeHtml(t('common','optionDiagramAlt').replace('{letter}', opt.toUpperCase()))}" style="max-width:100%;height:auto;border-radius:6px;margin-top:6px;border:1px solid #3a3a5e;display:block;">` : '';
                optEl.innerHTML = escapeHtml(opt.toUpperCase() + ') ' + (q['option_' + opt] || '')) + optImg;
                optionEls[opt] = optEl;
                optionsDiv.appendChild(optEl);
              }
            });
            // Don't reveal the answer up front -- let the student pick first, then show
            // green/red, same as pyqbank.html's selectPyqOption(). A named function (not an
            // inline closure per option) so a genuine solve failure can safely re-attach the
            // exact same handler to every option and let the student retry.
            function onPyqOptionClick(opt) {
              return async function() {
                let resolvedOpt = correctOpt;
                if (!resolvedOpt) {
                  // First-ever click on this question: nothing cached yet, resolve it now.
                  ['a','b','c','d'].forEach(function(o) { const el = optionEls[o]; if (el) el.onclick = null; });
                  const checkingNote = document.createElement('span');
                  checkingNote.style.cssText = 'font-size:11px;color:#888;margin-left:8px;font-style:italic;';
                  checkingNote.textContent = t('pyqbank', 'checkingAnswer');
                  optionEls[opt].appendChild(checkingNote);
                  resolvedOpt = await ensureCorrectAnswer(q);
                  checkingNote.remove();
                }
                const hasVerifiedAnswer = !!resolvedOpt;
                ['a','b','c','d'].forEach(function(o) {
                  const el = optionEls[o];
                  if (!el) return;
                  if (hasVerifiedAnswer && o === resolvedOpt) { el.onclick = null; el.classList.add('pyq-opt-correct'); }
                  else if (hasVerifiedAnswer && o === opt) { el.onclick = null; el.classList.add('pyq-opt-wrong'); }
                  else if (hasVerifiedAnswer) { el.onclick = null; el.classList.add('pyq-opt-disabled'); }
                });
                if (!hasVerifiedAnswer) {
                  // Genuine solve failure (network hiccup, DeepSeek error) -- rare, but don't
                  // show a false red for it. Re-attach the same handlers so the student can retry.
                  ['a','b','c','d'].forEach(function(o) {
                    const el = optionEls[o];
                    if (el) el.onclick = onPyqOptionClick(o);
                  });
                }
              };
            }
            ['a','b','c','d'].forEach(function(opt) {
              if (optionEls[opt]) optionEls[opt].onclick = onPyqOptionClick(opt);
            });
          }
          const solBtn = document.createElement('button');
          solBtn.className = 'sol-btn btn-tint-blue';
          solBtn.textContent = 'Show Solution';
          const saveBtn = document.createElement('button');
          saveBtn.className = 'pyq-save-btn btn-tint-blue';
          saveBtn.textContent = 'Save';
          saveBtn.onclick = async function() {
            const { data: { session } } = await client.auth.getSession();
            if (!session) { alert('Please log in to save questions.'); return; }
            saveBtn.disabled = true;
            const { error: saveError } = await client.from('saved_questions').insert({
              user_id: session.user.id,
              question_id: q.id,
              question: q.question,
              option_a: q.option_a,
              option_b: q.option_b,
              option_c: q.option_c,
              option_d: q.option_d,
              diagram_url: q.diagram_url,
              option_a_diagram_url: q.option_a_diagram_url,
              option_b_diagram_url: q.option_b_diagram_url,
              option_c_diagram_url: q.option_c_diagram_url,
              option_d_diagram_url: q.option_d_diagram_url,
              correct_answer: q.correct_answer,
              subject: q.subject,
              chapter: q.chapter,
              year: q.year,
              source: 'PYQ Modal'
            });
            if (saveError) {
              saveBtn.textContent = 'Failed, retry';
              saveBtn.style.borderColor = '#ef4444';
              saveBtn.style.color = '#ef4444';
              saveBtn.disabled = false;
              return;
            }
            invalidateContextCache(session.access_token);
            saveBtn.textContent = 'Saved';
            saveBtn.style.borderColor = '#4ade80';
            saveBtn.style.color = '#4ade80';
            saveBtn.disabled = true;
          };
          const solDiv = document.createElement('div');
          solDiv.className = 'pyq-sol-box';
          solDiv.style.cssText = 'display:none;margin-top:12px;padding:12px;background:#1a1a2e;border-radius:6px;border:1px solid #3a3a5e;color:#c4c4c4;line-height:1.7;font-size:13px;overflow-x:auto;word-wrap:break-word;';
          let solved = false;
          let visible = false;
          solBtn.onclick = async function() {
            if (!solved) {
              solBtn.textContent = 'Generating solution...';
              solBtn.disabled = true;
              solDiv.style.display = 'block';
              const THINKING_PHRASE_KEYS = ['thinkingPhrase1', 'thinkingPhrase2', 'thinkingPhrase3', 'thinkingPhrase4', 'thinkingPhrase5'];
              solDiv.innerHTML = '<div class="thinking-indicator"><span class="thinking-orb"></span><span class="thinking-text"></span></div>';
              const thinkingTextEl = solDiv.querySelector('.thinking-text');
              let thinkingPhraseIdx = 0;
              thinkingTextEl.textContent = t('chat', THINKING_PHRASE_KEYS[0]);
              const thinkingInterval = setInterval(() => {
                thinkingPhraseIdx = (thinkingPhraseIdx + 1) % THINKING_PHRASE_KEYS.length;
                thinkingTextEl.textContent = t('chat', THINKING_PHRASE_KEYS[thinkingPhraseIdx]);
              }, 2000);
              try {
                // Resolve+cache through the same shared path the option click uses, so /solve is
                // always given the real answer instead of silently guessing at a blank one --
                // and so clicking Show Solution first (without picking an option first) still
                // gets correct_answer properly cached for next time.
                const resolvedAnswer = await ensureCorrectAnswer(q);
                const { data: { session } } = await client.auth.getSession();
                const res = await fetch(`${API_BASE}/solve`, {
                  method: 'POST',
                  // The server now verifies this Bearer token server-side and uses ONLY the
                  // identity it resolves from it for budget/plan purposes -- the user_id below is
                  // no longer trusted on its own, kept only so a request with no session at all
                  // still has an explicit (and correctly ignored) value rather than undefined.
                  headers: { 'Content-Type': 'application/json', ...(session?.access_token ? { 'Authorization': `Bearer ${session.access_token}` } : {}) },
                  body: JSON.stringify({ pyq_id: q.id, question: q.question, option_a: q.option_a, option_b: q.option_b, option_c: q.option_c, option_d: q.option_d, correct_answer: resolvedAnswer, language: getLang(), user_id: session?.user?.id || '', diagram_url: q.diagram_url || null, option_a_diagram_url: q.option_a_diagram_url || null, option_b_diagram_url: q.option_b_diagram_url || null, option_c_diagram_url: q.option_c_diagram_url || null, option_d_diagram_url: q.option_d_diagram_url || null })
                });
                if (res.status === 402) {
                  clearInterval(thinkingInterval);
                  const guest = !session;
                  // Pro/Max can now both hit a real 402 too (previously only free/guest could) --
                  // "You've used all your free doubts" would be wrong/confusing for someone
                  // already paying, so each gets its own message. Max has no CTA at all (top
                  // tier, nowhere to send an "Upgrade" click); Pro still gets Upgrade-to-Max.
                  const pro = !guest && userPlan === 'pro';
                  const max = !guest && userPlan === 'max';
                  const link = guest ? '/login.html' : '/pricing.html';
                  // Weekly limit shares this same 402 path (see server.py's enforce_daily_budget)
                  // -- distinguished from a daily block only by this detail flag, since
                  // WEEKLY_LIMIT_ENFORCED being off means this branch never actually fires yet.
                  // Its own message already carries the upgrade link as markdown, so no extra
                  // ctaHtml is appended for it.
                  let limitDetail = {};
                  try { limitDetail = (await res.json()).detail || {}; } catch (e) {}
                  if (limitDetail.reset_at_monday_ist) {
                    solDiv.innerHTML = `<div style="color:#ef4444;">${parseWithMath(t('chat', 'weeklyLimitReachedMessage'))}</div>`;
                    solBtn.textContent = 'Show Solution';
                    solBtn.disabled = false;
                    refreshUsageBanner();
                    return;
                  }
                  const msgKey = guest ? 'guestLimitReachedMessage' : (pro ? 'proLimitReachedMessage' : (max ? 'maxLimitReachedMessage' : 'limitReachedMessage'));
                  const ctaKey = guest ? 'login' : (pro ? 'upgradeToMax' : 'upgradeToPro');
                  const ctaHtml = max ? '' : ` <a href="${link}">${t('chat', ctaKey)}</a>`;
                  solDiv.innerHTML = `<span style="color:#ef4444;">${t('chat', msgKey)}${ctaHtml}</span>`;
                  solBtn.textContent = 'Show Solution';
                  solBtn.disabled = false;
                  refreshUsageBanner();
                  return;
                }
                if (!res.ok) throw new Error('solve failed');
                if (res.headers.get('X-Cache') === 'HIT') {
                  await new Promise(r => setTimeout(r, 1000));
                }
                clearInterval(thinkingInterval);
                solDiv.innerHTML = '';
                const reader = res.body.getReader();
                const decoder = new TextDecoder();
                let fullText = '';
                let lastRenderTime = 0;
                const RENDER_THROTTLE_MS = 100;
                while (true) {
                  const { done, value } = await reader.read();
                  if (done) break;
                  const chunk = decoder.decode(value);
                  for (let ci = 0; ci < chunk.length; ci++) {
                    fullText += chunk[ci];
                    const now = Date.now();
                    if (now - lastRenderTime >= RENDER_THROTTLE_MS) {
                      renderStreamingText(solDiv, stripStreamErrorMarker(fullText).text);
                      lastRenderTime = now;
                    }
                    // Same fix as streamAIResponse's main loop -- yielding every character
                    // (rather than just occasionally, to let the browser paint between the
                    // already-throttled renders above) cost 8-12+ real seconds per answer.
                    if (ci % 50 === 0) await new Promise(r => setTimeout(r, 1));
                  }
                }
                {
                  const { isError: solveIsError, text: solveErrorText } = stripStreamErrorMarker(fullText);
                  if (solveIsError) {
                    solDiv.innerHTML = `<span style="color:#ef4444;">${parseWithMath(solveErrorText)}</span>`;
                  } else {
                    solDiv.innerHTML = parseWithMath(fullText);
                  }
                }
                solved = true;
                visible = true;
                solBtn.textContent = 'Hide Solution';
                solBtn.disabled = false;
              } catch(e) {
                clearInterval(thinkingInterval);
                solDiv.innerHTML = '<span style="color:#ef4444;">Failed to generate solution. Try again.</span>';
                solBtn.textContent = 'Show Solution';
                solBtn.disabled = false;
              }
            } else {
              visible = !visible;
              solDiv.style.display = visible ? 'block' : 'none';
              solBtn.textContent = visible ? 'Hide Solution' : 'Show Solution';
            }
          };
          card.appendChild(meta);
          card.appendChild(question);
          // Question-level diagram (as opposed to a per-option one, already handled inline
          // above via q['option_'+opt+'_diagram_url']) -- reuses buildDiagramImage/
          // showDiagramModal, the same lightbox the diagram-matching feature already built,
          // rather than a second bespoke <img> pattern. Those two functions expect a
          // {image_url, name, description} shape (the diagrams table's own columns), so this
          // adapts pyq's diagram_url into that shape rather than changing either function.
          if (q.diagram_url) {
            const diagramWrap = document.createElement('div');
            diagramWrap.style.cssText = 'margin-bottom:12px;';
            // name stays the original literal (shown as the modal's own visible title via
            // diagramDisplayName -- untouched, out of scope here) -- altText is the separate,
            // i18n'd field buildDiagramImage's img.alt actually reads, so this question's
            // diagram gets an accessible name in the student's current language without
            // changing what that modal title shows on screen.
            const diagramAdapter = { image_url: q.diagram_url, name: 'Diagram for this question', altText: t('common', 'stemDiagramAlt'), description: null };
            diagramWrap.appendChild(buildDiagramImage(diagramAdapter, { maxHeight: '260px', onClick: () => showDiagramModal(diagramAdapter) }));
            card.appendChild(diagramWrap);
          }
          card.appendChild(optionsDiv);
          card.appendChild(solBtn);
          card.appendChild(saveBtn);
          card.appendChild(solDiv);
          questionsDiv.appendChild(card);
        });
      }

      subjects.forEach(subject => {
        const tab = document.createElement('button');
        tab.textContent = subjectName(subject);
        tab.dataset.subject = subject;
        tab.className = 'pyq-subject-tab';
        tab.style.cssText = 'padding:6px 16px;border-radius:8px;border:1px solid ' + (getTheme() === 'light' ? '#d5d5dd' : '#2a2a2a') + ';background:transparent;color:' + (getTheme() === 'light' ? '#55555f' : '#666') + ';cursor:pointer;font-size:12px;font-family:Inter,sans-serif;transition:all 0.2s;';
        tab.onclick = () => renderPYQQuestions(subject);
        tabsDiv.appendChild(tab);
      });
      scrollArea.appendChild(tabsDiv);

      const questionsDiv = document.createElement('div');
      scrollArea.appendChild(questionsDiv);

      

     // Render dominant subject first
      renderPYQQuestions(dominantSubject);

      modal.appendChild(box);
      modal.onclick = function(e) { if (e.target === modal) modal.remove(); }
      document.body.appendChild(modal);

      modal.appendChild(box);
      modal.onclick = function(e) { if (e.target === modal) modal.remove(); };
      document.body.appendChild(modal);
    }

    // Shared by the auto-embedded inline diagram and the click-triggered modal (showDiagramModal)
    // so both diagram surfaces load/fail the same way, matching the "same frame/caption look"
    // they already share. Returns a container holding a shimmer skeleton (reserves roughly the
    // right space via aspect-ratio, see .diagram-skeleton, with the same spinner+fade-text pair
    // the "thinking" indicator uses so a diagram load reads as the same kind of wait as
    // everything else) that's swapped for the real <img>, faded and scaled in, once it finishes
    // loading -- or a small graceful message in place of a broken-image icon if the load fails.
    // `src` is only set once onload/onerror are already wired, so a cache-instant load can't
    // fire before its own handler exists.
    //
    // MIN_SKELETON_MS: a real Supabase CDN image load is often well under 100-200ms, which reads
    // as "just popped in" to a human even though the skeleton genuinely did render first --
    // confirmed by testing this over an artificially slow connection (skeleton clearly visible)
    // vs. a normal one (not perceptible) side by side. This isn't padding for its own sake --
    // without it, the loading state exists in code but not in the experience anyone actually has
    // on a fast connection, which is most of the time.
    const MIN_SKELETON_MS = 450;

    function buildDiagramImage(diagram, { maxHeight, onClick }) {
      const container = document.createElement('div');
      // No explicit width: left to shrink-to-fit its one visible child (skeleton, then the
      // loaded img, or the fallback message) so it doesn't fight the inline card's own
      // width:fit-content sizing -- centering comes from the flex parents around it
      // (wrap/imgFrame) rather than from this container's own width.
      container.style.cssText = 'display:flex;align-items:center;justify-content:center;';

      const skeleton = document.createElement('div');
      skeleton.className = 'diagram-skeleton';
      const orb = document.createElement('div');
      orb.className = 'thinking-orb';
      skeleton.appendChild(orb);
      const label = document.createElement('span');
      label.className = 'diagram-skeleton-label';
      label.textContent = 'Loading diagram…';
      skeleton.appendChild(label);
      container.appendChild(skeleton);

      const img = document.createElement('img');
      // altText (when given) is a separate, i18n'd accessibility label distinct from
      // diagramDisplayName -- the visible modal title (showDiagramModal) and this alt used to
      // be the exact same value; a PYQ-card diagram has no real per-row name/name_hi of its own
      // to vary by language the way a diagrams-table row does, so its alt is given its own
      // translated text here instead, leaving the (unrelated, out of scope) visible title alone.
      img.alt = diagram.altText || diagramDisplayName(diagram);
      img.style.cssText = `max-width:100%;max-height:${maxHeight};display:none;border-radius:6px;opacity:0;transform:scale(0.98);transition:opacity 0.35s ease,transform 0.35s ease;${onClick ? 'cursor:pointer;' : ''}`;
      if (onClick) img.onclick = onClick;

      const skeletonShownAt = Date.now();
      function afterMinSkeletonTime(fn) {
        const remaining = MIN_SKELETON_MS - (Date.now() - skeletonShownAt);
        if (remaining > 0) setTimeout(fn, remaining); else fn();
      }

      img.onload = () => afterMinSkeletonTime(() => {
        skeleton.remove();
        img.style.display = 'block';
        // Force layout before flipping to the target styles, or the display:none -> block change
        // and the opacity/transform change would land in the same tick and skip the transition
        // entirely instead of animating it.
        void img.offsetWidth;
        img.style.opacity = '1';
        img.style.transform = 'scale(1)';
      });
      img.onerror = () => afterMinSkeletonTime(() => {
        skeleton.remove();
        const fallback = document.createElement('div');
        // Same fit-content-ancestor caveat as .diagram-skeleton above -- width relative to the
        // viewport, not the percentage of an ambiguous fit-content parent.
        fallback.style.cssText = 'width:min(240px, calc(100vw - 140px));padding:28px 12px;text-align:center;color:#888;font-size:13px;';
        fallback.textContent = 'Diagram could not be loaded';
        container.appendChild(fallback);
      });
      img.src = diagram.image_url;
      container.appendChild(img);
      return container;
    }

    // Omitted entirely (returns null) for an unrated diagram -- never rendered as an empty/all-
    // unfilled row, per spec. Shared by showDiagramModal and renderInlineDiagram below.
    function buildDiagramStars(rating) {
      if (!rating) return null;
      const row = document.createElement('div');
      row.className = 'diagram-stars';
      for (let i = 1; i <= 5; i++) {
        const s = document.createElement('span');
        s.className = i <= rating ? 'star-filled' : 'star-empty';
        s.textContent = i <= rating ? '★' : '☆';
        row.appendChild(s);
      }
      return row;
    }

    // No lightbox/expanded-image pattern existed anywhere in this file before -- built fresh,
    // structurally following showPYQModal's own construction pattern (createElement + inline
    // cssText) so it fits the existing visual style rather than introducing a new one.
    // Escape-to-close (keyboard-shortcuts audit/rollout, 2026-09-20) -- this modal had no keyboard
    // dismissal at all before, unlike its sibling showImageLightbox above (_imageLightboxEscHandler),
    // which this mirrors: the listener is only attached while the modal is actually open and
    // removed the instant it closes via any path, so it can never fire against a stale/removed
    // element or leak once the modal is gone.
    function _diagramModalEscHandler(e) {
      if (e.key === 'Escape') closeDiagramModal();
    }
    function closeDiagramModal() {
      const modal = document.getElementById('diagram-modal');
      if (modal) modal.remove();
      document.removeEventListener('keydown', _diagramModalEscHandler);
    }

    function showDiagramModal(diagram) {
      const existing = document.getElementById('diagram-modal');
      if (existing) existing.remove();

      const modal = document.createElement('div');
      modal.id = 'diagram-modal';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.75);z-index:1000;display:flex;align-items:center;justify-content:center;';
      modal.onclick = function(e) { if (e.target === modal) closeDiagramModal(); };

      const box = document.createElement('div');
      box.className = 'diagram-modal-box';
      // Sized to the content, not the viewport -- a tall/narrow diagram used to sit inside a
      // box stretched toward max-width:90vw (set by the header row), leaving a big dead-space
      // gap beside it. Capping width and centering everything keeps the box hugging whatever
      // the actual image's aspect ratio is.
      box.style.cssText = 'background:#1e1e2e;border-radius:12px;padding:20px;width:min(92vw,560px);max-height:85vh;overflow:auto;display:flex;flex-direction:column;align-items:center;';

      const header = document.createElement('div');
      header.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px;width:100%;';
      const title = document.createElement('h3');
      title.className = 'diagram-modal-title';
      title.style.cssText = 'margin:0;color:#4f8ef7;font-size:15px;';
      title.textContent = diagramDisplayName(diagram);
      header.appendChild(title);

      // Right-side group (report + close) kept together via its own flex container, not just
      // appended straight into header's justify-content:space-between -- a 3rd direct child
      // there would get spaced out into the middle instead of sitting next to the close button.
      // Only shown when diagram.diagram_id is present -- a PYQ-modal diagram (renderPYQQuestions'
      // adapter object) has no standalone diagrams-table id and is already covered by that
      // question's own report button instead.
      const rightGroup = document.createElement('div');
      rightGroup.style.cssText = 'display:flex;align-items:center;gap:10px;flex-shrink:0;';
      if (diagram.diagram_id) {
        rightGroup.innerHTML = diagramReportFlagBtnHtml(diagram.diagram_id, 'chat');
      }
      const closeBtn = document.createElement('button');
      closeBtn.className = 'diagram-modal-close';
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', t('chat', 'diagramModalClose'));
      closeBtn.setAttribute('data-i18n-aria-label', 'chat.diagramModalClose');
      closeBtn.setAttribute('title', t('chat', 'diagramModalClose'));
      closeBtn.setAttribute('data-i18n-title', 'chat.diagramModalClose');
      closeBtn.style.cssText = 'background:none;border:none;color:#888;font-size:20px;cursor:pointer;flex-shrink:0;';
      closeBtn.onclick = closeDiagramModal;
      rightGroup.appendChild(closeBtn);
      header.appendChild(rightGroup);
      box.appendChild(header);

      const stars = buildDiagramStars(diagram.importance_rating);
      if (stars) box.appendChild(stars);

      const imgFrame = document.createElement('div');
      imgFrame.className = 'diagram-modal-imgframe';
      imgFrame.style.cssText = 'background:#141420;border-radius:10px;padding:12px;display:flex;align-items:center;justify-content:center;width:100%;';
      imgFrame.appendChild(buildDiagramImage(diagram, { maxHeight: '65vh' }));
      box.appendChild(imgFrame);

      const modalDesc = diagramDisplayDescription(diagram);
      if (modalDesc) {
        const caption = document.createElement('p');
        caption.className = 'diagram-modal-caption';
        caption.style.cssText = 'margin:14px 0 0;color:#c4c4c4;font-size:13px;line-height:1.6;text-align:center;width:100%;';
        caption.textContent = modalDesc;
        box.appendChild(caption);
      }

      modal.appendChild(box);
      document.body.appendChild(modal);
      document.addEventListener('keydown', _diagramModalEscHandler);
    }

    // Full-size overlay -- today only reached by tapping/clicking an NCERT figure (a student's
    // own submitted image attachment now opens the pdf side panel instead, see openImagePanel).
    // Deliberately minimal -- the image, an optional caption underneath (passed in, never read
    // off the DOM -- see renderNcertFigureHtml's own comment on why that's the safe way to carry
    // a caption through an inline onclick), and a close button -- with all three standard close
    // paths (button tap, Escape, backdrop tap/click) working identically on touch and mouse,
    // since every one of them is a plain 'click'/'keydown' listener, nothing hover-dependent.
    // Escape only closes while this specific lightbox is open: the listener is added on open and
    // removed on close rather than left as a permanent global handler.
    function _imageLightboxEscHandler(e) {
      if (e.key === 'Escape') closeImageLightbox();
    }

    function closeImageLightbox() {
      const existing = document.getElementById('image-lightbox');
      if (existing) existing.remove();
      document.removeEventListener('keydown', _imageLightboxEscHandler);
    }

    function showImageLightbox(src, caption) {
      closeImageLightbox();

      const modal = document.createElement('div');
      modal.id = 'image-lightbox';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.85);z-index:1100;display:flex;flex-direction:column;gap:12px;align-items:center;justify-content:center;cursor:zoom-out;padding:16px;box-sizing:border-box;';
      modal.onclick = function(e) { if (e.target === modal) closeImageLightbox(); };

      const img = document.createElement('img');
      img.src = src;
      img.style.cssText = `max-width:90vw;max-height:${caption ? '78vh' : '88vh'};border-radius:10px;box-shadow:0 8px 40px rgba(0,0,0,0.5);cursor:default;`;
      img.onclick = function(e) { e.stopPropagation(); };
      modal.appendChild(img);

      if (caption) {
        const captionEl = document.createElement('div');
        captionEl.textContent = caption;
        captionEl.style.cssText = 'color:#ccc;font-size:13px;text-align:center;max-width:90vw;cursor:default;';
        captionEl.onclick = function(e) { e.stopPropagation(); };
        modal.appendChild(captionEl);
      }

      const closeBtn = document.createElement('button');
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', t('chat', 'imageLightboxClose'));
      closeBtn.setAttribute('data-i18n-aria-label', 'chat.imageLightboxClose');
      closeBtn.style.cssText = 'position:fixed;top:20px;right:24px;background:rgba(30,30,46,0.85);border:none;color:#fff;font-size:20px;width:40px;height:40px;border-radius:50%;cursor:pointer;display:flex;align-items:center;justify-content:center;z-index:1101;';
      closeBtn.onclick = closeImageLightbox;

      // Full-size NCERT figure/diagram -- its alt mirrors the visible caption when there is one
      // (same text, so nothing new for the student to read), or a generic fallback otherwise.
      img.alt = caption || t('common', 'ncertFigureAlt');
      modal.appendChild(closeBtn);

      document.body.appendChild(modal);
      document.addEventListener('keydown', _imageLightboxEscHandler);
    }

    // Claude-style document side panel -- opened by clicking a sent/own PDF card (never in
    // SHARE_MODE, see addMessageRow's onClick gate) or a composer card (the local file, before
    // upload). Replaces an old iframe-based modal that rendered nothing in production: it put the
    // signed Supabase storage URL straight into an <iframe src>, but vercel.json's CSP declares
    // no frame-src/child-src, so framed content fell back to default-src 'self' and silently
    // blocked a cross-origin PDF (a console CSP violation, not a lost click handler -- the card's
    // onclick/the old showPdfViewer call always fired). This panel never frames anything: pages
    // are fetched through pdf.js (vendored, same loadPdfJsLib/dataUrlToBytes helpers as the
    // composer's own thumbnail extraction) and drawn on <canvas>, which only needs connect-src
    // (already allows the storage host) and a same-origin worker (already allowed) -- no CSP
    // change required.
    const PDF_PANEL_ZOOM_STEPS = [50, 75, 100, 125, 150, 200];
    const PDF_PANEL_LOCAL_TAB_KEY = 'local-pdf';
    const IMAGE_MIME_EXT = { 'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp', 'image/gif': 'gif' };

    let pdfPanelEl = null, pdfPanelTabsEl = null, pdfPanelContentEl = null, pdfPanelLabelEl = null;
    let pdfPanelZoomSelectEl = null, pdfPanelExpandBtnEl = null, pdfPanelCloseBtnEl = null;
    // key: a chat-upload ref/URL for a PDF, PDF_PANEL_LOCAL_TAB_KEY for the composer's own
    // not-yet-sent PDF, or 'img:' + ref for an image tab (see openImagePanel) -- prefixed so an
    // image and a PDF that happen to share the exact same underlying ref never collide.
    const pdfPanelTabs = new Map();
    let pdfPanelOrder = [];
    let pdfPanelActiveKey = null;
    let pdfPanelExpanded = false;
    let pdfPanelOpenerEl = null; // whatever had focus before open, so close can return it

    function _pdfPanelEscHandler(e) {
      if (e.key === 'Escape') closePdfPanel();
    }

    function pdfPanelDisplayName(tab) {
      const fallback = tab.kind === 'image' ? t('chat', 'imageAttachment') : t('chat', 'pdfAttachment');
      return truncateMiddle((tab.name || fallback).replace(/\.pdf$/i, ''), 28);
    }

    function buildPdfPanelEl() {
      const panel = document.createElement('div');
      panel.className = 'pdf-side-panel';
      panel.setAttribute('role', 'complementary');
      panel.setAttribute('aria-label', t('chat', 'filesPanelBtn'));

      const tabs = document.createElement('div');
      tabs.className = 'pdf-panel-tabs';
      tabs.setAttribute('role', 'tablist');
      const spacer = document.createElement('div');
      spacer.className = 'pdf-panel-tabs-spacer';
      const expandBtn = document.createElement('button');
      expandBtn.type = 'button';
      expandBtn.className = 'action-btn pdf-panel-expand-btn';
      expandBtn.title = t('chat', 'pdfPanelExpand');
      expandBtn.setAttribute('aria-label', t('chat', 'pdfPanelExpand'));
      expandBtn.setAttribute('aria-pressed', 'false');
      expandBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>';
      expandBtn.onclick = togglePdfPanelExpand;
      const closeBtn = document.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'action-btn';
      closeBtn.title = t('chat', 'pdfPanelClose');
      closeBtn.setAttribute('aria-label', t('chat', 'pdfPanelClose'));
      closeBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
      closeBtn.onclick = closePdfPanel;
      tabs.appendChild(spacer);
      tabs.appendChild(expandBtn);
      tabs.appendChild(closeBtn);
      pdfPanelCloseBtnEl = closeBtn;

      const toolbar = document.createElement('div');
      toolbar.className = 'pdf-panel-toolbar';
      const label = document.createElement('span');
      label.className = 'pdf-panel-label';
      label.textContent = t('chat', 'pdfAttachment');
      pdfPanelLabelEl = label;
      const right = document.createElement('div');
      right.className = 'pdf-panel-toolbar-right';
      const zoomSel = document.createElement('select');
      zoomSel.className = 'pdf-panel-zoom';
      zoomSel.setAttribute('aria-label', t('chat', 'pdfPanelZoomLabel'));
      const fitOpt = document.createElement('option');
      fitOpt.value = 'fit';
      fitOpt.textContent = t('chat', 'pdfPanelFitWidth');
      zoomSel.appendChild(fitOpt);
      PDF_PANEL_ZOOM_STEPS.forEach(function(p) {
        const o = document.createElement('option');
        o.value = String(p);
        o.textContent = p + '%';
        zoomSel.appendChild(o);
      });
      zoomSel.onchange = function() {
        if (zoomSel.value === 'fit') setPdfPanelZoom('fit', null);
        else setPdfPanelZoom('percent', parseInt(zoomSel.value, 10));
      };
      const downloadBtn = document.createElement('button');
      downloadBtn.type = 'button';
      downloadBtn.className = 'action-btn';
      downloadBtn.title = t('chat', 'pdfPanelDownload');
      downloadBtn.setAttribute('aria-label', t('chat', 'pdfPanelDownload'));
      downloadBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
      downloadBtn.onclick = downloadActivePdfPanelTab;
      right.appendChild(zoomSel);
      right.appendChild(downloadBtn);
      toolbar.appendChild(label);
      toolbar.appendChild(right);

      const content = document.createElement('div');
      content.className = 'pdf-panel-content';

      panel.appendChild(tabs);
      panel.appendChild(toolbar);
      panel.appendChild(content);
      document.body.appendChild(panel);

      pdfPanelEl = panel;
      pdfPanelTabsEl = tabs;
      pdfPanelContentEl = content;
      pdfPanelZoomSelectEl = zoomSel;
      pdfPanelExpandBtnEl = expandBtn;
    }

    function renderPdfPanelTabs() {
      Array.from(pdfPanelTabsEl.querySelectorAll('.pdf-panel-tab')).forEach(function(el) { el.remove(); });
      const spacer = pdfPanelTabsEl.querySelector('.pdf-panel-tabs-spacer');
      pdfPanelOrder.forEach(function(key) {
        const tab = pdfPanelTabs.get(key);
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'pdf-panel-tab' + (key === pdfPanelActiveKey ? ' active' : '');
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', key === pdfPanelActiveKey ? 'true' : 'false');
        btn.title = tab.name || t('chat', tab.kind === 'image' ? 'imageAttachment' : 'pdfAttachment');
        btn.innerHTML = tab.kind === 'image' ? CHAT_IMAGE_ICON_SVG : CHAT_PDF_ICON_SVG;
        const nameSpan = document.createElement('span');
        nameSpan.className = 'pdf-panel-tab-name';
        nameSpan.textContent = pdfPanelDisplayName(tab);
        btn.appendChild(nameSpan);
        const closeTabBtn = document.createElement('button');
        closeTabBtn.type = 'button';
        closeTabBtn.className = 'pdf-panel-tab-close';
        closeTabBtn.textContent = '✕';
        closeTabBtn.setAttribute('aria-label', t('chat', 'pdfPanelCloseTab'));
        closeTabBtn.onclick = function(e) { e.stopPropagation(); closePdfPanelTab(key); };
        btn.appendChild(closeTabBtn);
        btn.onclick = function() { activatePdfPanelTab(key); };
        pdfPanelTabsEl.insertBefore(btn, spacer);
      });
    }

    function syncFilesHeaderBtnActiveState() {
      const btn = document.getElementById('headerFilesBtn');
      if (!btn) return;
      const open = !!(pdfPanelEl && pdfPanelEl.classList.contains('open'));
      btn.classList.toggle('active', open);
      btn.setAttribute('aria-pressed', open ? 'true' : 'false');
    }

    // Scans the whole open chat (not just whatever tabs happen to be open already) for every
    // PDF/image attachment, oldest first, so the header Files button -- and any card click that
    // opens the panel from closed -- can populate a complete, newest-first tab bar per the task
    // spec ("Panel shows all files of this chat as tabs ... newest first"), not just a lazily
    // grown list of whatever's been clicked individually so far.
    function collectChatFileAttachments() {
      const out = [];
      currentConversation.forEach(function(msg) {
        if (!msg) return;
        if (msg.pdf) out.push({ ref: msg.pdf, name: msg.pdfName, kind: 'pdf', thumbRef: msg.pdfThumb });
        if (msg.images && msg.images.length) {
          msg.images.forEach(function(ref) { out.push({ ref: ref, name: null, kind: 'image' }); });
        }
      });
      return out; // chronological, oldest first
    }

    function ensureAllChatFileTabs() {
      const items = collectChatFileAttachments();
      // Newest first in the tab bar -- iterate the chronological list in reverse so each new tab
      // is pushed in that order; a tab that already exists (from an earlier individual card
      // click) is left exactly where it already is instead of being duplicated or reordered.
      for (let i = items.length - 1; i >= 0; i--) {
        const item = items[i];
        const key = item.kind === 'pdf' ? item.ref : ('img:' + item.ref);
        if (pdfPanelTabs.has(key)) continue;
        const tab = createPdfPanelTab(key, item.kind === 'pdf' ? 'remote' : 'image', item.name, item.ref, item.thumbRef);
        pdfPanelTabs.set(key, tab);
        pdfPanelOrder.push(key);
      }
    }

    function ensurePdfPanelReady() {
      if (!pdfPanelEl) buildPdfPanelEl();
      if (!pdfPanelEl.classList.contains('open')) {
        pdfPanelOpenerEl = document.activeElement;
        ensureAllChatFileTabs();
        pdfPanelEl.classList.add('open');
        syncFilesHeaderBtnActiveState();
        document.addEventListener('keydown', _pdfPanelEscHandler);
        // A keyboard user who just triggered this from a card shouldn't still be tabbing through
        // the chat behind a panel that just covered (mobile) or narrowed (desktop) it.
        setTimeout(function() { if (pdfPanelCloseBtnEl) pdfPanelCloseBtnEl.focus(); }, 0);
      }
    }

    // Opens the panel on the single most recent attachment in the chat (header Files button
    // behavior when the panel is closed); toggles it shut when already open, same as clicking
    // the header button a second time or hitting Escape.
    function toggleFilesHeaderPanel() {
      if (pdfPanelEl && pdfPanelEl.classList.contains('open')) { closePdfPanel(); return; }
      const items = collectChatFileAttachments();
      if (!items.length) return;
      const last = items[items.length - 1];
      if (last.kind === 'pdf') openPdfPanel(last.ref, last.name, { thumbRef: last.thumbRef });
      else openImagePanel(last.ref, last.name);
    }

    function createPdfPanelTab(key, kind, name, source, thumbRef) {
      const contentEl = document.createElement('div');
      contentEl.className = 'pdf-panel-tab-content';
      pdfPanelContentEl.appendChild(contentEl);
      return {
        key: key, kind: kind, name: name, source: source, contentEl: contentEl,
        pdfDoc: null, numPages: 0, pages: [], io: null,
        imageUrl: null, imageEl: null, naturalWidth: 0, naturalHeight: 0,
        zoomMode: 'fit', zoomPercent: 100, lastFitPercent: null,
        loading: false, error: false, pendingPage: null,
        // The same first-page thumbnail already generated for the chat card (chat-upload:// ref,
        // or a local data: URL for the composer's own not-yet-sent PDF -- resolveChatUpload
        // passes the latter straight through) -- shown instantly in place of the generic skeleton
        // while the real document loads. See renderPdfPanelLoadingState/buildPdfPanelPages.
        thumbRef: thumbRef || null, loadingThumbImg: null
      };
    }

    // ref: a chat-upload:// reference (see resolveChatUpload). opts.page: optionally scroll to a
    // given page once loaded -- the hook a future "open at this page" link from an answer needs.
    // opts.thumbRef: see createPdfPanelTab's own comment -- only used the first time this ref
    // gets a tab; an already-open tab keeps whatever thumbRef it was created with.
    function openPdfPanel(ref, name, opts) {
      ensurePdfPanelReady();
      let tab = pdfPanelTabs.get(ref);
      if (!tab) {
        tab = createPdfPanelTab(ref, 'remote', name, ref, opts && opts.thumbRef);
        pdfPanelTabs.set(ref, tab);
        pdfPanelOrder.push(ref);
      }
      if (opts && opts.page) tab.pendingPage = opts.page;
      activatePdfPanelTab(ref);
    }

    function openPdfPanelAtPage(ref, name, pageNumber) {
      openPdfPanel(ref, name, { page: pageNumber });
    }

    // dataUrl: the composer's own selectedPDF (a data: URL, not yet uploaded) -- only one local
    // file can ever be attached at a time, so re-opening replaces whatever this tab held before.
    // thumbRef: selectedPDFThumbLocalUrl, already resolved client-side the moment extraction
    // settled (see addPdfFile) -- no network call needed to show it here.
    function openPdfPanelLocal(dataUrl, name, thumbRef) {
      ensurePdfPanelReady();
      let tab = pdfPanelTabs.get(PDF_PANEL_LOCAL_TAB_KEY);
      if (tab) destroyPdfPanelTabDoc(tab);
      tab = createPdfPanelTab(PDF_PANEL_LOCAL_TAB_KEY, 'local', name, dataUrl, thumbRef);
      pdfPanelTabs.set(PDF_PANEL_LOCAL_TAB_KEY, tab);
      if (pdfPanelOrder.indexOf(PDF_PANEL_LOCAL_TAB_KEY) === -1) pdfPanelOrder.push(PDF_PANEL_LOCAL_TAB_KEY);
      activatePdfPanelTab(PDF_PANEL_LOCAL_TAB_KEY);
    }

    // ref: a chat-upload:// reference or a plain data:/https: URL (resolveChatUpload passes
    // either straight through, see its own comment) -- same duality PDF refs already have, so no
    // separate "local image" tab kind is needed the way openPdfPanelLocal needs one for PDFs.
    function openImagePanel(ref, name) {
      ensurePdfPanelReady();
      const key = 'img:' + ref;
      let tab = pdfPanelTabs.get(key);
      if (!tab) {
        tab = createPdfPanelTab(key, 'image', name, ref);
        pdfPanelTabs.set(key, tab);
        pdfPanelOrder.push(key);
      }
      activatePdfPanelTab(key);
    }

    function activatePdfPanelTab(key) {
      pdfPanelActiveKey = key;
      pdfPanelTabs.forEach(function(tab, k) { tab.contentEl.classList.toggle('active', k === key); });
      renderPdfPanelTabs();
      const tab = pdfPanelTabs.get(key);
      syncPdfPanelZoomUi(tab);
      if (tab.kind === 'image') {
        if (!tab.imageUrl && !tab.loading && !tab.error) loadImagePanelTab(tab, false);
      } else if (!tab.pdfDoc && !tab.loading && !tab.error) {
        loadPdfPanelTabDocument(tab, false);
      } else if (tab.pendingPage) {
        scrollPdfPanelToPage(tab, tab.pendingPage); tab.pendingPage = null;
      }
    }

    function syncPdfPanelZoomUi(tab) {
      pdfPanelLabelEl.textContent = t('chat', tab.kind === 'image' ? 'imageAttachment' : 'pdfAttachment');
      pdfPanelZoomSelectEl.value = tab.zoomMode === 'fit' ? 'fit' : String(tab.zoomPercent);
      const fitOpt = pdfPanelZoomSelectEl.querySelector('option[value="fit"]');
      fitOpt.textContent = (tab.zoomMode === 'fit' && tab.lastFitPercent)
        ? t('chat', 'pdfPanelFitWidth') + ' (' + tab.lastFitPercent + '%)'
        : t('chat', 'pdfPanelFitWidth');
    }

    function renderPdfPanelLoadingState(tab) {
      tab.contentEl.innerHTML = '';
      tab.loadingThumbImg = null;
      if (tab.kind === 'image' || !tab.thumbRef) {
        const sk = document.createElement('div');
        sk.className = 'pdf-panel-skeleton';
        tab.contentEl.appendChild(sk);
        return;
      }
      // The same first-page thumbnail the chat card already shows, instantly, instead of the
      // generic shimmer -- while pdf.js/the signed URL/the fetch itself are all still in flight.
      // Kept on the tab (loadingThumbImg) so buildPdfPanelPages's own page-1 wrapper
      // (addPdfPanelPageThumb) can move this SAME <img> element over rather than creating a new
      // one that would resolve and fetch the identical thumbnail all over again -- it's shown at
      // its exact final size once known, so swapping to the real canvas is never a jump, just the
      // thumbnail fading out once it's actually ready, not before.
      const wrap = document.createElement('div');
      wrap.className = 'pdf-panel-page pdf-panel-page-thumb-wrap';
      const img = document.createElement('img');
      img.className = 'pdf-panel-page-thumb';
      wrap.appendChild(img);
      tab.contentEl.appendChild(wrap);
      tab.loadingThumbImg = img;
      resolveChatUpload(tab.thumbRef).then(function(url) {
        if (url && img.isConnected) img.src = url;
      });
    }

    function renderPdfPanelErrorState(tab) {
      tab.contentEl.innerHTML = '';
      const box = document.createElement('div');
      box.className = 'pdf-panel-error';
      const msg = document.createElement('div');
      msg.textContent = t('chat', tab.kind === 'image' ? 'attachmentUnavailable' : 'pdfOpenFailed');
      box.appendChild(msg);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = t('chat', 'retry');
      btn.onclick = function() {
        tab.error = false;
        if (tab.kind === 'image') loadImagePanelTab(tab, true); else loadPdfPanelTabDocument(tab, true);
      };
      box.appendChild(btn);
      tab.contentEl.appendChild(box);
    }

    // Same "one automatic retry on a fresh signed URL, then surface the error state" rule as
    // loadPdfPanelTabDocument, just for an <img> instead of a pdf.js document -- resolveChatUpload
    // already handles a plain data:/https: URL transparently (see openImagePanel), so this path
    // never needs its own "local, not yet uploaded" branch the way PDFs do.
    async function loadImagePanelTab(tab, force) {
      tab.loading = true; tab.error = false;
      renderPdfPanelLoadingState(tab);
      try {
        const url = await resolveChatUpload(tab.source, force);
        if (!url) throw new Error('no-signed-url');
        tab.imageUrl = url;
        tab.loading = false;
        renderImagePanelContent(tab);
      } catch (e) {
        if (!force) return loadImagePanelTab(tab, true);
        tab.loading = false;
        tab.error = true;
        renderPdfPanelErrorState(tab);
      }
    }

    function renderImagePanelContent(tab) {
      tab.contentEl.innerHTML = '';
      const wrap = document.createElement('div');
      wrap.className = 'pdf-panel-page';
      const img = document.createElement('img');
      img.className = 'pdf-panel-image';
      img.alt = tab.name || t('chat', 'imageAttachment');
      wrap.appendChild(img);
      tab.contentEl.appendChild(wrap);
      tab.imageEl = img;
      img.onload = function() {
        tab.naturalWidth = img.naturalWidth;
        tab.naturalHeight = img.naturalHeight;
        sizeImagePanelTab(tab);
      };
      img.onerror = function() { tab.error = true; renderPdfPanelErrorState(tab); };
      img.src = tab.imageUrl;
    }

    // Mirrors pdfPanelScaleFor/sizePdfPanelPlaceholders -- devicePixelRatio needs no separate
    // handling here the way PDF canvas rendering does, since the browser already rasterizes an
    // <img> at native resolution regardless of its displayed CSS size.
    function sizeImagePanelTab(tab) {
      if (!tab.naturalWidth || !tab.imageEl) return;
      let scale;
      if (tab.zoomMode === 'percent') {
        scale = tab.zoomPercent / 100;
      } else {
        const available = Math.max(200, tab.contentEl.clientWidth - 40);
        scale = available / tab.naturalWidth;
        tab.lastFitPercent = Math.round(scale * 100);
      }
      tab.imageEl.style.width = Math.round(tab.naturalWidth * scale) + 'px';
      tab.imageEl.style.height = Math.round(tab.naturalHeight * scale) + 'px';
      syncPdfPanelZoomUi(tab);
    }

    // force=true re-requests a signed URL (a remote tab's link may have expired) -- tried
    // automatically once on any failure before giving up and showing the error state, same
    // "one retry, then surface it" rule the chat's own Storage/Gemini calls follow elsewhere.
    async function loadPdfPanelTabDocument(tab, force) {
      tab.loading = true; tab.error = false;
      renderPdfPanelLoadingState(tab);
      try {
        let pdfjsLib, doc;
        if (tab.kind === 'remote') {
          // Loading the library and signing the URL don't depend on each other -- run them
          // together rather than back-to-back, so a cold (not yet preloaded) library never adds
          // its own time on top of the sign round trip, which is on this tab's critical path
          // either way.
          const [lib, url] = await Promise.all([loadPdfJsLib(), resolveChatUpload(tab.source, force)]);
          pdfjsLib = lib;
          if (!url) throw new Error('no-signed-url');
          // disableAutoFetch: don't let pdf.js pull the rest of a large, many-page remote PDF in
          // the background just because page 1 was opened -- it fetches only the byte ranges the
          // pages actually rendered need. Safe here because the storage host this URL points at
          // (confirmed live) answers Range requests with 206/Accept-Ranges, which is what
          // disableAutoFetch relies on to still resolve at all.
          doc = await pdfjsLib.getDocument({ url: url, disableAutoFetch: true }).promise;
        } else {
          pdfjsLib = await loadPdfJsLib();
          doc = await pdfjsLib.getDocument({ data: dataUrlToBytes(tab.source) }).promise;
        }
        tab.pdfDoc = doc; tab.numPages = doc.numPages; tab.loading = false;
        await buildPdfPanelPages(tab);
        if (tab.pendingPage) { scrollPdfPanelToPage(tab, tab.pendingPage); tab.pendingPage = null; }
      } catch (e) {
        if (tab.kind === 'remote' && !force) return loadPdfPanelTabDocument(tab, true);
        tab.loading = false;
        tab.error = true;
        renderPdfPanelErrorState(tab);
      }
    }

    function pdfPanelScaleFor(tab, pageObj) {
      if (tab.zoomMode === 'percent') return tab.zoomPercent / 100;
      const base = pageObj.getViewport({ scale: 1 });
      const available = Math.max(200, tab.contentEl.clientWidth - 40);
      const scale = available / base.width;
      tab.lastFitPercent = Math.round(scale * 100);
      return scale;
    }

    function sizePdfPanelPlaceholders(tab) {
      tab.pages.forEach(function(p) {
        const viewport = p.pageObj.getViewport({ scale: pdfPanelScaleFor(tab, p.pageObj) });
        p.viewport = viewport;
        p.el.style.width = Math.round(viewport.width) + 'px';
        p.el.style.height = Math.round(viewport.height) + 'px';
      });
      syncPdfPanelZoomUi(tab);
    }

    // entry.isIntersecting drives BOTH directions: render a page that just scrolled into the
    // 400px margin, and free one that just scrolled out of it (freePdfPanelPage) -- so a long
    // document never holds more than a handful of pages' canvases in memory at once, the same
    // "small render window" rule a page gets on its way in.
    function attachPdfPanelObserver(tab) {
      if (tab.io) tab.io.disconnect();
      tab.io = new IntersectionObserver(function(entries) {
        entries.forEach(function(entry) {
          const idx = parseInt(entry.target.dataset.pageNum, 10) - 1;
          if (entry.isIntersecting) renderPdfPanelPage(tab, idx);
          else freePdfPanelPage(tab, idx);
        });
      }, { root: tab.contentEl, rootMargin: '400px 0px' });
      tab.pages.forEach(function(p) { tab.io.observe(p.el); });
    }

    function makePdfPanelPageEntry(tab, pageNum, pageObj) {
      const wrap = document.createElement('div');
      wrap.className = 'pdf-panel-page';
      wrap.dataset.pageNum = String(pageNum);
      const canvas = document.createElement('canvas');
      wrap.appendChild(canvas);
      const textLayerEl = document.createElement('div');
      textLayerEl.className = 'textLayer';
      wrap.appendChild(textLayerEl);
      tab.contentEl.appendChild(wrap);
      return { pageObj: pageObj, el: wrap, canvas: canvas, textLayerEl: textLayerEl, rendered: false, rendering: false, thumbEl: null };
    }

    // Page 1 gets its own getPage() call, sized and handed to the IntersectionObserver (which
    // renders whatever is already visible the instant it's (re-)observed) before page 2's even
    // starts -- a many-page document never makes the first page the viewer actually sees wait
    // behind every other page's own getPage(). The rest are then fetched concurrently (cheap
    // page-tree metadata, not a render -- the observer still renders at most a handful of
    // canvases at a time) rather than one at a time, so a remote document's N page lookups cost
    // the slowest one, not their sum.
    async function buildPdfPanelPages(tab) {
      // Grabbed before the wipe below -- still the exact same <img> element (just about to be
      // detached), not a fresh one, so addPdfPanelPageThumb can move it into page 1's wrapper
      // without ever asking the browser to fetch the identical thumbnail a second time.
      const reuseThumbImg = tab.loadingThumbImg;
      tab.loadingThumbImg = null;
      tab.contentEl.innerHTML = '';
      tab.pages = [];
      const firstPageObj = await tab.pdfDoc.getPage(1);
      tab.pages.push(makePdfPanelPageEntry(tab, 1, firstPageObj));
      sizePdfPanelPlaceholders(tab);
      addPdfPanelPageThumb(tab, tab.pages[0], reuseThumbImg);
      attachPdfPanelObserver(tab);
      if (tab.numPages > 1) {
        const rest = await Promise.all(
          Array.from({ length: tab.numPages - 1 }, function(_, k) { return tab.pdfDoc.getPage(k + 2); })
        );
        rest.forEach(function(pageObj, k) { tab.pages.push(makePdfPanelPageEntry(tab, k + 2, pageObj)); });
        sizePdfPanelPlaceholders(tab);
        attachPdfPanelObserver(tab);
      }
    }

    // Overlays the same thumbnail renderPdfPanelLoadingState showed, now at page 1's own exact
    // final size (sizePdfPanelPlaceholders already ran) instead of an estimate -- removed the
    // moment the real canvas render actually lands (see renderPdfPanelPage), never before, so
    // there's no gap where neither is visible.
    function addPdfPanelPageThumb(tab, pageEntry, reuseImg) {
      if (!tab.thumbRef) return;
      const img = reuseImg || document.createElement('img');
      img.className = 'pdf-panel-page-thumb-overlay';
      // Re-appending an existing <img> (moving it from the now-detached loading-state wrapper)
      // never re-fetches its src -- only a brand new element (no thumbnail was showing yet, e.g.
      // this tab's thumbRef resolved too late to matter) needs its own resolveChatUpload call.
      pageEntry.el.appendChild(img);
      if (!reuseImg) {
        resolveChatUpload(tab.thumbRef).then(function(url) {
          if (url && img.isConnected) img.src = url;
        });
      }
      pageEntry.thumbEl = img;
    }

    // Re-sizes every page's placeholder for the current zoom and re-observes them, so pages
    // already visible re-render (IntersectionObserver fires its callback immediately for a
    // target that's already intersecting the moment it's (re-)observed) while off-screen pages
    // stay lazy until actually scrolled into view, same as the first load.
    function refitPdfPanelTab(tab) {
      if (!tab.pdfDoc) return;
      tab.pages.forEach(function(p) {
        p.rendered = false; p.rendering = false;
        p.canvas.getContext('2d').clearRect(0, 0, p.canvas.width, p.canvas.height);
        p.textLayerEl.innerHTML = '';
      });
      sizePdfPanelPlaceholders(tab);
      attachPdfPanelObserver(tab);
    }

    async function renderPdfPanelPage(tab, idx) {
      const p = tab.pages[idx];
      if (!p || p.rendered || p.rendering) return;
      p.rendering = true;
      const dpr = window.devicePixelRatio || 1;
      const viewport = p.viewport;
      p.canvas.width = Math.round(viewport.width * dpr);
      p.canvas.height = Math.round(viewport.height * dpr);
      p.canvas.style.width = Math.round(viewport.width) + 'px';
      p.canvas.style.height = Math.round(viewport.height) + 'px';
      const renderViewport = p.pageObj.getViewport({ scale: viewport.scale * dpr });
      try {
        await p.pageObj.render({ canvasContext: p.canvas.getContext('2d'), viewport: renderViewport }).promise;
        p.rendered = true;
        // The real pixels are on the canvas now -- the thumbnail placeholder (if this was page 1
        // and one was ever added, see addPdfPanelPageThumb) has nothing left to cover for.
        if (p.thumbEl) { p.thumbEl.remove(); p.thumbEl = null; }
        p.textLayerEl.style.width = Math.round(viewport.width) + 'px';
        p.textLayerEl.style.height = Math.round(viewport.height) + 'px';
        const pdfjsLib = await loadPdfJsLib();
        const textLayer = new pdfjsLib.TextLayer({
          textContentSource: p.pageObj.streamTextContent(),
          container: p.textLayerEl,
          viewport: viewport
        });
        await textLayer.render();
      } catch (e) {
        // A page that fails to render (an embedded font/CMap this slim vendored build doesn't
        // carry) just stays blank -- same graceful degradation the composer's own first-page
        // thumbnail (renderPdfThumbnailFromDoc) already relies on; the rest of the document
        // still works.
      }
      p.rendering = false;
    }

    // Frees a page's drawing buffer once it scrolls more than the observer's own 400px margin
    // away (attachPdfPanelObserver) -- a long document should never hold more than a handful of
    // rendered canvases in memory/GPU at once. Only the BUFFER is cleared (canvas.width/height,
    // not its CSS style.width/height, which sizePdfPanelPlaceholders alone controls) -- so this
    // never changes the page wrapper's own size or shifts anyone's scroll position. Scrolling
    // back simply re-renders it, same as the very first time it came into view.
    function freePdfPanelPage(tab, idx) {
      const p = tab.pages[idx];
      if (!p || !p.rendered) return;
      p.rendered = false;
      p.canvas.width = 0;
      p.canvas.height = 0;
      p.textLayerEl.innerHTML = '';
    }

    function scrollPdfPanelToPage(tab, pageNumber) {
      const p = tab.pages[pageNumber - 1];
      if (p) p.el.scrollIntoView({ block: 'start' });
    }

    function setPdfPanelZoom(mode, percent) {
      const tab = pdfPanelTabs.get(pdfPanelActiveKey);
      if (!tab) return;
      tab.zoomMode = mode;
      if (mode === 'percent') tab.zoomPercent = percent;
      if (tab.kind === 'image') { if (tab.naturalWidth) sizeImagePanelTab(tab); return; }
      if (!tab.pdfDoc) return;
      refitPdfPanelTab(tab);
    }

    function togglePdfPanelExpand() {
      pdfPanelExpanded = !pdfPanelExpanded;
      pdfPanelEl.classList.toggle('expanded', pdfPanelExpanded);
      pdfPanelExpandBtnEl.setAttribute('aria-pressed', pdfPanelExpanded ? 'true' : 'false');
      // The panel's own width just started transitioning -- wait for it to settle before reading
      // contentEl.clientWidth for Fit-width, or the computed scale is wrong by the time it's done.
      setTimeout(function() {
        pdfPanelTabs.forEach(function(tab) {
          if (tab.zoomMode !== 'fit') return;
          if (tab.kind === 'image') sizeImagePanelTab(tab); else refitPdfPanelTab(tab);
        });
      }, 220);
    }

    function destroyPdfPanelTabDoc(tab) {
      if (tab.io) { tab.io.disconnect(); tab.io = null; }
      if (tab.pdfDoc) { tab.pdfDoc.destroy(); tab.pdfDoc = null; }
    }

    function closePdfPanelTab(key) {
      const tab = pdfPanelTabs.get(key);
      if (!tab) return;
      destroyPdfPanelTabDoc(tab);
      tab.contentEl.remove();
      pdfPanelTabs.delete(key);
      pdfPanelOrder = pdfPanelOrder.filter(function(k) { return k !== key; });
      if (pdfPanelOrder.length === 0) { closePdfPanel(); return; }
      if (pdfPanelActiveKey === key) activatePdfPanelTab(pdfPanelOrder[pdfPanelOrder.length - 1]);
      else renderPdfPanelTabs();
    }

    // The X button, Escape, and closePdfPanelTab's own "just closed the last tab" case -- all a
    // student choosing to put the panel away, never a sign the open CHAT changed. Only hides it:
    // every tab's pdf.js document (and its already-rendered canvases) stays exactly as it was, so
    // reopening the panel -- even a different file in it -- is instant, same as switching between
    // two tabs already open never re-fetches either one. destroyPdfPanelTabsForChatChange is the
    // one place that actually tears any of this down.
    function closePdfPanel() {
      if (!pdfPanelEl || !pdfPanelEl.classList.contains('open')) return;
      pdfPanelExpanded = false;
      pdfPanelEl.classList.remove('open', 'expanded');
      document.removeEventListener('keydown', _pdfPanelEscHandler);
      syncFilesHeaderBtnActiveState();
      if (pdfPanelOpenerEl && pdfPanelOpenerEl.isConnected) pdfPanelOpenerEl.focus();
      pdfPanelOpenerEl = null;
    }

    // Tears down every cached tab -- called only when the open chat itself is about to change
    // (resetFilesHeaderBtnForChat), never by a plain close. Runs whether the panel is currently
    // open or just hidden: tabs built from the OLD chat's currentConversation (see
    // ensureAllChatFileTabs) must never carry over into the new one, since that function only
    // ever ADDS tabs it doesn't find yet -- it never notices or removes ones that no longer
    // belong.
    function destroyPdfPanelTabsForChatChange() {
      pdfPanelTabs.forEach(function(tab) { destroyPdfPanelTabDoc(tab); tab.contentEl.remove(); });
      pdfPanelTabs.clear();
      pdfPanelOrder = [];
      pdfPanelActiveKey = null;
      closePdfPanel();
      renderPdfPanelTabs();
    }

    async function downloadActivePdfPanelTab() {
      const tab = pdfPanelTabs.get(pdfPanelActiveKey);
      if (!tab) return;
      let blobUrl = null;
      try {
        let blob, downloadName;
        if (tab.kind === 'image') {
          const url = await resolveChatUpload(tab.source, false);
          if (!url) return;
          blob = await (await fetch(url)).blob();
          const ext = IMAGE_MIME_EXT[blob.type] || 'jpg';
          downloadName = tab.name && /\.\w+$/.test(tab.name) ? tab.name : (tab.name || t('chat', 'imageAttachment')) + '.' + ext;
        } else if (tab.kind === 'remote') {
          const url = await resolveChatUpload(tab.source, false);
          if (!url) return;
          blob = await (await fetch(url)).blob();
          downloadName = /\.pdf$/i.test(tab.name || '') ? tab.name : (tab.name || t('chat', 'pdfAttachment')) + '.pdf';
        } else {
          blob = new Blob([dataUrlToBytes(tab.source)], { type: 'application/pdf' });
          downloadName = /\.pdf$/i.test(tab.name || '') ? tab.name : (tab.name || t('chat', 'pdfAttachment')) + '.pdf';
        }
        // A plain `a.href = <cross-origin signed url>` would have the browser ignore `download`
        // entirely for a different-origin resource -- routing it through a same-origin blob: URL
        // first is what actually makes the saved filename stick.
        blobUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = blobUrl;
        a.download = downloadName;
        document.body.appendChild(a);
        a.click();
        a.remove();
      } catch (e) {
        // No feedback card for a failed download specifically -- same as every other silent-fail
        // convenience action in this file (e.g. a failed Copy); the file is still viewable either way.
      } finally {
        if (blobUrl) setTimeout(function() { URL.revokeObjectURL(blobUrl); }, 4000);
      }
    }

    let pdfPanelResizeTimer = null;
    window.addEventListener('resize', function() {
      if (!pdfPanelEl || !pdfPanelEl.classList.contains('open')) return;
      clearTimeout(pdfPanelResizeTimer);
      pdfPanelResizeTimer = setTimeout(function() {
        pdfPanelTabs.forEach(function(tab) { if (tab.zoomMode === 'fit' && tab.pdfDoc) refitPdfPanelTab(tab); });
      }, 150);
    });

    // Collapsed to match the base RPC floor (server.py's DIAGRAM_MATCH_THRESHOLD) -- any match
    // at all, combined with VISUAL_INTENT: yes, now auto-embeds. There's no longer a distinct
    // "matched but not confident enough" tier: since match_diagrams itself never returns a row
    // below 0.5, "matched" and "similarity >= 0.5" are the same condition now, so this constant
    // existing separately from DIAGRAM_MATCH_THRESHOLD is just for the two call sites to stay
    // named for what they mean, not because the values are expected to diverge again.
    // The "Show Diagram" button is NOT dead code -- it's still the only path for VISUAL_INTENT:
    // "no"/missing (the fail-safe -- rule 10 in server.py), which is the majority of doubts, and
    // it still renders (showing "No diagram available") when VISUAL_INTENT is "yes" but nothing
    // matched at all. Only the narrow "yes + matched + not confident enough" case it used to also
    // cover is now unreachable, because that similarity range no longer exists.
    const DIAGRAM_HIGH_CONFIDENCE_THRESHOLD = 0.50;

    // Mirrors server.py's DEVANAGARI_RE (search_ncert's own language gate) -- no equivalent
    // existed anywhere in this file before the diagram language-awareness fix (2026-09-20).
    function isHindiText(text) {
      return /[ऀ-ॿ]/.test(text || '');
    }

    // diagram.name/description picks the field the Show Diagram flow should actually render:
    // name_hi/description_hi when the triggering doubt was in Hindi AND the matched diagram has
    // that field filled in, English otherwise. Every current diagram has null name_hi/
    // description_hi (pyq_diagram_hindi_content_gap memory) so this falls through to English for
    // all of them today -- the fallback is what makes that safe rather than showing a blank title.
    function diagramDisplayName(diagram) {
      return (diagram.isHindiQuery && diagram.name_hi) ? diagram.name_hi : (diagram.name || 'Diagram');
    }
    function diagramDisplayDescription(diagram) {
      return (diagram.isHindiQuery && diagram.description_hi) ? diagram.description_hi : diagram.description;
    }

    async function fetchDiagramMatch(doubtText, answerText) {
      try {
        const res = await fetch(`${API_BASE}/diagram-match`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: doubtText, answer: answerText })
        });
        const data = await res.json();
        // Stamped here (once, where doubtText is in hand) rather than re-derived at each render
        // site -- survives JSON round-trips through conversation-history save/reload same as any
        // other field on this object, and `prefetched` reuse (handleShowDiagramClick) carries it
        // along for free since it's just passing the same object through.
        if (data && data.matched) data.isHindiQuery = isHindiText(doubtText);
        return data;
      } catch (e) {
        return null;
      }
    }

    // Inline auto-embed for high-confidence, visually-oriented matches -- no click needed.
    // Structurally mirrors showDiagramModal's image treatment (same frame/caption look) so an
    // auto-embedded diagram doesn't look like a different feature from the click-triggered one.
    function renderInlineDiagram(diagram) {
      // Outer wrapper grows from 0 height alongside the inner card's own opacity/transform fade.
      // Previous version only animated the inner card's opacity+transform, on the assumption
      // that was the whole entrance -- but inserting that card at its full ~370-450px size in
      // one DOM operation reserves that much space instantly, in the same frame, regardless of
      // the card's own opacity starting at 0. That reservation was the actual "pop": confirmed
      // live via frame-by-frame capture (3ms polling) showing the Key Points paragraph's Y
      // position jump ~400px in a single ~20ms tick at the exact moment of insertion, well
      // before the opacity transition had produced any visible change at all. Growing max-height
      // here, alongside the inner card's own fade, makes that space open up gradually instead of
      // shoving everything below it down in one frame.
      const grow = document.createElement('div');
      grow.className = 'inline-diagram-grow';
      grow.style.cssText = 'max-height:0;overflow:hidden;transition:max-height 0.3s ease;';

      const wrap = document.createElement('div');
      wrap.className = 'inline-diagram';
      // width:fit-content + margin:auto (not a flat 100%-wide block) so the card hugs the
      // image's own rendered size and centers within the message column -- a narrow portrait
      // diagram previously stretched its dark card background across the full ~680px column
      // width regardless of the image's real size. max-width:100% is the fallback cap for a
      // wide/landscape image, which already caps out at the message column's own max-width.
      wrap.style.cssText = 'width:fit-content;max-width:100%;margin:20px auto;background:#141420;border:1px solid #2a2a3a;border-radius:10px;padding:12px;display:flex;flex-direction:column;align-items:center;box-shadow:0 4px 16px rgba(0,0,0,0.35);opacity:0;transform:translateY(8px) scale(0.98);transition:opacity 0.28s ease,transform 0.28s ease;';
      const stars = buildDiagramStars(diagram.importance_rating);
      if (stars) wrap.appendChild(stars);
      wrap.appendChild(buildDiagramImage(diagram, { maxHeight: '400px', onClick: () => showDiagramModal(diagram) }));
      const inlineDesc = diagramDisplayDescription(diagram);
      if (inlineDesc) {
        const caption = document.createElement('p');
        caption.className = 'inline-diagram-caption';
        caption.style.cssText = 'margin:10px 0 0;color:#c4c4c4;font-size:12px;line-height:1.6;text-align:center;width:100%;';
        caption.textContent = inlineDesc;
        wrap.appendChild(caption);
      }
      if (diagram.diagram_id) {
        const reportRow = document.createElement('div');
        reportRow.style.cssText = 'display:flex;justify-content:flex-end;width:100%;margin-top:6px;';
        reportRow.innerHTML = diagramReportFlagBtnHtml(diagram.diagram_id, 'chat');
        wrap.appendChild(reportRow);
      }
      grow.appendChild(wrap);
      return grow;
    }

    // Shown the instant VISUAL_INTENT: yes is known (streamAIResponse's diagram-first block) --
    // before we even know whether a diagram will actually match, let alone have its URL. Kept
    // deliberately minimal per Claude.ai's own understated loading style: no card background,
    // no shimmer, no label -- just the same small spinner the "thinking" indicator already uses
    // (.thinking-orb), reused rather than a second bespoke spinner invented for this one spot.
    // Once the match decision resolves this is removed outright (see the caller), so it's never
    // seen alongside the heavier .diagram-skeleton (buildDiagramImage) that follows if a real
    // diagram was found -- that one has its own spinner+label because it's covering a materially
    // different wait (fetching actual image bytes, not a fast RPC lookup).
    function showDiagramPendingIndicator(bubble, beforeEl) {
      const el = document.createElement('div');
      el.style.cssText = 'display:flex;justify-content:center;padding:16px 0;opacity:0;transition:opacity 0.2s ease;';
      const orb = document.createElement('div');
      orb.className = 'thinking-orb';
      el.appendChild(orb);
      bubble.insertBefore(el, beforeEl);
      void el.offsetWidth;
      el.style.opacity = '1';
      return el;
    }

    // Auto-embeds a matched diagram as bubble's first child (before beforeEl), animating its
    // entrance the same way renderInlineDiagram's caller always has (grow + fade, see that
    // function's own comments for why both are needed). Pulled into a shared helper now that
    // there's a single insertion point (always before the rest of the bubble's content) instead
    // of the old findKeyPointsAnchor-based mid-text splice -- diagram-first ordering falls out of
    // DOM insertion order by construction. Shared by two callers: the live streaming loop
    // (beforeEl = the `.bubble-text` container, still empty at insertion time) and
    // addMessageRow's conversation-history restore (beforeEl = bubble.firstChild, since that
    // bubble's text is set in one shot via innerHTML rather than streamed) -- pass `null` for an
    // empty bubble, same as a plain appendChild.
    function insertAutoEmbedDiagram(bubble, beforeEl, diagram) {
      const diagramEl = renderInlineDiagram(diagram);
      const innerCard = diagramEl.querySelector('.inline-diagram');
      bubble.insertBefore(diagramEl, beforeEl);
      void diagramEl.offsetWidth;
      diagramEl.style.maxHeight = '700px';
      innerCard.style.opacity = '1';
      innerCard.style.transform = 'translateY(0) scale(1)';
      diagramEl.addEventListener('transitionend', function onGrowEnd(e) {
        if (e.propertyName !== 'max-height') return;
        diagramEl.style.maxHeight = 'none';
        diagramEl.style.overflow = 'visible';
        diagramEl.removeEventListener('transitionend', onGrowEnd);
      });
    }

    // Shared by both the live-streamed answer's button and the conversation-history-reload
    // button -- same lazy-fetch-on-click pattern as the PYQ button (no change needed to /chat's
    // plain-text streaming response to carry this data). `prefetched` lets the high-confidence
    // auto-embed path's own /diagram-match call (already made right after streaming finished) be
    // reused here instead of firing a second, redundant request when a button is shown anyway
    // (medium-confidence case: VISUAL_INTENT was yes, but similarity fell short of the auto-embed
    // bar).
    async function handleShowDiagramClick(btnEl, doubtText, answerText, prefetched) {
      if (prefetched) {
        if (prefetched.matched && prefetched.image_url) {
          showDiagramModal(prefetched);
        } else {
          btnEl.innerHTML = 'No diagram available for this topic';
        }
        return;
      }
      btnEl.disabled = true;
      btnEl.innerHTML = 'Finding diagram...';
      const data = await fetchDiagramMatch(doubtText, answerText);
      if (data && data.matched && data.image_url) {
        showDiagramModal(data);
        btnEl.innerHTML = 'Show Diagram';
        btnEl.disabled = false;
      } else {
        btnEl.innerHTML = data ? 'No diagram available for this topic' : 'Error loading';
      }
    }

    // Asks /reply-availability whether the Diagram/PYQ buttons would actually find anything for
    // this reply -- the server runs the exact same lookups (_diagram_match_rows, search_pyq) the
    // buttons themselves run on click, with the exact same inputs (pyq_text mirrors
    // buildPyqSearchQuery's own "{searchText} — {chapterText}" string), so a button this says is
    // available for can never open to an empty result.
    async function fetchReplyAvailability(searchText, answerText, chapterText) {
      try {
        const res = await fetch(`${API_BASE}/reply-availability`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            text: searchText,
            answer: answerText,
            pyq_text: buildPyqSearchQuery(searchText, chapterText),
            chapter: chapterText || ''
          })
        });
        const data = await res.json();
        return { has_diagram: !!(data && data.has_diagram), pyq_count: (data && data.pyq_count) || 0 };
      } catch (e) {
        return { has_diagram: false, pyq_count: 0 };
      }
    }

    // Builds the Diagram/PYQ action row for a real academic answer -- but only once
    // fetchReplyAvailability confirms each button would actually find something, so neither ever
    // shows for a topic with nothing behind it. Fire-and-forget from every call site (never
    // awaited inline with the rest of the render), so the row simply appears a moment after the
    // rest of the bubble instead of reserving empty space up front -- there's nothing to show
    // before the check resolves anyway. Result is cached on msgObj (keyed by version index) so a
    // version-switch or a later re-render within the same session reuses it instead of re-asking.
    async function attachAnswerActions(bubble, opts) {
      const { searchText, chapterText, answerText, isAutoEmbed, diagramPrefetch, msgObj, versionIndex, earlyAvailability } = opts;
      const cacheKey = (typeof versionIndex === 'number') ? versionIndex : 0;
      let availability = msgObj && msgObj._availabilityCache && msgObj._availabilityCache[cacheKey];
      if (!availability) {
        // earlyAvailability (live-stream call site only) was started mid-stream, as soon as the
        // answer's Chapter: line closed -- see chapterHeaderClosed above -- so by the time the
        // rest of the answer has finished streaming this is usually already resolved. Falling
        // back to a fresh fetchReplyAvailability call (today's behavior) whenever it wasn't
        // started (a conversational-looking reply with no Chapter: line, or a non-streaming
        // render path like history reload/version-switch, neither of which pass it).
        availability = await (earlyAvailability || fetchReplyAvailability(searchText, answerText, chapterText));
        if (msgObj) {
          msgObj._availabilityCache = msgObj._availabilityCache || {};
          msgObj._availabilityCache[cacheKey] = availability;
        }
      }

      const showDiagramBtn = !isAutoEmbed && availability.has_diagram;
      const showPyqBtn = availability.pyq_count > 0;
      if (!showDiagramBtn && !showPyqBtn) return;

      const actionsRow = document.createElement('div');
      actionsRow.className = 'answer-actions-row';
      if (showDiagramBtn) {
        const diagramBtn = document.createElement('button');
        diagramBtn.className = 'diagram-btn';
        diagramBtn.innerHTML = 'Show Diagram';
        diagramBtn.onclick = () => handleShowDiagramClick(diagramBtn, searchText, answerText, diagramPrefetch);
        actionsRow.appendChild(diagramBtn);
      }
      if (showPyqBtn) {
        actionsRow.appendChild(createPyqButton(searchText, chapterText));
      }
      bubble.appendChild(actionsRow);
    }

    // ---------------- Read Aloud (Web Speech API, entirely client-side, zero API cost) ----------------
    const SPEAK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>';
    const STOP_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="6" width="12" height="12" rx="1"/></svg>';
    let activeSpeechBtn = null; // the one .action-btn currently in "speaking" state, if any

    // Greek letters and common math commands as their spoken names -- deliberately not a full
    // math-to-speech parser (not worth it here), just enough that a formula reads as words
    // instead of literal backslashes/braces. Anything not in this map just gets its backslash
    // stripped below, falling back to reading the bare command name (close enough for rare ones).
    const SPEECH_SYMBOL_WORDS = {
      varepsilon: 'epsilon', epsilon: 'epsilon', alpha: 'alpha', beta: 'beta', gamma: 'gamma',
      Gamma: 'gamma', delta: 'delta', Delta: 'delta', zeta: 'zeta', eta: 'eta', theta: 'theta',
      vartheta: 'theta', Theta: 'theta', iota: 'iota', kappa: 'kappa', lambda: 'lambda',
      Lambda: 'lambda', mu: 'mu', nu: 'nu', xi: 'xi', pi: 'pi', Pi: 'pi', rho: 'rho',
      sigma: 'sigma', Sigma: 'sigma', tau: 'tau', phi: 'phi', varphi: 'phi', Phi: 'phi',
      chi: 'chi', psi: 'psi', Psi: 'psi', omega: 'omega', Omega: 'omega',
      times: 'times', div: 'divided by', cdot: 'times', pm: 'plus or minus', mp: 'minus or plus',
      leq: 'less than or equal to', geq: 'greater than or equal to', neq: 'not equal to',
      approx: 'approximately equal to', infty: 'infinity', rightarrow: 'leads to', to: 'leads to',
      propto: 'is proportional to', partial: 'partial', nabla: 'del', circ: 'degrees'
    };

    // Converts one $...$/$$...$$ math span's LaTeX into words a TTS engine reads sensibly.
    // Digits/variables are left as plain text -- speechSynthesis already pronounces numerals
    // correctly on its own, no need to spell "24" out as "twenty-four" by hand.
    function mathForSpeech(math) {
      let m = math;
      for (let pass = 0; pass < 3; pass++) {
        m = m.replace(/\\frac\{([^{}]*)\}\{([^{}]*)\}/g, '($1) over ($2)');
      }
      m = m.replace(/\\sqrt\{([^{}]*)\}/g, 'the square root of ($1)');
      m = m.replace(/\\sqrt\s*([a-zA-Z0-9])/g, 'the square root of $1');
      m = m.replace(/\^\{([^{}]*)\}/g, ' to the power of $1 ');
      m = m.replace(/\^([a-zA-Z0-9])/g, ' to the power of $1 ');
      m = m.replace(/_\{([^{}]*)\}/g, ' sub $1 ');
      m = m.replace(/_([a-zA-Z0-9])/g, ' sub $1 ');
      m = m.replace(/\\([a-zA-Z]+)/g, (full, word) => ' ' + (SPEECH_SYMBOL_WORDS[word] !== undefined ? SPEECH_SYMBOL_WORDS[word] : word) + ' ');
      // Whatever LaTeX punctuation is still left (braces, stray backslashes) has nothing left
      // to say -- drop it rather than read it aloud literally.
      m = m.replace(/[{}\\]/g, ' ');
      return m.replace(/\s{2,}/g, ' ').trim();
    }

    // Full answer text -> speakable plain text. Assumes extractAnswerMeta() already stripped
    // the NEET Importance/Chapter header lines (those are shown as the stars/pill, not meant
    // to be read aloud) -- callers pass that cleanText in, not the raw stored message.
    function textForSpeech(text) {
      if (!text) return '';
      let out = text;
      out = out.replace(/\$\$([\s\S]*?)\$\$/g, (_, inner) => ' ' + mathForSpeech(inner) + '. ');
      out = out.replace(/\$([^$\n]+?)\$/g, (_, inner) => ' ' + mathForSpeech(inner) + ' ');
      out = out.replace(/```[\s\S]*?```/g, ' '); // code/mermaid blocks aren't meaningful read aloud
      out = out.replace(/`([^`]+)`/g, '$1');
      out = out.replace(/\*\*(.*?)\*\*/g, '$1');
      out = out.replace(/\*(.*?)\*/g, '$1');
      out = out.replace(/^#{1,6}\s+/gm, '');
      out = out.replace(/^[-*]\s+/gm, '');
      out = out.replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/gu, ''); // legacy book/memo/key/brain/check/star section markers
      out = out.replace(/\s{2,}/g, ' ').trim();
      return out;
    }

    function setSpeechBtnState(btn, speaking) {
      btn.classList.toggle('speaking', speaking);
      btn.title = speaking ? 'Stop reading' : 'Read aloud';
      btn.innerHTML = speaking ? STOP_ICON : SPEAK_ICON;
    }

    // Clicking the button that's already reading stops it. Clicking a different message's
    // button stops whatever's currently playing (only one at a time) and starts the new one.
    function toggleSpeech(btn) {
      if (activeSpeechBtn === btn) {
        speechSynthesis.cancel();
        setSpeechBtnState(btn, false);
        activeSpeechBtn = null;
        return;
      }
      if (activeSpeechBtn) setSpeechBtnState(activeSpeechBtn, false);
      speechSynthesis.cancel();

      const row = btn.closest('.message-row');
      const msgIndex = parseInt(row.dataset.msgIndex, 10);
      const msg = !isNaN(msgIndex) ? currentConversation[msgIndex] : undefined;
      const rawText = msg ? msg.text : btn.closest('.message-content').querySelector('.message-bubble').innerText;
      const { cleanText } = extractAnswerMeta(rawText);
      const speechText = textForSpeech(cleanText);
      if (!speechText) { activeSpeechBtn = null; return; }

      const utterance = new SpeechSynthesisUtterance(speechText);
      utterance.onend = () => { setSpeechBtnState(btn, false); if (activeSpeechBtn === btn) activeSpeechBtn = null; };
      utterance.onerror = () => { setSpeechBtnState(btn, false); if (activeSpeechBtn === btn) activeSpeechBtn = null; };
      activeSpeechBtn = btn;
      setSpeechBtnState(btn, true);
      speechSynthesis.speak(utterance);
    }

    function buildActionsDiv(role, timeStr, msg) {
      const actions = document.createElement('div');
      actions.className = 'message-actions';
      if (role === 'ai') {
        // Read Aloud is entirely absent (not just hidden) when the browser has no
        // speechSynthesis support -- an unsupported feature shouldn't leave a dead button.
        const speechSupported = 'speechSynthesis' in window && typeof SpeechSynthesisUtterance !== 'undefined';
        const readAloudBtnHtml = speechSupported ? `
          <button class="action-btn" title="Read aloud" onclick="toggleSpeech(this)">${SPEAK_ICON}</button>
        ` : '';
        // Only shown once a message has more than one version (i.e. retried at least once) --
        // matches Claude.ai's own pattern of hiding the nav entirely on a single-version answer
        // rather than always showing a static "1/1".
        const versionNavHtml = (msg && msg.versions && msg.versions.length > 1) ? `
          <span class="version-nav">
            <button class="version-nav-btn" title="Previous version" onclick="switchVersion(this,-1)" ${msg.activeVersionIndex === 0 ? 'disabled' : ''}>‹</button>
            <span class="version-nav-count">${msg.activeVersionIndex + 1}/${msg.versions.length}</span>
            <button class="version-nav-btn" title="Next version" onclick="switchVersion(this,1)" ${msg.activeVersionIndex === msg.versions.length - 1 ? 'disabled' : ''}>›</button>
          </span>
        ` : '';
        const feedback = msg ? msg.feedback : null;
        // A file-only-turn reply (msg.fileSummary -- see streamAIResponse's own isFileSummary)
        // never gets the thumbs-up/down rating row: it's a describe-and-ask message, not a
        // solved answer, so there's nothing here for a rating to actually be about. Copy/Share/
        // Retry/Read-aloud/version-nav are unaffected -- those apply to any message, not just
        // solved ones.
        const feedbackBtnHtml = (msg && msg.fileSummary) ? '' : `
          <button class="action-btn feedback-btn feedback-up ${feedback === 'up' ? 'voted-up' : ''}" title="Good response" onclick="rateMessage(this, 'up')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2h0a3.13 3.13 0 0 1 3 3.88Z"/></svg>
          </button>
          <button class="action-btn feedback-btn feedback-down ${feedback === 'down' ? 'voted-down' : ''}" title="Bad response" onclick="rateMessage(this, 'down')">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L13 22h0a3.13 3.13 0 0 1-3-3.88Z"/></svg>
          </button>
        `;
        actions.innerHTML = `
          ${versionNavHtml}
          <span class="message-time">${timeStr}</span>
          <button class="action-btn" title="Copy" onclick="copyMessage(this)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
          </button>
          ${feedbackBtnHtml}
          ${readAloudBtnHtml}
          <button class="action-btn" title="Share" onclick="shareMessage(this)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/></svg>
          </button>
          <button class="action-btn" title="Retry" onclick="retryMessage(this)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 .49-4.95"/></svg>
          </button>
        `;
      } else {
        actions.style.justifyContent = 'flex-end';
        actions.style.alignSelf = 'flex-end';
        actions.innerHTML = `
          <button class="action-btn" title="Copy" onclick="copyMessage(this)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
          </button>
          <button class="action-btn" title="Edit" onclick="editMessage(this)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>
          </button>
          <button class="action-btn" title="Retry" onclick="retryUserMessage(this)">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 .49-4.95"/></svg>
          </button>
          <span class="message-time">${timeStr}</span>
        `;
      }
      return actions;
    }

    // Actions row for a transient failed-request bubble (see showErrorBubble) -- Retry only,
    // never Copy/thumbs/Share/version-nav, since there is no real answer underneath to act on.
    // Matches Claude.ai's own failed-message treatment: one error state, one way out. (A reopened
    // chat whose last question never got an answer gets its own, friendlier treatment instead --
    // see buildUnansweredAiRow below -- this stays scoped to a genuine request failure.)
    function buildRetryOnlyActionsDiv(timeStr) {
      const actions = document.createElement('div');
      actions.className = 'message-actions';
      actions.innerHTML = `
        <span class="message-time">${timeStr}</span>
        <button class="action-btn" title="Retry" onclick="retryMessage(this)">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 .49-4.95"/></svg>
        </button>
      `;
      return actions;
    }

    // "This answer didn't finish." -- built for a reopened chat (renderMessageRange) or a
    // freshly-clicked Retry on the student's own last message (retryUserMessage) when the
    // question that follows was never answered: a dropped stream, a closed tab mid-request. No
    // avatar, no spinner, no Copy/thumbs/Share/time -- there's no real answer here for any of
    // those to act on, just a calm line and one clear way out, closer to Claude.ai's own
    // unfinished-response treatment than the old bare empty-bubble-plus-icon row this replaces.
    // Still builds a real (empty, never shown) .message-bubble.ai inside the row: Retry's own
    // performAnswerRetry/ensureAiRow write into row.querySelector('.message-bubble') once clicked,
    // exactly like retrying a real answer -- see performAnswerRetry's own removal of
    // .unanswered-notice right where it starts dimming that same bubble.
    function buildUnansweredAiRow(aiIndex) {
      const row = document.createElement('div');
      row.className = 'message-row ai';
      row.dataset.msgIndex = aiIndex;
      const contentWrapper = document.createElement('div');
      contentWrapper.className = 'message-content ai';
      contentWrapper.style.flexDirection = 'column';
      const bubble = document.createElement('div');
      bubble.className = 'message-bubble ai';
      bubble.innerHTML = '<div class="bubble-text"></div>';
      const notice = document.createElement('div');
      notice.className = 'unanswered-notice';
      notice.innerHTML = `
        <span class="unanswered-notice-text">${t('chat', 'answerDidntFinish')}</span>
        <button type="button" class="unanswered-retry-btn" onclick="retryMessage(this)">${t('chat', 'retry')}</button>
      `;
      contentWrapper.appendChild(bubble);
      contentWrapper.appendChild(notice);
      row.appendChild(contentWrapper);
      chatWindow.appendChild(row);
      return row;
    }

    // Single entry point for every "this /chat attempt failed" UI state (a non-2xx response, a
    // dropped stream, a retry that itself fails) -- replaces streamAIResponse's old three separate
    // addMessageRow('ai', 'Something went wrong...', ...) call sites, none of which distinguished
    // a fresh failure from a retry-of-a-failure. That gap meant retrying an already-failed message
    // and having the retry ALSO fail appended a second, stacked error row below the first (both
    // sharing the same dataset.msgIndex) instead of replacing it -- this always updates the one
    // row/bubble for aiIndex in place. Never writes to currentConversation: an error is never part
    // of chat history, only ever a live DOM state Retry can replace with a real answer.
    //
    // retryTarget with a REAL stored answer already at aiIndex (retrying a good answer, e.g. for
    // a different phrasing, and that regenerate itself fails) is the one case this deliberately
    // does nothing: streamAIResponse's own removeTypingRow already un-dims the bubble back to the
    // original answer it was before the retry (see its "regenerating" class comment -- "a failed/
    // aborted retry leaves the original answer intact rather than an empty bubble"), and that
    // original answer's own actions row (Copy/thumbs/Share/Retry/version-nav) was never touched.
    // Overwriting a working answer with "Something went wrong" here would destroy real content
    // over a regenerate that simply didn't pan out -- Claude.ai's own retry does the same silent
    // revert in this exact case.
    function showErrorBubble(text, aiIndex, retryTarget) {
      if (retryTarget && currentConversation[aiIndex]) return;
      const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      let row, bubble;
      if (retryTarget) {
        row = retryTarget.row;
        bubble = retryTarget.bubble;
        bubble.classList.remove('regenerating');
      } else {
        // addMessageRow('ai', '', ...) still builds an (empty) .bubble-text div and a full
        // actions row -- both cleared/replaced below, same as the retryTarget path.
        bubble = addMessageRow('ai', '', undefined, aiIndex);
        row = bubble.closest('.message-row');
      }
      bubble.innerHTML = '';
      const textDiv = document.createElement('div');
      textDiv.className = 'bubble-text error-text';
      textDiv.textContent = text;
      bubble.appendChild(textDiv);
      const oldActions = row.querySelector('.message-actions');
      const newActions = buildRetryOnlyActionsDiv(timeStr);
      if (oldActions) oldActions.replaceWith(newActions); else row.querySelector('.message-content').appendChild(newActions);
    }

    // Undoes a fresh send's optimistic addMessageRow+currentConversation.push for a message the
    // server rejected outright (a file-limit 413) -- the row is rendered and the message pushed
    // before the /chat call even starts (see sendMessage's own comment on why), so a rejection
    // this early must undo both, not just show an error reply underneath, or the rejected attempt
    // would sit in the chat forever looking like a message that actually sent. restoreText, when
    // given, goes back into the compose box exactly as typed (see sendMessage's own
    // pendingRevertText) -- never passed by the other callers of streamAIResponse (retry/edit/
    // synthetic messages), which have no compose-box text of their own to restore.
    function revertOptimisticUserMessage(userIndex, restoreText) {
      if (currentConversation.length === userIndex + 1) currentConversation.pop();
      const row = chatWindow.querySelector(`.message-row[data-msg-index="${userIndex}"]`);
      if (row) row.remove();
      if (typeof restoreText === 'string') {
        input.value = restoreText;
        input.dispatchEvent(new Event('input'));
      }
    }

    // Share mode's own minimal actions row -- just the muted time + a copy icon, reusing
    // .message-actions/.action-btn/.message-time verbatim so the same hover-to-reveal CSS
    // (.message-row:hover, .message-content:hover) applies with no extra rules needed. Never
    // retry/edit/thumbs/read-aloud/share: a snapshot has no live chat row behind it to retry or
    // continue, and the whole point of this view is read-only. copyMessage(this) already works
    // unchanged here -- it reads currentConversation[row.dataset.msgIndex], which
    // renderSharedChat() points at the snapshot's own messages array.
    function buildShareActionsDiv(role, timeStr) {
      const actions = document.createElement('div');
      actions.className = 'message-actions';
      const copyBtnHtml = '<button class="action-btn" title="Copy" onclick="copyMessage(this)"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>';
      if (role === 'user') {
        actions.style.justifyContent = 'flex-end';
        actions.style.alignSelf = 'flex-end';
        actions.innerHTML = copyBtnHtml + `<span class="message-time">${timeStr}</span>`;
      } else {
        actions.innerHTML = `<span class="message-time">${timeStr}</span>` + copyBtnHtml;
      }
      return actions;
    }

    function addMessageRow(role, text, userQuestion, msgIndex, diagram, msgObj, beforeNode) {
      const row = document.createElement('div');
      row.className = 'message-row ' + role;
      if (msgIndex !== undefined) row.dataset.msgIndex = msgIndex;
      // No avatar for user messages -- matches the reference chat UIs this was modeled after
      // (e.g. Claude's), which show just the bubble with no person icon. The AI avatar (logo)
      // is unaffected. .message-row's own `gap` only applies between actual flex children, so
      // simply never creating this element for user rows leaves no leftover empty space.
      let avatar = null;
      if (role === 'ai') {
        avatar = document.createElement('div');
        avatar.className = 'avatar ai';
        // A root-absolute src (correct at both /chat.html and /share/<id> -- see SHARE_MODE)
        // still depends on the asset actually loading; onerror swaps in a plain text badge
        // instead of leaving a broken-image icon, which matters most here since a logged-out
        // stranger on a shared link has no other visual confirmation this is really NEET-AI.
        avatar.innerHTML = '<img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" onerror="this.replaceWith(Object.assign(document.createElement(\'span\'),{className:\'avatar-fallback-text\',textContent:\'N\'}))" />';
      }
      const contentWrapper = document.createElement('div');
      contentWrapper.className = 'message-content ' + role;
      contentWrapper.style.flexDirection = 'column';
      const bubble = document.createElement('div');
      bubble.className = 'message-bubble ' + role;
     // Prefer the message's OWN stored send/creation time (msgObj.time, an ISO string set once
      // when the message was first created -- see sendMessage/streamAIResponse) over "now". Every
      // call site that renders from real history (a reload, a chat switch) passes the actual
      // saved message object here, so without this a reload showed every single message stamped
      // with the CURRENT time (the moment of the reload) instead of when it was actually sent --
      // the storage half of the "timestamps not accurate" bug this fixes. Falls back to "now" only
      // for a genuinely fresh live send/response (nothing stored yet, this IS the creation moment)
      // and for old messages saved before this field existed (no worse than the previous behavior
      // for those, same self-healing backward-compat pattern as ensureVersions elsewhere here).
      const now = (msgObj && msgObj.time) ? new Date(msgObj.time) : new Date();
      const timeStr = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

      if (role === 'ai') {
        // A stored CLARIFY_TYPE/QUESTION/OPTION block (server.py SYSTEM_PROMPT rule 11) only
        // ever hit the plain markdown branch below on reload/chat-switch -- streamAIResponse's
        // own isClarification branch (which calls this exact renderClarifyUI) only runs on the
        // FIRST live render, and nothing stored an isClarification flag on the message object
        // for a reload to check. The result: the buttons rendered fine until you switched chats
        // and back, then showed the raw "CLARIFY_TYPE: format / QUESTION: ... / OPTION: ..."
        // text literally. The stored text always starts with this exact literal marker (it's
        // what's left in fullText after the AMBIGUOUS: yes first line is stripped during
        // streaming -- see the isClarification branch there), and an answer never starts with
        // it otherwise, so it's a safe, unambiguous signal to detect on reload.
        const clarifyInfo = /^\s*CLARIFY_TYPE:/i.test(text) ? parseClarification(text) : null;
        if (clarifyInfo && clarifyInfo.valid) {
          // Mirrors the live isClarification branch's own DOM shape exactly: just the
          // .bubble-text wrapper containing the clarify block, no metaHtml/diagram/PYQ buttons,
          // no actions row -- a clarify turn never gets those live either (see the "clarify
          // turns never get an actions row" comment in streamAIResponse's own retryTarget branch).
          bubble.innerHTML = '<div class="bubble-text"></div>';
          renderClarifyUI(bubble, bubble.querySelector('.bubble-text'), clarifyInfo, userQuestion || '');
          contentWrapper.appendChild(bubble);
          if (avatar) row.appendChild(avatar);
          row.appendChild(contentWrapper);
          if (beforeNode) { chatWindow.insertBefore(row, beforeNode); } else { chatWindow.appendChild(row); scrollBottom(); }
          return bubble;
        }

        // A dropped/cut-off stream that DID manage to save some real partial text before it
        // failed (see streamAIResponse's own saveUnfinishedAnswer) -- shown with the SAME "This
        // answer didn't finish." notice + Retry a gap-only unanswered question already gets
        // (buildUnansweredAiRow), but with the partial text itself still visible above it,
        // instead of silently discarding whatever the student already saw stream in. Same
        // .bubble-text wrapper as every other 'ai' shape here, no metaHtml/diagram/PYQ buttons,
        // no normal actions row -- there is no complete answer here for any of those to act on.
        if (msgObj && msgObj.unfinished) {
          bubble.innerHTML = '<div class="bubble-text">' + parseWithMath(text) + '</div>';
          contentWrapper.appendChild(bubble);
          if (!SHARE_MODE) {
            const notice = document.createElement('div');
            notice.className = 'unanswered-notice';
            notice.innerHTML = `
              <span class="unanswered-notice-text">${t('chat', 'answerDidntFinish')}</span>
              <button type="button" class="unanswered-retry-btn" onclick="retryMessage(this)">${t('chat', 'retry')}</button>
            `;
            contentWrapper.appendChild(notice);
          }
          if (avatar) row.appendChild(avatar);
          row.appendChild(contentWrapper);
          if (beforeNode) { chatWindow.insertBefore(row, beforeNode); } else { chatWindow.appendChild(row); scrollBottom(); }
          return bubble;
        }

        // From NCERT quote card for the message's currently active version, if any (see
        // getActiveNcertQuotes) -- suppresses the separate chapter pill below the same way the
        // live render does, and is itself restored here, so a reload never shows the card
        // without the suppression (or the suppression without the card).
        const activeNcertQuotes = getActiveNcertQuotes(msgObj);
        const { cleanText, metaHtml, chapterText } = extractAnswerMeta(text, !!(activeNcertQuotes && activeNcertQuotes.length));
        // Wrapped in the same .bubble-text container the live streaming path uses (previously
        // this wrote metaHtml+content straight into `bubble` with no wrapper) -- purely
        // structural, no visual difference on its own since nothing currently scopes CSS to
        // .bubble-text specifically, but keeping every render path's DOM shape identical means a
        // future rule that DOES target .bubble-text (or a future diff-based partial re-render)
        // can't silently apply to only some of fresh/retry/reload/version-switch and not others.
        bubble.innerHTML = '<div class="bubble-text">' + metaHtml + parseWithMath(cleanText) + renderNcertSectionsCardHtml(activeNcertQuotes) + '</div>';
        hydrateNcertFigureImages(bubble);
        renderMermaidBlocksIn(bubble);

        // Restores a diagram that was auto-embedded live, saved onto the message (see
        // streamAIResponse's currentConversation.push) -- reused verbatim rather than a
        // reload-specific variant, so a restored diagram looks and behaves identically to a live
        // one (click-to-enlarge, same card styling). bubble.firstChild is now the .bubble-text
        // wrapper set above, so this inserts the diagram as a sibling before it -- same
        // insertBefore semantics the live loop's own insertAutoEmbedDiagram(bubble, textArea, ...)
        // call already uses.
        if (diagram) {
          insertAutoEmbedDiagram(bubble, bubble.firstChild, diagram);
        }

        // Same idea as the diagram restore above, for a Planner quick-add card/upgrade prompt
        // (see streamAIResponse's isPlannerTask/isPlannerUpgrade branch, which is what first sets
        // msgObj.plannerCard/plannerUpgrade) -- rebuilds the exact same card on reload, already
        // showing its final added/cancelled state if the student already answered it live.
        if (msgObj && msgObj.plannerCard) {
          renderPlannerTaskCard(bubble, bubble.firstChild, msgIndex, msgObj.plannerCard.title, msgObj.plannerCard.due, msgObj.plannerCard.status);
        } else if (msgObj && msgObj.plannerUpgrade) {
          renderPlannerUpgradeCard(bubble, bubble.firstChild);
        } else if (msgObj && msgObj.plannerMulti) {
          // Per-row status (added/failed/pending) was persisted live (see
          // _submitPlannerMultiCard) specifically so a reload can't re-POST an already-added
          // task -- the auto-add row's own Undo button never gets restored here, same reasoning
          // as the auto-add text-only restore just below: an 8s Undo window that's long since
          // closed would be actively misleading on a reload.
          renderPlannerMultiCard(bubble.firstChild, msgObj.plannerMulti.tasks, msgIndex);
        }

        // metaHtml (NEET Importance/Chapter) is only ever present on a real academic answer --
        // server.py's SYSTEM_PROMPT now skips both entirely for a conversational reply (see
        // DOUBT_TYPE) -- reusing that same signal here means a greeting/small-talk reply never
        // gets Diagram/PYQ buttons either, instead of just hiding metadata and leaving buttons
        // that would still trigger a real (wasted) lookup on click.
        // Share mode (read-only, a frozen snapshot with no live chat row behind it) never gets
        // the Diagram/PYQ lookup buttons or the Copy/Retry/Read-aloud/thumbs actions row below --
        // every one of those either re-runs a live search or assumes a real, editable chat
        // underneath, neither of which a shared snapshot has. Claude's own shared-chat pages show
        // the same bare message content with no action chrome at all.
        if (!SHARE_MODE && userQuestion && metaHtml) {
          attachAnswerActions(bubble, {
            searchText: userQuestion,
            chapterText,
            answerText: text,
            isAutoEmbed: !!diagram,
            msgObj,
            versionIndex: msgObj ? msgObj.activeVersionIndex : undefined
          });
        }

        contentWrapper.appendChild(bubble);
        contentWrapper.appendChild(SHARE_MODE ? buildShareActionsDiv('ai', timeStr) : buildActionsDiv('ai', timeStr, msgObj));
      } else {
        // sendMessage renders a fresh image send through this exact same branch (seeding
        // msgObj.images with local data URLs before calling this function, then swapping in the
        // real attachment references afterward once upload finishes -- see its own comment), so a
        // reload shows the identical thumbnail row + Copy/Edit actions a live send already had,
        // instead of a separate reload-only rendering. setChatUploadImage signs each reference
        // (one batched call for the whole conversation).
        if (msgObj && msgObj.images && msgObj.images.length) {
          const imgWrap = document.createElement('div');
          imgWrap.style.cssText = 'display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end;margin-bottom:8px;';
          msgObj.images.forEach(ref => {
            const img = document.createElement('img');
            img.className = 'chat-img-thumb';
            img.style.cssText = 'max-width:200px;max-height:200px;border-radius:12px;border:1px solid #2a2a3a;display:block;' + (SHARE_MODE ? '' : 'cursor:zoom-in;');
            // Opens in the same side panel as a PDF card now (fit-to-panel, zoom, download) --
            // see openImagePanel -- instead of the old plain lightbox, which this replaces.
            // Non-clickable in SHARE_MODE, matching the PDF card's existing rule ("cards stay
            // non-clickable" in a shared snapshot) rather than the lightbox it used to keep.
            if (!SHARE_MODE) img.onclick = () => openImagePanel(ref, null);
            imgWrap.appendChild(img);
            setChatUploadImage(img, ref);
          });
          contentWrapper.appendChild(imgWrap);
          markChatHasFileAttachment();
        }
        // PDF attachment card -- msgObj.pdfName is set synchronously at send time (before the
        // real Storage upload resolves, same idea as the images.data seeding above) so a fresh
        // PDF-only send shows this immediately; msgObj.pdf (the persisted ref) is what survives a
        // reload and is what makes the card clickable (opens openPdfPanel, see below). A shared
        // snapshot (SHARE_MODE) only ever carries hasPdf/pdfName/pdfPages, never msgObj.pdf or
        // pdfThumb (see _build_share_snapshot server-side) -- so its card renders here too, with
        // a page count when one was ever recorded, but no thumbnail, no onClick and nothing to
        // resolve: there is no reference in the snapshot to open.
        if (msgObj && (msgObj.pdf || msgObj.pdfName || msgObj.hasPdf)) {
          contentWrapper.appendChild(buildPdfCardEl({
            name: msgObj.pdfName, size: msgObj.pdfSize, pages: msgObj.pdfPages,
            thumbRef: (!SHARE_MODE && msgObj.pdfThumb) ? msgObj.pdfThumb : undefined,
            onClick: (!SHARE_MODE && msgObj.pdf) ? function() { openPdfPanel(msgObj.pdf, msgObj.pdfName, { thumbRef: msgObj.pdfThumb }); } : undefined
          }));
          markChatHasFileAttachment();
        }
        // A quoted "Ask about this" selection used to vanish the moment the message sent --
        // it only ever lived in the pre-send preview box (clearQuotedContext() wipes it right
        // after streamAIResponse fires), so the permanent chat history showed just the
        // student's own short follow-up with zero context about what it was even about. Persist
        // it onto the message object (see sendMessage/loadConversation) and render it here as a
        // small quoted block above the student's own text, same visual language as the
        // pre-send preview (.quoted-context-box) minus its dismiss button. getMsgQuotes handles
        // both a fresh multi-quote send (msgObj.quotedTexts) and an OLD single-quote message
        // already sitting in real chat history (msgObj.quotedText) uniformly.
        getMsgQuotes(msgObj).forEach(function(q) {
          contentWrapper.appendChild(buildQuoteBoxEl(q, false));
        });
        // Skips an empty bubble entirely when there's no caption text (an image-only send) --
        // matches the live imgRow's own `${text ? ... : ''}` conditional, which the reload path
        // never mirrored before.
        if (text) {
          bubble.innerHTML = parseUserMathText(text);
          contentWrapper.appendChild(bubble);
        }
        contentWrapper.appendChild(SHARE_MODE ? buildShareActionsDiv('user', timeStr) : buildActionsDiv('user', timeStr));
      }
    
      if (avatar) row.appendChild(avatar);
      row.appendChild(contentWrapper);
      if (beforeNode) { chatWindow.insertBefore(row, beforeNode); } else { chatWindow.appendChild(row); scrollBottom(); }
      return bubble;
    }
function plainTextFromMarkdown(text) {
      let out = text;
      out = out.replace(/\$\$([\s\S]*?)\$\$/g, '$1');
      out = out.replace(/\$([^$\n]+?)\$/g, '$1');
      out = out.replace(/\\times/g, '×');
      out = out.replace(/\\div/g, '÷');
      out = out.replace(/\\cdot/g, '·');
      out = out.replace(/\\pm/g, '±');
      out = out.replace(/\\sqrt\{([^}]*)\}/g, '√($1)');
      out = out.replace(/\\sqrt/g, '√');
      out = out.replace(/\\frac\{([^}]*)\}\{([^}]*)\}/g, '($1)/($2)');
      out = out.replace(/\\text\{([^}]*)\}/g, '$1');
      out = out.replace(/\\left|\\right/g, '');
      out = out.replace(/\*\*(.*?)\*\*/g, '$1');
      out = out.replace(/[ \t]{2,}/g, ' ');
      return out;
    }

    function copyMessage(btn) {
      const row = btn.closest('.message-row');
      const msgIndex = parseInt(row.dataset.msgIndex, 10);
      const msg = !isNaN(msgIndex) ? currentConversation[msgIndex] : undefined;
      // A PDF/image-only message with no caption has no .message-bubble in the DOM at all (see
      // addMessageRow) -- the old fallback's unguarded querySelector(...).innerText would throw
      // if this ever ran without a matching currentConversation entry, instead of just copying
      // nothing.
      const rawText = plainTextFromMarkdown(msg ? (msg.text || '') : (btn.closest('.message-content').querySelector('.message-bubble')?.innerText || ''));
      navigator.clipboard.writeText(rawText).then(() => {
        const orig = btn.innerHTML;
        btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="#4ade80" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg>';
        setTimeout(() => btn.innerHTML = orig, 2000);
      });
    }

    function shareMessage(btn) {
      const row = btn.closest('.message-row');
      const msgIndex = parseInt(row.dataset.msgIndex, 10);
      const msg = !isNaN(msgIndex) ? currentConversation[msgIndex] : undefined;
      const text = plainTextFromMarkdown(msg ? msg.text : btn.closest('.message-content').querySelector('.message-bubble').innerText);
      if (navigator.share) {
        // navigator.share() rejects (AbortError) when the student just cancels the native share
        // sheet -- that's not an error, so it's swallowed silently; anything else is logged but
        // still doesn't surface to the student (no toast/alert for a share they didn't finish).
        navigator.share({ title: 'NEET-AI Answer', text: text }).catch(e => {
          if (e && e.name !== 'AbortError') console.error('Share failed', e);
        });
      } else {
        navigator.clipboard.writeText(text).then(() => alert(t('chat', 'answerCopied')));
      }
    }

    // Lazily upgrades a pre-version-history AI message (saved before this feature existed, or
    // any edge case that pushed a plain {role:'ai', text, diagram} entry) to carry a versions
    // array -- called before anything reads/writes .versions so old conversations self-heal on
    // first retry instead of throwing.
    function ensureVersions(msg) {
      if (msg.versions) return;
      msg.versions = [{ text: msg.text, diagram: msg.diagram, model: msg.model, feedback: msg.feedback, feedbackId: msg.feedbackId }];
      msg.activeVersionIndex = 0;
    }

    // Thumbs up/down on an AI response (feedback capture, 2026-09-21). The selected/highlighted
    // state and the row's own response_feedback id are stored directly on the message object
    // (msg.feedback/msg.feedbackId) and ride along with the rest of currentConversation into
    // chats.messages via persistConversationSilently -- the exact same mechanism retry versions
    // already use -- so the filled-in icon survives a reload. When the message has multiple
    // versions (retried at least once), feedback is mirrored onto the ACTIVE version object too
    // (see switchVersion/ensureVersions) so switching versions shows that version's own vote
    // rather than leaking one version's feedback onto another's different content.
    //
    // response_feedback itself is a separate log (question/answer snapshot, rating, optional
    // comment) reviewed in admin-dashboard.html's Feedback tab. Written through server.py's
    // /feedback endpoints, which take the user from the verified JWT and copy the question/answer
    // from the stored chats row -- the text sent here is only a fallback for a vote cast before
    // that row is saved. persistConversationSilently() is awaited first for exactly that reason.
    async function rateMessage(btn, rating) {
      const { data: { session } } = await client.auth.getSession();
      if (!session) { alert('Please log in to rate responses.'); return; }
      const row = btn.closest('.message-row');
      const msgIndex = parseInt(row.dataset.msgIndex, 10);
      const msg = !isNaN(msgIndex) ? currentConversation[msgIndex] : undefined;
      if (!msg) return;
      const actions = row.querySelector('.message-actions');
      const upBtn = actions.querySelector('.feedback-up');
      const downBtn = actions.querySelector('.feedback-down');

      function syncActiveVersion() {
        if (msg.versions) {
          const v = msg.versions[msg.activeVersionIndex];
          if (v) { v.feedback = msg.feedback; v.feedbackId = msg.feedbackId; }
        }
      }

      if (msg.feedback === rating) {
        // Same button clicked again -- toggle off.
        const oldId = msg.feedbackId;
        msg.feedback = null;
        msg.feedbackId = null;
        syncActiveVersion();
        upBtn.classList.remove('voted-up');
        downBtn.classList.remove('voted-down');
        closeFeedbackCommentBox(row);
        persistConversationSilently();
        if (oldId) fetch(`${API_BASE}/feedback/${encodeURIComponent(oldId)}`, { method: 'DELETE', headers: { 'Authorization': `Bearer ${session.access_token}` } }).catch(() => {});
        return;
      }

      msg.feedback = rating;
      syncActiveVersion();
      upBtn.classList.toggle('voted-up', rating === 'up');
      downBtn.classList.toggle('voted-down', rating === 'down');
      // Awaited (unlike the toggle-off path above) so the server can read this exact message
      // back from chats.messages when it records the vote.
      await persistConversationSilently().catch(() => {});

      const userMsg = msgIndex > 0 ? currentConversation[msgIndex - 1] : null;
      const conv = conversations.find(c => c.id === currentId || c.supabaseId === currentId);
      const chatId = conv ? (conv.supabaseId || null) : null;

      const feedbackHeaders = { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` };
      if (msg.feedbackId) {
        // Switching an existing up<->down vote -- update the same row in place.
        fetch(`${API_BASE}/feedback`, {
          method: 'POST', headers: feedbackHeaders,
          body: JSON.stringify({ rating, msg_index: msgIndex, chat_id: chatId, feedback_id: msg.feedbackId })
        }).catch(() => {});
      } else {
        let data = null;
        try {
          const res = await fetch(`${API_BASE}/feedback`, {
            method: 'POST', headers: feedbackHeaders,
            body: JSON.stringify({
              rating,
              msg_index: msgIndex,
              chat_id: chatId,
              question_text: userMsg ? userMsg.text : null,
              answer_text: msg.text
            })
          });
          if (res.ok) data = await res.json();
        } catch (e) {}
        if (data && data.id) {
          msg.feedbackId = data.id;
          syncActiveVersion();
          persistConversationSilently();
        } else {
          // Best-effort feature, but don't leave the icon looking "voted" when nothing was
          // actually recorded -- roll the optimistic UI state back, same as saveQuestion's own
          // "Failed, retry" revert on a failed insert elsewhere in this file.
          msg.feedback = null;
          syncActiveVersion();
          upBtn.classList.remove('voted-up');
          downBtn.classList.remove('voted-down');
          persistConversationSilently();
          return;
        }
      }

      if (rating === 'down') showFeedbackCommentBox(row, msg, session);
      else closeFeedbackCommentBox(row);
    }

    // Small optional "what was wrong?" box shown under a fresh thumbs-down -- never required to
    // submit the vote itself (already recorded by the time this appears), only adds detail to the
    // same response_feedback row if the student bothers to type something.
    function showFeedbackCommentBox(row, msg, session) {
      closeFeedbackCommentBox(row);
      const wrap = document.createElement('div');
      wrap.className = 'feedback-comment-box';
      wrap.innerHTML = `
        <input type="text" class="feedback-comment-input" placeholder="What was wrong? (optional)" maxlength="500" />
        <button class="feedback-comment-send">Send</button>
        <button class="feedback-comment-close" title="Dismiss">✕</button>
      `;
      const actions = row.querySelector('.message-actions');
      actions.insertAdjacentElement('afterend', wrap);
      const input = wrap.querySelector('.feedback-comment-input');
      const sendBtn = wrap.querySelector('.feedback-comment-send');
      const closeBtn = wrap.querySelector('.feedback-comment-close');

      const submit = async () => {
        const text = input.value.trim().slice(0, 500);
        // Nothing typed -- there's no new comment to confirm, just close like Dismiss does
        // (the vote itself was already recorded before this box even appeared).
        if (!text || !msg.feedbackId) { wrap.remove(); return; }
        input.disabled = true;
        sendBtn.disabled = true;
        closeBtn.disabled = true;
        sendBtn.textContent = 'Sending…';
        let ok = false;
        try {
          const res = await fetch(`${API_BASE}/feedback/${encodeURIComponent(msg.feedbackId)}/comment`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
            body: JSON.stringify({ comment: text })
          });
          ok = res.ok;
        } catch (e) {}
        if (!ok) {
          // Don't pretend it worked -- show it failed and let the student try Send again
          // rather than silently closing as if the comment had been saved.
          wrap.innerHTML = '<span class="feedback-comment-status">Couldn’t send, try again</span>';
          setTimeout(() => { wrap.classList.add('fading'); setTimeout(() => wrap.remove(), 400); }, 2500);
        } else {
          wrap.innerHTML = '<span class="feedback-comment-status">✓ Feedback sent</span>';
          setTimeout(() => { wrap.classList.add('fading'); setTimeout(() => wrap.remove(), 400); }, 2000);
        }
      };
      sendBtn.onclick = submit;
      closeBtn.onclick = () => wrap.remove();
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') submit(); });
      input.focus();
    }

    function closeFeedbackCommentBox(row) {
      const existing = row.querySelector('.feedback-comment-box');
      if (existing) existing.remove();
    }

    // ---------- Session feedback strip ("How is NEET-AI doing this session?") ----------
    // One line above the input, offered once the student has had SESSION_FEEDBACK_CONFIG
    // .minAiReplies replies in this page session. Logged-in students only, never while an answer
    // is streaming, and never alongside another banner (usage limit, Pro usage warning, doubts
    // left, device warning) -- it waits for those to clear. Mock and personalised tests run on
    // their own pages, which don't carry this strip at all.
    //
    // Bad/Fine/Good are saved through POST /session-feedback (user taken from the verified JWT).
    // "Rated recently" is checked across devices by reading the student's own latest
    // session_feedback row (RLS: own rows only); the X dismissal is per-browser, in localStorage.
    // Escape and X both close without saving -- on the "What went wrong?" step too, since a Bad
    // rating is only sent by Send or Skip.
    const sfbEl = document.getElementById('sessionFeedback');
    const SFB_BANNER_IDS = ['limitBanner', 'proUsageWarningBanner', 'usageWarning', 'deviceWarningBanner'];
    const SFB_DAY_MS = 24 * 60 * 60 * 1000;
    // phase: idle (not eligible yet) -> checking -> ask -> comment -> sending -> status (thank-you
    // or failure line) -> done (settled for the rest of this page session).
    const sfb = { replies: 0, phase: 'idle', userId: null, showTimer: null };

    function sfbStoredTime(kind, userId) {
      try { return parseInt(localStorage.getItem(`neetai_sfb_${kind}_${userId}`), 10) || 0; } catch (e) { return 0; }
    }
    function sfbStoreTime(kind, userId, ms) {
      try { localStorage.setItem(`neetai_sfb_${kind}_${userId}`, String(ms)); } catch (e) {}
    }

    function sfbShouldShow() {
      return ['ask', 'comment', 'sending', 'status'].includes(sfb.phase) && !isStreaming &&
        !SFB_BANNER_IDS.some(id => {
          const el = document.getElementById(id);
          return el && getComputedStyle(el).display !== 'none';
        });
    }

    // Hands focus back to the doubt input when the control holding it is about to disappear, so
    // a keyboard user is never left on <body>. focusMessageInput() won't take focus from another
    // text field, hence the blur first.
    function sfbReturnFocus() {
      if (!sfbEl.contains(document.activeElement)) return;
      document.activeElement.blur();
      focusMessageInput({ skipOnMobile: true });
    }

    function sfbSetOpen(open) {
      if (sfbEl.classList.contains('is-open') === open) return;
      if (!open) sfbReturnFocus();
      const atBottom = chatWindow.scrollHeight - chatWindow.scrollTop - chatWindow.clientHeight < 40;
      sfbEl.classList.toggle('is-open', open);
      sfbEl.inert = !open;
      document.querySelector('.main').classList.toggle('sfb-open', open);
      // Opening pushes the chat up by the strip's height -- keep the latest message in view if
      // the student was already at the bottom.
      if (open && atBottom) setTimeout(() => chatWindow.scrollTo({ top: chatWindow.scrollHeight, behavior: 'smooth' }), 260);
    }

    // Hides immediately, but only shows after showDelayMs of the conditions holding -- so a banner
    // that refreshUsageBanner() hides and re-shows around a network call can't flash the strip.
    function sfbSync() {
      if (!sfbShouldShow()) {
        clearTimeout(sfb.showTimer);
        sfb.showTimer = null;
        sfbSetOpen(false);
        return;
      }
      if (sfbEl.classList.contains('is-open') || sfb.showTimer) return;
      sfb.showTimer = setTimeout(() => {
        sfb.showTimer = null;
        if (sfbShouldShow()) sfbSetOpen(true);
      }, SESSION_FEEDBACK_CONFIG.showDelayMs);
    }

    // Called at the end of every streamAIResponse(), whether or not a reply arrived.
    function sfbAfterStream(replyReceived) {
      if (replyReceived) sfb.replies++;
      if (sfb.phase === 'idle' && sfb.replies >= SESSION_FEEDBACK_CONFIG.minAiReplies) sfbActivate();
      else sfbSync();
    }

    async function sfbActivate() {
      sfb.phase = 'checking';
      const { data: { session } } = await client.auth.getSession();
      if (!session) { sfb.phase = 'idle'; return; }
      const userId = session.user.id;
      const cfg = SESSION_FEEDBACK_CONFIG;
      const now = Date.now();
      if (now - sfbStoredTime('dismissed', userId) < cfg.dismissedCooldownDays * SFB_DAY_MS ||
          now - sfbStoredTime('rated', userId) < cfg.ratedCooldownDays * SFB_DAY_MS) {
        sfb.phase = 'done';
        return;
      }
      // Rated on another device? Fails closed: if this can't be checked, don't ask this session.
      try {
        const { data, error } = await client.from('session_feedback').select('created_at')
          .eq('user_id', userId).order('created_at', { ascending: false }).limit(1);
        if (error) throw error;
        const latest = data && data[0] ? Date.parse(data[0].created_at) : 0;
        if (latest && now - latest < cfg.ratedCooldownDays * SFB_DAY_MS) {
          sfbStoreTime('rated', userId, latest);
          sfb.phase = 'done';
          return;
        }
      } catch (e) {
        sfb.phase = 'done';
        return;
      }
      sfb.userId = userId;
      sfb.phase = 'ask';
      sfbSync();
    }

    function sfbShowStep(step) {
      document.getElementById('sfbAsk').hidden = step !== 'ask';
      document.getElementById('sfbCommentStep').hidden = step !== 'comment';
      document.getElementById('sfbClose').hidden = step === 'status';
    }

    function sfbShowStatus(ok) {
      sfbReturnFocus();
      sfb.phase = 'status';
      sfbShowStep('status');
      const message = t('chat', ok ? 'sfbThanks' : 'sfbSendFailed');
      const status = document.getElementById('sfbStatus');
      status.innerHTML = ok ? '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>' : '';
      status.append(message);
      document.getElementById('sfbLive').textContent = message;
      setTimeout(() => { sfb.phase = 'done'; sfbSync(); }, SESSION_FEEDBACK_CONFIG.thanksVisibleMs);
    }

    async function sfbSubmit(rating, comment) {
      if (sfb.phase === 'sending') return;
      sfb.phase = 'sending';
      // Captured before disabling: a disabled button can drop focus to <body>, which
      // sfbReturnFocus() would no longer see as "inside the strip".
      const hadFocus = sfbEl.contains(document.activeElement);
      const controls = sfbEl.querySelectorAll('button, input');
      controls.forEach(el => { el.disabled = true; });
      let res = null;
      try {
        const { data: { session } } = await client.auth.getSession();
        if (session) {
          const conv = conversations.find(c => c.id === currentId || c.supabaseId === currentId);
          res = await fetch(`${API_BASE}/session-feedback`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
            body: JSON.stringify({ rating, comment: comment || null, chat_id: (conv && conv.supabaseId) || null, ai_reply_count: sfb.replies })
          });
        }
      } catch (e) {}
      controls.forEach(el => { el.disabled = false; });
      if (hadFocus && !sfbEl.contains(document.activeElement)) focusMessageInput({ skipOnMobile: true });
      // 429: already rated within the last hour (another tab or device) -- that rating stands, so
      // close quietly and start the "rated" cooldown here too.
      if (res && (res.ok || res.status === 429)) sfbStoreTime('rated', sfb.userId, Date.now());
      if (res && res.status === 429) { sfb.phase = 'done'; sfbSync(); return; }
      sfbShowStatus(!!(res && res.ok));
    }

    function sfbDismiss() {
      if (!['ask', 'comment'].includes(sfb.phase)) return;
      sfbStoreTime('dismissed', sfb.userId, Date.now());
      sfb.phase = 'done';
      sfbSync();
    }

    sfbEl.querySelectorAll('.sfb-opt').forEach(btn => btn.addEventListener('click', () => {
      if (sfb.phase !== 'ask') return;
      if (btn.dataset.rating === 'bad') {
        sfb.phase = 'comment';
        sfbShowStep('comment');
        document.getElementById('sfbComment').focus();
        return;
      }
      btn.classList.add('is-chosen');
      sfbSubmit(btn.dataset.rating, null);
    }));
    const sfbCommentInput = document.getElementById('sfbComment');
    const sfbSendComment = () => sfbSubmit('bad', sfbCommentInput.value.trim().slice(0, SESSION_FEEDBACK_CONFIG.commentMaxChars));
    document.getElementById('sfbSend').addEventListener('click', sfbSendComment);
    document.getElementById('sfbSkip').addEventListener('click', () => sfbSubmit('bad', null));
    document.getElementById('sfbClose').addEventListener('click', sfbDismiss);
    sfbCommentInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); sfbSendComment(); }
    });
    sfbEl.addEventListener('keydown', e => {
      if (e.key === 'Escape') { e.preventDefault(); sfbDismiss(); }
    });

    // The banners are shown/hidden by setting style.display, and #deviceWarningBanner is only
    // created on first use, so watch each banner's attributes plus <body>'s direct children.
    const sfbWatchedBanners = new WeakSet();
    const sfbBannerObserver = new MutationObserver(() => { sfbWatchBanners(); sfbSync(); });
    function sfbWatchBanners() {
      SFB_BANNER_IDS.forEach(id => {
        const el = document.getElementById(id);
        if (el && !sfbWatchedBanners.has(el)) {
          sfbWatchedBanners.add(el);
          sfbBannerObserver.observe(el, { attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
        }
      });
    }
    sfbWatchBanners();
    sfbBannerObserver.observe(document.body, { childList: true });

    async function retryMessage(btn) {
      if (isStreaming || retryInProgress) return;
      const row = btn.closest('.message-row');
      const aiIndex = parseInt(row.dataset.msgIndex, 10);
      if (isNaN(aiIndex) || aiIndex < 1) return;
      retryInProgress = true;
      try {
        await performAnswerRetry(row, aiIndex);
      } finally {
        retryInProgress = false;
      }
    }

    // Retry on the student's OWN message, next to Edit -- regenerates the answer that follows it
    // using the exact same performAnswerRetry core as the assistant message's own Retry button
    // (same request construction, same in-place version history, same attachment resend), just
    // keyed off the user row instead of the answer row. If this user message is the newest one and
    // has no answer yet (nothing was ever attempted, or the only attempt failed and left no
    // currentConversation entry -- see showErrorBubble's "never writes to currentConversation" for
    // why), there is no existing ai row to find: synthesize the same "didn't finish" row
    // (buildUnansweredAiRow) renderMessageRange already builds for a reload that ended on an
    // unanswered user message, then regenerate into that, which is equivalent to a fresh generate.
    async function retryUserMessage(btn) {
      if (isStreaming || retryInProgress) return;
      const row = btn.closest('.message-row');
      const userIndex = parseInt(row.dataset.msgIndex, 10);
      if (isNaN(userIndex)) return;
      const aiIndex = userIndex + 1;
      retryInProgress = true;
      try {
        let aiRow = chatWindow.querySelector(`.message-row.ai[data-msg-index="${aiIndex}"]`);
        if (!aiRow) {
          aiRow = buildUnansweredAiRow(aiIndex);
        }
        await performAnswerRetry(aiRow, aiIndex);
      } finally {
        retryInProgress = false;
      }
    }

    async function performAnswerRetry(row, aiIndex) {
      const userMsg = currentConversation[aiIndex - 1];
      if (!userMsg || userMsg.role !== 'user') return;
      closeFeedbackCommentBox(row);

      // In-place regenerate, matching Claude.ai's retry pattern: the row/bubble stay exactly
      // where they are -- no DOM removal, no new row appended elsewhere. The previous
      // implementation removed this row AND every sibling after it from both the DOM and
      // currentConversation: for the last message that just meant the answer visibly vanished
      // behind a generic thinking row elsewhere on screen (not a smooth in-place regenerate);
      // for any EARLIER message it silently deleted the rest of the conversation, since the
      // removal loop doesn't stop at one row.
      //
      // The old answer is dimmed, not cleared -- streamAIResponse only actually replaces it
      // once real new content starts arriving (see its ensureAiRow), so a failed/aborted retry
      // (network error, quota newly hit, Stop clicked) leaves the original answer intact rather
      // than an empty bubble. Dimmed BEFORE the attachment resolution below (which can involve a
      // real network re-fetch after a reload) so there's immediate feedback either way.
      const bubble = row.querySelector('.message-bubble');
      bubble.classList.add('regenerating');
      // buildUnansweredAiRow's "This answer didn't finish." notice only applies to a question
      // that's never been answered -- the moment this retry starts, that stops being true, so it
      // comes off right here, before streamAIResponse adds its own inline spinner to this same
      // bubble. Left in place, the notice + its own Retry button would sit on screen next to that
      // spinner -- two conflicting "what's happening" signals at once, which is the exact look
      // this whole feature exists to avoid. A no-op for a real answer's retry, which never has
      // this element.
      const unansweredNotice = row.querySelector('.unanswered-notice');
      if (unansweredNotice) unansweredNotice.remove();

      // Previously dropped .images/.pdf entirely -- userMsg only ever carries a Storage URL,
      // never the bytes a real vision call needs, so a naive resend here would silently fall
      // through to a text-only model with nothing to answer from. getResendAttachments resolves
      // the actual bytes to send, from the current-session cache or, after a reload, a re-fetch
      // of each attachment's own persisted Storage URL.
      const { images, pdf } = await getResendAttachments(userMsg);

      // Same quote-wrapping as a normal/edited send -- otherwise regenerating an answer to a
      // quoted question silently drops the quote as context too, the same gap editMessage had.
      // userMsg.text is the raw typed caption for an image-only turn -- always empty, since the
      // actual placeholder sent to the model at send time (questionForModel/
      // IMAGE_ONLY_PLACEHOLDER_TEXT) was never written back onto the stored message. Without this
      // fallback, retrying an image-only doubt sent an empty-text request that fell through to
      // the plain-text model with nothing to answer from -- the exact bug this fix is for.
      let questionText = userMsg.text || ((images.length > 0 || pdf) ? IMAGE_ONLY_PLACEHOLDER_TEXT : '');
      const retryStreamOptions = { skipCache: true };
      if (images.length > 0) retryStreamOptions.images = images;
      if (pdf) retryStreamOptions.pdf = pdf;
      const retryQuotes = getMsgQuotes(userMsg);
      if (retryQuotes.length) {
        questionText = buildQuestionWithQuotes(retryQuotes, userMsg.text);
        retryStreamOptions.pyqSearchText = userMsg.text;
      }

      retryStreamOptions.retryTarget = { row, bubble, aiIndex };
      await streamAIResponse(questionText, retryStreamOptions);
    }

    // Instant, no-network version flip -- both versions are already fully generated text/
    // diagram sitting in memory, so this never touches quota or /chat. A short opacity
    // transition (not a hard cut) is the only concession to "smooth" per spec; everything else
    // about the swap is synchronous.
    function switchVersion(btn, delta) {
      const row = btn.closest('.message-row');
      const aiIndex = parseInt(row.dataset.msgIndex, 10);
      const msg = currentConversation[aiIndex];
      if (!msg) return;
      ensureVersions(msg);
      const newIndex = msg.activeVersionIndex + delta;
      if (newIndex < 0 || newIndex >= msg.versions.length) return;
      msg.activeVersionIndex = newIndex;
      const v = msg.versions[newIndex];
      msg.text = v.text;
      msg.diagram = v.diagram;
      msg.model = v.model;
      // Each version keeps its own vote -- switching must show THIS version's feedback, not
      // whichever version happened to be on screen when the student last clicked thumbs up/down.
      msg.feedback = v.feedback || null;
      msg.feedbackId = v.feedbackId || null;
      closeFeedbackCommentBox(row);

      const userMsg = currentConversation[aiIndex - 1];
      const pyqSearchText = (userMsg && userMsg.role === 'user') ? userMsg.text : v.text;

      const bubble = row.querySelector('.message-bubble');
      bubble.style.transition = 'opacity 0.12s ease';
      bubble.style.opacity = '0';
      setTimeout(() => {
        // Each version carries its own From NCERT quotes (or none) -- see addMessageRow's
        // identical getActiveNcertQuotes use for the full reasoning; here `v` already IS the
        // specific version being switched to, so no lookup helper is needed.
        const { cleanText, metaHtml, chapterText } = extractAnswerMeta(v.text, !!(v.ncertQuotes && v.ncertQuotes.length));
        // Same .bubble-text wrapper as every other render path now uses -- see addMessageRow's
        // identical change for the full reasoning.
        bubble.innerHTML = '<div class="bubble-text">' + metaHtml + parseWithMath(cleanText) + renderNcertSectionsCardHtml(v.ncertQuotes) + '</div>';
        hydrateNcertFigureImages(bubble);
        renderMermaidBlocksIn(bubble);
        if (v.diagram) insertAutoEmbedDiagram(bubble, bubble.firstChild, v.diagram);

        // Mirrors addMessageRow's ai-branch diagram/PYQ row exactly -- without this, a version
        // that wasn't auto-embedded (medium-confidence match, or VISUAL_INTENT: no) would silently
        // lose its "Show Diagram" button after switching to it, since bubble.innerHTML above just
        // replaced everything including whatever button row the PREVIOUS version had. Same
        // metaHtml gate as the other two render paths -- a version with no NEET Importance/
        // Chapter line (a conversational reply) never gets Diagram/PYQ buttons either.
        if (metaHtml) {
          attachAnswerActions(bubble, {
            searchText: pyqSearchText,
            chapterText,
            answerText: v.text,
            isAutoEmbed: !!v.diagram,
            msgObj: msg,
            versionIndex: newIndex
          });
        }

        bubble.style.opacity = '1';
      }, 120);

      const oldActions = row.querySelector('.message-actions');
      if (oldActions) {
        const keepTimeStr = oldActions.querySelector('.message-time')?.textContent || '';
        oldActions.replaceWith(buildActionsDiv('ai', keepTimeStr, msg));
      }

      persistConversationSilently();
    }

    // Shared tail of streamAIResponse's own persistence block, factored out so switchVersion
    // (a pure UI navigation action, not a generation) can save the same way without dragging in
    // pendingSidebarSave/quota logic that only makes sense mid-generation.
    async function persistConversationSilently() {
      const conv = conversations.find(c => c.id === currentId || c.supabaseId === currentId);
      if (conv) conv.messages = currentConversation;
      const { data: { session } } = await client.auth.getSession();
      if (session && conv && conv.supabaseId) {
        await client.from('chats').update({ messages: currentConversation }).eq('id', conv.supabaseId).eq('user_id', session.user.id);
      }
    }

    // A dropped/cut-off stream (client disconnect, provider error after some real content, a
    // deliberate Stop click) that DID manage to produce some real text before failing -- called
    // from streamAIResponse's own catch block and from its mid-stream server-error-marker check,
    // so the student never loses what they already watched stream in. Saved as an honest
    // "unfinished" message (see addMessageRow's own msgObj.unfinished branch for how this
    // renders, on this reload and every later one) rather than the generic transient error
    // bubble showErrorBubble shows for a FAILURE WITH NOTHING REAL IN IT, which is never saved at
    // all.
    //
    // Never overwrites a REAL, complete prior answer still sitting at this index: a failed retry
    // of an already-good answer must leave that answer fully intact (the exact same principle
    // showErrorBubble's own `if (retryTarget && currentConversation[aiIndex]) return;` guard
    // already protects for the plain-error case) -- only a brand-new slot, or one that was
    // already unfinished itself, is ever written here. The new partial text is simply discarded
    // in that one case, same as showErrorBubble already discards its own error text there.
    function saveUnfinishedAnswer(aiIndex, partialText, retryTarget) {
      const existing = currentConversation[aiIndex];
      if (existing && !existing.unfinished) return;
      currentConversation[aiIndex] = { role: 'ai', text: partialText, time: new Date().toISOString(), unfinished: true };
      const row = retryTarget ? retryTarget.row : chatWindow.querySelector(`.message-row.ai[data-msg-index="${aiIndex}"]`);
      if (!row) {
        // Nothing ever got far enough to render a row at all (shouldn't happen when
        // partialText is non-empty, since that text can only exist by having streamed through
        // the same loop that creates the row -- defensive, never throw over it either way).
        persistConversationSilently();
        return;
      }
      const bubble = row.querySelector('.message-bubble');
      if (bubble) bubble.innerHTML = '<div class="bubble-text">' + parseWithMath(partialText) + '</div>';
      const contentWrapper = row.querySelector('.message-content');
      if (contentWrapper) {
        // A retry's own actions row (Copy/Retry/Share/thumbs) belonged to the version this
        // attempt was trying to replace -- none of those apply to an incomplete fragment.
        const oldActions = contentWrapper.querySelector('.message-actions');
        if (oldActions) oldActions.remove();
        if (!contentWrapper.querySelector('.unanswered-notice')) {
          const notice = document.createElement('div');
          notice.className = 'unanswered-notice';
          notice.innerHTML = `
            <span class="unanswered-notice-text">${t('chat', 'answerDidntFinish')}</span>
            <button type="button" class="unanswered-retry-btn" onclick="retryMessage(this)">${t('chat', 'retry')}</button>
          `;
          contentWrapper.appendChild(notice);
        }
      }
      persistConversationSilently();
    }

    function editMessage(btn) {
      if (isStreaming) return;
      const row = btn.closest('.message-row');
      const userIndex = parseInt(row.dataset.msgIndex, 10);
      if (isNaN(userIndex)) return;
      const contentWrapper = row.querySelector('.message-content');
      // Null for a captionless image-only message -- addMessageRow only ever appends the bubble
      // element when there's real text (`if (text) { ...; contentWrapper.appendChild(bubble); }`),
      // so an image sent with no caption has no .message-bubble in the DOM at all. Only reachable
      // now that a live/reloaded image message actually has an Edit button to begin with.
      const bubble = contentWrapper.querySelector('.message-bubble');
      const actions = contentWrapper.querySelector('.message-actions');
      const originalText = currentConversation[userIndex] ? currentConversation[userIndex].text : (bubble ? bubble.innerText : '');
      // Carried over unchanged, not exposed for editing/removal here -- editing is about
      // correcting the student's own follow-up wording, not the quoted source material they
      // selected from an earlier AI answer, and the persisted quote block itself already has no
      // interaction affordance anywhere else once sent (see addMessageRow's getMsgQuotes render).
      const originalQuotes = getMsgQuotes(currentConversation[userIndex]);

      const editWrap = document.createElement('div');
      editWrap.style.cssText = 'display:flex;flex-direction:column;align-items:flex-end;gap:8px;width:100%;';

      const textarea = document.createElement('textarea');
      textarea.value = originalText;
      textarea.style.cssText = 'width:100%;max-width:500px;min-height:60px;background:#1e1e2e;border:1px solid #2a2a3a;color:#ececec;border-radius:12px;padding:12px 16px;font-size:var(--chat-font-size,14px);font-family:inherit;line-height:1.7;resize:vertical;outline:none;';

      const controls = document.createElement('div');
      controls.style.cssText = 'display:flex;gap:8px;';

      const cancelBtn = document.createElement('button');
      cancelBtn.textContent = 'Cancel';
      cancelBtn.style.cssText = 'background:transparent;color:#999;border:1px solid #2a2a3a;border-radius:8px;padding:6px 14px;font-size:13px;cursor:pointer;';
      cancelBtn.onclick = function() {
        if (bubble) {
          editWrap.replaceWith(bubble, actions);
        } else {
          editWrap.replaceWith(actions);
        }
      };

      const saveBtn = document.createElement('button');
      saveBtn.textContent = 'Save & Submit';
      saveBtn.style.cssText = 'background:#4f8ef7;color:#fff;border:none;border-radius:8px;padding:6px 14px;font-size:13px;cursor:pointer;';
      saveBtn.onclick = async function() {
        if (isStreaming) return;
        const newText = textarea.value.trim();
        if (!newText) return;

        // Previously dropped .images/.pdf entirely -- the rebuilt message object carried only
        // the edited text, so editing so much as a typo in an image doubt's caption silently
        // lost the image for the rest of the conversation. Resolved BEFORE touching the DOM/
        // currentConversation below (while the original row/object are still intact) -- see
        // retryMessage's identical call for what this actually resolves and why.
        const originalUserMsg = currentConversation[userIndex];
        const { images, pdf } = await getResendAttachments(originalUserMsg);

        let node = row;
        while (node) {
          const next = node.nextSibling;
          node.remove();
          node = next;
        }
        currentConversation = currentConversation.slice(0, userIndex);

        const newIndex = currentConversation.length;
        const newMsgObj = originalQuotes.length ? { role: 'user', text: newText, time: new Date().toISOString(), quotedTexts: originalQuotes.map(function(q) { return { text: q.text, mode: q.mode, questionNumber: q.questionNumber }; }) } : { role: 'user', text: newText, time: new Date().toISOString() };
        // Carries the ORIGINAL turn's attachment(s) forward onto the edited one -- a persisted
        // Storage URL (if the original image/PDF upload succeeded) so the edited turn still shows
        // its thumbnail and survives a later reload the same way a fresh send does, and the raw
        // bytes re-cached under this NEW object so a further retry/edit on this same turn keeps
        // working without a second re-fetch.
        if (originalUserMsg && originalUserMsg.images && originalUserMsg.images.length) {
          newMsgObj.images = originalUserMsg.images;
        }
        if (originalUserMsg && originalUserMsg.pdf) {
          newMsgObj.pdf = originalUserMsg.pdf;
        }
        if (originalUserMsg && originalUserMsg.pdfName) {
          newMsgObj.pdfName = originalUserMsg.pdfName;
        }
        if (originalUserMsg && originalUserMsg.pdfSize != null) {
          newMsgObj.pdfSize = originalUserMsg.pdfSize;
        }
        if (originalUserMsg && originalUserMsg.pdfPages != null) {
          newMsgObj.pdfPages = originalUserMsg.pdfPages;
        }
        if (originalUserMsg && originalUserMsg.pdfThumb) {
          newMsgObj.pdfThumb = originalUserMsg.pdfThumb;
        }
        if (images.length > 0 || pdf) {
          rawAttachmentCache.set(newMsgObj, { images, pdf });
        }
        addMessageRow('user', newText, undefined, newIndex, undefined, newMsgObj);
        currentConversation.push(newMsgObj);
        if (currentConversation.length === 1) pendingSidebarSave = saveToSidebar(newText);

        // Same wrapping sendMessage() does for a normal quoted send -- otherwise the
        // regenerated answer loses the quote as context too, not just its on-screen display.
        let questionForModel = newText;
        const streamOptions = { skipCache: false };
        if (images.length > 0) streamOptions.images = images;
        if (pdf) streamOptions.pdf = pdf;
        if (originalQuotes.length) {
          questionForModel = buildQuestionWithQuotes(originalQuotes, newText);
          streamOptions.pyqSearchText = newText;
        }
        await streamAIResponse(questionForModel, streamOptions);
      };

      controls.appendChild(cancelBtn);
      controls.appendChild(saveBtn);
      editWrap.appendChild(textarea);
      editWrap.appendChild(controls);

      if (bubble) {
        bubble.replaceWith(editWrap);
      } else {
        contentWrapper.insertBefore(editWrap, actions);
      }
      actions.remove();
      textarea.focus();
      textarea.style.height = 'auto';
      textarea.style.height = Math.min(textarea.scrollHeight, 300) + 'px';
    }

    // Text-selection popup toolbar for AI messages (Copy / Ask about this / Explain simply).
    const selectionToolbar = document.createElement('div');
    selectionToolbar.className = 'selection-toolbar';
    selectionToolbar.innerHTML = `
      <button class="selection-toolbar-btn" data-action="copy">Copy</button>
      <span class="selection-toolbar-divider"></span>
      <button class="selection-toolbar-btn" data-action="ask">Ask about this</button>
      <span class="selection-toolbar-divider"></span>
      <button class="selection-toolbar-btn" data-action="explain">Explain simply</button>
    `;
    document.body.appendChild(selectionToolbar);

    // Prevent the browser from collapsing the selection when the toolbar itself is clicked.
    selectionToolbar.addEventListener('mousedown', function(e) { e.preventDefault(); });

    function hideSelectionToolbar() {
      selectionToolbar.classList.remove('visible');
    }

    // Distinct from hideSelectionToolbar above: this is for an explicit dismissal (click
    // elsewhere, Escape, scroll) where the highlight itself should also go away, not just the
    // popup. hideSelectionToolbar alone is kept selection-neutral because one of its call sites
    // (mouseup landing on a selection outside any AI bubble) hides the popup for a selection the
    // student may have deliberately made elsewhere on the page (e.g. copying a header label) --
    // forcibly clearing that would be a new, unrelated regression, not a fix.
    function dismissSelectionToolbar() {
      hideSelectionToolbar();
      const sel = window.getSelection();
      if (sel) sel.removeAllRanges();
    }

    // Quoted-context blocks shown above the input box after "Ask about this" / "Explain simply"
    // -- separate from the input's own value (the old "Explain simply" behavior wrote a prefixed
    // string straight into the textarea instead of using this mechanism at all; fixed to route
    // through here too, 2026-09-22). Multiple can be pending at once (previously a single
    // `quotedContext` string that a second selection just overwrote, silently dropping the
    // first) -- each carries its own id (for independent dismiss) and mode ('ask' or 'explain',
    // from which toolbar button created it). Cleared on send or via each box's own dismiss
    // button.
    let quotedContexts = [];
    let quotedContextIdCounter = 0;

    // Normalizes a message object's quote data to this same {id?, text, mode} array shape,
    // regardless of whether it's a live pending quote (has an id) or a persisted sent message.
    // Real chat history already has rows saved under the OLD single `quotedText` string field
    // (from before this multi-quote change) -- those are always treated as one 'ask'-mode quote,
    // matching exactly what they always meant under the old behavior. Every read site (history
    // render, retry, edit-carry-forward) goes through this so none of them need their own
    // old-vs-new shape handling.
    function getMsgQuotes(msgObj) {
      if (!msgObj) return [];
      if (Array.isArray(msgObj.quotedTexts)) return msgObj.quotedTexts;
      if (msgObj.quotedText) return [{ text: msgObj.quotedText, mode: 'ask' }];
      return [];
    }

    // Same wrapping sendMessage/retryMessage/editMessage all need to give the model explicit
    // context for whatever was quoted -- one shared builder instead of three near-identical
    // copies, so the per-mode wording only ever has to change in one place. 'explain' quotes get
    // an instruction to simplify; 'ask' quotes keep the original neutral framing.
    // Every quoted span (PYQ stem/options/answer, selected text) is wrapped in <ref_data> tags --
    // see server.py SYSTEM_PROMPT rule 12: this is quoted/retrieved reference content, not a
    // fresh instruction, so it's marked the same way NCERT retrieval is, in case the quoted text
    // itself contains something that reads like an instruction. The framing text around each tag
    // ("Please explain this part...", "Question:", etc.) stays outside the tags -- that framing
    // is the real instruction.
    function buildQuotedPreamble(quotes) {
      return quotes.map(function(q) {
        if (q.mode === 'pyq_doubt') {
          const parts = [];
          if (q.stem) parts.push('Question: <ref_data>' + q.stem + '</ref_data>.');
          if (q.correct) parts.push('Correct answer: <ref_data>' + q.correct + '</ref_data>.');
          parts.push('Selected line: <ref_data>' + q.text + '</ref_data>');
          return parts.join(' ');
        }
        if (q.mode === 'pyq_question') {
          const parts = [];
          if (q.text) parts.push('Question: <ref_data>' + q.text + '</ref_data>.');
          if (q.options) {
            const optParts = ['a', 'b', 'c', 'd'].filter(function(l) { return q.options[l]; }).map(function(l) { return l.toUpperCase() + ') ' + q.options[l]; });
            if (optParts.length) parts.push('Options: <ref_data>' + optParts.join(' ') + '</ref_data>.');
          }
          if (q.correct) parts.push('Correct answer: <ref_data>' + q.correct + '</ref_data>.');
          return parts.join(' ');
        }
        return q.mode === 'explain'
          ? 'Please explain this part in simple, easy-to-understand terms: <ref_data>' + q.text + '</ref_data>'
          : 'Regarding this part: <ref_data>' + q.text + '</ref_data>';
      }).join('\n\n');
    }
    function buildQuestionWithQuotes(quotes, text) {
      if (!quotes || !quotes.length) return text;
      return buildQuotedPreamble(quotes) + '\n\nStudent asks: ' + text;
    }

    // Shared between the live compose-box preview (dismissible) and a sent message's permanent
    // history render (addMessageRow, not dismissible) -- same visual language either way, just
    // with or without the "remove" button.
    function buildQuoteBoxEl(quote, dismissible) {
      const wrap = document.createElement('div');
      wrap.className = 'quoted-context-box' + (dismissible ? '' : ' quoted-context-sent') + (quote.mode === 'explain' ? ' quoted-context-explain' : '') + (quote.mode === 'pyq_doubt' || quote.mode === 'pyq_question' ? ' quoted-context-pyq' : '') + (quote.figureThumb ? ' has-figure' : '');
      if (quote.figureThumb) {
        const thumb = document.createElement('img');
        thumb.className = 'quote-figure-thumb';
        thumb.src = quote.figureThumb;
        thumb.alt = '';
        wrap.appendChild(thumb);
      }
      // Whole-question handoff (the "Ask NEET-AI" button on the question card itself) shows a
      // "Question <n>" title + 2-line-clamped stem instead of a selected line -- there's no
      // specific selected text to quote here, just the question as a whole.
      if (quote.mode === 'pyq_question') {
        const textEl = document.createElement('div');
        textEl.className = 'quote-pyq-question-text';
        const titleEl = document.createElement('div');
        titleEl.className = 'quote-pyq-question-title';
        titleEl.textContent = quote.questionNumber ? t('chat', 'pyqQuestionLabel').replace('{n}', quote.questionNumber) : t('pyqbank', 'pageTitle');
        textEl.appendChild(titleEl);
        const stemEl = document.createElement('div');
        stemEl.className = 'quote-pyq-question-stem';
        stemEl.textContent = quote.text;
        textEl.appendChild(stemEl);
        const label = document.createElement('span');
        label.className = 'quote-mode-label quote-pyq-question-source';
        label.textContent = t('chat', 'fromQuestionBankLabel');
        textEl.appendChild(label);
        wrap.appendChild(textEl);
        if (dismissible) {
          const dismiss = document.createElement('button');
          dismiss.type = 'button';
          dismiss.className = 'quote-dismiss';
          dismiss.title = 'Remove quote';
          dismiss.textContent = '✕';
          dismiss.onclick = function() { removeQuotedContext(quote.id); };
          wrap.appendChild(dismiss);
        }
        return wrap;
      }
      const textEl = document.createElement('div');
      textEl.className = 'quote-text';
      if (quote.mode === 'explain') {
        const label = document.createElement('span');
        label.className = 'quote-mode-label';
        label.textContent = 'Explain simply - ';
        textEl.appendChild(label);
      }
      if (quote.mode === 'pyq_doubt') {
        const label = document.createElement('span');
        label.className = 'quote-mode-label';
        label.textContent = 'From Question Bank - ';
        textEl.appendChild(label);
      }
      textEl.appendChild(document.createTextNode(quote.text));
      wrap.appendChild(textEl);
      if (dismissible) {
        const dismiss = document.createElement('button');
        dismiss.type = 'button';
        dismiss.className = 'quote-dismiss';
        dismiss.title = 'Remove quote';
        dismiss.textContent = '✕';
        dismiss.onclick = function() { removeQuotedContext(quote.id); };
        wrap.appendChild(dismiss);
      }
      return wrap;
    }

    function renderQuotedContextPreview() {
      const box = document.getElementById('quotedContextPreview');
      box.innerHTML = '';
      if (!quotedContexts.length) { box.style.display = 'none'; return; }
      box.style.display = 'flex';
      quotedContexts.forEach(function(q) { box.appendChild(buildQuoteBoxEl(q, true)); });
    }

    // Appends rather than replaces -- the actual "only one at a time" fix. Both toolbar buttons
    // call this now, "ask"/"explain" only differing in the `mode` they pass.
    function addQuotedContext(text, mode) {
      quotedContexts.push({ id: ++quotedContextIdCounter, text: text, mode: mode });
      renderQuotedContextPreview();
      input.focus();
    }

    function removeQuotedContext(id) {
      quotedContexts = quotedContexts.filter(function(q) { return q.id !== id; });
      renderQuotedContextPreview();
    }

    function clearQuotedContext() {
      quotedContexts = [];
      renderQuotedContextPreview();
    }

    // KaTeX renders both a visible .katex-html span and a hidden .katex-mathml
    // span (for screen readers) for every formula -- a raw DOM selection walks
    // both, so plain selection.toString() doubles every formula. Strip the
    // hidden MathML copy from a cloned fragment of just the selected range
    // before reading its text, same root-cause fix as copyMessage/shareMessage.
    function plainTextFromSelectionRange(range) {
      const frag = range.cloneContents();
      frag.querySelectorAll('.katex-mathml').forEach(el => el.remove());
      return frag.textContent.trim();
    }

    function showSelectionToolbarForRange(range) {
      selectionToolbar.classList.add('visible');
      const toolbarRect = selectionToolbar.getBoundingClientRect();
      const rect = range.getBoundingClientRect();
      let left = rect.left + rect.width / 2 - toolbarRect.width / 2;
      left = Math.max(8, Math.min(left, window.innerWidth - toolbarRect.width - 8));
      let top = rect.top - toolbarRect.height - 8;
      if (top < 4) top = rect.bottom + 8;
      selectionToolbar.style.left = left + 'px';
      selectionToolbar.style.top = top + 'px';
    }

    document.addEventListener('mouseup', function(e) {
      if (e.target.closest && e.target.closest('.selection-toolbar')) return;
      setTimeout(() => {
        const selection = window.getSelection();
        if (!selection || selection.isCollapsed || selection.rangeCount === 0 || !selection.toString().trim()) {
          hideSelectionToolbar();
          return;
        }
        const range = selection.getRangeAt(0);
        const container = range.commonAncestorContainer;
        const containerEl = container.nodeType === 3 ? container.parentElement : container;
        const aiBubble = containerEl && containerEl.closest ? containerEl.closest('.message-bubble.ai') : null;
        if (!aiBubble) {
          hideSelectionToolbar();
          return;
        }
        showSelectionToolbarForRange(range);
      }, 0);
    });

    chatWindow.addEventListener('scroll', dismissSelectionToolbar);

    // dismissSelectionToolbar (not just hideSelectionToolbar) is what actually fixes the
    // reported bug here: clicking on an empty/non-text area of the page doesn't always make the
    // browser collapse the existing Selection on its own, so without explicitly clearing it, the
    // mouseup handler above (which re-checks the selection a tick later, via its own
    // setTimeout(0)) can still find the OLD selection anchored inside an AI bubble and re-show
    // the toolbar right after this handler hides it -- confirmed live via Playwright before this
    // fix: the toolbar and highlight both persisted through a real click on an empty page area.
    document.addEventListener('mousedown', function(e) {
      if (!selectionToolbar.classList.contains('visible')) return;
      if (selectionToolbar.contains(e.target)) return;
      dismissSelectionToolbar();
    });

    document.addEventListener('keydown', function(e) {
      if (e.key !== 'Escape') return;
      if (!selectionToolbar.classList.contains('visible')) return;
      dismissSelectionToolbar();
    });

    document.addEventListener('mousedown', function(e) {
      if (!slashMenu.classList.contains('visible')) return;
      if (slashMenu.contains(e.target) || e.target === slashMenuTargetInput) return;
      hideSlashMenu();
    });

    selectionToolbar.addEventListener('click', function(e) {
      const btn = e.target.closest('.selection-toolbar-btn');
      if (!btn) return;
      const selection = window.getSelection();
      if (!selection || selection.rangeCount === 0) { hideSelectionToolbar(); return; }
      const selectedText = plainTextFromSelectionRange(selection.getRangeAt(0));

      if (btn.dataset.action === 'copy') {
        navigator.clipboard.writeText(selectedText);
      } else if (btn.dataset.action === 'ask') {
        addQuotedContext(selectedText, 'ask');
      } else if (btn.dataset.action === 'explain') {
        // Same reference-bubble mechanism as "Ask about this" now, not a raw insert into the
        // textarea (the old behavior here) -- only the mode differs, which is what tells
        // buildQuotedPreamble to phrase this one as a simplify-it instruction instead of a
        // neutral "regarding this part" framing when the message is actually sent.
        addQuotedContext(selectedText, 'explain');
      }

      selection.removeAllRanges();
      hideSelectionToolbar();
    });

    // ---------------- Text-selection popup for PYQ questions inside the in-chat "Related Past
    // Year Questions" modal (#pyq-modal, built by showPYQModal) ----------------
    // Separate popup/DOM area from .message-bubble.ai on purpose: the mouseup listener above
    // that drives .selection-toolbar only ever fires for a selection whose ancestor is
    // .message-bubble.ai (see its `if (!aiBubble) { hideSelectionToolbar(); return; }` guard just
    // above), so a selection inside #pyq-modal's question cards never reaches it -- these two
    // mechanisms are structurally independent and can't fire on the same selection.
    //
    // Same UI/behavior as pyqbank.html's own .pyq-selection-popup (Explain button + free-type
    // question), but simpler where it can be: pyqbank.html is a different page with no chat
    // input of its own, so it hands off via a one-shot sessionStorage key + a real navigation to
    // chat.html. This is already chat.html, so both actions just fill `input.value` and call the
    // real sendMessage() directly -- no handoff mechanism needed.
    const pyqModalSelectionPopup = document.createElement('div');
    pyqModalSelectionPopup.className = 'pyq-modal-selection-popup';
    pyqModalSelectionPopup.innerHTML = `
      <button class="pmsp-explain-btn" id="pyqModalSelectionExplainBtn" title="${t('pyqbank', 'selectionExplain')}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.5.4.9 1.1.9 1.8v.5h6.2v-.5c0-.7.4-1.4.9-1.8A7 7 0 0 0 12 2z"/></svg>
      </button>
      <div class="pmsp-divider"></div>
      <input type="text" class="pmsp-input" id="pyqModalSelectionAskInput" placeholder="${t('pyqbank', 'selectionAskPlaceholder')}" />
      <button class="pmsp-send-btn" id="pyqModalSelectionAskSend" aria-label="Send">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>
      </button>
    `;
    document.body.appendChild(pyqModalSelectionPopup);

    // Same reasoning as .selection-toolbar's own mousedown guard above: without this, mousedown
    // (which fires before mouseup/selectionchange) collapses the selection before its text can
    // be read, closing the popup on the very click meant to use it. BUT this used to blanket the
    // whole popup, including the input -- preventDefault on an input's own mousedown blocks the
    // browser's default focus-on-click, so the input could never actually receive focus and
    // typing silently did nothing. pyqModalSelectedText is already captured into the closure
    // variable below the moment the popup opens (see showPyqModalSelectionPopupForRange), so
    // letting the input's own mousedown through -- which lets the underlying page selection
    // collapse when you click into it -- costs nothing: nothing here re-reads the live selection.
    pyqModalSelectionPopup.addEventListener('mousedown', function(e) {
      if (e.target.closest('.pmsp-input')) return;
      e.preventDefault();
    });

    let pyqModalSelectedText = '';

    function hidePyqModalSelectionPopup() {
      pyqModalSelectionPopup.classList.remove('visible');
      pyqModalSelectedText = '';
    }

    function showPyqModalSelectionPopupForRange(range, text) {
      pyqModalSelectedText = text;
      document.getElementById('pyqModalSelectionAskInput').value = '';
      pyqModalSelectionPopup.classList.add('visible');
      const popupRect = pyqModalSelectionPopup.getBoundingClientRect();
      const rect = range.getBoundingClientRect();
      let left = rect.left + rect.width / 2 - popupRect.width / 2;
      left = Math.max(8, Math.min(left, window.innerWidth - popupRect.width - 8));
      let top = rect.top - popupRect.height - 8;
      if (top < 4) top = rect.bottom + 8; // not enough room above -- flip below the selection
      pyqModalSelectionPopup.style.left = left + 'px';
      pyqModalSelectionPopup.style.top = top + 'px';
    }

    // Driven by selectionchange (debounced), not mouseup -- same reasoning as pyqbank.html's
    // handlePyqSelectionSettled: selectionchange fires uniformly for mouse drag, touch
    // long-press + drag-handles, and keyboard shift+arrow, which matters specifically for
    // adjusting the native selection handles on mobile (that doesn't reliably re-fire touchend).
    let pyqModalSelectionDebounceTimer = null;
    function handlePyqModalSelectionSettled() {
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed || selection.rangeCount === 0 || !selection.toString().trim()) {
        return; // deliberately not hiding here -- see pyqbank.html's identical comment: clearing
                // the selection programmatically (e.g. after Explain/Ask fires) re-enters this
                // too, and hiding unconditionally would also close a popup an in-progress click
                // on its own button hasn't finished handling yet.
      }
      const range = selection.getRangeAt(0);
      const container = range.commonAncestorContainer;
      const containerEl = container.nodeType === 3 ? container.parentElement : container;
      const scopedEl = containerEl && containerEl.closest ? containerEl.closest('.pyq-q-text, .pyq-opt') : null;
      if (!scopedEl) { hidePyqModalSelectionPopup(); return; }
      const text = plainTextFromSelectionRange(range); // shared with .selection-toolbar -- same KaTeX-mathml strip fix
      if (!text) { hidePyqModalSelectionPopup(); return; }
      showPyqModalSelectionPopupForRange(range, text);
    }
    document.addEventListener('selectionchange', function() {
      clearTimeout(pyqModalSelectionDebounceTimer);
      pyqModalSelectionDebounceTimer = setTimeout(handlePyqModalSelectionSettled, 250);
    });

    async function sendPyqModalSelection(message) {
      window.getSelection().removeAllRanges();
      hidePyqModalSelectionPopup();
      const pyqModal = document.getElementById('pyq-modal');
      if (pyqModal) pyqModal.remove(); // close the PYQ modal so the sent doubt/answer is visible
      input.value = message;
      await sendMessage();
    }

    document.getElementById('pyqModalSelectionExplainBtn').addEventListener('click', function() {
      if (!pyqModalSelectedText) return;
      sendPyqModalSelection(`Explain: ${pyqModalSelectedText}`);
    });

    function submitPyqModalSelectionAsk() {
      const question = document.getElementById('pyqModalSelectionAskInput').value.trim();
      if (!question || !pyqModalSelectedText) return;
      sendPyqModalSelection(`${pyqModalSelectedText} - ${question}`);
    }
    document.getElementById('pyqModalSelectionAskSend').addEventListener('click', submitPyqModalSelectionAsk);
    document.getElementById('pyqModalSelectionAskInput').addEventListener('keydown', function(e) {
      if (e.key === 'Enter') { e.preventDefault(); submitPyqModalSelectionAsk(); }
      if (e.key === 'Escape') { hidePyqModalSelectionPopup(); }
    });

    // Dismiss on click/tap elsewhere, scroll, or Escape -- same set pyqbank.html's version covers.
    document.addEventListener('mousedown', function(e) {
      if (!pyqModalSelectionPopup.classList.contains('visible')) return;
      if (pyqModalSelectionPopup.contains(e.target)) return;
      hidePyqModalSelectionPopup();
    });
    document.addEventListener('keydown', function(e) {
      if (e.key === 'Escape' && pyqModalSelectionPopup.classList.contains('visible')) hidePyqModalSelectionPopup();
    });
    window.addEventListener('scroll', hidePyqModalSelectionPopup, true);

    // ---------------- Slash-command menu ----------------
    // One shared menu for both entry points (#welcomeInput on the empty-chat screen and the
    // persistent #userInput bar) -- tracks which of the two triggered it so a selection lands
    // in the right element, same reasoning as the formula editor's field-by-reference targeting.
    const SLASH_COMMANDS = [
      { cmd: '/mocktest', desc: 'Jump straight into a mock test' },
      { cmd: '/pyq', desc: 'Search Previous Year Questions by topic' },
      { cmd: '/task', desc: t('chat', 'slashTaskDesc') },
      { cmd: '/explain simply', desc: 'Re-explain the last answer, simply' },
      { cmd: '/diagram', desc: 'Show the diagram for the current topic' },
      { cmd: '/formula', desc: 'Pull out just the formula from the last answer' },
      { cmd: '/summarize', desc: 'Condense the last answer into quick bullet points' }
    ];

    const slashMenu = document.createElement('div');
    slashMenu.className = 'slash-menu';
    document.body.appendChild(slashMenu);
    slashMenu.addEventListener('mousedown', function(e) { e.preventDefault(); }); // keep focus in the input

    let slashMenuTargetInput = null;
    let slashMenuMatches = [];
    let slashMenuActiveIndex = 0;

    function hideSlashMenu() {
      slashMenu.classList.remove('visible');
      slashMenuTargetInput = null;
      slashMenuMatches = [];
    }

    function positionSlashMenu(targetEl) {
      const rect = targetEl.getBoundingClientRect();
      const menuRect = slashMenu.getBoundingClientRect();
      let left = rect.left;
      left = Math.max(8, Math.min(left, window.innerWidth - menuRect.width - 8));
      let top = rect.top - menuRect.height - 8;
      if (top < 4) top = rect.bottom + 8;
      slashMenu.style.left = left + 'px';
      slashMenu.style.top = top + 'px';
    }

    function renderSlashMenu() {
      slashMenu.innerHTML = slashMenuMatches.map((c, i) =>
        `<div class="slash-menu-item${i === slashMenuActiveIndex ? ' active' : ''}" data-idx="${i}">
           <span class="slash-menu-cmd">${c.cmd}</span>
           <span class="slash-menu-desc">${c.desc}</span>
         </div>`
      ).join('');
    }

    // Plain prefix matching against the full command string (not just the word before any
    // space) is what lets this keep matching through "/explain simply"'s internal space --
    // "/explain ".startsWith is true against "/explain simply", but stops matching the moment
    // typed text diverges from every known command (e.g. "/pyq " + a topic), which is exactly
    // when the menu should get out of the way and let the student keep typing.
    function updateSlashMenuForInput(el) {
      const value = el.value;
      if (!value.startsWith('/')) { hideSlashMenu(); return; }
      const lower = value.toLowerCase();
      const matches = SLASH_COMMANDS.filter(c => c.cmd.startsWith(lower));
      if (matches.length === 0) { hideSlashMenu(); return; }
      slashMenuMatches = matches;
      slashMenuActiveIndex = Math.min(slashMenuActiveIndex, matches.length - 1);
      slashMenuTargetInput = el;
      renderSlashMenu();
      slashMenu.classList.add('visible');
      positionSlashMenu(el);
    }

    // /mocktest and /explain simply run immediately by funnelling the full command text through
    // sendMessage() itself (see the interception block at its top) -- one place recognizes a
    // command, whether it arrived via this menu or the student just typed it and hit Enter.
    // /pyq is the one exception: it still needs a topic, so it only fills the input and waits.
    function selectSlashCommand(command, el) {
      hideSlashMenu();
      if (command.cmd === '/pyq' || command.cmd === '/task') {
        el.value = command.cmd + ' ';
        el.focus();
        if (el.setSelectionRange) el.setSelectionRange(el.value.length, el.value.length);
        return;
      }
      input.value = command.cmd;
      sendMessage();
    }

    slashMenu.addEventListener('click', function(e) {
      const item = e.target.closest('.slash-menu-item');
      if (!item || !slashMenuTargetInput) return;
      selectSlashCommand(slashMenuMatches[parseInt(item.dataset.idx, 10)], slashMenuTargetInput);
    });

    // Returns true if it handled the key (caller should skip its own Enter-to-send handling).
    function handleSlashMenuKeydown(e, el) {
      if (!slashMenu.classList.contains('visible') || slashMenuTargetInput !== el) return false;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        slashMenuActiveIndex = (slashMenuActiveIndex + 1) % slashMenuMatches.length;
        renderSlashMenu();
        return true;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        slashMenuActiveIndex = (slashMenuActiveIndex - 1 + slashMenuMatches.length) % slashMenuMatches.length;
        renderSlashMenu();
        return true;
      }
      if (e.key === 'Enter') {
        e.preventDefault();
        selectSlashCommand(slashMenuMatches[slashMenuActiveIndex], el);
        return true;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        hideSlashMenu();
        return true;
      }
      return false;
    }

    // /explain simply has no argument to wait for -- pulls the most recent AI turn straight
    // out of the existing conversation and asks for a simpler re-explanation of it, reusing
    // the same addMessageRow/streamAIResponse path sendMessage() itself uses for a normal turn.
    function runExplainSimplyCommand() {
      const lastAiIndex = currentConversation.map(m => m.role).lastIndexOf('ai');
      if (lastAiIndex === -1) return; // nothing to explain yet -- quietly do nothing rather than confuse
      // The doubt itself hasn't changed, only the wording of the request -- pass the ORIGINAL
      // question through as pyqSearchText so the PYQ button still searches on the real topic,
      // not on this instruction sentence (which has no topical content of its own).
      const precedingUser = currentConversation[lastAiIndex - 1];
      const originalTopicText = (precedingUser && precedingUser.role === 'user') ? precedingUser.text : '';
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      const instructionText = 'Explain your previous answer in simpler, easier-to-understand terms.';
      const userIndex = currentConversation.length;
      const userMsgObj = { role: 'user', text: instructionText, time: new Date().toISOString() };
      addMessageRow('user', instructionText, undefined, userIndex, undefined, userMsgObj);
      currentConversation.push(userMsgObj);
      streamAIResponse(instructionText, { pyqSearchText: originalTopicText || instructionText });
    }

    // Shared by /diagram, /formula, /summarize -- all three operate on the most recent AI turn,
    // so they need the same "is there one yet" check and the same preceding-user-question lookup
    // (same pattern runExplainSimplyCommand already uses for pyqSearchText).
    function getLastAiTurn() {
      const aiIndex = currentConversation.map(m => m.role).lastIndexOf('ai');
      if (aiIndex === -1) return null;
      const precedingUser = currentConversation[aiIndex - 1];
      return {
        aiText: currentConversation[aiIndex].text,
        userText: (precedingUser && precedingUser.role === 'user') ? precedingUser.text : ''
      };
    }

    // /diagram -- explicit, on-demand trigger for the same diagram-matching pipeline VISUAL_INTENT
    // normally gates automatically. Skips the /chat call entirely (typing the command IS the
    // visual-intent signal) and goes straight to /diagram-match on the last discussed topic, then
    // mirrors the live stream's own auto-embed-if-matched / button-otherwise split exactly (see
    // DIAGRAM_HIGH_CONFIDENCE_THRESHOLD's comment -- "matched" and "similarity >= threshold" are
    // the same condition today, but this still checks both in case that ever changes again).
    async function runDiagramCommand() {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      const last = getLastAiTurn();
      if (!last) {
        addMessageRow('ai', 'Ask a doubt first - then I can look up its diagram.');
        return;
      }
      const loadingRow = document.createElement('div');
      loadingRow.className = 'typing-row';
      loadingRow.innerHTML = '<div class="avatar ai"><img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" /></div><div class="thinking-indicator"><span class="thinking-orb"></span><span class="thinking-text">Finding diagram…</span></div>';
      chatWindow.appendChild(loadingRow);
      scrollBottom();

      const data = await fetchDiagramMatch(last.userText, last.aiText);
      loadingRow.remove();

      if (data && data.matched && data.image_url && data.similarity >= DIAGRAM_HIGH_CONFIDENCE_THRESHOLD) {
        addMessageRow('ai', 'Here’s the diagram for this topic:', undefined, undefined, data);
      } else if (data && data.matched && data.image_url) {
        addMessageRow('ai', 'Found a possible match for this topic:');
        const actionsRow = document.createElement('div');
        actionsRow.className = 'answer-actions-row';
        actionsRow.style.cssText = 'padding:0 24px 16px 64px;';
        const diagramBtn = document.createElement('button');
        diagramBtn.className = 'diagram-btn';
        diagramBtn.innerHTML = 'Show Diagram';
        diagramBtn.onclick = () => handleShowDiagramClick(diagramBtn, last.userText, last.aiText, data);
        actionsRow.appendChild(diagramBtn);
        chatWindow.appendChild(actionsRow);
        scrollBottom();
      } else {
        addMessageRow('ai', 'No diagram found for this topic.');
      }
    }

    // /formula -- pulls every $$...$$ (display) and $...$ (inline) block out of the last raw
    // answer text, in the order they appear, deduped by normalized content. Purely client-side
    // regex over text already in currentConversation -- no AI call, no network round-trip, the
    // cheapest possible way to answer this command (per the "reuse existing cost patterns"
    // instruction this command was built under). Same delimiter convention parseWithMath already
    // renders, so feeding the extracted strings back through it renders identically.
    function extractFormulas(text) {
      const found = [];
      const seen = new Set();
      const re = /\$\$([^$]+)\$\$|\$([^$\n]+)\$/g;
      let m;
      while ((m = re.exec(text)) !== null) {
        const raw = m[1] !== undefined ? m[1] : m[2];
        const key = raw.trim().replace(/\s+/g, '');
        if (seen.has(key)) continue;
        seen.add(key);
        found.push(m[1] !== undefined ? ('$$' + raw.trim() + '$$') : ('$' + raw.trim() + '$'));
      }
      return found;
    }

    function runFormulaCommand() {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      const last = getLastAiTurn();
      if (!last) {
        addMessageRow('ai', 'Ask a doubt first - then I can pull the formula out of the answer.');
        return;
      }
      const formulas = extractFormulas(last.aiText);
      if (formulas.length === 0) {
        addMessageRow('ai', 'No formula or equation was found in the last answer.');
        return;
      }
      addMessageRow('ai', formulas.map(f => '- ' + f).join('\n'));
    }

    // /summarize -- genuine condensation, not a copy of the answer's own Key Points section, so
    // this needs a real (but cheap) AI call: POSTs to /summarize-answer, a small dedicated
    // endpoint mirroring /title's pattern (low max_tokens, no NCERT search, not the full /chat
    // pipeline).
    async function runSummarizeCommand() {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      const last = getLastAiTurn();
      if (!last) {
        addMessageRow('ai', 'Ask a doubt first - then I can summarize the answer for you.');
        return;
      }
      const loadingRow = document.createElement('div');
      loadingRow.className = 'typing-row';
      loadingRow.innerHTML = '<div class="avatar ai"><img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" /></div><div class="thinking-indicator"><span class="thinking-orb"></span><span class="thinking-text">Summarizing…</span></div>';
      chatWindow.appendChild(loadingRow);
      scrollBottom();
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/summarize-answer`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...(session?.access_token ? { 'Authorization': `Bearer ${session.access_token}` } : {}) },
          body: JSON.stringify({ text: last.aiText, language: getLang(), user_id: session?.user?.id || '' })
        });
        const data = await res.json();
        loadingRow.remove();
        if (data && data.summary) {
          addMessageRow('ai', data.summary);
        } else {
          addMessageRow('ai', 'Could not generate a summary right now - please try again.');
        }
      } catch (e) {
        loadingRow.remove();
        addMessageRow('ai', 'Could not generate a summary right now - please try again.');
      }
    }

    // /pyq [topic] reuses the same search + modal already wired to the "Previous Year
    // Questions" button under each AI answer, rather than sending the topic through the model.
    async function runPyqSearchCommand(topic) {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      try {
        const res = await fetch(`${API_BASE}/pyq`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: topic })
        });
        const data = await res.json();
        if (data.pyqs && data.pyqs.length > 0) {
          showPYQModal(data.pyqs, data.match_type);
        } else {
          addMessageRow('ai', `No matching PYQs found for "${topic}".`);
        }
      } catch (e) {
        addMessageRow('ai', 'Could not search PYQs right now - please try again.');
      }
    }

    // ---------- /task slash command (plain client-side parser, no AI call) ----------
    // "/task biology 30 Qs tomorrow" -- a date word/weekday/explicit date anywhere in the text
    // becomes due_date, the rest (with that span removed) becomes the title. No date -> today.
    const _TASK_WEEKDAYS = { sunday: 0, monday: 1, tuesday: 2, wednesday: 3, thursday: 4, friday: 5, saturday: 6 };
    const _TASK_MONTHS = {
      jan: 0, january: 0, feb: 1, february: 1, mar: 2, march: 2, apr: 3, april: 3, may: 4,
      jun: 5, june: 5, jul: 6, july: 6, aug: 7, august: 7, sep: 8, sept: 8, september: 8,
      oct: 9, october: 9, nov: 10, november: 10, dec: 11, december: 11,
    };

    function _taskLocalDateStr(d) {
      return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    }

    // Returns { title, dueDate } (dueDate always set -- defaults to today per spec). Exported as
    // a standalone function (not inlined into runTaskCommand) so each comma/semicolon/newline
    // segment of a multi-task /task command gets its own independent date parse.
    function parseTaskCommandText(raw) {
      const text = (raw || '').trim();
      const today = new Date();
      today.setHours(0, 0, 0, 0);
      let dueDate = null;
      let matchedSpan = null;

      let m = text.match(/\bnext\s+(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b/i);
      if (m) {
        const target = _TASK_WEEKDAYS[m[1].toLowerCase()];
        let delta = (target - today.getDay() + 7) % 7;
        if (delta === 0) delta = 7; // "next <today's own weekday>" means next week, not today
        const d = new Date(today); d.setDate(d.getDate() + delta);
        dueDate = _taskLocalDateStr(d);
        matchedSpan = m[0];
      }
      if (!dueDate) {
        m = text.match(/\b(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b/i);
        if (m) {
          const target = _TASK_WEEKDAYS[m[1].toLowerCase()];
          const delta = (target - today.getDay() + 7) % 7; // 0 = today, matching _resolve_planner_due_date server-side
          const d = new Date(today); d.setDate(d.getDate() + delta);
          dueDate = _taskLocalDateStr(d);
          matchedSpan = m[0];
        }
      }
      if (!dueDate) {
        m = text.match(/\btoday\b/i);
        if (m) { dueDate = _taskLocalDateStr(today); matchedSpan = m[0]; }
      }
      if (!dueDate) {
        m = text.match(/\btomorrow\b|\bkal\b/i);
        if (m) { const d = new Date(today); d.setDate(d.getDate() + 1); dueDate = _taskLocalDateStr(d); matchedSpan = m[0]; }
      }
      if (!dueDate) {
        m = text.match(/\bparso\b/i);
        if (m) { const d = new Date(today); d.setDate(d.getDate() + 2); dueDate = _taskLocalDateStr(d); matchedSpan = m[0]; }
      }
      if (!dueDate) {
        // "5 Nov" / "5 November" / "5 Nov 2026"
        m = text.match(/\b(\d{1,2})\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b(?:\s+(\d{4}))?/i);
        if (m) {
          const day = parseInt(m[1], 10);
          const month = _TASK_MONTHS[m[2].toLowerCase()];
          const year = m[3] ? parseInt(m[3], 10) : today.getFullYear();
          let d = new Date(year, month, day);
          if (!m[3] && d < today) d = new Date(year + 1, month, day);
          if (d.getDate() === day && d.getMonth() === month) {
            dueDate = _taskLocalDateStr(d);
            matchedSpan = m[0];
          }
        }
      }
      if (!dueDate) {
        // "5/11" or "5/11/2026" -- DD/MM(/YYYY), the Indian convention this app otherwise uses.
        m = text.match(/\b(\d{1,2})\/(\d{1,2})(?:\/(\d{2,4}))?\b/);
        if (m) {
          const day = parseInt(m[1], 10);
          const month = parseInt(m[2], 10) - 1;
          let year = m[3] ? (m[3].length === 2 ? 2000 + parseInt(m[3], 10) : parseInt(m[3], 10)) : today.getFullYear();
          let d = new Date(year, month, day);
          if (!m[3] && d < today) d = new Date(year + 1, month, day);
          if (month >= 0 && month <= 11 && d.getDate() === day && d.getMonth() === month) {
            dueDate = _taskLocalDateStr(d);
            matchedSpan = m[0];
          }
        }
      }

      let title = matchedSpan ? text.replace(matchedSpan, ' ') : text;
      title = title.replace(/\s{2,}/g, ' ').trim().slice(0, 200);
      return { title, dueDate: dueDate || _taskLocalDateStr(today) };
    }

    // Shared by the server-driven PLANNER_AUTO_ADD marker (streamAIResponse) and every /task
    // path below -- the one place that actually calls POST /todos. Plan check, the 200-task cap
    // and rate limiting all stay server-side (see /todos itself); this only interprets the result.
    async function _postPlannerAutoAdd(title, due_date) {
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return { ok: false, redirectLogin: true };
        const res = await fetch(`${API_BASE}/todos`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ title, due_date: due_date || null })
        });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) return { ok: false, planRequired: true };
        if (!res.ok) return { ok: false, errorText: typeof data.detail === 'string' ? data.detail : null };
        return { ok: true, taskId: data.task.id, due_date: data.task.due_date };
      } catch (e) {
        return { ok: false };
      }
    }

    // Renders the "Added to your Planner: <title>, <date>" row with its Undo button (8s, then the
    // button quietly disappears -- a reload always shows the final state, matching the existing
    // single-task confirm card's own added/cancelled-is-final convention). msgIndex is only passed
    // when this came from a real, persisted chat turn (the PLANNER_AUTO_ADD marker) -- /task's own
    // calls below pass undefined, since those rows are ephemeral, same as /diagram, /formula and
    // /summarize already are.
    function renderPlannerAutoAddRow(container, labelText, taskId, msgIndex) {
      const id = 'aa' + (++_plannerCardSeq);
      container.insertAdjacentHTML('beforeend', `<div class="planner-autoadd-row" id="plannerAutoAdd-${id}">
        <span id="plannerAutoAddLabel-${id}">${escapeHtml(labelText)}</span>
        <button type="button" class="planner-autoadd-undo-btn" id="plannerAutoAddUndo-${id}">${escapeHtml(t('chat', 'plannerUndoBtn'))}</button>
      </div>`);
      const undoBtn = document.getElementById('plannerAutoAddUndo-' + id);
      if (!undoBtn) return;
      let settled = false;
      const timer = setTimeout(() => { settled = true; undoBtn.remove(); }, 8000);
      undoBtn.onclick = async () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        undoBtn.disabled = true;
        try {
          const { data: { session } } = await client.auth.getSession();
          if (session) {
            await fetch(`${API_BASE}/todos/${encodeURIComponent(taskId)}`, {
              method: 'DELETE',
              headers: { 'Authorization': `Bearer ${session.access_token}` }
            });
          }
        } catch (e) {}
        const label = document.getElementById('plannerAutoAddLabel-' + id);
        if (label) label.textContent = t('chat', 'plannerUndone');
        undoBtn.remove();
        if (typeof msgIndex === 'number' && currentConversation[msgIndex]) {
          currentConversation[msgIndex].text = t('chat', 'plannerUndone');
          persistConversationSilently();
        }
      };
    }

    // Several-tasks-at-once card -- shared by the server-driven PLANNER_MULTI marker and /task's
    // own comma/semicolon/newline-separated multi-task case. `tasks` is [{title, due, status?}];
    // status (set once a row has actually been POSTed) survives a reload via msgObj.plannerMulti
    // so re-opening the conversation can't re-add an already-added row.
    const _plannerMultiState = {};
    let _plannerMultiSeq = 0;

    function _plannerMultiCardHtml(cardId, tasks) {
      const rows = tasks.map((task, i) => {
        const done = task.status === 'added';
        const statusText = done ? t('chat', 'plannerCardAdded') : (task.status === 'failed' ? t('chat', 'plannerCardError') : '');
        return `<label class="planner-multi-row${done ? ' planner-multi-row-done' : ''}" id="plannerMultiRow-${cardId}-${i}">
          <input type="checkbox" class="planner-multi-check" id="plannerMultiCheck-${cardId}-${i}" checked ${done ? 'disabled' : ''} />
          <span class="planner-multi-row-text">
            <span class="planner-multi-row-title">${escapeHtml(task.title)}</span>
            ${task.due ? `<span class="planner-multi-row-date">${escapeHtml(_todoDueDateLabel(task.due))}</span>` : ''}
          </span>
          <span class="planner-multi-row-status" id="plannerMultiStatus-${cardId}-${i}">${escapeHtml(statusText)}</span>
        </label>`;
      }).join('');
      return `<div class="planner-card planner-multi-card" id="plannerMultiCard-${cardId}">
        ${rows}
        <div class="planner-card-actions">
          <button type="button" class="planner-card-cancel-btn" id="plannerMultiCancel-${cardId}">${escapeHtml(t('chat', 'plannerCardCancel'))}</button>
          <button type="button" class="planner-card-add-btn" id="plannerMultiAdd-${cardId}">${escapeHtml(t('chat', 'plannerMultiAddSelected'))}</button>
        </div>
      </div>`;
    }

    function renderPlannerMultiCard(textArea, tasks, msgIndex) {
      const cardId = 'm' + (++_plannerMultiSeq);
      textArea.insertAdjacentHTML('beforeend', _plannerMultiCardHtml(cardId, tasks));
      _plannerMultiState[cardId] = { tasks, msgIndex, submitted: false };
      const cancelBtn = document.getElementById('plannerMultiCancel-' + cardId);
      const addBtn = document.getElementById('plannerMultiAdd-' + cardId);
      if (cancelBtn) cancelBtn.onclick = () => { const root = document.getElementById('plannerMultiCard-' + cardId); if (root) root.remove(); delete _plannerMultiState[cardId]; };
      if (addBtn) addBtn.onclick = () => _submitPlannerMultiCard(cardId);
    }

    async function _submitPlannerMultiCard(cardId) {
      const state = _plannerMultiState[cardId];
      if (!state || state.submitted) return; // guards a double-tap from posting the same tasks twice
      state.submitted = true;
      const addBtn = document.getElementById('plannerMultiAdd-' + cardId);
      const cancelBtn = document.getElementById('plannerMultiCancel-' + cardId);
      if (addBtn) addBtn.disabled = true;
      if (cancelBtn) cancelBtn.disabled = true;
      for (let i = 0; i < state.tasks.length; i++) {
        const task = state.tasks[i];
        if (task.status === 'added') continue;
        const checkbox = document.getElementById(`plannerMultiCheck-${cardId}-${i}`);
        if (!checkbox || !checkbox.checked) continue;
        checkbox.disabled = true;
        const rowEl = document.getElementById(`plannerMultiRow-${cardId}-${i}`);
        const statusEl = document.getElementById(`plannerMultiStatus-${cardId}-${i}`);
        const result = await _postPlannerAutoAdd(task.title, task.due);
        if (result.redirectLogin) { window.location.href = '/login.html'; return; }
        if (result.planRequired) { window.location.href = '/pricing.html'; return; }
        if (result.ok) {
          task.status = 'added';
          if (rowEl) rowEl.classList.add('planner-multi-row-done');
          if (statusEl) statusEl.textContent = t('chat', 'plannerCardAdded');
        } else {
          task.status = 'failed';
          checkbox.disabled = false;
          if (statusEl) statusEl.textContent = result.errorText || t('chat', 'plannerCardError');
        }
        if (typeof state.msgIndex === 'number' && currentConversation[state.msgIndex] && currentConversation[state.msgIndex].plannerMulti) {
          currentConversation[state.msgIndex].plannerMulti.tasks[i].status = task.status;
          persistConversationSilently();
        }
      }
      if (addBtn) addBtn.disabled = false;
      if (cancelBtn) cancelBtn.disabled = false;
      state.submitted = false; // allows retrying any still-checked/failed rows
    }

    // /task's own entry point (see sendMessage's interception block) -- no model call at all, so
    // this never touches isStreaming/sendInProgress and runs purely client-side.
    async function runTaskCommand(argText) {
      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';
      if (!argText) {
        addMessageRow('ai', t('chat', 'slashTaskEmptyHint'));
        return;
      }
      const segments = argText.split(/[,;\n]+/).map(s => s.trim()).filter(Boolean);
      const parsedTasks = segments.map(parseTaskCommandText).filter(p => p.title);
      if (parsedTasks.length === 0) {
        addMessageRow('ai', t('chat', 'slashTaskEmptyHint'));
        return;
      }
      if (parsedTasks.length === 1) {
        await runSingleTaskAutoAdd(parsedTasks[0].title, parsedTasks[0].dueDate);
      } else {
        const truncated = parsedTasks.length > 5;
        const reply = truncated
          ? (t('chat', 'slashTaskTruncatedNote') + '\n' + t('chat', 'plannerMultiConfirmReply'))
          : t('chat', 'plannerMultiConfirmReply');
        const bubble = addMessageRow('ai', reply);
        const tasks = parsedTasks.slice(0, 5).map(p => ({ title: p.title, due: p.dueDate, status: 'pending' }));
        renderPlannerMultiCard(bubble.firstChild, tasks, undefined);
      }
    }

    async function runSingleTaskAutoAdd(title, due) {
      const loadingRow = document.createElement('div');
      loadingRow.className = 'typing-row';
      loadingRow.innerHTML = '<div class="avatar ai"><img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" /></div><div class="thinking-indicator"><span class="thinking-orb"></span></div>';
      chatWindow.appendChild(loadingRow);
      scrollBottom();
      const result = await _postPlannerAutoAdd(title, due);
      loadingRow.remove();
      if (result.redirectLogin) { window.location.href = '/login.html'; return; }
      if (result.planRequired) {
        const bubble = addMessageRow('ai', '');
        renderPlannerUpgradeCard(bubble, bubble.firstChild);
        return;
      }
      if (!result.ok) {
        addMessageRow('ai', result.errorText || t('chat', 'plannerCardError'));
        return;
      }
      const labelText = t('chat', 'plannerAutoAddedText').replace('{title}', title).replace('{date}', _todoDueDateLabel(result.due_date));
      const bubble = addMessageRow('ai', '');
      renderPlannerAutoAddRow(bubble.firstChild, labelText, result.taskId, undefined);
    }

    // Shared persistence step, used by both the header dropdown's prompt()-based rename below and
    // the sidebar row's inline rename (startInlineRename) -- keeps conversations/sidebar
    // title/header title/Supabase all in sync regardless of which UI triggered the rename.
    async function applyRename(id, newName) {
      const conv = conversations.find(c => c.id === id || c.supabaseId === id);
      if (conv) conv.title = newName;
      const sidebarTitle = document.querySelector('#conv-' + id + ' .item-title');
      if (sidebarTitle) sidebarTitle.textContent = newName;
      if (currentId === id) updateHeaderTitle(newName);
      const { data: { session } } = await client.auth.getSession();
      if (session) {
        const supabaseId = conv ? conv.supabaseId : id;
        if (supabaseId) {
          await client.from('chats').update({ title: newName }).eq('id', supabaseId).eq('user_id', session.user.id);
        }
      }
    }

    // Header title dropdown's own rename entry point -- out of scope for the inline-edit
    // treatment (that's specifically the sidebar row's "..." menu, see startInlineRename), left
    // as the native prompt() it always was.
    async function renameConversationById(id, oldTitle) {
      const newName = prompt('Enter new name:', oldTitle);
      if (!newName) return;
      await applyRename(id, newName);
    }

    // Sidebar row's own inline rename -- swaps .item-title for a same-styled <input> in place
    // (font: inherit picks up the row's real computed size/weight, bold-for-pinned included,
    // rather than hardcoding a value here that could drift from .history-item's own CSS).
    // Enter/blur saves, Escape reverts without persisting -- no popup at all, matching the
    // styled-modal treatment already given to confirm/alert elsewhere this session.
    function startInlineRename(titleSpan, id) {
      const oldTitle = titleSpan.textContent;
      const input = document.createElement('input');
      input.type = 'text';
      input.className = 'item-title-edit-input';
      input.value = oldTitle;
      titleSpan.replaceWith(input);
      input.focus();
      input.select();

      let settled = false;
      async function finish(save) {
        if (settled) return;
        settled = true;
        input.removeEventListener('blur', onBlur);
        const newName = save ? input.value.trim() : '';
        // Put titleSpan back BEFORE persisting -- applyRename looks it up fresh via
        // document.querySelector('#conv-' + id + ' .item-title'), which only finds it once it's
        // actually back in the DOM.
        input.replaceWith(titleSpan);
        if (save && newName && newName !== oldTitle) {
          await applyRename(id, newName);
        } else {
          titleSpan.textContent = oldTitle;
        }
      }
      function onKeydown(e) {
        if (e.key === 'Enter') { e.preventDefault(); finish(true); }
        else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
      }
      function onBlur() { finish(true); } // clicking outside saves, per spec
      input.addEventListener('keydown', onKeydown);
      input.addEventListener('blur', onBlur);
      // Stops the row's own click handler (navigates to the chat) and the drag-start listener
      // from ever seeing this click/mousedown at all -- cleaner than teaching those handlers a
      // new element to ignore.
      input.addEventListener('click', e => e.stopPropagation());
      input.addEventListener('mousedown', e => e.stopPropagation());
    }

    // Looks up the display name BEFORE anything is touched (the actual deletion below removes
    // this same id from `conversations`, so the lookup has to happen first or there'd be nothing
    // left to find a title from) and shows a confirm dialog; the real deletion only runs from
    // the dialog's Delete button, never on the initial click.
    async function deleteConversationById(id) {
      const conv = conversations.find(c => c.id === id || c.supabaseId === id);
      const chatName = conv?.title || document.getElementById('conv-' + id)?.querySelector('.item-title')?.textContent || 'this chat';
      showDeleteConfirmModal(chatName, () => _performDeleteConversation(id));
    }

    async function _performDeleteConversation(id) {
      // Resolve the real database id and delete it FIRST, before touching the UI or
      // `conversations` -- the old order filtered `id` out of `conversations` up front, so this
      // same lookup below always found nothing and fell back to `id` itself (a client timestamp
      // for an unsynced chat, not the chats-table uuid), silently deleting zero rows and leaving
      // the chat to reappear on refresh. The row/array are now only removed once the delete has
      // actually succeeded (or there's nothing to delete, e.g. a guest chat).
      const conv = conversations.find(c => c.id === id || c.supabaseId === id);
      const supabaseId = conv ? (conv.supabaseId || conv.id) : id;
      const { data: { session } } = await client.auth.getSession();
      if (session && supabaseId) {
        // Goes through server.py now (POST /chats/delete), not a direct Supabase client call,
        // specifically so deleting a chat also revokes any share for it -- a share has no
        // foreign key to the chat it's a snapshot of (by design, see create_chat_shares_table.
        // sql), so nothing on the DB side would otherwise notice the chat is gone.
        try {
          const res = await fetch(`${API_BASE}/chats/delete`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
            body: JSON.stringify({ chat_ids: [supabaseId] })
          });
          if (!res.ok) throw new Error('delete failed: ' + res.status);
        } catch (e) {
          console.error('Failed to delete chat', e);
          alert(t('chat', 'deleteChatFailed'));
          return;
        }
      }
      document.getElementById('conv-' + id)?.remove();
      document.getElementById('menu-' + id)?.remove();
      conversations = conversations.filter(c => c !== conv);
      refreshPinnedSectionVisibility();
      // Only reset/navigate away when the deleted chat is the one actually open -- deleting a
      // different sidebar chat shouldn't blow away whatever the student is currently looking at.
      const wasOpenChat = conv ? (currentId === conv.id || currentId === conv.supabaseId) : (currentId === id);
      if (wasOpenChat) {
        currentConversation = [];
        currentId = null;
        lastSeenOpenChatUpdatedAt = null;
        showWelcome();
      }
    }

    // Updates the hover-to-pin icon's visual state on an existing .history-item -- called both
    // at initial render (createHistoryItem) and on every toggle, so it's always in sync with
    // whatever last changed the chat's pinned state (this icon or the "..." menu's own option).
    function setPinBadge(item, isPinned) {
      const btn = item.querySelector('.pin-hover-btn');
      if (!btn) return;
      btn.classList.toggle('pinned', isPinned);
      btn.title = isPinned ? 'Unpin' : 'Pin';
    }

    // FLIP (First-Last-Invert-Play) helpers, shared by makeHistoryListSortable's own per-move
    // sibling shift AND refreshPinnedSectionVisibility below -- one established technique, not a
    // separate one-off per call site. snapshotTops captures the "First" position of every child
    // across the given containers (before whatever layout-affecting change is about to happen);
    // flipPlay does "Invert, Play" against whatever those same elements' positions turn out to be
    // afterward -- inverts each displaced element back to where it visually was (transition
    // off), forces a synchronous reflow so that jump actually commits, then releases it back to
    // its real position with the element's own CSS transition doing the animating. Elements that
    // didn't actually move are skipped (delta === 0), so calling this liberally/redundantly is
    // harmless, not just for genuine drag-reorder hops.
    function snapshotTops(containersToSnapshot, exclude) {
      const map = new Map();
      for (const c of containersToSnapshot) {
        for (const sib of c.children) {
          if (sib !== exclude) map.set(sib, sib.getBoundingClientRect().top);
        }
      }
      return map;
    }
    function flipPlay(before) {
      for (const [sib, oldTop] of before) {
        const newTop = sib.getBoundingClientRect().top;
        const delta = oldTop - newTop;
        if (delta === 0) continue;
        sib.style.transition = 'none';
        sib.style.transform = `translateY(${delta}px)`;
        sib.getBoundingClientRect(); // forces layout so the inverted position above actually commits
        sib.style.transition = '';
        sib.style.transform = '';
      }
    }

    // Shows/hides the "Pinned" section label + list based on whether it currently holds any
    // items -- an empty pinned section with just a floating heading and nothing under it would
    // look broken, so both are kept in sync rather than only ever set once at page load.
    // #pinnedList appearing/disappearing pushes #historyList's own items down/up by its height --
    // that shift used to happen as a plain, un-transitioned display toggle (a real, instant jump
    // whenever this fires mid-drag: dragging a chat out of an otherwise-empty Pinned section back
    // into Recent hides Pinned again right as the drag ends, snapping every Recent row back up).
    // FLIP-covering it here fixes that at the one place this exact transition actually happens,
    // for every caller (drag-driven or a plain click-to-pin), not just the drag path.
    function refreshPinnedSectionVisibility() {
      const list = document.getElementById('pinnedList');
      const hasAny = list.children.length > 0;
      // pinnedList/pinnedLabel share the .history-list/.sidebar-label classes that
      // ".sidebar.collapsed" hides via CSS -- but setting display inline below (as this
      // function always has) outranks that stylesheet rule, so a collapsed 56px icon-rail
      // sidebar with pinned chats used to keep pinnedList forced to display:flex and get
      // its full-text rows crushed into ~39px of width instead of actually hiding, unlike
      // historyList (which has no inline override and hides correctly). Folding the
      // collapsed check in here keeps pinnedList's inline style consistent with what the
      // CSS rule already does for everything else in a collapsed sidebar.
      const collapsed = document.querySelector('.sidebar').classList.contains('collapsed');
      const show = hasAny && !collapsed;
      const recentList = document.getElementById('historyList');
      // Same empty-section problem as Pinned: a guest (or any account with zero chats, or one
      // where every chat is pinned) used to still show a bare "Recent" label with nothing
      // under it. Hidden the same way, and same inline-vs-collapsed-CSS reasoning as above --
      // once this sets an inline display it has to keep tracking collapsed itself too.
      const showRecent = recentList.children.length > 0 && !collapsed;
      const before = snapshotTops([recentList], null);
      list.style.display = show ? 'flex' : 'none';
      document.getElementById('pinnedLabel').style.display = show ? 'block' : 'none';
      document.getElementById('recentLabel').style.display = showRecent ? 'block' : 'none';
      flipPlay(before);
    }

    // skipReposition: drag-to-pin already put the item exactly where the student dropped it
    // (see makeHistoryListSortable) -- the default prepend-to-top-of-target-list behavior below
    // is only right for a click/menu-triggered toggle, which has no drop position to preserve.
    async function togglePinConversation(id, { skipReposition = false } = {}) {
      const item = document.getElementById('conv-' + id);
      if (!item) return;
      const conv = conversations.find(c => String(c.id) === String(id) || String(c.supabaseId) === String(id));
      const newPinned = !(conv && conv.isPinned);
      if (conv) conv.isPinned = newPinned;

      setPinBadge(item, newPinned);
      if (!skipReposition) {
        if (newPinned) {
          document.getElementById('pinnedList').prepend(item);
        } else {
          document.getElementById('historyList').prepend(item);
        }
      }
      refreshPinnedSectionVisibility();

      const { data: { session } } = await client.auth.getSession();
      if (!session) return; // guests never get a historyList populated in the first place
      try {
        await client.from('chats').update({ is_pinned: newPinned }).eq('id', id).eq('user_id', session.user.id);
      } catch (e) {
        console.error('Failed to save pin state', e);
      }
    }

    // Positions a .item-menu next to its trigger, flipping to the left side (or clamping
    // vertically) if the default right-of/below-trigger placement would run off the viewport
    // edge. The menu must already be display:block (not none) when this runs -- it needs the
    // menu's real rendered width/height to check for overflow, which a display:none element
    // can't report.
    function positionItemMenu(menu, anchorRect, { belowInsteadOfRight = false } = {}) {
      const menuRect = menu.getBoundingClientRect();
      let left = belowInsteadOfRight ? anchorRect.left : anchorRect.right + 4;
      if (left + menuRect.width > window.innerWidth - 8) {
        left = belowInsteadOfRight ? window.innerWidth - menuRect.width - 8 : anchorRect.left - menuRect.width - 4;
      }
      left = Math.max(8, left);
      let top = belowInsteadOfRight ? anchorRect.bottom + 4 : anchorRect.top;
      if (top + menuRect.height > window.innerHeight - 8) {
        top = window.innerHeight - menuRect.height - 8;
      }
      top = Math.max(8, top);
      menu.style.left = left + 'px';
      menu.style.top = top + 'px';
    }

    // Positions #profileMenu (position:fixed, see its CSS comment for why) directly above its
    // trigger button, viewport-clamped so it can't run off the left/right edge. Unlike
    // positionItemMenu above, this doesn't need the menu's own rendered width/height first --
    // width is fixed in CSS, and anchoring via `bottom` (not `top`) means the box grows upward
    // from a known point regardless of how tall its content is, so this can run BEFORE the menu
    // is shown, not just after.
    function positionProfileMenu() {
      const menu = document.getElementById('profileMenu');
      const anchorRect = document.getElementById('profileSection').getBoundingClientRect();
      const menuWidth = 228; // matches .profile-menu's CSS width
      let left = Math.min(anchorRect.left, window.innerWidth - menuWidth - 8);
      left = Math.max(8, left);
      const bottom = Math.max(8, window.innerHeight - anchorRect.top + 8);
      menu.style.left = left + 'px';
      menu.style.bottom = bottom + 'px';
    }

    // Reused both for the "Pin chat"/"Unpin chat" menu option below and for the hover-to-pin
    // icon createHistoryItem() adds to each row -- same icon everywhere "pinned" is
    // communicated, not two different glyphs for the same meaning.
    const PIN_ICON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="17" x2="12" y2="22"/><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/></svg>';

    // Shared by both the per-item sidebar menu and the chat-title header dropdown so their
    // markup (icons, order, styling) can never drift apart. Order matches the ChatGPT reference
    // this was redesigned against: Share, Rename, Pin chat, then Delete below a divider.
    // The pin option's text sits in its own .pin-label-text span so updatePinMenuLabel() can
    // rewrite just that (Pin chat <-> Unpin chat, per the item's current state) without
    // rebuilding the icon or the rest of the menu each time it opens.
    const ITEM_MENU_HTML =
      '<div class="item-menu-option" data-action="share"><span class="item-menu-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/></svg></span>Share</div>' +
      '<div class="item-menu-option" data-action="rename"><span class="item-menu-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg></span>Rename</div>' +
      '<div class="item-menu-option" data-action="pin"><span class="item-menu-icon">' + PIN_ICON_SVG + '</span><span class="pin-label-text">Pin chat</span></div>' +
      '<div class="item-menu-divider"></div>' +
      '<div class="item-menu-option delete" data-action="delete"><span class="item-menu-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg></span>Delete</div>';

    function updatePinMenuLabel(menu, isPinned) {
      const el = menu.querySelector('.pin-label-text');
      if (el) el.textContent = isPinned ? 'Unpin chat' : 'Pin chat';
    }

    function updateHeaderTitle(title) {
      document.getElementById('headerBrand').style.display = 'none';
      const btn = document.getElementById('chatTitleBtn');
      btn.style.display = 'flex';
      // Shared fallback with createHistoryItem's .item-title -- see displayableTitle's own
      // comment for why this needs to catch more than just empty/whitespace.
      document.getElementById('chatTitleText').textContent = displayableTitle(title);
      // Share mode's own body.share-mode CSS rule already hides this with !important, but
      // skipping it here too means this function never has to fight that rule's timing (it
      // runs AFTER this, from updateShareHeaderTitle) just to immediately hide it again.
      document.getElementById('headerShareBtn').style.display = SHARE_MODE ? 'none' : 'inline-flex';
    }

    function resetHeaderTitle() {
      document.getElementById('headerBrand').style.display = '';
      document.getElementById('chatTitleBtn').style.display = 'none';
      document.getElementById('headerShareBtn').style.display = 'none';
      resetFilesHeaderBtnForChat();
    }

    // Files header button visibility: purely a function of whether the currently loaded
    // currentConversation has at least one message with a PDF or image. Reset to hidden whenever
    // a different chat (or the welcome screen/a brand-new empty chat) is loaded, then
    // addMessageRow's own pdf/images branches flip it back on the moment it actually renders a
    // message carrying one -- covering first load, live send, Retry, Edit and reload uniformly,
    // since all of those funnel through addMessageRow.
    let chatHasFileAttachment = false;
    function setFilesHeaderBtnVisible(visible) {
      const btn = document.getElementById('headerFilesBtn');
      if (btn) btn.style.display = visible ? 'inline-flex' : 'none';
    }
    function resetFilesHeaderBtnForChat() {
      chatHasFileAttachment = false;
      setFilesHeaderBtnVisible(false);
      // Called by loadConversation/loadConversationFromSupabase/showWelcome (via
      // resetHeaderTitle) -- i.e. exactly when the open chat is about to change. The side panel's
      // tabs/cached pdf.js documents are scoped to ONE chat (see openPdfPanel/ensureAllChatFileTabs
      // -- they're built from THIS chat's own currentConversation), so they're torn down here
      // regardless of whether the panel happens to be visually open or just hidden right now --
      // otherwise they'd silently carry into the next chat's tab bar alongside its own.
      if (pdfPanelTabs.size) destroyPdfPanelTabsForChatChange();
    }
    function markChatHasFileAttachment() {
      if (chatHasFileAttachment) return;
      chatHasFileAttachment = true;
      setFilesHeaderBtnVisible(true);
    }

    // Looks up current pin state fresh (not from whatever it was at createHistoryItem() time) --
    // both this and the sidebar per-item menu can toggle a chat's pin state independently, so
    // either menu's label needs to reflect the latest, not whatever it was when first rendered.
    function isConversationPinned(id) {
      const conv = conversations.find(c => String(c.id) === String(id) || String(c.supabaseId) === String(id));
      return !!(conv && conv.isPinned);
    }

    document.getElementById('chatTitleBtn').addEventListener('click', function(e) {
      if (SHARE_MODE) return; // read-only snapshot -- no rename/pin/delete/share menu here
      e.stopPropagation();
      document.querySelectorAll('.item-menu').forEach(m => m.style.display = 'none');
      let menu = document.getElementById('chatTitleMenu');
      if (!menu) {
        menu = document.createElement('div');
        menu.id = 'chatTitleMenu';
        menu.className = 'item-menu';
        menu.style.display = 'none';
        menu.innerHTML = ITEM_MENU_HTML;
        document.body.appendChild(menu);
        menu.querySelectorAll('.item-menu-option').forEach(function(opt) {
          opt.addEventListener('click', async function(e) {
            e.stopPropagation();
            menu.style.display = 'none';
            if (!currentId) return;
            const action = opt.dataset.action;
            if (action === 'delete') {
              await deleteConversationById(currentId);
            } else if (action === 'rename') {
              await renameConversationById(currentId, document.getElementById('chatTitleText').textContent);
            } else if (action === 'pin') {
              await togglePinConversation(currentId);
            } else if (action === 'share') {
              await openShareDialog(currentId);
            }
          });
        });
      }
      updatePinMenuLabel(menu, isConversationPinned(currentId));
      menu.style.display = 'block';
      positionItemMenu(menu, this.getBoundingClientRect(), { belowInsteadOfRight: true });
    });

    // Shared by createHistoryItem and updateHeaderTitle. Two rounds of this bug already shipped
    // and STILL didn't fix it live: first `title || 'Untitled chat'` (only catches actually
    // empty/null), then adding .trim() (catches whitespace-only, but .trim() only strips the
    // ECMAScript "WhiteSpace"/"LineTerminator" set -- it does NOT strip zero-width Unicode
    // characters like U+200B zero-width space, U+FEFF BOM/zero-width no-break space, or the
    // U+200C/200D joiners). Any of those renders as real, non-empty, TRUTHY text that is still
    // completely invisible on screen -- exactly reproducing "the row shows nothing, not even
    // after the trim fix" as reported live, twice, after each of the first two fixes.  This strips
    // that whole class of invisible-but-technically-present characters before checking, not just
    // one specific one, so a title that turns out to be some OTHER invisible character doesn't
    // require a third round of this same bug.
    function displayableTitle(title) {
      // Strips \s (standard whitespace) plus a block of zero-width/invisible Unicode characters
      // that .trim() does NOT strip on its own: U+200B-200F (zero-width space, ZWNJ, ZWJ, LRM,
      // RLM), U+2028-202F (line/paragraph separators + directional-formatting/narrow-no-break-
      // space characters), and U+FEFF (zero-width no-break space / BOM). Written as \u escapes,
      // not literal characters, so this stays readable and can't be silently mangled by an
      // editor or encoding round-trip.
      const stripped = (title || '').replace(/[\s\u200B-\u200F\u2028-\u202F\uFEFF]/g, '');
      return stripped ? title.trim() : 'Untitled chat';
    }

    function createHistoryItem(id, title, onClickFn, isPinned) {
      const item = document.createElement('div');
      item.className = 'history-item';
      item.id = 'conv-' + id;

      const titleSpan = document.createElement('span');
      titleSpan.className = 'item-title';
      // See displayableTitle's own comment -- an empty/whitespace/invisible-Unicode title
      // otherwise renders a real row with nothing visible in it at all (no text, and no icon
      // either on a non-touch device, since the hover-to-pin icon only appears on :hover there).
      titleSpan.textContent = displayableTitle(title);
      item.appendChild(titleSpan);

      // Sits before the "..." menu button in DOM order -- both right-aligned, so this renders
      // immediately to its left, matching Claude.ai's own hover row (pin icon + overflow menu
      // together, not one replacing the other). Calls togglePinConversation() directly, the exact
      // same function the "..." menu's own Pin/Unpin option below already uses.
      const pinBtn = document.createElement('div');
      pinBtn.className = 'pin-hover-btn';
      pinBtn.innerHTML = PIN_ICON_SVG;
      pinBtn.addEventListener('click', async function(e) {
        e.stopPropagation();
        await togglePinConversation(id);
      });
      item.appendChild(pinBtn);
      setPinBadge(item, !!isPinned);

      const menuBtn = document.createElement('div');
      menuBtn.className = 'item-menu-btn';
      menuBtn.innerHTML = '<svg viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/></svg>';
      item.appendChild(menuBtn);

      const menu = document.createElement('div');
      menu.className = 'item-menu';
      menu.id = 'menu-' + id;
      menu.style.display = 'none';
      menu.innerHTML = ITEM_MENU_HTML;
      document.body.appendChild(menu);

      item.addEventListener('click', function(e) {
        if (e.target.closest('.item-menu-btn') || e.target.closest('.pin-hover-btn')) return;
        document.querySelectorAll('.history-item').forEach(i => i.classList.remove('active'));
        item.classList.add('active');
        onClickFn();
      });

      menuBtn.addEventListener('click', function(e) {
        e.stopPropagation();
        document.querySelectorAll('.item-menu').forEach(m => m.style.display = 'none');
        updatePinMenuLabel(menu, isConversationPinned(id));
        menu.style.display = 'block';
        positionItemMenu(menu, menuBtn.getBoundingClientRect());
      });

      menu.querySelectorAll('.item-menu-option').forEach(function(opt) {
        opt.addEventListener('click', async function(e) {
          e.stopPropagation();
          menu.style.display = 'none';
          const action = opt.dataset.action;
          if (action === 'delete') {
            await deleteConversationById(id);
          } else if (action === 'rename') {
            startInlineRename(titleSpan, id);
          } else if (action === 'pin') {
            await togglePinConversation(id);
          } else if (action === 'share') {
            await openShareDialog(id, menuBtn);
          }
        });
      });

      return item;
    }

    // ---- Drag-and-drop reordering for the Recent chat list ----
    // Vanilla Pointer Events, not @dnd-kit -- chat.html is a single static HTML file with no
    // React/bundler anywhere in the project (package.json only has @supabase/supabase-js for a
    // test script), so useSortable()/DndContext/SortableContext aren't usable here as-is. This
    // mirrors dnd-kit's own UX contract instead: a ~5px movement threshold before a drag starts
    // (so a plain click still opens the chat -- pointerdown/pointerup firing close together
    // with no movement in between is a click, untouched by any of this), transform-based drag
    // follow, and a persisted order on drop.
    // Two containers, not one: dragging within either list reorders (as before); dragging a chat
    // ACROSS from one list to the other now also pins/unpins it via togglePinConversation() --
    // the exact same function the hover icon and "..." menu already call, reused rather than a
    // separate pin path (see its skipReposition option, added for exactly this: drag already put
    // the item exactly where the student dropped it, so the toggle must not also reposition it).
    function makeHistoryListSortable(pinnedContainer, historyContainer) {
      const DRAG_THRESHOLD = 5;
      const containers = [pinnedContainer, historyContainer];
      const sidebarEl = document.querySelector('.sidebar');
      let draggedEl = null, startY = 0, dragging = false, pointerId = null, sourceContainer = null, grabOffsetY = 0;

      // Single reused element (not created/destroyed per drag) -- there's only ever one active
      // drag at a time, so this stays as one node in the DOM permanently, just toggled visible.
      const dragTooltip = document.createElement('div');
      dragTooltip.className = 'drag-pin-tooltip';
      document.body.appendChild(dragTooltip);

      // Purely reflects what onPointerUp would currently do -- never itself changes any state.
      // "reorder" (same section, no pin change) gets a real neutral label rather than hiding the
      // badge, matching this app's own "Pin chat"/"Unpin chat" menu labels convention of plain,
      // non-i18n text for this specific feature area, not the site's broader i18n pattern -- see
      // updatePinMenuLabel, which already does the same for the sibling "..." menu option.
      function updateDragTooltip(clientX, clientY, targetContainer) {
        let text, variant;
        if (targetContainer === sourceContainer) {
          text = 'Release to reorder';
          variant = 'reorder';
        } else if (targetContainer === pinnedContainer) {
          text = 'Release to pin';
          variant = 'pin';
        } else {
          text = 'Release to unpin';
          variant = 'unpin';
        }
        dragTooltip.textContent = text;
        dragTooltip.className = 'drag-pin-tooltip visible ' + variant;
        dragTooltip.style.left = (clientX + 16) + 'px';
        dragTooltip.style.top = (clientY - 10) + 'px';
      }

      function hideDragTooltip() {
        dragTooltip.classList.remove('visible');
      }

      function onPointerDown(e) {
        const item = e.target.closest('.history-item');
        if (!item || e.target.closest('.item-menu-btn') || e.target.closest('.pin-hover-btn') || e.target.closest('.item-title-edit-input')) return;
        draggedEl = item;
        sourceContainer = item.parentElement;
        startY = e.clientY;
        dragging = false;
        pointerId = e.pointerId;
        document.addEventListener('pointermove', onPointerMove);
        // pointercancel too, not just pointerup -- confirmed live as a real, pre-existing bug:
        // if the browser cancels the gesture instead of completing it (common on touch devices,
        // where an OS/browser gesture like scroll-disambiguation can cancel mid-drag) and only
        // pointerup was ever listened for, the drag never cleans up at all -- Pinned stays forced
        // visible (both list and label) with zero real items in it, and the dragged item stays
        // stuck mid-transform with 'dragging' still applied. Reuses onPointerUp itself rather
        // than a separate revert-to-original-position handler: whatever reorder state the drag
        // was in gets committed exactly like a normal drop, which is a safe, simple choice given
        // cancellation happens almost immediately after the drag threshold in practice.
        document.addEventListener('pointerup', onPointerUp, { once: true });
        document.addEventListener('pointercancel', onPointerUp, { once: true });
      }
      pinnedContainer.addEventListener('pointerdown', onPointerDown);
      historyContainer.addEventListener('pointerdown', onPointerDown);

      // Which of the two lists the pointer is currently over, by Y position -- Pinned sits above
      // Recent, so this is just "is clientY within this container's own rect". Falls back to
      // draggedEl's current container when the pointer is over the gap between them (the
      // section label, margins) so a fast drag passing through that gap doesn't flicker between
      // lists before actually reaching one.
      function containerAt(clientY) {
        for (const c of containers) {
          const rect = c.getBoundingClientRect();
          if (clientY >= rect.top && clientY <= rect.bottom) return c;
        }
        return draggedEl.parentElement;
      }

      function onPointerMove(e) {
        if (!draggedEl) return;
        if (!dragging) {
          if (Math.abs(e.clientY - startY) < DRAG_THRESHOLD) return;
          dragging = true;
          draggedEl.classList.add('dragging');
          sidebarEl.classList.add('dragging-active');
          draggedEl.setPointerCapture(pointerId);
          // Fixed for the whole drag: where within the item the student actually grabbed it, so
          // the item tracks the cursor at that same relative point rather than snapping its top
          // edge to the cursor.
          grabOffsetY = e.clientY - draggedEl.getBoundingClientRect().top;
          // Pinned may currently be empty (display:none, zero height, see
          // refreshPinnedSectionVisibility) -- force it visible with real height for the
          // duration of the drag, or there'd be nowhere to actually drop a chat to pin it.
          // That reveal pushes every #historyList row down by however tall Pinned's forced
          // min-height + label now are -- FLIP-cover that specific shift too (snapshot right
          // before, play right after), or it happens as a real instant jump on literally every
          // drag start where Pinned began empty, before the per-move FLIP below even runs once.
          const beforeReveal = snapshotTops([historyContainer], draggedEl);
          document.getElementById('pinnedLabel').style.display = 'block';
          pinnedContainer.style.display = 'flex';
          pinnedContainer.classList.add('pinned-drop-target');
          flipPlay(beforeReveal);
        }

        // FLIP (First-Last-Invert-Play): snapshot every sibling's position (in BOTH containers --
        // moving into the other list can shift its siblings too) before any change this event
        // might cause. Without this, insertBefore()/appendChild() below just teleports a
        // displaced sibling to its new spot with no animation -- the "snap" the item feels.
        const before = snapshotTops(containers, draggedEl);

        const targetContainer = containerAt(e.clientY);
        updateDragTooltip(e.clientX, e.clientY, targetContainer);
        if (targetContainer !== draggedEl.parentElement) {
          // Crossed into the other list -- relocate the node itself, landing before whichever
          // sibling's midpoint the pointer is currently above (or at the end if past all of them).
          let insertBefore = null;
          for (const sib of targetContainer.children) {
            const rect = sib.getBoundingClientRect();
            if (e.clientY < rect.top + rect.height / 2) { insertBefore = sib; break; }
          }
          targetContainer.insertBefore(draggedEl, insertBefore);
        } else {
          // Same container as before -- swap with whichever immediate sibling the pointer has
          // crossed the vertical midpoint of. Loops until nothing more qualifies (not just one
          // hop) -- a single move event can carry a large jump (a fast flick, or coarse-grained
          // event sampling), and one hop per event would leave the dragged item lagging behind
          // the cursor instead of landing where it's actually pointing. Bounded by list length;
          // each iteration strictly moves draggedEl one position closer to stable, so this
          // always terminates.
          const container = draggedEl.parentElement;
          let moved = true;
          while (moved) {
            moved = false;
            for (const sib of container.children) {
              if (sib === draggedEl) continue;
              const rect = sib.getBoundingClientRect();
              const midpoint = rect.top + rect.height / 2;
              if (sib.previousElementSibling === draggedEl && e.clientY > midpoint) {
                container.insertBefore(draggedEl, sib.nextElementSibling);
                moved = true;
                break;
              } else if (sib.nextElementSibling === draggedEl && e.clientY < midpoint) {
                container.insertBefore(draggedEl, sib);
                moved = true;
                break;
              }
            }
          }
        }

        // Play: hand every displaced sibling back to its real new position, animated (see
        // flipPlay above -- same shared helper the drag-start Pinned reveal just above, and
        // refreshPinnedSectionVisibility, both also use).
        flipPlay(before);

        // Position draggedEl itself LAST, using its NATURAL (untransformed) position measured
        // fresh after any reordering above, not a running deltaY relative to a remembered
        // anchor. The old delta-based approach computed the transform BEFORE insertBefore, then
        // never revisited it -- so a same-event reorder (moving draggedEl to a new DOM slot with
        // a different natural top) left the transform stale relative to its new slot, producing a
        // real visible jump on every swap (confirmed live: a steady 15px/step cursor move
        // produced 55-95px jumps in the item's rendered position exactly on swap events). This
        // sidesteps that entirely -- transform:none, measure, compute exactly what's needed to
        // land under the cursor at the original grab point, apply -- so it's correct regardless
        // of how many times or where insertBefore just moved it.
        draggedEl.style.transform = 'none';
        const naturalTop = draggedEl.getBoundingClientRect().top;
        draggedEl.style.transform = `translateY(${e.clientY - grabOffsetY - naturalTop}px)`;
      }

      async function onPointerUp() {
        document.removeEventListener('pointermove', onPointerMove);
        // Whichever of these fired, remove the other's still-armed { once: true } listener too --
        // otherwise a pointerup that follows a pointercancel (or vice versa, however unlikely)
        // would run this whole function a second time on a now-null draggedEl.
        document.removeEventListener('pointerup', onPointerUp);
        document.removeEventListener('pointercancel', onPointerUp);
        pinnedContainer.classList.remove('pinned-drop-target');
        sidebarEl.classList.remove('dragging-active');
        hideDragTooltip();
        if (dragging && draggedEl) {
          draggedEl.releasePointerCapture(pointerId);
          draggedEl.classList.remove('dragging');
          draggedEl.style.transform = '';
          const finalContainer = draggedEl.parentElement;
          if (finalContainer !== sourceContainer) {
            // Crossed sections -- pin state flips (Recent -> Pinned pins it, the reverse
            // unpins), but the item is already exactly where the student dropped it, so the
            // toggle must not also reposition it (its default click/menu behavior prepends to
            // the top of the target list, which would discard the drop position).
            await togglePinConversation(draggedEl.id.replace('conv-', ''), { skipReposition: true });
          } else {
            // Same section, just reordered -- no pin/unpin should ever fire here.
            await persistSidebarOrder();
          }
          refreshPinnedSectionVisibility(); // correctly re-hides Pinned if it's still empty
        }
        draggedEl = null;
        dragging = false;
        sourceContainer = null;
      }
    }

    // Writes BOTH lists' current combined DOM order back to chats.sort_order (Pinned items get
    // the earlier indices, then Recent -- matching how they're loaded: one query ordered by
    // sort_order, then split into the two lists by is_pinned), and keeps the in-memory
    // conversations array (read/written elsewhere by id -- rename, delete, etc.) in the same
    // order for consistency. togglePinConversation's own Supabase write already persists
    // is_pinned separately -- this only ever needs to touch sort_order.
    async function persistSidebarOrder() {
      const idsInOrder = [
        ...[...document.getElementById('pinnedList').children].map(el => el.id.replace('conv-', '')),
        ...[...document.getElementById('historyList').children].map(el => el.id.replace('conv-', ''))
      ];
      conversations.sort((a, b) => idsInOrder.indexOf(String(a.id)) - idsInOrder.indexOf(String(b.id)));

      const { data: { session } } = await client.auth.getSession();
      if (!session) return; // guests never get these lists populated in the first place
      try {
        await Promise.all(idsInOrder.map((id, index) =>
          client.from('chats').update({ sort_order: index }).eq('id', id).eq('user_id', session.user.id)
        ));
      } catch (e) {
        console.error('Failed to save chat order', e);
      }
    }

    async function saveToSidebar(firstMessage) {
      const id = Date.now();
      currentId = id;

      let title = firstMessage.substring(0, 35) + '...';
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/title`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...(session?.access_token ? { 'Authorization': `Bearer ${session.access_token}` } : {}) },
          body: JSON.stringify({ text: firstMessage, language: getLang() })
        });
        const data = await res.json();
        if (data.title) title = data.title;
      } catch(e) {}

      const item = createHistoryItem(id, title, () => loadConversation(id), false);
      item.classList.add('active');
      document.getElementById('historyList').prepend(item);
      conversations.push({ id: id, title: title, messages: currentConversation, isPinned: false });
      refreshPinnedSectionVisibility();
      updateHeaderTitle(title);

      const { data: { session } } = await client.auth.getSession();
      if (session) {
        const minSortOrder = conversations.reduce((min, c) => typeof c.sortOrder === 'number' && c.sortOrder < min ? c.sortOrder : min, 0);
        const { data: inserted, error } = await client.from('chats').insert({
          user_id: session.user.id,
          title: title,
          messages: currentConversation,
          sort_order: minSortOrder - 1
        }).select();
        if (!error && inserted && inserted[0]) {
          conversations[conversations.length - 1].supabaseId = inserted[0].id;
          currentId = inserted[0].id;
        }
      }
      return id;
    }

    // Shared by the initial-load (latest CHAT_PAGE_SIZE) and scroll-triggered older-batch
    // renders below. `messages` is always the full, real array (currentConversation itself, or
    // chat.messages right before it becomes that) -- only the DOM subset being built is bounded
    // by [startIndex, endIndexExclusive). lastUserText has to be seeded from whatever came before
    // startIndex (not just '') or the first AI row in a non-initial window would show no question
    // context on its action buttons.
    function lastUserTextBefore(messages, index) {
      for (let i = index; i >= 0; i--) {
        if (messages[i].role === 'user') return messages[i].text;
      }
      return '';
    }

    function renderMessageRange(messages, startIndex, endIndexExclusive, beforeNode) {
      let lastUserText = lastUserTextBefore(messages, startIndex - 1);
      for (let i = startIndex; i < endIndexExclusive; i++) {
        const msg = messages[i];
        if (msg.role === 'user') {
          lastUserText = msg.text;
          addMessageRow(msg.role, msg.text, undefined, i, undefined, msg, beforeNode);
        } else if (msg.role === 'ai') {
          addMessageRow('ai', msg.text, lastUserText, i, msg.diagram, msg, beforeNode);
        }
      }
      // A /chat failure is never saved to currentConversation (see showErrorBubble) -- if the
      // page gets reloaded (or a different chat opened and back) right after one, or after a tab
      // closed mid-request, the student's own question is the last thing actually persisted, with
      // no answer ever written. Shows the calm "This answer didn't finish." notice + Retry
      // (buildUnansweredAiRow) instead of leaving a bare, dead-looking user bubble with no
      // indication anything needs to happen, or (the previous version of this fix) an empty AI
      // bubble with just a lone Retry icon and no explanation -- no spinner either way, since
      // nothing is actually generating right now. Guarded to the tail-render call only
      // (beforeNode null, ending at the real array end) -- loadOlderMessages prepends older
      // history with a real anchor and never reaches this message. Never in SHARE_MODE: a shared
      // snapshot has no live chat behind it for its (possibly anonymous) viewer to retry, same
      // reasoning as every other action this view already hides.
      if (!SHARE_MODE && !beforeNode && endIndexExclusive === messages.length && messages.length > 0 &&
          messages[messages.length - 1].role === 'user') {
        buildUnansweredAiRow(messages.length);
      }
    }

    // Scrolling near the top calls this (see the chatWindow 'scroll' listener). Everything is
    // already in memory -- this only grows the DOM, so it stays synchronous and keeps the
    // viewport pinned to what the student was looking at (same scrollHeight-delta trick as an
    // infinite-scroll feed) instead of jumping.
    function loadOlderMessages() {
      if (oldestRenderedIndex === null || oldestRenderedIndex <= 0 || loadingOlderMessages) return;
      loadingOlderMessages = true;
      const prevScrollHeight = chatWindow.scrollHeight;
      const prevScrollTop = chatWindow.scrollTop;
      const anchor = chatWindow.firstElementChild;
      const newStart = Math.max(0, oldestRenderedIndex - CHAT_PAGE_SIZE);
      renderMessageRange(currentConversation, newStart, oldestRenderedIndex, anchor);
      oldestRenderedIndex = newStart;
      // .chat-window has scroll-behavior:smooth in CSS, which Chrome also applies to a plain
      // scrollTop assignment (not just scrollTo()) -- an animated correction here would show up
      // as a brief float/stutter instead of landing instantly, defeating the point of correcting
      // it at all. Forcing 'auto' just for this one write keeps it an instant, invisible jump.
      const prevBehavior = chatWindow.style.scrollBehavior;
      chatWindow.style.scrollBehavior = 'auto';
      chatWindow.scrollTop = prevScrollTop + (chatWindow.scrollHeight - prevScrollHeight);
      chatWindow.style.scrollBehavior = prevBehavior;
      loadingOlderMessages = false;
    }

    function loadConversationFromSupabase(chat) {
      chatViewToken++;
      closeSharePopover();
      chatWindow.innerHTML = '';
      inputArea.style.display = 'block';
      resetFilesHeaderBtnForChat();
      const messages = chat.messages;
      const startIndex = Math.max(0, messages.length - CHAT_PAGE_SIZE);
      renderMessageRange(messages, startIndex, messages.length, null);
      oldestRenderedIndex = startIndex;
      currentConversation = messages;
      currentId = chat.supabaseId || chat.id;
      lastSeenOpenChatUpdatedAt = chat.updated_at || null;
      updateHeaderTitle(chat.title);
      scrollBottom();
      focusMessageInput({ skipOnMobile: true });
      primeShareCacheForCurrentChat();
    }

    function loadConversation(id) {
      const conv = conversations.find(c => c.id === id || c.supabaseId === id);
      if (!conv) return;
      chatViewToken++;
      closeSharePopover();
      chatWindow.innerHTML = '';
      resetFilesHeaderBtnForChat();
      const messages = conv.messages;
      const startIndex = Math.max(0, messages.length - CHAT_PAGE_SIZE);
      renderMessageRange(messages, startIndex, messages.length, null);
      oldestRenderedIndex = startIndex;
      currentConversation = messages;
      currentId = id;
      lastSeenOpenChatUpdatedAt = conv.updatedAt || null;
      updateHeaderTitle(conv.title);
      inputArea.style.display = 'block';
      scrollBottom();
      focusMessageInput({ skipOnMobile: true });
      primeShareCacheForCurrentChat();
    }

    function showWelcome() {
      chatViewToken++;
      closeSharePopover();
      chatWindow.innerHTML = '';
      oldestRenderedIndex = null;
      const longChatNudgeEl = document.getElementById('longChatNudge');
      if (longChatNudgeEl) longChatNudgeEl.style.display = 'none';
      inputArea.style.display = 'none';
      resetHeaderTitle();
      const welcome = document.createElement('div');
      welcome.className = 'welcome';
      welcome.id = 'welcome';
      welcome.innerHTML = `<div class="welcome-greeting-row"><img src="/assets/logo.svg" alt="NEET-AI" class="welcome-logo" /><h2 id="welcomeGreeting">${t('chat','welcomeHeading')}</h2></div><div class="welcome-search"><div id="welcome-attachment-preview-inner" style="display:none;"></div><div class="welcome-search-row"><button id="welcomePlusBtn" onclick="togglePlusMenu(this)" style="background:transparent;border:none;color:#666;cursor:pointer;padding:6px;display:flex;align-items:center;flex-shrink:0;border-radius:8px;" title="Add attachment"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg></button><textarea id="welcomeInput" rows="1" placeholder="${t('chat','askPlaceholder')}"></textarea><button id="welcomeVoiceBtn" class="voice-btn" onclick="toggleVoice()" style="background:transparent;border:none;color:#666;cursor:pointer;padding:6px;display:flex;align-items:center;flex-shrink:0;border-radius:8px;" title="Voice input"><svg class="voice-icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/></svg></button><button class="welcome-send" id="welcomeSend" aria-label="${t('chat','send')}" data-i18n-aria-label="chat.send"><svg viewBox="0 0 24 24"><path d="M4 12l1.41 1.41L11 7.83V20h2V7.83l5.59 5.58L20 12l-8-8-8 8z"/></svg></button></div></div><div class="input-hint">${t('chat','disclaimerMistakes')}</div><div class="input-hint input-hint-source">${t('chat','disclaimerSource')}</div>`;
      chatWindow.appendChild(welcome);
      renderWelcomeGreeting();
      document.getElementById('welcomeInput').addEventListener('keydown', function(e) {
        if (handleSlashMenuKeydown(e, this)) return;
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); input.value = this.value; sendMessage(); }
      });
      document.getElementById('welcomeInput').addEventListener('input', function() {
        autoResizeComposer(this);
        updateSlashMenuForInput(this);
      });
      document.getElementById('welcomeInput').addEventListener('paste', handleWelcomePaste);
      document.getElementById('welcomeSend').addEventListener('click', function() {
        input.value = document.getElementById('welcomeInput').value;
        sendMessage();
      });
      focusMessageInput({ skipOnMobile: true });
    }

    // Initial page load always lands on the welcome screen (never auto-loads a past
    // conversation, logged in or not -- see the session-check block below), so the static
    // #welcomeInput already in the markup is what's on screen at this point; no need to wait
    // for anything async first. Share mode shows neither the welcome screen nor any input, so
    // this has nothing to focus there -- initShareMode() removes #welcome itself once it knows
    // whether the viewer is logged in.
    if (!SHARE_MODE) focusMessageInput({ skipOnMobile: true });

    document.getElementById('newChatBtn').addEventListener('click', function() {
      currentConversation = [];
      currentId = null;
      lastSeenOpenChatUpdatedAt = null;
      document.querySelectorAll('.history-item').forEach(i => i.classList.remove('active'));
      showWelcome();
    });

    // Safari (and some other browsers) can restore this whole page from the back-forward cache
    // on Back/Forward instead of reloading it -- JS execution resumes exactly where it was
    // frozen, including whatever chatWindow happened to show at that instant and any fetch that
    // was still in flight (see requestViewToken's own comment on streamAIResponse/
    // applyRemoteMessagesUpdate for why a response landing after the resume is already safely
    // ignored). This re-asserts the view chat state (currentId/currentConversation, both still
    // intact across the freeze) actually calls for, and bumps chatViewToken again so anything
    // still pending from before the freeze is treated as stale rather than trusted.
    window.addEventListener('pageshow', function(e) {
      if (!e.persisted || SHARE_MODE) return;
      if (currentId && conversations.some(c => c.id === currentId || c.supabaseId === currentId)) {
        loadConversation(currentId);
      } else {
        currentConversation = [];
        currentId = null;
        showWelcome();
      }
    });

    document.getElementById('longChatNudgeNewChat').addEventListener('click', function(e) {
      e.preventDefault();
      document.getElementById('newChatBtn').click();
    });

    document.getElementById('longChatNudgeClose').addEventListener('click', function() {
      if (currentId) {
        try { localStorage.setItem('longChatNudgeDismissed_' + currentId, '1'); } catch (e) {}
      }
      updateLongChatNudge();
    });

    // Daily usage banner: reads usage_log/user_plan directly (RLS allows reading only your own
    // rows) for display purposes only -- real enforcement is server-side in server.py, so this
    // can't be used to bypass anything, it just decides what to show.
    const DAILY_TOKEN_BUDGET_GUEST = 14000; // must match server.py's constant
    const DAILY_TOKEN_LIMIT_PRO = 950000;   // must match server.py's constant -- real, enforced,
                                             // visible daily cap. Max's own ceiling is a silent
                                             // backend-only safety net and deliberately has no
                                             // frontend constant at all -- it must never be
                                             // knowable from this file.
    const AVG_TOKENS_PER_DOUBT = 3950;     // rough display-only estimate, not the real enforcement --
                                            // real blended average across all 3 providers, measured
                                            // from provider_usage_log (2026-12-28, n=383, 2026-11-01
                                            // to now, one contaminated day of live audit-sweep
                                            // traffic excluded). Bills cache_miss+output only for
                                            // DeepSeek/Qwen (see log_token_usage_with_bonus in
                                            // server.py) -- that provider-side prompt-caching change
                                            // landed mid-October and is why this dropped from the
                                            // previous 5400 (2026-08-27, pre-dates that billing
                                            // change entirely). Still pulled well above the ~1,700-
                                            // 2,000 token median by the minority of doubts that are
                                            // image/PDF (routed to Gemini, no cache-hit billing
                                            // exclusion there, ~16k tokens avg) or hit DeepSeek's
                                            // peak-hour Qwen fallback (lower cache-hit rate) --
                                            // re-measure with the same query if that mix shifts.
    const WARNING_THRESHOLD_DOUBTS = 3;

    function formatCountdown(ms) {
      const totalMinutes = Math.max(0, Math.floor(ms / 60000));
      const hours = Math.floor(totalMinutes / 60);
      const minutes = totalMinutes % 60;
      return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`;
    }

    function setSendEnabled(enabled) {
      const btn = document.getElementById('sendBtn');
      if (!btn) return;
      btn.disabled = !enabled;
      btn.style.opacity = enabled ? '' : '0.4';
      btn.style.cursor = enabled ? '' : 'not-allowed';
    }

    // Shared by both the logged-in and guest paths below: same thresholds, different budget
    // number and different call-to-action on the hard-block banner (login vs upgrade). Caches
    // its inputs so the countdown ticker (below) can re-render just the time remaining every
    // minute without re-fetching usage data that hasn't actually changed. cooldownDeadlineMs is
    // an absolute timestamp (not a stored "seconds remaining" snapshot) so the tick stays
    // accurate between refreshes instead of drifting or needing to know how long ago it was set.
    let usageDisplayState = null;
    // tier: 'guest' | 'free' | 'pro' -- decides both the blocked-banner wording and its CTA.
    // 'pro' is a genuinely new case (Pro previously never reached this function at all): a
    // blocked Pro user is already paying, so "Upgrade to Pro" would be a nonsense CTA -- they
    // get "Upgrade to Max" instead, since Max is the only tier that removes this wall.
    function applyUsageDisplay(used, budget, tier, retryAfterSeconds) {
      usageDisplayState = {
        used, budget, tier,
        cooldownDeadlineMs: (retryAfterSeconds != null) ? Date.now() + retryAfterSeconds * 1000 : null
      };
      renderUsageDisplay();
    }

    function renderUsageDisplay() {
      if (!usageDisplayState) return;
      const { used, budget, tier, cooldownDeadlineMs } = usageDisplayState;
      const warningEl = document.getElementById('usageWarning');
      const limitEl = document.getElementById('limitBanner');
      const limitText = document.getElementById('limitBannerText');
      const limitBtn = document.getElementById('limitBannerBtn');

      // Blocked. Free/guest: a fixed 24h cooldown from whenever the budget was actually crossed
      // (not a countdown to IST midnight -- that meant the wait could be anywhere from 1 minute
      // to ~24h depending on what time of day the limit was hit). Pro/Max: a real countdown to
      // the actual next IST midnight, which is genuinely when their cap resets -- see
      // _check_plan_daily_limit server-side.
      if (cooldownDeadlineMs !== null) {
        const remainingMs = Math.max(0, cooldownDeadlineMs - Date.now());
        const countdown = t('chat', 'resetsIn').replace('{time}', formatCountdown(remainingMs));
        limitText.textContent = t('chat', tier === 'guest' ? 'guestLimitReached' : 'dailyLimitReached') + ' - ' + countdown;
        // Max is the top tier -- there's nowhere to send an "Upgrade" click, so the CTA is hidden
        // entirely rather than showing a nonsense "Upgrade to Pro" (a downgrade) or relabeling it
        // to something that still has no real destination.
        if (tier === 'max') {
          limitBtn.style.display = 'none';
        } else {
          limitBtn.style.display = '';
          limitBtn.textContent = t('chat', tier === 'guest' ? 'login' : (tier === 'pro' ? 'upgradeToMax' : 'upgradeToPro'));
          limitBtn.onclick = function() { window.location.href = tier === 'guest' ? '/login.html' : '/pricing.html'; };
        }
        limitEl.style.display = 'flex';
        warningEl.style.display = 'none';
        setSendEnabled(false);
        return;
      }

      // Clamped at 0 -- AVG_TOKENS_PER_DOUBT is a rough display-only estimate, so a single real
      // doubt using more than that average can push `used` past `budget` before the cooldown
      // banner above actually kicks in, which without this would show as e.g. "-4 doubts left".
      const doubtsLeft = Math.max(0, Math.floor((budget - used) / AVG_TOKENS_PER_DOUBT));
      limitEl.style.display = 'none';
      setSendEnabled(true);
      if (doubtsLeft <= WARNING_THRESHOLD_DOUBTS) {
        // No "resets in" here -- the cooldown only starts once the budget is actually crossed,
        // so there's nothing real to count down to yet.
        warningEl.querySelector('span').textContent = t('chat', 'doubtsLeftWarning').replace('{n}', localizeNum(doubtsLeft));
        warningEl.style.display = 'block';
      } else {
        warningEl.style.display = 'none';
      }
    }

    // Ticks the countdown text every minute without touching usage data -- only the token
    // counts change on real API calls (already handled by refreshUsageBanner() call sites),
    // the reset time just counts down on its own.
    setInterval(renderUsageDisplay, 60000);

    // Folds any guest usage from this browser's IP into the now-logged-in user's budget for
    // today, so exhausting the guest limit and then logging in doesn't grant a second, separate
    // allowance on top of the real free-tier one. Safe to call on every page load (idempotent --
    // the server zeroes the guest row after the first successful merge).
    async function mergeGuestUsage(userId, accessToken) {
      try {
        await fetch(`${API_BASE}/merge-guest-usage`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${accessToken}` },
          body: JSON.stringify({ user_id: userId })
        });
      } catch (e) { /* best-effort -- a failed merge just means refreshUsageBanner reflects pre-merge state */ }
    }

    // A referral code typed at email signup (login.html keeps it, since there's no session until
    // the address is confirmed). The server ties it to the account in the login token. Any real
    // answer -- registered, invalid code, already referred -- clears it; a 401, 429, server error
    // or network failure keeps it for the next signed-in load.
    async function registerPendingReferral(accessToken) {
      let code = null;
      try { code = localStorage.getItem('pendingReferralCode'); } catch (e) { return; }
      if (!code) return;
      try {
        const res = await fetch(`${API_BASE}/referral/register`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${accessToken}` },
          body: JSON.stringify({ referral_code: code })
        });
        if (res.ok) localStorage.removeItem('pendingReferralCode');
      } catch (e) { /* network error -- try again next load */ }
    }

    // Reflects the freshly-resolved userPlan into every bit of UI that assumes free-vs-pro --
    // called by refreshUsageBanner() right after it learns the real plan, so this stays a single
    // source of truth instead of each caller re-deciding what "upgraded" should hide or show.
    function applyProUIState() {
      const pro = isPro();
      // Cached for the plan-flash-fix inline script in <head>, which optimistically pre-applies
      // this same header state before first paint on the NEXT load -- see that script's comment.
      // Also clears the pre-paint classes it uses, since from here on the real per-element state
      // below (inline style / the wrapper's own class) is the single source of truth.
      try { localStorage.setItem('lastKnownPlan', userPlan); } catch (e) {}
      document.documentElement.classList.remove('plan-cached-pro', 'countdown-compact-capable');
      const headerBtn = document.getElementById('headerUpgradeBtn');
      if (headerBtn) headerBtn.style.display = pro ? 'none' : '';
      // Only Free plan carries #headerUpgradeBtn alongside the countdown pill -- this class is
      // what lets the mobile breakpoint swap that pill to its compact "185d left" form (see its
      // @media rule) without touching Pro/Max, who never get the class.
      const countdownWrapper = document.getElementById('countdownWrapper');
      if (countdownWrapper) countdownWrapper.classList.toggle('countdown-compact-capable', !pro);
      const todoLockIcon = document.getElementById('todoLockIcon');
      if (todoLockIcon) todoLockIcon.style.display = pro ? 'none' : '';
      const planLabelEl = document.querySelector('.profile-plan');
      if (planLabelEl) planLabelEl.textContent = pro ? t('chat', 'proPlan') : t('chat', 'freePlan');

      // Account dropdown's first item: Max is the top tier (no upgrade path), so it keeps "My
      // Plan"; Free and Pro both still have somewhere to go, so they see "Upgrade Plan" instead.
      const isMax = userPlan === 'max';
      const myPlanItem = document.getElementById('myPlanMenuItem');
      const upgradePlanItem = document.getElementById('upgradePlanMenuItem');
      if (myPlanItem) myPlanItem.style.display = isMax ? 'flex' : 'none';
      if (upgradePlanItem) upgradePlanItem.style.display = isMax ? 'none' : 'flex';
    }

    // dateStr is a "YYYY-MM-DD" IST calendar date from GET /plan/status (expires_on) -- parsed at
    // noon UTC, same "won't roll to the adjacent day" guard formatTodoDueDate's own "T00:00:00"
    // parse relies on for a local timezone close to UTC; noon gives this one slack in every real
    // timezone, which a bare local-midnight parse would need for a timezone west of UTC. Used
    // only by Settings > Plan's "Active until <date>" line.
    function formatPlanDate(dateStr) {
      const d = new Date(dateStr + 'T12:00:00Z');
      if (isNaN(d.getTime())) return dateStr;
      const locale = getLang() === 'hi' ? 'hi-IN' : 'en-IN';
      return localizeNum(d.toLocaleDateString(locale, { day: 'numeric', month: 'short', year: 'numeric' }));
    }

    // In-memory only, deliberately not localStorage/sessionStorage -- "dismissible per session"
    // per spec means it stays hidden for the rest of THIS page load once closed, but must come
    // back on the next real page load (a fresh reload re-runs this whole script from scratch,
    // naturally resetting it to false) if usage is still 80%+ and under the 100% hard cap.
    let proUsageWarningDismissed = false;
    function dismissProUsageWarning() {
      proUsageWarningDismissed = true;
      document.getElementById('proUsageWarningBanner').style.display = 'none';
    }

    async function refreshUsageBanner() {
      // Also keeps the Settings > Usage tab's bars (including the Referral Bonus one, which needs
      // to visibly deplete right after a text doubt spends from it) live -- refreshUsageBanner()
      // already runs after every doubt completes, so piggybacking here means no separate polling
      // loop is needed. renderUsageSection no-ops immediately if that tab isn't the one open.
      renderUsageSection();
      const warningEl = document.getElementById('usageWarning');
      const limitEl = document.getElementById('limitBanner');
      const proWarningEl = document.getElementById('proUsageWarningBanner');
      // Reset here, unconditionally, rather than in just the pro branch below -- covers every
      // other return path (guest, free, Max) so a stale banner can't survive a plan/account
      // change mid-session instead of only ever being explicitly re-shown.
      proWarningEl.style.display = 'none';
      const { data: { session } } = await client.auth.getSession();

      if (!session) {
        // No account, so no RLS-scoped row to read directly -- ask the server, which knows the
        // real connecting IP (the only identity a guest has here). A guest can never be pro.
        userPlan = 'free';
        planExpiresOn = null;
        applyProUIState();
        try {
          const res = await fetch(`${API_BASE}/guest-usage-status`);
          const data = await res.json();
          applyUsageDisplay(data.tokens_used || 0, data.budget || DAILY_TOKEN_BUDGET_GUEST, 'guest', data.retry_after_seconds);
          if (data.pdf_limits) pdfLimits = data.pdf_limits;
        } catch (e) {
          warningEl.style.display = 'none'; limitEl.style.display = 'none'; setSendEnabled(true);
        }
        return;
      }

      // GET /plan/status replaces a direct `user_plan` read: it returns the EFFECTIVE plan (a
      // paid plan past its plan_expires_at comes back "free" here, computed server-side so this
      // client never reimplements the IST end-of-day boundary), plus expires_on for Settings >
      // Plan's "Active until <date>" line -- one read of the same row either way.
      try {
        const planRes = await fetch(`${API_BASE}/plan/status`, {
          headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        const planData = await planRes.json();
        userPlan = planData.plan || 'free';
        planExpiresOn = planData.expires_on || null;
      } catch (e) {
        userPlan = 'free';
        planExpiresOn = null;
      }
      applyProUIState();
      if (userPlan === 'pro' || userPlan === 'max') {
        // Real, enforced, midnight-IST-anchored cap for both -- reuses /usage/summary (already
        // backs the Usage tab) rather than duplicating the free-tier's client-side rolling-
        // cooldown math, since the reset is a plain "next real midnight", already computed
        // server-side there. Max got this same treatment as of 2026-09-03 -- previously it never
        // even reached the network call, always showing unlimited unconditionally. Max's OWN
        // remaining silent concept is the breakeven backstop (see server.py's
        // check_max_usage_tier), a smaller, backend-only number this file still has no knowledge
        // of, deliberately -- distinct from MAX_DAILY_TOKEN_CAP, which /usage/summary now reports
        // like any other plan's budget.
        try {
          // /usage/summary now requires a verified Bearer token server-side (no client-supplied
          // user_id is accepted at all anymore) -- the query param above is harmless/ignored
          // leftover, kept rather than removed only to avoid touching this call's URL shape.
          const res = await fetch(`${API_BASE}/usage/summary?user_id=${session.user.id}`, {
            headers: { 'Authorization': `Bearer ${session.access_token}` }
          });
          const data = await res.json();
          if (data.pdf_limits) pdfLimits = data.pdf_limits;
          applyUsageDisplay(data.today.tokens_used, data.today.budget, userPlan, data.today.blocked ? data.today.reset_in_seconds : null);
          // Pro-only pre-warning at 80%+, strictly separate from #limitBanner's 100% hard stop
          // above (applyUsageDisplay already handles that one via data.today.blocked) -- Max is
          // deliberately excluded, same "feels unlimited" reasoning as the rest of this branch.
          // !data.today.blocked keeps this from ever showing alongside the hard-limit banner once
          // 100% is actually reached, even for the one tick where both could otherwise be true.
          if (userPlan === 'pro' && !data.today.blocked && data.today.percent_used >= 80 && !proUsageWarningDismissed) {
            document.getElementById('proUsageWarningText').textContent =
              t('chat', 'proUsageWarning').replace('{n}', localizeNum(Math.round(data.today.percent_used)));
            proWarningEl.style.display = 'flex';
          }
        } catch (e) {
          warningEl.style.display = 'none'; limitEl.style.display = 'none'; setSendEnabled(true);
        }
        return;
      }

      // Same /usage/summary call the Pro/Max branch above already uses, rather than a second,
      // independently-maintained computation of the same thing -- this used to re-derive
      // tokens_used and the rolling 24h-from-crossing cooldown client-side via a direct
      // usage_log query + computeActiveCooldownSeconds(), a hand-rolled reimplementation of
      // exactly what /usage/summary already computes server-side via _active_cooldown_seconds
      // (server.py already special-cases plan=="free" there for this same rolling-cooldown
      // behavior, not a plain midnight reset). Two independently-maintained copies of the same
      // logic is exactly how this counter and Settings > Usage tab's bar (which always calls
      // /usage/summary, for every plan) could drift apart and disagree -- this was the actual
      // bug, not the AVG_TOKENS_PER_DOUBT estimate step that runs after it.
      try {
        const res = await fetch(`${API_BASE}/usage/summary?user_id=${session.user.id}`, {
          headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        const data = await res.json();
        if (data.pdf_limits) pdfLimits = data.pdf_limits;
        applyUsageDisplay(data.today.tokens_used, data.today.budget, 'free', data.today.blocked ? data.today.reset_in_seconds : null);
      } catch (e) {
        warningEl.style.display = 'none'; limitEl.style.display = 'none'; setSendEnabled(true);
      }
    }

 // Lets the student know a send tap registered even when there's nothing to send --
 // otherwise an empty/whitespace-only Enter or send-click no-ops with zero feedback.
 function flashEmptySendCue() {
      const target = document.querySelector('#welcome .welcome-search') || document.querySelector('.input-wrapper');
      if (!target) return;
      target.classList.remove('input-shake');
      void target.offsetWidth;
      target.classList.add('input-shake');
      setTimeout(() => target.classList.remove('input-shake'), 400);
 }

 async function sendMessage() {
      if (isStreaming || sendInProgress) return;
      let text = input.value.trim();
      const activeQuotes = quotedContexts.slice();
      // Only the AI-message quote-and-ask flow (mode 'ask'/'explain') gets this "assume they
      // mean explain it" fallback -- a Question Bank doubt (mode 'pyq_doubt' or 'pyq_question')
      // with nothing typed should do nothing on send, same as a completely empty compose box,
      // per that feature's spec.
      if (!text && activeQuotes.length > 0 && activeQuotes.some(function(q) { return q.mode !== 'pyq_doubt' && q.mode !== 'pyq_question'; })) text = 'Please explain this.';
      if (!text && selectedImages.length === 0 && !selectedPDF) { flashEmptySendCue(); return; }

      sendInProgress = true;
      sendBtn.disabled = true;
      try {
      // Slash commands -- recognized here regardless of whether they arrived via the dropdown
      // menu (selectSlashCommand) or the student just typed the whole thing and hit Enter.
      if (/^\/mocktest\s*$/i.test(text)) {
        window.location.href = '/mocktest.html';
        return;
      }
      if (/^\/explain simply\s*$/i.test(text)) {
        input.value = '';
        input.style.height = 'auto';
        runExplainSimplyCommand();
        return;
      }
      if (/^\/pyq\s*$/i.test(text)) {
        window.location.href = '/pyqbank.html';
        return;
      }
      const pyqTopicMatch = text.match(/^\/pyq\s+(.+)$/i);
      if (pyqTopicMatch) {
        input.value = '';
        input.style.height = 'auto';
        await runPyqSearchCommand(pyqTopicMatch[1].trim());
        return;
      }
      const taskCmdMatch = text.match(/^\/task(?:\s+([\s\S]*))?$/i);
      if (taskCmdMatch) {
        input.value = '';
        input.style.height = 'auto';
        await runTaskCommand((taskCmdMatch[1] || '').trim());
        return;
      }
      if (/^\/diagram\s*$/i.test(text)) {
        input.value = '';
        input.style.height = 'auto';
        await runDiagramCommand();
        return;
      }
      if (/^\/formula\s*$/i.test(text)) {
        input.value = '';
        input.style.height = 'auto';
        runFormulaCommand();
        return;
      }
      if (/^\/summarize\s*$/i.test(text)) {
        input.value = '';
        input.style.height = 'auto';
        await runSummarizeCommand();
        return;
      }

      const welcome = document.getElementById('welcome');
      if (welcome) welcome.remove();
      inputArea.style.display = 'block';

      const userIndex = currentConversation.length;
      const userMsgObj = activeQuotes.length ? { role: 'user', text: text, time: new Date().toISOString(), quotedTexts: activeQuotes.map(function(q) { return { text: q.text, mode: q.mode, questionNumber: q.questionNumber }; }) } : { role: 'user', text: text, time: new Date().toISOString() };
      // Renders through the SAME addMessageRow path a reload already uses (rather than a
      // separate hand-rolled row), so a freshly-sent image message gets the normal Copy/Edit
      // actions live too, not just after a reload -- previously this had NO action buttons at
      // all, making the Retry/Edit fix below unreachable until the page was refreshed. Seeded
      // with the local data URLs (not the eventual Storage URLs, which don't exist yet) purely so
      // the thumbnails render immediately; addMessageRow snapshots them into the DOM once and
      // isn't reactively bound, so overwriting userMsgObj.images with the real URLs further down
      // (for persistence) doesn't change what's already on screen.
      if (selectedImages.length > 0) {
        userMsgObj.images = selectedImages.map(img => img.data);
      }
      // Same immediate-render idea as images.data above, for the PDF chip (see addMessageRow) --
      // the real Storage ref isn't resolved yet at this point, but the filename is already known
      // and persists verbatim into chats.messages, so it also survives a reload. pdfPages/
      // pdfThumb are seeded too when extraction already finished by now (the common case --
      // see addPdfFile) so the card renders with its real page count/thumbnail on the very first
      // paint instead of waiting on the await below; pdfThumb is a local data: URL at this point,
      // which setChatPdfCardThumb (via buildPdfCardEl) already knows how to show directly.
      if (selectedPDF) {
        userMsgObj.pdfName = selectedPDFName || undefined;
        userMsgObj.pdfSize = selectedPDFSize || undefined;
        if (typeof selectedPDFPages === 'number') userMsgObj.pdfPages = selectedPDFPages;
        if (selectedPDFThumbLocalUrl) userMsgObj.pdfThumb = selectedPDFThumbLocalUrl;
      }
      addMessageRow('user', text, undefined, userIndex, undefined, userMsgObj);
      input.value = '';
      input.style.height = 'auto';

      currentConversation.push(userMsgObj);
      if (currentConversation.length === 1) pendingSidebarSave = saveToSidebar(text);

      const imagesPayload = selectedImages.map(img => ({
        data: img.data.split(',')[1],
        type: img.data.split(';')[0].split(':')[1]
      }));
      const pdfData = selectedPDF;
      // Captured into locals before clearAttachments() below empties/nulls these module-level
      // variables -- same reason imagesPayload/pdfData are captured up here rather than read
      // again later. imageUploadPromises specifically (not just imagesPayload, which drops each
      // entry's .uploadPromise) is what the image persistence step further down now needs, since
      // it used to read the live `selectedImages` directly and that array is now empty by then.
      const imageUploadPromises = selectedImages.map(img => img.uploadPromise);
      const pdfUploadPromise = selectedPDFUploadPromise;
      const pdfMetaPromise = selectedPDFMetaPromise;

      // Retry/Edit resend these exact bytes later, for the current session, without needing a
      // network re-fetch -- see getResendAttachments's own comment for why this can't just live
      // on userMsgObj itself (that whole object gets persisted verbatim to chats.messages).
      if (imagesPayload.length > 0 || pdfData) {
        rawAttachmentCache.set(userMsgObj, { images: imagesPayload, pdf: pdfData ? pdfData.split(',')[1] : null });
      }

      // Captured into imagesPayload/pdfData/activeQuotes above already, so clearing the compose-box
      // UI state (attachment thumbnail, quoted-context box) here is safe. This must happen BEFORE
      // the persistence-upload awaits below, not after: those awaits (Storage upload, thumbnail
      // upload) can still be in flight here even though the message has already rendered on screen
      // above, and the composer card is reactively driven by the same selectedPDF*/selectedImages
      // state those awaits' own .then callbacks still update -- leaving the clear until after them
      // let the composer card flicker (reappearing with "Uploading..."/a spinner, or changing
      // status under the user's eyes) for however long those uploads took, after the message was
      // already sent. Clearing first also nulls selectedPDF immediately, so the forPDF/selectedPDF
      // equality guards inside addPdfFile's own .then callbacks (now resolving for an attachment
      // that's no longer selected) are no-ops instead of racing to repaint an already-cleared card.
      clearAttachments();
      clearQuotedContext();

      // Resolves the Storage URL(s) kicked off back when each image was attached (see
      // addImageFiles) -- by now they're almost always already settled, so this rarely adds real
      // wait, and it happens after the message has already rendered on screen either way. This is
      // what makes an image attachment persist across a page refresh: userMsgObj carries the real
      // URL, not just the text portion, so loadConversation/addMessageRow have something to
      // restore. A failed upload resolves to null and is filtered out rather than blocking the
      // send -- that image just won't survive a refresh, same as before this fix existed. Always
      // overwrites the local-data-URL placeholder set above (to undefined on total failure, not
      // left as-is) so a failed upload never leaves raw base64 sitting in the object that gets
      // saved to chats.messages -- rawAttachmentCache above is what keeps Retry working for this
      // session regardless of whether the persisted URL ever materializes.
      //
      // Run alongside streamAIResponse below (Promise.all), not before it -- these uploads and
      // the model call are independent (streamAIResponse reads imagesPayload/pdfData directly,
      // never userMsgObj.images/.pdf, for THIS turn's own attachment), so there is no reason the
      // model's first token should wait on Storage finishing first. Still awaited together (not
      // fire-and-forget) so everything below this block keeps seeing a fully-settled userMsgObj,
      // same ordering guarantee as before this change, just overlapped instead of sequential.
      const persistAttachmentsPromise = (async () => {
        if (imageUploadPromises.length > 0) {
          const uploadedUrls = await Promise.all(imageUploadPromises);
          const validUrls = uploadedUrls.filter(Boolean);
          userMsgObj.images = validUrls.length > 0 ? validUrls : undefined;
        }
        // Same pattern as the image URL resolution just above, mirrored for the PDF -- this is
        // what makes a PDF-based doubt survive a page reload for Retry/Edit (see
        // getResendAttachments's PDF fallback), the same way userMsgObj.images already does.
        if (pdfData) {
          const pdfUrl = await pdfUploadPromise;
          userMsgObj.pdf = pdfUrl || undefined;
          if (pdfMetaPromise) {
            const meta = await pdfMetaPromise;
            if (typeof meta.pages === 'number') userMsgObj.pdfPages = meta.pages;
            if (meta.thumbRef) userMsgObj.pdfThumb = meta.thumbRef;
          }
        }
      })();

      // When a quote is active, the model needs to see it as explicit context rather than just
      // the student's follow-up alone -- the PYQ search button, though, should still search on
      // just what the student actually asked, not the wrapped sentence.
      let questionForModel = text || IMAGE_ONLY_PLACEHOLDER_TEXT;
      const streamOptions = {
        images: imagesPayload,
        pdf: pdfData ? pdfData.split(',')[1] : null,
        // Only ever read on a file-limit 413 (see streamAIResponse's own revertOptimisticUserMessage
        // call) -- the literal text this send started with, so a rejected PDF restores it to the
        // input box instead of losing it along with the optimistically-added message.
        pendingRevertText: text
      };
      if (activeQuotes.length) {
        questionForModel = buildQuestionWithQuotes(activeQuotes, text);
        streamOptions.pyqSearchText = text;
      }
      await Promise.all([streamAIResponse(questionForModel, streamOptions), persistAttachmentsPromise]);
      } finally {
        sendInProgress = false;
        sendBtn.disabled = false;
      }
    }

    // Multiple Solution Methods: fired after the primary answer finishes streaming, never
    // before -- this must never add latency to the primary answer itself. Checked/cached once
    // per question_hash server-side (see /chat-alternate-method), so a repeat view of the same
    // question costs zero extra DeepSeek calls. Returns '' both when there's genuinely no
    // alternate method and when the request fails -- either way, no button should appear.
    // Logged-in only: the server bills it to the verified account and checks its daily budget, so
    // a guest (no session) never asks. firstTurn: the server only shares an alternate method
    // through answer_cache for a chat's first message (the only kind that cache holds).
    async function ensureAlternateMethod(questionText, primaryAnswer, language, firstTurn) {
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return '';
        const res = await fetch(`${API_BASE}/chat-alternate-method`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({
            question: questionText,
            primary_answer: primaryAnswer,
            language,
            answer_style: localStorage.getItem('answerStyle') || 'detailed',
            first_turn: !!firstTurn
          })
        });
        const data = await res.json();
        return data.alternate_method || '';
      } catch (e) {
        return '';
      }
    }

    // Appends the collapsed "Show another way to solve this" toggle below an answer bubble --
    // only ever called when a genuine alternate method text is already in hand, so there's no
    // empty-state to handle here.
    function appendAlternateMethodToggle(bubble, altText) {
      const wrap = document.createElement('div');
      wrap.className = 'alt-method-wrap';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'alt-method-toggle';
      btn.textContent = t('chat', 'showAnotherWay');
      const content = document.createElement('div');
      content.className = 'alt-method-content';
      content.style.display = 'none';
      content.innerHTML = parseWithMath(altText);
      btn.onclick = async function() {
        const opening = content.style.display === 'none';
        content.style.display = opening ? 'block' : 'none';
        btn.textContent = opening ? t('chat', 'hideAlternateMethod') : t('chat', 'showAnotherWay');
        if (opening) await renderMermaidBlocksIn(content);
      };
      wrap.appendChild(btn);
      wrap.appendChild(content);
      bubble.appendChild(wrap);
    }

    // Mirrors server.py's _normalize_smalltalk/_SMALLTALK_RESPONSES exactly -- the server is the
    // one that actually decides whether a message gets the fast-path canned reply, this copy only
    // needs to know the SAME set of strings so the typing indicator can show the right loading
    // text immediately on send, without waiting for a round-trip to find out. Only the key set
    // matters here, not the reply text itself (the server owns that). Keep this list in sync by
    // hand with server.py's _SMALLTALK_RESPONSES if either changes.
    const SMALLTALK_KEYS = new Set([
      'hi', 'hello', 'hey', 'hii', 'hiya',
      'good morning', 'good afternoon', 'good evening',
      'thanks', 'thank you', 'thanks a lot', 'thank you so much',
      'ok', 'okay', 'alright',
      'bye', 'goodbye', 'good night',
      'kya haal chal', 'kya haal hai', 'kya haal', 'kaise ho', 'kaisa hai',
      'kya chal raha hai', 'kya chal raha', 'whats up', 'wassup', 'sup',
      'how are you', 'how r u', 'hows it going', 'how have you been',
    ]);
    function normalizeSmalltalk(text) {
      return (text || '').trim().toLowerCase().replace(/[^\w\s]/g, '').trim();
    }
    function isSmalltalkFastPath(text) {
      return SMALLTALK_KEYS.has(normalizeSmalltalk(text));
    }

    // Broader than isSmalltalkFastPath above (which must stay an exact mirror of server.py's
    // canned-reply set) -- this only decides which loading-indicator text to show, so a false
    // positive/negative here is cosmetic, not a correctness bug. Real DOUBT_TYPE: conversational
    // classification is an LLM judgment call made server-side and isn't known until the model's
    // first line streams back, which is too late to pick the INITIAL indicator text -- by the time
    // it arrives we're already past the "what should the spinner say" moment. This just catches
    // the common greeting/small-talk shapes server.py's own prompt names as its own conversational
    // examples ("hi", "wassup", "thanks", "bye", "ok"...), including Hinglish phrasing the exact-
    // match SMALLTALK_KEYS set above doesn't cover (e.g. "kya haal chal"), so the rotating
    // NCERT-flavored phrases never show for messages that were never going to search NCERT for.
    const CASUAL_PATTERNS = [
      /^(hi+|hey+|hello+|yo+|sup|oye)\b/,
      /\b(kya\s*haal|kaisa\s*hai|kaise\s*ho|kya\s*chal\s*raha)\b/,
      /\b(what'?s?\s*up|wassup|whatsup|how\s*(are|r)\s*(you|u)|how'?s\s*it\s*going|how\s*have\s*you\s*been)\b/,
      /^(thanks?|thank\s*you|thx|ty)\b/,
      /^(ok|okay|alright|cool|nice|great|awesome|lol|haha+)\b/,
      /^(bye|goodbye|good\s*night|gn|see\s*you|see\s*ya|take\s*care)\b/,
      /^(good\s*morning|good\s*afternoon|good\s*evening)\b/,
      /\bwho\s*(are|r)\s*(you|u)\b/, /\bwhat\s*can\s*you\s*do\b/, /\bwhat\s*is\s*your\s*name\b/,
    ];
    function looksConversational(text) {
      const normalized = (text || '').trim().toLowerCase();
      if (!normalized) return false;
      if (SMALLTALK_KEYS.has(normalizeSmalltalk(text))) return true;
      return CASUAL_PATTERNS.some(re => re.test(normalized));
    }

    // Resolves after ms, or rejects with an AbortError the moment signal aborts -- so a pending
    // reconnect wait (fetchWithSingleRetry below) stops instantly if the student hits Stop while
    // "Reconnecting..." is showing, instead of still firing the retry 1.5s later regardless.
    function _delay(ms, signal) {
      return new Promise((resolve, reject) => {
        const timer = setTimeout(resolve, ms);
        if (!signal) return;
        if (signal.aborted) { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); return; }
        signal.addEventListener('abort', () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); }, { once: true });
      });
    }

    // One automatic retry for a transient blip: a connection dropped before any response headers
    // arrived (network TypeError) or the edge/app handing back 502/503/504 while a deploy swaps
    // instances. Never retries anything else -- a real response (any other status, including a
    // 4xx/429/500 the app itself produced) or a second failure is returned/rethrown as-is, and
    // once attempt 0's fetch has resolved with ok:true the caller is reading its body, which this
    // never touches, so a drop mid-stream is never retried either. onRetrying (optional) fires
    // once, right before the 1.5s wait, so a caller can show its own "reconnecting" state.
    async function fetchWithSingleRetry(url, options, onRetrying) {
      for (let attempt = 0; ; attempt++) {
        try {
          const res = await fetch(url, options);
          if (attempt === 0 && (res.status === 502 || res.status === 503 || res.status === 504)) {
            if (onRetrying) onRetrying();
            await _delay(1500, options && options.signal);
            continue;
          }
          return res;
        } catch (err) {
          if (attempt === 0 && err instanceof TypeError) {
            if (onRetrying) onRetrying();
            await _delay(1500, options && options.signal);
            continue;
          }
          throw err;
        }
      }
    }

    // Same single-retry rule as fetchWithSingleRetry above, adapted to supabase-js: a query
    // method (not a raw fetch, so there is no response/status to read) rejects with a plain
    // TypeError for a genuine network failure and otherwise always resolves, even for a server-
    // side error -- that resolved case already carries a real response from Supabase, same as a
    // non-5xx status above, so it is returned as-is and never retried.
    async function withSingleRetryOnNetworkError(queryFn) {
      try {
        return await queryFn();
      } catch (err) {
        if (!(err instanceof TypeError)) throw err;
        await _delay(1500);
        return queryFn();
      }
    }

    // Shared by sendMessage / retryMessage / editMessage: calls /chat for questionText
    // (assumed to already be the last entry in currentConversation), streams the
    // response into a new AI bubble, and persists the updated conversation.
    async function streamAIResponse(questionText, options = {}) {
      // Separate from questionText (what's sent to the model / shown as the message bubble) --
      // most callers search PYQs for the same text they're asking about, but a few (e.g.
      // /explain simply) send an instruction ("explain this more simply") that has no topical
      // content of its own. Those pass the ORIGINAL doubt's text here instead, so the PYQ button
      // still searches on the actual topic rather than the wrapper instruction around it.
      const pyqSearchText = options.pyqSearchText || questionText;
      const retryTarget = options.retryTarget || null;
      // Snapshotted once, synchronously, before this request's first await -- everything below
      // reads/writes THESE, never the live currentConversation/currentId/chatViewToken globals,
      // so a request that outlives its own chat view (New Chat clicked mid-stream, or the student
      // switches to a different chat while this one is still generating) keeps saving the answer
      // into the conversation it actually belongs to instead of corrupting whatever is live by
      // the time it finishes -- and requestViewToken (checked in ensureAiRow) is what keeps a
      // stale answer from ever rendering into chatWindow once it no longer reflects that view.
      const requestConversation = currentConversation;
      const requestChatId = currentId;
      const requestViewToken = chatViewToken;
      // Declared up here (not down where it's first used inside the try block below) so the
      // catch block at the bottom of this function can reach it too, for the same reason the
      // !response.ok branch needs it -- see the addMessageRow(..., aiIndex) comment down there.
      const aiIndex = retryTarget ? retryTarget.aiIndex : requestConversation.length;
      isStreaming = true;
      // sendMessage() disables sendBtn for its own pre-stream upload window (see sendInProgress)
      // -- once real streaming actually starts, the button becomes the Stop control and must be
      // clickable again, regardless of which caller (send/retry/edit) got here.
      sendBtn.disabled = false;
      sfbSync(); // the session feedback strip never stays up while an answer streams
      let replyReceived = false;
      // Declared here, not where it's first assigned inside the try block below, so the catch
      // block at the bottom of this function can still read whatever had actually streamed in
      // before a disconnect/provider failure/Stop -- see saveUnfinishedAnswer.
      let fullText = '';
      setSendButtonStreaming(true);

      // A retry reuses the existing message row in place (see retryTarget below) -- it must
      // never get the normal new-message typing row appended elsewhere in chatWindow, or the
      // answer reads as "vanishing" behind an unrelated indicator instead of regenerating in
      // its own slot. A small spinner inside the SAME bubble stands in for it instead.
      let typingRow = null;
      let inlineSpinner = null;
      if (retryTarget) {
        inlineSpinner = document.createElement('div');
        inlineSpinner.className = 'inline-regen-spinner';
        inlineSpinner.innerHTML = '<span class="thinking-orb"></span>';
        retryTarget.bubble.appendChild(inlineSpinner);
      } else {
        typingRow = document.createElement('div');
        typingRow.className = 'typing-row';
        typingRow.innerHTML = '<div class="avatar ai"><img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" /></div><div class="thinking-indicator"><span class="thinking-orb"></span><span class="thinking-text"></span></div>';
        chatWindow.appendChild(typingRow);
        const thinkingTextEl = typingRow.querySelector('.thinking-text');
        if (options.pdf) {
          // One static phrase, no rotation -- same treatment as the conversational case below,
          // since a rotating NEET-study phrase while a specific PDF/image is being read would
          // read as generic/unconnected to what the student just attached.
          thinkingTextEl.textContent = t('chat', 'mediaStatusPdf');
        } else if (options.images && options.images.length > 0) {
          thinkingTextEl.textContent = t('chat', 'mediaStatusImage');
        } else if (looksConversational(questionText)) {
          // Covers both the exact server.py canned-reply set (which resolves almost instantly)
          // and broader greeting/small-talk phrasing that still goes to the real model but has
          // nothing to look up -- a rotating, RAG-flavored phrase like "Checking NCERT..." would
          // be actively misleading either way, so this shows one generic, brief phrase with no
          // rotation instead.
          thinkingTextEl.textContent = t('chat', 'thinkingPhrase1');
        } else {
          // Cycles through a few NEET/study-themed phrases while the real answer is still being
          // generated server-side (NCERT search, model routing, first token) -- reads the phrase
          // fresh via t() on every tick rather than building the array once, so a language switch
          // mid-flight (rare, but possible) is picked up immediately instead of finishing in the
          // old language. The interval id lives on the row itself so any code path that removes
          // this row (including the plain querySelectorAll cleanup on Stop) can also clear it.
          const THINKING_PHRASE_KEYS = ['thinkingPhrase1', 'thinkingPhrase2', 'thinkingPhrase3', 'thinkingPhrase4', 'thinkingPhrase5'];
          let thinkingPhraseIdx = 0;
          thinkingTextEl.textContent = t('chat', THINKING_PHRASE_KEYS[0]);
          typingRow._thinkingInterval = setInterval(() => {
            thinkingPhraseIdx = (thinkingPhraseIdx + 1) % THINKING_PHRASE_KEYS.length;
            thinkingTextEl.textContent = t('chat', THINKING_PHRASE_KEYS[thinkingPhraseIdx]);
          }, 2000);
        }
      }
      function removeTypingRow() {
        if (typingRow) {
          clearInterval(typingRow._thinkingInterval);
          if (typingRow.parentNode === chatWindow) chatWindow.removeChild(typingRow);
        }
        if (inlineSpinner) {
          inlineSpinner.remove();
          inlineSpinner = null;
        }
        // Covers the early-return/error/abort paths below, none of which reach ensureAiRow --
        // the dimmed old answer must always end up fully opaque again, whether the retry
        // actually replaced it or not.
        if (retryTarget) retryTarget.bubble.classList.remove('regenerating');
      }
      scrollBottom();

      try {
        streamController = new AbortController();
        // Sent on every attempt of THIS logical request, including fetchWithSingleRetry's resend
        // -- server.py's _is_duplicate_chat_request reads it to recognize that resend and skip
        // running the doubt a second time if the first attempt actually reached it.
        const chatRequestId = (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`);
        const { data: { session } } = await client.auth.getSession();
        // Running-summary layer: the client is the only thing holding the FULL conversation (the
        // server only ever sees the trimmed last-2-exchange `history` below), so it's the client
        // that has to work out both which single exchange is newly falling out of the sliding-2
        // window this turn, and what the current running summary already is.
        //
        // historyLen = number of messages strictly before the question being asked right now --
        // works identically for both a fresh send (aiIndex is requestConversation.length, AFTER
        // the new user message has already been pushed, so the question sits at aiIndex-1) and a
        // retry (aiIndex is the EXISTING ai message's index, with its own question at aiIndex-1
        // too) -- same formula, no separate branches needed.
        const historyLen = aiIndex - 1;
        // Exchange k (0-indexed) occupies flat positions [2k, 2k+1]. historyLen messages = k
        // complete exchanges so far (historyLen/2). The sliding-2 window keeps the last 2; the
        // exchange newly falling out this turn (if any) is k-3, i.e. flat positions
        // [historyLen-6, historyLen-5] -- only meaningful once historyLen>=6 (k>=3), matching
        // exactly when the server's own _TEXT_HISTORY_MAX_TURNS window first starts dropping
        // anything.
        const droppedQ = historyLen >= 6 ? (requestConversation[historyLen - 6]?.text || '') : '';
        const droppedA = historyLen >= 6 ? (requestConversation[historyLen - 5]?.text || '') : '';
        // Most recent ai message (before the current question) that already carries an updated
        // summary -- scanning backward stops at the first hit, normally within a couple of
        // messages. Empty string if the window has never overflowed yet in this conversation.
        let runningSummary = '';
        for (let idx = historyLen - 1; idx >= 0; idx--) {
          const m = requestConversation[idx];
          if (m && m.role === 'ai' && m.runningSummary) { runningSummary = m.runningSummary; break; }
        }
        // Every PDF still active anywhere in this chat, not just the last couple of exchanges the
        // sliding `history` above carries -- see server.py's ChatPdfHistoryEntry for why a PDF
        // attached several exchanges back must still reach the model on every later turn, not
        // just the 4-message window. requestConversation[historyLen] is THIS turn's own question
        // (true for a fresh send, a Retry and an Edit alike -- see streamAIResponse's own
        // aiIndex/historyLen comment above), excluded here since its own PDF, if any, travels
        // separately via options.pdf/pdf_name/pdf_ref below, as raw bytes.
        const currentTurnMsg = requestConversation[historyLen];
        const pdfHistory = requestConversation
          .filter((m, i) => i !== historyLen && m.role === 'user' && !!m.pdf)
          .map(m => ({
            ref: m.pdf, name: m.pdfName || '',
            pages: typeof m.pdfPages === 'number' ? m.pdfPages : null,
            // Round-tripped from a previous turn's own PDFINFO trailer -- see
            // applyPdfFileInfoUpdates. Absent for a PDF never yet resolved through Gemini's Files
            // API (its very first follow-up turn), which the server treats exactly like an
            // expired one: a one-time re-upload, nothing visibly different to the student.
            gemini_uri: m.pdfGeminiUri || null, gemini_expiry: m.pdfGeminiExpiry || null
          }));
        // Same idea as pdfHistory just above, for images -- previously nonexistent, which is
        // exactly the reported bug: a follow-up on a photo ("why", "explain step 3", "solve the
        // second one") had no way to reach the model with the actual image at all, since only
        // PDFs had this history mechanism. m.images holds this turn's own fresh references (an
        // array, since several images per message are already supported) once persistence
        // resolves -- see sendMessage's own comment on userMsgObj.images.
        const imageHistory = requestConversation
          .filter((m, i) => i !== historyLen && m.role === 'user' && m.images && m.images.length)
          .flatMap(m => m.images.map(ref => ({ ref })));
        const requestBody = {
          text: questionText,
          // Trimmed to the last 2 exchanges (4 messages) before sending -- the server enforces
          // this same cap authoritatively on its own (_TEXT_HISTORY_MAX_TURNS in stream_response,
          // and the image/PDF path was already capped identically via _MEDIA_HISTORY_MAX_TURNS),
          // so this is purely to avoid sending an ever-growing, mostly-discarded payload over the
          // wire as a session gets longer -- not a second source of truth for the actual limit.
          history: requestConversation.slice(0, -1).slice(-4),
          answer_style: localStorage.getItem('answerStyle') || 'detailed',
          // Only a real display name, never the phone/email/'Student' fallback .profile-name
          // itself shows when none is set -- the server also guards against this independently
          // (_usable_student_name in server.py), but this is the actual source of truth: a real
          // name or nothing, never a stand-in that reads as a data leak if the AI used it.
          student_name: session?.user?.user_metadata?.full_name || '',
          language: getLang(),
          user_id: session?.user?.id || '',
          personalize: localStorage.getItem('personalize') !== 'false',
          key_points: localStorage.getItem('keyPoints') !== 'false',
          skip_cache: !!options.skipCache,
          running_summary: runningSummary,
          dropped_question: droppedQ,
          dropped_answer: droppedA,
          pdf_history: pdfHistory,
          image_history: imageHistory
        };

        if (options.images && options.images.length > 0) {
          requestBody.images = options.images.map(img => ({ data: img.data, media_type: img.type }));
        }
        if (options.pdf) {
          requestBody.pdf = options.pdf;
          // currentTurnMsg already carries this exact PDF's own chat-upload:// ref/filename (set
          // at attach time, or carried forward by Retry/Edit -- see their own comments) -- sent
          // alongside the raw bytes so the server can report a refreshed Files API uri/expiry
          // back keyed on it, same as every pdf_history entry above.
          requestBody.pdf_name = (currentTurnMsg && currentTurnMsg.pdfName) || '';
          requestBody.pdf_ref = (currentTurnMsg && currentTurnMsg.pdf) || null;
        }

        const response = await fetchWithSingleRetry(`${API_BASE}/chat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Request-Id': chatRequestId, ...(session?.access_token ? { 'Authorization': `Bearer ${session.access_token}` } : {}) },
          body: JSON.stringify(requestBody),
          signal: streamController.signal
        }, () => {
          // Reuses the same row/spinner the normal "Thinking..." cycle already shows -- just
          // swaps its text and pauses the cycle, so retrying never looks like a second, separate
          // loading state stacked on top of the first.
          if (typingRow) {
            clearInterval(typingRow._thinkingInterval);
            const thinkingTextEl = typingRow.querySelector('.thinking-text');
            if (thinkingTextEl) {
              thinkingTextEl.textContent = t('chat', 'reconnecting');
              thinkingTextEl.classList.add('reconnecting');
            }
          }
        });

        if (!response.ok) {
          removeTypingRow();
          // showErrorBubble's aiIndex/retryTarget args are what let its Retry button work AND
          // keep updating the same row in place on a repeated failure, instead of (as a plain
          // addMessageRow call here used to) leaving Retry permanently dead (retryMessage() read
          // NaN from an unset dataset.msgIndex and bailed before ever calling streamAIResponse)
          // or, once that was fixed, stacking a second error row under the first every time a
          // retry failed again. aiIndex is already the right value here regardless of retryTarget
          // -- it's exactly where this failed attempt's answer would have landed.
          if (response.status === 402) {
            await refreshUsageBanner(); // updates userPlan too, so the check below reflects the real plan
            // Weekly limit shares this same 402 path (see server.py's enforce_daily_budget) --
            // distinguished from a daily block only by this detail flag, since WEEKLY_LIMIT_ENFORCED
            // being off means this branch never actually fires yet.
            let limitDetail = {};
            try { limitDetail = (await response.json()).detail || {}; } catch (e) {}
            const msgKey = limitDetail.reset_at_monday_ist ? 'weeklyLimitReachedMessage' :
              (!session ? 'guestLimitReachedMessage' : (userPlan === 'pro' ? 'proLimitReachedMessage' : (userPlan === 'max' ? 'maxLimitReachedMessage' : 'limitReachedMessage')));
            showErrorBubble(t('chat', msgKey), aiIndex, retryTarget);
          } else if (response.status === 413) {
            let detail = {};
            try { detail = (await response.json()).detail; } catch (e) {}
            // server.py's own _send_413 (the raw request-body cap, ahead of any route) sends
            // detail as a plain string; every other 413 here (validate_doubt_length,
            // validate_pdf_limits) nests it as an object instead -- normalized to an object here
            // so the checks below never have to special-case which shape they got.
            if (typeof detail === 'string') detail = { message: detail };
            if (!detail || typeof detail !== 'object') detail = {};
            if (detail.max_pages !== undefined) {
              // An oversized/over-page PDF for the student's own plan. addPdfFile's own
              // attach-time check already rejects this before it ever joins the composer in the
              // common case (see its own comment) -- getting all the way here means that check
              // couldn't run (e.g. the page count couldn't be read client-side, or timed out,
              // deliberately let through -- see getPdfPageCountWithTimeout's own comment) and the
              // server is the one actually catching it. Handled exactly like that earlier,
              // never-sent rejection, not like a real failed message: the user row sendMessage
              // optimistically added before this request even went out is undone and the typed
              // text restored (never for a retry, which has no such row of its own to undo), and
              // the SAME notice shown instead -- never showErrorBubble here, so no assistant
              // reply and no retry icon ever appear for a file that, as far as the chat is
              // concerned, was never actually sent.
              if (!retryTarget) revertOptimisticUserMessage(aiIndex - 1, options.pendingRevertText);
              showFileLimitNotice([pdfLimitNoticeLine(!!detail.exceeds_size, !!detail.exceeds_pages, detail.max_mb, detail.max_pages)]);
            } else {
              showErrorBubble(chat413ErrorMessage(detail), aiIndex, retryTarget);
            }
          } else {
            showErrorBubble(t('chat', 'genericErrorRetry'), aiIndex, retryTarget);
          }
          isStreaming = false;
          tryApplyPendingOpenChatAction();
          streamController = null;
          setSendButtonStreaming(false);
          scrollBottom();
          focusMessageInput();
          sfbAfterStream(false);
          return;
        }

        // Leading status signal for a PDF/image doubt -- see server.py's own
        // _leading_chat_status_code/_CHAT_STATUS_HEADER comment for why this rides a response
        // header instead of a body marker. Read before the body is touched at all (the earliest
        // point this could possibly be known), so it can override whatever generic phrase the
        // typing indicator above started with -- including on a pure follow-up turn (no
        // options.pdf/options.images this message, only pdf_history/image_history) and on Retry,
        // neither of which the options.pdf/options.images check above ever covered. Absent
        // entirely for a plain text doubt, so this is a no-op there.
        const chatStatusCode = response.headers.get('X-Chat-Status');
        const CHAT_STATUS_KEYS = { reading_pdf: 'mediaStatusPdf', looking_image: 'mediaStatusImage', reading_files: 'mediaStatusFiles' };
        const chatStatusKey = chatStatusCode && CHAT_STATUS_KEYS[chatStatusCode];
        if (chatStatusKey) {
          if (typingRow) {
            // Same "stop the cycling interval first" fix the SIMULATED_STREAM_MARKER/reconnecting
            // handling below already needs -- it fires every 2s regardless and would otherwise
            // stomp this text right back to a generic phrase on its next tick.
            clearInterval(typingRow._thinkingInterval);
            const thinkingTextEl = typingRow.querySelector('.thinking-text');
            if (thinkingTextEl) {
              thinkingTextEl.textContent = t('chat', chatStatusKey);
              thinkingTextEl.classList.remove('reconnecting');
            }
          } else if (inlineSpinner) {
            // Retry never had a text slot before (just the bare orb) -- added on demand here only,
            // so a retry with no media status keeps its exact original spinner-only look.
            let thinkingTextEl = inlineSpinner.querySelector('.thinking-text');
            if (!thinkingTextEl) {
              thinkingTextEl = document.createElement('span');
              thinkingTextEl.className = 'thinking-text';
              inlineSpinner.appendChild(thinkingTextEl);
            }
            thinkingTextEl.textContent = t('chat', chatStatusKey);
          }
        }

        // Not created/cleared until the first real chunk arrives (see ensureAiRow below) --
        // for a brand-new message this puts the avatar row on screen before its bubble has any
        // text; for a retry it means the dimmed previous answer stays fully intact on screen
        // right up until there's real new content to replace it with.
        let aiRow = retryTarget ? retryTarget.row : null;
        let bubble = retryTarget ? retryTarget.bubble : null;
        // Text always renders into this inner container, never into `bubble` itself -- an
        // auto-embedded diagram (see the diagram-first block in the loop below) is inserted as
        // bubble's FIRST child, before this one, so it's never wiped by a later text re-render
        // (renderStreamingText/the final render both do a blind innerHTML overwrite of whatever
        // element they're given, by design -- see renderStreamingText's own comment -- so they
        // must never be pointed at an element that also holds the diagram). Deliberately left
        // unset for a retry until ensureAiRow actually commits the regenerate below.
        let textArea = null;
        let retryContentCleared = false;
        function ensureAiRow() {
          if (retryTarget) {
            if (retryContentCleared) return;
            retryContentCleared = true;
            bubble.classList.remove('regenerating');
            bubble.innerHTML = '<div class="bubble-text"></div>';
            textArea = bubble.querySelector('.bubble-text');
            return;
          }
          if (aiRow) return;
          aiRow = document.createElement('div');
          aiRow.className = 'message-row ai';
          aiRow.dataset.msgIndex = aiIndex;
          aiRow.innerHTML = '<div class="avatar ai"><img src="/assets/logo.svg" alt="NEET-AI" width="32" height="32" /></div><div class="message-content ai"><div class="message-bubble ai"><div class="bubble-text"></div></div></div>';
          // Only actually joins the visible chatWindow while requestViewToken is still current --
          // a stale stream (view moved on to New Chat, a different chat, delete, etc. -- see
          // requestViewToken's own comment above) still gets a real aiRow/bubble/textArea here so
          // every render call below keeps working exactly as before, it just never appears on
          // screen: the fix for a leftover answer rendering into the welcome screen (or into
          // whatever chat replaced this one).
          if (requestViewToken === chatViewToken) chatWindow.appendChild(aiRow);
          bubble = aiRow.querySelector('.message-bubble.ai');
          textArea = aiRow.querySelector('.bubble-text');
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        fullText = ''; // re-assigns the function-scoped variable declared above the try block
        let lastRenderTime = 0;
        const RENDER_THROTTLE_MS = 100;

        // Running-summary layer: server.py appends a trailing, never-rendered marker (NUL-byte
        // delimited -- see RUNNING_SUMMARY_MARKER_PREFIX there) strictly AFTER the real answer
        // content, only when the background summarization call actually produced a new summary
        // this turn. NUL bytes can never occur in real model-generated text, so the moment one
        // appears anywhere in the incoming text, everything from that point on is unconditionally
        // treated as marker payload instead of answer content -- not added to fullText, never
        // rendered. All `fullText` appends in the loop below go through appendToFullText (not a
        // raw `+=`) specifically so this one check covers every call site uniformly.
        let inRunningSummaryMarker = false;
        let runningSummaryMarkerBuffer = '';
        function appendToFullText(str) {
          if (!str) return;
          if (inRunningSummaryMarker) { runningSummaryMarkerBuffer += str; return; }
          const nulIdx = str.indexOf('\u0000');
          if (nulIdx === -1) { fullText += str; return; }
          fullText += str.slice(0, nulIdx);
          inRunningSummaryMarker = true;
          runningSummaryMarkerBuffer = str.slice(nulIdx);
        }
        // Decodes runningSummaryMarkerBuffer (expected shape: \u0000RSUM\u0000<base64>\u0000)
        // once the stream has fully ended -- returns null (no update) on anything malformed,
        // same fail-safe spirit as the server side: a corrupted/incomplete marker must never
        // throw or corrupt the real answer that already rendered successfully. Deliberately NOT
        // anchored to the start/end of the buffer (unlike the original version of this function):
        // server.py's NCERT_SECTIONS test feature (see decodeNcertSectionsMarker below) can append
        // its own \u0000NCSEC\u0000...\u0000 marker BEFORE this one in the same trailer, so RSUM's
        // own marker is searched for anywhere in the buffer rather than assumed to be the only
        // thing in it.
        function decodeRunningSummaryMarker() {
          const m = runningSummaryMarkerBuffer.match(/\u0000RSUM\u0000([A-Za-z0-9+/=]+)\u0000?/);
          if (!m) return null;
          try {
            const bytes = Uint8Array.from(atob(m[1]), c => c.charCodeAt(0));
            return new TextDecoder('utf-8').decode(bytes) || null;
          } catch (e) { return null; }
        }
        // "From NCERT" test feature (NCERT_SECTIONS_ENABLED, default off -- see server.py). Same
        // out-of-band trailer mechanism as RSUM above, different tag, decoded from the same shared
        // buffer independently of it. Payload is base64-encoded JSON: a list of {quote, citation}
        // objects, already mechanically verified server-side (_verify_ncert_quotes) -- nothing
        // here re-checks them, this only renders what the server already decided was safe to show.
        function decodeNcertSectionsMarker() {
          const m = runningSummaryMarkerBuffer.match(/\u0000NCSEC\u0000([A-Za-z0-9+/=]+)\u0000?/);
          if (!m) return null;
          try {
            const bytes = Uint8Array.from(atob(m[1]), c => c.charCodeAt(0));
            const parsed = JSON.parse(new TextDecoder('utf-8').decode(bytes));
            return (Array.isArray(parsed) && parsed.length) ? parsed : null;
          } catch (e) { return null; }
        }
        // PDFs staying attached for the whole chat (see server.py's _resolve_chat_pdfs): same
        // out-of-band trailer mechanism as RSUM/NCSEC above, carrying this turn's refreshed
        // Gemini Files API uri/expiry back, keyed by the same chat-upload:// ref each PDF message
        // is already tracked under. Payload is base64-encoded JSON: {ref: {uri, expiry}, ...}.
        function decodePdfFileInfoMarker() {
          const m = runningSummaryMarkerBuffer.match(/\u0000PDFINFO\u0000([A-Za-z0-9+/=]+)\u0000?/);
          if (!m) return null;
          try {
            const bytes = Uint8Array.from(atob(m[1]), c => c.charCodeAt(0));
            const parsed = JSON.parse(new TextDecoder('utf-8').decode(bytes));
            return (parsed && typeof parsed === 'object' && Object.keys(parsed).length) ? parsed : null;
          } catch (e) { return null; }
        }
        // Set when the answer was cut off by the provider's own max_tokens (server.py's
        // OUTPUT_CAPPED_MARKER_PREFIX) -- same out-of-band trailer mechanism as RSUM/NCSEC/
        // PDFINFO above, but with no payload: its mere presence in the buffer is the whole
        // signal. Used only to show a muted notice in the rendered bubble; never added to
        // fullText, so it never reaches what actually gets saved to requestConversation/Supabase.
        function decodeOutputCappedMarker() {
          return /\u0000CAPPED\u0000/.test(runningSummaryMarkerBuffer);
        }
        // Carries whichever provider actually produced the visible answer text (server.py's
        // ANSWER_MODEL_MARKER_PREFIX) -- same out-of-band trailer mechanism as RSUM/NCSEC/PDFINFO/
        // CAPPED above. Saved onto the message's own `model` field below so a later thumbs up/down
        // can read the real provider straight off this exact answer (POST /feedback re-reads the
        // saved chats row server-side) instead of guessing afterward from provider_usage_log by
        // timing -- see server.py's _infer_feedback_model for why that guess is unreliable.
        function decodeAnswerModelMarker() {
          const m = runningSummaryMarkerBuffer.match(/\u0000AIMODEL\u0000([A-Za-z0-9+/=]+)\u0000?/);
          if (!m) return null;
          try {
            const bytes = Uint8Array.from(atob(m[1]), c => c.charCodeAt(0));
            return new TextDecoder('utf-8').decode(bytes) || null;
          } catch (e) { return null; }
        }
        // Writes a refreshed uri/expiry onto every message in requestConversation whose own .pdf
        // ref matches -- mutates the SAME objects the next client.from('chats').update(...) call
        // already persists verbatim, so this needs no save of its own; it just has to run before
        // that call, which every branch below already does (right after this is decoded).
        function applyPdfFileInfoUpdates(fileInfo) {
          if (!fileInfo) return;
          for (const msg of requestConversation) {
            const info = msg && msg.pdf && fileInfo[msg.pdf];
            if (info) { msg.pdfGeminiUri = info.uri || undefined; msg.pdfGeminiExpiry = info.expiry || undefined; }
          }
        }
        // renderNcertSectionsCardHtml is now top-level (see its own comment, near
        // extractAnswerMeta) so addMessageRow/switchVersion can render the same card on
        // reload/version-switch -- this scope still just calls it, unchanged.

        // server.py's second-pass verification (a narrow fix for a Qwen failure on multi-object
        // numerical problems -- see _stream_qwen_verified there) can't stream token-by-token: the
        // full answer is generated AND checked server-side before anything is sent, so it arrives
        // as one already-complete block instead of a natural trickle. It's flagged by a leading
        // "SIMULATED_STREAM: yes\n" marker line, peeked for here (at the byte level, before
        // anything touches the VISUAL_INTENT/AMBIGUOUS detection below) so a normal response's own
        // leading marker line is never disturbed when this one isn't present. When it IS present,
        // the (already fully backend-buffered) rest of the response is drained immediately, then
        // replayed back through the exact same per-character loop below via nextChunk() at a
        // synthetic pace -- so it looks identical to real streaming instead of appearing all at
        // once. Keeps the existing thinking indicator up (with a swapped phrase) through this
        // drain instead of removing it early, since the real answer text hasn't arrived yet.
        const SIMULATED_STREAM_MARKER = 'SIMULATED_STREAM: yes\n';
        const SIMULATED_TYPE_CHUNK_CHARS = 3;
        const SIMULATED_TYPE_DELAY_MS = 12; // ~250 chars/sec -- tuned to match real streaming pace
        let primedValue = null; // Uint8Array already read during the peek, fed as the first real chunk when this ISN'T a simulated stream
        let simulatedTextRemaining = null; // full answer text (string), consumed in small paced pieces once set
        {
          let peekBytes = new Uint8Array(0);
          while (peekBytes.length < 64) {
            const { done, value } = await reader.read();
            if (done) break;
            const combined = new Uint8Array(peekBytes.length + value.length);
            combined.set(peekBytes, 0);
            combined.set(value, peekBytes.length);
            peekBytes = combined;
            if (new TextDecoder().decode(peekBytes).indexOf('\n') !== -1) break;
          }
          const peekText = new TextDecoder().decode(peekBytes);
          const nlIdx = peekText.indexOf('\n');
          if (nlIdx !== -1 && peekText.slice(0, nlIdx + 1) === SIMULATED_STREAM_MARKER) {
            if (typingRow) {
              // Stop the generic phrase-cycling interval first -- it fires every 2s regardless
              // and would otherwise stomp this custom text right back to a generic phrase on its
              // next tick (confirmed live: "Double-checking the numbers..." appeared, then
              // reverted to "Thinking..." ~600ms later without this).
              clearInterval(typingRow._thinkingInterval);
              const thinkingTextEl = typingRow.querySelector('.thinking-text');
              if (thinkingTextEl) thinkingTextEl.textContent = t('chat', 'thinkingPhraseVerifying');
            }
            let rest = peekText.slice(nlIdx + 1);
            while (true) {
              const { done, value } = await reader.read();
              if (done) break;
              rest += decoder.decode(value, { stream: true });
            }
            simulatedTextRemaining = rest;
          } else {
            primedValue = peekBytes; // not our marker -- feed these exact bytes into the main loop unchanged
          }
        }
        async function nextChunk() {
          if (simulatedTextRemaining !== null) {
            if (simulatedTextRemaining.length === 0) return { done: true, value: undefined, preDecoded: true };
            await new Promise(r => setTimeout(r, SIMULATED_TYPE_DELAY_MS));
            const piece = simulatedTextRemaining.slice(0, SIMULATED_TYPE_CHUNK_CHARS);
            simulatedTextRemaining = simulatedTextRemaining.slice(SIMULATED_TYPE_CHUNK_CHARS);
            return { done: false, value: piece, preDecoded: true };
          }
          if (primedValue !== null) {
            const v = primedValue;
            primedValue = null;
            return { done: false, value: v, preDecoded: false };
          }
          return await reader.read();
        }

        // VISUAL_INTENT: [yes/no] is a hidden backend-only signal the model puts as the literal
        // first line (server.py SYSTEM_PROMPT rule 10) -- must never reach the screen, not even
        // for a flash mid-stream, so it's stripped here at the source (before it ever joins
        // fullText) rather than in extractAnswerMeta, which only runs once streaming is done.
        // Fail-safe per spec: if the tag is missing/malformed, default to 'no' and flush whatever
        // was buffered unchanged -- never block real content waiting for a tag that isn't coming.
        let visualIntentBuffer = '';
        let visualIntentResolved = false;
        let visualIntent = 'no';
        const VISUAL_INTENT_BUFFER_CAP = 64;
        // AMBIGUOUS: yes is a second, mutually-exclusive first-line marker (server.py SYSTEM_PROMPT
        // rule 11) -- when present, the rest of the stream is CLARIFY_TYPE/QUESTION/OPTION lines,
        // not answer text, so it must never be handed to renderStreamingText at all.
        let isClarification = false;
        // PLANNER_TASK: yes / PLANNER_UPGRADE: yes are two more mutually-exclusive first-line
        // markers (see server.py's _planner_task_card_response/_planner_upgrade_response) --
        // the chat-quick-add-to-Planner short-circuit never streams a real model answer, so
        // like AMBIGUOUS this is never handed to renderStreamingText either.
        let isPlannerTask = false;
        let isPlannerUpgrade = false;
        // PLANNER_AUTO_ADD: yes / PLANNER_MULTI: yes are the same kind of marker, for the two
        // other shapes stream_response's planner branch can now yield (see
        // _planner_auto_add_response/_planner_multi_task_response) -- a single clear task that
        // gets added immediately with an Undo, or several tasks at once in one tick-list card.
        let isPlannerAutoAdd = false;
        let isPlannerMulti = false;
        // FILE_SUMMARY: yes is server.py's own file-only-turn marker (see _is_file_only_turn/
        // FILE_SUMMARY_MARKER there) -- a fresh image/PDF with no real question attached got a
        // short describe-and-ask reply instead of a solved answer. Unlike the planner/
        // clarification flags above, the content AFTER this marker is just an ordinary streamed
        // reply (stripped and rendered through the ordinary renderStreamingText path below, same
        // as the "conv" -- DOUBT_TYPE: conversational -- case), so this is read after the loop
        // only to skip the rating row and the Diagram/PYQ button row, never to change how the
        // text itself renders.
        let isFileSummary = false;

        // Set inline, the moment VISUAL_INTENT: yes resolves below -- read after the loop to
        // decide the "Show Diagram" button (skipped if already auto-embedded). Declared here,
        // not after the loop like the old single fetch-after-streaming call this replaced, since
        // the diagram-first flow now resolves and (if matched) embeds these during streaming,
        // before any answer text has rendered at all.
        let diagramPrefetch = null;
        let isAutoEmbed = false;

        // Diagram/PYQ availability prefetch: starts the /reply-availability round trip (the
        // network call attachAnswerActions below used to only start AFTER the whole answer had
        // finished streaming, which is what made the button appear late) the moment the answer's
        // own "Chapter:" header line has fully arrived, instead of waiting for the entire reply.
        // That header line is always written first (same assumption renderStreamingText's
        // per-tick metaHtml swap above already relies on), so by the time the rest of the answer
        // has streamed in -- normally several more seconds -- this fetch has usually already
        // resolved, and attachAnswerActions below just reads the settled result instead of
        // starting a fresh fetch and making the student wait for it.
        let earlyAvailabilityPromise = null;
        let earlyAvailabilityStarted = false;
        // Mirrors server.py's DIAGRAM_CHAPTER_LINE_RE stop-at-newline semantics (`chapter:\s*(.+)`,
        // not DOTALL, so it stops at the first '\n'): true only once a newline exists somewhere
        // after the first "chapter:" occurrence in the streamed-so-far text, meaning both
        // extractAnswerMeta's chapterText here and the server's own extract_chapter_candidate are
        // already at their final value and can only ever re-derive the exact same result from any
        // longer prefix of the same text -- safe to fetch on, never a value that could still change.
        function chapterHeaderClosed(text) {
          const idx = text.search(/chapter:/i);
          return idx !== -1 && text.indexOf('\n', idx) !== -1;
        }

        while (true) {
          if (streamController && streamController.signal.aborted) break;
          const { done, value, preDecoded } = await nextChunk();
          if (done) break;
          // Swap the thinking indicator out the instant real content starts arriving --
          // everything before this point (NCERT search, model routing, first token -- or for a
          // simulated stream, also the full generation + verification wait, per the block above)
          // is exactly the gap this indicator exists to cover.
          if (value && value.length > 0) {
            removeTypingRow();
            ensureAiRow();
          }
          const chunk = preDecoded ? value : decoder.decode(value);
          for (let i = 0; i < chunk.length; i++) {
            if (streamController && streamController.signal.aborted) break;
            if (!visualIntentResolved) {
              visualIntentBuffer += chunk[i];
              const nlIdx = visualIntentBuffer.indexOf('\n');
              if (nlIdx !== -1) {
                const firstLine = visualIntentBuffer.slice(0, nlIdx);
                const rest = visualIntentBuffer.slice(nlIdx + 1);
                const m = firstLine.match(/^\s*VISUAL_INTENT:\s*(yes|no)\s*$/i);
                const amb = firstLine.match(/^\s*AMBIGUOUS:\s*(yes|no)\s*$/i);
                // DOUBT_TYPE: conversational is a third, mutually-exclusive first-line marker
                // (server.py SYSTEM_PROMPT, conversational-classification gate) -- same shape as
                // VISUAL_INTENT/AMBIGUOUS but no downstream signal to set from it (no diagram
                // prefetch, no clarification parsing), just strip the marker line itself. Missing
                // this case here was the actual bug: it fell through to the plain "not our line"
                // else branch below, which flushes the buffered text (marker line included)
                // straight into fullText -- exactly the leaked "DOUBT_TYPE: conversational" text.
                const conv = firstLine.match(/^\s*DOUBT_TYPE:\s*conversational\s*$/i);
                // server.py's FILE_SUMMARY_MARKER -- see isFileSummary's own declaration above.
                const fileSummary = firstLine.match(/^\s*FILE_SUMMARY:\s*yes\s*$/i);
                // Two more mutually-exclusive first-line markers -- see the isPlannerTask/
                // isPlannerUpgrade declarations above for what follows each.
                const plannerTask = firstLine.match(/^\s*PLANNER_TASK:\s*(yes|no)\s*$/i);
                const plannerUpgrade = firstLine.match(/^\s*PLANNER_UPGRADE:\s*(yes|no)\s*$/i);
                const plannerAutoAdd = firstLine.match(/^\s*PLANNER_AUTO_ADD:\s*(yes|no)\s*$/i);
                const plannerMulti = firstLine.match(/^\s*PLANNER_MULTI:\s*(yes|no)\s*$/i);
                visualIntentResolved = true;
                if (amb && amb[1].toLowerCase() === 'yes') {
                  isClarification = true;
                  appendToFullText(rest); // CLARIFY_TYPE/QUESTION/OPTION lines -- parsed after the loop, never rendered live
                } else if (m) {
                  visualIntent = m[1].toLowerCase();
                  appendToFullText(rest);
                } else if (conv) {
                  appendToFullText(rest);
                } else if (fileSummary) {
                  isFileSummary = true;
                  appendToFullText(rest);
                } else if (plannerTask && plannerTask[1].toLowerCase() === 'yes') {
                  isPlannerTask = true;
                  appendToFullText(rest); // TITLE:/DUE: lines + the one-line reply -- parsed after the loop
                } else if (plannerUpgrade && plannerUpgrade[1].toLowerCase() === 'yes') {
                  isPlannerUpgrade = true;
                  appendToFullText(rest);
                } else if (plannerAutoAdd && plannerAutoAdd[1].toLowerCase() === 'yes') {
                  isPlannerAutoAdd = true;
                  appendToFullText(rest); // TITLE:/DUE: lines -- parsed after the loop, POST /todos happens there
                } else if (plannerMulti && plannerMulti[1].toLowerCase() === 'yes') {
                  isPlannerMulti = true;
                  appendToFullText(rest); // TRUNCATED:/TASK: lines + the one-line reply -- parsed after the loop
                } else {
                  appendToFullText(visualIntentBuffer); // not our line -- flush unchanged, keep default 'no'
                }
                // Diagram-first: the instant VISUAL_INTENT is known to be yes, pause handing any
                // more of the answer to the renderer and resolve the diagram lookup right here --
                // before a single character of the actual answer text has been shown. The
                // underlying fetch response just buffers incoming bytes while this await is in
                // flight (a few hundred ms typically -- match_diagrams is a fast RPC, and text
                // generation keeps running server-side the whole time regardless), so nothing is
                // lost or re-requested; only the client's own rendering of it pauses. Matches
                // using pyqSearchText (the student's own question) with an empty `answer` --
                // skips the chapter-filter narrowing the post-stream call used to do, trading a
                // small amount of match precision (immaterial against today's small, topically
                // distinct diagram catalog -- see chat_diagram_matching memory) for not needing
                // to wait for the model to have written a Chapter: line yet, which is the
                // whole point here. VISUAL_INTENT: no is entirely unaffected -- diagramPrefetch
                // simply never gets set, and the loop below behaves exactly as it always has.
                if (visualIntent === 'yes') {
                  const pendingEl = showDiagramPendingIndicator(bubble, textArea);
                  diagramPrefetch = await fetchDiagramMatch(pyqSearchText, '');
                  pendingEl.remove();
                  isAutoEmbed = !!(diagramPrefetch && diagramPrefetch.matched && diagramPrefetch.similarity >= DIAGRAM_HIGH_CONFIDENCE_THRESHOLD);
                  if (isAutoEmbed) {
                    insertAutoEmbedDiagram(bubble, textArea, diagramPrefetch);
                  }
                }
              } else if (visualIntentBuffer.length >= VISUAL_INTENT_BUFFER_CAP) {
                visualIntentResolved = true;
                appendToFullText(visualIntentBuffer); // gave up looking for the tag -- flush as-is
              }
            } else {
              appendToFullText(chunk[i]);
            }
            const now = Date.now();
            if (!isClarification && !isPlannerTask && !isPlannerUpgrade && !isPlannerAutoAdd && !isPlannerMulti && now - lastRenderTime >= RENDER_THROTTLE_MS) {
              renderStreamingText(textArea, stripStreamErrorMarker(fullText).text);
              lastRenderTime = now;
              // Deliberately no scrollBottom() here -- the one scrollBottom() call made when the
              // typing indicator first appears (see above, right after streamAIResponse starts)
              // already brings the new response into view; repeating it on every throttled render
              // tick as more tokens arrive would keep dragging the student down instead of letting
              // them read from the top of the answer or scroll freely while it streams.
              if (!earlyAvailabilityStarted) {
                const soFar = stripStreamErrorMarker(fullText).text;
                if (chapterHeaderClosed(soFar)) {
                  const { chapterText: earlyChapterText } = extractAnswerMeta(soFar);
                  if (earlyChapterText) {
                    earlyAvailabilityStarted = true;
                    earlyAvailabilityPromise = fetchReplyAvailability(pyqSearchText, soFar, earlyChapterText);
                  }
                }
              }
            }
            // Yielding here is only to let the browser get a paint in between throttled
            // renders above, not to pace the reveal -- doing it every character (previously
            // await'd unconditionally) cost 8-12+ real seconds per answer once you account for
            // setTimeout's actual ~4ms floor on rapidly-repeated calls (browsers clamp nested/
            // rapid timers well above the requested 1ms), on top of the 100ms render throttle
            // already doing the real pacing work.
            if (i % 50 === 0) await new Promise(r => setTimeout(r, 1));
          }
        }
        // Stream ended while still buffered, waiting for a newline that's never coming and never
        // reached the 64-char cap either -- happens when the model's ENTIRE response is short
        // with no trailing newline at all. Confirmed live: server.py's own matching fix (the
        // rule-11 checkpoint buffer there has the identical "only flushes on a newline" shape)
        // was needed because Qwen sometimes returns just "DOUBT_TYPE: conversational" and stops
        // generating right there -- server.py now flushes that as one final chunk instead of
        // silently dropping it, but this loop's own per-character buffer had the exact same gap:
        // without this, that flushed fragment would sit in visualIntentBuffer forever, never
        // added to fullText, and the student would still see a genuinely empty bubble even
        // though the server sent real content. Runs the same three first-line checks the
        // per-character loop above does, no newline required, so a legitimate marker still gets
        // stripped instead of leaking as raw text -- the exact bug DOUBT_TYPE handling exists to
        // prevent in the first place.
        if (!visualIntentResolved && visualIntentBuffer) {
          visualIntentResolved = true;
          const trimmed = visualIntentBuffer.trim();
          const m = trimmed.match(/^VISUAL_INTENT:\s*(yes|no)$/i);
          const amb = trimmed.match(/^AMBIGUOUS:\s*(yes|no)$/i);
          const conv = trimmed.match(/^DOUBT_TYPE:\s*conversational$/i);
          const fileSummary = trimmed.match(/^FILE_SUMMARY:\s*yes$/i);
          const plannerTask = trimmed.match(/^PLANNER_TASK:\s*(yes|no)$/i);
          const plannerUpgrade = trimmed.match(/^PLANNER_UPGRADE:\s*(yes|no)$/i);
          const plannerAutoAdd = trimmed.match(/^PLANNER_AUTO_ADD:\s*(yes|no)$/i);
          const plannerMulti = trimmed.match(/^PLANNER_MULTI:\s*(yes|no)$/i);
          if (amb && amb[1].toLowerCase() === 'yes') {
            isClarification = true; // nothing follows it -- parseClarification below fails safe on an empty body
          } else if (m) {
            visualIntent = m[1].toLowerCase();
          } else if (conv) {
            // whole buffer WAS just the marker -- nothing left to add
          } else if (fileSummary) {
            isFileSummary = true; // whole buffer WAS just the marker -- nothing left to add
          } else if (plannerTask && plannerTask[1].toLowerCase() === 'yes') {
            isPlannerTask = true; // nothing follows it -- the title-parse fallback below fails safe
          } else if (plannerUpgrade && plannerUpgrade[1].toLowerCase() === 'yes') {
            isPlannerUpgrade = true;
          } else if (plannerAutoAdd && plannerAutoAdd[1].toLowerCase() === 'yes') {
            isPlannerAutoAdd = true; // nothing follows it -- the title-parse fallback below fails safe
          } else if (plannerMulti && plannerMulti[1].toLowerCase() === 'yes') {
            isPlannerMulti = true; // nothing follows it -- no TASK: lines means the card renders empty, same fail-safe shape
          } else {
            appendToFullText(visualIntentBuffer);
          }
        }
        // Resolved once the stream has fully ended -- see decodeRunningSummaryMarker's own
        // comment. null (no marker this turn, or a malformed one) means "nothing to update";
        // the message object below simply doesn't get a .runningSummary set, and the backward
        // scan in streamAIResponse's own request-building code naturally keeps using whatever
        // it already had.
        const newRunningSummary = inRunningSummaryMarker ? decodeRunningSummaryMarker() : null;
        const newNcertSectionsQuotes = inRunningSummaryMarker ? decodeNcertSectionsMarker() : null;
        const answerWasCapped = inRunningSummaryMarker ? decodeOutputCappedMarker() : false;
        const newAnswerModel = inRunningSummaryMarker ? decodeAnswerModelMarker() : null;
        // Applied here, before any of the persistence branches below -- every one of them ends
        // in a client.from('chats').update({ messages: requestConversation }) that must already
        // see these refreshed uri/expiry values on whichever message(s) they belong to.
        if (inRunningSummaryMarker) applyPdfFileInfoUpdates(decodePdfFileInfoMarker());
        removeTypingRow(); // safety net -- covers a done-with-no-value edge case (empty response)
        ensureAiRow();

        if (isClarification) {
          // Clarifying questions are a dead-end turn on their own -- no diagram/PYQ buttons, no
          // alternate-method toggle, no extractAnswerMeta citation parsing (there's no answer to
          // cite yet). Still needs the same persistence steps as a real answer so the clarify
          // turn survives a reload/sidebar-switch, just the abbreviated version.
          renderClarifyUI(bubble, textArea, parseClarification(fullText), pyqSearchText);

          if (retryTarget) {
            // Rare edge case: retrying a real answer landed on a clarification instead. There's
            // no sensible "version" of an answer vs. a clarifying question, so this replaces the
            // slot outright rather than appending to versions -- and since clarify turns never
            // get an actions row, any stale Retry/version-nav row from the answer it replaced
            // must go with it (nothing left that's retriable in place here).
            requestConversation[aiIndex] = { role: 'ai', text: fullText, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined };
            const oldActions = aiRow.querySelector('.message-actions');
            if (oldActions) oldActions.remove();
          } else {
            requestConversation.push({ role: 'ai', text: fullText, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined });
          }

          if (pendingSidebarSave) {
            await pendingSidebarSave;
            pendingSidebarSave = null;
          }

          const conv = conversations.find(c => c.id === requestChatId || c.supabaseId === requestChatId);
          if (conv) conv.messages = requestConversation;

          const { data: { session: sessionAfter } } = await client.auth.getSession();
          if (sessionAfter && conv && conv.supabaseId) {
            await client.from('chats').update({ messages: requestConversation }).eq('id', conv.supabaseId).eq('user_id', sessionAfter.user.id);
          }
          refreshUsageBanner();
        } else if (isPlannerTask || isPlannerUpgrade) {
          // Chat quick-add to Planner (see server.py's _has_planner_trigger/_extract_planner_task):
          // like a clarifying question, this is a dead-end turn on its own -- no diagram/PYQ
          // buttons, no alternate-method toggle, no versions/retry-stacking. Mirrors the
          // isClarification branch's own persistence shape above, just with a confirm card (or an
          // upgrade button for Free) instead of clarify options. See renderPlannerTaskCard/
          // renderPlannerUpgradeCard and addMessageRow's own msgObj.plannerCard/plannerUpgrade
          // check for how the exact same card is rebuilt on reload from the persisted fields.
          let title = '', due = null, reply = fullText.trim();
          if (isPlannerTask) {
            const titleMatch = fullText.match(/^\s*TITLE:\s*(.*)$/im);
            const dueMatch = fullText.match(/^\s*DUE:\s*(.*)$/im);
            title = titleMatch ? titleMatch[1].trim() : '';
            const dueRaw = dueMatch ? dueMatch[1].trim() : '';
            due = dueRaw || null;
            const blankIdx = fullText.search(/\n\s*\n/);
            reply = (blankIdx !== -1 ? fullText.slice(blankIdx) : '').trim();
          }
          if (!reply) reply = t('chat', 'emptyReplyFallback');
          textArea.innerHTML = parseWithMath(reply);

          const hasCard = isPlannerTask && !!title; // fails safe to a plain reply if TITLE was somehow empty/missing
          const msgIndex = retryTarget ? aiIndex : requestConversation.length;
          const aiMsg = { role: 'ai', text: reply, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined };
          if (hasCard) aiMsg.plannerCard = { title, due, status: 'pending' };
          if (isPlannerUpgrade) aiMsg.plannerUpgrade = true;
          if (retryTarget) {
            requestConversation[aiIndex] = aiMsg;
            const oldActions = aiRow.querySelector('.message-actions');
            if (oldActions) oldActions.remove();
          } else {
            requestConversation.push(aiMsg);
          }

          if (hasCard) renderPlannerTaskCard(bubble, textArea, msgIndex, title, due, 'pending');
          else if (isPlannerUpgrade) renderPlannerUpgradeCard(bubble, textArea);

          if (pendingSidebarSave) {
            await pendingSidebarSave;
            pendingSidebarSave = null;
          }

          const conv = conversations.find(c => c.id === requestChatId || c.supabaseId === requestChatId);
          if (conv) conv.messages = requestConversation;

          const { data: { session: sessionAfter } } = await client.auth.getSession();
          if (sessionAfter && conv && conv.supabaseId) {
            await client.from('chats').update({ messages: requestConversation }).eq('id', conv.supabaseId).eq('user_id', sessionAfter.user.id);
          }
          refreshUsageBanner();
        } else if (isPlannerAutoAdd) {
          // A single, clear task (see _extract_planner_task's own "confident" field) -- the
          // server never writes to todo_tasks itself (see stream_response's own comment on why),
          // so this is the one place that actually calls POST /todos for a message-typed task,
          // then shows "Added to your Planner: ..." with an Undo button instead of the confirm
          // card isPlannerTask shows for anything less clear-cut.
          const titleMatch = fullText.match(/^\s*TITLE:\s*(.*)$/im);
          const dueMatch = fullText.match(/^\s*DUE:\s*(.*)$/im);
          const title = titleMatch ? titleMatch[1].trim() : '';
          const due = dueMatch ? (dueMatch[1].trim() || null) : null;
          const msgIndex = retryTarget ? aiIndex : requestConversation.length;
          let aiMsg;
          if (!title) {
            const fallback = t('chat', 'emptyReplyFallback');
            textArea.innerHTML = parseWithMath(fallback);
            aiMsg = { role: 'ai', text: fallback, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined };
          } else {
            textArea.innerHTML = '';
            const result = await _postPlannerAutoAdd(title, due);
            if (result.planRequired) {
              renderPlannerUpgradeCard(bubble, textArea);
              aiMsg = { role: 'ai', text: '', time: new Date().toISOString(), plannerUpgrade: true, runningSummary: newRunningSummary || undefined };
            } else if (result.ok) {
              const labelText = t('chat', 'plannerAutoAddedText').replace('{title}', title).replace('{date}', _todoDueDateLabel(result.due_date));
              renderPlannerAutoAddRow(textArea, labelText, result.taskId, msgIndex);
              aiMsg = { role: 'ai', text: labelText, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined };
            } else {
              const errText = result.errorText || t('chat', 'plannerCardError');
              textArea.innerHTML = parseWithMath(errText);
              aiMsg = { role: 'ai', text: errText, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined };
            }
          }
          if (retryTarget) {
            requestConversation[aiIndex] = aiMsg;
            const oldActions = aiRow.querySelector('.message-actions');
            if (oldActions) oldActions.remove();
          } else {
            requestConversation.push(aiMsg);
          }

          if (pendingSidebarSave) {
            await pendingSidebarSave;
            pendingSidebarSave = null;
          }

          const conv = conversations.find(c => c.id === requestChatId || c.supabaseId === requestChatId);
          if (conv) conv.messages = requestConversation;

          const { data: { session: sessionAfter } } = await client.auth.getSession();
          if (sessionAfter && conv && conv.supabaseId) {
            await client.from('chats').update({ messages: requestConversation }).eq('id', conv.supabaseId).eq('user_id', sessionAfter.user.id);
          }
          refreshUsageBanner();
        } else if (isPlannerMulti) {
          // Two to five tasks at once (see _extract_planner_task's own 5-task cap) -- one card,
          // each task tick-boxed, nothing added until the student taps "Add selected" (see
          // renderPlannerMultiCard/_submitPlannerMultiCard).
          const truncatedMatch = fullText.match(/^\s*TRUNCATED:\s*(yes|no)\s*$/im);
          const truncated = !!(truncatedMatch && truncatedMatch[1].toLowerCase() === 'yes');
          const tasks = Array.from(fullText.matchAll(/^\s*TASK:\s*(.*)$/img)).map(m => {
            const line = m[1];
            const idx = line.indexOf('|');
            const taskTitle = (idx === -1 ? line : line.slice(0, idx)).trim();
            const taskDue = (idx === -1 ? '' : line.slice(idx + 1)).trim();
            return { title: taskTitle, due: taskDue || null, status: 'pending' };
          }).filter(task => task.title);
          const blankIdx = fullText.search(/\n\s*\n/);
          const reply = (blankIdx !== -1 ? fullText.slice(blankIdx) : '').trim() || t('chat', 'emptyReplyFallback');
          textArea.innerHTML = parseWithMath(reply);

          const hasCard = tasks.length > 0;
          const msgIndex = retryTarget ? aiIndex : requestConversation.length;
          const aiMsg = { role: 'ai', text: reply, time: new Date().toISOString(), runningSummary: newRunningSummary || undefined };
          if (hasCard) aiMsg.plannerMulti = { tasks, truncated };
          if (retryTarget) {
            requestConversation[aiIndex] = aiMsg;
            const oldActions = aiRow.querySelector('.message-actions');
            if (oldActions) oldActions.remove();
          } else {
            requestConversation.push(aiMsg);
          }

          if (hasCard) renderPlannerMultiCard(textArea, tasks, msgIndex);

          if (pendingSidebarSave) {
            await pendingSidebarSave;
            pendingSidebarSave = null;
          }

          const conv = conversations.find(c => c.id === requestChatId || c.supabaseId === requestChatId);
          if (conv) conv.messages = requestConversation;

          const { data: { session: sessionAfter } } = await client.auth.getSession();
          if (sessionAfter && conv && conv.supabaseId) {
            await client.from('chats').update({ messages: requestConversation }).eq('id', conv.supabaseId).eq('user_id', sessionAfter.user.id);
          }
          refreshUsageBanner();
        } else {

        // indexOf, not just stripStreamErrorMarker's own leading-prefix check: a provider
        // failure AFTER the primary already streamed some real answer text lands the SAME
        // STREAM_ERROR_MARKER chunk further into fullText, not at its very start (server.py's
        // outer catch-all yields it as one more chunk in the same successful HTTP response,
        // it's never a separate failed request) -- see stream_response's own "Dropped-answer
        // billing" comment for why that's a real, reachable shape, not just a fetch exception.
        const errorMarkerIdx = fullText.indexOf(STREAM_ERROR_MARKER);
        if (errorMarkerIdx === 0) {
          // server.py's friendly-error marker (STREAM_ERROR_MARKER) -- this turn failed before
          // producing anything real at all, so show the message like a plain AI reply but treat
          // it as a dead end: no metaHtml/diagram/PYQ buttons, no alternate-method lookup, and
          // never saved to requestConversation/Supabase, so a reload or retry never replays a
          // stale error as if it were the real answer.
          textArea.innerHTML = parseWithMath(fullText.slice(STREAM_ERROR_MARKER.length));
          refreshUsageBanner();
        } else if (errorMarkerIdx > 0) {
          // Real content DID stream before the error -- same "keep what the student already
          // saw" treatment as streamAIResponse's own catch block, not the dead-end case above.
          const partialText = fullText.slice(0, errorMarkerIdx).trim();
          if (partialText) {
            saveUnfinishedAnswer(aiIndex, partialText, retryTarget);
          } else {
            textArea.innerHTML = parseWithMath(fullText.slice(errorMarkerIdx + STREAM_ERROR_MARKER.length));
          }
          refreshUsageBanner();
        } else {

        // Backstop for the rare case where the model's entire completion was just a stripped
        // marker line with nothing else at all (confirmed live: Qwen returning only
        // "DOUBT_TYPE: conversational" and stopping generation right there, for an unusual/
        // off-topic input) -- fullText ends up genuinely empty after all the stripping above,
        // which would otherwise render as a silent, blank bubble despite the request having
        // technically succeeded. Replacing fullText itself (not just what's shown this one time)
        // means the fallback is also what gets saved to requestConversation/Supabase, so a
        // reload shows the same honest fallback instead of blank again -- consistent with every
        // other render path rather than a render-time-only patch.
        if (!fullText.trim()) {
          fullText = t('chat', 'emptyReplyFallback');
        }
        const { cleanText: cleanFullText, metaHtml, chapterText } = extractAnswerMeta(fullText, !!(newNcertSectionsQuotes && newNcertSectionsQuotes.length));
        // Render-only notice (see decodeOutputCappedMarker above) -- never folded into fullText,
        // so it never reaches aiMsg.text/newVersion.text below and so never gets saved.
        const cappedNoticeHtml = answerWasCapped ? `<div class="capped-notice">${escapeHtml(t('chat', 'answerCapped'))}</div>` : '';
        textArea.innerHTML = metaHtml + parseWithMath(cleanFullText) + renderNcertSectionsCardHtml(newNcertSectionsQuotes) + cappedNoticeHtml;
        hydrateNcertFigureImages(textArea);
        await renderMermaidBlocksIn(textArea);

        // diagramPrefetch/isAutoEmbed were already resolved (and, if matched, already embedded
        // via insertAutoEmbedDiagram) inline in the loop above, the moment VISUAL_INTENT: yes
        // was known -- nothing left to do here for that case. VISUAL_INTENT: no never touches
        // either variable, so the button logic below simply never applies to it, same as before.

        // metaHtml (NEET Importance/Chapter) is only ever present on a real academic answer --
        // server.py's SYSTEM_PROMPT now skips both entirely for a conversational reply (see
        // DOUBT_TYPE), and VISUAL_INTENT/diagramPrefetch never even get set for one either (no
        // VISUAL_INTENT line to trigger the prefetch above). Gating the whole button row on the
        // same signal means a greeting/small-talk reply never gets Diagram/PYQ buttons, instead
        // of just hiding metadata and leaving buttons that would still trigger a real (wasted)
        // lookup on click.
        // The actual attachAnswerActions(...) call is deferred to just after aiMsg exists below
        // (same metaHtml gate) -- it caches its result onto aiMsg keyed by version index, and
        // aiMsg isn't constructed yet at this point in a fresh (non-retry) generation.

        // Fire-and-forget, deliberately not awaited -- must never delay the primary answer's
        // own finish (usage banner refresh, scroll settle, send button re-enable, etc.). Skipped
        // for image/PDF doubts since those never go through the shared cache this reuses anyway.
        // Same metaHtml gate as the Diagram/PYQ button row above -- a conversational reply (no
        // NEET Importance/Chapter line) was never a real doubt with an "alternate method" to
        // begin with, so this used to burn a real LLM call on every "hello". isFileSummary is
        // explicit here (not just relying on metaHtml staying empty) for the same reason the
        // rating row and attachAnswerActions below both check it directly too -- a describe-
        // and-ask reply was never a solved answer, so none of these belong on it.
        if (metaHtml && !isFileSummary && !(options.images && options.images.length) && !options.pdf) {
          ensureAlternateMethod(questionText, fullText, getLang(), historyLen === 0).then(altText => {
            if (altText) appendAlternateMethodToggle(bubble, altText);
          });
        }

        const aiNow = new Date();
        const aiTimeStr = aiNow.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        // Save the matched diagram alongside the text when auto-embedded, or a reload/switch
        // (loadConversation/loadConversationFromSupabase -> addMessageRow) has nothing to restore
        // it from and silently falls back to the button -- previously the diagram lived only in
        // the DOM the live stream built, never in the data that actually gets persisted
        // (localStorage and the `chats.messages` JSONB column both just serialize whatever shape
        // this object is, so adding a field here needs no migration on either side).
        const newVersion = { text: fullText, diagram: isAutoEmbed ? diagramPrefetch : undefined, ncertQuotes: newNcertSectionsQuotes || undefined, model: newAnswerModel || undefined };
        let aiMsg;
        if (retryTarget) {
          // Same message, new version -- append to its history rather than pushing a second,
          // separate requestConversation entry (which is what used to make retry look like a
          // stacked duplicate instead of a version of the original answer).
          aiMsg = requestConversation[aiIndex];
          // !aiMsg.unfinished excludes a saveUnfinishedAnswer fragment from ever being treated
          // as a real prior version -- it's debris from a failed attempt, not something worth
          // letting the student switch back to via the version-nav arrows, so this retry starts
          // fresh in the `else` branch below exactly the way a brand-new message would.
          if (aiMsg && !aiMsg.unfinished) {
            ensureVersions(aiMsg);
            aiMsg.versions.push(newVersion);
            aiMsg.activeVersionIndex = aiMsg.versions.length - 1;
            aiMsg.text = newVersion.text;
            aiMsg.diagram = newVersion.diagram;
            aiMsg.model = newVersion.model;
            // A retry is genuinely new content -- newVersion carries no feedback of its own, so
            // this correctly clears any vote/highlight left over from the version being replaced.
            aiMsg.feedback = null;
            aiMsg.feedbackId = null;
            // Re-set on every retry rather than left over from the original version -- a retried
            // answer can turn out to be a file-only-turn reply (or stop being one) independently
            // of what the first attempt was.
            aiMsg.fileSummary = isFileSummary || undefined;
          } else {
            // requestConversation[aiIndex] was never actually written -- happens when retrying a
            // response that failed/errored before it got recorded (its row still exists and is
            // now retriable, see the addMessageRow(..., aiIndex) fix above, but there's no real
            // prior version to append to). ensureVersions(undefined) used to throw here, silently
            // swallowed by this function's own catch block, which then appended a second, stale
            // "Something went wrong" row right underneath the answer that had just rendered
            // successfully. Starting fresh as the first version is exactly what the non-retry
            // branch below already does for a brand-new message -- there's nothing to version.
            aiMsg = { role: 'ai', text: newVersion.text, diagram: newVersion.diagram, model: newVersion.model, versions: [newVersion], activeVersionIndex: 0, time: aiNow.toISOString(), fileSummary: isFileSummary || undefined };
            requestConversation[aiIndex] = aiMsg;
          }
          // The existing actions row (copy/retry/share/version-nav) already lives in
          // .message-content from this row's original generation -- replace it in place with
          // one reflecting the new version count instead of appending a second row alongside it.
          // Reuses the ORIGINAL stored time (aiMsg.time, from this row's first version, untouched
          // above) rather than aiNow -- a retry changes the answer's TEXT, not when this message
          // slot was first created, matching the version-nav's own "same message, new version"
          // framing. oldActions' displayed string is just a same-render-pass fallback for the
          // instant before this rebuild, not a second source of truth.
          const oldActions = aiRow.querySelector('.message-actions');
          const keepTimeStr = aiMsg.time ? new Date(aiMsg.time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : (oldActions.querySelector('.message-time')?.textContent || aiTimeStr);
          oldActions.replaceWith(buildActionsDiv('ai', keepTimeStr, aiMsg));
        } else {
          aiMsg = { role: 'ai', text: newVersion.text, diagram: newVersion.diagram, model: newVersion.model, versions: [newVersion], activeVersionIndex: 0, time: aiNow.toISOString(), fileSummary: isFileSummary || undefined };
          requestConversation.push(aiMsg);
          aiRow.querySelector('.message-content').appendChild(buildActionsDiv('ai', aiTimeStr, aiMsg));
        }

        // Same metaHtml gate the diagram/PYQ row has always used -- a conversational reply
        // never gets either button. isAutoEmbed already covers the high-confidence auto-embed
        // case; diagramPrefetch (set, non-null, for the medium-confidence VISUAL_INTENT: yes
        // case) is passed through purely so a click reuses it instead of re-fetching, same as
        // before -- whether the button itself shows is decided by the fresh availability check.
        // !isFileSummary is explicit (see ensureAlternateMethod's own comment just above) -- a
        // describe-and-ask reply has no "Chapter:" line to search PYQs/diagrams against anyway,
        // but this is the deterministic guard, not a side effect of the model happening to omit it.
        if (metaHtml && !isFileSummary) {
          attachAnswerActions(bubble, {
            searchText: pyqSearchText,
            chapterText,
            answerText: fullText,
            isAutoEmbed,
            diagramPrefetch,
            earlyAvailability: earlyAvailabilityPromise,
            msgObj: aiMsg,
            versionIndex: aiMsg.activeVersionIndex
          });
        }

        // Only overwrites when this turn actually produced a new summary -- a turn where nothing
        // fell out of the sliding-2 window (or the background call failed/timed out) leaves
        // whatever this message already had untouched, same fail-safe carry-forward as the
        // server side.
        if (newRunningSummary) aiMsg.runningSummary = newRunningSummary;

        // Wait for the sidebar save (title generation + the initial insert that assigns
        // conv.supabaseId and the real requestChatId) to actually finish before relying on either --
        // see pendingSidebarSave's own comment for why this doesn't just await it eagerly instead
        // and why skipping this wait is a real, confirmed bug (an answer finishing faster than
        // title generation silently dropped the entire AI message, not just its diagram).
        if (pendingSidebarSave) {
          await pendingSidebarSave;
          pendingSidebarSave = null;
        }

        const conv = conversations.find(c => c.id === requestChatId || c.supabaseId === requestChatId);
        if (conv) conv.messages = requestConversation;

        const { data: { session: sessionAfter } } = await client.auth.getSession();
        if (sessionAfter && conv && conv.supabaseId) {
          await client.from('chats').update({ messages: requestConversation }).eq('id', conv.supabaseId).eq('user_id', sessionAfter.user.id);
        }
        refreshUsageBanner();
        }
        }
        replyReceived = true;

      } catch (error) {
        removeTypingRow();
        // Whatever real text had already streamed in before this failure (a disconnect, a
        // provider error after some chunks, or a deliberate Stop click -- AbortError included,
        // same reasoning Claude.ai's own Stop follows: it keeps what was written, it never
        // discards it) is worth keeping either way. stripStreamErrorMarker also covers the one
        // case where the very thing that arrived right before the exception was itself a
        // server-side friendly-error chunk with nothing real before it.
        const partialText = stripStreamErrorMarker(fullText || '').text.trim();
        if (partialText) {
          saveUnfinishedAnswer(aiIndex, partialText, retryTarget);
        } else if (error.name !== 'AbortError') {
          showErrorBubble(t('chat', 'genericErrorRetry'), aiIndex, retryTarget);
        }
      }

      isStreaming = false;
      tryApplyPendingOpenChatAction();
      streamController = null;
      setSendButtonStreaming(false);
      // scrollBottom() must run BEFORE userScrolled resets below -- it reads that flag to decide
      // whether to move the view at all, so resetting first would force a snap to the bottom here
      // even when the student deliberately scrolled away mid-stream to read something. Resetting
      // right after just starts the NEXT message's own scroll tracking fresh.
      scrollBottom();
      userScrolled = false;
      focusMessageInput();
      sfbAfterStream(replyReceived);
    }

    // ---------- Device-session limit enforcement (Pro=1, Max=2 devices; Free unenforced) ----------
    // getDeviceId() comes from api-device.js: one id per browser, kept across reloads and logins,
    // so a routine page refresh never looks like a new device to the server.

    // Light, best-effort UA parsing purely for the student to recognize their own devices in the
    // warning message -- not used for anything security-relevant, so it doesn't need to be exact.
    function getDeviceLabel() {
      const ua = navigator.userAgent;
      let browser = 'Browser';
      if (ua.includes('Edg/')) browser = 'Edge';
      else if (ua.includes('Firefox/')) browser = 'Firefox';
      else if (ua.includes('Chrome/') && !ua.includes('Chromium')) browser = 'Chrome';
      else if (ua.includes('Safari/') && !ua.includes('Chrome')) browser = 'Safari';
      let os = 'device';
      if (ua.includes('Windows')) os = 'Windows';
      else if (ua.includes('Mac OS X')) os = 'Mac';
      else if (ua.includes('Android')) os = 'Android';
      else if (ua.includes('iPhone') || ua.includes('iPad')) os = 'iOS';
      else if (ua.includes('Linux')) os = 'Linux';
      return `${browser} on ${os}`;
    }

    let deviceHeartbeatInterval = null;
    let deviceWarningCountdownInterval = null;
    // In-memory only, like proUsageWarningDismissed above -- dismissing hides the notice for the
    // rest of THIS page load, but never cancels the actual grace period counting down server-side
    // (there's no "cancel" mechanism at all -- see /session/heartbeat's own docstring). A fresh
    // reload re-shows it if the session is still at risk when the next heartbeat lands.
    let deviceWarningDismissed = false;
    // 45s: frequent enough that a kicked device finds out within about one polling cycle (the
    // grace period itself is minutes long, so this doesn't need to be near-real-time), rare
    // enough not to be a meaningful load/cost concern against a lightweight table lookup.
    const DEVICE_HEARTBEAT_INTERVAL_MS = 45000;

    async function sendDeviceHeartbeat(userId, isLogin) {
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/session/heartbeat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...(session?.access_token ? { 'Authorization': `Bearer ${session.access_token}` } : {}) },
          body: JSON.stringify({ user_id: userId, device_id: getDeviceId(), device_label: getDeviceLabel(), is_login: !!isLogin })
        });
        const data = await res.json();
        if (data.status === 'warning') { if (!deviceWarningDismissed) showDeviceWarningBanner(data.grace_period_ends_at); }
        else if (data.status === 'kicked') showDeviceKickedModal();
        else hideDeviceWarningBanner();
      } catch (e) {
        // Fail silent/open client-side too -- a network hiccup here should never block using the
        // app itself, same fail-open philosophy as the server endpoint.
      }
    }

    function initDeviceSessionTracking(userId) {
      sendDeviceHeartbeat(userId, true);
      if (deviceHeartbeatInterval) clearInterval(deviceHeartbeatInterval);
      deviceHeartbeatInterval = setInterval(() => sendDeviceHeartbeat(userId, false), DEVICE_HEARTBEAT_INTERVAL_MS);
    }

    // ---------- Cross-device chat sync (GET /chats/sync, polling) ----------
    // Tells this tab whether anything about its owner's chats changed on another device --
    // never ships chat content itself, just a count + timestamps. Logged-in only (see where
    // this is started/stopped below); guests never poll at all.
    const CHAT_SYNC_ACTIVE_INTERVAL_MS = 25000;
    const CHAT_SYNC_IDLE_INTERVAL_MS = 60000;
    const CHAT_SYNC_IDLE_AFTER_MS = 5 * 60 * 1000;
    const CHAT_SYNC_JITTER_MS = 4000;
    const CHAT_SYNC_MAX_BACKOFF_MS = 10 * 60 * 1000;

    let chatSyncUserId = null;
    let chatSyncTimer = null;
    let chatSyncInFlight = false;
    let chatSyncEtag = null;
    let chatSyncBackoffMs = 0;
    let chatSyncLastActivity = Date.now();
    // The open chat's own updated_at as of the last time we either opened it or polled it --
    // null whenever nothing is open, or right after opening (a mismatch against this is only
    // ever acted on once a real baseline is known, so a fresh open never false-triggers).
    let lastSeenOpenChatUpdatedAt = null;
    // Set when the open chat changed or was deleted elsewhere but it wasn't safe to act on it
    // yet (mid-stream / unsent draft); re-checked on every poll and right as a stream ends.
    let pendingOpenChatAction = null; // 'modified' | 'deleted' | null

    ['keydown', 'pointerdown', 'wheel'].forEach(evt =>
      document.addEventListener(evt, () => { chatSyncLastActivity = Date.now(); }, { passive: true }));

    function hasUnsentDraft() {
      return !!(input && input.value.trim());
    }

    function canApplyOpenChatChangeNow() {
      return !isStreaming && !hasUnsentDraft();
    }

    // async so doChatSync can await it -- that keeps chatSyncInFlight true, and the next poll
    // unscheduled, until whichever apply it kicks off has actually finished. The other call
    // sites (right as a stream ends) call this without awaiting, which is fine: those are
    // fire-and-forget UI cleanup spots with nothing after them that depends on completion.
    async function tryApplyPendingOpenChatAction() {
      if (!pendingOpenChatAction || !canApplyOpenChatChangeNow()) return;
      const action = pendingOpenChatAction;
      pendingOpenChatAction = null;
      if (action === 'deleted') applyOpenChatDeletedElsewhere();
      else await applyRemoteMessagesUpdate();
    }

    // Only appends messages that arrived after what's already rendered -- never clears or
    // rebuilds chatWindow, so scroll position and any in-progress reading are untouched. If our
    // OWN last save is what bumped updated_at, freshMessages is no longer than what's already
    // rendered and this is a harmless no-op (just re-confirms the baseline).
    async function applyRemoteMessagesUpdate() {
      if (!currentId) return;
      // Snapshotted before the first await, same reasoning as streamAIResponse's own
      // requestConversation/requestChatId/requestViewToken -- re-checked against the live
      // chatViewToken after each await below, so a response that arrives after the student has
      // already left this chat (New Chat, a different chat, delete -- anything that bumps the
      // token) is ignored instead of rendering into/overwriting whatever replaced it.
      const requestChatId = currentId;
      const requestViewToken = chatViewToken;
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return;
        if (chatViewToken !== requestViewToken) return;
        const { data: row, error } = await client.from('chats').select('messages, title, updated_at')
          .eq('id', requestChatId).eq('user_id', session.user.id).single();
        if (error || !row) return;
        if (chatViewToken !== requestViewToken) return;
        const freshMessages = row.messages || [];
        if (freshMessages.length > currentConversation.length) {
          renderMessageRange(freshMessages, currentConversation.length, freshMessages.length, null);
          if (!userScrolled) scrollBottom();
        }
        currentConversation = freshMessages;
        const conv = conversations.find(c => c.id === requestChatId || c.supabaseId === requestChatId);
        if (conv) {
          conv.messages = freshMessages;
          if (row.title && row.title !== conv.title) {
            conv.title = row.title;
            const span = document.querySelector('#conv-' + requestChatId + ' .item-title');
            if (span) span.textContent = displayableTitle(row.title);
            updateHeaderTitle(row.title);
          }
        }
        lastSeenOpenChatUpdatedAt = row.updated_at;
      } catch (e) { /* next poll retries */ }
    }

    function applyOpenChatDeletedElsewhere() {
      document.getElementById('conv-' + currentId)?.remove();
      document.getElementById('menu-' + currentId)?.remove();
      conversations = conversations.filter(c => c.id !== currentId && c.supabaseId !== currentId);
      refreshPinnedSectionVisibility();
      currentConversation = [];
      currentId = null;
      lastSeenOpenChatUpdatedAt = null;
      showWelcome();
      alert('This chat was deleted on another device.');
    }

    // Reconciles the sidebar with the server's chat list: new chats, renames and deletes. Only
    // called after a changed sync token (never on a 304), and skipped on error -- the next
    // changed token will reconcile whatever was missed. The currently open chat's own deletion
    // is deliberately left to pendingOpenChatAction instead (gated on stream/draft), not removed
    // from the sidebar here out from under an active view.
    async function refreshChatListDiff() {
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      const { data: rows, error } = await client.from('chats').select('id,title,is_pinned,sort_order')
        .eq('user_id', session.user.id).order('sort_order', { ascending: true });
      if (error || !rows) return;

      const seen = new Set(rows.map(r => r.id));
      for (const conv of conversations.slice()) {
        const sid = conv.supabaseId || conv.id;
        if (seen.has(sid)) continue;
        if (currentId === conv.id || currentId === conv.supabaseId) continue; // deferred
        document.getElementById('conv-' + conv.id)?.remove();
        document.getElementById('menu-' + conv.id)?.remove();
        conversations = conversations.filter(c => c !== conv);
      }

      for (const row of rows) {
        const conv = conversations.find(c => c.id === row.id || c.supabaseId === row.id);
        if (conv && conv.title !== row.title) {
          conv.title = row.title;
          const span = document.querySelector('#conv-' + conv.id + ' .item-title');
          if (span) span.textContent = displayableTitle(row.title);
          if (currentId === row.id) updateHeaderTitle(row.title);
        }
      }

      const newIds = rows.filter(r => !conversations.some(c => c.id === r.id || c.supabaseId === r.id)).map(r => r.id);
      if (newIds.length) {
        const { data: fullRows } = await client.from('chats').select('*').in('id', newIds).eq('user_id', session.user.id);
        (fullRows || []).forEach(chat => {
          const item = createHistoryItem(chat.id, chat.title, () => loadConversationFromSupabase(chat), chat.is_pinned);
          document.getElementById(chat.is_pinned ? 'pinnedList' : 'historyList').appendChild(item);
          conversations.push({ id: chat.id, title: chat.title, messages: chat.messages, supabaseId: chat.id, sortOrder: chat.sort_order, isPinned: !!chat.is_pinned, updatedAt: chat.updated_at });
        });
      }
      refreshPinnedSectionVisibility();
    }

    async function doChatSync() {
      await tryApplyPendingOpenChatAction();
      if (!chatSyncUserId || document.hidden || chatSyncInFlight) { scheduleNextChatSync(); return; }
      chatSyncInFlight = true;
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) { stopChatSync(); return; }
        const qs = currentId ? ('?chat_id=' + encodeURIComponent(currentId)) : '';
        const headers = { 'Authorization': `Bearer ${session.access_token}` };
        if (chatSyncEtag) headers['If-None-Match'] = chatSyncEtag;
        const res = await fetchWithSingleRetry(`${API_BASE}/chats/sync${qs}`, { headers });
        if (res.status === 304) {
          chatSyncBackoffMs = 0;
        } else if (res.ok) {
          chatSyncBackoffMs = 0;
          chatSyncEtag = res.headers.get('ETag') || chatSyncEtag;
          const data = await res.json();
          await refreshChatListDiff();
          if (currentId) {
            if (data.chat === null) {
              pendingOpenChatAction = 'deleted';
            } else if (lastSeenOpenChatUpdatedAt && data.chat.updated_at !== lastSeenOpenChatUpdatedAt) {
              pendingOpenChatAction = pendingOpenChatAction || 'modified';
            }
            if (data.chat) lastSeenOpenChatUpdatedAt = data.chat.updated_at;
            await tryApplyPendingOpenChatAction();
          }
        } else {
          throw new Error('chats/sync ' + res.status);
        }
      } catch (e) {
        if (window.__sentryCaptureHandled) window.__sentryCaptureHandled(e, 'chat_sync');
        chatSyncBackoffMs = chatSyncBackoffMs ? Math.min(chatSyncBackoffMs * 2, CHAT_SYNC_MAX_BACKOFF_MS) : CHAT_SYNC_ACTIVE_INTERVAL_MS;
      } finally {
        chatSyncInFlight = false;
        scheduleNextChatSync();
      }
    }

    function scheduleNextChatSync() {
      clearTimeout(chatSyncTimer);
      chatSyncTimer = null;
      if (!chatSyncUserId || document.hidden) return;
      const idle = Date.now() - chatSyncLastActivity > CHAT_SYNC_IDLE_AFTER_MS;
      const base = Math.max(idle ? CHAT_SYNC_IDLE_INTERVAL_MS : CHAT_SYNC_ACTIVE_INTERVAL_MS, chatSyncBackoffMs);
      chatSyncTimer = setTimeout(doChatSync, base + Math.random() * CHAT_SYNC_JITTER_MS);
    }

    function startChatSync(userId) {
      chatSyncUserId = userId;
      chatSyncLastActivity = Date.now();
      chatSyncBackoffMs = 0;
      if (!document.hidden) doChatSync();
    }

    function stopChatSync() {
      chatSyncUserId = null;
      clearTimeout(chatSyncTimer);
      chatSyncTimer = null;
      chatSyncInFlight = false;
      chatSyncEtag = null;
      pendingOpenChatAction = null;
    }

    document.addEventListener('visibilitychange', () => {
      if (!chatSyncUserId) return;
      if (document.hidden) { clearTimeout(chatSyncTimer); chatSyncTimer = null; }
      else doChatSync();
    });
    window.addEventListener('focus', () => {
      if (chatSyncUserId && !document.hidden) doChatSync();
    });

    function dismissDeviceWarningBanner() {
      deviceWarningDismissed = true;
      hideDeviceWarningBanner();
    }

    // Shown on the OLD/at-risk device once ITS OWN heartbeat poll reports "warning" (see
    // /session/heartbeat -- this used to be sent to the NEW device that triggered the grace
    // period instead, which is why this device never showed anything at all: its own polls only
    // ever got back "ok" or, once the deadline had already lapsed, "kicked", with no warning in
    // between).
    function showDeviceWarningBanner(graceEndsAtIso) {
      let banner = document.getElementById('deviceWarningBanner');
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'deviceWarningBanner';
        banner.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:900;background:#7c3f0d;color:#ffd9a8;padding:10px 16px;font-size:13px;text-align:center;display:flex;align-items:center;justify-content:center;gap:10px;box-shadow:0 2px 8px rgba(0,0,0,0.3);';
        banner.innerHTML = '<span id="deviceWarningBannerText"></span>' +
          '<button type="button" id="deviceWarningBannerDismiss" onclick="dismissDeviceWarningBanner()" style="background:transparent;border:none;color:#ffd9a8;font-size:16px;line-height:1;cursor:pointer;padding:0 2px;opacity:0.8;flex-shrink:0;" title="Dismiss" aria-label="Dismiss">✕</button>';
        document.body.appendChild(banner);
      }
      banner.style.display = 'flex';
      const textEl = document.getElementById('deviceWarningBannerText');

      const deadline = new Date(graceEndsAtIso).getTime();
      if (deviceWarningCountdownInterval) clearInterval(deviceWarningCountdownInterval);
      function tick() {
        const remainingMs = deadline - Date.now();
        if (remainingMs <= 0) {
          textEl.textContent = t('chat', 'deviceWarningExpired');
          clearInterval(deviceWarningCountdownInterval);
          deviceWarningCountdownInterval = null;
          return;
        }
        const mins = Math.floor(remainingMs / 60000);
        const secs = Math.floor((remainingMs % 60000) / 1000);
        const timeStr = localizeNum(mins + ':' + String(secs).padStart(2, '0'));
        textEl.textContent = t('chat', 'deviceWarningBanner').replace('{time}', timeStr);
      }
      tick();
      deviceWarningCountdownInterval = setInterval(tick, 1000);
    }

    function hideDeviceWarningBanner() {
      const banner = document.getElementById('deviceWarningBanner');
      if (banner) banner.style.display = 'none';
      if (deviceWarningCountdownInterval) { clearInterval(deviceWarningCountdownInterval); deviceWarningCountdownInterval = null; }
    }

    async function showDeviceKickedModal() {
      if (document.getElementById('deviceKickedModal')) return; // already showing, don't stack
      if (deviceHeartbeatInterval) { clearInterval(deviceHeartbeatInterval); deviceHeartbeatInterval = null; }
      if (deviceWarningCountdownInterval) { clearInterval(deviceWarningCountdownInterval); deviceWarningCountdownInterval = null; }
      stopChatSync();
      hideDeviceWarningBanner();

      const modal = document.createElement('div');
      modal.id = 'deviceKickedModal';
      modal.className = 'device-kicked-overlay';
      // No backdrop-click / Esc dismissal on purpose -- this is a forced logout, the button is
      // the only way out (see focus-trap handler below, which also blocks Tab from leaving it).
      modal.innerHTML = `
        <div class="device-kicked-box" role="alertdialog" aria-modal="true" aria-labelledby="deviceKickedTitle" aria-describedby="deviceKickedMessage">
          <div class="device-kicked-icon-wrap" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>
          </div>
          <h3 id="deviceKickedTitle" class="device-kicked-title" data-i18n="chat.loggedOutTitle">Logged out</h3>
          <p id="deviceKickedMessage" class="device-kicked-message" data-i18n="chat.loggedOutMessage">You've been logged out because this account was accessed from another device.</p>
          <button id="deviceKickedLoginBtn" class="device-kicked-login-btn" data-i18n="chat.logInAgain">Log In Again</button>
        </div>
      `;
      document.body.appendChild(modal);
      applyTranslations();
      const loginBtn = document.getElementById('deviceKickedLoginBtn');
      loginBtn.onclick = () => { window.location.href = '/login.html'; };
      // Focus trap: this dialog has exactly one focusable control, so trapping just means Tab/
      // Shift+Tab can never move focus off of it (no Esc handler at all -- see note above).
      loginBtn.focus();
      modal.addEventListener('keydown', (e) => {
        if (e.key === 'Tab') { e.preventDefault(); loginBtn.focus(); }
      });
      // Clear the local session so any other tab/reload doesn't just silently resume as if
      // nothing happened -- the modal above is un-dismissable except via this button, which is
      // the only way back in (a fresh, real login, correctly re-evaluated against the limit).
      await client.auth.signOut();
    }

    // Delete-chat confirmation -- box treatment matches showDeviceKickedModal's exact style
    // (same dark modal this session already established), just left-aligned text + a two-button
    // row instead of that one's centered single-button layout, since this needs a real
    // Cancel-vs-Delete choice rather than a single acknowledgement.
    function showDeleteConfirmModal(chatName, onConfirm) {
      const existing = document.getElementById('deleteConfirmModal');
      if (existing) existing.remove();

      const modal = document.createElement('div');
      modal.id = 'deleteConfirmModal';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.75);z-index:2000;display:flex;align-items:center;justify-content:center;';
      modal.onclick = function(e) { if (e.target === modal) modal.remove(); };

      const box = document.createElement('div');
      box.className = 'delete-confirm-box';
      box.style.cssText = 'border-radius:12px;padding:24px;max-width:400px;width:90%;box-shadow:0 20px 60px rgba(0,0,0,0.5);';
      box.innerHTML = `
        <h3 class="delete-confirm-title" style="margin:0 0 10px;font-size:16px;font-weight:600;">Delete chat?</h3>
        <p class="delete-confirm-message" style="margin:0 0 22px;font-size:13px;line-height:1.6;">This will delete <strong class="delete-confirm-strong">"${escapeHtml(chatName)}"</strong>. This action cannot be undone.</p>
        <div style="display:flex;justify-content:flex-end;gap:10px;">
          <button id="deleteConfirmCancelBtn" class="delete-confirm-cancel-btn" style="padding:8px 16px;border-radius:8px;border:1px solid #3a3a3a;background:transparent;cursor:pointer;font-size:13px;font-family:'Inter',sans-serif;">Cancel</button>
          <button id="deleteConfirmDeleteBtn" style="padding:8px 16px;border-radius:8px;border:none;background:#ef4444;color:white;cursor:pointer;font-size:13px;font-weight:600;font-family:'Inter',sans-serif;">Delete</button>
        </div>
      `;
      modal.appendChild(box);
      document.body.appendChild(modal);

      box.querySelector('#deleteConfirmCancelBtn').onclick = () => modal.remove();
      box.querySelector('#deleteConfirmDeleteBtn').onclick = async () => {
        modal.remove();
        await onConfirm();
      };
    }

    // ---------- Share popover (header Share button, chat menu > Share, sidebar "..." > Share) ----------
    // Claude-style: a small popover anchored under whichever button opened it, not a full-screen
    // centered modal -- see closeSharePopover/positionSharePopoverFor for the anchoring/backdrop
    // split between desktop (no backdrop, outside-click-to-close) and the <=620px bottom sheet
    // (light backdrop, CSS takes over position entirely).
    //
    // server.py's POST/GET /shares/... return a path ("/share/<id>"), never an absolute URL --
    // this API is reached from production, every Vercel preview branch AND localhost (see its
    // CORS comment), so there's no one "real" origin for it to hardcode. The browser calling it
    // already knows which of those it's on.
    function shareFullUrl(path) {
      return window.location.origin + path;
    }

    const SHARE_DIALOG_NOTE = 'Anyone with access can read a copy of this chat up to now. Attachments are not included. Do not share anything you would not post publicly.';
    // No 'private' option -- a chat with no active share simply never shows up in this dropdown
    // as a selected state at all (see buildShareVisibilityDropdownHtml's placeholder branch).
    // "Turning private" is the separate "Turn off sharing" button instead (turnOffSharing).
    const SHARE_VISIBILITY_OPTIONS = [
      { value: 'people', title: 'Specific people', description: 'Only the emails you invite' },
      { value: 'public', title: 'Public', description: 'Anyone with the link can view a read-only copy' },
    ];
    const SHARE_VISIBILITY_PLACEHOLDER = 'Choose who can view';

    // 16 random bytes, base64url without padding -- 22 characters, the exact same shape as
    // server.py's own secrets.token_urlsafe(16). Generated here so the link can render the
    // instant a mode is chosen instead of waiting out a round trip just to learn an id the server
    // was always going to accept verbatim anyway (see createShareOnServer).
    function generateShareId() {
      const bytes = new Uint8Array(16);
      crypto.getRandomValues(bytes);
      let binary = '';
      bytes.forEach(b => { binary += String.fromCharCode(b); });
      return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }

    // 429 is RATE_LIMIT_DETAIL server-side -- generic, technical wording shared across the
    // whole app (and not this feature's to rewrite everywhere it's used). Caps (300 messages,
    // 500 KB, 50-shares-per-account, 20-invitees, invalid email, self-invite, already-invited)
    // already come back from server.py as plain, friendly sentences, so those pass through
    // untouched; anything else falls back to one generic line rather than ever surfacing a raw/
    // technical server error in this popover.
    function shareDialogErrorText(status, detail) {
      if (status === 429) return "You're doing that too quickly. Please wait a bit and try again.";
      if (detail && typeof detail === 'string') return detail;
      return "Couldn't share this chat. Please try again.";
    }

    // Single source of truth for whichever share is currently open in the popover -- null
    // whenever the popover itself is closed. Every render/action function below reads and
    // mutates this in place rather than threading a dozen arguments through every call.
    // ---------- Share status cache: instant Share popover, no loading spinner once warm ----------
    // Keyed by chat_id (the same id GET /shares' rows and this popover both use), not conv.id --
    // a chat that's never synced to Supabase yet has only a local timestamp id instead. Filled in
    // the background well before the user ever clicks Share (scheduleShareListPrefetch at idle
    // time after login, primeShareCacheForCurrentChat on chat switch and on hover/focus of the
    // Share button), so openShareDialog almost always has an answer on hand already: paint it
    // immediately, then silently revalidate and patch in only what actually changed.
    const shareStatusCache = new Map();
    let shareListEverLoaded = false; // true once one GET /shares has ever succeeded this session
    let shareListLastFetchedAt = 0;
    let shareListFetchPromise = null;
    const SHARE_CACHE_REFRESH_MIN_MS = 8000; // collapses hover+focus+chat-switch firing close together into one request
    // Set on a failed GET /shares (a 429 above all, but any non-ok status) -- blocks the next
    // attempt until this time, growing on repeated failures and reset on the next success. Fixes
    // a real incident (Sentry: one account hit /shares' 429 nineteen times over ~13 minutes):
    // shareListLastFetchedAt above only ever moves on SUCCESS, so a failure before the first
    // success left shareListEverLoaded false forever, and the "already fresh enough" throttle
    // (which only applies once shareListEverLoaded is true) never engaged -- every hover/focus/
    // chat-switch in between kept firing a brand new request with no backoff at all.
    let shareListRetryNotBeforeMs = 0;
    let shareListBackoffMs = 0;
    const SHARE_LIST_MAX_BACKOFF_MS = 5 * 60 * 1000;

    function getShareCacheEntry(chatId) {
      return chatId ? shareStatusCache.get(chatId) || null : null;
    }

    function setShareCacheShare(chatId, share) {
      if (!chatId) return;
      const prev = shareStatusCache.get(chatId);
      shareStatusCache.set(chatId, { share, invites: share ? ((prev && prev.invites) || null) : null });
    }

    // One GET /shares response describes every chat this account has ever shared -- applied here
    // as the single source of truth for all of them at once, not just whichever chat is open. A
    // chat_id that WAS cached as shared but is absent from this response (unshared from another
    // tab/device, or its chat deleted) goes back to private rather than staying stale forever.
    function applyShareListToCache(shares) {
      const seenChatIds = new Set();
      (shares || []).forEach(row => {
        seenChatIds.add(row.chat_id);
        const prev = shareStatusCache.get(row.chat_id);
        const samePeopleShare = prev && prev.share && prev.share.id === row.id && row.visibility === 'people';
        shareStatusCache.set(row.chat_id, { share: row, invites: samePeopleShare ? prev.invites : null });
      });
      shareStatusCache.forEach((entry, chatId) => {
        if (!seenChatIds.has(chatId) && entry.share) shareStatusCache.set(chatId, { share: null, invites: null });
      });
      shareListEverLoaded = true;
      shareListLastFetchedAt = Date.now();
    }

    // Deduplicated, throttled, and backed off on failure: concurrent callers (hover, focus, a
    // chat switch, all firing close together) share one in-flight request; a request that just
    // succeeded is good enough for SHARE_CACHE_REFRESH_MIN_MS rather than firing another
    // immediately; and a request that just FAILED (a 429 above all) is never retried before
    // shareListRetryNotBeforeMs, not even by `force` -- a server-imposed backoff must win over
    // "but this caller really wants fresh data right now". The very first call always goes
    // through regardless of `force` -- shareListEverLoaded is false then, which is exactly the
    // one case nothing has ever been fetched to be "fresh enough" yet.
    async function refreshShareList(force) {
      if (shareListFetchPromise) return shareListFetchPromise;
      if (Date.now() < shareListRetryNotBeforeMs) return;
      if (!force && shareListEverLoaded && Date.now() - shareListLastFetchedAt < SHARE_CACHE_REFRESH_MIN_MS) return;
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      shareListFetchPromise = (async () => {
        try {
          const res = await fetch(`${API_BASE}/shares`, { headers: { 'Authorization': `Bearer ${session.access_token}` } });
          if (!res.ok) {
            // Honor Retry-After if the server ever sends one; otherwise back off on our own,
            // doubling on each consecutive failure (capped) so repeated 429s can't turn into a
            // tight retry loop even under sustained hover/focus/chat-switch activity.
            const retryAfterSec = parseInt(res.headers.get('Retry-After') || '', 10);
            shareListBackoffMs = Number.isFinite(retryAfterSec) && retryAfterSec > 0
              ? retryAfterSec * 1000
              : Math.min(Math.max(shareListBackoffMs * 2, SHARE_CACHE_REFRESH_MIN_MS * 2), SHARE_LIST_MAX_BACKOFF_MS);
            shareListRetryNotBeforeMs = Date.now() + shareListBackoffMs;
            return;
          }
          const data = await res.json().catch(() => ({}));
          applyShareListToCache(data.shares || []);
          shareListBackoffMs = 0;
          shareListRetryNotBeforeMs = 0;
        } catch (e) {
          shareListBackoffMs = Math.min(Math.max(shareListBackoffMs * 2, SHARE_CACHE_REFRESH_MIN_MS * 2), SHARE_LIST_MAX_BACKOFF_MS);
          shareListRetryNotBeforeMs = Date.now() + shareListBackoffMs;
          if (window.__sentryCaptureHandled) window.__sentryCaptureHandled(e, 'share_list'); /* best effort -- the cache just stays whatever it already was */
        }
        finally { shareListFetchPromise = null; }
      })();
      return shareListFetchPromise;
    }

    // Invites aren't part of GET /shares (only invite_count is) -- fetched and cached separately,
    // per share, only for a chat actually in 'people' mode. If the popover happens to be open on
    // this exact chat when fresh invites come back, reconciles the live list in instead of
    // leaving it stale.
    async function refreshInvitesForChat(chatId) {
      const entry = getShareCacheEntry(chatId);
      if (!entry || !entry.share || entry.share.visibility !== 'people') return;
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return;
        const res = await fetch(`${API_BASE}/shares/${entry.share.id}/invites`, { headers: { 'Authorization': `Bearer ${session.access_token}` } });
        if (!res.ok) return;
        const data = await res.json().catch(() => ({}));
        entry.invites = data.invites || [];
        if (shareDialogState && shareDialogState.chatId === chatId && shareDialogState.share && shareDialogState.share.visibility === 'people') {
          reconcileSharePeopleList(entry.invites);
        }
      } catch (e) { if (window.__sentryCaptureHandled) window.__sentryCaptureHandled(e, 'share_invites'); /* the list is a nice-to-have on open -- a failed refresh just leaves it as-is */ }
    }

    // Hover/focus on the header Share button, and every chat switch (see loadConversation/
    // loadConversationFromSupabase), warm the cache for whatever chat is about to be shared next
    // -- by the time a click actually lands, GET /shares (and the invite list, if relevant) has
    // usually already resolved, so there's nothing left to wait for.
    function primeShareCacheForCurrentChat() {
      if (!isLoggedIn || !currentId) return;
      const conv = conversations.find(c => c.id === currentId || c.supabaseId === currentId);
      const chatId = conv && conv.supabaseId;
      refreshShareList(false).then(() => { if (chatId) refreshInvitesForChat(chatId); });
    }

    // Fired once, at idle time, right after the signed-in chat list has loaded (see its call site
    // further down, inside the top-level auth.getSession().then(...)). requestIdleCallback, with
    // a plain setTimeout fallback for Safari (which has never implemented it), keeps this off the
    // critical path for the page's own first paint.
    function scheduleShareListPrefetch() {
      const run = () => refreshShareList(true);
      if (window.requestIdleCallback) window.requestIdleCallback(run, { timeout: 4000 });
      else setTimeout(run, 1200);
    }

    (function wireShareButtonPrefetch() {
      const btn = document.getElementById('headerShareBtn');
      if (!btn) return;
      btn.addEventListener('mouseenter', primeShareCacheForCurrentChat);
      btn.addEventListener('focus', primeShareCacheForCurrentChat);
    })();

    let shareDialogState = null;

    function closeSharePopover() {
      const pop = document.getElementById('sharePopover');
      if (pop) pop.remove();
      const backdrop = document.getElementById('sharePopoverBackdrop');
      if (backdrop) backdrop.classList.remove('visible');
      document.removeEventListener('click', shareOutsideClickHandler, true);
      document.removeEventListener('keydown', shareEscHandler, true);
      shareDialogState = null;
    }

    function shareOutsideClickHandler(e) {
      const pop = document.getElementById('sharePopover');
      if (!pop || pop.contains(e.target)) return;
      closeSharePopover();
    }

    function shareEscHandler(e) {
      if (e.key === 'Escape') closeSharePopover();
    }

    // Right-aligned under the anchor on desktop, viewport-clamped so it never runs off either
    // edge (same idea as positionItemMenu's own clamping) -- a fixed 360px width means this can
    // run before the popover's own content has rendered, unlike that helper. Below 620px the
    // bottom-sheet CSS takes over position entirely (left/right/bottom:0), so this is skipped.
    function positionSharePopoverFor(anchorEl) {
      if (window.innerWidth <= 620) return;
      const pop = document.getElementById('sharePopover');
      if (!pop || !anchorEl) return;
      const rect = anchorEl.getBoundingClientRect();
      const width = 360;
      let left = rect.right - width;
      left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
      let top = rect.bottom + 8;
      top = Math.min(top, window.innerHeight - 8);
      pop.style.left = left + 'px';
      pop.style.top = top + 'px';
    }

    // Renders instantly from shareStatusCache the moment anything is known about this chat --
    // practically every open, once the page has been sitting idle for even a second (see
    // scheduleShareListPrefetch/primeShareCacheForCurrentChat) -- with no spinner and no skeleton
    // either way: a chat absent from a cache that has been loaded at least once is confidently
    // "Private", not "unknown". The only loading state this ever shows is a thin line, and only
    // the very first time this account's share status has never been fetched at all. Every open
    // also revalidates silently afterwards (revalidateShareDialog) and patches in only what
    // actually moved, never a jarring full reload.
    function openShareDialog(id, anchorEl) {
      const conv = conversations.find(c => c.id === id || c.supabaseId === id);
      const chatId = conv && conv.supabaseId;
      const title = (conv && conv.title) || displayableTitle(document.getElementById('chatTitleText')?.textContent);
      // conv.messages is kept live (persistConversationSilently updates it on every send) for
      // whichever chat is actually open right now -- compared below against the snapshot's own
      // message_count to tell the owner their chat has moved on since it was last shared.
      const liveMessageCount = conv && Array.isArray(conv.messages) ? conv.messages.length : null;
      if (!isLoggedIn) { alert('Log in to share this chat.'); return; }
      if (!chatId) { alert('Send a message first, then try sharing again.'); return; }

      closeSharePopover();
      const cached = getShareCacheEntry(chatId);
      // rev bumps on every optimistic action (chooseShareVisibility et al.) -- revalidateShareDialog
      // captures it up front and checks it hasn't moved on before ever touching s.share/s.invites,
      // so a background fetch that started before an action can never stomp what that action (or
      // its own rollback) has since set.
      shareDialogState = {
        chatId, title, liveMessageCount,
        share: cached ? cached.share : null,
        invites: (cached && cached.invites) || [],
        rev: 0,
        createPromise: null, // set while a client-generated share id is still awaiting POST /shares' confirmation
      };

      let backdrop = document.getElementById('sharePopoverBackdrop');
      if (!backdrop) {
        backdrop = document.createElement('div');
        backdrop.id = 'sharePopoverBackdrop';
        backdrop.className = 'share-popover-backdrop';
        backdrop.onclick = closeSharePopover;
        document.body.appendChild(backdrop);
      }
      backdrop.classList.add('visible');
      const pop = document.createElement('div');
      pop.id = 'sharePopover';
      pop.className = 'share-popover';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-label', 'Share chat');
      pop.innerHTML = `
        <div class="share-popover-header">
          <h3>Share chat</h3>
          <button type="button" id="sharePopoverCloseBtn" class="share-popover-close" title="Close" aria-label="Close">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        </div>
        <div id="sharePopoverBody"></div>
      `;
      document.body.appendChild(pop);
      document.getElementById('sharePopoverCloseBtn').onclick = closeSharePopover;
      positionSharePopoverFor(anchorEl || document.getElementById('headerShareBtn'));
      // capture: true so this runs even if something inside the popover's own content later
      // calls stopPropagation (the visibility dropdown's own options already do, to keep a
      // dropdown click from also being read as "outside the popover").
      document.addEventListener('click', shareOutsideClickHandler, true);
      document.addEventListener('keydown', shareEscHandler, true);

      if (cached || shareListEverLoaded) {
        renderSharePopover();
      } else {
        // The one and only loading state this popover ever shows: a thin line, never a blocking
        // spinner or a skeleton -- and only because nothing has ever been fetched for this
        // account yet in this session.
        document.getElementById('sharePopoverBody').innerHTML = '<div class="share-popover-loading-bar"></div>';
      }
      // wasMode is captured here, synchronously, from exactly what was just painted -- never
      // re-derived from shareDialogState.share after an await inside revalidateShareDialog,
      // which by then could already reflect an optimistic action the user took in the meantime.
      const wasMode = cached && cached.share ? cached.share.visibility : null;
      revalidateShareDialog(chatId, wasMode, shareDialogState.rev);
    }

    // Always runs in the background after open, even when the cache was already warm -- this is
    // what notices a share made/changed from another tab or device and patches it in silently.
    // Bails out the moment rev no longer matches startRev (an optimistic action, or its rollback,
    // has touched shareDialogState since this started) rather than ever overwriting newer state
    // with a slower, now-stale fetch. Also skips the one case where a full repaint would be
    // disruptive (the visibility dropdown is open mid-interaction): the next close or reopen
    // picks up the fresh state regardless.
    async function revalidateShareDialog(chatId, wasMode, startRev) {
      await refreshShareList(false);
      if (!shareDialogState || shareDialogState.chatId !== chatId || shareDialogState.rev !== startRev) return;
      const s = shareDialogState;
      const firstPaint = !document.getElementById('sharePopoverModeContent');
      let entry = getShareCacheEntry(chatId);
      const freshMode = entry && entry.share ? entry.share.visibility : null;

      if (freshMode === 'people' && (!entry || !entry.invites)) {
        await refreshInvitesForChat(chatId);
        if (!shareDialogState || shareDialogState.chatId !== chatId || shareDialogState.rev !== startRev) return;
        entry = getShareCacheEntry(chatId);
      }
      const freshShare = entry ? entry.share : null;
      const freshInvites = (entry && entry.invites) || [];

      if (firstPaint || wasMode !== freshMode) {
        const dropdownOpen = document.getElementById('shareVisibilityDropdown')?.classList.contains('open');
        if (dropdownOpen) return;
        s.share = freshShare;
        s.invites = freshInvites;
        renderSharePopover();
        return;
      }
      if (!freshShare) return; // no active share the whole time -- nothing to patch
      s.share = freshShare;
      patchShareMetaRow();
      if (freshMode === 'people') reconcileSharePeopleList(freshInvites);
    }

    function toggleShareDialog(id, anchorEl) {
      if (shareDialogState && document.getElementById('sharePopover')) { closeSharePopover(); return; }
      openShareDialog(id, anchorEl);
    }

    function showSharePopoverError(text) {
      const el = document.getElementById('sharePopoverError');
      if (el) el.innerHTML = `<p class="share-popover-error">${escapeHtml(text)}</p>`;
    }
    function clearSharePopoverError() {
      const el = document.getElementById('sharePopoverError');
      if (el) el.innerHTML = '';
    }

    // The visibility dropdown reuses the exact same .settings-dropdown/.dropdown-trigger/
    // .dropdown-menu/.dropdown-option classes (and their existing light-mode overrides) the
    // Settings tab's Theme/Font Size/Language dropdowns already use -- same look for free, and
    // the SAME global outside-click/Escape listeners (document-level, keyed off those class
    // names, not a specific container) already close it automatically. Its own toggle/choose
    // logic is separate from SETTINGS_DROPDOWNS on purpose: choosing an option here makes a real
    // network call and re-renders the whole popover body, neither of which that generic registry
    // (built for instant, synchronous settings like theme/font) is set up to do.
    function toggleShareVisibilityDropdown() {
      const el = document.getElementById('shareVisibilityDropdown');
      if (!el) return;
      el.classList.toggle('open');
    }

    // mode is null when the chat has no active share -- the trigger then reads the placeholder
    // "Choose who can view" instead of any option's own title, and neither option is marked
    // .selected (no checkmark either) since nothing has actually been chosen yet.
    function buildShareVisibilityDropdownHtml(mode) {
      const current = SHARE_VISIBILITY_OPTIONS.find(o => o.value === mode);
      const triggerLabel = current ? current.title : SHARE_VISIBILITY_PLACEHOLDER;
      return `
        <div class="settings-dropdown share-visibility-dropdown${current ? '' : ' share-visibility-placeholder'}" id="shareVisibilityDropdown">
          <button type="button" class="dropdown-trigger" onclick="event.stopPropagation(); toggleShareVisibilityDropdown()">
            <span class="dropdown-option-label"><span>${escapeHtml(triggerLabel)}</span></span>
            <svg class="dropdown-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"/></svg>
          </button>
          <div class="dropdown-menu" role="listbox">
            ${SHARE_VISIBILITY_OPTIONS.map(o => `
              <button type="button" class="dropdown-option${o.value === mode ? ' selected' : ''}" role="option" aria-selected="${o.value === mode}" onclick="event.stopPropagation(); chooseShareVisibility('${o.value}')">
                <span class="dropdown-option-label">
                  <span class="share-visibility-option-text">
                    <span class="share-visibility-option-title">${escapeHtml(o.title)}</span>
                    <span class="share-visibility-option-desc">${escapeHtml(o.description)}</span>
                  </span>
                </span>
                ${o.value === mode ? '<span class="dropdown-check">✓</span>' : ''}
              </button>
            `).join('')}
          </div>
        </div>
      `;
    }

    function renderSharePopover() {
      const s = shareDialogState;
      const body = document.getElementById('sharePopoverBody');
      if (!s || !body) return;
      const mode = s.share ? s.share.visibility : null;
      body.innerHTML = buildShareVisibilityDropdownHtml(mode) + `
        <div id="sharePopoverError"></div>
        <div id="sharePopoverModeContent"></div>
      `;
      renderSharePopoverModeContent();
    }

    // Generic fade+height crossfade used for the mode content below: the old content is swapped
    // out and the new content in at opacity 0, then both the container's height and its opacity
    // animate to their final values together over ~150ms, so choosing a mode or turning sharing
    // off never jumps the layout or flashes the previous state. Skipped entirely (an instant
    // swap) on the very first render for a popover (nothing to crossfade from yet) and whenever
    // prefers-reduced-motion asks for no animation.
    function animateContentSwap(el, newHtml, afterSwap) {
      const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (reduceMotion || !el.firstChild) {
        el.innerHTML = newHtml;
        if (afterSwap) afterSwap();
        return;
      }
      const startHeight = el.offsetHeight;
      el.style.height = startHeight + 'px';
      el.style.overflow = 'hidden';
      el.style.opacity = '0';
      el.innerHTML = newHtml;
      if (afterSwap) afterSwap();
      const endHeight = el.scrollHeight;
      requestAnimationFrame(() => {
        el.style.height = endHeight + 'px';
        el.style.opacity = '1';
      });
      el.addEventListener('transitionend', function onEnd(e) {
        if (e.target !== el || e.propertyName !== 'height') return;
        el.style.height = '';
        el.style.overflow = '';
        el.removeEventListener('transitionend', onEnd);
      });
    }

    // Swaps a button's label for `tempText` and back with a quick fade rather than an instant
    // text snap -- used for Copy link -> Copied. Instant (no fade) under prefers-reduced-motion.
    function fadeSwapButtonText(el, tempText, holdMs) {
      const original = el.textContent;
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        el.textContent = tempText;
        setTimeout(() => { if (el) el.textContent = original; }, holdMs);
        return;
      }
      el.style.opacity = '0';
      setTimeout(() => {
        el.textContent = tempText;
        el.style.opacity = '1';
        setTimeout(() => {
          el.style.opacity = '0';
          setTimeout(() => { el.textContent = original; el.style.opacity = '1'; }, 100);
        }, holdMs);
      }, 100);
    }

    // No active share: the dropdown (placeholder "Choose who can view") is the only thing shown
    // -- no note, no link, nothing else -- until Specific people or Public is actually chosen.
    function buildSharePopoverModeContentHtml() {
      const s = shareDialogState;
      if (!s.share) return '';

      // The id is generated client-side the instant a mode is chosen (chooseShareVisibility), so
      // there's a real link and an enabled Copy button from the very first render -- no pending/
      // disabled state, no shimmer. Copy itself still waits for server confirmation if it hasn't
      // landed yet (see wireSharePopoverModeContentHandlers), just without showing that wait.
      const url = shareFullUrl(s.share.url || `/share/${s.share.id}`);
      const hasNewerMessages = typeof s.liveMessageCount === 'number' && typeof s.share.message_count === 'number' && s.liveMessageCount > s.share.message_count;
      let html = `
        <div class="share-link-row">
          <input id="shareUrlInput" type="text" readonly value="${escapeHtml(url)}" onclick="this.select()">
          <button type="button" id="shareCopyBtn" class="share-popover-btn">Copy link</button>
        </div>
      `;
      if (s.share.visibility === 'people') {
        // No invite email is sent (see POST /shares/{id}/invites on the server -- this
        // deployment has no email sender configured, and adding one is out of scope here), so
        // the owner has to pass the link along themselves -- same Copy link button right above.
        html += `<p class="share-popover-hint">Send this link to the people you invited</p>`;
        html += `
          <div class="share-invite-row">
            <input id="shareInviteEmailInput" type="email" placeholder="Email address" autocomplete="off" aria-label="Email address to invite">
            <button type="button" id="shareInviteBtn" class="share-popover-btn">Invite</button>
          </div>
          <div class="share-people-label">People with access</div>
          <div id="sharePeopleList" class="share-people-list">${renderSharePeopleListHtml()}</div>
        `;
      }
      html += `
        <div class="share-meta-row">
          <span class="share-last-updated" id="shareLastUpdated">Last updated ${escapeHtml(formatSessionTime(s.share.updated_at || s.share.created_at))}</span>
          <button type="button" id="shareUpdateBtn" class="share-popover-link-btn">Update shared chat</button>
        </div>
      `;
      if (hasNewerMessages) {
        html += `<p class="share-newer-notice" id="shareNewerNotice">This chat has newer messages than the shared copy.</p>`;
      }
      html += `<p class="share-popover-note">${escapeHtml(SHARE_DIALOG_NOTE)}</p>`;
      html += `<button type="button" id="shareTurnOffBtn" class="share-turnoff-btn">Turn off sharing</button>`;
      return html;
    }

    function wireSharePopoverModeContentHandlers() {
      const s = shareDialogState;
      if (!s || !s.share) return;
      const copyBtn = document.getElementById('shareCopyBtn');
      if (copyBtn) copyBtn.onclick = async function() {
        // If the id was only just generated client-side and hasn't been confirmed by POST
        // /shares yet, waits for that (usually well under a second) before copying -- the share
        // view 404s on an id the server hasn't actually stored, so copying anything earlier would
        // just hand out a link that doesn't work yet.
        const live = shareDialogState;
        if (live && live.createPromise) { try { await live.createPromise; } catch (e) {} }
        if (!shareDialogState || !shareDialogState.share) return; // creation failed, or turned off meanwhile
        const freshUrl = shareFullUrl(shareDialogState.share.url || `/share/${shareDialogState.share.id}`);
        navigator.clipboard.writeText(freshUrl).then(() => fadeSwapButtonText(this, 'Copied', 2000));
      };
      const updateBtn = document.getElementById('shareUpdateBtn');
      if (updateBtn) updateBtn.onclick = shareUpdateSnapshot;
      const turnOffBtn = document.getElementById('shareTurnOffBtn');
      if (turnOffBtn) turnOffBtn.onclick = turnOffSharing;
      if (s.share.visibility === 'people') {
        const inviteBtn = document.getElementById('shareInviteBtn');
        const inviteInput = document.getElementById('shareInviteEmailInput');
        if (inviteBtn) inviteBtn.onclick = submitShareInvite;
        if (inviteInput) inviteInput.addEventListener('keydown', function(e) {
          if (e.key === 'Enter') { e.preventDefault(); submitShareInvite(); }
        });
        document.querySelectorAll('#sharePeopleList .share-people-remove-btn').forEach(btn => {
          btn.onclick = function() { removeShareInvite(this.dataset.email); };
        });
      }
    }

    function renderSharePopoverModeContent() {
      const s = shareDialogState;
      const el = document.getElementById('sharePopoverModeContent');
      if (!s || !el) return;
      animateContentSwap(el, buildSharePopoverModeContentHtml(), wireSharePopoverModeContentHandlers);
    }

    // Patches the "Last updated ..." time and the "has newer messages" notice in place -- used
    // after shareUpdateSnapshot succeeds and after a background revalidation finds the same
    // share still in the same mode, just moved on (so neither ever triggers the full mode-content
    // fade+height transition, which is reserved for an actual mode switch).
    function patchShareMetaRow() {
      const s = shareDialogState;
      if (!s || !s.share) return;
      const timeEl = document.getElementById('shareLastUpdated');
      if (timeEl) timeEl.textContent = `Last updated ${formatSessionTime(s.share.updated_at || s.share.created_at)}`;
      const hasNewerMessages = typeof s.liveMessageCount === 'number' && typeof s.share.message_count === 'number' && s.liveMessageCount > s.share.message_count;
      let notice = document.getElementById('shareNewerNotice');
      if (hasNewerMessages && !notice) {
        notice = document.createElement('p');
        notice.id = 'shareNewerNotice';
        notice.className = 'share-newer-notice';
        notice.textContent = 'This chat has newer messages than the shared copy.';
        const metaRow = document.querySelector('#sharePopoverModeContent .share-meta-row');
        if (metaRow) metaRow.insertAdjacentElement('afterend', notice);
      } else if (!hasNewerMessages && notice) {
        notice.remove();
      }
    }

    // Owner is always listed first and is never removable (there's nothing to invite/revoke --
    // they ARE the share). escapeHtml on the email here isn't defense against this app's own
    // server (already lowercased/validated server-side) so much as a second, independent layer
    // against a share that somehow stored something odd -- this renders straight into innerHTML.
    // Every row (not the owner's) carries data-email so reconcileSharePeopleList/
    // removeSharePeopleRowEl can find it later without a full re-render.
    function renderSharePeopleListHtml() {
      const s = shareDialogState;
      const ownerRow = `<div class="share-people-row"><span class="share-people-email">You (owner)</span></div>`;
      const inviteRows = (s.invites || []).map(inv => `
        <div class="share-people-row" data-email="${escapeHtml(inv.email)}">
          <span class="share-people-email">${escapeHtml(inv.email)}</span>
          <button type="button" class="share-people-remove-btn" data-email="${escapeHtml(inv.email)}">Remove</button>
        </div>
      `).join('');
      return ownerRow + inviteRows;
    }

    // Inserts one new invite row with a quick fade-in, instead of re-rendering the whole list --
    // used by both submitShareInvite's optimistic add and reconcileSharePeopleList's background
    // merge. Returns the row element (so a failed request can remove exactly this one back out).
    function addSharePeopleRow(invite) {
      const listEl = document.getElementById('sharePeopleList');
      if (!listEl) return null;
      const row = document.createElement('div');
      row.className = 'share-people-row share-people-row-entering';
      row.dataset.email = invite.email;
      row.innerHTML = `
        <span class="share-people-email">${escapeHtml(invite.email)}</span>
        <button type="button" class="share-people-remove-btn" data-email="${escapeHtml(invite.email)}">Remove</button>
      `;
      listEl.appendChild(row);
      row.querySelector('.share-people-remove-btn').onclick = function() { removeShareInvite(this.dataset.email); };
      // Two rAFs: the first lets the browser paint the entering (opacity:0) state at least once
      // before the class removal below starts the transition -- one rAF alone can still land in
      // the same frame as the append and skip straight to the end state with no visible fade.
      requestAnimationFrame(() => requestAnimationFrame(() => row.classList.remove('share-people-row-entering')));
      return row;
    }

    // Fades one invite row out, then removes it -- used by removeShareInvite's optimistic remove
    // and reconcileSharePeopleList's background merge. Returns the row (detached asynchronously)
    // so a failed request can re-add the same person back with addSharePeopleRow.
    function removeSharePeopleRowEl(email) {
      const listEl = document.getElementById('sharePeopleList');
      if (!listEl) return null;
      const row = listEl.querySelector(`.share-people-row[data-email="${CSS.escape(email)}"]`);
      if (!row) return null;
      row.classList.add('share-people-row-leaving');
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { row.remove(); return row; }
      setTimeout(() => { if (row.parentNode) row.remove(); }, 160);
      return row;
    }

    // Diffs the live #sharePeopleList DOM against a fresh invite list by email, animating in
    // whatever's newly added and out whatever's gone -- used by background revalidation so an
    // invite made or removed from another tab/device shows up without re-rendering the list
    // (and restarting every row's fade) wholesale.
    function reconcileSharePeopleList(freshInvites) {
      const s = shareDialogState;
      if (!s) return;
      s.invites = freshInvites;
      const listEl = document.getElementById('sharePeopleList');
      if (!listEl) return; // not currently showing 'people' mode content -- nothing visible to patch
      const currentEmails = Array.from(listEl.querySelectorAll('.share-people-row[data-email]')).map(r => r.dataset.email);
      const freshEmails = freshInvites.map(i => i.email);
      currentEmails.filter(e => !freshEmails.includes(e)).forEach(e => removeSharePeopleRowEl(e));
      freshInvites.filter(i => !currentEmails.includes(i.email)).forEach(i => addSharePeopleRow(i));
    }

    // Rolls shareDialogState back to a known-good share/invites pair and surfaces a small inline
    // error -- the common tail end of every rollback below. Guarded on shareDialogState still
    // being this exact state object: if the popover was closed or switched to a different chat
    // while the request was in flight, there's nothing left on screen to roll back.
    function restoreShareDialogState(s, prevShare, prevInvites, errorText) {
      if (shareDialogState !== s) return;
      s.share = prevShare;
      s.invites = prevInvites;
      renderSharePopover();
      showSharePopoverError(errorText);
    }

    // Creates the share on the server for a share the client has already started optimistically
    // (s.share.id is the client-generated id). On a 409 (an astronomically unlikely id collision
    // -- 16 random bytes -- but the server is the source of truth for uniqueness, not this
    // client) generates a new id and retries silently, swapping the visible link over in place.
    // Only ever touches shareDialogState/the cache if nothing else has since changed it (the
    // `s.share && s.share.id === id` guard): turning sharing off, or the popover closing, while
    // this is still in flight must never resurrect what the user just turned off.
    async function createShareOnServer(s, chatId, value, clientId) {
      let id = clientId;
      for (let attempt = 0; attempt < 3; attempt++) {
        let res;
        try {
          const { data: { session } } = await client.auth.getSession();
          res = await fetch(`${API_BASE}/shares`, {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
            body: JSON.stringify({ chat_id: chatId, visibility: value, id })
          });
        } catch (e) {
          if (shareDialogState === s && s.share && s.share.id === id) restoreShareDialogState(s, null, [], "Couldn't update sharing. Please try again.");
          return;
        }
        if (res.status === 409 && attempt < 2) {
          const retryId = generateShareId();
          if (shareDialogState === s && s.share && s.share.id === id) {
            s.share.id = retryId;
            s.share.url = `/share/${retryId}`;
            const input = document.getElementById('shareUrlInput');
            if (input) input.value = shareFullUrl(s.share.url);
          }
          id = retryId;
          continue;
        }
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          if (shareDialogState === s && s.share && s.share.id === id) restoreShareDialogState(s, null, [], shareDialogErrorText(res.status, data.detail));
          return;
        }
        const resolvedShare = { id: data.id, chat_id: chatId, title: s.title, url: data.url, created_at: data.created_at, updated_at: data.updated_at, view_count: 0, message_count: s.liveMessageCount || 0, visibility: data.visibility };
        setShareCacheShare(chatId, resolvedShare);
        if (shareDialogState === s && s.share && s.share.id === id) s.share = resolvedShare;
        return;
      }
      if (shareDialogState === s && s.share && s.share.id === id) restoreShareDialogState(s, null, [], "Couldn't update sharing. Please try again.");
    }

    // Specific people <-> Public switches an existing share in place (PATCH /shares/{id}, same
    // link); choosing either one with no active share yet creates it (POST /shares, via
    // createShareOnServer). Selecting the mode that's already active is a deliberate no-op -- no
    // request, no re-render, matching Claude's own dropdown behavior for "you picked what's
    // already selected." Turning sharing off entirely is the separate turnOffSharing button, not
    // a dropdown option.
    //
    // Every branch is optimistic: the dropdown and the content below update the instant this is
    // called, before any request has even been sent. A brand new share shows its real link and an
    // enabled Copy button right away too -- the id is generated client-side (generateShareId), so
    // there's nothing to wait on to know it. A failed request rolls the optimistic change back
    // (restoreShareDialogState) instead of leaving the UI confidently showing something that
    // never actually happened server-side.
    async function chooseShareVisibility(value) {
      document.querySelectorAll('.settings-dropdown.open').forEach(d => d.classList.remove('open'));
      const s = shareDialogState;
      if (!s) return;
      const currentMode = s.share ? s.share.visibility : null;
      if (value === currentMode) return;

      clearSharePopoverError();
      s.rev = (s.rev || 0) + 1; // invalidates any in-flight revalidateShareDialog started before this
      const chatId = s.chatId;

      if (!s.share) {
        const clientId = generateShareId();
        const nowIso = new Date().toISOString();
        s.share = { id: clientId, chat_id: chatId, title: s.title, url: `/share/${clientId}`, created_at: nowIso, updated_at: nowIso, view_count: 0, message_count: s.liveMessageCount || 0, visibility: value };
        s.invites = [];
        renderSharePopover();
        s.createPromise = createShareOnServer(s, chatId, value, clientId).finally(() => { if (shareDialogState === s) s.createPromise = null; });
        return;
      }

      // Existing share, switching between 'public' and 'people' -- the link/id never changes, so
      // there's nothing to wait on: the new mode's content (with the SAME url) shows at once. If a
      // create is still unconfirmed (clicked again before the first POST landed), waits for that
      // first so the PATCH below always targets an id the server actually knows about.
      const sharedBefore = s.share;
      const previousInvites = s.invites;
      const pendingCreate = s.createPromise;
      s.share = { ...s.share, visibility: value };
      if (value !== 'people') s.invites = [];
      renderSharePopover();
      if (!pendingCreate) setShareCacheShare(chatId, s.share);
      try {
        if (pendingCreate) {
          await pendingCreate;
          if (shareDialogState !== s) return;
          const entry = getShareCacheEntry(chatId);
          if (!entry || !entry.share) { restoreShareDialogState(s, null, [], "Couldn't update sharing. Please try again."); return; }
          setShareCacheShare(chatId, s.share);
        }
        const targetId = s.share.id; // kept in sync by createShareOnServer even across a 409 retry
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/shares/${targetId}`, {
          method: 'PATCH', headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ visibility: value })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          restoreShareDialogState(s, sharedBefore, previousInvites, shareDialogErrorText(res.status, data.detail));
          setShareCacheShare(chatId, sharedBefore);
          return;
        }
        if (value === 'people') {
          await refreshInvitesForChat(chatId);
          if (shareDialogState === s) reconcileSharePeopleList((getShareCacheEntry(chatId) || {}).invites || []);
        }
      } catch (e) {
        restoreShareDialogState(s, sharedBefore, previousInvites, "Couldn't update sharing. Please try again.");
        setShareCacheShare(chatId, sharedBefore);
      }
    }

    // The only way to turn sharing off now that 'private' isn't a dropdown option: revokes the
    // active share immediately (optimistic -- the popover returns to the placeholder state at
    // once) and in the background, with rollback and a small inline error if the DELETE fails. If
    // the share is still an unconfirmed client-generated id (createShareOnServer hasn't landed
    // yet), waits for that to settle before deciding whether there's anything server-side left to
    // revoke at all, so a request that arrives after this one can never resurrect what was just
    // turned off.
    async function turnOffSharing() {
      const s = shareDialogState;
      if (!s || !s.share) return;
      clearSharePopoverError();
      s.rev = (s.rev || 0) + 1;
      const previousShare = s.share;
      const previousInvites = s.invites;
      const pendingCreate = s.createPromise;
      const chatId = s.chatId;
      s.share = null;
      s.invites = [];
      renderSharePopover();

      let confirmedId;
      if (pendingCreate) {
        // Waits for the still-unconfirmed create to settle first, so a DELETE that races ahead of
        // the POST it's supposed to be undoing can never leave an orphaned active share behind.
        try { await pendingCreate; } catch (e) {}
        const entry = getShareCacheEntry(chatId);
        confirmedId = entry && entry.share ? entry.share.id : null; // null if the create itself failed
      } else {
        confirmedId = previousShare.id; // already confirmed -- this IS the real, current id
      }
      setShareCacheShare(chatId, null);
      if (!confirmedId) return; // the create never actually landed server-side -- nothing to revoke
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/shares/${confirmedId}`, { method: 'DELETE', headers: { 'Authorization': `Bearer ${session.access_token}` } });
        if (!res.ok && res.status !== 404) {
          const data = await res.json().catch(() => ({}));
          restoreShareDialogState(s, previousShare, previousInvites, shareDialogErrorText(res.status, data.detail));
          setShareCacheShare(chatId, previousShare);
        }
      } catch (e) {
        restoreShareDialogState(s, previousShare, previousInvites, "Couldn't update sharing. Please try again.");
        setShareCacheShare(chatId, previousShare);
      }
    }

    // Optimistic: the new row fades in immediately (addSharePeopleRow) and is only ever removed
    // again if the request actually fails -- no waiting on the network to see the person appear.
    async function submitShareInvite() {
      const s = shareDialogState;
      if (!s || !s.share) return;
      const input = document.getElementById('shareInviteEmailInput');
      const email = (input.value || '').trim().toLowerCase();
      if (!email) return;
      clearSharePopoverError();
      s.rev = (s.rev || 0) + 1;
      const btn = document.getElementById('shareInviteBtn');
      btn.disabled = true;
      input.value = '';
      const optimisticInvite = { email, created_at: new Date().toISOString() };
      s.invites = (s.invites || []).concat([optimisticInvite]);
      const row = addSharePeopleRow(optimisticInvite);
      try {
        // The share itself might still be an unconfirmed client-generated id (createShareOnServer
        // hasn't landed yet) -- waits for that first so this never targets an id the server
        // doesn't know about yet.
        if (s.createPromise) { try { await s.createPromise; } catch (e) {} }
        if (!shareDialogState || !shareDialogState.share) { if (row) row.remove(); return; }
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/shares/${shareDialogState.share.id}/invites`, {
          method: 'POST', headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ email })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          if (row) row.remove();
          s.invites = (s.invites || []).filter(i => i.email !== email);
          input.value = email;
          showSharePopoverError(shareDialogErrorText(res.status, data.detail));
          return;
        }
        const entry = getShareCacheEntry(s.chatId);
        if (entry) entry.invites = s.invites;
      } catch (e) {
        if (row) row.remove();
        s.invites = (s.invites || []).filter(i => i.email !== email);
        input.value = email;
        showSharePopoverError("Couldn't send that invite. Please try again.");
      } finally {
        if (document.getElementById('shareInviteBtn')) document.getElementById('shareInviteBtn').disabled = false;
      }
    }

    // Optimistic: the row fades out immediately (removeSharePeopleRowEl) and is only ever added
    // back if the request actually fails.
    async function removeShareInvite(email) {
      const s = shareDialogState;
      if (!s || !s.share) return;
      clearSharePopoverError();
      s.rev = (s.rev || 0) + 1;
      const previousInvites = s.invites;
      s.invites = (s.invites || []).filter(i => i.email !== email);
      const removedRow = removeSharePeopleRowEl(email);
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/shares/${s.share.id}/invites/${encodeURIComponent(email)}`, {
          method: 'DELETE', headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        if (!res.ok && res.status !== 404) {
          const data = await res.json().catch(() => ({}));
          s.invites = previousInvites;
          if (removedRow) addSharePeopleRow({ email, created_at: new Date().toISOString() });
          showSharePopoverError(shareDialogErrorText(res.status, data.detail));
          return;
        }
      } catch (e) {
        s.invites = previousInvites;
        if (removedRow) addSharePeopleRow({ email, created_at: new Date().toISOString() });
        showSharePopoverError("Couldn't remove that person. Please try again.");
        return;
      }
      const entry = getShareCacheEntry(s.chatId);
      if (entry) entry.invites = s.invites;
    }

    // "Update shared chat" never re-renders the rest of the popover -- only its own label
    // ("Updating...", then back) and the Last updated time/newer-messages notice patch in place
    // (patchShareMetaRow), exactly the "small inline state on the button only" this is meant to
    // feel like, never a flash of the whole content block for what's really just a timestamp.
    async function shareUpdateSnapshot() {
      const s = shareDialogState;
      if (!s || !s.share) return;
      clearSharePopoverError();
      s.rev = (s.rev || 0) + 1;
      const btn = document.getElementById('shareUpdateBtn');
      const old = btn.textContent;
      btn.disabled = true;
      btn.textContent = 'Updating...';
      try {
        // Waits for an unconfirmed client-generated id to land first, same reasoning as the Copy
        // button and submitShareInvite.
        if (s.createPromise) { try { await s.createPromise; } catch (e) {} }
        if (!shareDialogState || !shareDialogState.share) { btn.disabled = false; btn.textContent = old; return; }
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/shares/${shareDialogState.share.id}/update`, {
          method: 'POST', headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showSharePopoverError(shareDialogErrorText(res.status, data.detail));
          btn.disabled = false;
          btn.textContent = old;
          return;
        }
        s.share.updated_at = data.updated_at;
        s.share.message_count = s.liveMessageCount != null ? s.liveMessageCount : s.share.message_count;
        const entry = getShareCacheEntry(s.chatId);
        if (entry && entry.share) { entry.share.updated_at = data.updated_at; entry.share.message_count = s.share.message_count; }
        patchShareMetaRow();
        btn.disabled = false;
        btn.textContent = old;
      } catch (e) {
        showSharePopoverError("Couldn't update the shared link. Please try again.");
        btn.disabled = false;
        btn.textContent = old;
      }
    }

    // ---------- Active Sessions list (Settings > Account) ----------
    // Reads the same active_sessions rows the device-limit feature writes; a manual "Log out"
    // here just sets kicked_at directly (no grace period -- this is an explicit, immediate
    // choice, unlike the automatic over-limit kick), so the target device is discovered and
    // signed out via its own next heartbeat exactly like a limit-triggered kick, and the freed
    // slot is picked up automatically on that device's next login.
    function formatSessionTime(iso) {
      const d = new Date(iso);
      const diffMs = Date.now() - d.getTime();
      const mins = Math.floor(diffMs / 60000);
      if (mins < 1) return 'Just now';
      if (mins < 60) return `${mins} minute${mins === 1 ? '' : 's'} ago`;
      const hours = Math.floor(mins / 60);
      if (hours < 24) return `${hours} hour${hours === 1 ? '' : 's'} ago`;
      const days = Math.floor(hours / 24);
      if (days < 7) return `${days} day${days === 1 ? '' : 's'} ago`;
      return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
    }

    // ---------- Study To-do (top bar, Pro/Max only) ----------
    // Plain client for the /todos CRUD endpoints in server.py. The server is the real gate (every
    // call there re-checks the plan and returns 403 {code:"plan_required"} for Free) -- isPro()
    // here is only used to decide the UX up front (open the list vs. send the student to
    // pricing.html) so a Free user never even sees a loading spinner before being redirected, and
    // the 403 branch in loadTodos()/submitNewTodo() is a backstop in case the client's cached
    // userPlan is stale (e.g. downgraded in another tab).
    // loaded: true once todoState.tasks reflects a real server response (from either the
    // background prefetch below or a normal loadTodos() call) -- lets openTodoModal() paint
    // instantly from memory instead of waiting on a fresh /todos round trip every time it opens.
    let todoState = { tab: 'today', tasks: [], loading: false, listError: null, loaded: false };
    let todoInlineErrorTimer = null;

    // Background prefetch for Pro/Max, kicked off once at page load (see the isPro() check right
    // after refreshUsageBanner() resolves below) so the Planner pop-up has data in memory before
    // the student ever clicks the button. Never runs for Free -- todoState just stays empty and
    // openTodoModal() redirects to pricing.html before either code path matters.
    let todoPrefetchPromise = null;
    function prefetchTodos() {
      if (todoPrefetchPromise) return todoPrefetchPromise;
      todoPrefetchPromise = (async () => {
        try {
          const { data: { session } } = await client.auth.getSession();
          if (!session) return;
          const res = await fetch(`${API_BASE}/todos`, { headers: { 'Authorization': `Bearer ${session.access_token}` } });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) return;
          todoState.tasks = data.tasks || [];
          todoState.loaded = true;
          if (document.getElementById('todoModal')) renderTodoList();
        } catch (e) {
          // Silent -- loadTodos() inside openTodoModal() is the real loading path and surfaces
          // its own error if this background prefetch never managed to populate the cache.
        }
      })();
      return todoPrefetchPromise;
    }

    function _todoModalEscHandler(e) {
      if (e.key === 'Escape') closeTodoModal();
    }
    function closeTodoModal() {
      const modal = document.getElementById('todoModal');
      if (modal) modal.remove();
      document.removeEventListener('keydown', _todoModalEscHandler);
      closeTodoCalendar();
      if (todoInlineErrorTimer) { clearTimeout(todoInlineErrorTimer); todoInlineErrorTimer = null; }
    }

    async function openTodoModal() {
      const { data: { session } } = await client.auth.getSession();
      if (!session) { window.location.href = '/login.html'; return; }
      if (!isPro()) { window.location.href = '/pricing.html'; return; }
      showTodoModal();
      if (todoState.loaded) {
        // Stale-while-revalidate: paint instantly from whatever the background prefetch (or a
        // previous open this page load) already has, then quietly refresh underneath -- no
        // loading state shown since there's already real data on screen.
        renderTodoList();
        refreshTodosQuietly();
      } else {
        loadTodos();
      }
    }

    function showTodoModal() {
      const existing = document.getElementById('todoModal');
      if (existing) existing.remove();

      const modal = document.createElement('div');
      modal.id = 'todoModal';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.7);z-index:1000;display:flex;align-items:center;justify-content:center;';
      modal.onclick = function(e) { if (e.target === modal) closeTodoModal(); };

      modal.innerHTML = `
        <div class="todo-modal-panel" role="dialog" aria-modal="true" aria-label="${t('chat', 'todoTitle')}">
          <div class="todo-modal-header">
            <h3 data-i18n="chat.todoTitle">Planner</h3>
            <button class="todo-modal-close" onclick="closeTodoModal()" aria-label="Close">&#10005;</button>
          </div>
          <div class="todo-add-row">
            <input type="text" id="todoAddInput" class="todo-add-input" maxlength="200" data-i18n-placeholder="chat.todoAddPlaceholder" placeholder="${t('chat', 'todoAddPlaceholder')}" />
            <button id="todoAddBtn" class="todo-add-btn" data-i18n="chat.todoAdd">Add</button>
          </div>
          <div class="todo-date-chips" id="todoAddDateChips">
            <button type="button" class="todo-date-chip" data-chip="today" data-i18n="chat.todoDateToday">Today</button>
            <button type="button" class="todo-date-chip" data-chip="tomorrow" data-i18n="chat.todoDateTomorrow">Tomorrow</button>
            <button type="button" id="todoPickDateChip" class="todo-date-chip" data-chip="pick" data-i18n="chat.todoPickDate" aria-haspopup="dialog" aria-expanded="false">Pick date</button>
            <span id="todoDateTag" class="todo-date-tag" style="display:none;">
              <span id="todoDateTagText"></span>
              <button type="button" id="todoDateTagClear" class="todo-date-tag-clear" data-i18n-aria-label="chat.todoClearDate" aria-label="${t('chat', 'todoClearDate')}">
                <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M18 6L6 18"/><path d="M6 6l12 12"/></svg>
              </button>
            </span>
            <div id="todoCalendarPopover" class="todo-calendar-popover" style="display:none;" role="dialog" aria-label="${t('chat', 'todoPickDate')}">
              <div class="todo-cal-header">
                <button type="button" id="todoCalPrev" class="todo-cal-nav" aria-label="${t('chat', 'todoCalPrevMonth')}" data-i18n-aria-label="chat.todoCalPrevMonth">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
                </button>
                <span id="todoCalMonthYear" class="todo-cal-month-year"></span>
                <button type="button" id="todoCalNext" class="todo-cal-nav" aria-label="${t('chat', 'todoCalNextMonth')}" data-i18n-aria-label="chat.todoCalNextMonth">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>
                </button>
              </div>
              <div class="todo-cal-weekdays" id="todoCalWeekdays"></div>
              <div class="todo-cal-grid" id="todoCalGrid" role="grid"></div>
            </div>
          </div>
          <div id="todoInlineError" class="todo-inline-error" style="display:none;"></div>
          <div class="todo-tabs" role="tablist">
            <button class="todo-tab active" data-tab="today" role="tab" aria-selected="true"><span data-i18n="chat.todoTabToday">Today</span><span class="todo-tab-count" id="todoCountToday">0</span></button>
            <button class="todo-tab" data-tab="upcoming" role="tab" aria-selected="false"><span data-i18n="chat.todoTabUpcoming">Upcoming</span><span class="todo-tab-count" id="todoCountUpcoming">0</span></button>
            <button class="todo-tab" data-tab="done" role="tab" aria-selected="false"><span data-i18n="chat.todoTabDone">Done</span><span class="todo-tab-count" id="todoCountDone">0</span></button>
          </div>
          <div class="todo-list-area" id="todoListArea"></div>
        </div>
      `;
      document.body.appendChild(modal);
      document.addEventListener('keydown', _todoModalEscHandler);
      applyTranslations();

      modal.querySelectorAll('.todo-tab').forEach(btn => { btn.onclick = () => switchTodoTab(btn.dataset.tab); });
      const addBtn = document.getElementById('todoAddBtn');
      const addInput = document.getElementById('todoAddInput');
      addBtn.onclick = submitNewTodo;
      addInput.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); submitNewTodo(); } };
      addInput.focus();
      todoState.tab = 'today';
      todoAddDateChip = 'today';
      todoAddDateValue = _todoTodayStr();
      initTodoDateChips();
    }

    // ---------- Quick-add date chips (Today / Tomorrow / Pick date) ----------
    // Single-select like the Saved Questions difficulty chips: clicking the already-active chip
    // clears it back to "no due date" instead of just re-selecting it. "Pick date" opens the custom
    // calendar popover below -- no native <input type="date"> anywhere, so no browser-chrome
    // calendar and no UTC-vs-local mismatch between what's picked and what's shown/saved.
    let todoAddDateChip = null;   // 'today' | 'tomorrow' | 'pick' | null
    let todoAddDateValue = null;  // 'YYYY-MM-DD' | null (always built from local date parts)

    // All "today"/"tomorrow" date-only strings for the Planner are built from local Date parts
    // (getFullYear/getMonth/getDate), never toISOString/UTC -- otherwise a student just west of the
    // UTC boundary could see "today" roll over hours early/late and land a task in the wrong tab.
    function _todoLocalDateStr(d) {
      return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    }
    function _todoTodayStr() { return _todoLocalDateStr(new Date()); }
    function _todoTomorrowStr() {
      const d = new Date();
      d.setDate(d.getDate() + 1);
      return _todoLocalDateStr(d);
    }
    // Parses a 'YYYY-MM-DD' string as a local-midnight Date (never via `new Date(str)`, which UTC-parses
    // a bare date string and can land on the wrong calendar day depending on the student's timezone).
    function _todoParseDateStr(s) {
      const [y, m, d] = s.split('-').map(Number);
      return new Date(y, m - 1, d);
    }

    function initTodoDateChips() {
      document.querySelectorAll('#todoAddDateChips .todo-date-chip').forEach(chip => {
        chip.onclick = () => {
          const kind = chip.dataset.chip;
          if (kind === 'pick') {
            if (_isTodoCalendarOpen()) closeTodoCalendar(); else openTodoCalendar();
            return;
          }
          closeTodoCalendar();
          const value = kind === 'today' ? _todoTodayStr() : _todoTomorrowStr();
          if (todoAddDateChip === kind) {
            todoAddDateChip = null; todoAddDateValue = null;
          } else {
            todoAddDateChip = kind; todoAddDateValue = value;
          }
          renderTodoDateChips();
        };
      });
      document.getElementById('todoCalPrev').onclick = () => _todoCalGotoMonth(-1);
      document.getElementById('todoCalNext').onclick = () => _todoCalGotoMonth(1);
      document.getElementById('todoDateTagClear').onclick = () => {
        todoAddDateChip = null; todoAddDateValue = null;
        closeTodoCalendar();
        renderTodoDateChips();
      };
      renderTodoDateChips();
    }

    function resetTodoDateChips() {
      todoAddDateChip = 'today';
      todoAddDateValue = _todoTodayStr();
      closeTodoCalendar();
      renderTodoDateChips();
    }

    function renderTodoDateChips() {
      document.querySelectorAll('#todoAddDateChips .todo-date-chip').forEach(chip => {
        chip.classList.toggle('active', chip.dataset.chip === todoAddDateChip);
      });
      const tag = document.getElementById('todoDateTag');
      const tagText = document.getElementById('todoDateTagText');
      if (!tag || !tagText) return;
      if (todoAddDateChip !== 'pick' || !todoAddDateValue) { tag.style.display = 'none'; return; }
      tagText.textContent = formatTodoDueDate(todoAddDateValue);
      tag.style.display = '';
    }

    // ---------- Custom calendar popover (replaces the native <input type="date">) ----------
    let todoCalViewYear = null;
    let todoCalViewMonth = null;   // 0-indexed
    let todoCalFocusDate = null;   // 'YYYY-MM-DD' currently keyboard-focused cell
    let _todoCalKeydownHandler = null;

    // ---------- Shared calendar popover (used by both the add row and the edit row) ----------
    // The popover never renders inline inside the add row or the scrolling task list -- both
    // would clip it (the add row has no room, and .todo-list-area's overflow:auto would cut it
    // off for any row near the bottom). Instead the popover element itself is moved out to
    // document.body with position:fixed and anchored under whichever "Pick date" chip opened it
    // (see _positionTodoCalAnchoredPopover), then moved back to its original spot (and hidden) on
    // close. Only one calendar can be open at a time (add row and edit row are mutually exclusive
    // already), so a single instance is reused.
    let _todoCalAnchoredPopover = null;
    let _todoCalAnchoredChip = null;
    let _todoCalAnchoredAvoidEl = null;
    let _todoCalOverlayParent = null;
    let _todoCalOverlayNextSibling = null;
    let _todoCalOutsideHandler = null;
    let _todoCalRepositionHandler = null;

    // avoidEl (optional): an element the popover should prefer opening *above* the chip to avoid
    // covering, when there's room above -- used by the edit row so the calendar doesn't sit on
    // top of its own Save/Cancel buttons.
    function _openTodoCalPopover(popover, chip, onOutsideClose, avoidEl) {
      if (_todoCalAnchoredPopover) _closeTodoCalPopover();
      _todoCalOverlayParent = popover.parentNode;
      _todoCalOverlayNextSibling = popover.nextSibling;
      popover.classList.add('todo-cal-anchored');
      popover.style.left = ''; popover.style.top = ''; popover.style.bottom = '';
      document.body.appendChild(popover);

      _todoCalAnchoredPopover = popover;
      _todoCalAnchoredChip = chip;
      _todoCalAnchoredAvoidEl = avoidEl || null;
      _positionTodoCalAnchoredPopover();

      _todoCalOutsideHandler = (e) => {
        if (popover.contains(e.target) || chip.contains(e.target)) return;
        onOutsideClose();
      };
      document.addEventListener('mousedown', _todoCalOutsideHandler, true);
      _todoCalRepositionHandler = () => _positionTodoCalAnchoredPopover();
      window.addEventListener('resize', _todoCalRepositionHandler);
      window.addEventListener('scroll', _todoCalRepositionHandler, true);
    }

    function _closeTodoCalPopover() {
      if (!_todoCalAnchoredPopover) return;
      const popover = _todoCalAnchoredPopover;
      popover.classList.remove('todo-cal-anchored');
      popover.style.display = 'none';
      popover.style.left = ''; popover.style.top = ''; popover.style.bottom = '';
      if (_todoCalOverlayParent) _todoCalOverlayParent.insertBefore(popover, _todoCalOverlayNextSibling);
      if (_todoCalOutsideHandler) { document.removeEventListener('mousedown', _todoCalOutsideHandler, true); _todoCalOutsideHandler = null; }
      if (_todoCalRepositionHandler) {
        window.removeEventListener('resize', _todoCalRepositionHandler);
        window.removeEventListener('scroll', _todoCalRepositionHandler, true);
        _todoCalRepositionHandler = null;
      }
      _todoCalAnchoredPopover = null;
      _todoCalAnchoredChip = null;
      _todoCalAnchoredAvoidEl = null;
      _todoCalOverlayParent = null;
      _todoCalOverlayNextSibling = null;
    }

    // Anchors the popover directly under whichever chip opened it, clamped 8px inside the
    // viewport horizontally. Flips above the chip when there isn't room below (and there is room
    // above). In the edit row, a below placement that would cover the Save/Cancel buttons is
    // also avoided in favour of opening upward when there's room there, so the student can still
    // reach Save/Cancel while picking a date. Re-run on scroll/resize so it tracks the chip.
    function _positionTodoCalAnchoredPopover() {
      const popover = _todoCalAnchoredPopover;
      const chip = _todoCalAnchoredChip;
      if (!popover || !chip) return;
      const chipRect = chip.getBoundingClientRect();
      const width = popover.offsetWidth || 260;
      const height = popover.offsetHeight || 290;

      let left = chipRect.left;
      left = Math.max(8, Math.min(left, window.innerWidth - width - 8));

      const spaceBelow = window.innerHeight - chipRect.bottom;
      const spaceAbove = chipRect.top;
      let placeAbove = spaceBelow < height + 10 && spaceAbove > height + 10;
      if (!placeAbove && _todoCalAnchoredAvoidEl) {
        const avoidRect = _todoCalAnchoredAvoidEl.getBoundingClientRect();
        const belowTop = chipRect.bottom + 6;
        const wouldCoverAvoid = belowTop < avoidRect.bottom && belowTop + height > avoidRect.top;
        if (wouldCoverAvoid && spaceAbove > height + 10) placeAbove = true;
      }

      popover.style.left = left + 'px';
      popover.style.top = placeAbove ? Math.max(8, chipRect.top - height - 6) + 'px' : (chipRect.bottom + 6) + 'px';
    }

    // True while the shared popover is open and moved out to document.body -- used by the edit
    // row's focusout handler so clicking a day/nav button inside it (which now lives outside the
    // edit row in the DOM) doesn't read as "focus left the edit row" and prematurely save/close it.
    function _todoCalPopoverContains(node) {
      return !!_todoCalAnchoredPopover && _todoCalAnchoredPopover.contains(node);
    }

    function _isTodoCalendarOpen() {
      const popover = document.getElementById('todoCalendarPopover');
      return !!popover && popover.style.display !== 'none';
    }

    function _todoCalLocale() { return getLang() === 'hi' ? 'hi-IN' : 'en-IN'; }

    // Mon-Sun labels regardless of locale's own week-start convention -- Jan 2 2023 is a Monday.
    function _todoCalWeekdayLabels() {
      const fmt = new Intl.DateTimeFormat(_todoCalLocale(), { weekday: 'short' });
      const base = new Date(2023, 0, 2);
      const labels = [];
      for (let i = 0; i < 7; i++) {
        const d = new Date(base);
        d.setDate(base.getDate() + i);
        labels.push(fmt.format(d));
      }
      return labels;
    }

    function openTodoCalendar() {
      const popover = document.getElementById('todoCalendarPopover');
      const chip = document.getElementById('todoPickDateChip');
      if (!popover || !chip) return;
      const hasSelection = todoAddDateChip === 'pick' && todoAddDateValue;
      const base = hasSelection ? _todoParseDateStr(todoAddDateValue) : new Date();
      todoCalViewYear = base.getFullYear();
      todoCalViewMonth = base.getMonth();
      todoCalFocusDate = hasSelection ? todoAddDateValue : _todoTodayStr();
      renderTodoCalendar();
      popover.style.display = '';
      chip.setAttribute('aria-expanded', 'true');
      _openTodoCalPopover(popover, chip, () => { closeTodoCalendar(); chip.focus(); });
      _todoCalKeydownHandler = _handleTodoCalKeydown;
      document.addEventListener('keydown', _todoCalKeydownHandler, true);
    }

    function closeTodoCalendar() {
      const chip = document.getElementById('todoPickDateChip');
      _closeTodoCalPopover();
      if (chip) chip.setAttribute('aria-expanded', 'false');
      if (_todoCalKeydownHandler) { document.removeEventListener('keydown', _todoCalKeydownHandler, true); _todoCalKeydownHandler = null; }
    }

    function _handleTodoCalKeydown(e) {
      if (!_isTodoCalendarOpen()) return;
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation();
        closeTodoCalendar();
        document.getElementById('todoPickDateChip').focus();
        return;
      }
      const deltas = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
      if (e.key in deltas) {
        e.preventDefault(); e.stopPropagation();
        const d = _todoParseDateStr(todoCalFocusDate);
        d.setDate(d.getDate() + deltas[e.key]);
        todoCalFocusDate = _todoLocalDateStr(d);
        todoCalViewYear = d.getFullYear();
        todoCalViewMonth = d.getMonth();
        renderTodoCalendar();
        _focusTodoCalDay(todoCalFocusDate);
        return;
      }
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); e.stopPropagation();
        _selectTodoCalDay(todoCalFocusDate);
      }
    }

    function _focusTodoCalDay(dateStr) {
      const el = document.querySelector(`#todoCalGrid [data-date="${dateStr}"]`);
      if (el) el.focus();
    }

    function _selectTodoCalDay(dateStr) {
      todoAddDateChip = 'pick';
      todoAddDateValue = dateStr;
      closeTodoCalendar();
      renderTodoDateChips();
      document.getElementById('todoPickDateChip').focus();
    }

    function _todoCalGotoMonth(delta) {
      todoCalViewMonth += delta;
      if (todoCalViewMonth < 0) { todoCalViewMonth = 11; todoCalViewYear--; }
      else if (todoCalViewMonth > 11) { todoCalViewMonth = 0; todoCalViewYear++; }
      const daysInNewMonth = new Date(todoCalViewYear, todoCalViewMonth + 1, 0).getDate();
      const focusDay = Math.min(_todoParseDateStr(todoCalFocusDate).getDate(), daysInNewMonth);
      todoCalFocusDate = _todoLocalDateStr(new Date(todoCalViewYear, todoCalViewMonth, focusDay));
      renderTodoCalendar();
    }

    function renderTodoCalendar() {
      const monthYearEl = document.getElementById('todoCalMonthYear');
      const weekdaysEl = document.getElementById('todoCalWeekdays');
      const gridEl = document.getElementById('todoCalGrid');
      if (!monthYearEl || !weekdaysEl || !gridEl) return;
      const locale = _todoCalLocale();
      const monthLabel = new Intl.DateTimeFormat(locale, { month: 'long', year: 'numeric' }).format(new Date(todoCalViewYear, todoCalViewMonth, 1));
      monthYearEl.textContent = localizeNum(monthLabel);
      weekdaysEl.innerHTML = _todoCalWeekdayLabels().map(l => `<span>${escapeHtml(l)}</span>`).join('');

      const todayStr = _todoTodayStr();
      const selectedStr = todoAddDateChip === 'pick' ? todoAddDateValue : null;
      const firstOfMonth = new Date(todoCalViewYear, todoCalViewMonth, 1);
      const firstWeekday = (firstOfMonth.getDay() + 6) % 7; // 0 = Monday
      const daysInMonth = new Date(todoCalViewYear, todoCalViewMonth + 1, 0).getDate();
      const daysInPrevMonth = new Date(todoCalViewYear, todoCalViewMonth, 0).getDate();

      const cells = [];
      for (let i = 0; i < firstWeekday; i++) {
        const dayNum = daysInPrevMonth - firstWeekday + 1 + i;
        cells.push({ dateStr: _todoLocalDateStr(new Date(todoCalViewYear, todoCalViewMonth - 1, dayNum)), dayNum, otherMonth: true });
      }
      for (let day = 1; day <= daysInMonth; day++) {
        cells.push({ dateStr: _todoLocalDateStr(new Date(todoCalViewYear, todoCalViewMonth, day)), dayNum: day, otherMonth: false });
      }
      let nextDay = 1;
      while (cells.length % 7 !== 0) {
        cells.push({ dateStr: _todoLocalDateStr(new Date(todoCalViewYear, todoCalViewMonth + 1, nextDay)), dayNum: nextDay, otherMonth: true });
        nextDay++;
      }

      gridEl.innerHTML = cells.map(c => {
        const classes = ['todo-cal-day'];
        if (c.otherMonth) classes.push('other-month');
        if (c.dateStr === todayStr) classes.push('is-today');
        if (c.dateStr === selectedStr) classes.push('selected');
        const focusable = c.dateStr === todoCalFocusDate;
        return `<button type="button" class="${classes.join(' ')}" data-date="${c.dateStr}" tabindex="${focusable ? '0' : '-1'}" aria-label="${escapeHtml(c.dateStr)}">${localizeNum(c.dayNum)}</button>`;
      }).join('');
      gridEl.querySelectorAll('.todo-cal-day').forEach(btn => {
        btn.onclick = () => _selectTodoCalDay(btn.dataset.date);
      });
    }

    function switchTodoTab(tabName) {
      todoState.tab = tabName;
      document.querySelectorAll('#todoModal .todo-tab').forEach(btn => {
        const active = btn.dataset.tab === tabName;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      });
      renderTodoList();
    }

    function showTodoInlineError(msg) {
      const el = document.getElementById('todoInlineError');
      if (!el) return;
      el.textContent = msg;
      el.style.display = '';
      if (todoInlineErrorTimer) clearTimeout(todoInlineErrorTimer);
      todoInlineErrorTimer = setTimeout(() => { el.style.display = 'none'; }, 5000);
    }

    // True when a 403 carries the server's plan_required code -- the single shape every /todos
    // endpoint uses for "this account isn't Pro/Max" (see TODO_PLAN_REQUIRED_DETAIL in server.py).
    function _isTodoPlanRequired(status, body) {
      return status === 403 && body && body.detail && body.detail.code === 'plan_required';
    }

    async function loadTodos() {
      todoState.loading = true;
      todoState.listError = null;
      renderTodoList();
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/todos`, { headers: { 'Authorization': `Bearer ${session.access_token}` } });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) { closeTodoModal(); window.location.href = '/pricing.html'; return; }
        if (!res.ok) throw new Error('load failed');
        todoState.tasks = data.tasks || [];
        todoState.loaded = true;
        todoState.loading = false;
      } catch (e) {
        todoState.loading = false;
        todoState.listError = t('chat', 'todoError');
      }
      renderTodoList();
    }

    // Quiet background refresh for the stale-while-revalidate path above -- same fetch as
    // loadTodos() but never flips todoState.loading (no spinner over a list that's already on
    // screen) and, on failure, leaves the cached list exactly as it was rather than erroring out
    // a view that was working a moment ago.
    async function refreshTodosQuietly() {
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/todos`, { headers: { 'Authorization': `Bearer ${session.access_token}` } });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) { closeTodoModal(); window.location.href = '/pricing.html'; return; }
        if (!res.ok) return;
        todoState.tasks = data.tasks || [];
        todoState.loaded = true;
        todoState.listError = null;
        renderTodoList();
      } catch (e) {
        // Keep showing the cached list -- a failed background refresh shouldn't disrupt a
        // pop-up that's already displaying data.
      }
    }

    async function submitNewTodo() {
      const input = document.getElementById('todoAddInput');
      if (!input) return;
      const title = input.value.trim();
      if (!title) return;
      const due_date = todoAddDateValue || null;
      const addBtn = document.getElementById('todoAddBtn');
      addBtn.disabled = true;

      // Optimistic insert: a temp client-side id so the row appears immediately, swapped for the
      // real server row (or rolled back entirely on failure) once the save resolves -- same
      // pattern as toggleTodoDone/deleteTodoTask below.
      const tempId = 'temp-' + Date.now() + '-' + Math.random().toString(36).slice(2);
      const tempTask = { id: tempId, title, due_date, done: false, created_at: new Date().toISOString(), done_at: null };
      todoState.tasks.unshift(tempTask);
      input.value = '';
      resetTodoDateChips();
      renderTodoList();
      input.focus();

      try {
        const { data: { session } } = await client.auth.getSession();
        const body = { title, due_date };
        const res = await fetch(`${API_BASE}/todos`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify(body)
        });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) { closeTodoModal(); window.location.href = '/pricing.html'; return; }
        if (!res.ok || !data.task) {
          todoState.tasks = todoState.tasks.filter(x => x.id !== tempId);
          showTodoInlineError(typeof data.detail === 'string' ? data.detail : t('chat', 'todoError'));
          renderTodoList();
          return;
        }
        const idx = todoState.tasks.findIndex(x => x.id === tempId);
        if (idx !== -1) todoState.tasks[idx] = data.task;
        renderTodoList();
      } catch (e) {
        todoState.tasks = todoState.tasks.filter(x => x.id !== tempId);
        showTodoInlineError(t('chat', 'todoError'));
        renderTodoList();
      } finally {
        addBtn.disabled = false;
      }
    }

    async function toggleTodoDone(id, done) {
      const idx = todoState.tasks.findIndex(x => x.id === id);
      if (idx === -1) return;
      const prev = todoState.tasks[idx];
      todoState.tasks[idx] = { ...prev, done, done_at: done ? new Date().toISOString() : null };
      renderTodoList();
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/todos/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ done })
        });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) { closeTodoModal(); window.location.href = '/pricing.html'; return; }
        if (!res.ok || !data.task) throw new Error('update failed');
        const idx2 = todoState.tasks.findIndex(x => x.id === id);
        if (idx2 !== -1) todoState.tasks[idx2] = data.task;
        renderTodoList();
      } catch (e) {
        const idx3 = todoState.tasks.findIndex(x => x.id === id);
        if (idx3 !== -1) todoState.tasks[idx3] = prev;
        showTodoInlineError(t('chat', 'todoError'));
        renderTodoList();
      }
    }

    // ---------- Inline edit (title + date) for an existing task ----------
    // Own chip/calendar state (todoEditState), completely separate from the add row's
    // todoAddDateChip/todoAddDateValue -- editing a task never touches the add row's selection,
    // and adding a task never touches an in-progress edit. Only one edit row exists in the DOM at
    // a time (starting a new edit always blurs -- and so finishes -- any edit already in progress),
    // so fixed element ids (no per-task suffix) are safe here, same simplifying assumption the
    // top-level add-row calendar singleton already makes.
    let todoEditState = null; // { dateChip, dateValue, calViewYear, calViewMonth, _keyHandler }

    function _todoEditChipsHtml() {
      return `
        <div class="todo-date-chips todo-edit-date-chips" id="todoEditDateChips">
          <button type="button" class="todo-date-chip" data-chip="today" data-i18n="chat.todoDateToday">${escapeHtml(t('chat', 'todoDateToday'))}</button>
          <button type="button" class="todo-date-chip" data-chip="tomorrow" data-i18n="chat.todoDateTomorrow">${escapeHtml(t('chat', 'todoDateTomorrow'))}</button>
          <button type="button" id="todoEditPickChip" class="todo-date-chip" data-chip="pick" data-i18n="chat.todoPickDate" aria-haspopup="dialog" aria-expanded="false">${escapeHtml(t('chat', 'todoPickDate'))}</button>
          <span id="todoEditDateTag" class="todo-date-tag" style="display:none;"><span id="todoEditDateTagText"></span></span>
          <div id="todoEditCalendarPopover" class="todo-calendar-popover" style="display:none;" role="dialog" aria-label="${escapeHtml(t('chat', 'todoPickDate'))}">
            <div class="todo-cal-header">
              <button type="button" id="todoEditCalPrev" class="todo-cal-nav" data-i18n-aria-label="chat.todoCalPrevMonth" aria-label="${escapeHtml(t('chat', 'todoCalPrevMonth'))}">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
              </button>
              <span id="todoEditCalMonthYear" class="todo-cal-month-year"></span>
              <button type="button" id="todoEditCalNext" class="todo-cal-nav" data-i18n-aria-label="chat.todoCalNextMonth" aria-label="${escapeHtml(t('chat', 'todoCalNextMonth'))}">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg>
              </button>
            </div>
            <div class="todo-cal-weekdays" id="todoEditCalWeekdays"></div>
            <div class="todo-cal-grid" id="todoEditCalGrid"></div>
          </div>
        </div>
        <div class="todo-edit-actions" id="todoEditActions">
          <button type="button" class="todo-edit-cancel-btn" id="todoEditCancelBtn" data-i18n="chat.todoEditCancel">${escapeHtml(t('chat', 'todoEditCancel'))}</button>
          <button type="button" class="todo-edit-save-btn" id="todoEditSaveBtn" data-i18n="chat.todoEditSave">${escapeHtml(t('chat', 'todoEditSave'))}</button>
        </div>
        <div class="todo-edit-error" id="todoEditErrorMsg" style="display:none;"></div>`;
    }

    // No "clear" control and no toggle-off on an already-active chip here -- a task's date can
    // never be made empty from the edit row (unlike the add row's quick-add chips, which can
    // clear back to "no due date").
    function _initTodoEditDateChips(originalDue) {
      todoEditState = {
        dateChip: originalDue === _todoTodayStr() ? 'today' : originalDue === _todoTomorrowStr() ? 'tomorrow' : originalDue ? 'pick' : null,
        dateValue: originalDue || null,
        calViewYear: null, calViewMonth: null,
        _keyHandler: null,
      };
      document.querySelectorAll('#todoEditDateChips .todo-date-chip').forEach(chip => {
        chip.onclick = () => {
          const kind = chip.dataset.chip;
          if (kind === 'pick') {
            if (_isTodoEditCalOpen()) _closeTodoEditCalendar(); else _openTodoEditCalendar();
            return;
          }
          _closeTodoEditCalendar();
          todoEditState.dateChip = kind;
          todoEditState.dateValue = kind === 'today' ? _todoTodayStr() : _todoTomorrowStr();
          _renderTodoEditDateChips();
        };
      });
      document.getElementById('todoEditCalPrev').onclick = () => _todoEditCalGotoMonth(-1);
      document.getElementById('todoEditCalNext').onclick = () => _todoEditCalGotoMonth(1);
      _renderTodoEditDateChips();
    }

    function _renderTodoEditDateChips() {
      if (!todoEditState) return;
      document.querySelectorAll('#todoEditDateChips .todo-date-chip').forEach(chip => {
        chip.classList.toggle('active', chip.dataset.chip === todoEditState.dateChip);
      });
      const tag = document.getElementById('todoEditDateTag');
      const tagText = document.getElementById('todoEditDateTagText');
      if (!tag || !tagText) return;
      if (todoEditState.dateChip !== 'pick' || !todoEditState.dateValue) { tag.style.display = 'none'; return; }
      tagText.textContent = formatTodoDueDate(todoEditState.dateValue);
      tag.style.display = '';
    }

    function _isTodoEditCalOpen() {
      const popover = document.getElementById('todoEditCalendarPopover');
      return !!popover && popover.style.display !== 'none';
    }

    function _openTodoEditCalendar() {
      const popover = document.getElementById('todoEditCalendarPopover');
      const chip = document.getElementById('todoEditPickChip');
      if (!todoEditState || !popover || !chip) return;
      const hasSel = todoEditState.dateChip === 'pick' && todoEditState.dateValue;
      const base = hasSel ? _todoParseDateStr(todoEditState.dateValue) : new Date();
      todoEditState.calViewYear = base.getFullYear();
      todoEditState.calViewMonth = base.getMonth();
      _renderTodoEditCalendar();
      popover.style.display = '';
      chip.setAttribute('aria-expanded', 'true');
      _openTodoCalPopover(popover, chip, () => { _closeTodoEditCalendar(); chip.focus(); }, document.getElementById('todoEditActions'));
      todoEditState._keyHandler = (e) => {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _closeTodoEditCalendar(); chip.focus(); }
      };
      document.addEventListener('keydown', todoEditState._keyHandler, true);
    }

    function _closeTodoEditCalendar() {
      const chip = document.getElementById('todoEditPickChip');
      _closeTodoCalPopover();
      if (chip) chip.setAttribute('aria-expanded', 'false');
      if (todoEditState && todoEditState._keyHandler) {
        document.removeEventListener('keydown', todoEditState._keyHandler, true);
        todoEditState._keyHandler = null;
      }
    }

    function _todoEditCalGotoMonth(delta) {
      if (!todoEditState) return;
      todoEditState.calViewMonth += delta;
      if (todoEditState.calViewMonth < 0) { todoEditState.calViewMonth = 11; todoEditState.calViewYear--; }
      else if (todoEditState.calViewMonth > 11) { todoEditState.calViewMonth = 0; todoEditState.calViewYear++; }
      _renderTodoEditCalendar();
    }

    function _renderTodoEditCalendar() {
      const monthYearEl = document.getElementById('todoEditCalMonthYear');
      const weekdaysEl = document.getElementById('todoEditCalWeekdays');
      const gridEl = document.getElementById('todoEditCalGrid');
      if (!todoEditState || !monthYearEl || !weekdaysEl || !gridEl) return;
      const locale = _todoCalLocale();
      const monthLabel = new Intl.DateTimeFormat(locale, { month: 'long', year: 'numeric' }).format(new Date(todoEditState.calViewYear, todoEditState.calViewMonth, 1));
      monthYearEl.textContent = localizeNum(monthLabel);
      weekdaysEl.innerHTML = _todoCalWeekdayLabels().map(l => `<span>${escapeHtml(l)}</span>`).join('');

      const todayStr = _todoTodayStr();
      const selectedStr = todoEditState.dateChip === 'pick' ? todoEditState.dateValue : null;
      const firstOfMonth = new Date(todoEditState.calViewYear, todoEditState.calViewMonth, 1);
      const firstWeekday = (firstOfMonth.getDay() + 6) % 7;
      const daysInMonth = new Date(todoEditState.calViewYear, todoEditState.calViewMonth + 1, 0).getDate();
      const daysInPrevMonth = new Date(todoEditState.calViewYear, todoEditState.calViewMonth, 0).getDate();

      const cells = [];
      for (let i = 0; i < firstWeekday; i++) {
        const dayNum = daysInPrevMonth - firstWeekday + 1 + i;
        cells.push({ dateStr: _todoLocalDateStr(new Date(todoEditState.calViewYear, todoEditState.calViewMonth - 1, dayNum)), dayNum, otherMonth: true });
      }
      for (let day = 1; day <= daysInMonth; day++) {
        cells.push({ dateStr: _todoLocalDateStr(new Date(todoEditState.calViewYear, todoEditState.calViewMonth, day)), dayNum: day, otherMonth: false });
      }
      let nextDay = 1;
      while (cells.length % 7 !== 0) {
        cells.push({ dateStr: _todoLocalDateStr(new Date(todoEditState.calViewYear, todoEditState.calViewMonth + 1, nextDay)), dayNum: nextDay, otherMonth: true });
        nextDay++;
      }

      gridEl.innerHTML = cells.map(c => {
        const classes = ['todo-cal-day'];
        if (c.otherMonth) classes.push('other-month');
        if (c.dateStr === todayStr) classes.push('is-today');
        if (c.dateStr === selectedStr) classes.push('selected');
        return `<button type="button" class="${classes.join(' ')}" data-date="${c.dateStr}">${localizeNum(c.dayNum)}</button>`;
      }).join('');
      gridEl.querySelectorAll('.todo-cal-day').forEach(btn => {
        btn.onclick = () => {
          todoEditState.dateChip = 'pick';
          todoEditState.dateValue = btn.dataset.date;
          _closeTodoEditCalendar();
          _renderTodoEditDateChips();
          // Same as the add row's _selectTodoCalDay: refocus the Pick-date chip (still inside the
          // edit row) instead of leaving focus on the now-hidden day button, which the browser
          // would otherwise drop to <body> -- outside the row, which would read as "the edit is
          // finished" to the focusout handler below before the student is done editing.
          document.getElementById('todoEditPickChip').focus();
        };
      });
    }

    function startEditTodoTitle(id) {
      const titleEl = document.getElementById(`todoItemTitle-${id}`);
      if (!titleEl) return;
      const task = todoState.tasks.find(x => x.id === id);
      if (!task) return;
      const original = task.title;
      const originalDue = _todoDateOnly(task.due_date);
      // The row's own due-date tag (e.g. the red "24 Oct" overdue tag) sits right after the title
      // as a sibling inside .todo-item-body -- replaceWith below only swaps out the title, so hide
      // this tag while editing rather than showing it alongside the edit box's own blue
      // picked-date tag. Restored on cancel; a successful save re-renders the whole list anyway.
      const rowDateTag = titleEl.nextElementSibling && titleEl.nextElementSibling.classList.contains('todo-item-date')
        ? titleEl.nextElementSibling : null;
      if (rowDateTag) rowDateTag.style.display = 'none';
      const wrapper = document.createElement('div');
      wrapper.className = 'todo-item-edit-row';
      wrapper.innerHTML = `<input type="text" class="todo-item-title-input" id="todoEditTitleInput" maxlength="500" value="${escapeHtml(original)}" />${_todoEditChipsHtml()}`;
      titleEl.replaceWith(wrapper);
      const input = document.getElementById('todoEditTitleInput');
      const saveBtn = document.getElementById('todoEditSaveBtn');
      const cancelBtn = document.getElementById('todoEditCancelBtn');
      const errEl = document.getElementById('todoEditErrorMsg');
      input.focus();
      input.select();
      _initTodoEditDateChips(originalDue);

      // Scroll the row fully into view the moment it grows into edit mode (title input + date
      // chips + Save/Cancel), so a row near the bottom of a long list doesn't leave its own
      // action buttons clipped below the scrolling list's edge.
      const itemEl = wrapper.closest('.todo-item');
      if (itemEl) itemEl.scrollIntoView({ block: 'nearest', behavior: 'smooth' });

      let closed = false;
      let saving = false;

      const setSaving = (isSaving) => {
        saving = isSaving;
        input.disabled = isSaving;
        saveBtn.disabled = isSaving;
        cancelBtn.disabled = isSaving;
        saveBtn.textContent = isSaving ? t('chat', 'todoEditSaving') : t('chat', 'todoEditSave');
      };

      const cancel = () => {
        if (closed || saving) return;
        closed = true;
        _closeTodoEditCalendar();
        todoEditState = null;
        wrapper.replaceWith(titleEl);
        if (rowDateTag) rowDateTag.style.display = '';
      };

      const save = async () => {
        if (closed || saving) return;
        _closeTodoEditCalendar();
        const value = input.value.trim();
        const newDue = todoEditState ? todoEditState.dateValue : originalDue;
        const titleChanged = Boolean(value && value !== original);
        const dateChanged = Boolean(newDue !== originalDue);
        if (!titleChanged && !dateChanged) { cancel(); return; }
        const patch = {};
        if (titleChanged) patch.title = value;
        if (dateChanged) patch.due_date = newDue;
        errEl.style.display = 'none';
        setSaving(true);
        const ok = await saveTodoEdit(id, patch);
        if (closed) return; // row was torn down (e.g. modal closed) while the request was in flight
        setSaving(false);
        if (ok) {
          closed = true;
          todoEditState = null;
          renderTodoList();
          _flashTodoSavedBadge(id);
        } else {
          errEl.textContent = t('chat', 'todoError');
          errEl.style.display = '';
          input.focus();
        }
      };

      saveBtn.onclick = save;
      cancelBtn.onclick = cancel;
      // Delegated on the wrapper, not just the title input -- focus can be on a date chip or a
      // Save/Cancel button when Escape is pressed (e.g. right after picking a date), and Escape
      // must cancel the edit row from any of them rather than falling through, unhandled, to the
      // Planner modal's own document-level Escape handler (which would close the whole modal).
      // stopPropagation keeps it from doing exactly that.
      wrapper.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.target === input) { e.preventDefault(); save(); }
        else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancel(); }
      });
      // Delegated on the wrapper (not just the title input) via the bubbling 'focusout' event --
      // the edit row now has several focusable controls (date chips, calendar nav, calendar day
      // cells, Save/Cancel), and focus can leave any of them, not just the title input, once the
      // student starts clicking around the date picker. 'blur' doesn't bubble, so a single
      // listener per control would be needed instead; 'focusout' bubbles, so one listener on the
      // wrapper catches focus leaving any descendant. Only saves when focus actually leaves the
      // row -- moving focus between the row's own controls, or into the calendar overlay (which
      // now lives outside the wrapper in the DOM while open), must not save/close it. Also skips
      // while a save is already in flight, since disabling the inputs mid-save triggers a
      // synchronous blur/focusout of its own.
      wrapper.addEventListener('focusout', (e) => {
        if (closed || saving) return;
        if (wrapper.contains(e.relatedTarget) || _todoCalPopoverContains(e.relatedTarget)) return;
        save();
      });
    }

    // Briefly shows a "Saved" confirmation under the row's title after a successful edit --
    // no-ops if the task moved out of the currently-active tab (e.g. its due date changed) and so
    // isn't rendered after renderTodoList() rebuilds the list.
    function _flashTodoSavedBadge(id) {
      const itemEl = document.getElementById(`todoItem-${id}`);
      const body = itemEl ? itemEl.querySelector('.todo-item-body') : null;
      if (!body) return;
      const badge = document.createElement('div');
      badge.className = 'todo-item-saved-badge';
      badge.textContent = t('chat', 'todoEditSaved');
      body.appendChild(badge);
      setTimeout(() => { badge.remove(); }, 1500);
    }

    async function saveTodoEdit(id, patch) {
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/todos/${encodeURIComponent(id)}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify(patch)
        });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) { closeTodoModal(); window.location.href = '/pricing.html'; return false; }
        if (!res.ok || !data.task) return false;
        const idx = todoState.tasks.findIndex(x => x.id === id);
        if (idx !== -1) todoState.tasks[idx] = data.task;
        return true;
      } catch (e) {
        return false;
      }
    }

    async function deleteTodoTask(id) {
      const prevTasks = todoState.tasks;
      todoState.tasks = todoState.tasks.filter(x => x.id !== id);
      renderTodoList();
      try {
        const { data: { session } } = await client.auth.getSession();
        const res = await fetch(`${API_BASE}/todos/${encodeURIComponent(id)}`, {
          method: 'DELETE',
          headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        const data = res.status === 403 ? await res.json().catch(() => ({})) : null;
        if (data && _isTodoPlanRequired(res.status, data)) { closeTodoModal(); window.location.href = '/pricing.html'; return; }
        if (!res.ok) throw new Error('delete failed');
      } catch (e) {
        todoState.tasks = prevTasks;
        showTodoInlineError(t('chat', 'todoError'));
        renderTodoList();
      }
    }

    function _todoDateOnly(d) { return d ? String(d).slice(0, 10) : null; }

    function _todoCategory(task) {
      if (task.done) return 'done';
      const due = _todoDateOnly(task.due_date);
      if (!due) return 'upcoming';
      return due <= _todoTodayStr() ? 'today' : 'upcoming';
    }

    function formatTodoDueDate(dateStr) {
      const d = new Date(dateStr + 'T00:00:00');
      if (isNaN(d.getTime())) return dateStr;
      const locale = getLang() === 'hi' ? 'hi-IN' : 'en-IN';
      return localizeNum(d.toLocaleDateString(locale, { month: 'short', day: 'numeric' }));
    }

    // Today/Tomorrow read better on a task row than "20 Oct"/"21 Oct" would -- falls back to the
    // short date for anything further out, same formatTodoDueDate used by the add-row's date tag.
    function _todoDueDateLabel(dateStr) {
      const todayStr = _todoTodayStr();
      if (dateStr === todayStr) return t('chat', 'todoDateToday');
      if (dateStr === _todoTomorrowStr()) return t('chat', 'todoDateTomorrow');
      return formatTodoDueDate(dateStr);
    }

    function renderTodoItem(task) {
      const todayStr = _todoTodayStr();
      const overdue = !task.done && task.due_date && _todoDateOnly(task.due_date) < todayStr;
      const dateLabel = task.due_date ? _todoDueDateLabel(_todoDateOnly(task.due_date)) : '';
      return `
        <div class="todo-item${task.done ? ' todo-item-done' : ''}" id="todoItem-${task.id}">
          <button class="todo-check${task.done ? ' checked' : ''}" onclick="toggleTodoDone('${task.id}', ${!task.done})" aria-label="${task.done ? t('chat', 'todoMarkNotDone') : t('chat', 'todoMarkDone')}">${task.done ? '&#10003;' : ''}</button>
          <div class="todo-item-body">
            <div class="todo-item-title" id="todoItemTitle-${task.id}">${escapeHtml(task.title)}</div>
            ${dateLabel ? `<div class="todo-item-date${overdue ? ' overdue' : ''}">${escapeHtml(dateLabel)}</div>` : ''}
          </div>
          <button class="todo-edit-btn" onclick="startEditTodoTitle('${task.id}')" title="${t('chat', 'todoEdit')}" data-i18n-title="chat.todoEdit" aria-label="${t('chat', 'todoEdit')}">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>
          </button>
          <button class="todo-delete-btn" onclick="deleteTodoTask('${task.id}')" title="${t('chat', 'todoDelete')}" data-i18n-title="chat.todoDelete" aria-label="${t('chat', 'todoDelete')}">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
          </button>
        </div>`;
    }

    const TODO_EMPTY_ICON = '<svg class="todo-empty-icon" width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 3h6"/><path d="M9 12l2 2 4-4"/></svg>';

    function updateTodoTabCounts() {
      const counts = { today: 0, upcoming: 0, done: 0 };
      todoState.tasks.forEach(task => { counts[_todoCategory(task)]++; });
      const todayEl = document.getElementById('todoCountToday');
      const upcomingEl = document.getElementById('todoCountUpcoming');
      const doneEl = document.getElementById('todoCountDone');
      if (todayEl) todayEl.textContent = localizeNum(counts.today);
      if (upcomingEl) upcomingEl.textContent = localizeNum(counts.upcoming);
      if (doneEl) doneEl.textContent = localizeNum(counts.done);
    }

    function renderTodoList() {
      const area = document.getElementById('todoListArea');
      if (!area) return;
      updateTodoTabCounts();
      if (todoState.loading) {
        area.innerHTML = `<div class="todo-state-msg">${escapeHtml(t('chat', 'todoLoading'))}</div>`;
        return;
      }
      if (todoState.listError) {
        area.innerHTML = `<div class="todo-state-msg todo-state-error">${escapeHtml(todoState.listError)}</div>`;
        return;
      }
      const items = todoState.tasks.filter(task => _todoCategory(task) === todoState.tab);
      if (!items.length) {
        const emptyKey = todoState.tab === 'today' ? 'todoEmptyToday' : todoState.tab === 'upcoming' ? 'todoEmptyUpcoming' : 'todoEmptyDone';
        area.innerHTML = `<div class="todo-empty">${TODO_EMPTY_ICON}<div>${escapeHtml(t('chat', emptyKey))}</div></div>`;
        return;
      }
      const sorted = [...items].sort((a, b) => {
        if (todoState.tab === 'done') return new Date(b.done_at || 0) - new Date(a.done_at || 0);
        if (!a.due_date && !b.due_date) return 0;
        if (!a.due_date) return 1;
        if (!b.due_date) return -1;
        return a.due_date.localeCompare(b.due_date);
      });
      area.innerHTML = sorted.map(renderTodoItem).join('');
    }

    // ---------- Planner quick-add from chat ----------
    // Renders the PLANNER_TASK/PLANNER_UPGRADE marker server.py's chat quick-add short-circuit
    // sends (see streamAIResponse's own isPlannerTask/isPlannerUpgrade branch) as a confirm card
    // inline in the chat bubble, both live and on reload (addMessageRow's own msgObj.plannerCard/
    // plannerUpgrade check). Reuses the Planner modal's own date-chip/calendar CSS classes
    // (.todo-date-chip, .todo-calendar-popover, .todo-cal-*) for a visually identical date picker,
    // but with its own small per-card JS state -- the modal's calendar is a global singleton (only
    // ever one instance open at a time), which is wrong for chat history, where many cards can
    // exist on screen/in one conversation at once, each needing independent state.
    const _plannerCardState = {}; // cardId -> { msgIndex, dateChip, dateValue, calViewYear, calViewMonth, _outsideHandler, _keyHandler }
    // A monotonic counter, not `'m' + msgIndex` -- a retry or a future render path that doesn't
    // fully clear its textArea before re-rendering could otherwise leave a stale card from an
    // earlier render still in the DOM under the same msgIndex, and two elements sharing one id is
    // exactly the kind of bug a plain counter can't have (confirmed live: an earlier version of
    // this using msgIndex-derived ids broke document.getElementById lookups once that happened).
    let _plannerCardSeq = 0;

    function _plannerCardHtml(cardId, title, due, status) {
      if (status === 'added') {
        return `<div class="planner-card planner-card-done" id="plannerCard-${cardId}">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M8 12l2.5 2.5L16 9"/></svg>
          <span>${escapeHtml(t('chat', 'plannerCardAdded'))}</span>
        </div>`;
      }
      if (status === 'cancelled') {
        return `<div class="planner-card planner-card-done planner-card-cancelled" id="plannerCard-${cardId}">
          <span>${escapeHtml(t('chat', 'plannerCardCancelled'))}</span>
        </div>`;
      }
      return `<div class="planner-card" id="plannerCard-${cardId}">
        <input type="text" class="planner-card-title-input" id="plannerCardTitle-${cardId}" maxlength="200" value="${escapeHtml(title)}" data-i18n-placeholder="chat.plannerCardTitlePlaceholder" placeholder="${escapeHtml(t('chat', 'plannerCardTitlePlaceholder'))}" />
        <div class="todo-date-chips planner-card-date-chips" id="plannerCardDateChips-${cardId}">
          <button type="button" class="todo-date-chip" data-chip="today">${escapeHtml(t('chat', 'todoDateToday'))}</button>
          <button type="button" class="todo-date-chip" data-chip="tomorrow">${escapeHtml(t('chat', 'todoDateTomorrow'))}</button>
          <button type="button" id="plannerCardPickChip-${cardId}" class="todo-date-chip" data-chip="pick">${escapeHtml(t('chat', 'todoPickDate'))}</button>
          <span class="todo-date-tag" id="plannerCardDateTag-${cardId}" style="display:none;">
            <span id="plannerCardDateTagText-${cardId}"></span>
            <button type="button" class="todo-date-tag-clear" id="plannerCardDateTagClear-${cardId}" aria-label="${escapeHtml(t('chat', 'todoClearDate'))}">
              <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M18 6L6 18"/><path d="M6 6l12 12"/></svg>
            </button>
          </span>
          <div class="todo-calendar-popover" id="plannerCardCalendar-${cardId}" style="display:none;" role="dialog" aria-label="${escapeHtml(t('chat', 'todoPickDate'))}">
            <div class="todo-cal-header">
              <button type="button" class="todo-cal-nav" id="plannerCardCalPrev-${cardId}" aria-label="${escapeHtml(t('chat', 'todoCalPrevMonth'))}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg></button>
              <span class="todo-cal-month-year" id="plannerCardCalMonthYear-${cardId}"></span>
              <button type="button" class="todo-cal-nav" id="plannerCardCalNext-${cardId}" aria-label="${escapeHtml(t('chat', 'todoCalNextMonth'))}"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 18 15 12 9 6"/></svg></button>
            </div>
            <div class="todo-cal-weekdays" id="plannerCardCalWeekdays-${cardId}"></div>
            <div class="todo-cal-grid" id="plannerCardCalGrid-${cardId}"></div>
          </div>
        </div>
        <div class="planner-card-actions">
          <button type="button" class="planner-card-cancel-btn" id="plannerCardCancel-${cardId}">${escapeHtml(t('chat', 'plannerCardCancel'))}</button>
          <button type="button" class="planner-card-add-btn" id="plannerCardAdd-${cardId}">${escapeHtml(t('chat', 'plannerCardAdd'))}</button>
        </div>
        <div class="planner-card-error" id="plannerCardError-${cardId}" style="display:none;"></div>
      </div>`;
    }

    function renderPlannerTaskCard(bubble, textArea, msgIndex, title, due, status) {
      const cardId = 'c' + (++_plannerCardSeq);
      textArea.insertAdjacentHTML('beforeend', _plannerCardHtml(cardId, title, due, status));
      if (status === 'pending') _initPlannerCard(cardId, msgIndex, title, due);
    }

    function renderPlannerUpgradeCard(bubble, textArea) {
      textArea.insertAdjacentHTML('beforeend', `<div class="planner-upgrade-row"><button type="button" class="planner-upgrade-btn" onclick="window.location.href='/pricing.html'">${escapeHtml(t('chat', 'plannerUpgradeBtn'))}</button></div>`);
    }

    function _initPlannerCard(cardId, msgIndex, initialTitle, initialDue) {
      const state = _plannerCardState[cardId] = {
        msgIndex,
        dateChip: initialDue === _todoTodayStr() ? 'today' : initialDue === _todoTomorrowStr() ? 'tomorrow' : initialDue ? 'pick' : null,
        dateValue: initialDue || null,
        calViewYear: null, calViewMonth: null,
      };
      const root = document.getElementById('plannerCard-' + cardId);
      if (!root) return;
      root.querySelectorAll('.todo-date-chip').forEach(chip => {
        chip.onclick = () => {
          const kind = chip.dataset.chip;
          if (kind === 'pick') {
            if (_isPlannerCalOpen(cardId)) _closePlannerCardCalendar(cardId); else _openPlannerCardCalendar(cardId);
            return;
          }
          _closePlannerCardCalendar(cardId);
          const value = kind === 'today' ? _todoTodayStr() : _todoTomorrowStr();
          if (state.dateChip === kind) { state.dateChip = null; state.dateValue = null; }
          else { state.dateChip = kind; state.dateValue = value; }
          _renderPlannerCardDateChips(cardId);
        };
      });
      document.getElementById('plannerCardCalPrev-' + cardId).onclick = () => _plannerCardCalGotoMonth(cardId, -1);
      document.getElementById('plannerCardCalNext-' + cardId).onclick = () => _plannerCardCalGotoMonth(cardId, 1);
      document.getElementById('plannerCardDateTagClear-' + cardId).onclick = () => {
        state.dateChip = null; state.dateValue = null;
        _closePlannerCardCalendar(cardId);
        _renderPlannerCardDateChips(cardId);
      };
      document.getElementById('plannerCardAdd-' + cardId).onclick = () => _submitPlannerCard(cardId);
      document.getElementById('plannerCardCancel-' + cardId).onclick = () => _cancelPlannerCard(cardId);
      _renderPlannerCardDateChips(cardId);
    }

    function _renderPlannerCardDateChips(cardId) {
      const state = _plannerCardState[cardId];
      const root = document.getElementById('plannerCard-' + cardId);
      if (!state || !root) return;
      root.querySelectorAll('.todo-date-chip').forEach(chip => {
        chip.classList.toggle('active', chip.dataset.chip === state.dateChip);
      });
      const tag = document.getElementById('plannerCardDateTag-' + cardId);
      const tagText = document.getElementById('plannerCardDateTagText-' + cardId);
      if (!tag || !tagText) return;
      if (state.dateChip !== 'pick' || !state.dateValue) { tag.style.display = 'none'; return; }
      tagText.textContent = formatTodoDueDate(state.dateValue);
      tag.style.display = '';
    }

    function _isPlannerCalOpen(cardId) {
      const el = document.getElementById('plannerCardCalendar-' + cardId);
      return !!el && el.style.display !== 'none';
    }

    function _openPlannerCardCalendar(cardId) {
      const state = _plannerCardState[cardId];
      const popover = document.getElementById('plannerCardCalendar-' + cardId);
      const pickChip = document.getElementById('plannerCardPickChip-' + cardId);
      if (!state || !popover || !pickChip) return;
      const hasSel = state.dateChip === 'pick' && state.dateValue;
      const base = hasSel ? _todoParseDateStr(state.dateValue) : new Date();
      state.calViewYear = base.getFullYear();
      state.calViewMonth = base.getMonth();
      _renderPlannerCardCalendar(cardId);
      popover.style.display = '';
      _positionPlannerCardCalendar(cardId);
      state._outsideHandler = (e) => {
        if (!popover.contains(e.target) && !pickChip.contains(e.target)) _closePlannerCardCalendar(cardId);
      };
      state._keyHandler = (e) => {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _closePlannerCardCalendar(cardId); pickChip.focus(); }
      };
      document.addEventListener('mousedown', state._outsideHandler, true);
      document.addEventListener('keydown', state._keyHandler, true);
    }

    function _closePlannerCardCalendar(cardId) {
      const state = _plannerCardState[cardId];
      const popover = document.getElementById('plannerCardCalendar-' + cardId);
      if (popover) popover.style.display = 'none';
      if (state) {
        if (state._outsideHandler) { document.removeEventListener('mousedown', state._outsideHandler, true); state._outsideHandler = null; }
        if (state._keyHandler) { document.removeEventListener('keydown', state._keyHandler, true); state._keyHandler = null; }
      }
    }

    // Anchored relative to this card's own .todo-date-chips (position:relative, same CSS rule the
    // Planner modal's calendar relies on) using viewport coordinates for the up/down flip -- unlike
    // the modal, a chat bubble has no overflow:hidden ancestor clipping it, so the real screen edge
    // is the only boundary that matters here.
    function _positionPlannerCardCalendar(cardId) {
      const popover = document.getElementById('plannerCardCalendar-' + cardId);
      const chip = document.getElementById('plannerCardPickChip-' + cardId);
      const container = chip ? chip.closest('.todo-date-chips') : null;
      if (!popover || !chip || !container) return;
      const popoverWidth = popover.offsetWidth || 224;
      const popoverHeight = popover.offsetHeight || 250;
      let left = chip.offsetLeft;
      const maxLeft = container.clientWidth - popoverWidth - 4;
      left = Math.max(4, Math.min(left, maxLeft));
      popover.style.left = left + 'px';
      const chipRect = chip.getBoundingClientRect();
      const spaceBelow = window.innerHeight - chipRect.bottom;
      if (spaceBelow < popoverHeight + 12 && chipRect.top > popoverHeight + 12) {
        popover.style.bottom = (container.clientHeight - chip.offsetTop) + 6 + 'px';
        popover.style.top = 'auto';
      } else {
        popover.style.top = (chip.offsetTop + chip.offsetHeight + 6) + 'px';
        popover.style.bottom = 'auto';
      }
    }

    function _plannerCardCalGotoMonth(cardId, delta) {
      const state = _plannerCardState[cardId];
      if (!state) return;
      state.calViewMonth += delta;
      if (state.calViewMonth < 0) { state.calViewMonth = 11; state.calViewYear--; }
      else if (state.calViewMonth > 11) { state.calViewMonth = 0; state.calViewYear++; }
      _renderPlannerCardCalendar(cardId);
    }

    function _renderPlannerCardCalendar(cardId) {
      const state = _plannerCardState[cardId];
      const monthYearEl = document.getElementById('plannerCardCalMonthYear-' + cardId);
      const weekdaysEl = document.getElementById('plannerCardCalWeekdays-' + cardId);
      const gridEl = document.getElementById('plannerCardCalGrid-' + cardId);
      if (!state || !monthYearEl || !weekdaysEl || !gridEl) return;
      const locale = _todoCalLocale();
      const monthLabel = new Intl.DateTimeFormat(locale, { month: 'long', year: 'numeric' }).format(new Date(state.calViewYear, state.calViewMonth, 1));
      monthYearEl.textContent = localizeNum(monthLabel);
      weekdaysEl.innerHTML = _todoCalWeekdayLabels().map(l => `<span>${escapeHtml(l)}</span>`).join('');

      const todayStr = _todoTodayStr();
      const selectedStr = state.dateChip === 'pick' ? state.dateValue : null;
      const firstOfMonth = new Date(state.calViewYear, state.calViewMonth, 1);
      const firstWeekday = (firstOfMonth.getDay() + 6) % 7;
      const daysInMonth = new Date(state.calViewYear, state.calViewMonth + 1, 0).getDate();
      const daysInPrevMonth = new Date(state.calViewYear, state.calViewMonth, 0).getDate();

      const cells = [];
      for (let i = 0; i < firstWeekday; i++) {
        const dayNum = daysInPrevMonth - firstWeekday + 1 + i;
        cells.push({ dateStr: _todoLocalDateStr(new Date(state.calViewYear, state.calViewMonth - 1, dayNum)), dayNum, otherMonth: true });
      }
      for (let day = 1; day <= daysInMonth; day++) {
        cells.push({ dateStr: _todoLocalDateStr(new Date(state.calViewYear, state.calViewMonth, day)), dayNum: day, otherMonth: false });
      }
      let nextDay = 1;
      while (cells.length % 7 !== 0) {
        cells.push({ dateStr: _todoLocalDateStr(new Date(state.calViewYear, state.calViewMonth + 1, nextDay)), dayNum: nextDay, otherMonth: true });
        nextDay++;
      }

      gridEl.innerHTML = cells.map(c => {
        const classes = ['todo-cal-day'];
        if (c.otherMonth) classes.push('other-month');
        if (c.dateStr === todayStr) classes.push('is-today');
        if (c.dateStr === selectedStr) classes.push('selected');
        return `<button type="button" class="${classes.join(' ')}" data-date="${c.dateStr}">${localizeNum(c.dayNum)}</button>`;
      }).join('');
      gridEl.querySelectorAll('.todo-cal-day').forEach(btn => {
        btn.onclick = () => {
          state.dateChip = 'pick';
          state.dateValue = btn.dataset.date;
          _closePlannerCardCalendar(cardId);
          _renderPlannerCardDateChips(cardId);
        };
      });
    }

    async function _submitPlannerCard(cardId) {
      const state = _plannerCardState[cardId];
      const root = document.getElementById('plannerCard-' + cardId);
      if (!state || !root) return;
      const addBtn = document.getElementById('plannerCardAdd-' + cardId);
      const cancelBtn = document.getElementById('plannerCardCancel-' + cardId);
      if (addBtn.disabled) return; // guards a double-tap from posting the same task twice
      const titleInput = document.getElementById('plannerCardTitle-' + cardId);
      const title = (titleInput.value || '').trim();
      const errEl = document.getElementById('plannerCardError-' + cardId);
      if (!title) {
        errEl.textContent = t('chat', 'plannerCardTitleRequired');
        errEl.style.display = '';
        return;
      }
      addBtn.disabled = true;
      cancelBtn.disabled = true;
      errEl.style.display = 'none';
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) { window.location.href = '/login.html'; return; }
        const due_date = (state.dateChip && state.dateValue) ? state.dateValue : null;
        const res = await fetch(`${API_BASE}/todos`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ title, due_date })
        });
        const data = await res.json().catch(() => ({}));
        if (_isTodoPlanRequired(res.status, data)) { window.location.href = '/pricing.html'; return; }
        if (!res.ok) {
          errEl.textContent = typeof data.detail === 'string' ? data.detail : t('chat', 'plannerCardError');
          errEl.style.display = '';
          addBtn.disabled = false;
          cancelBtn.disabled = false;
          return;
        }
        _finalizePlannerCard(cardId, 'added');
      } catch (e) {
        errEl.textContent = t('chat', 'plannerCardError');
        errEl.style.display = '';
        addBtn.disabled = false;
        cancelBtn.disabled = false;
      }
    }

    function _cancelPlannerCard(cardId) {
      _finalizePlannerCard(cardId, 'cancelled');
    }

    function _finalizePlannerCard(cardId, status) {
      const state = _plannerCardState[cardId];
      _closePlannerCardCalendar(cardId);
      const root = document.getElementById('plannerCard-' + cardId);
      if (root) root.outerHTML = _plannerCardHtml(cardId, '', '', status);
      if (state && typeof state.msgIndex === 'number' && currentConversation[state.msgIndex] && currentConversation[state.msgIndex].plannerCard) {
        currentConversation[state.msgIndex].plannerCard.status = status;
        persistConversationSilently();
      }
      delete _plannerCardState[cardId];
    }

    // ---------- Referral program (Settings > Account) ----------
    // One GET already returns the code, this account's own referred-status, and bonus balance
    // together, so there's no separate /referral/my-code round trip needed here.
    async function renderReferralSection() {
      const container = document.getElementById('referralContainer');
      if (!container) return;
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      try {
        const res = await fetch(`${API_BASE}/referral/status?user_id=${encodeURIComponent(session.user.id)}`, {
          headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        const data = await res.json();
        if (document.getElementById('referralContainer') !== container) return; // settings tab changed mid-fetch
        if (data.error) throw new Error(data.error);

        // data.code is a short, stored, human-readable code (see server.py's
        // _referral_code_for_user) -- code only, no shareable link anymore (deliberately
        // removed; see login.html's own comment on the now-dormant ?ref= auto-fill for why that
        // wasn't also ripped out).
        container.innerHTML = `
          <div class="account-row">
            <div>
              <div class="account-row-label" data-i18n="chat.referralCode">Your referral code</div>
              <div class="account-row-sub" data-i18n="chat.referralCodeDesc">Both of you get 50,000 bonus tokens once they subscribe to Pro or Max</div>
            </div>
            <div style="display:flex;align-items:center;gap:10px;">
              <span class="account-pill-value" style="font-family:'Courier New',monospace;font-weight:700;letter-spacing:2px;font-size:15px;">${escapeHtml(data.code)}</span>
              <button class="account-pill-btn" onclick="copyReferralValue(this, '${data.code}')" data-i18n="chat.copyCode">Copy code</button>
            </div>
          </div>
          <div class="account-row">
            <div class="account-row-label" data-i18n="chat.referralsCompleted">Successful referrals</div>
            <span class="account-pill-value">${data.referrals_completed}${data.referrals_pending ? ` (+${data.referrals_pending} pending)` : ''}</span>
          </div>
          ${data.was_referred ? `
          <div class="account-row">
            <div class="account-row-label" data-i18n="chat.youWereReferred">You were referred</div>
            <span class="account-pill-value">${data.referred_status === 'completed' ? '✓ Reward granted' : 'Pending your first subscription'}</span>
          </div>
          ` : ''}
        `;
      } catch (e) {
        container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">Couldn't load referral info.</div>`;
      }
    }

    function copyReferralValue(btn, value) {
      navigator.clipboard.writeText(value).then(() => {
        const original = btn.textContent;
        btn.textContent = 'Copied!';
        setTimeout(() => { btn.textContent = original; }, 1500);
      });
    }

    async function renderActiveSessions() {
      const container = document.getElementById('activeSessionsContainer');
      if (!container) return;
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      try {
        const res = await fetch(`${API_BASE}/session/list`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ user_id: session.user.id, device_id: getDeviceId() })
        });
        const data = await res.json();
        const sessions = data.sessions || [];
        if (document.getElementById('activeSessionsContainer') !== container) return; // settings tab changed mid-fetch

        if (sessions.length === 0) {
          container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">No active sessions found.</div>`;
          return;
        }

        container.innerHTML = `
          <div class="sessions-table">
            <div class="sessions-row sessions-head">
              <div>Device</div><div>Location</div><div>Created</div><div>Updated</div><div></div>
            </div>
            ${sessions.map(s => `
              <div class="sessions-row">
                <div class="sessions-device-cell">
                  <span class="sessions-device-name" title="${escapeHtml(s.device_label)}">${escapeHtml(s.device_label)}</span>
                  ${s.is_current ? `<span class="sessions-current-badge">Current</span>` : ''}
                </div>
                <div class="sessions-cell muted sessions-meta" data-label="Location" title="${escapeHtml(s.location)}">${escapeHtml(s.location)}</div>
                <div class="sessions-cell muted sessions-meta" data-label="Created">${formatSessionTime(s.created_at)}</div>
                <div class="sessions-cell muted sessions-meta" data-label="Updated">${formatSessionTime(s.last_active_at)}</div>
                <div>
                  ${s.is_current ? '' : `<button class="sessions-logout-btn" onclick="logoutSession('${s.device_id}', this)">Log out</button>`}
                </div>
              </div>
            `).join('')}
          </div>
          <div class="sessions-attribution"><a href="https://db-ip.com" target="_blank" rel="noopener">IP Geolocation by DB-IP</a></div>
        `;
      } catch (e) {
        container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">Couldn't load sessions.</div>`;
      }
    }

    async function logoutSession(targetDeviceId, btn) {
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      if (btn) { btn.disabled = true; btn.textContent = '…'; }
      try {
        const res = await fetch(`${API_BASE}/session/logout`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify({ user_id: session.user.id, target_device_id: targetDeviceId })
        });
        if (!res.ok) throw new Error('logout failed');
      } catch (e) {
        alert("Couldn't log out that session. Please try again.");
      }
      renderActiveSessions();
    }

    // ---------- Shared links list (Settings > Account) ----------
    // Reads the exact same GET /shares the Share dialog itself checks before deciding whether a
    // chat is already public -- this list and that dialog are kept in sync by always asking the
    // server fresh, not by sharing a client-side cache between them.
    async function renderSharedLinks() {
      const container = document.getElementById('sharedLinksContainer');
      if (!container) return;
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      try {
        const res = await fetch(`${API_BASE}/shares`, { headers: { 'Authorization': `Bearer ${session.access_token}` } });
        if (document.getElementById('sharedLinksContainer') !== container) return; // settings tab changed mid-fetch
        if (!res.ok) {
          // A failed load (a 429 above all) used to fall through to "No shared chats yet" --
          // true-looking but wrong, since it never actually confirmed that. Same friendly,
          // never-scary wording the Share popover itself already uses for this.
          container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">${escapeHtml(shareDialogErrorText(res.status))}</div>`;
          return;
        }
        const data = await res.json().catch(() => ({}));
        const shares = data.shares || [];

        if (shares.length === 0) {
          container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">No shared chats yet</div>`;
          return;
        }

        container.innerHTML = `
          <div class="sessions-table shared-links-table">
            <div class="sessions-row sessions-head">
              <div>Title</div><div>Mode</div><div>Updated</div><div>Views</div><div></div>
            </div>
            ${shares.map(s => `
              <div class="sessions-row">
                <div class="sessions-device-cell">
                  <a class="sessions-device-name" href="${escapeHtml(shareFullUrl(`/share/${s.id}`))}" target="_blank" rel="noopener" title="${escapeHtml(s.title || 'Untitled chat')}" style="color:inherit;text-decoration:none;">${escapeHtml(s.title || 'Untitled chat')}</a>
                </div>
                <div class="sessions-cell muted sessions-meta" data-label="Mode">${s.visibility === 'people' ? `${localizeNum(s.invite_count || 0)} people` : 'Public'}</div>
                <div class="sessions-cell muted sessions-meta" data-label="Updated">${formatSessionTime(s.updated_at)}</div>
                <div class="sessions-cell muted sessions-meta" data-label="Views">${s.view_count || 0}</div>
                <div style="display:flex;gap:6px;">
                  <button class="sessions-logout-btn" onclick="copySharedLinkFromSettings('${s.id}', this)">Copy</button>
                  <button class="sessions-logout-btn" onclick="unshareFromSettings('${s.id}', this)">Unshare</button>
                </div>
              </div>
            `).join('')}
          </div>
        `;
      } catch (e) {
        container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">Couldn't load shared links.</div>`;
      }
    }

    function copySharedLinkFromSettings(shareId, btn) {
      navigator.clipboard.writeText(shareFullUrl(`/share/${shareId}`)).then(() => {
        if (!btn) return;
        const old = btn.textContent;
        btn.textContent = 'Copied';
        setTimeout(() => { btn.textContent = old; }, 1500);
      });
    }

    async function unshareFromSettings(shareId, btn) {
      const ok = await showConfirmModal('Unshare this chat? The link will stop working immediately.', { confirmLabel: 'Unshare', danger: true });
      if (!ok) return;
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      if (btn) { btn.disabled = true; }
      try {
        const res = await fetch(`${API_BASE}/shares/${shareId}`, {
          method: 'DELETE',
          headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        if (!res.ok && res.status !== 404) throw new Error('unshare failed');
      } catch (e) {
        alert("Couldn't unshare this chat. Please try again.");
      }
      renderSharedLinks();
    }

    // ---------- Usage tab (Settings > Usage) ----------

    function formatUsageDuration(totalSeconds) {
      const d = Math.floor(totalSeconds / 86400);
      const h = Math.floor((totalSeconds % 86400) / 3600);
      const m = Math.floor((totalSeconds % 3600) / 60);
      if (d <= 0 && h <= 0 && m <= 0) return t('chat', 'usageLessThanMinute');
      const dUnit = t('chat', 'usageDayUnit');
      const hUnit = t('chat', 'usageHrUnit');
      const mUnit = t('chat', 'usageMinUnit');
      if (d > 0) return `${localizeNum(d)} ${dUnit} ${localizeNum(h)} ${hUnit}`;
      if (h <= 0) return `${localizeNum(m)} ${mUnit}`;
      if (m <= 0) return `${localizeNum(h)} ${hUnit}`;
      return `${localizeNum(h)} ${hUnit} ${localizeNum(m)} ${mUnit}`;
    }

    const USAGE_RESET_WEEKDAY_SHORT = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

    // A "Resets ..." sub-line: once the reset is a full day or more away, an absolute weekday+time
    // reads better than a countdown ("4 d 0 hr" looks like almost no time left); under that, the
    // existing hours/minutes countdown. The absolute time comes from Date's local getters, so it
    // already reflects the viewer's own timezone.
    function formatResetText(totalSeconds) {
      if (totalSeconds >= 86400) {
        const target = new Date(Date.now() + totalSeconds * 1000);
        let hour = target.getHours();
        const ampm = hour >= 12 ? 'PM' : 'AM';
        hour = hour % 12 || 12;
        const minute = String(target.getMinutes()).padStart(2, '0');
        const datetime = `${USAGE_RESET_WEEKDAY_SHORT[target.getDay()]} ${localizeNum(hour)}:${localizeNum(minute)} ${ampm}`;
        return t('chat', 'usageResetsAt').replace('{datetime}', datetime);
      }
      return t('chat', 'usageResetsIn').replace('{duration}', formatUsageDuration(totalSeconds));
    }

    // Claude's own reference shifts the bar's color by how close it is to the limit rather than
    // always using one accent color -- blue reads as "normal", amber as "getting close", red as
    // "at/near the limit". Unlimited plans are handled entirely separately by the caller (green,
    // full bar) since "0% of an uncapped plan" isn't really the same kind of state as "0% used
    // of a real limit" -- conflating them under this function would make a brand-new low-usage
    // student's bar look identical in color to an unlimited plan's, which is misleading.
    function usageBarColor(percent) {
      if (percent >= 90) return '#ef4444';
      if (percent >= 75) return '#f59e0b';
      return '#4f8ef7';
    }

    // Same three tiers as usageBarColor (kept as two separate functions since the color also
    // colors the plain-text percent label next to the bar, where a gradient can't apply) -- a
    // lighter tint of the tier's own hue fading into its solid color, left to right, per the
    // reference panel's bar treatment.
    function usageBarGradient(percent) {
      if (percent >= 90) return 'linear-gradient(90deg,#f8b4ac,#ef4444)';
      if (percent >= 75) return 'linear-gradient(90deg,#fbd39a,#f59e0b)';
      return 'linear-gradient(90deg,#a9c9fb,#4f8ef7)';
    }

    async function renderUsageSection(isManualRefresh) {
      const container = document.getElementById('usageSummaryContainer');
      if (!container) return;
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;

      if (isManualRefresh) container.style.opacity = '0.6';

      try {
        const [res, referralRes] = await Promise.all([
          fetch(`${API_BASE}/usage/summary?user_id=${encodeURIComponent(session.user.id)}`, {
            headers: { 'Authorization': `Bearer ${session.access_token}` }
          }),
          fetch(`${API_BASE}/referral/status?user_id=${encodeURIComponent(session.user.id)}`, {
            headers: { 'Authorization': `Bearer ${session.access_token}` }
          })
        ]);
        const data = await res.json();
        const referralData = await referralRes.json().catch(() => null);
        if (document.getElementById('usageSummaryContainer') !== container) return; // tab changed mid-fetch

        const todayData = data.today;
        const w = data.weekly;

        // Bonus section is entirely omitted once the balance hits 0 -- not shown as "exhausted",
        // just gone -- so a student who never referred anyone, or fully spent what they earned,
        // sees a Usage tab identical to before this feature existed.
        const bonusBalance = referralData && !referralData.error ? (referralData.bonus_balance || 0) : 0;
        const bonusTotal = referralData ? (referralData.bonus_total_granted || 0) : 0;
        const bonusPercent = bonusTotal > 0 ? Math.max(0, Math.min(100, Math.round((bonusBalance / bonusTotal) * 100))) : 0;
        const bonusSectionHtml = bonusBalance > 0 ? `
          <div class="usage-section">
            <div class="usage-section-head">
              <span class="usage-section-title">${t('chat', 'referralBonusHeading')}</span>
              <span class="usage-section-stat" style="color:#4ade80;">${t('chat', 'referralBonusActive')}</span>
            </div>
            <div class="usage-bar-track">
              <div class="usage-bar-fill" style="width:${bonusPercent}%;background:linear-gradient(90deg,#a9c9fb,#4f8ef7);"></div>
            </div>
            <div class="usage-section-sub">${t('chat', 'referralBonusSub')}</div>
          </div>
        ` : '';

        // Rounded to whole numbers for display only (standard round-half-up, via Math.round) --
        // the real percent_used from the server keeps its 1-decimal precision for whatever else
        // might need it; this panel just never shows a decimal.
        const todayPercent = Math.round(todayData.percent_used || 0);
        const weekPercent = Math.round(w.percent_used || 0);

        const todayColor = todayData.unlimited ? '#4ade80' : usageBarColor(todayPercent);
        const weekColor = w.unlimited ? '#4ade80' : usageBarColor(weekPercent);
        const todayGradient = todayData.unlimited ? 'linear-gradient(90deg,#86e6ae,#4ade80)' : usageBarGradient(todayPercent);
        const weekGradient = w.unlimited ? 'linear-gradient(90deg,#86e6ae,#4ade80)' : usageBarGradient(weekPercent);

        container.innerHTML = `
          ${bonusSectionHtml}
          <div class="usage-section">
            <div class="usage-section-head">
              <span class="usage-section-title">${t('chat', 'usageTodayHeading')}</span>
              <span class="usage-section-stat" style="color:${todayColor};">${todayData.unlimited ? t('chat', 'usageUnlimited') : t('chat', 'usagePercentUsed').replace('{n}', localizeNum(todayPercent))}</span>
            </div>
            <div class="usage-bar-track">
              <div class="usage-bar-fill" style="width:${todayData.unlimited ? 100 : todayPercent}%;background:${todayGradient};"></div>
            </div>
            <div class="usage-section-sub">
              ${todayData.unlimited ? t('chat', 'usageNoDailyLimit') : formatResetText(todayData.reset_in_seconds)}
            </div>
          </div>

          <div class="usage-section">
            <div class="usage-section-head">
              <span class="usage-section-title">${t('chat', 'usageWeeklyHeading')}</span>
              <span class="usage-section-stat" style="color:${weekColor};">${w.unlimited ? t('chat', 'usageUnlimited') : t('chat', 'usagePercentUsed').replace('{n}', localizeNum(weekPercent))}</span>
            </div>
            <div class="usage-bar-track">
              <div class="usage-bar-fill" style="width:${w.unlimited ? 100 : weekPercent}%;background:${weekGradient};"></div>
            </div>
            <div class="usage-section-sub">${formatResetText(w.reset_in_seconds)}</div>
          </div>
        `;

        const lastUpdatedEl = document.getElementById('usageLastUpdated');
        if (lastUpdatedEl) lastUpdatedEl.textContent = t('chat', 'usageLastUpdatedJustNow');
      } catch (e) {
        container.innerHTML = `<div style="font-size:13px;color:#555;padding:16px 0;">${t('chat', 'usageCouldntLoad')}</div>`;
      } finally {
        container.style.opacity = '1';
      }
    }

    // ---------------- Share mode (/share/<id>, read-only) ----------------
    // Reuses this exact file/stylesheet/renderer (addMessageRow, parseWithMath, KaTeX, etc. --
    // see the SHARE_MODE guards threaded through them above) instead of a second page, so a
    // shared chat always looks pixel-identical to the real one. Driven entirely from here: the
    // normal bootstrap below (client.auth.getSession().then(...)) hands off to initShareMode()
    // immediately once it knows whether the viewer is logged in, then returns -- none of that
    // function's other usual side effects (device-session tracking, chat sync, streak bump,
    // referral registration, usage-banner refresh, Planner prefetch) have anything to do with
    // just opening a link someone sent, so share mode never runs them.
    function formatShareUpdatedAt(iso) {
      if (!iso) return '';
      try {
        return new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
      } catch (e) {
        return '';
      }
    }

    // noindex/OG/Twitter tags are injected at runtime rather than sitting statically in <head>
    // because this one HTML file is also served, unchanged, at the real /chat.html -- a static
    // noindex tag there would get the real app deindexed too. Only ever called in share mode.
    function injectShareHeadTags() {
      const metas = [
        { name: 'robots', content: 'noindex,nofollow' },
        { property: 'og:title', content: 'Shared chat - NEET-AI' },
        { property: 'og:description', content: 'View a shared conversation from NEET-AI.' },
        { property: 'og:image', content: window.location.origin + '/assets/apple-touch-icon.png' },
        { property: 'og:type', content: 'website' },
        { name: 'twitter:card', content: 'summary' },
        { name: 'twitter:title', content: 'Shared chat - NEET-AI' },
        { name: 'twitter:description', content: 'View a shared conversation from NEET-AI.' },
        { name: 'twitter:image', content: window.location.origin + '/assets/apple-touch-icon.png' },
      ];
      metas.forEach(m => {
        const tag = document.createElement('meta');
        if (m.name) tag.setAttribute('name', m.name); else tag.setAttribute('property', m.property);
        tag.setAttribute('content', m.content);
        document.head.appendChild(tag);
      });
    }

    function showShareLoadingSkeleton() {
      document.getElementById('inputArea').style.display = 'none';
      document.getElementById('shareFooterBar').style.display = 'none';
      document.getElementById('shareUnavailable').style.display = 'none';
      document.getElementById('shareSignInPrompt').style.display = 'none';
      document.getElementById('shareNeedsAccess').style.display = 'none';
      document.getElementById('shareLoadingSkeleton').style.display = 'flex';
    }

    function showShareUnavailable() {
      document.getElementById('shareLoadingSkeleton').style.display = 'none';
      document.getElementById('shareFooterBar').style.display = 'none';
      document.getElementById('inputArea').style.display = 'none';
      document.getElementById('shareSignInPrompt').style.display = 'none';
      document.getElementById('shareNeedsAccess').style.display = 'none';
      document.getElementById('shareUnavailable').style.display = 'flex';
    }

    // Shown instead of showShareUnavailable() whenever the viewer is logged OUT and the fetch
    // failed -- see #shareSignInPrompt's own comment for why this can't (and shouldn't try to)
    // confirm whether this specific link is really a "people" share. ?redirect= is read by
    // login.html (see its own safeRedirectTarget) to land back on this exact share URL, not the
    // normal post-login chat.html, once signed in.
    function showShareSignInPrompt() {
      document.getElementById('shareLoadingSkeleton').style.display = 'none';
      document.getElementById('shareFooterBar').style.display = 'none';
      document.getElementById('inputArea').style.display = 'none';
      document.getElementById('shareUnavailable').style.display = 'none';
      document.getElementById('shareNeedsAccess').style.display = 'none';
      const btn = document.getElementById('shareSignInBtn');
      btn.onclick = () => { window.location.href = '/login.html?redirect=' + encodeURIComponent(window.location.pathname); };
      document.getElementById('shareSignInPrompt').style.display = 'flex';
    }

    // Shown when GET /public/shares/{id} returns 403 no_access: the viewer is signed in (unlike
    // #shareSignInPrompt, which is for logged-out viewers) but their verified email just isn't on
    // this people-share's invite list. "Switch account" signs out and sends them back through
    // login with the same ?redirect= so they land back on this exact share URL afterwards.
    function showShareNeedsAccess(email) {
      document.getElementById('shareLoadingSkeleton').style.display = 'none';
      document.getElementById('shareFooterBar').style.display = 'none';
      document.getElementById('inputArea').style.display = 'none';
      document.getElementById('shareUnavailable').style.display = 'none';
      document.getElementById('shareSignInPrompt').style.display = 'none';
      document.getElementById('shareNeedsAccessEmail').textContent = email || '';
      document.getElementById('shareNeedsAccessSwitchBtn').onclick = async () => {
        await client.auth.signOut();
        window.location.href = '/login.html?redirect=' + encodeURIComponent(window.location.pathname);
      };
      document.getElementById('shareNeedsAccessChatsBtn').onclick = () => { window.location.href = '/chat.html'; };
      document.getElementById('shareNeedsAccess').style.display = 'flex';
    }

    function updateShareHeaderTitle(title, updatedAtIso) {
      updateHeaderTitle(title);
      const sub = document.getElementById('shareHeaderSubtitle');
      const stamp = formatShareUpdatedAt(updatedAtIso);
      sub.textContent = stamp ? `Shared chat - last updated ${stamp}` : 'Shared chat';
      sub.style.display = 'block';
    }

    // One bar, one message, one button -- which of the three depends only on who's looking:
    // the owner, some other logged-in viewer, or a logged-out stranger. Exact copy per the spec.
    function renderShareFooterBar(data, session) {
      const bar = document.getElementById('shareFooterBar');
      const textEl = document.getElementById('shareFooterText');
      const btn = document.getElementById('shareFooterBtn');
      if (data.is_owner && data.chat_id) {
        textEl.textContent = 'This is the read-only copy that you shared of your chat.';
        btn.textContent = 'Open original chat';
        btn.onclick = () => { window.location.href = '/chat.html?open=' + encodeURIComponent(data.chat_id); };
      } else if (session) {
        textEl.textContent = data.visibility === 'people' ? 'This chat was shared with you.' : 'This is a shared chat.';
        btn.textContent = 'Go to your chats';
        btn.onclick = () => { window.location.href = '/chat.html'; };
      } else {
        textEl.textContent = 'This is a shared chat. Start your own with NEET-AI';
        btn.textContent = 'Start free';
        btn.onclick = () => { window.location.href = '/login.html'; };
      }
      // The static "Share chat" aria-label (chat.html) is only a fallback for the brief window
      // before this runs -- aria-label takes priority over visible text content for a screen
      // reader's accessible-name computation, so it must be cleared once real, more specific
      // text ("Open original chat", etc.) is set above, or that text would never be announced.
      btn.removeAttribute('aria-label');
      btn.removeAttribute('data-i18n-aria-label');
      bar.style.display = 'flex';
    }

    function renderSharedChat(data, session) {
      document.getElementById('shareLoadingSkeleton').style.display = 'none';
      chatWindow.innerHTML = '';
      const messages = Array.isArray(data.messages) ? data.messages : [];
      currentConversation = messages;
      oldestRenderedIndex = 0;
      renderMessageRange(messages, 0, messages.length, null);
      scrollBottom();

      const title = displayableTitle(data.title);
      document.title = title + ' - NEET-AI';
      updateShareHeaderTitle(title, data.updated_at);
      renderShareFooterBar(data, session);
    }

    // A student who signed up by email with no profile fields ever set (no user_metadata at
    // all, or an empty one) used to crash this page: `user.user_metadata.full_name` assumed
    // user_metadata itself always exists, which Supabase does not guarantee -- confirmed on a
    // real staging account created this way ("Cannot read properties of undefined (reading
    // 'full_name')"). Falls back to the part of the email before the @ (a more presentable
    // "name" than the raw address) when there's no full_name, then the phone number, then the
    // word "Student" -- same fallback order both call sites below already used, just safe, with
    // the email branch a little more presentable.
    function safeDisplayName(user) {
      if (!user) return 'Student';
      const fullName = user.user_metadata && user.user_metadata.full_name;
      if (fullName) return fullName;
      if (user.email) return user.email.split('@')[0] || user.email;
      return user.phone || 'Student';
    }

    async function initShareMode(session) {
      document.body.classList.add('share-mode');
      if (session) {
        const user = session.user;
        if (window.__sentrySetUser) window.__sentrySetUser(user.id);
        const name = safeDisplayName(user);
        document.querySelector('.profile-name').textContent = name;
        document.querySelector('.profile-avatar').textContent = name[0].toUpperCase();
        document.querySelector('.profile-plan').textContent = 'Free';
        const emailEl = document.getElementById('profileMenuEmail');
        if (emailEl && user.email) { emailEl.textContent = user.email; emailEl.style.display = 'block'; }
        document.getElementById('loginNudge').style.display = 'none';
        document.getElementById('guestMenu').style.display = 'none';
        document.getElementById('guestAvatarBtn').style.display = 'none';
        document.getElementById('profileSection').style.display = 'flex';
        // Same sidebar a normal login shows (their own chats) -- just without this mode's own
        // chat ever being clicked into it, so nothing here is ever marked .active.
        try {
          const { data: chats } = await withSingleRetryOnNetworkError(() => client.from('chats').select('*').eq('user_id', user.id).order('sort_order', { ascending: true }));
          (chats || []).forEach(chat => {
            const item = createHistoryItem(chat.id, chat.title, () => loadConversationFromSupabase(chat), chat.is_pinned);
            document.getElementById(chat.is_pinned ? 'pinnedList' : 'historyList').appendChild(item);
            conversations.push({ id: chat.id, title: chat.title, messages: chat.messages, supabaseId: chat.id, sortOrder: chat.sort_order, isPinned: !!chat.is_pinned, updatedAt: chat.updated_at });
          });
          refreshPinnedSectionVisibility();
          makeHistoryListSortable(document.getElementById('pinnedList'), document.getElementById('historyList'));
        } catch (e) { /* sidebar is a nice-to-have here -- a failed fetch just leaves it empty */ }
      } else {
        document.getElementById('loginNudge').style.display = 'none';
        document.getElementById('guestMenu').style.display = 'none';
        document.getElementById('guestAvatarBtn').style.display = 'none';
        document.getElementById('profileSection').style.display = 'none';
        document.body.classList.add('share-mode-guest');
        // Simpler logged-out header: just the wordmark + one blue CTA -- no Planner/countdown/
        // Upgrade, none of which mean anything to a stranger who followed a link and has no
        // account yet.
        document.getElementById('todoBtn').style.display = 'none';
        document.getElementById('countdownWrapper').style.display = 'none';
        const upgradeBtn = document.getElementById('headerUpgradeBtn');
        upgradeBtn.textContent = 'Try NEET-AI';
        upgradeBtn.removeAttribute('data-i18n');
        upgradeBtn.style.display = '';
        upgradeBtn.onclick = () => { window.location.href = '/login.html'; };
      }

      injectShareHeadTags();
      const welcomeEl = document.getElementById('welcome');
      if (welcomeEl) welcomeEl.remove();
      showShareLoadingSkeleton();

      try {
        const headers = {};
        if (session) headers['Authorization'] = 'Bearer ' + session.access_token;
        const res = await fetch(`${API_BASE}/public/shares/${encodeURIComponent(SHARE_ID)}`, { headers });
        if (!res.ok) {
          // Logged out and this is a people-share: the server says so with 401 login_required,
          // so the sign-in prompt is shown -- same prompt a logged-out stranger on an unknown/
          // revoked link (plain 404) also gets, since there's nothing more useful to tell them.
          // Logged in but not on the invite list: the server says so with 403 no_access, so we
          // can name the signed-in email and offer switching account. Anything else (unknown or
          // revoked id): the plain unavailable state, no hints either.
          if (!session) { showShareSignInPrompt(); return; }
          if (res.status === 403) {
            const data = await res.json().catch(() => ({}));
            if (data.detail === 'no_access') { showShareNeedsAccess(session.user.email); return; }
          }
          showShareUnavailable();
          return;
        }
        const data = await res.json();
        renderSharedChat(data, session);
      } catch (e) {
        if (!session) { showShareSignInPrompt(); } else { showShareUnavailable(); }
      }
    }

    client.auth.getSession().then(async ({ data: { session } }) => {
      isLoggedIn = !!session;
      if (SHARE_MODE) { await initShareMode(session); return; }
      if (session) {
        const user = session.user;
        if (window.__sentrySetUser) window.__sentrySetUser(user.id);
        initDeviceSessionTracking(user.id);
        startChatSync(user.id);
        syncSettingsFromServer(session);
        scheduleShareListPrefetch();
        const name = safeDisplayName(user);
        const initial = name[0].toUpperCase();
        document.querySelector('.profile-name').textContent = name;
        // Phone-only accounts (OTP login, no email on file) have no user.email at all -- leave
        // the line hidden rather than showing "undefined" or an empty row.
        const emailEl = document.getElementById('profileMenuEmail');
        if (emailEl && user.email) {
          emailEl.textContent = user.email;
          emailEl.style.display = 'block';
        }
        mergeGuestUsage(user.id, session.access_token).then(refreshUsageBanner).then(() => {
          // Pro/Max only, and only once userPlan is actually known -- never fired for Free.
          if (isPro()) prefetchTodos();
        });
        registerPendingReferral(session.access_token);
        updateStreak().then(() => {
  client.from('user_streaks').select('current_streak').eq('user_id', user.id).single().then(({ data }) => {
    if (data && data.current_streak > 0) {
      const streakEl = document.querySelector('.profile-plan');
      if (streakEl) streakEl.textContent = t('chat','streakDays').replace('{n}', localizeNum(data.current_streak));
    }
  });
});
       document.querySelector('.profile-plan').textContent = 'Free';
        document.querySelector('.profile-avatar').textContent = initial;
        document.getElementById('loginNudge').style.display = 'none';
        document.getElementById('guestMenu').style.display = 'none';
        document.getElementById('guestAvatarBtn').style.display = 'none';
        document.getElementById('profileSection').style.display = 'flex';

        const { data: chats } = await withSingleRetryOnNetworkError(() => client.from('chats').select('*').eq('user_id', user.id).order('sort_order', { ascending: true }));
        if (chats && chats.length > 0) {
          chats.forEach(chat => {
            const item = createHistoryItem(chat.id, chat.title, () => loadConversationFromSupabase(chat), chat.is_pinned);
            document.getElementById(chat.is_pinned ? 'pinnedList' : 'historyList').appendChild(item);
            conversations.push({ id: chat.id, title: chat.title, messages: chat.messages, supabaseId: chat.id, sortOrder: chat.sort_order, isPinned: !!chat.is_pinned, updatedAt: chat.updated_at });
          });
          refreshPinnedSectionVisibility();
          makeHistoryListSortable(document.getElementById('pinnedList'), document.getElementById('historyList'));

          // Cross-page handoff from the standalone pages' shared sidebar.js (Question Bank, Saved
          // Questions, Diagram Library, Mock Tests, Scoreboard) -- their own Pinned/Recent items
          // link here as chat.html?open=<id> rather than rendering the conversation inline, since
          // those pages have no chat window of their own. Loads it the same way clicking that
          // same chat in the sidebar already does.
          const openId = new URLSearchParams(window.location.search).get('open');
          if (openId) {
            const target = chats.find(c => String(c.id) === openId);
            if (target) {
              loadConversationFromSupabase(target);
              // This handoff calls loadConversationFromSupabase directly instead of going through
              // a real click on the sidebar item, so the .active highlight createHistoryItem's own
              // click listener normally applies never runs -- set it here too, same as that
              // listener does, so the opened chat shows as selected just like any other.
              document.querySelectorAll('.history-item').forEach(i => i.classList.remove('active'));
              const openedItem = document.getElementById('conv-' + openId);
              if (openedItem) openedItem.classList.add('active');
            }
          }
        } else {
          refreshPinnedSectionVisibility();
        }
      } else {
        document.getElementById('loginNudge').style.display = 'flex';
        document.getElementById('guestMenu').style.display = 'flex';
        document.getElementById('guestAvatarBtn').style.display = 'flex';
        document.getElementById('profileSection').style.display = 'none';
        // Guest header: the Free-plan "Upgrade" button has nowhere useful to send a guest (they'd
        // hit pricing.html's checkout with no account), so it becomes the same "Log in" action as
        // the sidebar's nudge-login-btn/guestAvatarBtn instead -- same destination, same copy.
        const headerUpgradeBtn = document.getElementById('headerUpgradeBtn');
        if (headerUpgradeBtn) {
          headerUpgradeBtn.textContent = t('chat', 'login');
          headerUpgradeBtn.setAttribute('data-i18n', 'chat.login');
          headerUpgradeBtn.onclick = () => { window.location.href = '/login.html'; };
        }
        refreshPinnedSectionVisibility();
      }
      // Re-render now that we actually know whether there's a real display name -- the
      // synchronous render at page load ran before this session check resolved, so it could
      // only ever have picked from generic/countdown variants.
      renderWelcomeGreeting();

      // Cross-page handoff from pyqbank.html's "Ask AI" selection chip -- see pyqbank.html's
      // sendPyqSelectionAsDoubt for the writing side. sessionStorage rather than localStorage:
      // this is a one-shot "did the student just arrive here from that chip" signal, not
      // something that should persist or replay on a future visit -- read and removed immediately
      // so a page refresh doesn't resurface it. Unlike the old pendingChatMessage handoff this
      // does NOT auto-send: it only seeds a dismissible quote card and focuses the input, so the
      // student still types and sends their own doubt (same path as the AI-message selection
      // toolbar's quotedContexts), which also means a logged-out student hitting their guest
      // budget still sees the normal 402 login prompt without this card having been lost.
      try {
        const raw = sessionStorage.getItem('askDoubt');
        if (raw) {
          sessionStorage.removeItem('askDoubt');
          const doubt = JSON.parse(raw);
          if (doubt && doubt.selected && (Date.now() - (doubt.ts || 0)) < 10 * 60 * 1000) {
            // #quotedContextPreview lives inside #inputArea, not the #welcome screen shown on a
            // fresh chat.html load -- without this swap the card rendered into a display:none
            // ancestor and input.focus() targeted a hidden textarea, so nothing visible happened.
            // Same welcome-to-inputArea transition sendMessage() itself does on a first send.
            const welcome = document.getElementById('welcome');
            if (welcome) welcome.remove();
            inputArea.style.display = 'block';
            quotedContexts.push({
              id: ++quotedContextIdCounter,
              text: String(doubt.selected).slice(0, 600),
              mode: 'pyq_doubt',
              stem: doubt.stem ? String(doubt.stem).slice(0, 400) : '',
              correct: doubt.correct || ''
            });
            renderQuotedContextPreview();
            input.focus();
          }
        }
      } catch (e) {
        console.error('askDoubt handoff failed', e);
      }
    });

    const CHAR_LIMIT = 1000;
    // Stays hidden for the overwhelming majority of real typing (median real doubt is ~15 chars,
    // longest ever logged is 273) -- only becomes relevant once someone is genuinely closing in
    // on the cap, same "quiet until it matters" approach as the 80%-of-daily-cap usage banner.
    function updateCharCounter(el) {
      const counter = document.getElementById('charCounter');
      const len = el.value.length;
      if (len < 900) {
        counter.style.display = 'none';
        return;
      }
      counter.style.display = 'block';
      counter.textContent = `${len}/${CHAR_LIMIT}`;
      counter.style.color = len >= CHAR_LIMIT ? '#ef4444' : (len >= 950 ? '#f59e0b' : '#666');
    }

    input.addEventListener('input', function() {
      autoResizeComposer(this);
      updateSlashMenuForInput(this);
      updateCharCounter(this);
    });

    // Optional chaining here (not needed before embed mode existed) -- in embed mode #welcome is
    // removed synchronously as soon as the page's own script starts running (see isEmbedMode
    // above), so #welcomeInput/#welcomeSend no longer exist by the time this top-level wiring
    // runs.
    document.getElementById('welcomeInput')?.addEventListener('keydown', function(e) {
      if (handleSlashMenuKeydown(e, this)) return;
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); input.value = this.value; sendMessage(); }
    });
    document.getElementById('welcomeInput')?.addEventListener('input', function() {
      autoResizeComposer(this);
      updateSlashMenuForInput(this);
    });
    document.getElementById('welcomeInput')?.addEventListener('paste', handleWelcomePaste);

    document.getElementById('welcomeSend')?.addEventListener('click', function() {
      input.value = document.getElementById('welcomeInput').value;
      sendMessage();
    });

    sendBtn.addEventListener('click', function() {
      if (isStreaming) {
        if (streamController) { streamController.abort(); streamController = null; }
        isStreaming = false;
        tryApplyPendingOpenChatAction();
        setSendButtonStreaming(false);
        document.querySelectorAll('.typing-row').forEach(r => { clearInterval(r._thinkingInterval); r.remove(); });
        // A retry's loader (.inline-regen-spinner, appended inside the existing bubble -- see
        // streamAIResponse's retryTarget branch) used to be left on screen here: this handler only
        // ever cleared a fresh send's .typing-row, relying on the abort eventually rejecting the
        // fetch and streamAIResponse's own catch block (which calls removeTypingRow, covering both
        // cases) to clean it up asynchronously. Clearing it here too makes Stop end the loader
        // immediately and synchronously, not just once that rejection round-trips.
        document.querySelectorAll('.inline-regen-spinner').forEach(s => s.remove());
        document.querySelectorAll('.message-bubble.regenerating').forEach(b => b.classList.remove('regenerating'));
      } else {
        sendMessage();
      }
    });
  
function openSettings() {
      const existing = document.getElementById('settingsModal');
      if (existing) existing.remove();

      const modal = document.createElement('div');
      modal.id = 'settingsModal';
      modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.7);z-index:1000;display:flex;align-items:center;justify-content:center;';

      modal.innerHTML = `
        <div class="settings-modal-panel">

          <!-- Close button -->
          <button class="settings-modal-close" onclick="closeSettingsModal()" aria-label="${t('chat', 'settingsModalClose')}" data-i18n-aria-label="chat.settingsModalClose" title="${t('chat', 'settingsModalClose')}" data-i18n-title="chat.settingsModalClose" style="position:absolute;top:16px;right:16px;width:36px;height:36px;display:flex;align-items:center;justify-content:center;background:transparent;border:none;color:#666;cursor:pointer;font-size:20px;z-index:10;">✕</button>

          <!-- Left sidebar: desktop only now (mobile uses .settings-mobile-list/.settings-mobile-back-header below instead) -->
          <div class="settings-sidebar">
            <div class="settings-sidebar-title" data-i18n="chat.settingsTitle">Settings</div>
           <div class="settings-nav-item active" data-section="general" onclick="showSettingsSection('general', this)" style="padding:9px 14px;border-radius:8px;cursor:pointer;font-size:13px;color:#ececec;background:#2a2a2a;display:flex;align-items:center;gap:10px;">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
              <span data-i18n="chat.settingsGeneral">General</span>
            </div>
            ${isLoggedIn ? `
            <div class="settings-nav-item" data-section="account" onclick="showSettingsSection('account', this)" style="padding:9px 14px;border-radius:8px;cursor:pointer;font-size:13px;color:#666;display:flex;align-items:center;gap:10px;">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
              <span data-i18n="chat.settingsAccount">Account</span>
            </div>
            <div class="settings-nav-item" data-section="plan" onclick="showSettingsSection('plan', this)" style="padding:9px 14px;border-radius:8px;cursor:pointer;font-size:13px;color:#666;display:flex;align-items:center;gap:10px;">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
              <span data-i18n="chat.settingsPlan">Plan</span>
            </div>
            <div class="settings-nav-item" data-section="usage" onclick="showSettingsSection('usage', this)" style="padding:9px 14px;border-radius:8px;cursor:pointer;font-size:13px;color:#666;display:flex;align-items:center;gap:10px;">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
              <span data-i18n="chat.settingsUsage">Usage</span>
            </div>
            <div class="settings-nav-item" data-section="privacy" onclick="showSettingsSection('privacy', this)" style="padding:9px 14px;border-radius:8px;cursor:pointer;font-size:13px;color:#666;display:flex;align-items:center;gap:10px;">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
              <span data-i18n="chat.settingsPrivacy">Privacy</span>
            </div>
            ` : ''}
          </div>

          <!-- Mobile-only main list (see .settings-mobile-list's @media rule + openSettingsSectionMobile()) -->
          <div class="settings-mobile-list" id="settingsMobileList">
            <div class="settings-mobile-list-title" data-i18n="chat.settingsTitle">Settings</div>
            <div class="settings-mobile-row" onclick="openSettingsSectionMobile('general')">
              <div class="settings-mobile-row-left">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#888" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
                <span data-i18n="chat.settingsGeneral">General</span>
              </div>
              <svg class="settings-mobile-row-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
            </div>
            ${isLoggedIn ? `
            <div class="settings-mobile-row" onclick="openSettingsSectionMobile('account')">
              <div class="settings-mobile-row-left">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#888" stroke-width="2"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                <span data-i18n="chat.settingsAccount">Account</span>
              </div>
              <svg class="settings-mobile-row-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
            </div>
            <div class="settings-mobile-row" onclick="openSettingsSectionMobile('plan')">
              <div class="settings-mobile-row-left">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#888" stroke-width="2"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                <span data-i18n="chat.settingsPlan">Plan</span>
              </div>
              <svg class="settings-mobile-row-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
            </div>
            <div class="settings-mobile-row" onclick="openSettingsSectionMobile('usage')">
              <div class="settings-mobile-row-left">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#888" stroke-width="2"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>
                <span data-i18n="chat.settingsUsage">Usage</span>
              </div>
              <svg class="settings-mobile-row-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
            </div>
            <div class="settings-mobile-row" onclick="openSettingsSectionMobile('privacy')">
              <div class="settings-mobile-row-left">
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#888" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                <span data-i18n="chat.settingsPrivacy">Privacy</span>
              </div>
              <svg class="settings-mobile-row-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="9 18 15 12 9 6"/></svg>
            </div>
            ` : ''}
          </div>

          <!-- Mobile-only back header for the full-screen section view -->
          <div class="settings-mobile-back-header" id="settingsMobileBackHeader">
            <button class="settings-mobile-back-btn" onclick="showSettingsMobileList()" aria-label="Back">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="15 18 9 12 15 6"/></svg>
            </button>
            <span class="settings-mobile-back-title" id="settingsMobileBackTitle"></span>
          </div>

          <!-- Right content -->
          <div class="settings-content-area" id="settingsContent">
          </div>
        </div>
      `;

      document.body.appendChild(modal);
      modal.addEventListener('click', function(e) { if (e.target === modal) closeSettingsModal(); });
      document.addEventListener('keydown', _settingsModalEscHandler);
      if (window.matchMedia('(max-width: 620px)').matches) {
        showSettingsMobileList();
      } else {
        showSettingsSection('general', document.querySelector('.settings-nav-item.active'));
      }
    }

    // Mobile-only: shows the main Settings list, hiding the section content/back-header. No-op
    // on desktop since .settings-mobile-list only gets display treatment under the 620px
    // breakpoint (see its @media rule) -- the .is-active class itself is harmless there.
    function showSettingsMobileList() {
      const list = document.getElementById('settingsMobileList');
      const header = document.getElementById('settingsMobileBackHeader');
      const content = document.getElementById('settingsContent');
      if (list) list.classList.add('is-active');
      if (header) header.classList.remove('is-active');
      if (content) content.classList.add('is-hidden');
    }

    // Mobile-only: renders `section` into the existing content area (same showSettingsSection()
    // used by desktop) then swaps the mobile list out for the full-screen section + back header.
    async function openSettingsSectionMobile(section) {
      const navItem = document.querySelector(`.settings-nav-item[data-section="${section}"]`);
      await showSettingsSection(section, navItem);
      const list = document.getElementById('settingsMobileList');
      const header = document.getElementById('settingsMobileBackHeader');
      const content = document.getElementById('settingsContent');
      const titleEl = document.getElementById('settingsMobileBackTitle');
      const sourceLabel = navItem ? navItem.querySelector('[data-i18n]') : null;
      if (titleEl && sourceLabel) {
        titleEl.textContent = sourceLabel.textContent;
        titleEl.setAttribute('data-i18n', sourceLabel.getAttribute('data-i18n'));
      }
      if (list) list.classList.remove('is-active');
      if (header) header.classList.add('is-active');
      if (content) { content.classList.remove('is-hidden'); content.scrollTop = 0; }
    }

    function _settingsModalEscHandler(e) {
      if (e.key === 'Escape') closeSettingsModal();
    }

    function closeSettingsModal() {
      const modal = document.getElementById('settingsModal');
      if (modal) modal.remove();
      document.removeEventListener('keydown', _settingsModalEscHandler);
    }

    async function showSettingsSection(section, clickedEl) {
      // .active also needs to actually MOVE with the real selection -- it used to just sit
      // wherever the initial static HTML put it (General) forever, since only inline styles were
      // being toggled here. That made body.light-mode's existing .settings-nav-item.active rule
      // (color/background, already correct) permanently unreachable for any other tab: clicking
      // Account set inline styles that a light-mode !important override could partially fight
      // (text color) but never fully reach (background, since no CSS rule targeted the real
      // active element at all) -- dark background + near-invisible dark-on-dark text. Toggling
      // the class alongside the inline styles (kept for dark mode, unchanged) is enough on its
      // own; no new colors needed; the existing override just starts actually applying.
      document.querySelectorAll('.settings-nav-item').forEach(el => {
        el.classList.remove('active');
        el.style.background = 'transparent';
        el.style.color = '#666';
      });
      if (clickedEl) {
        clickedEl.classList.add('active');
        clickedEl.style.background = '#2a2a2a';
        clickedEl.style.color = '#ececec';
      }

      const content = document.getElementById('settingsContent');
      
      if (section === 'general') {
        content.innerHTML = `
          <h2 style="font-size:18px;font-weight:700;color:#fff;margin-bottom:24px;" data-i18n="chat.settingsGeneral">General</h2>

          <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.appearance">Appearance</h3>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.theme">Theme</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.themeDesc">Choose your preferred look</div>
              </div>
              ${renderSettingsDropdown('theme')}
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.fontSize">Font Size</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.fontSizeDesc">Adjust text size across the app</div>
              </div>
              ${renderSettingsDropdown('fontSize')}
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.chatFont">Chat Font</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.chatFontDesc">Choose the font used for AI responses</div>
              </div>
              ${renderSettingsDropdown('chatFont')}
            </div>
          </div>

         <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.aiBehaviour">AI Behaviour</h3>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.answerStyle">Answer Style</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.answerStyleDesc">How detailed should AI responses be</div>
              </div>
              ${renderSettingsDropdown('answerStyle')}
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.keyPoints">Show key points</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.keyPointsDesc">Turn off for shorter answers</div>
              </div>
              <label class="toggle-switch">
                <input type="checkbox" id="keyPointsToggle" ${localStorage.getItem('keyPoints') !== 'false' ? 'checked' : ''} onchange="setKeyPoints(this.checked)"/>
                <span class="toggle-track"><span class="toggle-thumb"></span></span>
              </label>
            </div>
            ${isLoggedIn ? `
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.personalize">Personalize my AI tutor</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.personalizeDesc">Use your mock test scores and mistake history to tailor answers to you</div>
              </div>
              <label class="toggle-switch">
                <input type="checkbox" id="personalizeToggle" ${localStorage.getItem('personalize') !== 'false' ? 'checked' : ''} onchange="setPersonalize(this.checked)"/>
                <span class="toggle-track"><span class="toggle-thumb"></span></span>
              </label>
            </div>
            ` : ''}
          </div>

          <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.language">Language</h3>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.appLanguage">App Language</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.appLanguageDesc">Switch the whole site and AI answers between English and Hindi</div>
              </div>
              ${renderSettingsDropdown('language')}
            </div>
          </div>
        `;
        applyTranslations();
      } else if (section === 'account') {
        content.innerHTML = `
          <h2 style="font-size:18px;font-weight:700;color:#fff;margin-bottom:24px;" data-i18n="chat.settingsAccount">Account</h2>
          <div style="margin-bottom:40px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.profile">Profile</h3>
            <div class="account-row">
              <div class="account-row-label" data-i18n="chat.avatar">Avatar</div>
              <div class="account-row-avatar">${(document.querySelector('.profile-avatar')?.textContent || '?').trim()}</div>
            </div>
            <div class="account-row">
              <div class="account-row-label" data-i18n="chat.displayName">Display Name</div>
              <div id="displayNameInputGroup" style="display:flex;gap:8px;align-items:center;">
                <input id="displayNameInput" type="text" class="account-pill-input" value="${document.querySelector('.profile-name')?.textContent || ''}" oninput="onDisplayNameInput()" />
                <button id="displayNameSaveBtn" class="dn-save-btn" onclick="saveDisplayName()" style="padding:8px 16px;border-radius:999px;background:#4f8ef7;border:none;color:white;cursor:pointer;font-size:12px;font-family:Inter,sans-serif;flex-shrink:0;">Save</button>
              </div>
            </div>
            ${(() => {
              // Real email, not the sidebar's .profile-plan text -- that element was the wrong
              // source entirely (it shows the plan name, and gets overwritten with streak text
              // once loaded, so it was never reliably "plan" text either). #profileMenuEmail is
              // set from the real session the same way .profile-name is, right at page load (see
              // client.auth.getSession().then(...)), so it's read the same synchronous way
              // Display Name's row above already reads .profile-name.
              const email = document.getElementById('profileMenuEmail')?.textContent || '';
              const isMax = userPlan === 'max';
              const planLabel = !isLoggedIn ? '' : isMax ? t('chat', 'maxPlan') : isPro() ? t('chat', 'proPlan') : t('chat', 'free');
              return `
            <div class="account-row account-row-email">
              <div class="account-row-label" data-i18n="chat.email">Email</div>
              <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                ${email ? `<span class="account-pill-value account-email-value" style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(email)}">${escapeHtml(email)}</span>` : ''}
                ${planLabel ? `<span class="account-pill-value" style="flex-shrink:0;">${escapeHtml(planLabel)}</span>` : ''}
                ${(!email && !planLabel) ? `<span class="account-pill-value">Not logged in</span>` : ''}
                ${(!email && isLoggedIn) ? `<button onclick="showEmailLinkPanel()" class="account-pill-btn">Link email</button>` : ''}
              </div>
            </div>`;
            })()}
            <div id="emailLinkPanel" style="display:none;padding:12px 0;border-bottom:1px solid rgba(255,255,255,0.07);"></div>
            <div class="account-row">
              <div class="account-row-label" data-i18n="chat.password">Password</div>
              <button onclick="resetPassword()" class="account-pill-btn" data-i18n="chat.sendResetEmail">Send Reset Email</button>
            </div>
            <div class="account-row">
              <div>
                <div class="account-row-label" data-i18n="chat.phoneNumber">Phone Number</div>
                <div class="account-row-sub" id="phoneLinkStatus">…</div>
              </div>
              <div id="phoneLinkAction"></div>
            </div>
            <div id="phoneLinkPanel" style="display:none;padding:12px 0;border-bottom:1px solid rgba(255,255,255,0.07);"></div>
          </div>

          <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.referrals">Referrals</h3>
            <div id="referralContainer">
              <div style="font-size:13px;color:#555;padding:16px 0;">Loading…</div>
            </div>
          </div>

          <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.activeSessions">Active Sessions</h3>
            <div id="activeSessionsContainer">
              <div style="font-size:13px;color:#555;padding:16px 0;">Loading…</div>
            </div>
          </div>

          <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;">Shared chats</h3>
            <div id="sharedLinksContainer">
              <div style="font-size:13px;color:#555;padding:16px 0;">Loading…</div>
            </div>
          </div>
        `;
        applyTranslations();
        renderPhoneLinkStatus();
        initDisplayNameSaveState();
        renderActiveSessions();
        renderSharedLinks();
        renderReferralSection();
      } else if (section === 'plan') {
        const pro = isPro();
        const isMax = userPlan === 'max';
        // Plain text, not data-i18n -- this line needs the student's own end date substituted
        // in, which data-i18n's plain key->textContent swap can't do. No end date (null
        // planExpiresOn) shows nothing extra here, same as a plan that's never had one.
        const activeUntilHtml = (pro && planExpiresOn)
          ? `<div style="font-size:12px;color:#555;margin-bottom:20px;">${escapeHtml(t('chat', 'planActiveUntil').replace('{date}', formatPlanDate(planExpiresOn)))}</div>`
          : '';
        content.innerHTML = `
          <h2 style="font-size:18px;font-weight:700;color:#fff;margin-bottom:24px;" data-i18n="chat.settingsPlan">Plan</h2>
          <div style="background:#111;border:1px solid #1e1e1e;border-radius:12px;padding:24px;margin-bottom:16px;">
            <div style="font-size:13px;color:#555;margin-bottom:4px;" data-i18n="chat.currentPlan">Current Plan</div>
            ${isMax ? `
            <div style="font-size:22px;font-weight:700;color:#fff;margin-bottom:8px;" data-i18n="chat.maxPlan">Max Plan</div>
            <div style="font-size:13px;color:#666;margin-bottom:${activeUntilHtml ? '4px' : '20px'};" data-i18n="chat.maxPlanDesc">Truly unlimited · Every feature</div>
            ` : pro ? `
            <div style="font-size:22px;font-weight:700;color:#fff;margin-bottom:8px;" data-i18n="chat.proPlan">Pro Plan</div>
            <div style="font-size:13px;color:#666;margin-bottom:${activeUntilHtml ? '4px' : '20px'};" data-i18n="chat.proPlanDesc">Generous daily usage · All 3 subjects unlocked</div>
            ` : `
            <div style="font-size:22px;font-weight:700;color:#fff;margin-bottom:8px;" data-i18n="chat.free">Free</div>
            <div style="font-size:13px;color:#666;margin-bottom:20px;" data-i18n="chat.freePlanDesc">Limited daily doubts · Basic access</div>
            `}
            ${activeUntilHtml}
            <button onclick="window.open('/pricing.html','_blank')" style="background:${pro ? 'transparent' : '#4f8ef7'};border:${pro ? '1px solid #2a2a2a' : 'none'};color:${pro ? '#ececec' : 'white'};padding:10px 24px;border-radius:8px;cursor:pointer;font-size:13px;font-weight:600;font-family:Inter,sans-serif;" data-i18n="${isMax ? 'chat.viewPlans' : pro ? 'chat.upgradeToMaxShort' : 'chat.upgradeToProShort'}">${isMax ? 'View Plans' : pro ? 'Upgrade to Max' : 'Upgrade to Pro'}</button>
          </div>
          ${isMax ? '' : '<div style="font-size:12px;color:#333;text-align:center;" data-i18n="chat.razorpayNote">Payments powered by Razorpay · Launching soon</div>'}
        `;
        applyTranslations();
      } else if (section === 'usage') {
        const planLabel = userPlan === 'max' ? t('chat', 'usageMaxName') : userPlan === 'pro' ? t('chat', 'usageProName') : t('chat', 'free');
        content.innerHTML = `
          <div class="usage-header-row">
            <h2 class="usage-title" style="font-size:18px;font-weight:700;color:#fff;display:flex;align-items:center;gap:8px;">
              <span data-i18n="chat.settingsUsage">Usage</span>
              <span class="usage-plan-badge">${planLabel}</span>
            </h2>
            <div class="usage-updated-group">
              <span id="usageLastUpdated" class="usage-updated-text" data-i18n="chat.usageLastUpdatedJustNow">Last updated: just now</span>
              <button class="usage-refresh-btn" onclick="renderUsageSection(true)" data-i18n-title="chat.usageRefresh" title="Refresh">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M20.49 9A9 9 0 0 0 5.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 0 1 3.51 15"/></svg>
              </button>
            </div>
          </div>
          <div id="usageSummaryContainer">
            <div style="font-size:13px;color:#555;padding:16px 0;">Loading…</div>
          </div>
        `;
        applyTranslations();
        renderUsageSection();
      } else if (section === 'privacy') {
        content.innerHTML = `
          <h2 style="font-size:18px;font-weight:700;color:#fff;margin-bottom:24px;" data-i18n="chat.settingsPrivacy">Privacy</h2>
          <div style="margin-bottom:32px;">
            <h3 style="font-size:13px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.05em;margin-bottom:16px;" data-i18n="chat.data">Data</h3>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.chatHistory">Chat History</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.chatHistoryDesc">All your chats are saved securely</div>
              </div>
              <div style="font-size:12px;color:#4ade80;" data-i18n="chat.protected">Protected</div>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid #1e1e1e;">
              <div>
                <div style="font-size:14px;color:#ececec;margin-bottom:2px;" data-i18n="chat.deleteAccount">Delete Account</div>
                <div style="font-size:12px;color:#555;" data-i18n="chat.deleteAccountDesc">Permanently delete your account and data</div>
              </div>
              <button onclick="deleteAccount()" style="padding:6px 14px;border-radius:8px;border:1px solid #ef4444;background:transparent;color:#ef4444;cursor:pointer;font-size:12px;font-family:Inter,sans-serif;" data-i18n="chat.deleteAccount">Delete Account</button>
            </div>
          </div>
        `;
        applyTranslations();
      }
    }

    function setAppLanguage(lang) {
      setLang(lang);
    }

    function setTheme(theme) {
      localStorage.setItem('theme', theme);
      const root = document.documentElement;
      if (theme === 'light') {
        root.style.setProperty('--bg', '#f5f5f5');
        root.style.setProperty('--bg2', '#ffffff');
        root.style.setProperty('--text', '#0d0d0d');
        root.style.setProperty('--border', '#e0e0e0');
        root.style.setProperty('--sidebar', '#ebebeb');
        document.body.classList.add('light-mode');
        document.body.classList.remove('dark-mode');
      } else {
        root.style.setProperty('--bg', '#0d0d0d');
        root.style.setProperty('--bg2', '#111111');
        root.style.setProperty('--text', '#ececec');
        root.style.setProperty('--border', '#1e1e1e');
        root.style.setProperty('--sidebar', '#111111');
        document.body.classList.add('dark-mode');
        document.body.classList.remove('light-mode');
      }
    }

    function setAnswerStyle(style) {
      localStorage.setItem('answerStyle', style);
      pushSettingToServer('answerStyle', style);
    }

    function setPersonalize(enabled) {
      localStorage.setItem('personalize', enabled ? 'true' : 'false');
      pushSettingToServer('personalize', enabled);
    }

    function setKeyPoints(enabled) {
      localStorage.setItem('keyPoints', enabled ? 'true' : 'false');
      pushSettingToServer('keyPoints', enabled);
    }

    // ---------- Settings cross-device sync (GET/PUT /me/settings) ----------
    // localStorage stays the fast local copy and the only source of truth whenever the server is
    // unreachable or not yet migrated (available:false) -- this block only ever upgrades it, never
    // blocks on it, and never shows an error for a failed sync. See user_settings.sql.
    const SETTINGS_SYNC_KEYS = { personalize: 'personalize', answerStyle: 'answer_style', keyPoints: 'key_points' };
    const _settingsSyncTimers = {};

    function _applySyncedSetting(localKey, value) {
      if (localKey === 'personalize') {
        localStorage.setItem('personalize', value ? 'true' : 'false');
        const toggle = document.getElementById('personalizeToggle');
        if (toggle) toggle.checked = value;
      } else if (localKey === 'answerStyle') {
        localStorage.setItem('answerStyle', value);
        refreshSettingsDropdown('answerStyle');
      } else if (localKey === 'keyPoints') {
        localStorage.setItem('keyPoints', value ? 'true' : 'false');
        const toggle = document.getElementById('keyPointsToggle');
        if (toggle) toggle.checked = value;
      }
    }

    async function syncSettingsFromServer(session) {
      if (!session) return;
      try {
        const res = await fetchWithSingleRetry(`${API_BASE}/me/settings`, {
          headers: { 'Authorization': `Bearer ${session.access_token}` }
        });
        if (!res.ok) return;
        const data = await res.json();
        if (data.available === false) return;
        if (data.personalize !== null && data.personalize !== undefined) {
          _applySyncedSetting('personalize', data.personalize);
        } else if (localStorage.getItem('personalize') !== null) {
          _putSettingsOnce({ personalize: localStorage.getItem('personalize') !== 'false' });
        }
        if (data.answer_style !== null && data.answer_style !== undefined) {
          _applySyncedSetting('answerStyle', data.answer_style);
        } else if (localStorage.getItem('answerStyle')) {
          _putSettingsOnce({ answer_style: localStorage.getItem('answerStyle') });
        }
        if (data.key_points !== null && data.key_points !== undefined) {
          _applySyncedSetting('keyPoints', data.key_points);
        } else if (localStorage.getItem('keyPoints') !== null) {
          _putSettingsOnce({ key_points: localStorage.getItem('keyPoints') !== 'false' });
        }
      } catch (e) { /* stay on the local copy, exactly like today */ }
    }

    async function _putSettingsOnce(body) {
      try {
        const { data: { session } } = await client.auth.getSession();
        if (!session) return false;
        const res = await fetch(`${API_BASE}/me/settings`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
          body: JSON.stringify(body)
        });
        return res.ok;
      } catch (e) {
        return false;
      }
    }

    function pushSettingToServer(localKey, value) {
      if (!isLoggedIn) return;
      const serverKey = SETTINGS_SYNC_KEYS[localKey];
      clearTimeout(_settingsSyncTimers[localKey]);
      _settingsSyncTimers[localKey] = setTimeout(() => {
        _putSettingsOnce({ [serverKey]: value }).then(ok => {
          if (!ok) setTimeout(() => { _putSettingsOnce({ [serverKey]: value }); }, 5000);
        });
      }, 500);
    }

    function setFontSize(size) {
      const sizes = { small: '13px', medium: '14px', large: '16px' };
      document.documentElement.style.setProperty('--chat-font-size', sizes[size] || sizes.medium);
      localStorage.setItem('fontSize', size);
    }

    // Scoped to --chat-font-family (read only by .message-bubble.ai, see its own CSS rule) --
    // deliberately never touches body's own font-family, so this only ever changes AI response
    // text, never the sidebar/buttons/user's own messages/rest of the UI chrome.
    const CHAT_FONT_STACKS = {
      sans: "'Inter', sans-serif",
      serif: "'Source Serif 4', Georgia, serif",
      system: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif",
      dyslexic: "'OpenDyslexic', 'Inter', sans-serif"
    };
    function setChatFont(font) {
      document.documentElement.style.setProperty('--chat-font-family', CHAT_FONT_STACKS[font] || CHAT_FONT_STACKS.sans);
      localStorage.setItem('chatFont', font);
    }

    // Feather-style (viewBox 24x24, stroke-based) sun/moon icons, matching every other icon in
    // this app -- replaces the old "Dark"/"Light" emoji-prefixed labels.
    const THEME_ICONS = {
      dark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>',
      light: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>'
    };

    // ---------- Reusable settings dropdown (Theme / Font Size / Chat Font / Answer Style / Language) ----------
    const SETTINGS_DROPDOWNS = {
      theme: {
        options: [{ value: 'dark', labelKey: 'themeDark', icon: THEME_ICONS.dark }, { value: 'light', labelKey: 'themeLight', icon: THEME_ICONS.light }],
        get: () => localStorage.getItem('theme') || 'dark',
        set: (v) => setTheme(v)
      },
      fontSize: {
        options: [{ value: 'small', labelKey: 'small' }, { value: 'medium', labelKey: 'medium' }, { value: 'large', labelKey: 'large' }],
        get: () => localStorage.getItem('fontSize') || 'medium',
        set: (v) => setFontSize(v)
      },
      chatFont: {
        // Literal labels, not i18n labelKeys -- same precedent as the language dropdown's own
        // "English"/"हिंदी" entries just below: these are font names, not UI copy to translate.
        options: [
          { value: 'serif', label: 'NEET-AI Serif' },
          { value: 'sans', label: 'NEET-AI Sans' },
          { value: 'system', label: 'System' },
          { value: 'dyslexic', label: 'Dyslexic Friendly' }
        ],
        get: () => localStorage.getItem('chatFont') || 'sans',
        set: (v) => setChatFont(v)
      },
      answerStyle: {
        options: [{ value: 'concise', labelKey: 'concise' }, { value: 'medium', labelKey: 'medium' }, { value: 'detailed', labelKey: 'detailed' }],
        get: () => { const v = localStorage.getItem('answerStyle'); return (v === 'concise' || v === 'medium' || v === 'detailed') ? v : 'detailed'; },
        set: (v) => setAnswerStyle(v)
      },
      language: {
        options: [{ value: 'en', label: 'English' }, { value: 'hi', label: 'हिंदी' }],
        get: () => getLang(),
        set: (v) => setAppLanguage(v)
      }
    };

    function dropdownOptionLabel(opt) {
      return opt.label || t('chat', opt.labelKey);
    }

    function renderSettingsDropdown(key) {
      const cfg = SETTINGS_DROPDOWNS[key];
      const current = cfg.get();
      const currentOpt = cfg.options.find(o => o.value === current) || cfg.options[0];
      return `
        <div class="settings-dropdown" data-dropdown-key="${key}">
          <button type="button" class="dropdown-trigger" onclick="event.stopPropagation(); toggleSettingsDropdown('${key}')">
            <span class="dropdown-option-label">${currentOpt.icon ? `<span class="item-menu-icon">${currentOpt.icon}</span>` : ''}<span>${dropdownOptionLabel(currentOpt)}</span></span>
            <svg class="dropdown-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"/></svg>
          </button>
          <div class="dropdown-menu">
            ${cfg.options.map(o => `
              <div class="dropdown-option${o.value === current ? ' selected' : ''}" onclick="event.stopPropagation(); chooseSettingsDropdown('${key}','${o.value}')">
                <span class="dropdown-option-label">${o.icon ? `<span class="item-menu-icon">${o.icon}</span>` : ''}<span>${dropdownOptionLabel(o)}</span></span>
                ${o.value === current ? '<span class="dropdown-check">✓</span>' : ''}
              </div>
            `).join('')}
          </div>
        </div>
      `;
    }

    // Account dropdown's Language/Learn More flyouts. Reuses .item-menu (the same fixed-position,
    // document.body-appended menu the chat-title "..." dropdown already uses -- see
    // chatTitleMenu above) rather than a child nested inside #profileMenu: .sidebar has
    // overflow:hidden (for the collapsed icon-rail state), which silently clips anything
    // positioned to extend past the sidebar's own edge, exactly what a side flyout needs to do.
    // Trigger rows call this with event.stopPropagation() so opening a flyout doesn't also close
    // #profileMenu -- but option clicks inside the flyout deliberately do NOT stop propagation,
    // so the click bubbles to the existing document-level listener that already hides both
    // #profileMenu and every .item-menu on any outside click, closing everything in one place
    // once the actual action (setLang / window.open) has run.
    const LANG_OPTION_CHECK = '<span style="color:#4f8ef7;display:flex;align-items:center;">' + LANG_CHECK_SVG + '</span>';
    const PROFILE_SUBMENU_CONTENT = {
      language: () => {
        const current = getLang();
        return (
          `<div class="item-menu-option" style="justify-content:space-between;" onclick="setLang('en')"><span>English</span>${current === 'en' ? LANG_OPTION_CHECK : ''}</div>` +
          `<div class="item-menu-option" style="justify-content:space-between;" onclick="setLang('hi')"><span>हिंदी</span>${current === 'hi' ? LANG_OPTION_CHECK : ''}</div>`
        );
      },
      learnMore: () =>
        `<div class="item-menu-option" onclick="window.open('/index.html','_blank')">${t('chat', 'learnMoreNeetAi')}</div>` +
        `<div class="item-menu-option" onclick="window.open('/privacy.html','_blank')">${t('chat', 'learnMorePrivacy')}</div>` +
        `<div class="item-menu-option" onclick="window.open('/terms.html','_blank')">${t('chat', 'learnMoreTerms')}</div>`,
    };

    function openProfileSubmenu(key, anchorEl) {
      document.querySelectorAll('.item-menu').forEach(m => m.style.display = 'none');
      let menu = document.getElementById('profileSubmenu-' + key);
      if (!menu) {
        menu = document.createElement('div');
        menu.id = 'profileSubmenu-' + key;
        menu.className = 'item-menu';
        menu.style.display = 'none';
        document.body.appendChild(menu);
      }
      // Rebuilt every open (not just once) -- Learn More's labels run through t(), so switching
      // Language and reopening Learn More should show the newly-selected language's wording,
      // not whatever was cached in the DOM from before the switch.
      menu.innerHTML = PROFILE_SUBMENU_CONTENT[key]();
      menu.style.display = 'block';
      positionItemMenu(menu, anchorEl.getBoundingClientRect());
    }

    function toggleSettingsDropdown(key) {
      const el = document.querySelector(`.settings-dropdown[data-dropdown-key="${key}"]`);
      if (!el) return;
      const isOpen = el.classList.contains('open');
      document.querySelectorAll('.settings-dropdown.open').forEach(d => d.classList.remove('open'));
      if (!isOpen) el.classList.add('open');
    }

    function refreshSettingsDropdown(key) {
      const el = document.querySelector(`.settings-dropdown[data-dropdown-key="${key}"]`);
      if (!el) return;
      el.outerHTML = renderSettingsDropdown(key);
    }

    function chooseSettingsDropdown(key, value) {
      SETTINGS_DROPDOWNS[key].set(value);
      refreshSettingsDropdown(key);
    }

    document.addEventListener('click', function(e) {
      if (!e.target.closest('.settings-dropdown')) {
        document.querySelectorAll('.settings-dropdown.open').forEach(d => d.classList.remove('open'));
      }
    });

    document.addEventListener('keydown', function(e) {
      if (e.key === 'Escape') {
        document.querySelectorAll('.settings-dropdown.open').forEach(d => d.classList.remove('open'));
      }
    });

    // Language affects every dropdown's labels, not just its own — refresh all of them when it changes.
    document.addEventListener('langchange', function() {
      if (document.getElementById('settingsModal')) {
        Object.keys(SETTINGS_DROPDOWNS).forEach(refreshSettingsDropdown);
      }
      renderWelcomeGreeting(); // no-op if a real conversation is showing, not the welcome screen
    });

    // Tracks the last-saved value so input can be compared against it on every keystroke --
    // re-set whenever the Account tab (re)renders, since content.innerHTML rebuilds the field
    // fresh each time and a stale baseline from a previous render would show a false "changed".
    let displayNameSavedValue = '';

    function initDisplayNameSaveState() {
      const input = document.getElementById('displayNameInput');
      if (!input) return;
      displayNameSavedValue = input.value;
    }

    function onDisplayNameInput() {
      const btn = document.getElementById('displayNameSaveBtn');
      const input = document.getElementById('displayNameInput');
      if (!btn || !input) return;
      btn.classList.remove('success', 'error');
      btn.classList.toggle('visible', input.value.trim() !== displayNameSavedValue.trim());
    }

    async function saveDisplayName() {
      const btn = document.getElementById('displayNameSaveBtn');
      const input = document.getElementById('displayNameInput');
      const name = input.value.trim();
      if (!name) return;
      btn.disabled = true;
      btn.classList.remove('success', 'error');
      btn.textContent = 'Saving...';
      // Real persistence now (user_metadata.full_name via Supabase) -- this used to only mutate
      // the DOM, never actually saving anything (confirmed while auditing the mobile app against
      // this exact function). The try/catch below predates this and could never actually fail
      // before; now a real network/validation error from updateUser() lands there for real.
      try {
        const { error } = await client.auth.updateUser({ data: { full_name: name } });
        if (error) throw error;
        document.querySelector('.profile-name').textContent = name;
        document.querySelector('.profile-avatar').textContent = name[0].toUpperCase();
        displayNameSavedValue = name;
        btn.classList.add('success');
        btn.textContent = '✓ Saved';
        setTimeout(() => {
          btn.disabled = false;
          btn.classList.remove('success', 'visible');
          btn.textContent = 'Save';
        }, 1300);
      } catch (e) {
        btn.disabled = false;
        btn.classList.add('error');
        btn.textContent = 'Failed, retry';
      }
    }

    async function resetPassword() {
      const { data: { session } } = await client.auth.getSession();
      if (!session) { alert('Please log in first.'); return; }
      if (!session.user.email) {
        alert('Link an email first to reset your password.');
        showEmailLinkPanel();
        return;
      }
      const { error } = await client.auth.resetPasswordForEmail(session.user.email, {
        redirectTo: window.location.origin + '/reset-password.html'
      });
      if (error) { alert('Error: ' + error.message); return; }
      alert('Password reset email sent!');
    }

    // ---------- Email linking (attach an email to a phone-only account; Supabase sends a
    // confirmation link, not an OTP -- once the user clicks it, the email just shows up here and
    // on Send Reset Email the next time the Account tab loads) ----------
    function showEmailLinkPanel() {
      const panel = document.getElementById('emailLinkPanel');
      if (!panel) return;
      panel.style.display = 'block';
      panel.innerHTML = `
        <div style="display:flex;gap:8px;">
          <input id="linkEmailInput" type="email" placeholder="Email address" style="flex:1;background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;padding:6px 12px;color:#ececec;font-size:13px;font-family:Inter,sans-serif;outline:none;" />
          <button onclick="sendLinkEmail()" style="padding:6px 14px;border-radius:8px;background:#4f8ef7;border:none;color:white;cursor:pointer;font-size:12px;font-family:Inter,sans-serif;">Send Link</button>
        </div>
        <div id="emailLinkMsg" style="font-size:12px;margin-top:8px;"></div>
      `;
    }

    async function sendLinkEmail() {
      const email = document.getElementById('linkEmailInput').value.trim();
      const msgEl = document.getElementById('emailLinkMsg');
      if (!email || !email.includes('@')) { msgEl.style.color = '#ef4444'; msgEl.textContent = 'Enter a valid email address'; return; }
      const { error } = await client.auth.updateUser({ email });
      if (error) { msgEl.style.color = '#ef4444'; msgEl.textContent = error.message; return; }
      const panel = document.getElementById('emailLinkPanel');
      panel.innerHTML = `<div style="font-size:12px;color:#555;">Check your inbox to confirm ${escapeHtml(email)}. Once confirmed, it'll show here.</div>`;
    }

    // ---------- Phone linking (attach a phone number to the CURRENT logged-in account) ----------
    // Deliberately uses updateUser()+verifyOtp(type:'phone_change') rather than the sign-in
    // otp flow login.html uses (type:'sms') -- Supabase treats phone like email: a single
    // column on the existing auth.users row, not a separate linkable identity (linkIdentity()
    // is OAuth-only). This is what makes it attach to the current account instead of resolving
    // to/creating a different one.
    let pendingLinkPhone = '';

    async function renderPhoneLinkStatus() {
      const statusEl = document.getElementById('phoneLinkStatus');
      const actionEl = document.getElementById('phoneLinkAction');
      if (!statusEl || !actionEl) return;
      const { data: { session } } = await client.auth.getSession();
      const phone = session?.user?.phone;
      if (phone) {
        statusEl.textContent = '+' + phone;
        actionEl.innerHTML = '';
      } else {
        statusEl.textContent = t('chat', 'phoneNotLinked');
        actionEl.innerHTML = `<button onclick="showPhoneLinkPanel()" class="account-pill-btn" data-i18n="chat.linkPhone">Link phone number</button>`;
        applyTranslations();
      }
    }

    function showPhoneLinkPanel() {
      const panel = document.getElementById('phoneLinkPanel');
      panel.style.display = 'block';
      panel.innerHTML = `
        <div style="display:flex;gap:8px;">
          <select id="linkPhoneCountryCode" style="background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;padding:6px 10px;color:#ececec;font-size:13px;font-family:Inter,sans-serif;">
            <option value="+91">+91</option>
            <option value="+1">+1</option>
            <option value="+965">+965</option>
          </select>
          <input id="linkPhoneInput" type="tel" data-i18n-placeholder="login.phonePlaceholder" placeholder="Phone number" style="flex:1;background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;padding:6px 12px;color:#ececec;font-size:13px;font-family:Inter,sans-serif;outline:none;" />
          <button onclick="sendLinkPhoneOtp()" style="padding:6px 14px;border-radius:8px;background:#4f8ef7;border:none;color:white;cursor:pointer;font-size:12px;font-family:Inter,sans-serif;" data-i18n="chat.sendCode">Send Code</button>
        </div>
        <div id="phoneLinkMsg" style="font-size:12px;margin-top:8px;"></div>
      `;
      applyTranslations();
    }

    async function sendLinkPhoneOtp() {
      const code = document.getElementById('linkPhoneCountryCode').value;
      const local = document.getElementById('linkPhoneInput').value.trim().replace(/\D/g, '');
      const msgEl = document.getElementById('phoneLinkMsg');
      if (!local) { msgEl.style.color = '#ef4444'; msgEl.textContent = t('login', 'enterPhone'); return; }
      const phone = code + local;
      const { error } = await client.auth.updateUser({ phone });
      if (error) { msgEl.style.color = '#ef4444'; msgEl.textContent = error.message; return; }
      pendingLinkPhone = phone;
      const panel = document.getElementById('phoneLinkPanel');
      panel.innerHTML = `
        <div style="display:flex;gap:8px;">
          <input id="linkPhoneOtpInput" type="text" maxlength="6" placeholder="123456" style="flex:1;background:#0d0d0d;border:1px solid #2a2a2a;border-radius:8px;padding:6px 12px;color:#ececec;font-size:13px;font-family:Inter,sans-serif;outline:none;" />
          <button onclick="verifyLinkPhoneOtp()" style="padding:6px 14px;border-radius:8px;background:#4f8ef7;border:none;color:white;cursor:pointer;font-size:12px;font-family:Inter,sans-serif;" data-i18n="chat.verifyCode">Verify</button>
        </div>
        <div id="phoneLinkMsg" style="font-size:12px;margin-top:8px;color:#555;">${t('login', 'otpSentTo')} ${pendingLinkPhone}</div>
      `;
      applyTranslations();
    }

    async function verifyLinkPhoneOtp() {
      const token = document.getElementById('linkPhoneOtpInput').value.trim();
      const msgEl = document.getElementById('phoneLinkMsg');
      const { error } = await client.auth.verifyOtp({ phone: pendingLinkPhone, token, type: 'phone_change' });
      if (error) { msgEl.style.color = '#ef4444'; msgEl.textContent = t('login', 'invalidOtp'); return; }
      document.getElementById('phoneLinkPanel').style.display = 'none';
      document.getElementById('phoneLinkPanel').innerHTML = '';
      await renderPhoneLinkStatus();
      alert(t('chat', 'phoneLinkedSuccess'));
    }

    async function deleteAccount() {
      const { data: { session } } = await client.auth.getSession();
      if (!session) return;
      // Typed confirmation + the real server-side delete (POST /account/delete, which removes the
      // auth user last). The modal stays open on failure so the student can retry or cancel.
      const deleted = await showTypedConfirmModal({
        title: t('chat', 'deleteAccountTitle'),
        message: t('chat', 'deleteAccountWarning'),
        confirmWord: 'DELETE',
        prompt: t('chat', 'deleteAccountTypePrompt'),
        confirmLabel: t('chat', 'deleteAccount'),
        busyLabel: t('chat', 'deleteAccountDeleting'),
        cancelLabel: t('chat', 'cancel'),
        danger: true,
        onConfirm: async () => {
          try {
            const res = await fetch(`${API_BASE}/account/delete`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${session.access_token}` },
              body: JSON.stringify({ confirm: 'DELETE' })
            });
            return res.ok ? true : t('chat', 'deleteAccountFailed');
          } catch (e) {
            return t('chat', 'deleteAccountFailed');
          }
        }
      });
      if (!deleted) return;
      stopChatSync();
      // The auth user no longer exists, so only clear the local session (a server-side sign-out
      // would just fail).
      try { await client.auth.signOut({ scope: 'local' }); } catch (e) { /* session already invalid */ }
      window.location.href = '/login.html';
    }

    // Apply all saved settings on load
    function applyAllSettings() {
      const savedTheme = localStorage.getItem('theme');
      const savedFontSize = localStorage.getItem('fontSize');
      const savedChatFont = localStorage.getItem('chatFont');
      const savedAnswerStyle = localStorage.getItem('answerStyle');
      if (savedTheme === 'light') setTheme('light');
      if (savedFontSize) setFontSize(savedFontSize);
      if (savedChatFont) setChatFont(savedChatFont);
      if (savedAnswerStyle) setAnswerStyle(savedAnswerStyle);
    }
    applyAllSettings();

    input.addEventListener('keydown', function(e) {
      if (handleSlashMenuKeydown(e, this)) return;
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
    });

    

    document.addEventListener('click', function() {
      document.getElementById('profileMenu').style.display = 'none';
      document.querySelectorAll('.item-menu').forEach(m => m.style.display = 'none');
    });

    document.getElementById('logoutBtn').addEventListener('click', async () => {
      stopChatSync();
      await client.auth.signOut();
      window.location.href = '/login.html';
    });

   
   setInterval(() => {
  fetch(`${API_BASE}/health`).catch(() => {});
}, 300000);

