"""Repairs a question/option text blob whose $ / $$ math delimiters got scrambled, e.g. by a
scan pass that wrapped each visual line of a multi-line LaTeX expression (like a basicity-
ordering \\begin{array} of several compounds) in its own $...$ instead of leaving the whole
thing as one block -- this leaves a stray single "$" where a "$$" should be at the boundary
between two such lines, which breaks the ordinary $$...$$ / $...$ -> KaTeX regex both
math-format.js's JS port and every page's own render pass apply afterwards.

Python port of math-format.js's repairMathDelimiters/maskLatexSpans so the same rule runs at
save time (server.py) and in the read-only/--apply scan script, not just in the browser.
Pure string in, string out -- no HTML, no KaTeX; never touches a paragraph that doesn't open
AND close with its own $ or $$, so plain prose with a normal inline "$x$" mid-sentence is
untouched, same guarantee the JS version gives.
"""
import re

_DISPLAY_RE = re.compile(r"\$\$([^$]+)\$\$")
_INLINE_RE = re.compile(r"\$([^$\n]+)\$")
_ENV_RE = re.compile(r"\\begin\{[a-zA-Z*]+\}")
_LEAD_RE = re.compile(r"^\${1,2}")
_TAIL_RE = re.compile(r"\${1,2}$")
_ENV_BLOCK_RE = re.compile(r"\\begin\{([a-zA-Z*]+)\}[\s\S]*?\\end\{\1\}")


def mask_latex_spans(text: str) -> str:
    """Same-length placeholder mask over \\begin{X}...\\end{X} and $...$/$$...$$ spans, for
    callers (e.g. a sequence-list/answer-step marker scan) that must never mistake a label
    living inside a formula for real prose structure. Length-preserving so match indices found
    against the masked text still point into the original."""
    if not text:
        return text
    out = _ENV_BLOCK_RE.sub(lambda m: " " * len(m.group(0)), text)
    out = re.sub(r"\$\$[^$]*\$\$", lambda m: " " * len(m.group(0)), out)
    out = re.sub(r"\$[^$\n]*\$", lambda m: " " * len(m.group(0)), out)
    return out


def _leftover_dollar_count(paragraph: str) -> int:
    after_display = _DISPLAY_RE.sub("", paragraph)
    after_inline = _INLINE_RE.sub("", after_display)
    return after_inline.count("$")


def _repair_paragraph(paragraph: str) -> str:
    trimmed = paragraph.strip()
    if not trimmed or "$" not in trimmed:
        return paragraph

    has_environment = bool(_ENV_RE.search(trimmed))
    lead_match = _LEAD_RE.match(trimmed)
    tail_match = _TAIL_RE.search(trimmed)
    lead_len = len(lead_match.group(0)) if lead_match else 0
    tail_len = len(tail_match.group(0)) if tail_match else 0
    if lead_len == 0 or tail_len == 0:
        return paragraph  # not a single $-wrapped block -- leave inline math to the normal pass

    already_clean = _leftover_dollar_count(trimmed) == 0
    if already_clean and not has_environment and lead_len == tail_len:
        return paragraph  # nothing to fix

    inner_start, inner_end = lead_len, len(trimmed) - tail_len
    if inner_end <= inner_start:
        return paragraph
    inner = trimmed[inner_start:inner_end]
    if "$" in inner:
        # e.g. "$a$ text $$b$$" -- two separate already-valid spans, not one broken one.
        return paragraph

    opens, closes = inner.count("{"), inner.count("}")
    if opens > closes:
        inner += "}" * (opens - closes)
    elif closes > opens:
        inner = "{" * (closes - opens) + inner

    wrap = "$$" if (has_environment or lead_len == 2 or tail_len == 2) else "$"
    return wrap + inner + wrap


def repair_math_delimiters(text: str) -> str:
    """Repairs `text` paragraph by paragraph (split on blank lines) and rejoins. A no-op for
    text with no "$" at all, and for any paragraph that was already a single well-formed math
    span with no \\begin{...} environment to promote -- the blank-line separators themselves
    (captured, not just split on) are passed through byte-for-byte so a row with nothing to
    repair comes back identical, not just equivalent."""
    if not text or "$" not in text:
        return text
    pieces = re.split(r"(\n{2,})", text)
    return "".join(_repair_paragraph(p) if i % 2 == 0 else p for i, p in enumerate(pieces))


def has_unbalanced_math(text: str) -> bool:
    """True if `text` (as currently stored) has a leftover stray $ in some paragraph, or an
    unbalanced brace count inside a complete $.../$$...$$ match -- i.e. repair_math_delimiters
    would actually change it. Used by the read-only scan to count affected rows without ever
    printing question text."""
    if not text or "$" not in text:
        return False
    return repair_math_delimiters(text) != text


# ---------------------------------------------------------------------------------------------
# Whole-stem OCR math-wrap repair (2026-12-31 Thermodynamics batch, PYQ upload/scan path).
#
# A SEPARATE failure from the mismatched-delimiter bug above: the scan/OCR extraction step
# occasionally misreads an entire question STEM as one big formula and emits it wrapped in
# $$...$$, with every word run together -- e.g. a real saved row:
#   $$Anidealgasundergoingadiabaticchangehasthefollowingpressure-temperaturerelationship$$
# repair_math_delimiters above is a deliberate no-op on this shape: the $$ pair is already
# well-formed (equal lead/tail length, no leftover $, no \begin{...}), so as far as that
# function's own contract is concerned there is nothing broken to fix -- it only repairs
# MISMATCHED delimiters, never judges whether the content inside a clean pair actually belongs
# there.
#
# A genuine NEET question stem is never legitimately ALL math (there is always at least some
# surrounding English framing the question), so a whole-stem $$ wrap is always safe to peel off.
# The lost word-spacing itself is a different matter: there's no reliable way to guess where 80
# run-together characters' word breaks used to be (the codebase's own attempt at this kind of
# guess, contractor-pdf-review.html's dictionary word-segmenter, deliberately "fails closed" --
# see WORD_SEGMENTATION_DICTIONARY's own comment -- rather than risk a wrong split), so that part
# is left for a human, flagged rather than guessed at.
_WHITESPACE_RE = re.compile(r"\s")
LONG_NO_SPACE_RUN_LENGTH = 35


