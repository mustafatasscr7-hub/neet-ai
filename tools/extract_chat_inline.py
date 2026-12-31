"""Mechanically moves chat.html's one big inline <script> block and its one inline <style> block
into external files (chat.app.js, chat.app.css), replacing each with a same-position reference
tag. Byte-for-byte: the extracted files get EXACTLY the bytes that were between the tags, nothing
added or re-encoded. Writes chat_extraction_manifest.json alongside this script, recording the
sha256/length of each file AT THE MOMENT OF EXTRACTION -- test_chat_html_extraction.py and
test-chat-html-extraction.js both re-hash the current chat.app.js/chat.app.css and compare against
this manifest, which is how they prove the external files are still exactly the bytes that were
removed from chat.html (not a re-derivation at test time -- a frozen fingerprint taken right here).

Run with: python tools/extract_chat_inline.py [--check]
--check: verify chat.html is still in its POST-extraction shape (external refs present, no large
inline blocks left) without writing anything -- used by a test/CI step to catch anyone hand-editing
a huge inline block back into chat.html later.

Only chat.html is touched. Everything else (the two tiny inline bootstrap <script> blocks --
theme-flash and plan-flash fixes -- that must keep running before first paint) is left exactly
where it is: this only ever moves an inline block whose content exceeds SIZE_THRESHOLD bytes, and
those two are nowhere close to it.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHAT_HTML = REPO_ROOT / "chat.html"
JS_OUT = REPO_ROOT / "chat.app.js"
CSS_OUT = REPO_ROOT / "chat.app.css"
MANIFEST = Path(__file__).resolve().parent / "chat_extraction_manifest.json"

# Comfortably above the two tiny bootstrap scripts (each well under 1 KB) and comfortably below
# the one big app script (hundreds of KB) -- see chat.html's own two inline <script> blocks near
# the top of <head> for what must stay inline.
SIZE_THRESHOLD = 2000

STYLE_RE = re.compile(rb'( *)<style>\r?\n(.*?)\r?\n( *)</style>\r?\n', re.DOTALL)
SCRIPT_RE = re.compile(rb'( *)<script>\r?\n(.*?)\r?\n( *)</script>\r?\n', re.DOTALL)


def _eol(html: bytes) -> bytes:
    return b"\r\n" if b"\r\n" in html else b"\n"


def extract():
    html = CHAT_HTML.read_bytes()
    eol = _eol(html)

    style_matches = list(STYLE_RE.finditer(html))
    if len(style_matches) != 1:
        raise SystemExit(f"expected exactly one <style> block in chat.html, found {len(style_matches)}")
    style_match = style_matches[0]
    style_indent, style_content = style_match.group(1), style_match.group(2)

    script_matches = list(SCRIPT_RE.finditer(html))
    big_scripts = [m for m in script_matches if len(m.group(2)) > SIZE_THRESHOLD]
    if len(big_scripts) != 1:
        raise SystemExit(f"expected exactly one inline <script> block over {SIZE_THRESHOLD} bytes, found {len(big_scripts)}")
    script_match = big_scripts[0]
    script_indent = script_match.group(1)
    script_content = script_match.group(2)

    js_bytes = script_content + eol
    css_bytes = style_content + eol
    JS_OUT.write_bytes(js_bytes)
    CSS_OUT.write_bytes(css_bytes)

    # Replace script FIRST: both regexes are re-run fresh against the one in-memory `html`, and
    # each only ever matches its own kind of tag, so running them in either order is equivalent --
    # this order is arbitrary, not load-bearing.
    new_html = SCRIPT_RE.sub(
        lambda m: (m.group(1) + b'<script src="/chat.app.js"></script>' + eol)
        if len(m.group(2)) > SIZE_THRESHOLD else m.group(0),
        html,
    )
    new_html = STYLE_RE.sub(
        lambda m: m.group(1) + b'<link rel="stylesheet" href="/chat.app.css">' + eol,
        new_html,
    )
    CHAT_HTML.write_bytes(new_html)
    write_manifest(js_bytes, css_bytes)


def write_manifest(js_bytes: bytes, css_bytes: bytes):
    manifest = {
        "chat.app.js": {"bytes": len(js_bytes), "sha256": hashlib.sha256(js_bytes).hexdigest()},
        "chat.app.css": {"bytes": len(css_bytes), "sha256": hashlib.sha256(css_bytes).hexdigest()},
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    for name, info in manifest.items():
        print(f"{name}: {info['bytes']} bytes, sha256={info['sha256']}")


def check():
    html = CHAT_HTML.read_bytes()
    problems = []
    if b'<script src="/chat.app.js"></script>' not in html:
        problems.append("missing <script src=\"/chat.app.js\"> reference")
    if b'<link rel="stylesheet" href="/chat.app.css">' not in html:
        problems.append("missing <link href=\"/chat.app.css\"> reference")
    for m in STYLE_RE.finditer(html):
        if len(m.group(2)) > SIZE_THRESHOLD:
            problems.append(f"a {len(m.group(2))}-byte inline <style> block has crept back into chat.html")
    for m in SCRIPT_RE.finditer(html):
        if len(m.group(2)) > SIZE_THRESHOLD:
            problems.append(f"a {len(m.group(2))}-byte inline <script> block has crept back into chat.html")
    if problems:
        print("\n".join(problems))
        return False
    print("chat.html: extraction shape OK")
    return True


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.exit(0 if check() else 1)
    extract()
