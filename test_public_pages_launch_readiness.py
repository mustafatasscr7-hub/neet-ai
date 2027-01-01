"""Regression tests for the 2026-12-31 launch-readiness audit: no purple accent colors left in
any served page, index/pricing/login carry working share-preview (OG/Twitter) tags, robots.txt
blocks everything by default (hidden mode -- see tools/go_public.py, which flips this to allow
real crawling in one step once the site is ready), pricing.html's dead "international pricing"
anchor is gone, and the i18n pricing namespace has no leftover reference to the keys that anchor
used.

Run with: python test_public_pages_launch_readiness.py
Plain pass/fail harness, same shape as test_admin_password_hygiene.py. Fully offline -- only
reads files already on disk, makes no network or server calls.
"""
import os
import re
import sys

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
        print(f"  FAIL: {label}" + (f" -- {detail}" if detail else ""))


@pytest.fixture(autouse=True)
def _fail_pytest_on_check_failures():
    """Same pytest-visibility gap as test_answer_quality_fixes.py/test_no_service_key_bearer.py --
    without this, pytest reports every test_* function here as PASSED regardless of what
    check() recorded, since none of them use a bare assert."""
    before = len(_failed)
    yield
    assert_no_new_check_failures(_failed, before)


REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
EXCLUDED_DIRS = {".git", "node_modules", "vendor", "test-fixtures"}

# The purple shades the 2026-12-31 audit actually found and replaced. A regression here means a
# new purple value crept back in, not that the word "purple" appears in a comment -- several
# comments in chat.html legitimately say "never purple" to document the fix.
PURPLE_HEXES = ["7c3aed", "8b5cf6", "a855f7", "9333ea", "6d28d9", "a78bfa"]
PURPLE_RE = re.compile("|".join(re.escape(h) for h in PURPLE_HEXES), re.IGNORECASE)


def _served_source_files():
    out = []
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in EXCLUDED_DIRS and not d.startswith(".")]
        for name in files:
            if not name.endswith((".html", ".css", ".js")):
                continue
            if name.endswith(".min.js"):
                continue
            out.append(os.path.join(root, name))
    return out


def _read(path):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def test_no_purple_left_in_served_files():
    print("\n# no purple accent color survives in any served .html/.css/.js")
    hits = []
    for path in _served_source_files():
        text = _read(path)
        if PURPLE_RE.search(text):
            rel = os.path.relpath(path, REPO_ROOT)
            matches = sorted(set(m.group(0).lower() for m in PURPLE_RE.finditer(text)))
            hits.append(f"{rel}: {matches}")
    check("zero files contain a purple hex value", not hits, "; ".join(hits))


SHARE_PAGES = ["index.html", "pricing.html", "login.html"]
REQUIRED_META = [
    ('property', 'og:type'),
    ('property', 'og:site_name'),
    ('property', 'og:title'),
    ('property', 'og:description'),
    ('property', 'og:image'),
    ('name', 'twitter:card'),
    ('name', 'twitter:title'),
    ('name', 'twitter:description'),
    ('name', 'twitter:image'),
]


def test_share_pages_have_og_and_twitter_tags():
    print("\n# index/pricing/login each carry a full OG + Twitter share-preview block")
    for page in SHARE_PAGES:
        text = _read(os.path.join(REPO_ROOT, page))
        for attr, value in REQUIRED_META:
            pattern = re.compile(
                rf'<meta\s+{attr}="{re.escape(value)}"\s+content="[^"]+"', re.IGNORECASE
            )
            check(f"{page} has <meta {attr}=\"{value}\">", bool(pattern.search(text)))
        check(
            f"{page} og:image/twitter:image use an absolute https URL",
            "https://" in text and "/assets/og-image.png" in text,
        )


def test_og_image_asset_exists_and_is_small():
    print("\n# assets/og-image.png exists and stays under the 300 KB budget")
    path = os.path.join(REPO_ROOT, "assets", "og-image.png")
    exists = os.path.isfile(path)
    check("assets/og-image.png exists", exists)
    if exists:
        size_kb = os.path.getsize(path) / 1024
        check(f"assets/og-image.png is under 300 KB (actual: {size_kb:.1f} KB)", size_kb < 300)


