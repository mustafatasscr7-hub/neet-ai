"""Static regression test for the accessibility-labelling audit (aria-label on icon-only buttons,
alt on question-related images): scans every non-admin, non-contractor student-facing .html file
plus chat.app.js (chat.html's own extracted script -- see tools/extract_chat_inline.py) for the
two patterns the audit found, and fails with the file and line of anything new.

Catches both static markup and JS template-string-built HTML (a real source-text scan, not a
rendered-DOM one), since both are in scope per the audit.

Run with: python test_a11y_labels_scan.py
Offline, no network -- reads local files only.
"""
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from conftest import assert_no_new_check_failures

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}  {detail}")


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


BASE = os.path.dirname(os.path.abspath(__file__))

# Every non-admin/-contractor student-facing page, plus chat.app.js (chat.html's own extracted
# script) and confirm-modal.js (the one other shared file that builds <button> HTML).
HTML_FILES = sorted(
    os.path.basename(f) for f in glob.glob(os.path.join(BASE, "*.html"))
    if not (os.path.basename(f).startswith("admin-") or os.path.basename(f).startswith("contractor-"))
)
JS_FILES = ["chat.app.js", "confirm-modal.js"]
ALL_FILES = HTML_FILES + JS_FILES

BUTTON_RE = re.compile(r"<button\b([^>]*)>(.*?)</button>", re.DOTALL | re.IGNORECASE)
IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]*>")

# Classes whose accessible name is set at runtime by a separate querySelector(All)+setAttribute
# call elsewhere in the same file (or i18n.js's own generic .lang-toggle handler), never present
# in the static tag itself -- confirmed by reading each: .lang-toggle (i18n.js's applyTranslations,
# `btn.setAttribute('aria-label', t('common', 'selectLanguage'))`) and .filter-caret
# (savedquestions.html, `split.querySelector('.filter-caret').setAttribute('aria-label', ...)`).
RUNTIME_LABELED_CLASSES = ("lang-toggle", "filter-caret")

# Empty in their own innerHTML template, but confirm-modal.js always sets real .textContent on
# these two (showConfirmModal/showTypedConfirmModal, both call sites) in the SAME synchronous
# tick, before the overlay is ever appended to the document -- there is no window in which an
# empty one could reach the accessibility tree. Visible text content (not aria-label) is their
# accessible name once shown, same as any other labelled button; a static scan just can't see
# text that's set by one more line a few lines down.
RUNTIME_FILLED_BUTTON_CLASSES = ("confirm-modal-cancel", "confirm-modal-ok")

NAME_ATTR_RE = re.compile(
    r"\baria-label\s*=|\baria-labelledby\s*=|\btitle\s*=|\bdata-i18n-aria-label\s*=|\bdata-i18n-title\s*=",
    re.IGNORECASE,
)
CLASS_ATTR_RE = re.compile(r"class\s*=\s*[\"']([^\"']*)[\"']", re.IGNORECASE)


def find_comment_ranges(text):
    """(start, end) spans of // line comments, /* block */ comments, and <!-- HTML --> comments,
    so a tag-shaped string used as an example inside a comment is never mistaken for real markup.
    The negative lookbehind on // avoids treating a "https://" URL as starting a line comment."""
    ranges = []
    for m in re.finditer(r"/\*.*?\*/", text, re.DOTALL):
        ranges.append((m.start(), m.end()))
    for m in re.finditer(r"(?<!:)//[^\n]*", text):
        ranges.append((m.start(), m.end()))
    for m in re.finditer(r"<!--.*?-->", text, re.DOTALL):
        ranges.append((m.start(), m.end()))
    return ranges


def in_any_range(pos, ranges):
    return any(start <= pos < end for start, end in ranges)


def line_of(offsets, pos):
    import bisect
    return bisect.bisect_right(offsets, pos)


def line_offsets(text):
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def has_announceable_text(inner):
    """True if a screen reader would have SOMETHING to announce for this button: real letter/
    digit content (any script, so Hindi text counts), or a JS template interpolation (${...}) --
    assumed to produce real text, since every one actually used in this codebase's buttons does."""
    if "${" in inner:
        return True
    stripped = TAG_RE.sub(" ", inner)
    return bool(re.search(r"[^\W_]", stripped, re.UNICODE))


def has_accessible_name(attrs):
    if NAME_ATTR_RE.search(attrs):
        return True
    cls_m = CLASS_ATTR_RE.search(attrs)
    if cls_m:
        classes = cls_m.group(1).split()
        if any(c in RUNTIME_LABELED_CLASSES for c in classes):
            return True
        # class="confirm-modal-ok danger" etc. -- concatenated in the template, so match by
        # prefix rather than an exact class token.
        if any(c.startswith(RUNTIME_FILLED_BUTTON_CLASSES) for c in classes):
            return True
    return False


def test_no_icon_only_buttons_without_accessible_name():
    print("\n# Static scan: every <button> in non-admin pages + chat.app.js/confirm-modal.js has an accessible name")
    violations = []
    for fname in ALL_FILES:
        path = os.path.join(BASE, fname)
        if not os.path.isfile(path):
            continue
        text = open(path, encoding="utf-8").read()
        comments = find_comment_ranges(text)
        offsets = line_offsets(text)
        for m in BUTTON_RE.finditer(text):
            if in_any_range(m.start(), comments):
                continue
            attrs, inner = m.group(1), m.group(2)
            if has_accessible_name(attrs) or has_announceable_text(inner):
                continue
            violations.append(f"{fname}:{line_of(offsets, m.start())}  {m.group(0)[:90]!r}")
    check("no icon-only <button> lacking an accessible name", not violations, violations)


def test_no_question_images_without_alt():
    print("\n# Static scan: every <img> in non-admin pages + chat.app.js/confirm-modal.js has an alt attribute")
    violations = []
    for fname in ALL_FILES:
        path = os.path.join(BASE, fname)
        if not os.path.isfile(path):
            continue
        text = open(path, encoding="utf-8").read()
        comments = find_comment_ranges(text)
        offsets = line_offsets(text)
        for m in IMG_RE.finditer(text):
            if in_any_range(m.start(), comments):
                continue
            tag = m.group(0)
            if re.search(r"\balt\s*=", tag, re.IGNORECASE):
                continue
            violations.append(f"{fname}:{line_of(offsets, m.start())}  {tag[:110]!r}")
    # The student's own selected-image-to-send thumbnail (chat.app.js) is a deliberate, documented
    # exception: it's the student's own attachment preview, not a question/diagram/NCERT-figure
    # image -- out of this audit's "question-related" scope (see the final report).
    allowed = {"chat.app.js:2037"}
    unexpected = [v for v in violations if not any(v.startswith(a + " ") for a in allowed)]
    check(f"no unexpected <img> without alt (allowing {sorted(allowed)})", not unexpected, unexpected)
    check("the one allowed exception is still exactly where expected (not a stale allowlist entry)",
          len(violations) - len(unexpected) == len(allowed), violations)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_no_icon_only_buttons_without_accessible_name()
    test_no_question_images_without_alt()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
