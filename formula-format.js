// Shared smart-formula engine for the admin content text box (the editor with the "Format
// formula" button) -- used by admin-ncert-content.html's Formula keyboard and, for the plain-text
// (non-math-mode) parts of a question/option box, by admin-pdf-review.html and
// contractor-pdf-review.html. One detection core so a rule fixed here never needs copy-pasting.
//
// Output representation: plain Unicode subscript/superscript characters only, never LaTeX --
// this already renders correctly everywhere this text is shown (chat.html and the mobile
// renderer display NCERT/plain-text content as-is; a $...$/$$...$$ span, where one already
// exists on a PYQ/mock page, is left completely alone by ffSplitMathSpans below, since that span
// already renders correctly as LaTeX and mixing a literal Unicode subscript into math mode would
// not parse as TeX). Windows renders every character used here (Segoe UI/Arial cover Latin
// super/subscripts, Greek letters and the operator block) -- no private-use or combining forms.
//
// Detection is conservative by construction, not by a denylist of words: every rule requires an
// explicit, unambiguous cue -- a real element-symbol grammar (case-sensitive, longest-match
// first, so "Co" (cobalt) and "CO" (carbon + oxygen) are never confused), a literal digit/charge/
// caret/arrow/dot the admin actually typed, or a physically-checked isotope mass number -- so an
// ordinary word is rejected by the grammar itself rather than by name (see test file for the full
// "He/No/It/I/A/As/In/Co" etc. case list). A single-element token with a bare subscript digit
// (e.g. "B12", "D3", "K2" -- vitamin/grade-style labels, not chemistry) is also left alone unless
// a neighboring formula, ion, or reaction arrow/plus makes it unambiguous; common real diatomic
// molecules (O2, N2, H2, Cl2, F2, Br2, I2, P4, S8) are allowed on their own since no English usage
// collides with them. Every rule only ever inserts Unicode marks or substitutes one explicit ASCII
// marker (->, =>, <->, <=>, ^, "N x 10^M", "<number> deg") for its canonical form -- never deletes
// or rewrites a letter -- so running it twice is always a no-op (the ASCII triggers are consumed
// the first time and never reappear).
'use strict';

var FF_SUB_DIGIT_MAP = { '0': '\u2080', '1': '\u2081', '2': '\u2082', '3': '\u2083', '4': '\u2084', '5': '\u2085', '6': '\u2086', '7': '\u2087', '8': '\u2088', '9': '\u2089', '+': '\u208a', '-': '\u208b' };
var FF_SUP_DIGIT_MAP = { '0': '\u2070', '1': '\u00b9', '2': '\u00b2', '3': '\u00b3', '4': '\u2074', '5': '\u2075', '6': '\u2076', '7': '\u2077', '8': '\u2078', '9': '\u2079', '+': '\u207a', '-': '\u207b' };
var FF_SUB_REV_MAP = { '\u2080': '0', '\u2081': '1', '\u2082': '2', '\u2083': '3', '\u2084': '4', '\u2085': '5', '\u2086': '6', '\u2087': '7', '\u2088': '8', '\u2089': '9', '\u208a': '+', '\u208b': '-' };
var FF_SUP_REV_MAP = { '\u2070': '0', '\u00b9': '1', '\u00b2': '2', '\u00b3': '3', '\u2074': '4', '\u2075': '5', '\u2076': '6', '\u2077': '7', '\u2078': '8', '\u2079': '9', '\u207a': '+', '\u207b': '-' };

function ffMapChars(text, map) {
  var out = '';
  for (var i = 0; i < text.length; i++) out += map[text[i]] || text[i];
  return out;
}

// Standard 118-element table with atomic numbers, used both to recognize a symbol at all and (for
// isotopes) to sanity-check a mass number against it. Matching is case-sensitive and whole-symbol
// (the grammar below never tries a 2-letter symbol with the wrong case pattern), which is what
// keeps "Co" (cobalt) distinct from "CO" (carbon monoxide, i.e. the two 1-letter symbols C and O).
var FF_ELEMENTS = {
  H: 1, He: 2, Li: 3, Be: 4, B: 5, C: 6, N: 7, O: 8, F: 9, Ne: 10,
  Na: 11, Mg: 12, Al: 13, Si: 14, P: 15, S: 16, Cl: 17, Ar: 18, K: 19, Ca: 20,
  Sc: 21, Ti: 22, V: 23, Cr: 24, Mn: 25, Fe: 26, Co: 27, Ni: 28, Cu: 29, Zn: 30,
  Ga: 31, Ge: 32, As: 33, Se: 34, Br: 35, Kr: 36, Rb: 37, Sr: 38, Y: 39, Zr: 40,
  Nb: 41, Mo: 42, Tc: 43, Ru: 44, Rh: 45, Pd: 46, Ag: 47, Cd: 48, In: 49, Sn: 50,
  Sb: 51, Te: 52, I: 53, Xe: 54, Cs: 55, Ba: 56, La: 57, Ce: 58, Pr: 59, Nd: 60,
  Pm: 61, Sm: 62, Eu: 63, Gd: 64, Tb: 65, Dy: 66, Ho: 67, Er: 68, Tm: 69, Yb: 70,
  Lu: 71, Hf: 72, Ta: 73, W: 74, Re: 75, Os: 76, Ir: 77, Pt: 78, Au: 79, Hg: 80,
  Tl: 81, Pb: 82, Bi: 83, Po: 84, At: 85, Rn: 86, Fr: 87, Ra: 88, Ac: 89, Th: 90,
  Pa: 91, U: 92, Np: 93, Pu: 94, Am: 95, Cm: 96, Bk: 97, Cf: 98, Es: 99, Fm: 100,
  Md: 101, No: 102, Lr: 103, Rf: 104, Db: 105, Sg: 106, Bh: 107, Hs: 108, Mt: 109, Ds: 110,
  Rg: 111, Cn: 112, Nh: 113, Fl: 114, Mc: 115, Lv: 116, Ts: 117, Og: 118,
};

// Same-element molecules common enough in NEET content (diatomic gases, two allotropes) that no
// context cue is required -- everything else with only one distinct element (B12, D3, K2, Co2...)
// needs a neighbor cue, since those collide with vitamin/grade-style labels (see module header).
var FF_SAFE_SAME_ELEMENT = { O2: 1, N2: 1, H2: 1, F2: 1, Cl2: 1, Br2: 1, I2: 1, P4: 1, S8: 1 };

// ---- element-symbol grammar: does `s` decompose entirely into element-symbol+count terms and/or
// parenthesised groups with a trailing count? Returns null on any leftover/unrecognized character.
function ffParseFormulaBody(s) {
  var i = 0, terms = [], n = s.length;
  while (i < n) {
    var ch = s[i];
    if (ch === '(') {
      var depth = 1, j = i + 1;
      while (j < n && depth > 0) {
        if (s[j] === '(') depth++;
        else if (s[j] === ')') depth--;
        j++;
      }
      if (depth !== 0) return null;
      var inner = ffParseFormulaBody(s.slice(i + 1, j - 1));
      if (!inner) return null;
      i = j;
      var gm = /^[0-9]+/.exec(s.slice(i));
      var gmult = gm ? gm[0] : '';
      i += gmult.length;
      terms.push({ group: inner, multiplier: gmult });
    } else if (/[A-Z]/.test(ch)) {
      var two = s.slice(i, i + 2);
      var symbol = null;
      if (/^[A-Z][a-z]$/.test(two) && FF_ELEMENTS.hasOwnProperty(two)) symbol = two;
      else if (FF_ELEMENTS.hasOwnProperty(ch)) symbol = ch;
      else return null;
      i += symbol.length;
      var dm = /^[0-9]+/.exec(s.slice(i));
      var count = dm ? dm[0] : '';
      i += count.length;
      terms.push({ symbol: symbol, count: count });
    } else {
      return null;
    }
  }
  if (!terms.length) return null;
  return terms;
}

function ffDistinctElements(terms, out) {
  out = out || {};
  for (var k = 0; k < terms.length; k++) {
    var t = terms[k];
    if (t.symbol) out[t.symbol] = true;
    else if (t.group) ffDistinctElements(t.group, out);
  }
  return out;
}

function ffFormatTerms(terms) {
  var out = '';
  for (var k = 0; k < terms.length; k++) {
    var t = terms[k];
    if (t.symbol) out += t.symbol + ffMapChars(t.count, FF_SUB_DIGIT_MAP);
    else out += '(' + ffFormatTerms(t.group) + ')' + ffMapChars(t.multiplier, FF_SUB_DIGIT_MAP);
  }
  return out;
}

// One formula "piece" = an optional leading plain-digit coefficient (reaction stoichiometry, a
// hydrate's own count before the dot -- left completely unformatted) plus an element-symbol body.
function ffParsePiece(piece) {
  var cm = /^[0-9]+/.exec(piece);
  var coeff = cm ? cm[0] : '';
  var rest = piece.slice(coeff.length);
  if (!rest) return null; // bare number, not a formula
  var terms = ffParseFormulaBody(rest);
  if (!terms) return null;
  return { coeff: coeff, terms: terms };
}

// Trailing state symbol (s)/(l)/(g)/(aq) is left as plain text per NCERT convention -- peeled off
// before parsing so "CaCO3(s)" still gets CaCO3 formatted, and reattached byte-identical after.
var FF_STATE_SYMBOL_RE = /\((?:s|l|g|aq)\)$/i;

