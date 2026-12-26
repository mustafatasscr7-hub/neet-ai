// Tests for formula-format.js -- the shared smart-formula engine for the admin content text box.
// Synthetic strings only throughout, never real NCERT text.
// Run with: node test-formula-format.js
'use strict';
const assert = require('assert');
const FormulaFormat = require('./formula-format.js');

let passed = 0, failed = 0;
function test(name, fn) {
  try {
    fn();
    passed++;
    console.log(`  ok - ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL - ${name}`);
    console.log('    ' + e.message);
  }
}

function fmt(s) { return FormulaFormat.formatText(s).text; }
function cnt(s) { return FormulaFormat.formatText(s).count; }

console.log('Positive cases -- molecular formulas');
{
  test('water H2O', () => assert.strictEqual(fmt('H2O'), 'H₂O'));
  test('carbon dioxide CO2', () => assert.strictEqual(fmt('CO2'), 'CO₂'));
  test('glucose C6H12O6', () => assert.strictEqual(fmt('C6H12O6'), 'C₆H₁₂O₆'));
  test('calcium hydroxide Ca(OH)2', () => assert.strictEqual(fmt('Ca(OH)2'), 'Ca(OH)₂'));
  test('aluminium sulfate Al2(SO4)3', () => assert.strictEqual(fmt('Al2(SO4)3'), 'Al₂(SO₄)₃'));
  test('hydrate CuSO4.5H2O', () => assert.strictEqual(fmt('CuSO4.5H2O'), 'CuSO₄.5H₂O'));
  test('ethanol chain CH3CH2OH', () => assert.strictEqual(fmt('CH3CH2OH'), 'CH₃CH₂OH'));
  test('carboxylic acid group -COOH', () => assert.strictEqual(fmt('-COOH'), '-COOH', 'no digit to subscript, stays as-is'));
  test('amine group -NH2', () => assert.strictEqual(fmt('-NH2'), '-NH₂'));
  test('sodium chloride NaCl (no digits, no-op but recognized)', () => assert.strictEqual(fmt('NaCl'), 'NaCl'));
  test('ferric oxide Fe2O3', () => assert.strictEqual(fmt('Fe2O3'), 'Fe₂O₃'));
  test('common diatomic O2 alone needs no cue', () => assert.strictEqual(fmt('needs O2 now'), 'needs O₂ now'));
  test('common diatomic N2 alone needs no cue', () => assert.strictEqual(fmt('pure N2 gas'), 'pure N₂ gas'));
  test('state symbol kept plain: CaCO3(s)', () => assert.strictEqual(fmt('CaCO3(s)'), 'CaCO₃(s)'));
  test('state symbol kept plain: NaCl(aq)', () => assert.strictEqual(fmt('NaCl(aq)'), 'NaCl(aq)'));
}

console.log('Positive cases -- ions and charges');
{
  test('ferric ion Fe3+', () => assert.strictEqual(fmt('Fe3+'), 'Fe³⁺'));
  // No space before the charge is genuinely ambiguous for a formula whose last atom already has
  // its own subscript (is the final digit a second subscript, or the charge magnitude?) -- this
  // is exactly why the task's own example writes it with a space; see the next test.
  test('sulfate ion with space SO4 2-', () => assert.strictEqual(fmt('SO4 2-'), 'SO₄²⁻'));
  test('hydroxide ion OH-', () => assert.strictEqual(fmt('OH-'), 'OH⁻'));
  test('ammonium ion NH4+', () => assert.strictEqual(fmt('NH4+'), 'NH₄⁺'));
  test('caret charge Fe^3+', () => assert.strictEqual(fmt('Fe^3+'), 'Fe³⁺'));
  test('calcium ion Ca2+', () => assert.strictEqual(fmt('Ca2+'), 'Ca²⁺'));
  test('sodium ion Na+', () => assert.strictEqual(fmt('Na+'), 'Na⁺'));
  test('bicarbonate ion HCO3- (compound ion, no space needed)', () => assert.strictEqual(fmt('HCO3-'), 'HCO₃⁻'));
  test('formatting an ion twice is a no-op: NH4+', () => { const once = fmt('NH4+'); assert.strictEqual(fmt(once), once); });
  test('formatting an ion twice is a no-op: SO4 2- (spaced)', () => { const once = fmt('SO4 2-'); assert.strictEqual(fmt(once), once); });
}

console.log('Positive cases -- isotopes and nuclear notation');
{
  test('carbon-14', () => assert.strictEqual(fmt('14C'), '¹⁴C'));
  test('uranium-235', () => assert.strictEqual(fmt('235U'), '²³⁵U'));
  test('cobalt-60', () => assert.strictEqual(fmt('60Co'), '⁶⁰Co'));
  test('phosphorus-32', () => assert.strictEqual(fmt('32P'), '³²P'));
  test('nuclear notation mass/atomic for helium', () => assert.strictEqual(fmt('4,2He'), '⁴₂He'));
  test('implausible mass number rejected: 4K (4 < atomic number 19)', () => assert.strictEqual(fmt('4K'), '4K'));
}

console.log('Positive cases -- reactions');
{
  test('ASCII arrow ->', () => assert.strictEqual(fmt('A -> B'), 'A → B'));
  test('equilibrium arrow <=>', () => assert.strictEqual(fmt('A <=> B'), 'A ⇌ B'));
  test('double arrow <->', () => assert.strictEqual(fmt('A <-> B'), 'A ↔ B'));
  test('thin arrow =>', () => assert.strictEqual(fmt('A => B'), 'A → B'));
  test('photosynthesis reaction with coefficients', () =>
    assert.strictEqual(fmt('6CO2 + 12H2O -> C6H12O6 + 6O2 + 6H2O'), '6CO₂ + 12H₂O → C₆H₁₂O₆ + 6O₂ + 6H₂O'));
  test('gas evolution arrow kept as typed', () => assert.strictEqual(fmt('CO2↑'), 'CO₂↑'));
}

console.log('Positive cases -- scientific notation and units');
{
  test('Avogadro number', () => assert.strictEqual(fmt('6.022 x 10^23'), '6.022 × 10²³'));
  test('Avogadro number uppercase X', () => assert.strictEqual(fmt('6.022 X 10^23'), '6.022 × 10²³'));
  test('negative exponent 10^-19', () => assert.strictEqual(fmt('10^-19'), '10⁻¹⁹'));
  test('area unit m^2', () => assert.strictEqual(fmt('m^2'), 'm²'));
  test('acceleration unit m s^-2', () => assert.strictEqual(fmt('m s^-2'), 'm s⁻²'));
  test('degree temperature', () => assert.strictEqual(fmt('37 deg C'), '37°C'));
  test('degree angle attached', () => assert.strictEqual(fmt('90deg'), '90°'));
}

console.log('Idempotency');
{
  test('formatting twice is a no-op: H2O', () => { const once = fmt('H2O'); assert.strictEqual(fmt(once), once); });
  test('formatting twice is a no-op: full reaction', () => {
    const once = fmt('6CO2 + 12H2O -> C6H12O6 + 6O2 + 6H2O');
    assert.strictEqual(fmt(once), once);
  });
  test('formatting twice is a no-op: ion', () => { const once = fmt('SO42-'); assert.strictEqual(fmt(once), once); });
  test('formatting twice is a no-op: isotope', () => { const once = fmt('14C'); assert.strictEqual(fmt(once), once); });
  test('already-formatted text stays as is', () => assert.strictEqual(fmt('H₂O is water'), 'H₂O is water'));
  test('count is 0 on an already-formatted string', () => assert.strictEqual(cnt('H₂O'), 0));
}