def _longest_no_space_run(text: str) -> int:
    return max((len(run) for run in _WHITESPACE_RE.split(text)), default=0)


def stem_has_ocr_math_wrap_issue(text) -> bool:
    """True if `text` (a pyq.question stem) shows the "OCR treated the whole stem as one
    formula" pattern: wholly wrapped in $$...$$, or containing a run of LONG_NO_SPACE_RUN_LENGTH+
    non-space characters anywhere. Used both by repair_stem_math_wrap at save time and by the
    read-only /admin/pyq-stem-check-count endpoint (no stored flag -- always recomputed from the
    text actually on the row, so there's no schema change and nothing to keep in sync)."""
    if not isinstance(text, str) or not text:
        return False
    t = text.strip()
    if len(t) > 4 and t.startswith("$$") and t.endswith("$$") and "$" not in t[2:-2]:
        return True
    return _longest_no_space_run(text) >= LONG_NO_SPACE_RUN_LENGTH


def repair_stem_math_wrap(text):
    """Best-effort, save-time repair for the pattern stem_has_ocr_math_wrap_issue flags. Returns
    (text_to_save, needs_check):
    - Not wholly $$-wrapped and no long no-space run: unchanged, needs_check False.
    - Wholly $$-wrapped (and that's an unambiguous single span -- no stray "$" inside, same
      "two separate spans" guard _repair_paragraph above uses) with no long no-space run once
      unwrapped: the wrapper is peeled off (deterministic, always safe for a question stem) and
      needs_check is False.
    - A long no-space run survives either way (with or without a wrapper to peel): returned
      completely UNCHANGED -- never a half-fixed guess -- with needs_check True, so a human fixes
      it directly, the same way this batch was repaired by hand."""
    if not isinstance(text, str) or not text:
        return text, False
    t = text.strip()
    unwrapped = t
    if len(t) > 4 and t.startswith("$$") and t.endswith("$$"):
        inner = t[2:-2]
        if "$" not in inner:
            unwrapped = inner.strip()
    if _longest_no_space_run(unwrapped) >= LONG_NO_SPACE_RUN_LENGTH:
        return text, True
    if unwrapped != text:
        return unwrapped, False
    return text, False


# ---------------------------------------------------------------------------------------------
# Leaked AI-generation artifacts (2026-12-31 audit): a citation marker like "[cite: 18]" (from a
# retrieval/grounding tool) or a stray triple-backtick code fence, neither of which has any place
# in a question or option -- including inside a $$...$$/$...$ math span, since neither is
# legitimate math notation either. A real example seen in the data: an option stored as
#   $$Internal energy\n```[cite: 18]$$
# Unlike repair_stem_math_wrap above, this never leaves the text unchanged and flags it instead --
# removing an artifact that so plainly doesn't belong is always safe and always complete, there's
# no "can't tell where it should go" ambiguity the way lost word-spacing has.
# Covers both marker shapes Gemini's grounding emits: "[cite: 18]"/"[cite: 3, 4]" (with a colon
# and an id list) and the colon-less "[cite_start]" that can precede a cited span -- the
# "_start" branch is literal so it never swallows an unrelated "[citeword]"-shaped bracket.
_AI_CITE_RE = re.compile(r"\[cite(?::\s*[^\]]*|_start)\]", re.IGNORECASE)
_AI_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9]*")
_TRAILING_WS_BEFORE_DOLLAR_RE = re.compile(r"[ \t\n]+(\${1,2})$")
_LEADING_WS_AFTER_DOLLAR_RE = re.compile(r"^(\${1,2})[ \t\n]+")


def has_ai_leak_artifacts(text) -> bool:
    """True if `text` still contains a leaked citation marker or code fence -- used both before
    strip_ai_leak_artifacts (to decide whether there's anything to clean) and by the read-only
    "Check text" pill (_pyq_basic_warnings) to flag a row that still has one, whatever the reason."""
    if not isinstance(text, str) or not text:
        return False
    return bool(_AI_CITE_RE.search(text) or _AI_CODE_FENCE_RE.search(text))


def strip_ai_leak_artifacts(text):
    """Removes every citation marker and code fence from `text`, then tidies the whitespace an
    artifact removal typically leaves behind right where it sat (a blank line, or dangling
    whitespace butted up against a math delimiter) -- never touches whitespace anywhere else in
    the text. A no-op, returning `text` unchanged, when neither pattern is present."""
    if not has_ai_leak_artifacts(text):
        return text
    cleaned = _AI_CITE_RE.sub("", text)
    cleaned = _AI_CODE_FENCE_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n[ \t\n]*\n", "\n", cleaned)
    # A citation often sat directly before the sentence's own closing punctuation (e.g. "energy
    # [cite: 1]?" -> "energy ?") -- closed up the same way as the math-delimiter cases above.
    cleaned = re.sub(r"[ \t]+([?.,;:!])", r"\1", cleaned)
    cleaned = _TRAILING_WS_BEFORE_DOLLAR_RE.sub(r"\1", cleaned)
    cleaned = _LEADING_WS_AFTER_DOLLAR_RE.sub(r"\1", cleaned)
    return cleaned.strip()