// Classifies and formats one punctuation-free "core" (a hydrate like "CuSO4.5H2O", a plain
// formula/chain, or a charge like "Fe3+"/"SO42-"). Returns null if core isn't formula-shaped at
// all. tier is 'ion' | 'strong' | 'weak' -- only 'weak' needs a neighbor cue (see ffFormatText).
function ffClassifyCore(core) {
  var stateSuffix = '';
  var sm = FF_STATE_SYMBOL_RE.exec(core);
  if (sm) { stateSuffix = sm[0]; core = core.slice(0, core.length - stateSuffix.length); }

  // An explicit space before the charge (see ffMergeSpacedCharges) already told us exactly where
  // the formula ends and the charge begins -- use that directly instead of the no-space heuristic
  // below, which would otherwise have to guess at the same split.
  var markerIdx = core.indexOf(FF_SPACE_CHARGE_MARKER);
  if (markerIdx !== -1) {
    var markedBase = core.slice(0, markerIdx), markedCharge = core.slice(markerIdx + 1);
    var markedPiece = ffParsePiece(markedBase);
    if (markedPiece) {
      var markedFormatted = markedPiece.coeff + ffFormatTerms(markedPiece.terms) + ffMapChars(markedCharge, FF_SUP_DIGIT_MAP);
      return { formatted: markedFormatted + stateSuffix, tier: 'ion', distinct: ffDistinctElements(markedPiece.terms) };
    }
    return null;
  }

  // Charge suffix: an attached (no space -- space-separated charges are merged before tokenizing,
  // see ffMergeSpacedCharges) trailing + or -, with an optional single charge-magnitude digit.
  // A single trailing digit right before the sign is genuinely ambiguous on shape alone -- it
  // could be the charge magnitude (Fe3+ = Fe(3+), a single bare metal atom) or the formula's own
  // subscript on a named polyatomic ion whose charge magnitude of 1 is conventionally omitted
  // (NH4+ = ammonium charge 1+, HCO3- = bicarbonate charge 1-). Resolved by trying "the digit is
  // the formula's own subscript, charge is a bare sign" first; that reading is kept only when it
  // yields a real multi-element formula (NH4, HCO3...) -- a single-element result (Fe3) means the
  // digit is almost certainly the charge magnitude instead, so that reading is used there.
  var signM = /^(.+)([+-])$/.exec(core);
  if (signM && /[A-Za-z0-9)]$/.test(signM[1]) && core.indexOf('.') === -1) {
    var bodyAndDigit = signM[1], sign = signM[2];
    var wholePiece = ffParsePiece(bodyAndDigit);
    var splitM = /^(.*[A-Za-z)])([0-9])$/.exec(bodyAndDigit);
    var splitPiece = splitM ? ffParsePiece(splitM[1]) : null;
    if (wholePiece && (!splitPiece || Object.keys(ffDistinctElements(wholePiece.terms)).length >= 2)) {
      var formatted = wholePiece.coeff + ffFormatTerms(wholePiece.terms) + ffMapChars(sign, FF_SUP_DIGIT_MAP);
      return { formatted: formatted + stateSuffix, tier: 'ion', distinct: ffDistinctElements(wholePiece.terms) };
    }
    if (splitPiece) {
      var formattedSplit = splitPiece.coeff + ffFormatTerms(splitPiece.terms) + ffMapChars(splitM[2] + sign, FF_SUP_DIGIT_MAP);
      return { formatted: formattedSplit + stateSuffix, tier: 'ion', distinct: ffDistinctElements(splitPiece.terms) };
    }
  }

  // Hydrate: one or more dot-separated pieces, each independently a coefficient+formula.
  if (core.indexOf('.') !== -1) {
    var pieces = core.split('.');
    if (pieces.length >= 2 && pieces.every(function (p) { return p.length > 0; })) {
      var parsedPieces = pieces.map(ffParsePiece);
      if (parsedPieces.every(Boolean)) {
        var distinctAll = {};
        var formattedPieces = parsedPieces.map(function (pp) {
          ffDistinctElements(pp.terms, distinctAll);
          return pp.coeff + ffFormatTerms(pp.terms);
        });
        return { formatted: formattedPieces.join('.') + stateSuffix, tier: 'strong', distinct: distinctAll };
      }
    }
    return null;
  }

  // Leading bond dash for a substituent group, e.g. "-COOH", "-NH2" -- an explicit, unambiguous
  // cue (English prose never starts a word with an attached bare hyphen like this).
  var leadingDash = false, bodyCore = core;
  if (core.charAt(0) === '-' && core.length > 1) { leadingDash = true; bodyCore = core.slice(1); }

  var piece = ffParsePiece(bodyCore);
  if (!piece) return null;
  var distinct = ffDistinctElements(piece.terms);
  var distinctCount = Object.keys(distinct).length;
  var totalAtoms = 0;
  (function count(terms) { for (var i = 0; i < terms.length; i++) { var t = terms[i]; if (t.symbol) totalAtoms += (t.count ? parseInt(t.count, 10) : 1); else count(t.group); } })(piece.terms);
  var tier;
  if (leadingDash || distinctCount >= 2) tier = 'strong';
  else if (FF_SAFE_SAME_ELEMENT.hasOwnProperty(bodyCore)) tier = 'strong';
  else if (totalAtoms <= 1) tier = 'strong'; // nothing to subscript either way -- harmless
  else tier = 'weak';
  var formatted = (leadingDash ? '-' : '') + piece.coeff + ffFormatTerms(piece.terms) + stateSuffix;
  return { formatted: formatted, tier: tier, distinct: distinct };
}

// Peels punctuation shells (quotes, sentence-ending commas/periods/colons, an unmatched leading
// paren, a trailing gas/precipitate arrow) off a whitespace-delimited token, one character at a
// time from each end, stopping as soon as what's left could plausibly be formula text.
var FF_CORE_CHARSET_RE = /^[-+A-Za-z0-9().\u0001]*$/;
function ffStripShell(token) {
  var start = 0, end = token.length;
  while (start < end && !FF_CORE_CHARSET_RE.test(token.slice(start, start + 1)) ) start++;
  while (end > start && !FF_CORE_CHARSET_RE.test(token.slice(end - 1, end))) end--;
  // A trailing '.' is kept only when a digit follows it elsewhere in the core (hydrate dot);
  // otherwise it's sentence punctuation and gets peeled off too.
  if (end > start && token.charAt(end - 1) === '.') {
    var core = token.slice(start, end - 1);
    if (!/\.[0-9]/.test(core)) end -= 1;
  }
  return { prefix: token.slice(0, start), core: token.slice(start, end), suffix: token.slice(end) };
}

var FF_ISOTOPE_SIMPLE_RE = /^([0-9]{1,3})([A-Z][a-z]?)$/;
var FF_ISOTOPE_NUCLEAR_RE = /^([0-9]{1,3})[,/]([0-9]{1,3})([A-Z][a-z]?)$/;

// Mass number must be physically plausible for the element (mass >= atomic number, and not
// absurdly far above it) -- this is what rejects "4K" (atomic number 19) while accepting real
// isotopes like 14C, 235U, 60Co, 32P.
function ffIsotopePlausible(mass, atomicNumber) {
  return mass >= atomicNumber && mass <= atomicNumber * 3 + 10 && mass <= 300;
}

function ffClassifyIsotope(core) {
  var nm = FF_ISOTOPE_NUCLEAR_RE.exec(core);
  if (nm) {
    var mass = parseInt(nm[1], 10), atomic = parseInt(nm[2], 10), symbol = nm[3];
    if (FF_ELEMENTS.hasOwnProperty(symbol) && FF_ELEMENTS[symbol] === atomic && ffIsotopePlausible(mass, atomic)) {
      return { formatted: ffMapChars(nm[1], FF_SUP_DIGIT_MAP) + ffMapChars(nm[2], FF_SUB_DIGIT_MAP) + symbol, tier: 'strong', distinct: {} };
    }
    return null;
  }
  var sm = FF_ISOTOPE_SIMPLE_RE.exec(core);
  if (sm) {
    var m = parseInt(sm[1], 10), sym = sm[2];
    if (FF_ELEMENTS.hasOwnProperty(sym) && ffIsotopePlausible(m, FF_ELEMENTS[sym])) {
      return { formatted: ffMapChars(sm[1], FF_SUP_DIGIT_MAP) + sym, tier: 'strong', distinct: {} };
    }
  }
  return null;
}

function ffClassifyToken(rawToken) {
  if (!/[A-Za-z]/.test(rawToken)) return null; // no letters at all -- list numbers, years, etc.
  var shell = ffStripShell(rawToken);
  if (!shell.core) return null;
  var iso = ffClassifyIsotope(shell.core);
  var result = iso || ffClassifyCore(shell.core);
  if (!result) return null;
  return { prefix: shell.prefix, formatted: result.formatted, suffix: shell.suffix, tier: result.tier, distinct: result.distinct };
}

// Merges "SO4 2-" / "NH4 +" style charges (a space between the formula and its charge) into one
// token before the main pass, exactly like the reverse -- but only when the part before the space
// genuinely parses as a formula, so "page 2-3" or "Fe 2-3 ratio" (a range, caught by the lookahead
// requiring the charge to end at a word boundary) are never touched.
// Requires at least one digit in the charge part -- a bare "+"/"-" with a space before it is
// almost always a reaction's "and" separator ("CO2 + H2O"), not a charge; a charge with no digit
// at all (e.g. "OH-") is never written with a space before it in practice.
var FF_SPACED_CHARGE_RE = /([A-Za-z][A-Za-z0-9().]*)[ \t]+([0-9]{1,2}[+-])(?=[\s,.;:)]|$)/g;
// The admin's explicit space is itself the disambiguating cue -- "SO4 2-" means the 2 is the
// charge magnitude, not a second subscript on O, which is genuinely ambiguous once the space is
// simply deleted (see ffClassifyCore's own, separate no-space heuristic). A sentinel marker
// (never produced by any other pass, stripped off only inside ffClassifyCore) preserves that cue
// through to formatting instead of collapsing it into the ordinary no-space case.
var FF_SPACE_CHARGE_MARKER = '\u0001';
function ffMergeSpacedCharges(text) {
  return text.replace(FF_SPACED_CHARGE_RE, function (full, base, charge) {
    var piece = ffParsePiece(base);
    return piece ? base + FF_SPACE_CHARGE_MARKER + charge : full;
  });
}

var FF_ARROW_RE_MAP = [
  [/<=>/g, '\u21cc'],
  [/<->/g, '\u2194'],
  [/=>/g, '\u2192'],
  [/->/g, '\u2192'],
];
// Each normalize* pass below takes a {count} accumulator and bumps it once per actual
// replacement it makes, so the "Formatted N items" toast covers text-wide substitutions
// (arrows, scientific notation, caret superscripts, degree signs) as well as the per-token
// molecular-formula/ion/isotope pass further down.
function ffNormalizeArrows(text, acc) {
  for (var i = 0; i < FF_ARROW_RE_MAP.length; i++) {
    text = text.replace(FF_ARROW_RE_MAP[i][0], function () { acc.count++; return FF_ARROW_RE_MAP[i][1]; });
  }
  return text;
}

// "6.022 x 10^23" / "6.022 X 10^23" -> "6.022" + times sign + "10" + superscript "23". Only fires on the literal "10^" marker, so
// it never touches an ordinary "x" used as a variable or multiplication word elsewhere.
var FF_SCI_NOTATION_RE = /(\d(?:\.\d+)?)\s*[xX]\s*10\^(-?\d+)/g;
function ffNormalizeSciNotation(text, acc) {
  return text.replace(FF_SCI_NOTATION_RE, function (full, mantissa, exp) {
    acc.count++;
    return mantissa + ' \u00d7 10' + ffMapChars(exp, FF_SUP_DIGIT_MAP);
  });
}

// Generic caret superscript: an explicit '^' is an unambiguous, admin-typed marker (ion charges
// like Fe^3+, units like m^2 / m s^-2, bare exponents like 10^-19) -- always safe to convert.
var FF_CARET_RE = /\^(-?[0-9]+[+-]?|[+-])/g;
function ffNormalizeCaret(text, acc) {
  return text.replace(FF_CARET_RE, function (full, exp) { acc.count++; return ffMapChars(exp, FF_SUP_DIGIT_MAP); });
}

// "<number> deg" -> "<number>" + the degree sign -- requires "deg" as its own word right next to the number, so
// "degree"/"degraded" are never affected. "deg C"/"deg F"/"deg K" (the common temperature-unit
// idiom) also drops the space before the unit letter; a bare "<number> deg" with no unit letter
// following keeps whatever whitespace came after "deg" untouched.
var FF_DEGREE_UNIT_RE = /(-?\d+(?:\.\d+)?)\s*deg\s*([CFK])\b/g;
var FF_DEGREE_RE = /(-?\d+(?:\.\d+)?)\s*deg\b/g;
function ffNormalizeDegree(text, acc) {
  text = text.replace(FF_DEGREE_UNIT_RE, function (full, num, unit) { acc.count++; return num + '\u00b0' + unit; });
  return text.replace(FF_DEGREE_RE, function (full, num) { acc.count++; return num + '\u00b0'; });
}