console.log('Negative cases -- ordinary words must never change');
{
  const words = ['He', 'No', 'It', 'I', 'A', 'As', 'In', 'Co', 'Pa', 'Hz', 'Pb', 'Be', 'Cl'];
  for (const w of words) {
    test(`bare word "${w}" unchanged`, () => assert.strictEqual(fmt(w), w));
  }
  test('sentence: As the reaction proceeds', () => assert.strictEqual(fmt('As the reaction proceeds'), 'As the reaction proceeds'));
  test('sentence: In the diagram below', () => assert.strictEqual(fmt('In the diagram below'), 'In the diagram below'));
  test('sentence: He said Co is a metal', () => assert.strictEqual(fmt('He said Co is a metal'), 'He said Co is a metal'));
  test('sentence: No further heating needed', () => assert.strictEqual(fmt('No further heating needed'), 'No further heating needed'));
  test('sentence: It is a strong base', () => assert.strictEqual(fmt('It is a strong base'), 'It is a strong base'));
  test('word Page does not parse as Pa+ge', () => assert.strictEqual(fmt('Page 42'), 'Page 42'));
  test('word measured in Pa (pascal unit)', () => assert.strictEqual(fmt('measured in Pa'), 'measured in Pa'));
  test('word measured in Hz (hertz unit)', () => assert.strictEqual(fmt('measured in Hz'), 'measured in Hz'));
  test('ordinary word Chlorine', () => assert.strictEqual(fmt('Chlorine gas'), 'Chlorine gas'));
  test('ordinary word Cobalt', () => assert.strictEqual(fmt('Cobalt is used here'), 'Cobalt is used here'));
  test('ordinary hyphenated word well-known', () => assert.strictEqual(fmt('a well-known fact'), 'a well-known fact'));
  test('year 2024 untouched', () => assert.strictEqual(fmt('In the year 2024'), 'In the year 2024'));
  test('page number untouched', () => assert.strictEqual(fmt('see page 2'), 'see page 2'));
  test('question number untouched', () => assert.strictEqual(fmt('question 3'), 'question 3'));
  test('list numbering 2) untouched', () => assert.strictEqual(fmt('2) Explain the process.'), '2) Explain the process.'));
  test('list numbering 3. untouched', () => assert.strictEqual(fmt('3. Define osmosis.'), '3. Define osmosis.'));
  test('sentence-ending period not treated as hydrate dot', () => assert.strictEqual(fmt('This is water.'), 'This is water.'));
  test('vitamin B12 left alone (no cue)', () => assert.strictEqual(fmt('vitamin B12 deficiency'), 'vitamin B12 deficiency'));
  test('vitamin D3 left alone (no cue)', () => assert.strictEqual(fmt('vitamin D3 helps absorption'), 'vitamin D3 helps absorption'));
  test('vitamin K2 left alone (no cue)', () => assert.strictEqual(fmt('vitamin K2 is fat soluble'), 'vitamin K2 is fat soluble'));
  test('grade label A4 left alone', () => assert.strictEqual(fmt('an A4 sheet of paper'), 'an A4 sheet of paper'));
  test('model number Co2 left alone, no cue', () => assert.strictEqual(fmt('the Co2 model was released'), 'the Co2 model was released'));
  test('4K resolution left alone (not a real isotope)', () => assert.strictEqual(fmt('a 4K display'), 'a 4K display'));
  test('blood group A left alone', () => assert.strictEqual(fmt('blood group A'), 'blood group A'));
  test('unit Hz inside a sentence with digits elsewhere', () => assert.strictEqual(fmt('50 Hz supply frequency'), '50 Hz supply frequency'));
  test('acronym AS unaffected (two caps, not an element pattern)', () => assert.strictEqual(fmt('AS level exam'), 'AS level exam'));
  test('plain arrow-looking hyphen in a range: 2-3 days', () => assert.strictEqual(fmt('wait 2-3 days'), 'wait 2-3 days'));
  test('plain word In. as abbreviation-like token', () => assert.strictEqual(fmt('In. the next step'), 'In. the next step'));
  test('ordinary word Panel (two-letter element Pa, but "nel" fails to parse)', () => assert.strictEqual(fmt('Panel discussion'), 'Panel discussion'));
  test('ordinary hyphenated compound word Cobalt-coloured', () => assert.strictEqual(fmt('a Cobalt-coloured sky'), 'a Cobalt-coloured sky'));
  test('exam section label Section A2 left alone', () => assert.strictEqual(fmt('Section A2'), 'Section A2'));
}

console.log('Ambiguous single-element tokens resolved only with a context cue');
{
  test('B12 formatted when adjacent to a recognized formula (cue)', () =>
    assert.strictEqual(fmt('Co2 + H2O reaction'), 'Co₂ + H₂O reaction', 'Co2 next to a plus-joined real formula is now unambiguous'));
  test('Co2 left alone with no neighboring cue', () => assert.strictEqual(fmt('a Co2 label'), 'a Co2 label'));
}

console.log('Selection-only formatting (formatText applied just to the selected substring)');
{
  test('format only the selected slice, leave the rest byte-identical', () => {
    const full = 'Photosynthesis: 6CO2 + 12H2O -> C6H12O6 + 6O2 + 6H2O, see above.';
    const selStart = full.indexOf('6CO2');
    const selEnd = full.indexOf(', see above');
    const selection = full.slice(selStart, selEnd);
    const result = FormulaFormat.formatText(selection);
    assert.strictEqual(result.text, '6CO₂ + 12H₂O → C₆H₁₂O₆ + 6O₂ + 6H₂O');
    const rebuilt = full.slice(0, selStart) + result.text + full.slice(selEnd);
    assert.strictEqual(rebuilt, 'Photosynthesis: 6CO₂ + 12H₂O → C₆H₁₂O₆ + 6O₂ + 6H₂O, see above.');
  });
}

console.log('Math-mode spans ($...$/$$...$$) are left untouched');
{
  test('inline math span with LaTeX chemistry left alone', () => assert.strictEqual(fmt('The species $H_2O$ is polar.'), 'The species $H_2O$ is polar.'));
  test('display math span left alone, plain text around it formatted', () =>
    assert.strictEqual(fmt('Consider CO2 and $$H_2SO_4$$ together.'), 'Consider CO₂ and $$H_2SO_4$$ together.'));
}

console.log('Nothing-to-format and CRLF handling');
{
  test('count is 0 for plain prose with no formula content', () => assert.strictEqual(cnt('This sentence has no chemistry in it.'), 0));
  test('CRLF input is accepted (formatText does not require pre-normalized input)', () =>
    assert.strictEqual(fmt('Step 1\r\nH2O forms\r\nStep 2'), 'Step 1\r\nH2O forms'.replace('H2O', 'H₂O') + '\r\nStep 2'));
}

console.log('Editing aids -- paste cleanup (normalize_text port)');
{
  test('CRLF normalized to LF', () => assert.strictEqual(FormulaFormat.normalizePaste('Line one\r\nLine two'), 'Line one\nLine two'));
  test('lone CR normalized to LF', () => assert.strictEqual(FormulaFormat.normalizePaste('Line one\rLine two'), 'Line one\nLine two'));
  test('zero-width space removed', () => assert.strictEqual(FormulaFormat.normalizePaste('wo​rd'), 'word'));
  test('zero-width joiner removed', () => assert.strictEqual(FormulaFormat.normalizePaste('wo' + String.fromCharCode(0x200d) + 'rd'), 'word'));
  test('BOM removed', () => assert.strictEqual(FormulaFormat.normalizePaste('﻿word'), 'word'));
  test('soft hyphen removed', () => assert.strictEqual(FormulaFormat.normalizePaste('wo­rd'), 'word'));
  test('ligature fi expanded', () => assert.strictEqual(FormulaFormat.normalizePaste('ﬁle'), 'file'));
  test('horizontal whitespace collapsed, newline preserved', () =>
    assert.strictEqual(FormulaFormat.normalizePaste('a   b\n\n\n\nc'), 'a b\n\nc'));
  test('decomposed vs precomposed accents normalize the same (NFC)', () => {
    const decomposed = 'é'; // e + combining acute accent
    const precomposed = 'é'; // é
    assert.strictEqual(FormulaFormat.normalizePaste(decomposed), FormulaFormat.normalizePaste(precomposed));
  });
  test('deliberately leaves curly quotes and en dash untouched', () =>
    assert.strictEqual(FormulaFormat.normalizePaste('it’s a – test'), 'it’s a – test'));
}

console.log('Editing aids -- subscript/superscript toggle');
{
  test('toggleSub converts digits to subscript', () => assert.strictEqual(FormulaFormat.toggleSub('2'), '₂'));
  test('toggleSub converts back to plain when already subscript', () => assert.strictEqual(FormulaFormat.toggleSub('₂'), '2'));
  test('toggleSup converts digits to superscript', () => assert.strictEqual(FormulaFormat.toggleSup('3+'), '³⁺'));
  test('toggleSup converts back to plain when already superscript', () => assert.strictEqual(FormulaFormat.toggleSup('³⁺'), '3+'));

  // A letter (or anything else a Unicode digit glyph can't cover) has no subscript/superscript
  // character to convert to -- it uses the "_{...}"/"^{...}" marker instead (see FF_MARKER_RE's
  // own header in formula-format.js). admin-ncert-content.html's fkToggleSub/fkToggleSup call
  // these same two functions directly, so this is also what the editor's own Sub/Sup buttons do.
  test('toggleSub wraps a letter in the "_{...}" marker, never leaves it unchanged', () => assert.strictEqual(FormulaFormat.toggleSub('A'), '_{A}'));
  test('toggleSub unwraps a selection already wrapped end-to-end in "_{...}"', () => assert.strictEqual(FormulaFormat.toggleSub('_{A}'), 'A'));
  test('toggleSup wraps a word in the "^{...}" marker, no character limit', () => assert.strictEqual(FormulaFormat.toggleSup('EXPONENT'), '^{EXPONENT}'));
  test('toggleSup unwraps a selection already wrapped end-to-end in "^{...}"', () => assert.strictEqual(FormulaFormat.toggleSup('^{EXPONENT}'), 'EXPONENT'));
  test('a mixed letter+digit selection uses the marker, not the Unicode digit path', () => assert.strictEqual(FormulaFormat.toggleSub('A2'), '_{A2}'));
  test('a selection wrapped in the OTHER marker is wrapped afresh by toggleSub, not unwrapped', () => assert.strictEqual(FormulaFormat.toggleSub('^{B}'), '_{^{B}}'));
}

