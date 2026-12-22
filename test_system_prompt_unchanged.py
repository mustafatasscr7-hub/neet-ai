"""Regression test for server.py's SYSTEM_PROMPT: the chat system prompt is a non-raw triple-
quoted string that contains a couple of literal backslash sequences for LaTeX delimiter examples
(see the diagram-rule text near line 913), which used to trigger a SyntaxWarning ("\\(" is an
invalid escape sequence). The fix escaped just those two backslashes (not a blanket r\"\"\" on the
whole string, which would also stop the string's other, intentional "\\\\" escapes from
collapsing to a single backslash -- changing the prompt's real content). This test pins the
runtime string's sha256, captured BEFORE that fix, so any future edit to this file that changes
the prompt's actual text -- not just its source-level escaping -- fails loudly here instead of
silently shipping a different system prompt.

Run with: python test_system_prompt_unchanged.py
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401  -- sets dummy provider-key env vars before server.py's module load
import server

# Captured from server.SYSTEM_PROMPT on the exact commit before the escaping fix (same runtime
# value either way -- the fix only removes the SyntaxWarning, it does not change this string).
EXPECTED_SHA256 = "048d139e2787d9567ef627c0023647db8b9d6f3a4890f53dc6e64bee36548e02"  # pragma: allowlist secret -- a content hash, not a credential
EXPECTED_LENGTH = 50472

_passed = []
_failed = []


def check(label, condition, detail=""):
    if condition:
        _passed.append(label)
        print(f"  PASS: {label}")
    else:
        _failed.append(label)
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


def test_system_prompt_byte_identical():
    print("\n# SYSTEM_PROMPT is byte-identical to before the escaping fix")
    actual = server.SYSTEM_PROMPT
    actual_hash = hashlib.sha256(actual.encode("utf-8")).hexdigest()
    check("length matches the value captured before the fix", len(actual) == EXPECTED_LENGTH,
          f"len={len(actual)} expected={EXPECTED_LENGTH}")
    check("sha256 matches the value captured before the fix", actual_hash == EXPECTED_SHA256,
          f"got={actual_hash} expected={EXPECTED_SHA256}")
    # The two backslash sequences the fix targeted must still decode to a literal backslash
    # followed by the paren -- i.e. the escaping, not the characters themselves, changed.
    check("the literal '\\(' from the LaTeX-delimiter example is still present", "\\(" in actual)
    check("the literal '\\)' from the LaTeX-delimiter example is still present", "\\)" in actual)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_system_prompt_byte_identical()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
