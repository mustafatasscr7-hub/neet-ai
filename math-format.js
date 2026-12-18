// Shared LaTeX pre-processing applied right before every katex.renderToString call, site-wide.
// Single source of truth so a fix here (or a future one) never needs copy-pasting into the ~13
// pages that each have their own renderMathInText/parseWithMath implementation.

// Two adjacent \frac{...}{...} blocks with nothing between them (no \times, \cdot, or existing
// space) render pressed together in KaTeX, unlike standard textbook typesetting which shows a
// small gap between two multiplied fraction terms (e.g. \frac{1}{4\pi\varepsilon_0}\frac{2q}{L}).
// Each argument group tolerates one level of nested braces (\sqrt{5}, \varepsilon_{0}, v_{0}^{2})
// so it still matches real-world questions, without trying to fully balance arbitrarily nested
// LaTeX -- deeper nesting (e.g. a \frac inside a \frac's own argument) falls back to no-op rather
// than mis-spacing anything.
const FRAC_ARG = String.raw`(?:[^{}]|\{[^{}]*\})*`;
const ADJACENT_FRAC_RE = new RegExp(String.raw`(\\frac\{${FRAC_ARG}\}\{${FRAC_ARG}\})(?=\\frac)`, 'g');

function addFracSpacing(latex) {
  if (!latex) return latex;
  return latex.replace(ADJACENT_FRAC_RE, '$1\\,');
}

// ---------------------------------------------------------------------------------------
// Delimiter repair -- fixes a question/option text blob whose $ / $$ math delimiters got
// scrambled, e.g. by a scan pass that wrapped each visual line of one multi-line LaTeX
// expression (a basicity-ordering \begin{array} of several compounds, one line per compound)
// in its own $...$ instead of leaving the whole thing as one block. That leaves a stray single
// "$" where a "$$" should be at the boundary between two such lines, which breaks the ordinary
// $$...$$ / $...$ -> KaTeX two-pass replace every page below already does. Python port in
// question_math_repair.py runs the identical rule server-side (save time + the scan script),
// so a row never renders differently depending on which of the two ever touched it last.
const _MF_DISPLAY_RE = /\$\$([^$]+)\$\$/g;
const _MF_INLINE_RE = /\$([^$\n]+)\$/g;
const _MF_ENV_RE = /\\begin\{[a-zA-Z*]+\}/;

function _mfLeftoverDollarCount(paragraph) {
  const afterDisplay = paragraph.replace(_MF_DISPLAY_RE, '');
  const afterInline = afterDisplay.replace(_MF_INLINE_RE, '');
  return (afterInline.match(/\$/g) || []).length;
}

function _mfRepairParagraph(paragraph) {
  const trimmed = paragraph.trim();
  if (!trimmed || trimmed.indexOf('$') === -1) return paragraph;

  const hasEnvironment = _MF_ENV_RE.test(trimmed);
  const leadMatch = trimmed.match(/^\${1,2}/);
  const tailMatch = trimmed.match(/\${1,2}$/);
  const leadLen = leadMatch ? leadMatch[0].length : 0;
  const tailLen = tailMatch ? tailMatch[0].length : 0;
  if (leadLen === 0 || tailLen === 0) return paragraph; // not a single $-wrapped block

  const alreadyClean = _mfLeftoverDollarCount(trimmed) === 0;
  if (alreadyClean && !hasEnvironment && leadLen === tailLen) return paragraph; // nothing to fix

  const innerStart = leadLen, innerEnd = trimmed.length - tailLen;
  if (innerEnd <= innerStart) return paragraph;
  let inner = trimmed.slice(innerStart, innerEnd);
  // e.g. "$a$ text $$b$$" -- two separate already-valid spans, not one broken one.
  if (inner.indexOf('$') !== -1) return paragraph;

  const opens = (inner.match(/\{/g) || []).length;
  const closes = (inner.match(/\}/g) || []).length;
  if (opens > closes) inner += '}'.repeat(opens - closes);
  else if (closes > opens) inner = '{'.repeat(closes - opens) + inner;

  const wrap = (hasEnvironment || leadLen === 2 || tailLen === 2) ? '$$' : '$';
  return wrap + inner + wrap;
}

// Repairs `text` paragraph by paragraph (split on blank lines) and rejoins -- a no-op for text
// with no "$" at all, and for any paragraph that's already one well-formed math span with no
// \begin{...} environment to promote to display mode. The blank-line separators themselves
// (captured, not just split on) are passed through byte-for-byte so a row with nothing to
// repair comes back identical, not just equivalent. Call this before the usual $$.../$...
// -> KaTeX replace, and before any marker-based (Match-List/Assertion-Reason/Sequence) split.
function repairMathDelimiters(text) {
  if (!text || text.indexOf('$') === -1) return text;
  return text.split(/(\n{2,})/).map((piece, i) => i % 2 === 0 ? _mfRepairParagraph(piece) : piece).join('');
}

// Same-length placeholder mask over \begin{X}...\end{X} and $...$/$$...$$ spans, for a
// sequence-list/answer-step marker scan that must never mistake a row label living inside a
// formula (e.g. "(I)", "(II)"... naming each compound inside a basicity-ordering \begin{array})
// for the start of a real multi-step answer list. Length-preserving, so match indices found
// against the masked text still point into the original, untouched text.
function maskLatexSpans(text) {
  if (!text) return text;
  let out = text.replace(/\\begin\{([a-zA-Z*]+)\}[\s\S]*?\\end\{\1\}/g, m => ' '.repeat(m.length));
  out = out.replace(/\$\$[^$]*\$\$/g, m => ' '.repeat(m.length));
  out = out.replace(/\$[^$\n]*\$/g, m => ' '.repeat(m.length));
  return out;
}

// Best-effort plain-text fallback for a math segment KaTeX couldn't render at all -- strips
// LaTeX command noise so a parse failure shows readable text instead of a raw, broken-looking
// string full of backslashes and braces (and is never re-interpreted by a markdown pass, since
// callers escape this before inserting it into HTML).
function mathFallbackText(latex) {
  if (!latex) return '';
  return latex
    .replace(/\\(mathrm|mathbf|mathit|text|textbf|textit)\{([^{}]*)\}/g, '$2')
    .replace(/\\begin\{[a-zA-Z*]+\}|\\end\{[a-zA-Z*]+\}/g, '')
    .replace(/\\\\/g, ' ')
    .replace(/[\\{}]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}