console.log('Editing aids -- symbol/arrow tables required characters');
{
  test('arrows include the equilibrium and dual-half-arrow forms', () => {
    for (const ch of ['→', '←', '↔', '⇌', '⇄']) assert(FormulaFormat.ARROWS.includes(ch), `missing ${ch}`);
  });
  test('symbols include Greek letters, plus-minus, degree, multiplication, division, comparisons, infinity, micro, angstrom, per mille', () => {
    for (const ch of ['α', 'β', 'γ', 'δ', 'σ', 'π', 'Δ', '±', '°', '×', '÷', '≤', '≥', '≈', '∞', 'μ', 'Å', '‰']) {
      assert(FormulaFormat.SYMBOLS.includes(ch), `missing ${ch}`);
    }
  });
}

console.log('Fraction detection -- stacked PDF-paste artifacts');
{
  function conv(s) { return FormulaFormat.convertFractions(s); }

  test('bar line of dashes', () => assert.deepStrictEqual(conv('3\n---\n4'), { text: '(3 / 4)', count: 1 }));
  test('bar line of underscores', () => assert.deepStrictEqual(conv('a\n___\nb'), { text: '(a / b)', count: 1 }));
  test('bar line of box-drawing horizontal glyphs', () => assert.deepStrictEqual(conv('RT\n\u2500\u2500\u2500\u2500\nV'), { text: '(RT / V)', count: 1 }));
  test('bar line with a multi-word numerator that has a math cue', () =>
    assert.deepStrictEqual(conv('a + b\n---\nc'), { text: '(a + b / c)', count: 1 }));
  test('"x over y" artifact converts', () => assert.deepStrictEqual(conv('x over y'), { text: '(x / y)', count: 1 }));
  test('"over" artifact keeps a trailing sentence period outside the fraction', () =>
    assert.deepStrictEqual(conv('2 over 3.'), { text: '(2 / 3).', count: 1 }));
  test('"over" artifact preserves a decimal denominator', () => assert.deepStrictEqual(conv('x over 3.5'), { text: '(x / 3.5)', count: 1 }));
  test('bare two-line stack converts when not both pure integers', () => assert.deepStrictEqual(conv('2x\n3'), { text: '(2x / 3)', count: 1 }));
  test('a fraction mid-paragraph keeps the surrounding lines intact', () =>
    assert.deepStrictEqual(conv('Before.\n3\n---\n4\nAfter.'), { text: 'Before.\n(3 / 4)\nAfter.', count: 1 }));
  test('a sentence ending in a period never becomes a bare fraction operand', () =>
    assert.deepStrictEqual(conv('Before.\n3'), { text: 'Before.\n3', count: 0 }));
  test('several stacks in one chapter all convert', () =>
    assert.deepStrictEqual(conv('3\n---\n4\nsome text\nx over y\nmore text\n2a\n5'),
      { text: '(3 / 4)\nsome text\n(x / y)\nmore text\n(2a / 5)', count: 3 }));
  test('running the result through again is a no-op (idempotent)', () => {
    const once = conv('3\n---\n4\nx over y\n2a\n5').text;
    assert.deepStrictEqual(conv(once), { text: once, count: 0 });
  });

  console.log('  -- negative cases that must NOT convert --');
  test('two bare pure integers stay untouched (could be a page/list/question number)', () =>
    assert.deepStrictEqual(conv('12\n7'), { text: '12\n7', count: 0 }));
  test('a markdown-style divider between two prose lines stays untouched', () =>
    assert.deepStrictEqual(conv('some conclusion\n---\nNext topic'), { text: 'some conclusion\n---\nNext topic', count: 0 }));
  test('the word "over" inside an ordinary sentence is never touched', () =>
    assert.deepStrictEqual(conv('The ball rolled over the fence completely'), { text: 'The ball rolled over the fence completely', count: 0 }));
  test('"over" split across two lines (not the whole line) is never touched', () =>
    assert.deepStrictEqual(conv('The ball rolled\nover the fence'), { text: 'The ball rolled\nover the fence', count: 0 }));
  test('a prose sentence ending a paragraph before an unrelated short line stays untouched', () =>
    assert.deepStrictEqual(conv('See above.\nNext topic'), { text: 'See above.\nNext topic', count: 0 }));
  test('a real sentence that merely contains a digit, next to a divider, stays untouched', () =>
    assert.deepStrictEqual(conv('Water (H2O) ratio 3\n---\n4 and a=b here'),
      { text: 'Water (H2O) ratio 3\n---\n4 and a=b here', count: 0 }));
  test('empty text is a safe no-op', () => assert.deepStrictEqual(conv(''), { text: '', count: 0 }));
}

console.log('Tidy equations -- operator spacing, sci notation, units, bracket edges');
{
  function tidy(s) { return FormulaFormat.tidyEquations(s); }

  test('equals sign gets single spaces', () => assert.deepStrictEqual(tidy('a=b'), { text: 'a = b', count: 1 }));
  test('already-correct spacing is a no-op', () => assert.deepStrictEqual(tidy('a = b'), { text: 'a = b', count: 0 }));
  test('a chain of comparisons is normalized in one pass', () => assert.deepStrictEqual(tidy('a<b<c'), { text: 'a < b < c', count: 2 }));
  test('"<=" is treated as one two-character operator, not split into "<" and "="', () =>
    assert.deepStrictEqual(tidy('a<=b'), { text: 'a <= b', count: 1 }));
  test('binary plus/minus between digits get single spaces, chained', () => assert.deepStrictEqual(tidy('3+4-5'), { text: '3 + 4 - 5', count: 2 }));
  test('binary plus between letters is spaced (no English word uses a bare "+")', () => assert.deepStrictEqual(tidy('a+b'), { text: 'a + b', count: 1 }));
  test('a reaction equation glued with no spaces is spaced', () => assert.deepStrictEqual(tidy('H2O+CO2'), { text: 'H2O + CO2', count: 1 }));
  test('a leading/unary minus right after "=" is never spaced apart', () => assert.deepStrictEqual(tidy('x=-3'), { text: 'x = -3', count: 1 }));
  test('an already-correct unary minus is left alone', () => assert.deepStrictEqual(tidy('x = -3'), { text: 'x = -3', count: 0 }));
  test('a minus at the very start of the text is never touched', () => assert.deepStrictEqual(tidy('-5 degrees'), { text: '-5 degrees', count: 0 }));
  test('an ion charge suffix like "Ca2+" is never split apart', () =>
    assert.deepStrictEqual(tidy('Ca2+ and Mg2+ are divalent cations'), { text: 'Ca2+ and Mg2+ are divalent cations', count: 0 }));
  test('a hyphenated English compound word is never split apart', () =>
    assert.deepStrictEqual(tidy('this is NEET-relevant and well-known'), { text: 'this is NEET-relevant and well-known', count: 0 }));
  test('a minus between a digit and a letter (e.g. an exponent-adjacent form) still needs a digit on both sides to convert', () =>
    assert.deepStrictEqual(tidy('5-x'), { text: '5-x', count: 0 }));
  test('a minus already spaced on both sides is still normalized regardless of digits (no compound-word risk once spaced)', () =>
    assert.deepStrictEqual(tidy('a  -  b'), { text: 'a - b', count: 1 }));
  test('scientific notation becomes the Unicode form', () =>
    assert.deepStrictEqual(tidy('6.022 x 10^23 mol'), { text: '6.022 \u00d7 10\u00b2\u00b3 mol', count: 1 }));
  test('a 2+ letter unit with no space gets one inserted', () => assert.deepStrictEqual(tidy('25kg'), { text: '25 kg', count: 1 }));
  test('a 2+ letter unit with extra spaces collapses to one', () => assert.deepStrictEqual(tidy('25   kg'), { text: '25 kg', count: 1 }));
  test('a single-letter unit like "m" is deliberately left alone (collision risk)', () => assert.deepStrictEqual(tidy('25m'), { text: '25m', count: 0 }));
  test('stray spaces just inside brackets are removed', () => assert.deepStrictEqual(tidy('( 3 / 4 )'), { text: '(3 / 4)', count: 2 }));
  test('a correctly-formatted fraction is never touched', () => assert.deepStrictEqual(tidy('(a / b)'), { text: '(a / b)', count: 0 }));
  test('text inside double quotes is left completely untouched', () =>
    assert.deepStrictEqual(tidy('He wrote "a=b" exactly like that'), { text: 'He wrote "a=b" exactly like that', count: 0 }));
  test('an apostrophe in a contraction is never mistaken for a quote boundary', () =>
    assert.deepStrictEqual(tidy("don't change a=b here"), { text: "don't change a = b here", count: 1 }));
  test('empty text is a safe no-op', () => assert.deepStrictEqual(tidy(''), { text: '', count: 0 }));

  test('running the tidy function twice changes nothing more (idempotent)', () => {
    const samples = [
      'a=b  +  c, 25kg, ( x )',
      'pH=-log[H+] and  25   mg of NaOH',
      '6.022x10^-3 mol of  gas  at 25cm',
      'a<b<=c and a+b-c-d',
      'He said "keep a=b" but b=c outside',
    ];
    for (const s of samples) {
      const once = tidy(s);
      const twice = tidy(once.text);
      assert.strictEqual(twice.text, once.text, `text changed again for: ${JSON.stringify(s)}`);
      assert.strictEqual(twice.count, 0, `count was not 0 on the second pass for: ${JSON.stringify(s)}`);
    }
  });
}

