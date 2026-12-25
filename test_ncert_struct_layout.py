"""Tests for the deterministic structure-diagram layout functions in server.py
(_ncert_struct_layout_one/_ncert_struct_layout/_ncert_struct_condensed_formula) -- the code that
turns the model's own atom/bond JSON into the stored "[[struct]]"/"[[/struct]]" plain-text block
and condensed formula line, with NO model involvement in the actual drawing.

Every molecule here is invented for this test file -- none are copied from any NCERT book page.

Run with: .venv/Scripts/python.exe -m pytest test_ncert_struct_layout.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
import server

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))
    assert condition, detail


# ---------------- Shape A: zigzag chain with a branch hanging DOWN ----------------
STRUCT_A = {
    "atoms": [
        {"id": "C1", "label": "CH3", "row": 0, "col": 0},
        {"id": "C2", "label": "CH", "row": 1, "col": 1},
        {"id": "C3", "label": "CH2", "row": 0, "col": 2},
        {"id": "C4", "label": "CH3", "row": 1, "col": 3},
        {"id": "C5", "label": "CH3", "row": 2, "col": 1},
    ],
    "bonds": [
        {"a": "C1", "b": "C2", "order": 1},
        {"a": "C2", "b": "C3", "order": 1},
        {"a": "C3", "b": "C4", "order": 1},
        {"a": "C2", "b": "C5", "order": 1},
    ],
}
STRUCT_A_LINES = [
    " CH3             CH2            ",
    "      \\       /       \\         ",
    "          CH             CH3    ",
    "          |                     ",
    "         CH3                    ",
]


def test_zigzag_with_branch_hanging_down():
    print("\n# A zigzag chain with a branch hanging down from a low-row atom lays out exactly")
    check("exact line-for-line layout", server._ncert_struct_layout_one(STRUCT_A) == STRUCT_A_LINES, server._ncert_struct_layout_one(STRUCT_A))
    check("condensed formula places the branch in parens after its backbone atom",
          server._ncert_struct_condensed_formula(STRUCT_A) == "CH3\u2013CH(CH3)\u2013CH2\u2013CH3",
          server._ncert_struct_condensed_formula(STRUCT_A))
    check("the full [[struct]] block wraps the exact same lines",
          server._ncert_struct_layout([STRUCT_A]) == "[[struct]]\n" + "\n".join(STRUCT_A_LINES) + "\n[[/struct]]")


# ---------------- Shape B: zigzag chain with a branch hanging UP ----------------
STRUCT_B = {
    "atoms": [
        {"id": "C1", "label": "CH3", "row": 1, "col": 0},
        {"id": "C2", "label": "CH", "row": 0, "col": 1},
        {"id": "C3", "label": "CH2", "row": 1, "col": 2},
        {"id": "C4", "label": "CH3", "row": -1, "col": 1},
    ],
    "bonds": [
        {"a": "C1", "b": "C2", "order": 1},
        {"a": "C2", "b": "C3", "order": 1},
        {"a": "C2", "b": "C4", "order": 1},
    ],
}
STRUCT_B_LINES = [
    "         CH3            ",
    "          |             ",
    "          CH            ",
    "      /       \\         ",
    " CH3             CH2    ",
]


def test_zigzag_with_branch_hanging_up():
    print("\n# A zigzag chain with a branch hanging up from a high-row atom lays out exactly")
    check("exact line-for-line layout", server._ncert_struct_layout_one(STRUCT_B) == STRUCT_B_LINES, server._ncert_struct_layout_one(STRUCT_B))
    check("condensed formula", server._ncert_struct_condensed_formula(STRUCT_B) == "CH3\u2013CH(CH3)\u2013CH2", server._ncert_struct_condensed_formula(STRUCT_B))


# ---------------- Shape C: chain with a double bond ----------------
STRUCT_C = {
    "atoms": [
        {"id": "C1", "label": "CH3", "row": 0, "col": 0},
        {"id": "C2", "label": "CH2", "row": 1, "col": 1},
        {"id": "C3", "label": "C", "row": 0, "col": 2},
        {"id": "O1", "label": "O", "row": 0, "col": 3},
    ],
    "bonds": [
        {"a": "C1", "b": "C2", "order": 1},
        {"a": "C2", "b": "C3", "order": 1},
        {"a": "C3", "b": "O1", "order": 2},
    ],
}
STRUCT_C_LINES = [
    " CH3              C   =   O     ",
    "      \\       /                 ",
    "         CH2                    ",
]


def test_chain_with_a_double_bond():
    print("\n# A chain ending in a horizontal double bond (C=O) uses '=', clearly distinguishable from a single bond")
    check("exact line-for-line layout", server._ncert_struct_layout_one(STRUCT_C) == STRUCT_C_LINES, server._ncert_struct_layout_one(STRUCT_C))
    check("condensed formula uses '=' for the double bond", server._ncert_struct_condensed_formula(STRUCT_C) == "CH3\u2013CH2\u2013C=O", server._ncert_struct_condensed_formula(STRUCT_C))


# ---------------- Shape D: two structures side by side with captions ----------------
STRUCT_D1 = {
    "caption": "(a)", "group": 0,
    "atoms": [
        {"id": "C1", "label": "CH3", "row": 0, "col": 0},
        {"id": "C2", "label": "CH3", "row": 1, "col": 1},
    ],
    "bonds": [{"a": "C1", "b": "C2", "order": 1}],
}
STRUCT_D2 = {
    "caption": "(b)", "group": 0,
    "atoms": [
        {"id": "C1", "label": "CH2", "row": 0, "col": 0},
        {"id": "C2", "label": "CH2", "row": 1, "col": 1},
    ],
    "bonds": [{"a": "C1", "b": "C2", "order": 2}],
}
STRUCT_D_EXPECTED = (
    "[[struct]]\n"
    " CH3                 CH2            \n"
    "      \\                  \\\\         \n"
    "         CH3                 CH2    \n"
    "      (a)                 (b)       \n"
    "[[/struct]]"
)


def test_two_structures_side_by_side_with_captions():
    print("\n# Two structures with the same group are placed side by side, row-matched, captions kept with their own structure")
    result = server._ncert_struct_layout([STRUCT_D1, STRUCT_D2])
    check("exact combined block", result == STRUCT_D_EXPECTED, result)
    check("structure D2's double bond renders as a doubled backslash, distinguishable from D1's single", "\\\\\\\\" in result or result.count("\\\\") >= 1)


def test_structures_in_different_groups_are_stacked_not_side_by_side():
    print("\n# Structures in different groups are stacked vertically (a blank line between), never merged side by side")
    stacked_a = dict(STRUCT_D1, group=0)
    stacked_b = dict(STRUCT_D2, group=1)
    result = server._ncert_struct_layout([stacked_a, stacked_b])
    check("a blank line separates the two stacked groups", "\n\n" in result, result)
    check("still exactly one opening and one closing marker", result.count("[[struct]]") == 1 and result.count("[[/struct]]") == 1)


# ---------------- Shape E: short chain with only two atoms ----------------
STRUCT_E = {
    "atoms": [
        {"id": "C1", "label": "CH3", "row": 0, "col": 0},
        {"id": "C2", "label": "CH3", "row": 1, "col": 1},
    ],
    "bonds": [{"a": "C1", "b": "C2", "order": 1}],
}
STRUCT_E_LINES = [
    " CH3            ",
    "      \\         ",
    "         CH3    ",
]


def test_short_chain_with_only_two_atoms():
    print("\n# A two-atom structure (the smallest possible case) lays out exactly")
    check("exact line-for-line layout", server._ncert_struct_layout_one(STRUCT_E) == STRUCT_E_LINES, server._ncert_struct_layout_one(STRUCT_E))
    check("condensed formula", server._ncert_struct_condensed_formula(STRUCT_E) == "CH3\u2013CH3")


# ---------------- Robustness: never draw something it can't lay out cleanly ----------------
def test_non_adjacent_bond_raises_too_complex():
    print("\n# A bond between atoms that are not row/col-adjacent in a recognized way is never drawn -- flagged too complex instead")
    bad = {
        "atoms": [
            {"id": "A", "label": "CH3", "row": 0, "col": 0},
            {"id": "B", "label": "CH3", "row": 0, "col": 5},
        ],
        "bonds": [{"a": "A", "b": "B", "order": 1}],
    }
    with pytest.raises(server.StructureTooComplexError):
        server._ncert_struct_layout_one(bad)


def test_bond_to_unknown_atom_raises_too_complex():
    print("\n# A bond referencing an atom id that doesn't exist is never drawn -- flagged too complex instead")
    bad = {
        "atoms": [{"id": "A", "label": "CH3", "row": 0, "col": 0}],
        "bonds": [{"a": "A", "b": "GHOST", "order": 1}],
    }
    with pytest.raises(server.StructureTooComplexError):
        server._ncert_struct_layout_one(bad)


def test_no_atoms_raises_too_complex():
    print("\n# A structure with no atoms at all is never drawn -- flagged too complex instead")
    with pytest.raises(server.StructureTooComplexError):
        server._ncert_struct_layout_one({"atoms": [], "bonds": []})


def test_unsupported_bond_order_raises_too_complex():
    print("\n# A bond order outside 1/2/3 is never guessed at -- flagged too complex instead")
    bad = {
        "atoms": [
            {"id": "A", "label": "CH3", "row": 0, "col": 0},
            {"id": "B", "label": "CH3", "row": 1, "col": 1},
        ],
        "bonds": [{"a": "A", "b": "B", "order": 4}],
    }
    with pytest.raises(server.StructureTooComplexError):
        server._ncert_struct_layout_one(bad)


# ---------------- Ring/complex-structure rendering ----------------
def test_ring_render_includes_formula_name_and_blocks_insert():
    print("\n# A ring result shows its formula/name and is wrapped in an uncertain marker that blocks Insert")
    text = server._ncert_formula_render_ring({"name": "Cyclohexane", "molecular_formula": "C6H12", "condensed_formula": ""})
    check("name present", "Cyclohexane" in text, text)
    check("molecular formula present", "C6H12" in text, text)
    check("wrapped in the ring/complex uncertain marker", "[?ring or complex structure, check against the book?]" in text, text)


def test_ring_render_with_no_info_at_all_still_blocks_insert():
    print("\n# A ring result with literally no readable info still produces a valid, Insert-blocking marker")
    text = server._ncert_formula_render_ring({})
    check("still wrapped in the uncertain marker with nothing else glued on", text == "[?ring or complex structure, check against the book?]", text)


def main():
    tests = [
        test_zigzag_with_branch_hanging_down,
        test_zigzag_with_branch_hanging_up,
        test_chain_with_a_double_bond,
        test_two_structures_side_by_side_with_captions,
        test_structures_in_different_groups_are_stacked_not_side_by_side,
        test_short_chain_with_only_two_atoms,
        test_non_adjacent_bond_raises_too_complex,
        test_bond_to_unknown_atom_raises_too_complex,
        test_no_atoms_raises_too_complex,
        test_unsupported_bond_order_raises_too_complex,
        test_ring_render_includes_formula_name_and_blocks_insert,
        test_ring_render_with_no_info_at_all_still_blocks_insert,
    ]
    for t in tests:
        try:
            t()
        except AssertionError:
            pass
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    if _failed:
        print("FAILED:")
        for label in _failed:
            print(f"  - {label}")
    return len(_failed) == 0


if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
