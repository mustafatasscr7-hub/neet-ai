// Shared "Add question above" / "Add question below" position picker for the mock exam review
// surfaces -- admin-pyq-preview.html's main review queue, contractor-pdf-review.html's Needs fix
// queue, and admin-pdf-review.html's scanned-block review list. Also exports MockSubjectTabs, the
// subject tab row (All Questions / Physics / Chemistry / Biology, "N/target - M approved") those
// same pages render above whichever list they show. Both pages already define API_BASE,
// authHeaders(), escapeHtml() and fileToBase64() identically (same inclusion pattern as
// confirm-modal.js) -- this file only adds window.MockQuestionAdd and window.MockSubjectTabs, it
// assumes those four already exist on the page.
//
// This dialog only ever picks a POSITION -- it never creates a database row. Each page inserts its
// own unsaved, editable card at that position (same layout/fields as its other cards) and saves it
// through its own Save button, which calls MockQuestionAdd.saveNewRow below. That split is on
// purpose: the position check (free/occupied, 1-180) has to happen before a card can exist at all,
// but the question/options/answer/chapter/image fields live in each page's own card template, not
// in a shared modal, so Save can reuse a page's existing field ids and upload widgets.
//
// Include via <script src="./mock-question-add.js"></script>, then from a button's onclick:
//   MockQuestionAdd.open({
//     mockName: 'Mock Test 3', neighborPosition: 46, direction: 'above',
//     onInsert: function (position, subject) { ... insert this page's own unsaved card ... }
//   });
// and from that card's own Save button:
//   MockQuestionAdd.saveNewRow({
//     mockName, position, question, option_a, option_b, option_c, option_d, correct_answer,
//     diagram_url, chapter, addEndpoint: '/admin/mock-question-add', extraFields: {...}
//   }).then(function (result) { ... });
(function () {
  var STYLE_ID = 'mock-question-add-styles';
  if (!document.getElementById(STYLE_ID)) {
    var style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent =
      '.mqa-overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.6); z-index: 3100; display: flex; align-items: center; justify-content: center; padding: 20px; overflow-y: auto; }' +
      '.mqa-modal { background: #1a1a1a; border: 1px solid #2a2a2a; border-radius: 14px; padding: 22px; width: 420px; max-width: calc(100vw - 32px); max-height: calc(100vh - 32px); overflow-y: auto; box-shadow: 0 12px 32px rgba(0,0,0,0.5); font-family: "Inter", sans-serif; }' +
      '.mqa-title { color: #ececec; font-size: 15px; font-weight: 700; margin-bottom: 4px; }' +
      '.mqa-subtitle { color: #888; font-size: 12px; margin-bottom: 16px; }' +
      '.mqa-field { margin-bottom: 12px; }' +
      '.mqa-field label { display: block; font-size: 11px; color: #999; margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.3px; }' +
      '.mqa-field input[type=text], .mqa-field input[type=number], .mqa-field textarea, .mqa-field select { width: 100%; box-sizing: border-box; background: #0d0d0d; border: 1px solid #2a2a2a; border-radius: 8px; padding: 8px 10px; color: #ececec; font-size: 13px; font-family: "Inter", sans-serif; outline: none; }' +
      '.mqa-field input:focus, .mqa-field textarea:focus, .mqa-field select:focus { border-color: #4f8ef7; }' +
      '.mqa-row { display: flex; gap: 12px; }' +
      '.mqa-row > .mqa-field { flex: 1; }' +
      '.mqa-readonly { padding: 8px 10px; font-size: 13px; color: #ccc; }' +
      '.mqa-hint { font-size: 11px; color: #888; margin-top: 4px; line-height: 1.5; }' +
      '.mqa-hint.taken { color: #f59e0b; }' +
      '.mqa-image-row { display: flex; align-items: center; gap: 10px; }' +
      '.mqa-image-row img { max-width: 120px; max-height: 80px; border-radius: 6px; border: 1px solid #2a2a2a; }' +
      '.mqa-remove-img { background: transparent; border: 1px solid #2a2a2a; color: #999; padding: 4px 10px; border-radius: 6px; font-size: 12px; cursor: pointer; font-family: "Inter", sans-serif; }' +
      '.mqa-error { font-size: 12px; color: #ef4444; margin-top: 10px; min-height: 0; }' +
      '.mqa-error.mqa-success { color: #22c55e; }' +
      '.mqa-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }' +
      '.mqa-cancel { background: transparent; border: 1px solid #2a2a2a; color: #999; padding: 8px 16px; border-radius: 8px; font-size: 13px; font-weight: 600; cursor: pointer; font-family: "Inter", sans-serif; }' +
      '.mqa-cancel:hover { border-color: #3a3a3a; color: #ccc; }' +
      '.mqa-save { background: #4f8ef7; border: none; color: white; padding: 8px 18px; border-radius: 8px; font-size: 13px; font-weight: 600; cursor: pointer; font-family: "Inter", sans-serif; }' +
      '.mqa-save:hover { background: #3f7ee0; }' +
      '.mqa-save:disabled { opacity: 0.5; cursor: not-allowed; }' +
      '.mqa-add-btn { background: transparent; border: 1px solid #2a2a2a; color: #4f8ef7; padding: 4px 10px; border-radius: 6px; font-size: 11px; font-weight: 600; cursor: pointer; font-family: "Inter", sans-serif; }' +
      '.mqa-add-btn:hover { border-color: #4f8ef7; }' +
      '.mqa-unsaved-badge { font-size: 11px; background: #4f8ef720; color: #4f8ef7; padding: 2px 8px; border-radius: 20px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.03em; }' +
      'body.light-mode .mqa-modal { background: #ffffff !important; border-color: #e3e3ea !important; }' +
      'body.light-mode .mqa-title, body.light-mode .mqa-readonly { color: #16161d !important; }' +
      'body.light-mode .mqa-field input, body.light-mode .mqa-field textarea, body.light-mode .mqa-field select { background: #f6f6f9 !important; border-color: #d5d5dd !important; color: #16161d !important; }';
    document.head.appendChild(style);
  }

  var GET_ENDPOINT = '/admin/mock-question-get';
  var DIAGRAM_UPLOAD_ENDPOINT = '/admin/pyq-diagram-upload';
  var DEFAULT_POSITIONS_ENDPOINT = '/admin/mock-question-positions';

  function subjectForPosition(pos) {
    if (!pos || pos < 1 || pos > 180) return '';
    if (pos <= 45) return 'Physics';
    if (pos <= 90) return 'Chemistry';
    return 'Biology';
  }

  function formatPositionList(positions) {
    if (!positions || !positions.length) return 'none';
    var shown = positions.slice(0, 30);
    var text = shown.join(', ');
    if (positions.length > shown.length) text += ', +' + (positions.length - shown.length) + ' more';
    return text;
  }

  function fetchJson(url, opts) {
    return fetch(url, opts).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        return { res: res, data: data };
      });
    });
  }

  // A plain {"error": "..."} string is the normal shape every real rejection in this feature's
  // own endpoints uses -- but FastAPI's own 422 (a malformed request this code never sends on
  // purpose, only ever seen by accident) answers with {"detail": [{"msg": ..., ...}, ...]}, a
  // list of objects. Assigning that straight to .textContent used to render "[object Object]",
  // which looks exactly like nothing happened. This covers both shapes, never the raw object.
  function describeError(data, status) {
    if (data && typeof data.error === 'string' && data.error) return data.error;
    if (data && typeof data.detail === 'string' && data.detail) return data.detail;
    if (data && Array.isArray(data.detail) && data.detail.length) {
      return data.detail.map(function (d) { return (d && d.msg) ? d.msg : JSON.stringify(d); }).join('; ');
    }
    return 'HTTP ' + status;
  }

  window.MockQuestionAdd = {
    // Picks a position only -- never talks to the server beyond the read-only positions check.
    // opts.onInsert(position, subject, positionsUsed, positionsFree) fires once a free, in-range
    // position is confirmed; the caller is responsible for inserting its own unsaved card.
    open: function (opts) {
      var mockName = opts.mockName;
      var direction = opts.direction === 'above' ? 'above' : 'below';
      var neighborPosition = opts.neighborPosition;
      var positionsEndpoint = opts.positionsEndpoint || DEFAULT_POSITIONS_ENDPOINT;
      var onInsert = opts.onInsert || function () {};
      var onCancel = opts.onCancel || function () {};

      var candidate = direction === 'above' ? neighborPosition - 1 : neighborPosition + 1;
      var positionsUsed = [];
      var positionsFree = [];

      var existing = document.getElementById('mqaOverlay');
      if (existing) existing.remove();

      var overlay = document.createElement('div');
      overlay.id = 'mqaOverlay';
      overlay.className = 'mqa-overlay';
      overlay.innerHTML =
        '<div class="mqa-modal">' +
          '<div class="mqa-title">Add question ' + direction + ' position ' + neighborPosition + '</div>' +
          '<div class="mqa-subtitle">' + escapeHtml(mockName) + '</div>' +
          '<div class="mqa-row">' +
            '<div class="mqa-field"><label>Position (1-180)</label><input type="number" id="mqaPosition" min="1" max="180" /></div>' +
            '<div class="mqa-field"><label>Subject</label><div class="mqa-readonly" id="mqaSubject">-</div></div>' +
          '</div>' +
          '<div class="mqa-hint" id="mqaPositionHint">Checking positions...</div>' +
          '<div class="mqa-error" id="mqaError"></div>' +
          '<div class="mqa-actions">' +
            '<button type="button" class="mqa-cancel" id="mqaCancel">Cancel</button>' +
            '<button type="button" class="mqa-save" id="mqaInsert">Insert</button>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);

      var positionInput = overlay.querySelector('#mqaPosition');
      var subjectEl = overlay.querySelector('#mqaSubject');
      var hintEl = overlay.querySelector('#mqaPositionHint');
      var errorEl = overlay.querySelector('#mqaError');

      function updateSubject() {
        subjectEl.textContent = subjectForPosition(parseInt(positionInput.value, 10)) || '-';
      }

      function renderHint() {
        if (candidate < 1 || candidate > 180 || positionsUsed.indexOf(candidate) !== -1) {
          hintEl.className = 'mqa-hint taken';
          hintEl.textContent = (candidate < 1 || candidate > 180
            ? 'No position directly ' + direction + ' this question (out of range 1-180).'
            : 'Position ' + candidate + ' is already used in this mock.') +
            ' Choose a free position. Free positions: ' + formatPositionList(positionsFree);
          positionInput.value = '';
        } else {
          hintEl.className = 'mqa-hint';
          hintEl.textContent = 'Free positions in this mock: ' + formatPositionList(positionsFree);
          positionInput.value = candidate;
        }
        updateSubject();
      }

      fetchJson(API_BASE + positionsEndpoint + '?mock_name=' + encodeURIComponent(mockName), { headers: authHeaders() })
        .then(function (r) {
          if (r.res.status === 401) { overlay.remove(); return; }
          if (!r.res.ok || r.data.error) {
            hintEl.className = 'mqa-hint taken';
            hintEl.textContent = 'Could not load positions: ' + describeError(r.data, r.res.status);
            return;
          }
          positionsUsed = r.data.positions_used || [];
          positionsFree = r.data.positions_free || [];
          renderHint();
        })
        .catch(function () {
          hintEl.className = 'mqa-hint taken';
          hintEl.textContent = 'Could not reach server to check positions.';
        });

      positionInput.addEventListener('input', updateSubject);

      function closeModal() {
        overlay.remove();
        document.removeEventListener('keydown', onKeydown);
      }
      function onKeydown(e) { if (e.key === 'Escape') { closeModal(); onCancel(); } }
      document.addEventListener('keydown', onKeydown);
      overlay.addEventListener('mousedown', function (e) { if (e.target === overlay) { closeModal(); onCancel(); } });
      overlay.querySelector('#mqaCancel').onclick = function () { closeModal(); onCancel(); };

      overlay.querySelector('#mqaInsert').onclick = function () {
        errorEl.textContent = '';
        var position = parseInt(positionInput.value, 10);
        if (!position || position < 1 || position > 180) { errorEl.textContent = 'Choose a position between 1 and 180.'; return; }
        if (positionsUsed.indexOf(position) !== -1) { errorEl.textContent = 'Position ' + position + ' is already used in this mock. Free positions: ' + formatPositionList(positionsFree); return; }
        var subject = subjectForPosition(position);
        closeModal();
        onInsert(position, subject, positionsUsed.slice(), positionsFree.slice());
      };
    },

    // Turns one filled-in unsaved card into a real row. Validates locally first (mirroring the
    // server's own rules in _mock_question_add_row -- correct_answer is OPTIONAL, see edebcf6),
    // POSTs to addEndpoint, then re-fetches the row by id (GET_ENDPOINT) rather than trusting the
    // POST response directly, so the card a viewer sees always comes from a confirmed server read.
    // Resolves {ok:true, row} / {ok:false, error} / {ok:false, unauthorized:true} -- never throws.
    saveNewRow: function (opts) {
      var question = (opts.question || '').trim();
      var a = (opts.option_a || '').trim();
      var b = (opts.option_b || '').trim();
      var c = (opts.option_c || '').trim();
      var d = (opts.option_d || '').trim();
      var answer = (opts.correct_answer || '').trim().toUpperCase();

      if (!opts.position || opts.position < 1 || opts.position > 180) {
        return Promise.resolve({ ok: false, error: 'Position must be between 1 and 180.' });
      }
      if (!question) return Promise.resolve({ ok: false, error: 'Question text is required.' });
      var options = [a, b, c, d];
      if (options.some(function (o) { return !o; })) return Promise.resolve({ ok: false, error: 'All four options are required.' });
      if (new Set(options).size < 4) return Promise.resolve({ ok: false, error: 'Options must be different from each other.' });
      if (answer && ['A', 'B', 'C', 'D'].indexOf(answer) === -1) {
        return Promise.resolve({ ok: false, error: 'Correct answer must be A, B, C or D.' });
      }

      var payload = Object.assign({
        mock_name: opts.mockName, mock_position: opts.position,
        question: question, option_a: a, option_b: b, option_c: c, option_d: d,
        correct_answer: answer, diagram_url: opts.diagram_url || null, chapter: opts.chapter || null
      }, opts.extraFields || {});

      return fetchJson(API_BASE + opts.addEndpoint, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(payload)
      }).then(function (r) {
        if (r.res.status === 401) return { ok: false, unauthorized: true };
        if (!r.res.ok || r.data.error) return { ok: false, error: describeError(r.data, r.res.status) };
        var created = r.data.created;
        return fetchJson(API_BASE + GET_ENDPOINT + '?id=' + encodeURIComponent(created.id), { headers: authHeaders() })
          .then(function (g) {
            var row = (g.res.ok && g.data.row) ? g.data.row : created;
            return { ok: true, row: row };
          });
      }).catch(function () {
        return { ok: false, error: 'Could not reach server.' };
      });
    },

    // One shared image upload for the single diagram_url slot every unsaved card offers (the add
    // endpoint has no per-option diagram fields) -- each page writes its own onchange handler and
    // thumbnail markup around this.
    uploadDiagram: function (file) {
      return fileToBase64(file).then(function (b64) {
        return fetchJson(API_BASE + DIAGRAM_UPLOAD_ENDPOINT, {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ filename: file.name || 'image.png', data: b64, media_type: file.type || 'image/png' })
        });
      }).then(function (r) {
        if (!r.res.ok || r.data.error) return { ok: false, error: describeError(r.data, r.res.status) };
        return { ok: true, url: r.data.url };
      }).catch(function () {
        return { ok: false, error: 'Upload failed -- check connection.' };
      });
    },

    // localStorage can be full or disabled (private browsing, quota) -- every call here is
    // try/catch so a draft-persistence failure never breaks the page it's a convenience for.
    storage: {
      get: function (key) {
        try {
          var raw = localStorage.getItem(key);
          return raw ? JSON.parse(raw) : null;
        } catch (e) { return null; }
      },
      set: function (key, value) {
        try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) {}
      },
      remove: function (key) {
        try { localStorage.removeItem(key); } catch (e) {}
      }
    }
  };

  // Subject tab row (All Questions / Physics / Chemistry / Biology) shown above a mock's question
  // list -- shared by admin-pyq-preview.html's review queue and admin-pdf-review.html's scanned-
  // block list, the two surfaces that show one mock's questions split by subject. `mock` is one
  // entry from GET /admin/mock-exams-status (or null while that hasn't loaded yet / this mock has
  // no rows saved at all, in which case every count renders as 0). `activeSubject` is '' for the
  // All Questions tab, else one of mock.subject_targets' keys. onSelect(subject) fires on a click,
  // '' for All Questions.
  // Physics 1-45, Chemistry 46-90, Biology 91-180 -- the fixed layout mock exams use everywhere
  // (_mock_subject_for_position in server.py, subjectForPosition above).
  var POSITION_RANGES = { Physics: [1, 45], Chemistry: [46, 90], Biology: [91, 180] };

  // Positions this mock has no approved question at, optionally narrowed to one subject's range.
  // Pre-dates classifySubjectPositions below and is computed across every subject at once (from
  // mock.gaps), so it can't tell a position with no row at all apart from one that has another
  // subject's row sitting on it -- kept as-is since admin-pdf-review.html's own Missing positions
  // note still calls it; classifySubjectPositions is the one the Missing positions panel below uses.
  function missingPositions(mock, subject) {
    if (!mock || !mock.gaps || !mock.gaps.length) return [];
    if (!subject) return mock.gaps;
    var range = POSITION_RANGES[subject];
    if (!range) return [];
    return mock.gaps.filter(function (p) { return p >= range[0] && p <= range[1]; });
  }

  // Range-compacts a sorted list of integers into "91-180" / "5, 91-95" style text -- everywhere
  // the Missing positions panel would otherwise have to print up to 90 separate numbers.
  function compactRanges(nums) {
    if (!nums.length) return '';
    var parts = [];
    var start = nums[0], prev = nums[0];
    for (var i = 1; i <= nums.length; i++) {
      var n = nums[i];
      if (n === prev + 1) { prev = n; continue; }
      parts.push(start === prev ? String(start) : start + '-' + prev);
      start = prev = n;
    }
    return parts.join(', ');
  }

  // Per-subject classification for the Missing positions panel: tells a position with no row at
  // all apart from one that has rows of the WRONG subject sitting on it (e.g. a subject's own
  // rows saved at another subject's range), which mock.gaps/duplicate_positions can't do since
  // those are computed across every subject at once. Needs mock.rows (id/subject/position for
  // every row, any review_status -- see _mock_exam_stats in server.py); returns null if that
  // isn't present (an older cached response, or a page that hasn't been updated to read it).
  //
  //   missing     -- positions in this subject's own range with no row of this subject there,
  //                  shown ONLY when this subject's own row count is below its target (a subject
  //                  that already has enough rows, just at the wrong positions, is "misplaced"
  //                  below, not "missing" -- it has no content gap to fill) AND none of this
  //                  subject's rows are misplaced (see shortfall below for that case).
  //   shortfall   -- target minus added, never negative: the real number of questions this
  //                  subject still needs, regardless of where its existing rows sit. Once any
  //                  row is misplaced, a position in range can look empty purely because that
  //                  row is sitting elsewhere, not because the question was never added -- so
  //                  "missing" stops being a trustworthy range once misplacedCount > 0, and
  //                  this count is what callers should show instead.
  //   misplaced   -- this subject's own rows sitting outside its range.
  //   duplicates  -- positions (anywhere in the mock, any subject) used by more than one row,
  //                  where at least one of those rows belongs to this subject.
  //   extra       -- how many more rows this subject has than its target, if any.
  function classifySubjectPositions(mock, subject) {
    var range = POSITION_RANGES[subject];
    if (!mock || !range || !mock.rows) return null;
    var target = (mock.subject_targets || {})[subject] || 0;
    var added = (mock.subject_totals || {})[subject] || 0;
    var rows = mock.rows;

    var subjectRows = rows.filter(function (r) { return r.subject === subject; });
    var inRange = {};
    subjectRows.forEach(function (r) {
      if (r.position >= range[0] && r.position <= range[1]) inRange[r.position] = true;
    });

    var misplacedRows = subjectRows.filter(function (r) { return r.position < range[0] || r.position > range[1]; });

    var missing = [];
    if (misplacedRows.length === 0 && added < target) {
      for (var p = range[0]; p <= range[1]; p++) if (!inRange[p]) missing.push(p);
    }
    var shortfall = target > added ? target - added : 0;
    // Deduplicated before compacting into ranges -- two misplaced rows can share the same
    // position (that's also a duplicate, reported separately below), and compactRanges assumes
    // a strictly increasing sequence; without this, a repeated position produces a broken range
    // like "69, 69-90" instead of just "69-90".
    var misplacedPositionSet = {};
    misplacedRows.forEach(function (r) { misplacedPositionSet[r.position] = true; });
    var misplacedPositions = Object.keys(misplacedPositionSet).map(Number).sort(function (a, b) { return a - b; });

    var byPosition = {};
    rows.forEach(function (r) { (byPosition[r.position] = byPosition[r.position] || []).push(r); });
    var duplicates = Object.keys(byPosition).map(Number).filter(function (p) {
      var here = byPosition[p];
      return here.length > 1 && here.some(function (r) { return r.subject === subject; });
    }).sort(function (a, b) { return a - b; }).map(function (p) {
      return { position: p, ids: byPosition[p].map(function (r) { return r.id; }) };
    });

    return {
      missing: missing, missingText: compactRanges(missing), shortfall: shortfall,
      misplacedCount: misplacedRows.length, misplacedRangesText: compactRanges(misplacedPositions),
      expectedRangeText: range[0] + '-' + range[1],
      duplicates: duplicates,
      extra: added > target ? added - target : 0,
      ok: missing.length === 0 && misplacedRows.length === 0 && duplicates.length === 0 && added <= target
    };
  }

  // A subject with a misplaced row or a duplicate position touching it -- the small warning
  // marker on its tab header. Never fires for "missing" alone: a subject that simply doesn't
  // have enough rows yet isn't a data-integrity problem the way a misplaced/duplicate row is.
  function hasPositionWarning(mock, subject) {
    var c = classifySubjectPositions(mock, subject);
    return !!c && (c.misplacedCount > 0 || c.duplicates.length > 0);
  }

  function renderSubjectTabs(container, mock, activeSubject, onSelect) {
    if (!container) return;
    if (!mock) { container.innerHTML = ''; return; }
    var totals = mock.subject_totals || {};
    var approved = mock.subjects || {};
    var targets = mock.subject_targets || {};
    var html = '<button type="button" class="mock-subject-tab' + (activeSubject === '' ? ' active' : '') +
      '" data-subject="">All Questions</button>';
    Object.keys(targets).forEach(function (s) {
      var isActive = activeSubject === s;
      // "added" makes clear totals[s] counts rows present in the table (any review_status, not
      // yet deleted), not rows a student can actually see -- that's approved[s] alone, right
      // after it. Without the word, "3/45" used to read as "3 approved out of 45", which it never was.
      var warn = hasPositionWarning(mock, s) ? ' <span class="mock-subject-tab-warn" title="Position needs repair">!</span>' : '';
      html += '<button type="button" class="mock-subject-tab' + (isActive ? ' active' : '') + '" data-subject="' + escapeHtml(s) + '">' +
        escapeHtml(s) + ' ' + (totals[s] || 0) + ' / ' + targets[s] + ' added' +
        ' <span class="mock-subject-tab-approved">- ' + (approved[s] || 0) + ' approved</span>' + warn + '</button>';
    });
    // A row whose subject isn't exactly Physics/Chemistry/Biology (bad casing, whitespace, a typo,
    // or null) is invisible in the tabs above -- they only ever look up those 3 keys -- yet it still
    // counts toward the Mocks table's All/Approved/Pending/Rejected chips (subject-independent), so
    // silently dropping it here would make the tabs undercount what the chips show. Not clickable
    // (there's no single subject value to filter by): just a visible count so it's never lost track of.
    if (mock.unclassified_total) {
      html += '<span class="mock-subject-tab mock-subject-tab-unclassified" title="Rows whose subject is not exactly Physics, Chemistry or Biology">' +
        'Unclassified ' + mock.unclassified_total +
        ' <span class="mock-subject-tab-approved">- ' + (mock.unclassified_approved || 0) + ' approved</span></span>';
    }
    container.innerHTML = html;
    Array.prototype.forEach.call(container.querySelectorAll('[data-subject]'), function (btn) {
      btn.onclick = function () { onSelect(btn.dataset.subject); };
    });
  }

  window.MockSubjectTabs = {
    render: renderSubjectTabs,
    missingPositions: missingPositions,
    classifySubjectPositions: classifySubjectPositions,
    hasPositionWarning: hasPositionWarning,
    compactRanges: compactRanges,
    POSITION_RANGES: POSITION_RANGES
  };
})();