console.log('Chapter check -- suspicious-spot flags (hints only, nothing is changed)');
{
  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }

  test('a clean sentence has no flags', () => assert.deepStrictEqual(types('This is a clean sentence with (a / b) in it.'), []));
  test('an unmatched opening bracket is flagged', () => assert(types('see (CaCO3 here').includes('unbalanced_brackets')));
  test('an unmatched closing bracket is flagged', () => assert(types('see CaCO3) here').includes('unbalanced_brackets')));
  test('balanced brackets with no fraction are not flagged', () => assert.deepStrictEqual(types('CaCO3(s) is a solid'), []));
  test('a "/" outside any fraction is flagged', () => assert(types('ratio is 5/6 roughly').includes('lone_slash')));
  test('the "/" inside a real fraction is not flagged', () => assert.deepStrictEqual(types('(5 / 6) roughly'), []));
  test('a double space is flagged', () => assert(types('two  spaces here').includes('double_space')));
  test('a lone digit on its own line is flagged', () => assert(types('line one\n7\nline three').includes('lone_char_line')));
  test('a lone letter on its own line is flagged', () => assert(types('line one\nx\nline three').includes('lone_char_line')));
  test('an ordinary short word on its own line is not flagged (not a single character)', () =>
    assert.deepStrictEqual(types('line one\nNo\nline three'), []));
  test('a fraction with an empty numerator is flagged', () => assert(types('see ( / 4) here').includes('empty_fraction_slot')));
  test('a fraction with an empty denominator is flagged', () => assert(types('see (3 / ) here').includes('empty_fraction_slot')));
  test('a leftover caret marker is flagged', () => assert(types('mass^2 unconverted').includes('raw_marker')));
  test('a leftover underscore marker (an unfilled fraction template) is flagged', () => assert(types('( _ / 4)').includes('raw_marker')));
  test('the Unicode replacement character is flagged as mojibake', () => assert(types('bad \uFFFD char').includes('mojibake')));
  test('a classic UTF-8-as-Latin-1 mojibake sequence is flagged', () => assert(types('caf\u00c3\u00a9 mojibake').includes('mojibake')));
  test('every issue carries an offset usable directly as a textarea selection index', () => {
    const issues = FormulaFormat.checkSectionIssues('ab  cd');
    assert.strictEqual(issues[0].offset, 2);
    assert.strictEqual('ab  cd'.slice(issues[0].offset, issues[0].offset + issues[0].length), '  ');
  });
  test('empty text has no issues', () => assert.deepStrictEqual(FormulaFormat.checkSectionIssues(''), []));
}

console.log('Live preview parsing -- structured blocks, never HTML, never mutates the input');
{
  test('plain text with no fraction or table is a single text run', () => {
    const blocks = FormulaFormat.parsePreview('plain sentence');
    assert.deepStrictEqual(blocks, [{ type: 'line', runs: [{ type: 'text', value: 'plain sentence' }] }]);
  });
  test('a fraction splits the line into text/fraction/text runs', () => {
    const blocks = FormulaFormat.parsePreview('Intro (a / b) tail');
    assert.deepStrictEqual(blocks, [{
      type: 'line',
      runs: [{ type: 'text', value: 'Intro ' }, { type: 'fraction', num: 'a', den: 'b' }, { type: 'text', value: ' tail' }],
    }]);
  });
  test('the preview is lenient about spacing around the slash (display only, never changes storage)', () => {
    const blocks = FormulaFormat.parsePreview('(a/b)');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'fraction', num: 'a', den: 'b' }]);
  });
  test('consecutive " | " lines become one table block of trimmed cells', () => {
    const blocks = FormulaFormat.parsePreview('Col1 | Col2\nRow1 | Row2');
    assert.deepStrictEqual(blocks, [{ type: 'table', rows: [['Col1', 'Col2'], ['Row1', 'Row2']] }]);
  });
  test('a table block ends as soon as a non-table line appears', () => {
    const blocks = FormulaFormat.parsePreview('A | B\nplain line');
    assert.deepStrictEqual(blocks, [{ type: 'table', rows: [['A', 'B']] }, { type: 'line', runs: [{ type: 'text', value: 'plain line' }] }]);
  });
  test('an empty line still produces a block (never silently dropped)', () => {
    const blocks = FormulaFormat.parsePreview('line one\n\nline three');
    assert.strictEqual(blocks.length, 3);
    assert.deepStrictEqual(blocks[1], { type: 'line', runs: [{ type: 'text', value: '' }] });
  });
  test('parsing never mutates its input string', () => {
    const input = '(a / b) stays the same';
    FormulaFormat.parsePreview(input);
    assert.strictEqual(input, '(a / b) stays the same');
  });

  // The fraction pop-up's own live preview (admin-ncert-content.html's fkFracUpdatePreview) and
  // this read-only section preview both render a "(a / b)" span the same way -- these cases cover
  // the shapes the pop-up spec calls out by name: a bare fraction, one with units, one with
  // sub/superscripts already applied, and one sitting right after an "x" or an "=" sign.
  test('a fraction with units on both sides still splits into one num/den run', () => {
    const blocks = FormulaFormat.parsePreview('(5 mol O2 / 2 mol H2O)');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'fraction', num: '5 mol O2', den: '2 mol H2O' }]);
  });
  test('a fraction whose operands already carry Unicode sub/superscripts renders correctly', () => {
    const blocks = FormulaFormat.parsePreview('(H₂O / Ca²⁺)');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'fraction', num: 'H₂O', den: 'Ca²⁺' }]);
  });
  test('a fraction right after an "x" sign is still its own run, not absorbed into the text before it', () => {
    const blocks = FormulaFormat.parsePreview('Rate = k x (A / B)');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'text', value: 'Rate = k x ' },
      { type: 'fraction', num: 'A', den: 'B' },
    ]);
  });
  test('a fraction right after an "=" sign is still its own run', () => {
    const blocks = FormulaFormat.parsePreview('Density = (m / V)');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'text', value: 'Density = ' },
      { type: 'fraction', num: 'm', den: 'V' },
    ]);
  });
  test('a line with two separate fractions produces two fraction runs', () => {
    const blocks = FormulaFormat.parsePreview('(a / b) then (c / d)');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'fraction', num: 'a', den: 'b' },
      { type: 'text', value: ' then ' },
      { type: 'fraction', num: 'c', den: 'd' },
    ]);
  });
}

console.log('Stored text format is unchanged for already-correct, realistic sample sections');
{
  // Existing saved chapters must be unaffected: every new function here must be a true no-op
  // (0 count, byte-identical text) on text that is already in the canonical stored shape.
  const samples = [
    'Water (H2O) is formed when (2 / 1) parts hydrogen combine with 1 part oxygen.',
    'The gas constant R = 8.314 J/(mol K); at STP, PV = nRT holds for an ideal gas.',
    'Mass | Volume | Density\n5 g | 2 mL | 2.5 g/mL\n10 g | 4 mL | 2.5 g/mL',
    'The ratio of (NADH / NAD+) rises during glycolysis under anaerobic conditions.',
    'Ca2+ and Mg2+ are both divalent cations found in a NEET-relevant, well-known pathway.',
    'Moles of water formed = (5 mol O2 / 2 mol H2O) x 2.',
    'Density = (m / V), where m is mass and V is volume.',
  ];
  for (const s of samples) {
    test(`convertFractions leaves already-canonical text unchanged: ${JSON.stringify(s.slice(0, 30))}...`, () =>
      assert.deepStrictEqual(FormulaFormat.convertFractions(s), { text: s, count: 0 }));
    test(`tidyEquations leaves already-canonical text unchanged: ${JSON.stringify(s.slice(0, 30))}...`, () =>
      assert.deepStrictEqual(FormulaFormat.tidyEquations(s), { text: s, count: 0 }));
  }
}

