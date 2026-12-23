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

// Public entry point: formats `text`, skipping any $...$/$$...$$ math span untouched. Returns
// {text, count} -- count is how many tokens/notations actually changed (0 => "Nothing to format").
function ffFormatText(text) {
  if (!text) return { text: text, count: 0 };
  var parts = ffSplitMathSpans(text);
  var count = 0;
  var out = parts.map(function (part) {
    if (part.math) return part.text;
    var r = ffFormatSegment(part.text);
    count += r.count;
    return r.text;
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
function ffToggleSub(text) { return ffToggleScript(text, FF_SUB_DIGIT_MAP, FF_SUB_REV_MAP); }
function ffToggleSup(text) { return ffToggleScript(text, FF_SUP_DIGIT_MAP, FF_SUP_REV_MAP); }

var FF_ARROWS = ['\u2192', '\u2190', '\u2194', '\u21cc', '\u21c4', '\u2191', '\u2193'];
var FF_SYMBOLS = ['\u00b0', '\u00b1', '\u00d7', '\u00f7', '\u2212', '\u00b7', '\u2264', '\u2265', '\u2248', '\u221e', '\u03bc', '\u00c5', '\u2030', '\u03b1', '\u03b2', '\u03b3', '\u03b4', '\u03c3', '\u03c0', '\u0394'];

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

var FormulaFormat = {
  formatText: ffFormatText,
  normalizePaste: ffNormalizePaste,
  toggleSub: ffToggleSub,
  toggleSup: ffToggleSup,
  ARROWS: FF_ARROWS,
  SYMBOLS: FF_SYMBOLS,
  SUB_DIGIT_MAP: FF_SUB_DIGIT_MAP,
  SUP_DIGIT_MAP: FF_SUP_DIGIT_MAP,
  ELEMENTS: FF_ELEMENTS,
  // exposed for tests only
  _internal: { classifyToken: ffClassifyToken, parseFormulaBody: ffParseFormulaBody, splitMathSpans: ffSplitMathSpans },
};

if (typeof module !== 'undefined' && module.exports) module.exports = FormulaFormat;
else if (typeof window !== 'undefined') window.FormulaFormat = FormulaFormat;