def test_robots_txt_is_hidden_by_default():
    print("\n# robots.txt exists at the repo root and blocks all crawling (hidden mode, the default until go_public.py --apply runs)")
    path = os.path.join(REPO_ROOT, "robots.txt")
    exists = os.path.isfile(path)
    check("robots.txt exists", exists)
    if exists:
        text = _read(path)
        check("robots.txt has 'User-agent: *'", "User-agent: *" in text)
        check("robots.txt has 'Disallow: /' (block all)", re.search(r'(?m)^Disallow:\s*/\s*$', text) is not None)
        check("robots.txt does not list any Sitemap yet", "Sitemap:" not in text)


def test_admin_and_contractor_pages_still_noindex():
    print("\n# every admin-*.html / contractor-*.html still opts out of indexing")
    names = [n for n in os.listdir(REPO_ROOT) if re.match(r'^(admin|contractor)-.*\.html$', n)]
    check("found at least one admin/contractor page to check", len(names) > 0, str(names))
    missing = []
    for name in names:
        text = _read(os.path.join(REPO_ROOT, name))
        if not re.search(r'<meta\s+name="robots"\s+content="noindex,\s*nofollow"\s*/?>', text, re.IGNORECASE):
            missing.append(name)
    check("no admin/contractor page is missing its noindex meta tag", not missing, str(missing))
    check("robots.txt does not name any admin/contractor page", not any(
        n in _read(os.path.join(REPO_ROOT, "robots.txt")) for n in names
    ))


def test_pricing_has_no_dead_anchor():
    print("\n# pricing.html's dead href=\"#\" international-pricing anchor is gone")
    text = _read(os.path.join(REPO_ROOT, "pricing.html"))
    check('pricing.html has no href="#" anchor', 'href="#"' not in text)
    check("pricing.html no longer promises international pricing", "international pricing" not in text.lower())
    check("pricing.html keeps the footer note text", "No commitment" in text)


def test_i18n_pricing_keys_have_no_leftover_references():
    print("\n# i18n.js has no leftover reference to the removed footerNote* keys, EN/HI match")
    i18n_text = _read(os.path.join(REPO_ROOT, "i18n.js"))
    pricing_text = _read(os.path.join(REPO_ROOT, "pricing.html"))
    for stale_key in ["footerNotePrefix", "footerNoteLink", "footerNoteSuffix"]:
        check(f"i18n.js no longer defines {stale_key}", stale_key not in i18n_text)
        check(f"pricing.html no longer references pricing.{stale_key}", stale_key not in pricing_text)
    check("i18n.js defines the replacement footerNote key", "footerNote:" in i18n_text)
    check('pricing.html references data-i18n="pricing.footerNote"', 'data-i18n="pricing.footerNote"' in pricing_text)

    # EN/HI key sets match for the pricing namespace specifically.
    match = re.search(r"pricing:\s*\{.*?\n\s*\}\s*\n\s*\};", i18n_text, re.DOTALL)
    check("found the pricing i18n block to diff EN/HI keys", match is not None)
    if match:
        block = match.group(0)
        en_match = re.search(r"en:\s*\{(.*?)\n\s*\},\s*\n\s*hi:", block, re.DOTALL)
        hi_match = re.search(r"hi:\s*\{(.*?)\n\s*\}\s*\n\s*\}", block, re.DOTALL)
        check("found both en and hi sub-blocks under pricing", en_match is not None and hi_match is not None)
        if en_match and hi_match:
            key_re = re.compile(r"^\s*(\w+):", re.MULTILINE)
            en_keys = set(key_re.findall(en_match.group(1)))
            hi_keys = set(key_re.findall(hi_match.group(1)))
            check(
                "pricing.en and pricing.hi define the same key set",
                en_keys == hi_keys,
                f"en-only: {sorted(en_keys - hi_keys)}, hi-only: {sorted(hi_keys - en_keys)}",
            )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_no_purple_left_in_served_files()
    test_share_pages_have_og_and_twitter_tags()
    test_og_image_asset_exists_and_is_small()
    test_robots_txt_is_hidden_by_default()
    test_admin_and_contractor_pages_still_noindex()
    test_pricing_has_no_dead_anchor()
    test_i18n_pricing_keys_have_no_leftover_references()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