console.log('Smart typing -- inline fractions, converted on a trigger-sized context');
{
  function st(ctx) { return FormulaFormat.smartTypingTransform(ctx); }
  function stText(ctx) { const r = st(ctx); return r ? r.text : null; }
  // Applies the result the same way admin-ncert-content.html's fkSmartTypingApplyAt does:
  // ctx.slice(0, result.start) is kept, ctx.slice(result.start) becomes result.text.
  function applied(ctx) {
    const r = st(ctx);
    return r ? ctx.slice(0, r.start) + r.text : ctx;
  }

  test('"3/4" -> "(3 / 4)"', () => assert.strictEqual(applied('3/4'), '(3 / 4)'));
  test('"a/b" -> "(a / b)"', () => assert.strictEqual(applied('a/b'), '(a / b)'));
  // The composed pipeline's own equation-spacing pass (reused from ffTidyEquations) also runs
  // inside each operand: "x+1" has a digit immediately after '+' on one side and a letter on the
  // other, which is enough for the (symmetric) '+' rule to space it to "x + 1"; "x-1" has no digit
  // on BOTH sides of '-' (only the right side does), so the stricter minus rule leaves it exactly
  // as typed -- the same deliberate asymmetry ffTidyEquations documents for ion charges/compound
  // words, not a fraction-specific behavior.
  test('"(x+1)/(x-1)" -> "((x + 1) / (x-1))"', () => assert.strictEqual(applied('(x+1)/(x-1)'), '((x + 1) / (x-1))'));
  test('"mv/r" -> "(mv / r)"', () => assert.strictEqual(applied('mv/r'), '(mv / r)'));
  test('a fraction embedded mid-sentence only replaces itself', () =>
    assert.strictEqual(applied('the ratio 3/4'), 'the ratio (3 / 4)'));

  console.log('  -- must NOT convert --');
  test('unit pair m/s', () => assert.strictEqual(st('m/s'), null));
  test('unit pair km/h', () => assert.strictEqual(st('km/h'), null));
  test('unit pair mol/L', () => assert.strictEqual(st('mol/L'), null));
  test('unit pair g/cm3', () => assert.strictEqual(st('g/cm3'), null));
  test('unit pair J/K', () => assert.strictEqual(st('J/K'), null));
  test('unit pair N/m', () => assert.strictEqual(st('N/m'), null));
  test('"and/or"', () => assert.strictEqual(st('and/or'), null));
  test('"he/she" at a sentence start (capitalised)', () => assert.strictEqual(st('He/She'), null));
  test('a bare URL path is never read as a fraction', () => assert.strictEqual(st('visit https://example.com/path'), null));
  test('a continuously-typed date "3/4/2024" is never converted', () => assert.strictEqual(st('3/4/2024'), null));
  test('an academic year range "2023/2024" is never converted', () => assert.strictEqual(st('2023/2024'), null));
  test('a figure reference "Fig. 3/4" is never converted', () => assert.strictEqual(st('See Fig. 3/4'), null));
  test('a page reference "page 3/4" is never converted', () => assert.strictEqual(st('see page 3/4'), null));
  test('two bare pure integers with nothing else around them are still left to convertFractions\' own stricter rule, not this one, when on separate lines', () => {
    // Smart typing only ever sees one line of context (the trigger window never crosses a
    // newline), so this is really just confirming the inline matcher needs an actual "/" at all.
    assert.strictEqual(st('12\n7'), null);
  });
}

console.log('Smart typing -- new symbol substitutions');
{
  function applied(ctx) { const r = FormulaFormat.smartTypingTransform(ctx); return r ? ctx.slice(0, r.start) + r.text : ctx; }

  test('"->" -> "\u2192"', () => assert.strictEqual(applied('A->B'), 'A \u2192 B'));
  test('"<->" -> "\u2194"', () => assert.strictEqual(applied('A<->B'), 'A \u2194 B'));
  test('"<=>" -> "\u21cc"', () => assert.strictEqual(applied('A<=>B'), 'A \u21cc B'));
  test('">=" -> "\u2265"', () => assert.strictEqual(applied('x>=3'), 'x \u2265 3'));
  test('"<=" -> "\u2264"', () => assert.strictEqual(applied('x<=3'), 'x \u2264 3'));
  test('"+-" -> "\u00b1" (and then spaced, like every other comparison sign)', () => assert.strictEqual(applied('5+-2'), '5 \u00b1 2'));
  test('"!=" -> "\u2260"', () => assert.strictEqual(applied('x!=3'), 'x \u2260 3'));
  test('"~=" -> "\u2248"', () => assert.strictEqual(applied('x~=3'), 'x \u2248 3'));
  test('the symbol still converts even with more text typed after it before the trigger', () =>
    assert.strictEqual(applied('rate x>=threshold'), 'rate x \u2265 threshold'));
}

console.log('Smart typing -- "x"/"*" between two literal numbers only');
{
  function applied(ctx) { const r = FormulaFormat.smartTypingTransform(ctx); return r ? ctx.slice(0, r.start) + r.text : ctx; }

  test('"3 x 4" -> "3 \u00d7 4"', () => assert.strictEqual(applied('3 x 4'), '3 \u00d7 4'));
  test('"3 * 4" -> "3 \u00d7 4"', () => assert.strictEqual(applied('3 * 4'), '3 \u00d7 4'));
  test('"3x4" (no spaces) is left alone -- collides with algebraic "3x"', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform('3x4'), null));
  test('"3x" alone (algebraic shorthand) is never touched', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform('3x'), null));
  test('"a x b" (variables, not literal numbers) is left alone', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform('a x b'), null));
}

console.log('Smart typing -- underscore subscript (the "_" counterpart to "^")');
{
  function applied(ctx) { const r = FormulaFormat.smartTypingTransform(ctx); return r ? ctx.slice(0, r.start) + r.text : ctx; }

  test('"x_2" -> "x\u2082"', () => assert.strictEqual(applied('x_2'), 'x\u2082'));
  test('"x_-2" -> "x\u208b\u2082"', () => assert.strictEqual(applied('x_-2'), 'x\u208b\u2082'));
  test('a bare trailing underscore with no digit/sign after it does nothing', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform('x_'), null));
}

console.log('Smart typing -- reused existing detection (molecular formulas, caret, sci notation, degree)');
{
  function applied(ctx) { const r = FormulaFormat.smartTypingTransform(ctx); return r ? ctx.slice(0, r.start) + r.text : ctx; }

  test('"x^2" -> "x\u00b2" (existing caret rule, reused)', () => assert.strictEqual(applied('x^2'), 'x\u00b2'));
  test('"10^-3" -> "10\u207b\u00b3" (existing caret rule, reused)', () => assert.strictEqual(applied('10^-3'), '10\u207b\u00b3'));
  test('"H2O" -> "H\u2082O" (existing molecule detection, reused)', () => assert.strictEqual(applied('H2O'), 'H\u2082O'));
  test('"CO2" -> "CO\u2082" (existing molecule detection, reused)', () => assert.strictEqual(applied('CO2'), 'CO\u2082'));
  test('"6.022 x 10^23" scientific notation (existing rule, reused)', () =>
    assert.strictEqual(applied('6.022 x 10^23'), '6.022 \u00d7 10\u00b2\u00b3'));
  test('"20 deg" -> "20\u00b0" (existing degree rule, reused)', () => assert.strictEqual(applied('20 deg'), '20\u00b0'));
  test('"degrees" is never affected (same existing word-boundary rule)', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform('20 degrees'), null));
}

console.log('Smart typing -- operator spacing only inside a clear formula (reused ffTidyEquations)');
{
  function applied(ctx) { const r = FormulaFormat.smartTypingTransform(ctx); return r ? ctx.slice(0, r.start) + r.text : ctx; }

  test('"a=b" -> "a = b"', () => assert.strictEqual(applied('a=b'), 'a = b'));
  test('already-correct spacing does nothing', () => assert.strictEqual(FormulaFormat.smartTypingTransform('a = b'), null));
  test('an ion charge converts to Unicode (reused molecule/ion detection) but is never split apart with a stray space', () =>
    assert.strictEqual(applied('Ca2+'), 'Ca\u00b2\u207a'));
  test('"Ca2+" embedded in a longer sentence is converted without a space before the charge', () =>
    assert.strictEqual(applied('Ca2+ and Mg2+ are divalent'), 'Ca\u00b2\u207a and Mg\u00b2\u207a are divalent'));
  test('a hyphenated word is never split apart', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform('well-known'), null));
  test('plain prose is never touched', () => assert.strictEqual(FormulaFormat.smartTypingTransform('plain prose here'), null));
  test('empty context is a safe no-op', () => assert.strictEqual(FormulaFormat.smartTypingTransform(''), null));
}

console.log('Smart typing -- idempotent (converted text is never re-converted or re-flagged)');
{
  const converted = ['(3 / 4)', 'A \u2192 B', 'x \u2265 3', '3 \u00d7 4', 'x\u2082', 'H\u2082O', 'a = b', '20\u00b0'];
  for (const s of converted) {
    test(`running smartTypingTransform again on already-converted text is a no-op: ${JSON.stringify(s)}`, () =>
      assert.strictEqual(FormulaFormat.smartTypingTransform(s), null));
  }
}