// ---------------- Structure-diagram blocks ("[[struct]]"/"[[/struct]]") ----------------
// A structure drawing (a zigzag chain of atoms, reproduced with the same layout as the printed
// drawing) is stored as a plain-text block between the literal marker lines "[[struct]]" and
// "[[/struct]]" -- see server.py's own _ncert_struct_layout for how the formula-from-image
// endpoint generates one (deterministic code, never free-hand model text, which is what keeps a
// structure's bonds from drifting out from under their atoms). Everything inside is a precise
// monospace character grid: no marker ("_{...}"/"^{...}"), no fraction, no formatting of any
// kind is ever applied inside one by this module's own text-wide passes -- see
// ffFindStructBlockSpans/ffSplitStructBlocks below, used by ffFormatText, ffTidyEquations,
// ffConvertFractions and ffCheckSectionIssues to carve this region out completely, and
// ffRenderRunsHtml/ffRenderStructBlockHtml for how it gets displayed (a dedicated per-character
// fixed-width grid, immune to any particular font's own Unicode-subscript glyph metrics).
//
// ---------------- Figure markers ("[[figure: <path> | <caption>]]") ----------------
// A saved figure image (a diagram the formula-from-image dialog couldn't turn into text, or any
// pasted image saved manually -- see admin-ncert-content.html's own "Save as figure") is a single
// stored line of the exact shape "[[figure: <storage path> | <caption>]]" -- "[[figure:" is
// distinct from "[[struct]]" (so the two never collide despite both starting "[["), and the "|"
// here is never confused with this file's own " | " table-row convention because
// ffParsePreview recognizes a figure-marker LINE before it ever checks for a table line (see its
// own scan below) -- the line is consumed whole, as its own block, so the " | " inside it never
// reaches the table-detection code at all. The caption must not itself contain "]]" (the one
// syntactic rule that keeps the line's own end unambiguous); admin-ncert-content.html's own save
// dialog enforces that when it builds the line. ffInsertFigureMarker below is the one place that
// ever builds the stored line + its surrounding blank lines; everything else here (Chapter check,
// ffFormatText/ffTidyEquations/ffConvertFractions, the live preview) only ever reads one back.
var FF_FIGURE_MARKER_RE = /^\[\[figure:[ \t]*(.*?)[ \t]*\|[ \t]*(.*?)[ \t]*\]\][ \t]*$/i;
// A line that starts the right way ("[[figure:") but doesn't fully match the shape above (no "|",
// or no closing "]]") -- used only by the Chapter check, to flag it as malformed rather than
// silently leaving a broken marker that never renders as a figure at all.
var FF_FIGURE_MARKER_OPEN_RE = /^\[\[figure:/i;

// Every "[[struct]]...[[/struct]]" span's absolute [start, end) character range across the whole
// (possibly multi-line) text, PLUS every well-formed "[[figure: ... | ...]]" marker LINE's own
// span -- used by ffCheckSectionIssues, to blanket-exclude anything it would otherwise flag inside
// one (a bond's lone "/", a one-character atom-label line, the padding spaces that keep columns
// aligned, a figure caption that happens to contain a bare "/" or a double space...), and by
// ffSplitStructBlocks below. An unclosed "[[struct]]" (no matching "[[/struct]]" anywhere after
// it) still protects everything through the end of the text -- the same permissive "never
// half-guess" choice ffParsePreview's own struct-block scan makes, rather than leaving a malformed
// block's own content to be flagged as if it were ordinary prose. A MALFORMED figure marker line
// is deliberately NOT included here -- the Chapter check's own malformed_figure_marker check is
// exactly what should still fire on it. Struct blocks scanned manually (not a single regex)
// specifically so the unclosed case is natural to express, rather than fighting a lazy-vs-greedy
// quantifier for it.
function ffFindStructBlockSpans(text) {
  var spans = [], searchFrom = 0, openIdx;
  while ((openIdx = text.indexOf('[[struct]]', searchFrom)) !== -1) {
    var closeIdx = text.indexOf('[[/struct]]', openIdx);
    var end = closeIdx === -1 ? text.length : closeIdx + '[[/struct]]'.length;
    spans.push([openIdx, end]);
    searchFrom = end;
  }
  var lineStart = 0;
  text.split('\n').forEach(function (line) {
    if (FF_FIGURE_MARKER_RE.test(line)) spans.push([lineStart, lineStart + line.length]);
    lineStart += line.length + 1;
  });
  spans.sort(function (a, b) { return a[0] - b[0]; });
  return spans;
}

// Splits `text` into alternating [outsideStruct, structBlock, outsideStruct, ...] -- same shape
// as ffSplitMathSpans/ffSplitQuotedSpans below, just for this one additive block convention. The
// "struct" field name predates figure markers but is kept as-is (ffFindStructBlockSpans itself
// already covers both) rather than renamed everywhere that reads it -- both are "a block this
// pass must never touch," which is the only thing any caller of this function actually branches on.
function ffSplitStructBlocks(text) {
  var spans = ffFindStructBlockSpans(text);
  var parts = [], last = 0;
  spans.forEach(function (sp) {
    if (sp[0] > last) parts.push({ struct: false, text: text.slice(last, sp[0]) });
    parts.push({ struct: true, text: text.slice(sp[0], sp[1]) });
    last = sp[1];
  });
  if (last < text.length) parts.push({ struct: false, text: text.slice(last) });
  return parts;
}

// True when `pos` (a textarea caret offset into the FULL field value `text`) sits inside a
// "[[struct]]...[[/struct]]" span OR a "[[figure: ... | ...]]" marker line -- used by
// admin-ncert-content.html's own Smart typing trigger (fkSmartTypingApplyAt) to skip the
// transform entirely while editing inside one, since Smart typing's own transform function only
// ever sees a small cursor-local text window (by design, for O(1) performance regardless of
// document length -- see ffSmartTypingTransform's own header) and so has no way to know on its
// own whether that window sits inside a protected block; this check needs the FULL field value
// instead, which only the caller has.
function ffIsInsideStructBlock(text, pos) {
  return ffFindStructBlockSpans(text).some(function (sp) { return pos >= sp[0] && pos < sp[1]; });
}

// Splits `text` into alternating [outsideMath, mathSpan, outsideMath, ...] on $...$/$$...$$
// spans, same convention chat.html's own KaTeX passes use. Used so a page that renders chemistry
// inside LaTeX math mode (PYQ/mock question text) never gets a literal Unicode subscript inserted
// into an already-LaTeX span -- that text is left completely untouched, math and all.
function ffSplitMathSpans(text) {
  var re = /\$\$[^$]*\$\$|\$[^$\n]*\$/g;
  var parts = [], last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push({ math: false, text: text.slice(last, m.index) });
    parts.push({ math: true, text: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push({ math: false, text: text.slice(last) });
  return parts;
}

// Formats one math-free segment: text-wide passes (arrows, sci notation, caret, degree, spaced
// charge merge) then a whitespace-token pass for molecular formulas/ions/isotopes, with a second
// resolution pass so a 'weak' single-element+digit token (B12, D3, Co2...) is only formatted when
// a neighboring formula/ion/arrow/plus makes it unambiguous (see module header).
function ffFormatSegment(text) {
  var acc = { count: 0 };
  text = ffNormalizeArrows(text, acc);
  text = ffNormalizeSciNotation(text, acc);
  text = ffNormalizeCaret(text, acc);
  text = ffNormalizeDegree(text, acc);
  text = ffMergeSpacedCharges(text);

  var pieces = text.split(/(\s+)/);
  var classified = pieces.map(function (p) { return /^\s*$/.test(p) ? null : ffClassifyToken(p); });

  function neighborIsCue(idx, dir) {
    var j = idx + dir;
    while (j >= 0 && j < pieces.length) {
      if (/^\s*$/.test(pieces[j])) { j += dir; continue; }
      if (pieces[j] === '+' || /^[\u2192\u2190\u2194\u21cc\u21c4]$/.test(pieces[j])) { j += dir; continue; } // see through a bare "+"/arrow to the formula beyond it
      var c = classified[j];
      return !!(c && (c.tier === 'strong' || c.tier === 'ion'));
    }
    return false;
  }

  var out = pieces.map(function (p, idx) {
    var c = classified[idx];
    if (!c) return p;
    if (c.tier === 'weak' && !neighborIsCue(idx, -1) && !neighborIsCue(idx, 1)) return p;
    if (c.prefix + c.formatted + c.suffix === p) return p; // already formatted / nothing changed
    acc.count++;
    return c.prefix + c.formatted + c.suffix;
  });
  return { text: out.join(''), count: acc.count };
}

// Public entry point: formats `text`, skipping any $...$/$$...$$ math span and any
// "[[struct]]...[[/struct]]" block untouched. Returns {text, count} -- count is how many tokens/
// notations actually changed (0 => "Nothing to format").
function ffFormatText(text) {
  if (!text) return { text: text, count: 0 };
  var count = 0;
  var out = ffSplitStructBlocks(text).map(function (sp) {
    if (sp.struct) return sp.text;
    return ffSplitMathSpans(sp.text).map(function (part) {
      if (part.math) return part.text;
      var r = ffFormatSegment(part.text);
      count += r.count;
      return r.text;
    }).join('');
  }).join('');
  return { text: out, count: count };
}

// ---------------- Editing aids ----------------

// Sub/Sup toggle buttons: converts a selection to the target script, or back to plain if it's
// already entirely in that script.
function ffToggleScript(text, map, revMap) {
  var hasPlain = false, hasConverted = false;
  for (var i = 0; i < text.length; i++) {
    if (map.hasOwnProperty(text[i])) hasPlain = true;
    if (revMap.hasOwnProperty(text[i])) hasConverted = true;
  }
  if (hasConverted && !hasPlain) return ffMapChars(text, revMap);
  return ffMapChars(text, map);
}
// A selection containing only digits/+/- (or their already-converted Unicode subscript/
// superscript form) can use a real Unicode glyph -- that's the only content a digit/sign has one
// for. Anything else (a letter, a word, anything mixed) can't, and ffToggleSubSup below routes it
// to the "_{...}"/"^{...}" marker instead (see this file's own "Subscript/superscript markers"
// section for that marker's full header).
function ffIsDigitSignScriptText(text, map, revMap) {
  if (!text) return false;
  for (var i = 0; i < text.length; i++) {
    var c = text[i];
    if (!map.hasOwnProperty(c) && !revMap.hasOwnProperty(c)) return false;
  }
  return true;
}

// Toggles a subscript/superscript on `text` (the admin's current selection): digit/+/- content
// (or its already-converted Unicode form) keeps today's existing Unicode glyph swap
// (ffToggleScript, unchanged); anything else -- a letter, a word, anything mixed, no length limit
// -- is wrapped in, or unwrapped from, the "_{...}"/"^{...}" marker instead, since there is no
// Unicode subscript/superscript glyph for a capital letter or any other non-digit content.
// Unwraps ONLY when `text` is wrapped end to end in THIS SAME marker (clicking the same button
// again on the just-inserted "_{A}"/"^{B}" toggles it back to "A"/"B", since fkTransformSelection's
// caller re-selects the whole inserted result) -- any other text, including one already wrapped in
// the OTHER marker, is wrapped afresh rather than guessed at.
function ffToggleSubSup(text, markerChar, map, revMap) {
  if (ffIsDigitSignScriptText(text, map, revMap)) return ffToggleScript(text, map, revMap);
  var wrapRe = new RegExp('^\\' + markerChar + '\\{([^{}\\n]+)\\}$');
  var m = wrapRe.exec(text);
  if (m) return m[1];
  return markerChar + '{' + text + '}';
}
function ffToggleSub(text) { return ffToggleSubSup(text, '_', FF_SUB_DIGIT_MAP, FF_SUB_REV_MAP); }
function ffToggleSup(text) { return ffToggleSubSup(text, '^', FF_SUP_DIGIT_MAP, FF_SUP_REV_MAP); }

// Builds the literal stored "[[figure: <path> | <caption>]]" line -- the one place this marker's
// own text shape is assembled, so admin-ncert-content.html's save dialog never has to know the
// syntax itself, only call this. `caption` is trimmed and has any "]]" removed first (the one
// thing that would make the line unparsable) -- the admin's own save dialog separately refuses to
// save with a caption containing "]]" at all rather than silently mangling it, but this is the
// defensive floor either way.
function ffBuildFigureMarkerLine(path, caption) {
  var safeCaption = String(caption == null ? '' : caption).replace(/\]\]/g, '').trim();
  return '[[figure: ' + String(path) + ' | ' + safeCaption + ']]';
}

// Inserts one figure marker line at `cursorPos` in `text`, with exactly one blank line on each
// side -- splitting the paragraph the cursor sits in, if it sits in the middle of one, rather
// than ever losing or reordering a character of it. See this file's own header on the marker
// convention, and admin-ncert-content.html's "Save as figure" dialog for the one call site (which
// always replaces the WHOLE field value in a single fkInsertAtCaret call with the result here, so
// the entire operation -- however many lines it touches -- is one native undo step).
//
// Algorithm: find which line the cursor sits on and where in it. A blank line, or a cursor
// exactly at that line's own start/end, needs no split at all -- the marker (with its own
// blank-line padding) simply takes that line's place, or slots in right before/after it. A
// cursor in the middle of real text splits that one line into two (trailing/leading horizontal
// whitespace at the cut is trimmed, no other character is ever touched). Either way, a blank line
// is added before/after the marker ONLY when the line it would sit next to isn't already blank
// (and only when there IS a line on that side at all -- the very start/end of the whole text
// needs no padding on that side) -- this is what keeps the result from ever ending up with two
// blank lines in a row, matching the task's own "never creates more than one blank line in a row"
// -- and ONLY in this local region: nothing elsewhere in the document is ever touched or
// renumbered. Returns {text, cursorPos} -- cursorPos is where the caret should land afterward
// (right after everything this just inserted).
function ffInsertFigureMarker(text, cursorPos, markerLine) {
  text = text == null ? '' : String(text);
  cursorPos = Math.max(0, Math.min(cursorPos, text.length));
  var lines = text.split('\n');

  var offset = 0, cursorLine = 0, cursorCol = 0;
  for (var i = 0; i < lines.length; i++) {
    var lineLen = lines[i].length;
    if (cursorPos <= offset + lineLen) { cursorLine = i; cursorCol = cursorPos - offset; break; }
    offset += lineLen + 1;
    cursorLine = i + 1; cursorCol = 0;
  }

  var line = lines[cursorLine] !== undefined ? lines[cursorLine] : '';
  var isBlank = line.trim() === '';
  var atStart = cursorCol <= 0;
  var atEnd = cursorCol >= line.length;

  var beforePart = null, afterPart = null;
  if (!isBlank) {
    if (atStart && !atEnd) {
      var whole = line.replace(/^[ \t]+/, '');
      afterPart = whole !== '' ? whole : null;
    } else if (atEnd && !atStart) {
      var wholeB = line.replace(/[ \t]+$/, '');
      beforePart = wholeB !== '' ? wholeB : null;
    } else if (!atStart && !atEnd) {
      var b = line.slice(0, cursorCol).replace(/[ \t]+$/, '');
      var a = line.slice(cursorCol).replace(/^[ \t]+/, '');
      beforePart = b !== '' ? b : null;
      afterPart = a !== '' ? a : null;
    }
    // atStart && atEnd (an empty, zero-length line that isn't blank-by-trim because there's
    // simply nothing in it): falls through, both stay null, same treatment as a genuinely blank line.
  }

  var head = lines.slice(0, cursorLine);
  var tail = lines.slice(cursorLine + 1);

  var middle = [];
  if (beforePart != null) middle.push(beforePart);

  var nothingAbove = head.length === 0 && beforePart == null;
  var aboveIsBlank = beforePart != null ? false : (head.length === 0 || head[head.length - 1].trim() === '');
  if (!nothingAbove && !aboveIsBlank) middle.push('');

  middle.push(markerLine);

  var nothingBelow = tail.length === 0 && afterPart == null;
  var belowIsBlank = afterPart != null ? false : (tail.length === 0 || tail[0].trim() === '');
  if (!nothingBelow && !belowIsBlank) middle.push('');

  if (afterPart != null) middle.push(afterPart);

  var headAndMiddle = head.concat(middle);
  var newCursorPos = headAndMiddle.join('\n').length + (tail.length > 0 ? 1 : 0);
  return { text: headAndMiddle.concat(tail).join('\n'), cursorPos: newCursorPos };
}

var FF_ARROWS = ['\u2192', '\u2190', '\u2194', '\u21cc', '\u21c4', '\u2191', '\u2193'];
var FF_SYMBOLS = ['\u00b0', '\u00b1', '\u00d7', '\u00f7', '\u2212', '\u00b7', '\u2264', '\u2265', '\u2248', '\u2260', '\u221d', '\u221e', '\u03bc', '\u00c5', '\u2030', '\u03b1', '\u03b2', '\u03b3', '\u03b4', '\u03c3', '\u03c0', '\u0394'];

// Paste cleanup -- the same rules as ncert_clean_manual.py's normalize_text() (commit 9f210e3):
// CRLF/CR -> LF, NFC composition, ligature expansion, invisible-mark removal, horizontal
// whitespace collapse that preserves paragraph newlines. Deliberately leaves quotes/dashes alone,
// same as the server-side version, so a hand-typed en dash or curly quote survives untouched.
var FF_LIGATURES = { '\ufb00': 'ff', '\ufb01': 'fi', '\ufb02': 'fl', '\ufb03': 'ffi', '\ufb04': 'ffl' };
var FF_INVISIBLE_RE = /[\u200b\u200c\u200d\u2060\ufeff\u00ad]/g;
function ffNormalizePaste(s) {
  if (!s) return s;
  s = s.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  if (typeof s.normalize === 'function') s = s.normalize('NFC');
  for (var lig in FF_LIGATURES) { if (FF_LIGATURES.hasOwnProperty(lig)) s = s.split(lig).join(FF_LIGATURES[lig]); }
  s = s.replace(FF_INVISIBLE_RE, '');
  s = s.replace(/[^\S\n]+/g, ' ');
  s = s.replace(/ *\n */g, '\n');
  s = s.replace(/\n{3,}/g, '\n\n');
  return s.replace(/^\s+|\s+$/g, '');
}

// ---------------- Fraction detection (stacked PDF-paste artifacts) ----------------
// Converts a numerator/(optional bar)/denominator stack -- the shape a PDF copy-paste turns a
// real stacked fraction into -- to the plain-text "(a / b)" this editor already stores fractions
// as. Deliberately conservative, same philosophy as the rest of this file: a bare two-line stack
// with no bar line (the least certain shape) only converts when at least one line is NOT a pure
// integer, since two bare integers alone on consecutive lines are at least as likely to be a
// page/list/question number as a fraction -- "when unsure, leave the text alone" per spec. Every
// rule only ever MERGES whole lines it is confident about into one "(a / b)" line; it never
// rewrites a letter or digit within them, so running this twice is a no-op (the merged line no
// longer matches any of the three input shapes).
var FF_BAR_LINE_RE = /^[ \t]*[-_\u2500\u2014\u2013\u2015\u2044\u2215]{2,}[ \t]*$/;
var FF_OVER_WORD_RE = /^[ \t]*([A-Za-z0-9^.+\-\u00d7\u00f7]{1,16}?)[ \t]+over[ \t]+([A-Za-z0-9^.+\-\u00d7\u00f7]{1,16}?)([ \t]*\.)?[ \t]*$/i;
// No '.' in this charset, deliberately -- a sentence-ending word like "Before." would otherwise
// also match (it is letters + a trailing period, same shape as a short token), silently pulling
// an ordinary prose line into a false fraction. Pattern A/B (which need a bar line or the literal
// word "over" as corroborating evidence) allow a trailing/decimal period; this bare, no-corroborating-evidence
// pattern does not.
var FF_BARE_TOKEN_RE = /^[A-Za-z0-9+\-\u00d7\u00f7^]{1,10}$/;
var FF_PURE_INT_RE = /^[0-9]+$/;

// A candidate numerator/denominator line: short, not itself a bar, and not a prose sentence
// fragment (no sentence-ending punctuation unless it's a trailing decimal point). A multi-word
// line additionally needs a digit/operator cue AND must be at most 3 words -- "some conclusion" /
// "Next topic" either side of a markdown-style "---" divider must never be read as a fraction,
// and neither may a genuine full SENTENCE that merely happens to contain a digit somewhere, e.g.
// "Water (H2O) ratio 3" (4 words, a real sentence fragment, not a numerator) immediately above a
// "---" divider; "a + b" (3 words, a real numerator shape) is still accepted.
function ffLooksLikeFractionOperand(line) {
  var t = line.trim();
  if (!t || t.length > 40) return false;
  if (FF_BAR_LINE_RE.test(t)) return false;
  if (/[.,:;!?](?:\s|$)/.test(t) && !/\d\.\d*$/.test(t)) return false;
  var words = t.split(/\s+/);
  var isSingleToken = words.length === 1;
  var hasMathCue = /[0-9+\-\u00d7\u00f7^=]/.test(t);
  if (!isSingleToken && (words.length > 3 || !hasMathCue)) return false;
  return true;
}

// True for every line index from (and including) a "[[struct]]" marker line through (and
// including) its matching "[[/struct]]", OR that is itself a well-formed "[[figure: ... | ...]]"
// marker line -- used only by ffConvertFractions below, which (unlike every other protected-block-
// aware function here) works line-by-line rather than on the whole string, so it needs this
// per-line form instead of ffFindStructBlockSpans' character-offset one. An unclosed "[[struct]]"
// protects every line through the end of the text, the same permissive "don't half-guess" choice
// ffParsePreview's own struct-block scan makes.
function ffStructLineMask(lines) {
  var mask = new Array(lines.length).fill(false), inStruct = false;
  for (var i = 0; i < lines.length; i++) {
    if (!inStruct && lines[i].trim() === '[[struct]]') inStruct = true;
    mask[i] = inStruct || FF_FIGURE_MARKER_RE.test(lines[i]);
    if (inStruct && lines[i].trim() === '[[/struct]]') inStruct = false;
  }
  return mask;
}

function ffConvertFractions(text) {
  if (!text) return { text: text, count: 0 };
  var lines = text.split('\n');
  var structMask = ffStructLineMask(lines);
  var out = [], count = 0, i = 0;
  while (i < lines.length) {
    if (structMask[i]) { out.push(lines[i]); i++; continue; }
    // Pattern A: numerator / bar / denominator -- the clearest shape, a literal bar line between
    // two plausible operands.
    if (i + 2 < lines.length && FF_BAR_LINE_RE.test(lines[i + 1]) &&
        ffLooksLikeFractionOperand(lines[i]) && ffLooksLikeFractionOperand(lines[i + 2])) {
      out.push('(' + lines[i].trim() + ' / ' + lines[i + 2].trim() + ')');
      count++; i += 3; continue;
    }
    // Pattern B: a literal "a over b" text artifact -- only when it is the WHOLE line, so an
    // ordinary sentence using the word "over" (which can appear anywhere in real prose) is never
    // touched; a trailing sentence period is preserved after the converted fraction.
    var overM = FF_OVER_WORD_RE.exec(lines[i]);
    if (overM) {
      out.push('(' + overM[1] + ' / ' + overM[2] + ')' + (overM[3] ? '.' : ''));
      count++; i += 1; continue;
    }
    // Pattern C: a bare two-line stack with no bar at all -- the least certain shape. Requires
    // both lines to be a single compact token (no internal spaces) AND not both pure integers,
    // since "3" over "4" with nothing else around it is exactly as likely to be two page/list/
    // question numbers as a fraction.
    if (i + 1 < lines.length) {
      var a = lines[i].trim(), b = lines[i + 1].trim();
      if (FF_BARE_TOKEN_RE.test(a) && FF_BARE_TOKEN_RE.test(b) && !(FF_PURE_INT_RE.test(a) && FF_PURE_INT_RE.test(b))) {
        out.push('(' + a + ' / ' + b + ')');
        count++; i += 2; continue;
      }
    }
    out.push(lines[i]);
    i++;
  }
  return { text: out.join('\n'), count: count };
}

// ---------------- Tidy equations ----------------
// Spacing-only normalization around operators/comparisons, scientific notation, number+unit
// pairs and stray bracket-edge spaces -- never touches a letter or digit itself, so it is
// idempotent by construction (a second pass finds nothing left to normalize). "=" and the other
// always-binary signs are safe to space unconditionally (nobody writes "a=b" meaning something
// different from "a = b" in this content); "<=" / ">=" are matched as one two-character unit
// (tried before the single-character alternatives) so they are never split into two separate,
// independently-spaced operators, which would otherwise leave a stray double space between them
// and never converge to a stable form.
//
// "+"/"-" need much more care than every other operator here, for two different reasons at once:
// a leading/unary sign (the "-3" in "x = -3") must never gain a space, AND a zero-space "+"/"-"
// glued directly between two letters is NOT reliably arithmetic -- "Ca2+" is an ion charge (the
// '+' must stay glued to "Ca2"), and "NEET-relevant" is an ordinary hyphenated compound word (the
// '-' must stay glued to both halves). Three separate, narrow rules handle this instead of one
// general one:
//  1. A zero-space "+" is only treated as binary addition when alphanumeric on both sides, with
//     NO whitespace gap at all on the right -- "Ca2+ and" has a space right after the '+', so it
//     is excluded by construction (no English word collision exists for a bare '+', unlike '-').
//  2. A zero-space "-" additionally requires a DIGIT or closing bracket on BOTH sides (not just
//     any letter) -- this is what keeps "NEET-relevant"/"well-known" untouched while still
//     catching "3-2", "H2O2-H2O" etc. The accepted trade-off: a pure-letter subtraction with no
//     digit anywhere adjacent (a bare "x-y") is left exactly as typed, consistent with "when
//     unsure, leave the text alone" -- the risk of corrupting a real English compound word is
//     far worse than an occasional missed algebra spacing fix.
//  3. Once a "+"/"-" already has at least one space on EACH side (however many), normalizing it
//     down to exactly one space is unambiguous regardless of digits -- nobody deliberately writes
//     a compound word with spaces around the hyphen.
// $...$/$$...$$ spans (ffSplitMathSpans, shared with ffFormatText) and "..."/\u201c...\u201d
// quoted spans are left completely untouched; a bare "'" is deliberately NOT treated as a quote
// delimiter since an apostrophe in an ordinary contraction ("don't") is far too common to use
// safely as a span boundary.
// \u2194 (the double-headed arrow, "<->") joins \u2192/\u21cc here so all three reaction/relation
// arrows this module can produce are spaced consistently.
var FF_ALWAYS_BINARY_RE = /[ \t]*(<=|>=|[=\u00d7\u00f7\u00b1\u2248\u2192\u2194\u21cc<>\u2264\u2265\u2260])[ \t]*/g;
var FF_PLUS_GLUED_RE = /(?<=[A-Za-z0-9)])(\+)(?=[A-Za-z0-9(])/g;
var FF_MINUS_GLUED_RE = /(?<=[0-9)])(-)(?=[0-9(])/g;
var FF_PLUSMINUS_SPACED_RE = /(?<=[A-Za-z0-9)])[ \t]+([+\-])[ \t]+(?=[A-Za-z0-9(])/g;
var FF_BRACKET_OPEN_SPACE_RE = /\([ \t]+/g;
var FF_BRACKET_CLOSE_SPACE_RE = /[ \t]+\)/g;
var FF_QUOTE_SPAN_RE = /"[^"\n]*"|\u201c[^\u201d\n]*\u201d/g;

// Deliberately excludes single-letter SI units (m, s, g, N, J, A, K, V, T, F, C, L, W...) --
// those collide too easily with element symbols/variable names (e.g. a bare "5N" could in theory
// be a malformed chemical label) for a blind digit-adjacency heuristic to apply safely. Only
// 2+-letter abbreviations, which no NEET chemical formula or variable name collides with, are
// auto-spaced. Sorted longest-first so "mmol" is tried before "mol" matches a prefix of it.
var FF_UNITS = ['kHz', 'MHz', 'GHz', 'mmol', 'kcal', 'torr', 'atm', 'cal', 'kJ', 'keV', 'MeV', 'rpm', 'ppm', 'mol', 'kg', 'mg', 'cm', 'mm', 'km', 'nm', 'pm', 'ms', 'min', 'hr'];
var FF_UNIT_ALT = FF_UNITS.slice().sort(function (a, b) { return b.length - a.length; }).join('|');
var FF_UNIT_NOSPACE_RE = new RegExp('(\\d(?:\\.\\d+)?)(' + FF_UNIT_ALT + ')\\b', 'g');
var FF_UNIT_MULTISPACE_RE = new RegExp('(\\d(?:\\.\\d+)?)[ \\t]{2,}(' + FF_UNIT_ALT + ')\\b', 'g');

function ffSplitQuotedSpans(text) {
  var re = new RegExp(FF_QUOTE_SPAN_RE.source, 'g');
  var parts = [], last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push({ quoted: false, text: text.slice(last, m.index) });
    parts.push({ quoted: true, text: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push({ quoted: false, text: text.slice(last) });
  return parts;
}

// A reaction-condition marker ("\u2192{...}"/"\u21cc{...}", see ffScanLineStructures' own comment
// for the full convention) is carved out and left completely untouched by ffTidySegment below --
// same reasoning as the quoted-span carve-out just above: this general-purpose operator-spacing
// pass would otherwise insert its usual " \u2192 " around the bare arrow character, which pushes a
// space in between the arrow and "{" that was never there, defeating the point of a canonical,
// tight stored shape (the preview parser already tolerates that stray space if it happens some
// other way, but there is no reason to let this pass be the one that introduces it).
var FF_ARROW_COND_SPAN_RE = /[\u2192\u21cc][ \t]?\{[^{}\n]*\}/g;
function ffSplitArrowCondSpans(text) {
  var re = new RegExp(FF_ARROW_COND_SPAN_RE.source, 'g');
  var parts = [], last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push({ arrowcond: false, text: text.slice(last, m.index) });
    parts.push({ arrowcond: true, text: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push({ arrowcond: false, text: text.slice(last) });
  return parts;
}

function ffTidySegment(text, acc) {
  text = ffNormalizeSciNotation(text, acc);

  text = text.replace(FF_ALWAYS_BINARY_RE, function (full, op) {
    var repl = ' ' + op + ' ';
    if (full === repl) return full;
    acc.count++;
    return repl;
  });
  var plusMinusRepl = function (full, op) {
    var repl = ' ' + op + ' ';
    if (full === repl) return full;
    acc.count++;
    return repl;
  };
  text = text.replace(FF_PLUS_GLUED_RE, plusMinusRepl);
  text = text.replace(FF_MINUS_GLUED_RE, plusMinusRepl);
  text = text.replace(FF_PLUSMINUS_SPACED_RE, plusMinusRepl);

  text = text.replace(FF_UNIT_MULTISPACE_RE, function (full, num, unit) { acc.count++; return num + ' ' + unit; });
  text = text.replace(FF_UNIT_NOSPACE_RE, function (full, num, unit) { acc.count++; return num + ' ' + unit; });

  text = text.replace(FF_BRACKET_OPEN_SPACE_RE, function (full) { if (full === '(') return full; acc.count++; return '('; });
  text = text.replace(FF_BRACKET_CLOSE_SPACE_RE, function (full) { if (full === ')') return full; acc.count++; return ')'; });
  return text;
}

function ffTidyEquations(text) {
  if (!text) return { text: text, count: 0 };
  var acc = { count: 0 };
  var out = ffSplitStructBlocks(text).map(function (sp) {
    if (sp.struct) return sp.text;
    var mathParts = ffSplitMathSpans(sp.text);
    return mathParts.map(function (part) {
      if (part.math) return part.text;
      var quoteParts = ffSplitQuotedSpans(part.text);
      return quoteParts.map(function (qp) {
        if (qp.quoted) return qp.text;
        var acParts = ffSplitArrowCondSpans(qp.text);
        return acParts.map(function (ap) { return ap.arrowcond ? ap.text : ffTidySegment(ap.text, acc); }).join('');
      }).join('');
    }).join('');
  }).join('');
  out = out.replace(/^[ \t]+|[ \t]+$/g, ''); // trims stray horizontal whitespace at the very edges only -- never a newline, so paragraph breaks are untouched
  return { text: out, count: acc.count };
}

// ---------------- Chapter check (hints only, nothing is changed automatically) ----------------
// Scans one section's text for suspicious spots a fast typist is likely to have left behind.
// Every issue carries a character offset into the exact text passed in, directly usable as a
// textarea selectionStart/End -- no line/column bookkeeping needed since JS strings already index
// the same way a textarea's value does.
var FF_MOJIBAKE_RE = /\uFFFD|\u00c3[\u0080-\u00BF]|\u00e2\u20ac[\u0080-\u009D]/g;
var FF_LONE_CHAR_LINE_RE = /^[A-Za-z0-9]$/;

function ffCheckSectionIssues(text) {
  var issues = [];
  if (!text) return issues;

  // Unbalanced brackets: a '(' is pushed, a ')' pops the most recent one; a ')' with nothing to
  // pop is flagged immediately, and anything left on the stack once scanning ends (an opening
  // bracket with no matching close) is flagged at the end.
  var stack = [];
  for (var i = 0; i < text.length; i++) {
    if (text[i] === '(') stack.push(i);
    else if (text[i] === ')') {
      if (stack.length) stack.pop();
      else issues.push({ type: 'unbalanced_brackets', message: 'Unmatched closing bracket ")"', offset: i, length: 1 });
    }
  }
  stack.forEach(function (idx) {
    issues.push({ type: 'unbalanced_brackets', message: 'Unmatched opening bracket "("', offset: idx, length: 1 });
  });

  // A recognized structural span (a fraction -- at any nesting depth, see ffScanLineStructures --
  // or a sqrt/vec/abs span) is the only legitimate home for a "/" in this editor's stored format;
  // any other "/" is flagged as a lone slash. Using the real span list here (instead of a
  // non-nesting-aware regex) is what keeps a valid nested fraction like "(e / (e / m_{e}))" from
  // ever false-flagging either of its two slashes.
  var structuralSpans = ffFindStructuralSpans(text);
  function ffInsideStructuralSpan(pos) {
    return structuralSpans.some(function (span) { return pos >= span[0] && pos < span[1]; });
  }
  var slashRe = /\//g, sm;
  while ((sm = slashRe.exec(text))) {
    if (!ffInsideStructuralSpan(sm.index)) issues.push({ type: 'lone_slash', message: 'A "/" here is not inside a fraction', offset: sm.index, length: 1 });
  }

  // Empty fraction slot: a fraction span (any nesting depth) where either side is blank once
  // trimmed -- found via the same structural scan, so "( / (e / m_{e}))" catches the outer empty
  // numerator without needing to special-case nesting.
  var lines0 = text.split('\n'), lineOffset = 0;
  for (var li0 = 0; li0 < lines0.length; li0++) {
    (function (line, offset) {
      ffScanLineStructures(line, function (run, start, end) {
        if (run.type === 'fraction' && (!run.num || !run.den)) {
          issues.push({ type: 'empty_fraction_slot', message: 'This fraction has an empty slot', offset: offset + start, length: end - start });
        }
      });
    })(lines0[li0], lineOffset);
    lineOffset += lines0[li0].length + 1;
  }

  // An arrow-condition marker with no closing "}" before the line ends -- the same "leftover,
  // unfilled marker" idea as the raw_marker check just below, for the newer "\u2192{...}" shape.
  var arrowOpenRe = /[\u2192\u21cc][ \t]?\{/g, aom;
  while ((aom = arrowOpenRe.exec(text))) {
    var braceAt = aom.index + aom[0].length - 1;
    var nextClose = text.indexOf('}', braceAt);
    var nextNl = text.indexOf('\n', braceAt);
    if (nextClose === -1 || (nextNl !== -1 && nextClose > nextNl)) {
      issues.push({ type: 'unclosed_arrow_marker', message: 'Reaction condition marker has no closing "}"', offset: aom.index, length: aom[0].length });
    }
  }

  var doubleSpaceRe = / {2,}/g, dm;
  while ((dm = doubleSpaceRe.exec(text))) {
    issues.push({ type: 'double_space', message: 'Double space', offset: dm.index, length: dm[0].length });
  }

  // A literal ASCII '^' or '_' surviving in the final text is always a leftover marker -- every
  // legitimate use (caret exponents, the fraction-insert template's placeholders) is meant to be
  // typed over or converted away before saving, never stored as-is. The negative lookahead
  // excludes the one STORED (not transient) marker shape, "_{...}"/"^{...}" (FF_MARKER_RE,
  // ffRenderMarkersHtml's own) -- that one is deliberately additive and kept in the final text
  // forever, rendered as real sub/superscript wherever a person sees it, so it must never be
  // flagged here as leftover cleanup the admin forgot to finish. A bare "^"/"_" with no matching
  // "{...}" right after it (an incomplete/malformed marker, or any other stray use) still is.
  var markerRe = /[\^_](?!\{[^{}\n]+\})/g, mkm;
  while ((mkm = markerRe.exec(text))) {
    issues.push({ type: 'raw_marker', message: 'Leftover "' + mkm[0] + '" marker', offset: mkm.index, length: 1 });
  }

  var mojibakeRe = new RegExp(FF_MOJIBAKE_RE.source, 'g'), mjm;
  while ((mjm = mojibakeRe.exec(text))) {
    issues.push({ type: 'mojibake', message: 'Possible mojibake or replacement character', offset: mjm.index, length: mjm[0].length });
  }

  var lines = text.split('\n'), offset = 0;
  for (var li = 0; li < lines.length; li++) {
    var line = lines[li];
    if (FF_LONE_CHAR_LINE_RE.test(line.trim())) {
      issues.push({ type: 'lone_char_line', message: 'A single character stands alone on its own line', offset: offset, length: line.length });
    }
    // Figure marker: the Chapter check deliberately warns on nothing else about this line (see
    // this file's own figure-marker header) -- only an empty caption, or a line that starts like
    // a figure marker but doesn't actually parse as one (missing "|", missing closing "]]"...).
    var figMatch = FF_FIGURE_MARKER_RE.exec(line);
    if (figMatch) {
      if (!figMatch[2].trim()) {
        issues.push({ type: 'empty_figure_caption', message: 'This figure has no caption', offset: offset, length: line.length });
      }
    } else if (FF_FIGURE_MARKER_OPEN_RE.test(line)) {
      issues.push({ type: 'malformed_figure_marker', message: 'This figure marker is not in the expected "[[figure: path | caption]]" shape', offset: offset, length: line.length });
    }
    offset += line.length + 1;
  }

  // A "[[struct]]...[[/struct]]" block's own content is a precise character grid, and a
  // well-formed figure marker's own storage path is an opaque filename -- every OTHER check above
  // would misfire inside either (a bond's lone "/", a single-character atom label on its own
  // line, the padding spaces holding columns aligned, the "/" in "ncert-figures/<hex>.webp"...),
  // so anything found there is dropped as a single blanket post-filter rather than threading a
  // guard through each individual check. The figure marker's OWN two checks just above
  // (empty_figure_caption/malformed_figure_marker) are deliberately exempt -- they are the one
  // thing that's still allowed, and meant, to fire on a figure marker line itself.
  var structSpans = ffFindStructBlockSpans(text);
  if (structSpans.length) {
    issues = issues.filter(function (iss) {
      if (iss.type === 'empty_figure_caption' || iss.type === 'malformed_figure_marker') return true;
      return !structSpans.some(function (sp) { return iss.offset >= sp[0] && iss.offset < sp[1]; });
    });
  }

  issues.sort(function (a, b) { return a.offset - b.offset; });
  return issues;
}

// ---------------- Subscript/superscript markers ----------------
// Additive, plain-text-stored markers for a subscript/superscript this module's existing Unicode
// digit maps (FF_SUB_DIGIT_MAP/FF_SUP_DIGIT_MAP) can't cover -- there is no Unicode subscript
// form for a capital letter (or most non-digit content), so "n_{A}"/"x^{B}" store the admin's
// intent as plain ASCII instead, exactly like a formula's own "(a / b)" fraction notation already
// does. One or more characters inside the braces, no nested braces and never spanning a newline
// (a multi-line selection was never meant to become one sub/superscript). Purely additive: every
// existing convention (Unicode subscript digits, caret superscripts, H2O-style molecular
// formulas) is completely untouched by this -- the two systems simply never overlap, since
// FF_MARKER_RE only ever matches the new "_{...}"/"^{...}" shape, never a bare digit or caret.
var FF_MARKER_RE = /([_^])\{([^{}\n]+)\}/g;

// Renders `text` as HTML, converting every "_{...}"/"^{...}" marker into a real <sub>/<sup>
// element and escaping everything else (markers included) through `escapeFn` -- the caller's own
// HTML-escaper, since this module deliberately owns no DOM/HTML-escaping logic of its own (see
// ffParsePreview's own "plain text only, never HTML" contract, which this extends rather than
// breaks: the caller still builds every byte of the final markup, this just tells it where the
// sub/sup boundaries are). Used by every renderer of stored section text that shows it to a
// person -- admin-ncert-content.html's live preview panel and fraction pop-up preview, and
// chat.html's own "From NCERT" quote card (a small, independently-escaping duplicate there, since
// chat.html doesn't load this file) -- never for text that only ever reaches the AI model, which
// is sent with the marker untouched (see this module's header for why: the marker is plain ASCII
// either way, so a model asked to quote it verbatim has nothing to round-trip-corrupt).
function ffRenderMarkersHtml(text, escapeFn) {
  text = text == null ? '' : String(text);
  var re = new RegExp(FF_MARKER_RE.source, 'g');
  var out = '', last = 0, m;
  while ((m = re.exec(text))) {
    out += escapeFn(text.slice(last, m.index));
    var tag = m[1] === '_' ? 'sub' : 'sup';
    out += '<' + tag + '>' + escapeFn(m[2]) + '</' + tag + '>';
    last = m.index + m[0].length;
  }
  out += escapeFn(text.slice(last));
  return out;
}

// ---------------- Live preview parsing ----------------
// Pure, DOM-free parse of one section's text into display blocks: a run of consecutive lines
// containing " | " becomes a 'table' block (rows of trimmed cells); every other line becomes a
// 'line' block broken into plain-text runs and one run per recognized structural span ('fraction',
// 'sqrt', 'vec', 'abs', 'arrowcond' -- see each shape's own comment below). Returns structured data
// only, never HTML -- the caller (admin-ncert-content.html, which already owns escapeHtml) builds
// the escaped markup via ffRenderRunsHtml below, keeping this module's existing "plain text only,
// never HTML" contract intact (ffRenderMarkersHtml is the one pre-existing, deliberate exception;
// ffRenderRunsHtml is the other, for the same reason -- see its own comment). Detection here is
// deliberately more lenient than ffCheckSectionIssues/ffConvertFractions (optional spaces around a
// fraction's slash, since this is read-only display and can never alter the stored text) -- it is
// fine to show a fraction visual slightly before the admin has finished typing the canonical
// "(a / b)" spacing. A run's own text (a fraction's num/den, a sqrt/vec's content) can itself
// contain a "_{...}"/"^{...}" marker, or even another structural span nested inside it (e.g. a
// fraction inside a fraction's own denominator, "(e / (e / m_{e}))") -- always stored as the exact
// substring, never pre-parsed here; ffRenderRunsHtml below re-parses each one, recursively, only at
// render time, which is what makes every shape (fraction/sqrt/vec/abs/arrowcond) nest inside any
// other for free, with no special-casing anywhere.
//
// Stored plain-text conventions this function (and ffCheckSectionIssues, kept in step with it)
// recognizes, every one additive and never colliding with an existing convention:
//  - Fraction (existing, now nesting-aware): "(num / den)". num or den may itself be a
//    parenthesized fraction, e.g. "(e / (e / m_{e}))" -- matched via real bracket-depth counting,
//    not a fixed-depth regex, so nesting to any depth works, and still requires exactly ONE
//    slash at the group's own top level (ignoring further-nested parens inside it) to be
//    recognized as a fraction at all -- the same "one unambiguous cue" philosophy as every other
//    rule in this file.
//  - Square root: "\u221A(expression)" -- a literal radical sign immediately followed by a
//    parenthesized group, exactly as NEET content already writes it by hand.
//  - Vector: "vec(expression)" -- deliberately plain ASCII, not a combining character (see this
//    file's own header: no private-use or combining forms, for reliable cross-platform rendering).
//  - Absolute value: "|expression|" -- the two "|" must each have no whitespace touching them on
//    the inside (no space right after the opening one or right before the closing one). That gap
//    is what keeps this from ever colliding with ffIsTableLine's own " | " (space-pipe-space)
//    table-row convention below: a real table separator always has a space on both sides, an abs
//    value never does.
//  - Reaction condition above/below a reaction arrow: "\u2192{above text}" shows "above text"
//    stacked above the arrow; "\u2192{above text; below text}" (a single literal ";" splits the
//    two slots) shows one above and one below. Works after \u2192 or \u21cc (the two "reaction"
//    arrows; \u2191/\u2193 are gas/precipitate markers, not reaction direction, so excluded on
//    purpose). A single optional space between the arrow and "{" is tolerated (ffTidyEquations'
//    own operator-spacing pass can legitimately insert exactly one there) but not required.
//    Deliberately NOT the task's own first-suggested "|" split for the two slots -- that collides
//    head-on with the " | " table convention the moment a line has both (a reaction with a
//    condition AND, elsewhere, an actual table row would misparse); ";" collides with nothing.
var FF_ARROW_COND_ARROWS = { '\u2192': 1, '\u21cc': 1 };

// Index just past the ')' matching the '(' at text[openIdx], or -1 if it never balances.
function ffFindMatchingParen(text, openIdx) {
  var depth = 0;
  for (var i = openIdx; i < text.length; i++) {
    if (text[i] === '(') depth++;
    else if (text[i] === ')') { depth--; if (depth === 0) return i; }
  }
  return -1;
}

// The index of the one and only '/' sitting at paren-depth 0 within `inner` (which itself carries
// no wrapping parens of its own), or -1 if there is zero or more than one -- the latter is treated
// as "not a fraction" here (a further-nested paren's own internal slash, at depth > 0, never
// counts), same single-unambiguous-cue philosophy as the rest of this file.
function ffTopLevelSlashIndex(inner) {
  var depth = 0, idx = -1, count = 0;
  for (var i = 0; i < inner.length; i++) {
    var c = inner[i];
    if (c === '(') depth++;
    else if (c === ')') depth--;
    else if (c === '/' && depth === 0) { idx = i; count++; }
  }
  return count === 1 ? idx : -1;
}

// One shared scan, used by both ffPreviewLineRuns (builds the display run list) and
// ffFindStructuralSpans (just needs the character ranges, for the Chapter check) -- `onMatch(run,
// start, end)` fires once per recognized structural span, in left-to-right order, with `run` the
// exact object ffPreviewLineRuns would emit for it. Never crosses a line boundary (the caller
// always passes one line at a time), matching every other fraction rule in this file.
function ffScanLineStructures(line, onMatch) {
  var i = 0, n = line.length;
  while (i < n) {
    var ch = line[i];
    if (ch === '\u221A' && line[i + 1] === '(') {
      var closeS = ffFindMatchingParen(line, i + 1);
      if (closeS !== -1) {
        onMatch({ type: 'sqrt', content: line.slice(i + 2, closeS) }, i, closeS + 1);
        i = closeS + 1; continue;
      }
    }
    if (line.slice(i, i + 4) === 'vec(') {
      var closeV = ffFindMatchingParen(line, i + 3);
      if (closeV !== -1) {
        onMatch({ type: 'vec', content: line.slice(i + 4, closeV) }, i, closeV + 1);
        i = closeV + 1; continue;
      }
    }
    if (FF_ARROW_COND_ARROWS[ch]) {
      var braceIdx = -1;
      if (line[i + 1] === '{') braceIdx = i + 1;
      else if (line[i + 1] === ' ' && line[i + 2] === '{') braceIdx = i + 2;
      if (braceIdx !== -1) {
        var closeB = line.indexOf('}', braceIdx);
        if (closeB !== -1) {
          var condInner = line.slice(braceIdx + 1, closeB);
          var semi = condInner.indexOf(';');
          var above = (semi !== -1 ? condInner.slice(0, semi) : condInner).trim();
          var below = semi !== -1 ? condInner.slice(semi + 1).trim() : null;
          onMatch({ type: 'arrowcond', arrow: ch, above: above || null, below: below || null }, i, closeB + 1);
          i = closeB + 1; continue;
        }
      }
    }
    if (ch === '(') {
      var closeF = ffFindMatchingParen(line, i);
      if (closeF !== -1) {
        var inner2 = line.slice(i + 1, closeF);
        var slashIdx = ffTopLevelSlashIndex(inner2);
        if (slashIdx !== -1) {
          onMatch({ type: 'fraction', num: inner2.slice(0, slashIdx).trim(), den: inner2.slice(slashIdx + 1).trim() }, i, closeF + 1);
          i = closeF + 1; continue;
        }
      }
      i++; continue; // not fraction-shaped -- a literal '(' character, scan on into its own content
    }
    if (ch === '|' && line[i + 1] !== ' ' && line[i + 1] !== undefined) {
      var j = i + 1;
      while (j < n && line[j] !== '|') j++;
      if (j < n && line[j - 1] !== ' ' && j > i + 1) {
        onMatch({ type: 'abs', content: line.slice(i + 1, j) }, i, j + 1);
        i = j + 1; continue;
      }
    }
    i++;
  }
}

function ffPreviewLineRuns(line) {
  var runs = [], last = 0;
  ffScanLineStructures(line, function (run, start, end) {
    if (start > last) runs.push({ type: 'text', value: line.slice(last, start) });
    runs.push(run);
    last = end;
  });
  if (last < line.length || runs.length === 0) runs.push({ type: 'text', value: line.slice(last) });
  return runs;
}

// Every recognized structural span across the whole (possibly multi-line) `text`, as absolute
// [start, end) character ranges -- used only by ffCheckSectionIssues, to tell a slash/bracket that
// is legitimately part of a fraction/sqrt/vec/abs span (at any nesting depth) from one that is not,
// without duplicating ffScanLineStructures' own detection rules.
function ffFindStructuralSpans(text) {
  var spans = [], lines = text.split('\n'), offset = 0;
  for (var li = 0; li < lines.length; li++) {
    var line = lines[li];
    ffScanLineStructures(line, function (run, start, end) { spans.push([offset + start, offset + end]); });
    offset += line.length + 1;
  }
  return spans;
}

// Recursively renders `runs` (ffPreviewLineRuns' own output) to HTML. `leafFn(text)` converts one
// leaf text string to HTML -- the caller's own combination of escaping and whatever else it wants
// at the leaf level (admin-ncert-content.html's live preview passes a plain
// "FormulaFormat.renderMarkersHtml(t, escapeHtml)"; the formula-from-image dialog passes its own
// fkImgEscapeWithUncertain, which additionally highlights "[?...?]" spans) -- everything else
// (which span gets which wrapping markup, and the recursion that makes nesting work) lives here
// once, never duplicated across the 3 call sites that need it. A fraction's num/den, and a sqrt/
// vec/abs's own content, are always stored as plain strings (see ffPreviewLineRuns' own comment on
// why) -- re-running ffPreviewLineRuns on each of those strings right here, at render time, is
// exactly what makes any shape nest inside any other to any depth, with nothing extra to maintain.
function ffRenderRunsHtml(runs, leafFn) {
  return runs.map(function (run) {
    if (run.type === 'text') return leafFn(run.value);
    if (run.type === 'fraction') {
      return '<span class="ncert-preview-frac">' +
        '<span class="ncert-preview-frac-num">' + ffRenderRunsHtml(ffPreviewLineRuns(run.num), leafFn) + '</span>' +
        '<span class="ncert-preview-frac-den">' + ffRenderRunsHtml(ffPreviewLineRuns(run.den), leafFn) + '</span>' +
        '</span>';
    }
    if (run.type === 'sqrt') {
      return '<span class="ncert-preview-sqrt"><span class="ncert-preview-sqrt-rad" aria-hidden="true">\u221A</span>' +
        '<span class="ncert-preview-sqrt-body">' + ffRenderRunsHtml(ffPreviewLineRuns(run.content), leafFn) + '</span></span>';
    }
    if (run.type === 'vec') {
      return '<span class="ncert-preview-vec">' + ffRenderRunsHtml(ffPreviewLineRuns(run.content), leafFn) + '</span>';
    }
    if (run.type === 'abs') {
      return '<span class="ncert-preview-abs">' + ffRenderRunsHtml(ffPreviewLineRuns(run.content), leafFn) + '</span>';
    }
    if (run.type === 'arrowcond') {
      var html = '';
      if (run.above) html += '<span class="ncert-preview-arrow-above">' + ffRenderRunsHtml(ffPreviewLineRuns(run.above), leafFn) + '</span>';
      html += '<span class="ncert-preview-arrow-glyph">' + leafFn(run.arrow) + '</span>';
      if (run.below) html += '<span class="ncert-preview-arrow-below">' + ffRenderRunsHtml(ffPreviewLineRuns(run.below), leafFn) + '</span>';
      return '<span class="ncert-preview-arrowcond">' + html + '</span>';
    }
    return '';
  }).join('');
}

function ffIsTableLine(line) {
  return line.indexOf(' | ') !== -1;
}

function ffParsePreview(text) {
  var lines = (text || '').split('\n');
  var blocks = [], i = 0;
  while (i < lines.length) {
    // A "[[struct]]"/"[[/struct]]" block (see ffSplitStructBlocks' own header) is an opaque,
    // multi-line unit -- never split into 'line'/'fraction' runs the way ordinary text is, and
    // never merged into a 'table' block even if one of its rows happens to contain " | ". The
    // marker lines themselves are consumed here, never part of the block's own content.
    if (lines[i].trim() === '[[struct]]') {
      var structLines = [];
      i++;
      while (i < lines.length && lines[i].trim() !== '[[/struct]]') { structLines.push(lines[i]); i++; }
      if (i < lines.length) i++; // consume the closing marker line too, if one was actually found
      blocks.push({ type: 'struct', content: structLines.join('\n') });
      continue;
    }
    // A well-formed figure marker is its own block, checked BEFORE the table-line check below --
    // its own "|" would otherwise read as a (bogus) single-column table row, since ffIsTableLine
    // only ever looks for the literal substring " | " anywhere on the line.
    var fm = FF_FIGURE_MARKER_RE.exec(lines[i]);
    if (fm) {
      blocks.push({ type: 'figure', path: fm[1], caption: fm[2] });
      i++;
      continue;
    }
    if (ffIsTableLine(lines[i])) {
      var rows = [];
      while (i < lines.length && ffIsTableLine(lines[i])) {
        rows.push(lines[i].split(' | ').map(function (c) { return c.trim(); }));
        i++;
      }
      blocks.push({ type: 'table', rows: rows });
      continue;
    }
    blocks.push({ type: 'line', runs: ffPreviewLineRuns(lines[i]) });
    i++;
  }
  return blocks;
}

// Renders a "[[struct]]" block's own content (already stripped of its marker lines, see
// ffParsePreview above) as HTML: one fixed-width "ch"-unit inline-block span per CHARACTER, so
// alignment holds regardless of whatever a particular monospace font does with a Unicode
// subscript digit's own glyph metrics -- every span is forced to the exact same box width via
// CSS, with the glyph itself centered inside it, so a slanted bond and the atom cell it meets
// line up by construction, not by hoping the font cooperates. A literal space character uses
// "&nbsp;" rather than an ordinary escaped space, since a lone space text node inside an
// inline-block span is the one thing a browser might otherwise collapse away. Never parses markers
// or fractions inside -- a struct block's content is a precise character grid, nothing else (see
// this module's own header on why), so `escapeFn` here only ever needs to HTML-escape, not call
// ffRenderMarkersHtml.
function ffRenderStructBlockHtml(content, escapeFn) {
  var lines = (content == null ? '' : String(content)).split('\n');
  var rowsHtml = lines.map(function (line) {
    var charsHtml = '';
    for (var i = 0; i < line.length; i++) {
      var ch = line[i];
      charsHtml += '<span class="ncert-struct-char">' + (ch === ' ' ? '&nbsp;' : escapeFn(ch)) + '</span>';
    }
    return '<div class="ncert-struct-row">' + (charsHtml || '<span class="ncert-struct-char">&nbsp;</span>') + '</div>';
  });
  return '<div class="ncert-struct-block">' + rowsHtml.join('') + '</div>';
}

// ---------------- Smart typing (trigger-based, cursor-local formatting) ----------------
// admin-ncert-content.html's "Smart typing" toggle calls ffSmartTypingTransform once per trigger
// keystroke (space, Enter, closing bracket, Tab) with a small bounded window of plain text ending
// exactly where the trigger lands (never the whole section -- a fixed-size window is what keeps
// this O(1) regardless of document length; see admin-ncert-content.html's own window-extraction
// comment for how that window is kept token-boundary-safe). Every rule here only ever rewrites a
// SUFFIX of that window -- the token/expression just completed -- returning {start, text} meaning
// "ctx.slice(start) becomes text"; null means no rule matched, so nothing happens at all, same
// "when unsure, do nothing" rule the rest of this module already follows.
//
// Reuses ffFormatText (molecular formulas/ions/isotopes, the existing "->"/"=>" arrows, scientific
// notation, caret superscript, "N deg" -> degree) and ffTidyEquations (operator spacing, with its
// own ion-charge/hyphenated-word/quoted-span safeguards already built in) as the generic fallback,
// rather than re-implementing any of that detection. The handful of genuinely new patterns this
// feature adds -- inline "a/b" fractions, 6 new symbol substitutions, "_3" subscript, "x"/"*"
// between two literal numbers -- are kept as their own small functions instead of being folded
// into ffFormatSegment itself, so the existing "Format formula" button, "Tidy equations" and paste
// auto-format keep exactly their previously-tested behavior.

// Unlike the fraction/multiply/underscore rules below, a symbol is often NOT the very last thing
// typed before the trigger -- "x>=3 " finishes with "3", not "=", so the sequence sits a couple of
// characters BEFORE the end of ctx by the time the trigger fires. Searching only the last
// FF_SMART_SYMBOL_LOOKBACK characters (comfortably more than the longest pattern here) rather than
// the whole (possibly 200-character) window keeps this from ever reaching back into unrelated
// earlier text that happens to contain one of these rare sequences.
var FF_SMART_SYMBOL_RE = /<->|<=>|>=|<=|\+-|!=|~=|->/g;
var FF_SMART_SYMBOL_MAP = {
  '<->': '\u2194', '<=>': '\u21cc', '>=': '\u2265', '<=': '\u2264',
  '+-': '\u00b1', '!=': '\u2260', '~=': '\u2248', '->': '\u2192',
};
var FF_SMART_SYMBOL_LOOKBACK = 12;
function ffSmartSymbol(ctx) {
  var sliceStart = Math.max(0, ctx.length - FF_SMART_SYMBOL_LOOKBACK);
  var near = ctx.slice(sliceStart);
  var re = new RegExp(FF_SMART_SYMBOL_RE.source, 'g');
  var last = null, m;
  while ((m = re.exec(near))) last = m;
  if (!last) return null;
  var start = sliceStart + last.index;
  var matchEnd = start + last[0].length;
  return { start: start, text: FF_SMART_SYMBOL_MAP[last[0]] + ctx.slice(matchEnd) };
}

// "3 x 4" / "3 * 4" -> "3 \u00d7 4". Requires an explicit space on BOTH sides of the x/* so the
// very common algebraic shorthand "3x" (three times the variable x, not "three times four") is
// never touched, and requires a literal DIGIT (not a variable) on both sides too, since "a x b" has
// no comparably unambiguous cue the way two literal numbers do.
var FF_SMART_MULTIPLY_RE = /(\d(?:\.\d+)?)([ \t]+)[x*]([ \t]+)(\d(?:\.\d+)?)$/;
function ffSmartMultiply(ctx) {
  var m = FF_SMART_MULTIPLY_RE.exec(ctx);
  if (!m) return null;
  var opStart = m.index + m[1].length + m[2].length;
  return { start: opStart, text: '\u00d7' + ctx.slice(opStart + 1) };
}

// "_3" / "_-2" -> subscript -- the underscore counterpart to the existing caret-to-superscript
// rule (ffNormalizeCaret), which this deliberately mirrors character-for-character.
var FF_SMART_UNDERSCORE_RE = /_(-?[0-9]+[+-]?|[+-])$/;
function ffSmartUnderscoreSub(ctx) {
  var m = FF_SMART_UNDERSCORE_RE.exec(ctx);
  if (!m) return null;
  return { start: m.index, text: ffMapChars(m[1], FF_SUB_DIGIT_MAP) };
}

// Inline single-line fractions: "3/4", "a/b", "(x+1)/(x-1)", "mv/r" -> "(3 / 4)" etc. Narrow
// operand shapes on purpose: a short bare alnum run with no operators (an expression with one, like
// "x+1", must be parenthesised first -- same as the task's own example) or a single non-nested
// parenthesised group. Everything below this is an explicit guard against one real false positive
// this shape can otherwise produce; "when unsure, do nothing" wins every one of them.
var FF_SMART_FRACTION_OPERAND = '(?:\\([^()]{1,30}\\)|[A-Za-z0-9]{1,6})';
var FF_SMART_FRACTION_RE = new RegExp('(' + FF_SMART_FRACTION_OPERAND + ')\\/(' + FF_SMART_FRACTION_OPERAND + ')$');
// Unit-like and ordinary-English word pairs that look exactly like a bare fraction but never are
// one -- the task's own requested "one place" to keep this list; extend here, nowhere else, if a
// real false positive turns up in practice. Keyed both as typed and lowercased, since the prose
// pairs are never meant to be case-sensitive (an "And/Or" at a sentence start must still match).
var FF_SMART_FRACTION_DENYLIST = {};
[
  // unit-like pairs (physics/chem case matters in principle, but a lowercase fallback is kept too)
  'm/s', 'km/h', 'km/hr', 'm/s2', 'cm/s', 'mm/s', 'rad/s', 'g/cm3', 'g/mL', 'kg/m3', 'mol/L',
  'mol/dm3', 'g/mol', 'J/K', 'J/kg', 'N/m', 'N/kg', 'N/m2', 'C/kg', 'V/m', 'W/m2', 'cal/g',
  'mg/L', 'mL/min', 'mg/mL', 'mg/kg', 'km/s', 'rev/min', 'm/min',
  // ordinary English word pairs, never a fraction
  'and/or', 'he/she', 'his/her', 'him/her', 'she/he', 'her/him', 'yes/no', 'on/off',
  'true/false', 'pass/fail', 'either/or', 'his/hers',
].forEach(function (s) { FF_SMART_FRACTION_DENYLIST[s] = true; FF_SMART_FRACTION_DENYLIST[s.toLowerCase()] = true; });
// A figure/page/equation/etc reference immediately before the match -- "Fig. 3/4" means figures 3
// and 4, not three-quarters.
var FF_SMART_FRACTION_REF_WORD_RE = /(?:fig|figure|page|pg|p|eq|equation|table|ch|chapter|section|sec|no|q|question)\.?[ \t]*$/i;
function ffSmartFractionLooksLikeYear(s) { return /^(?:19|20)\d{2}$/.test(s); }

function ffSmartFraction(ctx) {
  var m = FF_SMART_FRACTION_RE.exec(ctx);
  if (!m) return null;
  var start = m.index;
  // Still inside an unbroken "protocol://..." run right up to this match -- a URL, not a fraction.
  if (/:\/\/[^\s]*$/.test(ctx.slice(0, start))) return null;
  // Another '/' sits immediately before this match -- a multi-part date/path, e.g. "3/4/2024"
  // (typed continuously, the trigger only fires once, after the whole thing).
  if (start > 0 && ctx[start - 1] === '/') return null;
  if (FF_SMART_FRACTION_DENYLIST[m[0]] || FF_SMART_FRACTION_DENYLIST[m[0].toLowerCase()]) return null;
  if (FF_SMART_FRACTION_REF_WORD_RE.test(ctx.slice(0, start))) return null;
  // An academic-year-style range ("2023/2024"), not a fraction.
  if (ffSmartFractionLooksLikeYear(m[1]) && ffSmartFractionLooksLikeYear(m[2])) return null;
  return { start: start, text: '(' + m[1] + ' / ' + m[2] + ')' };
}

// Composes every rule above in sequence over a working copy of ctx -- not "try each until one
// matches, stop", since a real keystroke often wants more than one of them at once: "x>=3 " should
// both become the "\u2265" symbol AND pick up the spacing ffTidyEquations would add around it
// ("x \u2265 3"), in one trigger, not two. ffFormatText (molecular formulas/ions/isotopes, the
// existing "->"/"=>" arrows, scientific notation, caret superscript, "N deg") and ffTidyEquations
// (operator spacing, its own ion-charge/hyphenated-word/quoted-span safeguards already built in)
// run last, over whatever the narrower rules already produced, covering everything else this
// task's spec asks for without any of it being reimplemented here. Returns null (nothing changed)
// unless the whole pipeline together produced a different string than ctx.
function ffSmartTypingTransform(ctx) {
  if (!ctx) return null;
  var working = ctx;
  var frac = ffSmartFraction(working);
  if (frac) working = working.slice(0, frac.start) + frac.text;
  var sym = ffSmartSymbol(working);
  if (sym) working = working.slice(0, sym.start) + sym.text;
  var mul = ffSmartMultiply(working);
  if (mul) working = working.slice(0, mul.start) + mul.text;
  var under = ffSmartUnderscoreSub(working);
  if (under) working = working.slice(0, under.start) + under.text;
  working = ffFormatText(working).text;
  working = ffTidyEquations(working).text;
  if (working === ctx) return null;
  return { start: 0, text: working };
}

var FormulaFormat = {
  formatText: ffFormatText,
  normalizePaste: ffNormalizePaste,
  toggleSub: ffToggleSub,
  toggleSup: ffToggleSup,
  convertFractions: ffConvertFractions,
  tidyEquations: ffTidyEquations,
  checkSectionIssues: ffCheckSectionIssues,
  parsePreview: ffParsePreview,
  previewLineRuns: ffPreviewLineRuns,
  renderMarkersHtml: ffRenderMarkersHtml,
  renderRunsHtml: ffRenderRunsHtml,
  renderStructBlockHtml: ffRenderStructBlockHtml,
  isInsideStructBlock: ffIsInsideStructBlock,
  buildFigureMarkerLine: ffBuildFigureMarkerLine,
  insertFigureMarker: ffInsertFigureMarker,
  smartTypingTransform: ffSmartTypingTransform,
  ARROWS: FF_ARROWS,
  SYMBOLS: FF_SYMBOLS,
  SUB_DIGIT_MAP: FF_SUB_DIGIT_MAP,
  SUP_DIGIT_MAP: FF_SUP_DIGIT_MAP,
  ELEMENTS: FF_ELEMENTS,
  // exposed for tests only
  _internal: {
    classifyToken: ffClassifyToken, parseFormulaBody: ffParseFormulaBody, splitMathSpans: ffSplitMathSpans,
    findMatchingParen: ffFindMatchingParen, topLevelSlashIndex: ffTopLevelSlashIndex, findStructuralSpans: ffFindStructuralSpans,
    splitStructBlocks: ffSplitStructBlocks, findStructBlockSpans: ffFindStructBlockSpans,
  },
};

if (typeof module !== 'undefined' && module.exports) module.exports = FormulaFormat;
else if (typeof window !== 'undefined') window.FormulaFormat = FormulaFormat;
