// Shared "Add question above" / "Add question below" modal for the mock exam review surfaces --
// admin-pyq-preview.html's main review queue, contractor-pdf-review.html's Needs fix queue, and
// admin-pdf-review.html's scanned-block review list. Also exports MockSubjectTabs, the subject
// tab row (All Questions / Physics / Chemistry / Biology, "N/target - M approved") those same
// pages render above whichever list they show. Both pages already define API_BASE, authHeaders(),
// escapeHtml() and fileToBase64() identically (same inclusion pattern as confirm-modal.js) -- this
// file only adds window.MockQuestionAdd and window.MockSubjectTabs, it assumes those four already
// exist on the page.
//
// Include via <script src="./mock-question-add.js"></script>, then from a button's onclick:
//   MockQuestionAdd.open({
//     mockName: 'Mock Test 3', neighborPosition: 46, direction: 'above',
//     addEndpoint: '/admin/mock-question-add',       // or '/contractor/mock-question-add'
//     extraFields: { uploader_name: currentUploaderName },  // optional, merged into the POST body
//     onSaved: function(createdRow) { loadResults(); }      // called after a successful save
//   });
(function () {
  var STYLE_ID = 'mock-question-add-styles';
  if (!document.getElementById(STYLE_ID)) {
    var style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent =
      '.mqa-overlay { position: fixed; inset: 0; background: rgba(0,0,0,0.6); z-index: 3100; display: flex; align-items: center; justify-content: center; padding: 20px; overflow-y: auto; }' +
      '.mqa-modal { background: #1a1a1a; border: 1px solid #2a2a2a; border-radius: 14px; padding: 22px; width: 520px; max-width: calc(100vw - 32px); max-height: calc(100vh - 32px); overflow-y: auto; box-shadow: 0 12px 32px rgba(0,0,0,0.5); font-family: "Inter", sans-serif; }' +
      '.mqa-title { color: #ececec; font-size: 15px; font-weight: 700; margin-bottom: 4px; }' +
      '.mqa-subtitle { color: #888; font-size: 12px; margin-bottom: 16px; }' +
      '.mqa-field { margin-bottom: 12px; }' +
      '.mqa-field label { display: block; font-size: 11px; color: #999; margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.3px; }' +
      // Lets a field's "∑ Formula" button sit on the same line as its label, right-aligned --
      // same layout admin-pdf-review.html/admin-pyq-preview.html/contractor-pdf-review.html
      // already use for their own formula buttons (.q-field-label-row/.q-edit-label-row), just
      // scoped under this file's own class since those three pages don't share one class name.
      '.mqa-field-label-row { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }' +
      '.mqa-field-label-row label { margin-bottom: 0; }' +
      '.mqa-field input[type=text], .mqa-field input[type=number], .mqa-field textarea, .mqa-field select { width: 100%; box-sizing: border-box; background: #0d0d0d; border: 1px solid #2a2a2a; border-radius: 8px; padding: 8px 10px; color: #ececec; font-size: 13px; font-family: "Inter", sans-serif; outline: none; }' +
      '.mqa-field input:focus, .mqa-field textarea:focus, .mqa-field select:focus { border-color: #4f8ef7; }' +
      '.mqa-row { display: flex; gap: 12px; }' +
      '.mqa-row > .mqa-field { flex: 1; }' +
      '.mqa-readonly { padding: 8px 10px; font-size: 13px; color: #ccc; }' +
      '.mqa-hint { font-size: 11px; color: #888; margin-top: 4px; line-height: 1.5; }' +
      '.mqa-hint.taken { color: #f59e0b; }' +
      '.mqa-options { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }' +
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
      '.mqa-toast { position: fixed; bottom: 20px; right: 20px; z-index: 3200; background: #1a1a1a; border: 1px solid #4f8ef7; border-radius: 10px; padding: 12px 14px; max-width: 360px; box-shadow: 0 8px 24px rgba(0,0,0,0.5); font-family: "Inter", sans-serif; display: flex; gap: 10px; align-items: flex-start; }' +
      '.mqa-toast-text { font-size: 12px; color: #ececec; line-height: 1.5; }' +
      '.mqa-toast-text b { color: #4f8ef7; }' +
      '.mqa-toast-close { background: transparent; border: none; color: #888; font-size: 16px; line-height: 1; cursor: pointer; padding: 0; }' +
      '.mqa-toast-close:hover { color: #ccc; }' +
      'body.light-mode .mqa-modal { background: #ffffff !important; border-color: #e3e3ea !important; }' +
      'body.light-mode .mqa-title, body.light-mode .mqa-readonly { color: #16161d !important; }' +
      'body.light-mode .mqa-field input, body.light-mode .mqa-field textarea, body.light-mode .mqa-field select { background: #f6f6f9 !important; border-color: #d5d5dd !important; color: #16161d !important; }' +
      'body.light-mode .mqa-toast { background: #ffffff !important; }' +
      'body.light-mode .mqa-toast-text { color: #16161d !important; }';
    document.head.appendChild(style);
  }

  var GET_ENDPOINT = '/admin/mock-question-get';

  // Stays on screen until the viewer dismisses it or starts another add (the next MockQuestionAdd.
  // open() call clears whatever toast is still showing) -- the old 700ms auto-hide inside the modal
  // itself was too easy to miss, especially under a status-scoped queue where the new row doesn't
  // even land in the visible list (see insertAddedMockQuestion/insertAddedFixRow's own comments).
  function showSavedToast(row) {
    var existing = document.getElementById('mqaToast');
    if (existing) existing.remove();
    var words = (row.question || '').trim().split(/\s+/).slice(0, 10).join(' ');
    var toast = document.createElement('div');
    toast.id = 'mqaToast';
    toast.className = 'mqa-toast';
    toast.innerHTML =
      '<div class="mqa-toast-text">Saved question <b>' + row.mock_position + '</b> (' + escapeHtml(row.subject || '') + '): ' +
      '"' + escapeHtml(words) + (words.length < (row.question || '').trim().length ? '...' : '') + '"</div>' +
      '<button type="button" class="mqa-toast-close" aria-label="Dismiss">&times;</button>';
    toast.querySelector('.mqa-toast-close').onclick = function () { toast.remove(); };
    document.body.appendChild(toast);
  }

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
    open: function (opts) {
      // "The next action" (per showSavedToast's own comment) starts here -- opening another add
      // clears whatever saved-toast is still showing from a previous one.
      var prevToast = document.getElementById('mqaToast');
      if (prevToast) prevToast.remove();

      var mockName = opts.mockName;
      var direction = opts.direction === 'above' ? 'above' : 'below';
      var neighborPosition = opts.neighborPosition;
      var addEndpoint = opts.addEndpoint;
      var positionsEndpoint = opts.positionsEndpoint || DEFAULT_POSITIONS_ENDPOINT;
      var extraFields = opts.extraFields || {};
      var onSaved = opts.onSaved || function () {};

      var candidate = direction === 'above' ? neighborPosition - 1 : neighborPosition + 1;
      var diagramUrl = null;
      var positionsUsed = [];
      var positionsFree = [];
      // Guards the Save click itself, not just the button's disabled state -- a second click
      // already queued before the first click's synchronous saveBtn.disabled=true takes effect
      // would otherwise still run this handler and double-POST, creating a duplicate row.
      var saving = false;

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
          '<div class="mqa-field"><div class="mqa-field-label-row"><label>Question</label><button type="button" class="formula-btn" onclick="openFormulaEditor(\'mqaQuestion\')">∑ Formula</button></div><textarea id="mqaQuestion" rows="3"></textarea></div>' +
          '<div class="mqa-options">' +
            '<div class="mqa-field"><div class="mqa-field-label-row"><label>Option A</label><button type="button" class="formula-btn" onclick="openFormulaEditor(\'mqaOptionA\')">∑ Formula</button></div><input type="text" id="mqaOptionA" /></div>' +
            '<div class="mqa-field"><div class="mqa-field-label-row"><label>Option B</label><button type="button" class="formula-btn" onclick="openFormulaEditor(\'mqaOptionB\')">∑ Formula</button></div><input type="text" id="mqaOptionB" /></div>' +
            '<div class="mqa-field"><div class="mqa-field-label-row"><label>Option C</label><button type="button" class="formula-btn" onclick="openFormulaEditor(\'mqaOptionC\')">∑ Formula</button></div><input type="text" id="mqaOptionC" /></div>' +
            '<div class="mqa-field"><div class="mqa-field-label-row"><label>Option D</label><button type="button" class="formula-btn" onclick="openFormulaEditor(\'mqaOptionD\')">∑ Formula</button></div><input type="text" id="mqaOptionD" /></div>' +
          '</div>' +
          '<div class="mqa-field" style="max-width:160px;"><label>Correct answer</label>' +
            '<select id="mqaAnswer"><option value="">-</option><option value="A">A</option><option value="B">B</option><option value="C">C</option><option value="D">D</option></select></div>' +
          '<div class="mqa-field"><label>Image (optional -- diagram or math crop)</label>' +
            '<div class="mqa-image-row" id="mqaImageRow"><input type="file" accept="image/*" id="mqaImageFile" /></div>' +
            '<div class="mqa-hint" id="mqaImageStatus"></div></div>' +
          '<div class="mqa-error" id="mqaError"></div>' +
          '<div class="mqa-actions">' +
            '<button type="button" class="mqa-cancel" id="mqaCancel">Cancel</button>' +
            '<button type="button" class="mqa-save" id="mqaSave">Add question</button>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);

      var positionInput = overlay.querySelector('#mqaPosition');
      var subjectEl = overlay.querySelector('#mqaSubject');
      var hintEl = overlay.querySelector('#mqaPositionHint');
      var errorEl = overlay.querySelector('#mqaError');
      var saveBtn = overlay.querySelector('#mqaSave');
      var imageStatusEl = overlay.querySelector('#mqaImageStatus');
      var imageRow = overlay.querySelector('#mqaImageRow');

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

      function wireImageInput() {
        var fileInput = imageRow.querySelector('#mqaImageFile');
        if (fileInput) fileInput.addEventListener('change', onImageFileChange);
      }

      function onImageFileChange(e) {
        var file = e.target.files && e.target.files[0];
        if (!file) return;
        imageStatusEl.textContent = 'Uploading...';
        fileToBase64(file).then(function (b64) {
          return fetchJson(API_BASE + DIAGRAM_UPLOAD_ENDPOINT, {
            method: 'POST',
            headers: authHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({ filename: file.name || 'image.png', data: b64, media_type: file.type || 'image/png' })
          });
        }).then(function (r) {
          if (!r.res.ok || r.data.error) {
            imageStatusEl.textContent = 'Upload failed: ' + describeError(r.data, r.res.status);
            return;
          }
          diagramUrl = r.data.url;
          imageStatusEl.textContent = '';
          renderImageRow();
        }).catch(function () {
          imageStatusEl.textContent = 'Upload failed -- check connection.';
        });
      }

      function renderImageRow() {
        if (diagramUrl) {
          imageRow.innerHTML = '<img src="' + escapeHtml(diagramUrl) + '" alt=""><button type="button" class="mqa-remove-img" id="mqaRemoveImg">Remove</button>';
          imageRow.querySelector('#mqaRemoveImg').onclick = function () { diagramUrl = null; renderImageRow(); };
        } else {
          imageRow.innerHTML = '<input type="file" accept="image/*" id="mqaImageFile" />';
          wireImageInput();
        }
      }

      wireImageInput();

      function closeModal() {
        overlay.remove();
        document.removeEventListener('keydown', onKeydown);
      }
      function onKeydown(e) { if (e.key === 'Escape') closeModal(); }
      document.addEventListener('keydown', onKeydown);
      overlay.addEventListener('mousedown', function (e) { if (e.target === overlay) closeModal(); });
      overlay.querySelector('#mqaCancel').onclick = closeModal;

      overlay.querySelector('#mqaSave').onclick = function () {
        if (saving) return;
        errorEl.textContent = '';
        var position = parseInt(positionInput.value, 10);
        var question = overlay.querySelector('#mqaQuestion').value.trim();
        var a = overlay.querySelector('#mqaOptionA').value.trim();
        var b = overlay.querySelector('#mqaOptionB').value.trim();
        var c = overlay.querySelector('#mqaOptionC').value.trim();
        var d = overlay.querySelector('#mqaOptionD').value.trim();
        var answer = overlay.querySelector('#mqaAnswer').value;

        if (!position || position < 1 || position > 180) { errorEl.textContent = 'Choose a position between 1 and 180.'; return; }
        if (positionsUsed.indexOf(position) !== -1) { errorEl.textContent = 'Position ' + position + ' is already used in this mock. Free positions: ' + formatPositionList(positionsFree); return; }
        if (!question) { errorEl.textContent = 'Question text is required.'; return; }
        var options = [a, b, c, d];
        if (options.some(function (o) { return !o; })) { errorEl.textContent = 'All four options are required.'; return; }
        if (new Set(options).size < 4) { errorEl.textContent = 'Options must be different from each other.'; return; }
        if (!answer) { errorEl.textContent = 'Choose the correct answer.'; return; }

        saving = true;
        saveBtn.disabled = true;
        saveBtn.textContent = 'Adding...';
        var payload = Object.assign({
          mock_name: mockName, mock_position: position,
          question: question, option_a: a, option_b: b, option_c: c, option_d: d,
          correct_answer: answer, diagram_url: diagramUrl
        }, extraFields);
        fetchJson(API_BASE + addEndpoint, {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify(payload)
        }).then(function (r) {
          if (r.res.status === 401) { closeModal(); return; }
          if (!r.res.ok || r.data.error) {
            saving = false;
            errorEl.className = 'mqa-error';
            errorEl.textContent = describeError(r.data, r.res.status);
            saveBtn.disabled = false;
            saveBtn.textContent = 'Add question';
            return;
          }
          // The row is saved at this point -- always review_status "pending", regardless of
          // whatever status the surrounding page's list is currently scoped to (the main review
          // queue's own status filter, or the Needs-fix queue, which only ever shows needs_fix
          // rows). A plain refresh under an unrelated scope silently filters the new row right
          // back out, which reads exactly like Save did nothing. showSavedToast's persistent
          // toast is the one place guaranteed to show regardless of that, so a save is never
          // silent -- it does not auto-hide, see its own comment for why.
          var created = r.data.created;
          saveBtn.textContent = 'Added';
          errorEl.className = 'mqa-error mqa-success';
          errorEl.textContent = 'Added as question ' + created.mock_position + '. Opening it...';
          // Never render the card straight from this POST response -- re-fetch it by id so the
          // card the viewer sees always comes from a confirmed server read. addEndpoint already
          // returns the full row (return=representation), so this is deliberately redundant on
          // the happy path; it is what actually catches the add endpoint ever becoming partial
          // in the future, which a direct render from `created` alone could not.
          fetchJson(API_BASE + GET_ENDPOINT + '?id=' + encodeURIComponent(created.id), { headers: authHeaders() })
            .then(function (g) {
              var row = (g.res.ok && g.data.row) ? g.data.row : created;
              closeModal();
              showSavedToast(row);
              onSaved(row);
            });
        }).catch(function () {
          saving = false;
          errorEl.textContent = 'Could not reach server.';
          saveBtn.disabled = false;
          saveBtn.textContent = 'Add question';
        });
      };
    }
  };

  // Subject tab row (All Questions / Physics / Chemistry / Biology) shown above a mock's question
  // list -- shared by admin-pyq-preview.html's review queue and admin-pdf-review.html's scanned-
  // block list, the two surfaces that show one mock's questions split by subject. `mock` is one
  // entry from GET /admin/mock-exams-status (or null while that hasn't loaded yet / this mock has
  // no rows saved at all, in which case every count renders as 0). `activeSubject` is '' for the
  // All Questions tab, else one of mock.subject_targets' keys. onSelect(subject) fires on a click,
  // '' for All Questions.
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
      html += '<button type="button" class="mock-subject-tab' + (isActive ? ' active' : '') + '" data-subject="' + escapeHtml(s) + '">' +
        escapeHtml(s) + ' ' + (totals[s] || 0) + '/' + targets[s] +
        ' <span class="mock-subject-tab-approved">- ' + (approved[s] || 0) + ' approved</span></button>';
    });
    container.innerHTML = html;
    Array.prototype.forEach.call(container.querySelectorAll('[data-subject]'), function (btn) {
      btn.onclick = function () { onSelect(btn.dataset.subject); };
    });
  }

  // Physics 1-45, Chemistry 46-90, Biology 91-180 -- the fixed layout mock exams use everywhere
  // (_mock_subject_for_position in server.py, subjectForPosition above). Positions this mock has
  // no approved question at, optionally narrowed to one subject's range.
  var POSITION_RANGES = { Physics: [1, 45], Chemistry: [46, 90], Biology: [91, 180] };

  function missingPositions(mock, subject) {
    if (!mock || !mock.gaps || !mock.gaps.length) return [];
    if (!subject) return mock.gaps;
    var range = POSITION_RANGES[subject];
    if (!range) return [];
    return mock.gaps.filter(function (p) { return p >= range[0] && p <= range[1]; });
  }

  window.MockSubjectTabs = {
    render: renderSubjectTabs,
    missingPositions: missingPositions,
    POSITION_RANGES: POSITION_RANGES
  };
})();