console.log('Smart typing -- stored output format unchanged for existing, already-canonical sample sections');
{
  // Unlike convertFractions/tidyEquations (which never touch chemical formulas at all, so plain
  // ASCII "H2O" is a fine "already canonical" sample for THOSE), smartTypingTransform also composes
  // ffFormatText -- so a genuinely already-converted, previously-saved sample here needs the real
  // stored Unicode form ("H\u2082O", "Ca\u00b2\u207a") the admin would already be looking at, not
  // the ASCII a fresh keystroke would start from.
  const samples = [
    'Water (H\u2082O) is formed when (2 / 1) parts hydrogen combine with 1 part oxygen.',
    'The gas constant R = 8.314 J/(mol K); at STP, PV = nRT holds for an ideal gas.',
    'Mass | Volume | Density\n5 g | 2 mL | 2.5 g/mL\n10 g | 4 mL | 2.5 g/mL',
    'The ratio of (NADH / NAD+) rises during glycolysis under anaerobic conditions.',
    'Ca\u00b2\u207a and Mg\u00b2\u207a are both divalent cations found in a NEET-relevant, well-known pathway.',
    'Moles of water formed = (5 mol O\u2082 / 2 mol H\u2082O) x 2.',
    'Density = (m / V), where m is mass and V is volume.',
  ];
  for (const s of samples) {
    test(`smartTypingTransform leaves already-canonical text unchanged: ${JSON.stringify(s.slice(0, 30))}...`, () =>
      assert.strictEqual(FormulaFormat.smartTypingTransform(s), null));
  }
}

console.log('Subscript/superscript markers -- "_{...}"/"^{...}" additive plain-text notation');
{
  function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function render(s) { return FormulaFormat.renderMarkersHtml(s, esc); }

  test('a subscript marker renders as a real <sub>', () => assert.strictEqual(render('n_{A}'), 'n<sub>A</sub>'));
  test('a superscript marker renders as a real <sup>', () => assert.strictEqual(render('x^{B}'), 'x<sup>B</sup>'));
  test('a multi-character marker body is kept whole, not split', () => assert.strictEqual(render('CH_{3}CH_{2}'), 'CH<sub>3</sub>CH<sub>2</sub>'));
  test('plain text with no marker at all is escaped unchanged', () => assert.strictEqual(render('ordinary text'), 'ordinary text'));
  test('surrounding text (including a leading "=") is still escaped around the marker', () =>
    assert.strictEqual(render('= n_{A} + n_{B}'), '= n<sub>A</sub> + n<sub>B</sub>'));
  test('HTML-significant characters inside the marker body are still escaped', () => assert.strictEqual(render('x_{<y>}'), 'x<sub>&lt;y&gt;</sub>'));
  test('HTML-significant characters outside any marker are still escaped', () => assert.strictEqual(render('a < b_{C}'), 'a &lt; b<sub>C</sub>'));
  test('a bare caret/underscore with no brace group is left as plain escaped text, not treated as a marker', () =>
    assert.strictEqual(render('mass^2 and x_3'), 'mass^2 and x_3'));
  test('an unclosed marker (no matching "}") is left as plain escaped text', () => assert.strictEqual(render('x_{A'), 'x_{A'));
  test('empty/null input renders as an empty string, never throws', () => {
    assert.strictEqual(render(''), '');
    assert.strictEqual(render(null), '');
    assert.strictEqual(render(undefined), '');
  });
  test('existing Unicode digit subscript convention is completely untouched (no overlap with the marker)', () =>
    assert.strictEqual(render('H\u2082O and Ca\u00b2\u207a'), 'H\u2082O and Ca\u00b2\u207a'));
  test('a marker can sit inside a fraction operand exactly like the task\'s own example', () => {
    const blocks = FormulaFormat.parsePreview('= (n_{A} / n_{A} + n_{B})');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'text', value: '= ' },
      { type: 'fraction', num: 'n_{A}', den: 'n_{A} + n_{B}' },
    ]);
    assert.strictEqual(render(blocks[0].runs[1].num), 'n<sub>A</sub>');
    assert.strictEqual(render(blocks[0].runs[1].den), 'n<sub>A</sub> + n<sub>B</sub>');
  });
  test('a fraction operand with a word containing spaces and a period is still detected as a fraction (multi-term numerator/denominator)', () => {
    const blocks = FormulaFormat.parsePreview('(No. of moles of X / No. of moles of solution)');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'fraction', num: 'No. of moles of X', den: 'No. of moles of solution' },
    ]);
  });

  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }
  test('a valid "_{...}" marker is never flagged as a leftover raw_marker', () => assert(!types('n_{A} + n_{B}').includes('raw_marker')));
  test('a valid "^{...}" marker is never flagged as a leftover raw_marker', () => assert(!types('x^{B} here').includes('raw_marker')));
  test('a marker fraction with no other issues is completely clean', () => assert.deepStrictEqual(types('= (n_{A} / n_{A} + n_{B})'), []));
  test('an ordinary leftover caret (not a marker -- no brace right after it) is still flagged', () => assert(types('mass^2 unconverted').includes('raw_marker')));
  test('an ordinary leftover underscore (not a marker) is still flagged', () => assert(types('( _ / 4)').includes('raw_marker')));
  test('an incomplete marker (missing closing brace) is still flagged', () => assert(types('x_{A unfinished').includes('raw_marker')));
}

console.log('Nested fractions -- "(num / (num2 / den2))", any depth, still a single detection core');
{
  test('parsePreview keeps a nested fraction\'s num/den as flat strings (the inner fraction is reparsed only at render time)', () => {
    const blocks = FormulaFormat.parsePreview('(e / (e / m_{e}))');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'fraction', num: 'e', den: '(e / m_{e})' },
    ]);
  });
  test('a fraction nested in the numerator instead of the denominator', () => {
    const blocks = FormulaFormat.parsePreview('((a / b) / c)');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'fraction', num: '(a / b)', den: 'c' }]);
  });
  test('double nesting (three levels) still parses as one outer fraction', () => {
    const blocks = FormulaFormat.parsePreview('(a / (b / (c / d)))');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'fraction', num: 'a', den: '(b / (c / d))' }]);
  });
  test('two top-level slashes inside one group is not a recognized fraction (ambiguous, left as plain text)', () => {
    const blocks = FormulaFormat.parsePreview('(a / b / c)');
    assert.strictEqual(blocks[0].runs.some(r => r.type === 'fraction'), false);
  });

  function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function leaf(s) { return FormulaFormat.renderMarkersHtml(s, esc); }
  function renderLine(s) { return FormulaFormat.renderRunsHtml(FormulaFormat.previewLineRuns(s), leaf); }

  test('renderRunsHtml renders a flat fraction exactly as before', () => {
    assert.strictEqual(renderLine('(a / b)'),
      '<span class="ncert-preview-frac"><span class="ncert-preview-frac-num">a</span><span class="ncert-preview-frac-den">b</span></span>');
  });
  test('renderRunsHtml renders a nested fraction stacked at both levels', () => {
    assert.strictEqual(renderLine('(e / (e / m_{e}))'),
      '<span class="ncert-preview-frac">' +
      '<span class="ncert-preview-frac-num">e</span>' +
      '<span class="ncert-preview-frac-den"><span class="ncert-preview-frac">' +
      '<span class="ncert-preview-frac-num">e</span><span class="ncert-preview-frac-den">m<sub>e</sub></span>' +
      '</span></span></span>');
  });
  test('a nested fraction round-trips: parse then render reproduces the same stacked structure for a 3-level nest', () => {
    const html = renderLine('(a / (b / (c / d)))');
    assert.strictEqual((html.match(/ncert-preview-frac-num/g) || []).length, 3);
    assert.strictEqual((html.match(/ncert-preview-frac-den/g) || []).length, 3);
  });

  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }
  test('Chapter check: a nested fraction\'s two slashes are never flagged as lone', () =>
    assert.deepStrictEqual(types('(e / (e / m_{e})) is the specific charge'), []));
  test('Chapter check: a nested fraction with an empty outer numerator is still flagged', () =>
    assert(types('see ( / (e / m_{e})) here').includes('empty_fraction_slot')));
  test('Chapter check: an ambiguous two-slash group flags both slashes as lone', () =>
    assert.strictEqual(types('(a / b / c)').filter(t => t === 'lone_slash').length, 2));
}

console.log('New equation types -- sqrt, vec, abs, Greek/comparison symbols');
{
  function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function leaf(s) { return FormulaFormat.renderMarkersHtml(s, esc); }
  function renderLine(s) { return FormulaFormat.renderRunsHtml(FormulaFormat.previewLineRuns(s), leaf); }
  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }

  test('square root is recognized as its own run', () => {
    const blocks = FormulaFormat.parsePreview('\u221A(b^2 - 4ac)');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'sqrt', content: 'b^2 - 4ac' }]);
  });
  test('square root renders with a radical sign and an overlined body', () => {
    assert.strictEqual(renderLine('\u221A(x)'),
      '<span class="ncert-preview-sqrt"><span class="ncert-preview-sqrt-rad" aria-hidden="true">\u221A</span><span class="ncert-preview-sqrt-body">x</span></span>');
  });
  test('a fraction inside a sqrt still renders stacked (cross-nesting)', () => {
    const html = renderLine('\u221A((a / b))');
    assert(html.includes('ncert-preview-frac-num'));
  });
  test('vector is recognized as its own run and renders with the vec wrapper', () => {
    const blocks = FormulaFormat.parsePreview('vec(F)');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'vec', content: 'F' }]);
    assert.strictEqual(renderLine('vec(F)'), '<span class="ncert-preview-vec">F</span>');
  });
  test('absolute value (tight pipes, no inner space) is recognized', () => {
    const blocks = FormulaFormat.parsePreview('|a - b|');
    assert.deepStrictEqual(blocks[0].runs, [{ type: 'abs', content: 'a - b' }]);
  });
  test('absolute value never collides with the " | " table-row convention (a real table row is still a table block, never line-level abs scanning)', () => {
    const blocks = FormulaFormat.parsePreview('Col1 | Col2');
    assert.strictEqual(blocks[0].type, 'table');
  });
  test('a pipe with a space right after it is never read as absolute value', () => {
    const blocks = FormulaFormat.parsePreview('5| 6 roughly');
    assert.strictEqual(blocks[0].runs.some(r => r.type === 'abs'), false);
  });
  test('proportional-to and not-equal symbols are available for the Formula keyboard', () => {
    assert(FormulaFormat.SYMBOLS.includes('\u221d'));
    assert(FormulaFormat.SYMBOLS.includes('\u2260'));
  });
  test('ffFormatText still correctly subscripts a real formula written under a sqrt', () =>
    assert.strictEqual(fmt('\u221A(CaCO3)'), '\u221A(CaCO\u2083)'));
  test('ffFormatText leaves "vec(F)" alone -- lowercase "vec" never matches the element-symbol grammar', () =>
    assert.strictEqual(fmt('vec(F)'), 'vec(F)'));
  test('Chapter check never flags a sqrt/vec/abs span\'s own characters as lone slashes or unbalanced brackets', () =>
    assert.deepStrictEqual(types('\u221A(a/b) and vec(F) and |a/b|'), []));
}

