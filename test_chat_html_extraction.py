"""Regression test for the chat.html inline-JS/CSS extraction (tools/extract_chat_inline.py,
perf task 3): proves chat.app.js/chat.app.css are still byte-for-byte what was removed from
chat.html's inline <script>/<style> blocks, chat.html itself references them at the same
positions it used to have the inline blocks, and the two tiny bootstrap <script> blocks (theme-
flash, plan-flash -- must keep running before first paint) are still inline, untouched.

Run with: python test_chat_html_extraction.py
Offline, no network/Supabase/model calls -- pure filesystem + hashing.
"""
import hashlib
import json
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
    """check() never raises -- see conftest.assert_no_new_check_failures's own docstring for why
    this wrapper is needed for plain pytest to see a real failure here."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


BASE = os.path.dirname(os.path.abspath(__file__))
MANIFEST_PATH = os.path.join(BASE, "tools", "chat_extraction_manifest.json")


def _sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_extracted_files_are_byte_identical_to_manifest():
    print("\n# chat.app.js/chat.app.css are byte-identical to what tools/extract_chat_inline.py removed")
    manifest = json.load(open(MANIFEST_PATH, encoding="utf-8"))
    for name in ("chat.app.js", "chat.app.css"):
        path = os.path.join(BASE, name)
        expected = manifest[name]
        actual_bytes = os.path.getsize(path)
        actual_sha256 = _sha256(path)
        check(f"{name}: size matches the manifest taken at extraction time",
              actual_bytes == expected["bytes"], (actual_bytes, expected["bytes"]))
        check(f"{name}: sha256 matches the manifest taken at extraction time (byte-identical to the removed inline code)",
              actual_sha256 == expected["sha256"], (actual_sha256, expected["sha256"]))


def test_chat_html_shape():
    print("\n# chat.html: external refs present at the right spots, no large inline blocks left, tiny bootstrap scripts untouched")
    chat_html = open(os.path.join(BASE, "chat.html"), encoding="utf-8").read()

    check('chat.html references /chat.app.js at the script\'s old position',
          '<script src="/chat.app.js"></script>' in chat_html)
    check('chat.html references /chat.app.css at the style\'s old position',
          '<link rel="stylesheet" href="/chat.app.css">' in chat_html)

    # Same size-based classification tools/extract_chat_inline.py itself uses: nothing inline
    # left in chat.html should be anywhere near the size of what used to be the big app script.
    style_blocks = re.findall(r'<style>\r?\n(.*?)\r?\n *</style>\r?\n', chat_html, re.DOTALL)
    script_blocks = re.findall(r'<script>\r?\n(.*?)\r?\n *</script>\r?\n', chat_html, re.DOTALL)
    check("no inline <style> block left in chat.html (the one that existed moved to chat.app.css)",
          len(style_blocks) == 0, [len(b) for b in style_blocks])
    check("exactly the two tiny bootstrap <script> blocks are still inline (theme-flash, plan-flash)",
          len(script_blocks) == 2 and all(len(b) < 2000 for b in script_blocks),
          [len(b) for b in script_blocks])
    check("one of the two remaining inline scripts is the theme-flash fix",
          any("light-mode" in b and "localStorage.getItem('theme')" in b for b in script_blocks))
    check("the other remaining inline script is the plan-flash fix",
          any("lastKnownPlan" in b for b in script_blocks))

    # The reference tags sit at the SAME relative position in the document the inline blocks
    # used to: script src right after shortcuts.js (the last external script before the app
    # logic used to start), style link where the inline <style> used to open.
    check('<script src="/chat.app.js"> comes right after shortcuts.js, same spot the big inline script used to start',
          '<script src="/shortcuts.js"></script>\n  <script src="/chat.app.js"></script>' in chat_html,
          chat_html[chat_html.find('shortcuts.js') - 20: chat_html.find('shortcuts.js') + 120])


def test_extraction_tool_check_mode_passes():
    print("\n# tools/extract_chat_inline.py --check agrees chat.html is in the post-extraction shape")
    import subprocess
    result = subprocess.run(
        [sys.executable, os.path.join(BASE, "tools", "extract_chat_inline.py"), "--check"],
        cwd=BASE, capture_output=True, text=True,
    )
    check("extract_chat_inline.py --check exits 0", result.returncode == 0, (result.returncode, result.stdout, result.stderr))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_extracted_files_are_byte_identical_to_manifest()
    test_chat_html_shape()
    test_extraction_tool_check_mode_passes()
    print(f"\n{len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