console.log('Reaction condition above/below the arrow -- "\u2192{above}" / "\u2192{above; below}"');
{
  function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  function leaf(s) { return FormulaFormat.renderMarkersHtml(s, esc); }
  function renderLine(s) { return FormulaFormat.renderRunsHtml(FormulaFormat.previewLineRuns(s), leaf); }
  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }

  test('condition above the arrow only', () => {
    const blocks = FormulaFormat.parsePreview('A \u2192{Pt, 300 \u00b0C} B');
    assert.deepStrictEqual(blocks[0].runs, [
      { type: 'text', value: 'A ' },
      { type: 'arrowcond', arrow: '\u2192', above: 'Pt, 300 \u00b0C', below: null },
      { type: 'text', value: ' B' },
    ]);
  });
  test('condition above AND below the arrow, split on ";"', () => {
    const blocks = FormulaFormat.parsePreview('A \u2192{Ni; 573 K} B');
    assert.deepStrictEqual(blocks[0].runs[1], { type: 'arrowcond', arrow: '\u2192', above: 'Ni', below: '573 K' });
  });
  test('works after the equilibrium arrow too', () => {
    const blocks = FormulaFormat.parsePreview('A \u21cc{catalyst} B');
    assert.strictEqual(blocks[0].runs[1].type, 'arrowcond');
  });
  test('one optional space between the arrow and "{" is tolerated', () => {
    const blocks = FormulaFormat.parsePreview('A \u2192 {Pt} B');
    assert.strictEqual(blocks[0].runs[1].type, 'arrowcond');
  });
  test('renders the above text stacked above the arrow glyph', () => {
    assert.strictEqual(renderLine('\u2192{Pt}'),
      '<span class="ncert-preview-arrowcond"><span class="ncert-preview-arrow-above">Pt</span><span class="ncert-preview-arrow-glyph">\u2192</span></span>');
  });
  test('renders both above and below when both are given', () => {
    const html = renderLine('\u2192{Ni; 573 K}');
    assert(html.includes('ncert-preview-arrow-above'));
    assert(html.includes('ncert-preview-arrow-below'));
  });
  test('never collides with the " | " table convention or the fraction/concentration-bracket conventions', () => {
    // A reaction line with a condition, and a wholly separate table elsewhere, must each parse as
    // their own thing -- the ";" separator was chosen specifically to avoid this.
    const blocks = FormulaFormat.parsePreview('A \u2192{Pt; 300 \u00b0C} B\nCol1 | Col2');
    assert.strictEqual(blocks[0].type, 'line');
    assert.strictEqual(blocks[1].type, 'table');
  });
  test('"->{" (ASCII arrow) becomes the real marker once Smart typing\'s own arrow conversion runs first', () =>
    assert.strictEqual(FormulaFormat.formatText('A ->{Pt, 300 C} B').text.includes('\u2192{Pt, 300'), true));
  test('ffFormatText still subscripts a real catalyst formula inside the marker', () =>
    assert.strictEqual(fmt('\u2192{MnO2} B'), '\u2192{MnO\u2082} B'));
  test('Chapter check flags an arrow-condition marker with no closing "}"', () =>
    assert(types('A \u2192{Pt, 300 C unfinished').includes('unclosed_arrow_marker')));
  test('Chapter check: a well-formed arrow-condition marker has no issues', () =>
    assert.deepStrictEqual(types('A \u2192{Pt, 300 \u00b0C} B'), []));
  test('ffTidyEquations leaves an already-tight "\u2192{...}" marker completely untouched (carved out like a quoted span)', () =>
    assert.strictEqual(FormulaFormat.tidyEquations('A \u2192{Pt} B').text, 'A \u2192{Pt} B'));
  test('ffTidyEquations still spaces an ordinary bare arrow with no marker after it', () =>
    assert.strictEqual(FormulaFormat.tidyEquations('A\u2192B').text, 'A \u2192 B'));
}

console.log('Structure-diagram "[[struct]]" blocks -- opaque, untouched by every normalizer, rendered as a fixed-width character grid');
{
  // A synthetic (never a real book drawing) struct block, as server.py's own layout would
  // produce it for an invented two-atom chain.
  const STRUCT_TEXT = 'CH3\u2013CH3\n[[struct]]\n CH3    \n      \\   \n         CH3\n[[/struct]]';

  test('parsePreview recognizes a "[[struct]]" block as its own block type, markers stripped', () => {
    const blocks = FormulaFormat.parsePreview(STRUCT_TEXT);
    assert.strictEqual(blocks.length, 2);
    assert.deepStrictEqual(blocks[0], { type: 'line', runs: [{ type: 'text', value: 'CH3\u2013CH3' }] });
    assert.strictEqual(blocks[1].type, 'struct');
    assert.strictEqual(blocks[1].content, ' CH3    \n      \\   \n         CH3');
  });
  test('an unclosed "[[struct]]" (no matching "[[/struct]]") still produces a best-effort struct block, never a crash', () => {
    const blocks = FormulaFormat.parsePreview('before\n[[struct]]\n CH3\n   \\\n');
    assert.strictEqual(blocks[blocks.length - 1].type, 'struct');
  });

  test('renderStructBlockHtml renders one fixed-width char span per character, one row div per line', () => {
    const html = FormulaFormat.renderStructBlockHtml(' C\\', (s) => s);
    assert.strictEqual(html, '<div class="ncert-struct-block"><div class="ncert-struct-row">'
      + '<span class="ncert-struct-char">&nbsp;</span>'
      + '<span class="ncert-struct-char">C</span>'
      + '<span class="ncert-struct-char">\\</span>'
      + '</div></div>');
  });
  test('renderStructBlockHtml renders a blank line as a single non-breaking-space char span, never an empty div', () => {
    const html = FormulaFormat.renderStructBlockHtml('', (s) => s);
    assert.strictEqual(html, '<div class="ncert-struct-block"><div class="ncert-struct-row"><span class="ncert-struct-char">&nbsp;</span></div></div>');
  });
  test('renderStructBlockHtml escapes HTML-significant characters via the caller-supplied escapeFn', () => {
    const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const html = FormulaFormat.renderStructBlockHtml('<', esc);
    assert(html.includes('&lt;'));
  });

  test('isInsideStructBlock is true for a caret positioned inside the block, false outside it', () => {
    assert.strictEqual(FormulaFormat.isInsideStructBlock(STRUCT_TEXT, STRUCT_TEXT.indexOf('CH3', STRUCT_TEXT.indexOf('[[struct]]'))), true);
    assert.strictEqual(FormulaFormat.isInsideStructBlock(STRUCT_TEXT, 0), false);
    assert.strictEqual(FormulaFormat.isInsideStructBlock(STRUCT_TEXT, STRUCT_TEXT.length), false);
  });

  test('ffFormatText never touches anything inside a struct block (a bare "/" and "\\" survive, no chemistry-formula detection fires)', () => {
    assert.strictEqual(FormulaFormat.formatText(STRUCT_TEXT).text, STRUCT_TEXT);
  });
  test('ffTidyEquations never touches anything inside a struct block (no stray spacing applied around its "\\")', () => {
    assert.strictEqual(FormulaFormat.tidyEquations(STRUCT_TEXT).text, STRUCT_TEXT);
  });
  test('ffConvertFractions never merges lines inside a struct block, even ones shaped like its own patterns', () => {
    const text = '[[struct]]\n3\n---\n4\n[[/struct]]';
    assert.deepStrictEqual(FormulaFormat.convertFractions(text), { text: text, count: 0 });
  });
  test('smartTypingTransform-reused pipeline (formatText+tidyEquations) is a true no-op on an already-stored struct block', () => {
    assert.strictEqual(FormulaFormat.smartTypingTransform(STRUCT_TEXT), null);
  });

  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }
  test('Chapter check never flags anything inside a struct block (lone slash, lone-char lines, double spaces all suppressed)', () =>
    assert.deepStrictEqual(types(STRUCT_TEXT), []));
  test('Chapter check still flags issues OUTSIDE a struct block normally', () =>
    assert(types('ratio is 5/6 roughly\n' + STRUCT_TEXT).includes('lone_slash')));
  test('Chapter check on a text with only an unclosed struct block raises no issues (never half-flags a partial block)', () =>
    assert.deepStrictEqual(types('[[struct]]\n 1\n/\n'), []));
}

console.log('Figure markers "[[figure: <path> | <caption>]]" -- additive, opaque, read by chat.html/admin previews too');
{
  const MARKER = '[[figure: ncert-figures/0123456789abcdef0123456789abcdef.webp | An invented diagram]]';
  function types(s) { return FormulaFormat.checkSectionIssues(s).map(x => x.type); }

  test('parsePreview recognizes a figure marker as its own block, with path and caption extracted', () => {
    // Blank lines are each their own 'line' block (same as everywhere else in this file) -- the
    // figure block itself sits at index 2, between the two blank-line blocks either side of it.
    const blocks = FormulaFormat.parsePreview('Paragraph text.\n\n' + MARKER + '\n\nMore text.');
    assert.strictEqual(blocks.length, 5);
    assert.deepStrictEqual(blocks[2], { type: 'figure', path: 'ncert-figures/0123456789abcdef0123456789abcdef.webp', caption: 'An invented diagram' });
  });
  test('a figure marker line is never read as a table row despite its own internal " | "', () => {
    const blocks = FormulaFormat.parsePreview(MARKER);
    assert.strictEqual(blocks[0].type, 'figure');
  });
  test('tolerant of no space after "[[figure:" and around "|"', () => {
    const blocks = FormulaFormat.parsePreview('[[figure:ncert-figures/abc.png|Tight spacing]]');
    assert.deepStrictEqual(blocks[0], { type: 'figure', path: 'ncert-figures/abc.png', caption: 'Tight spacing' });
  });

  test('ffFormatText never touches a figure marker line at all', () =>
    assert.strictEqual(FormulaFormat.formatText(MARKER).text, MARKER));
  test('ffTidyEquations never touches a figure marker line at all', () =>
    assert.strictEqual(FormulaFormat.tidyEquations(MARKER).text, MARKER));
  test('ffConvertFractions never merges a figure marker with an adjacent line, even one shaped like its own pattern', () => {
    const text = MARKER + '\n3\n---\n4';
    assert.deepStrictEqual(FormulaFormat.convertFractions(text), { text: MARKER + '\n(3 / 4)', count: 1 });
  });
  test('smartTypingTransform-reused pipeline is a true no-op on an already-stored figure marker', () =>
    assert.strictEqual(FormulaFormat.smartTypingTransform(MARKER), null));

  test('Chapter check: a well-formed figure marker with a real caption has no issues at all', () =>
    assert.deepStrictEqual(types('Some text.\n\n' + MARKER), []));
  test('Chapter check: the "/" inside the figure marker\'s own storage path is never flagged as a lone slash', () =>
    assert(!types(MARKER).includes('lone_slash')));
  test('Chapter check: an empty caption is flagged', () =>
    assert(types('[[figure: ncert-figures/abc.png | ]]').includes('empty_figure_caption')));
  test('Chapter check: a caption of only whitespace is still flagged empty', () =>
    assert(types('[[figure: ncert-figures/abc.png |    ]]').includes('empty_figure_caption')));
  test('Chapter check: a malformed marker (no "|" at all) is flagged', () =>
    assert(types('[[figure: ncert-figures/abc.png]]').includes('malformed_figure_marker')));
  test('Chapter check: a malformed marker (no closing "]]") is flagged', () =>
    assert(types('[[figure: ncert-figures/abc.png | caption').includes('malformed_figure_marker')));
  test('Chapter check: isInsideStructBlock also protects a figure marker line (used by the Smart typing guard)', () => {
    assert.strictEqual(FormulaFormat.isInsideStructBlock(MARKER, 20), true);
    assert.strictEqual(FormulaFormat.isInsideStructBlock('before\n' + MARKER, 3), false);
  });

  test('ffBuildFigureMarkerLine assembles the exact stored shape', () =>
    assert.strictEqual(FormulaFormat.buildFigureMarkerLine('ncert-figures/abc.webp', 'A caption'),
      '[[figure: ncert-figures/abc.webp | A caption]]'));
  test('ffBuildFigureMarkerLine trims the caption and strips a stray "]]" rather than producing an unparsable line', () =>
    assert.strictEqual(FormulaFormat.buildFigureMarkerLine('ncert-figures/abc.webp', '  Weird]] caption  '),
      '[[figure: ncert-figures/abc.webp | Weird caption]]'));

  console.log('  -- automatic placement (ffInsertFigureMarker) --');
  function insert(text, pos) { return FormulaFormat.insertFigureMarker(text, pos, MARKER); }

  test('middle of a paragraph: splits it in two, marker between, one blank line each side, no character lost', () => {
    const text = 'First sentence. Second sentence follows.';
    const r = insert(text, 'First sentence.'.length);
    assert.strictEqual(r.text, 'First sentence.\n\n' + MARKER + '\n\nSecond sentence follows.');
  });
  test('start of a paragraph: marker goes before it, one blank line between, nothing above', () => {
    const text = 'This whole paragraph stays together.';
    const r = insert(text, 0);
    assert.strictEqual(r.text, MARKER + '\n\nThis whole paragraph stays together.');
  });
  test('end of a paragraph: marker goes after it, one blank line between, nothing below', () => {
    const text = 'This whole paragraph stays together.';
    const r = insert(text, text.length);
    assert.strictEqual(r.text, 'This whole paragraph stays together.\n\n' + MARKER);
  });
  test('on a blank line between two paragraphs: marker slots in, exactly one blank line kept each side', () => {
    const text = 'Paragraph one.\n\nParagraph two.';
    const r = insert(text, 'Paragraph one.\n'.length);
    assert.strictEqual(r.text, 'Paragraph one.\n\n' + MARKER + '\n\nParagraph two.');
  });
  test('right next to an existing figure: never creates two blank lines in a row', () => {
    const existing = '[[figure: ncert-figures/existing0000000000000000000000.png | Existing]]';
    const text = 'Paragraph one.\n\n' + existing + '\n\nParagraph two.';
    const r = insert(text, 'Paragraph one.'.length);
    assert.strictEqual(r.text, 'Paragraph one.\n\n' + MARKER + '\n\n' + existing + '\n\nParagraph two.');
    assert(!r.text.includes('\n\n\n'), 'must never contain two blank lines in a row');
  });
  test('very start of the whole document: no leading blank line needed, only a trailing one', () => {
    const r = insert('Only paragraph here.', 0);
    assert.strictEqual(r.text, MARKER + '\n\nOnly paragraph here.');
  });
  test('very end of the whole document: no trailing blank line needed, only a leading one', () => {
    const text = 'Only paragraph here.';
    const r = insert(text, text.length);
    assert.strictEqual(r.text, text + '\n\n' + MARKER);
  });
  test('trailing/leading whitespace exactly at the split point is trimmed, every other character survives', () => {
    const text = 'Hello   world, this is a test sentence.';
    const r = insert(text, 'Hello   '.length);
    assert.strictEqual(r.text, 'Hello\n\n' + MARKER + '\n\nworld, this is a test sentence.');
  });
  test('splitting never loses or reorders a single non-whitespace character', () => {
    const text = 'Alpha beta gamma delta epsilon zeta eta theta.';
    const r = insert(text, 'Alpha beta gamma '.length);
    const nonWhitespaceBefore = text.replace(/\s+/g, '');
    const nonWhitespaceAfter = r.text.replace(MARKER, '').replace(/\s+/g, '');
    assert.strictEqual(nonWhitespaceAfter, nonWhitespaceBefore);
  });
  test('cursor position returned lands right after everything just inserted', () => {
    const text = 'Paragraph one.\n\nParagraph two.';
    const r = insert(text, 'Paragraph one.\n'.length);
    assert.strictEqual(r.text.slice(r.cursorPos), 'Paragraph two.');
  });
  test('inserting into a totally empty field still produces a clean, parseable marker', () => {
    const r = insert('', 0);
    assert.strictEqual(r.text, MARKER);
    assert.deepStrictEqual(FormulaFormat.parsePreview(r.text)[0].type, 'figure');
  });
  test('existing sample inputs with no figure marker at all are completely unaffected by any of this', () => {
    const sample = 'Water (H\u2082O) is formed when (2 mol H\u2082 / 1 mol O\u2082) react.';
    assert.strictEqual(FormulaFormat.formatText(sample).text, sample);
    assert.strictEqual(FormulaFormat.tidyEquations(sample).text, sample);
    assert.deepStrictEqual(FormulaFormat.checkSectionIssues(sample), []);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
