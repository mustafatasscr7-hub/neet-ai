"""One switch to flip the public site from hidden (blocked from search engines) to indexable.

HIDDEN mode (the default -- see robots.txt, every *.html's own noindex meta, and vercel.json's
X-Robots-Tag header) keeps every page, on every host (production, dev.neet-ai.com, and the
*.vercel.app aliases), out of search results while the site isn't launch-ready yet:
  - robots.txt: "User-agent: *" / "Disallow: /", no Sitemap line.
  - Every public and admin/contractor *.html has <meta name="robots" content="noindex, nofollow"/>.
  - vercel.json sends an X-Robots-Tag: noindex, nofollow response header on every path.

PUBLIC mode (what --apply switches to) makes the real marketing/app pages indexable:
  - robots.txt allows everything except /admin-*/contractor-* paths, and adds a Sitemap line.
  - The noindex meta is removed from every PUBLIC page (canonical/og:url tags stay -- those are
    good to keep either way).
  - vercel.json's X-Robots-Tag is removed from every header block except the dedicated
    admin/contractor one.
Admin and contractor pages (every admin-*.html/contractor-*.html) are NEVER touched by --apply:
they keep their noindex meta, their own always-on X-Robots-Tag block in vercel.json, and robots.txt
keeps disallowing them by prefix -- on purpose, forever, launch or no launch.

Usage:
    python tools/go_public.py --check            # report hidden/public/mixed, exit non-zero if mixed
    python tools/go_public.py --apply            # flip hidden -> public (refuses on the staging branch)
    python tools/go_public.py --check --root DIR # point at a copy instead of the real repo (tests)

Staging safeguard: vercel.json has no way to make a header conditional on which host served the
request, so there's no file-level way to guarantee dev.neet-ai.com/neet-ai-staging.vercel.app stay
noindex forever if --apply were ever run against the staging branch's own checkout by mistake.
--apply refuses to run at all when the repo it's pointed at has the git branch "staging" checked
out, as the one automated guard this repo can actually enforce; staging's own backend-level
noindex (server.py's APP_ENV=="staging" X-Robots-Tag middleware) is the other half of that
guarantee, and is unaffected by anything in this file either way. The real, permanent fix is
operational: never run --apply from the staging branch/deploy.
"""
import argparse
import json
import os
import re
import subprocess
import sys

SITE = "https://www.neet-ai.com"
ADMIN_CONTRACTOR_PREFIXES = ("admin-", "contractor-")
ADMIN_SOURCE = "/(admin-[a-z0-9-]+|contractor-[a-z0-9-]+)\\.html"

ROBOTS_HIDDEN = "User-agent: *\nDisallow: /\n"
ROBOTS_PUBLIC = (
    "User-agent: *\n"
    "Allow: /\n"
    "Disallow: /admin-\n"
    "Disallow: /contractor-\n"
    "\n"
    f"Sitemap: {SITE}/sitemap.xml\n"
)

NOINDEX_LINE_RE = re.compile(
    r'[ \t]*<meta name="robots" content="noindex, nofollow"/>[ \t]*\r?\n'
)


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_admin_or_contractor(fname):
    return fname.startswith(ADMIN_CONTRACTOR_PREFIXES)


def list_html_files(root):
    return sorted(f for f in os.listdir(root) if f.endswith(".html"))


def read_raw(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write_raw(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def page_has_noindex(root, fname):
    return bool(NOINDEX_LINE_RE.search(read_raw(os.path.join(root, fname))))


def remove_noindex(root, fname):
    path = os.path.join(root, fname)
    text = read_raw(path)
    new_text, n = NOINDEX_LINE_RE.subn("", text)
    if n != 1:
        raise SystemExit(f"expected exactly one noindex meta line in {fname}, found {n}")
    write_raw(path, new_text)


def vercel_toggle_blocks_have_robots_tag(data):
    """Returns (any_present, all_present) across every header block except the dedicated
    admin/contractor one -- used by --check to tell "fully hidden" from "fully public" from
    "mixed" (some toggle blocks still have it, others don't)."""
    present = [
        any(h.get("key") == "X-Robots-Tag" for h in block["headers"])
        for block in data["headers"]
        if block["source"] != ADMIN_SOURCE
    ]
    return any(present), all(present)


def admin_block_has_robots_tag(data):
    for block in data["headers"]:
        if block["source"] == ADMIN_SOURCE:
            return any(h.get("key") == "X-Robots-Tag" for h in block["headers"])
    return False


def strip_toggle_robots_tag(data):
    for block in data["headers"]:
        if block["source"] == ADMIN_SOURCE:
            continue
        block["headers"] = [h for h in block["headers"] if h.get("key") != "X-Robots-Tag"]


def current_branch(root):
    """None when root has no .git (a bare temp copy, e.g. under test) or git isn't available --
    the staging-branch safeguard below is simply skipped in that case, not treated as a failure."""
    if not os.path.isdir(os.path.join(root, ".git")) and not os.path.isfile(os.path.join(root, ".git")):
        return None
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=root, capture_output=True, text=True, check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip()


def inspect(root):
    """Builds a full report dict: per-file noindex state, robots.txt content, vercel.json state,
    and whether every admin/contractor invariant holds regardless of mode."""
    html_files = list_html_files(root)
    public_files = [f for f in html_files if not is_admin_or_contractor(f)]
    admin_files = [f for f in html_files if is_admin_or_contractor(f)]

    robots_path = os.path.join(root, "robots.txt")
    # Normalized to LF for comparison against ROBOTS_HIDDEN/ROBOTS_PUBLIC (also LF) -- this repo's
    # own checkouts aren't all the same here (core.autocrlf can give CRLF on one checkout and LF
    # on another for the exact same committed content), and that's not a real mode difference.
    robots_text = read_raw(robots_path).replace("\r\n", "\n") if os.path.isfile(robots_path) else ""

    vercel_path = os.path.join(root, "vercel.json")
    with open(vercel_path, encoding="utf-8") as f:
        vercel_data = json.load(f)

    admin_noindex = {f: page_has_noindex(root, f) for f in admin_files}
    public_noindex = {f: page_has_noindex(root, f) for f in public_files}
    any_toggle, all_toggle = vercel_toggle_blocks_have_robots_tag(vercel_data)

    return {
        "public_files": public_files,
        "admin_files": admin_files,
        "robots_text": robots_text,
        "admin_noindex": admin_noindex,
        "public_noindex": public_noindex,
        "vercel_any_toggle_robots_tag": any_toggle,
        "vercel_all_toggle_robots_tag": all_toggle,
        "vercel_admin_block_robots_tag": admin_block_has_robots_tag(vercel_data),
    }


def classify_mode(report):
    """Returns (mode, problems) where mode is "hidden", "public" or "mixed", and problems is a
    list of human-readable strings (non-empty only for "mixed", or for an admin-invariant break
    that holds regardless of mode)."""
    problems = []

    missing_admin_noindex = [f for f, ok in report["admin_noindex"].items() if not ok]
    if missing_admin_noindex:
        problems.append(f"admin/contractor pages missing noindex meta (must NEVER happen): {missing_admin_noindex}")
    if not report["vercel_admin_block_robots_tag"]:
        problems.append("vercel.json's dedicated admin/contractor header block is missing its X-Robots-Tag (must NEVER happen)")

    robots_hidden = report["robots_text"] == ROBOTS_HIDDEN
    robots_public = report["robots_text"] == ROBOTS_PUBLIC
    public_noindex_count = sum(report["public_noindex"].values())
    public_total = len(report["public_noindex"])

    all_public_noindex = public_noindex_count == public_total
    no_public_noindex = public_noindex_count == 0

    hidden_consistent = robots_hidden and all_public_noindex and report["vercel_all_toggle_robots_tag"]
    public_consistent = robots_public and no_public_noindex and not report["vercel_any_toggle_robots_tag"]

    if hidden_consistent and not problems:
        return "hidden", problems
    if public_consistent and not problems:
        return "public", problems

    if not robots_hidden and not robots_public:
        problems.append("robots.txt matches neither the hidden nor the public template")
    if not all_public_noindex and not no_public_noindex:
        missing = [f for f, ok in report["public_noindex"].items() if not ok]
        problems.append(f"some public pages have noindex removed and some don't: missing on {missing}")
    if report["vercel_any_toggle_robots_tag"] and not report["vercel_all_toggle_robots_tag"]:
        problems.append("vercel.json's X-Robots-Tag is present on some toggle-able blocks and not others")
    return "mixed", problems


def cmd_check(root):
    report = inspect(root)
    mode, problems = classify_mode(report)
    print(f"MODE: {mode.upper()}")
    print(f"  public pages: {len(report['public_files'])}, admin/contractor pages: {len(report['admin_files'])}")
    if problems:
        print("PROBLEMS:")
        for p in problems:
            print(f"  - {p}")
    return 0 if mode in ("hidden", "public") and not problems else 2


def cmd_apply(root):
    branch = current_branch(root)
    if branch == "staging":
        print(
            "Refusing: this checkout has the 'staging' branch checked out. The staging site must "
            "stay noindex forever -- see this file's own module docstring for why vercel.json can't "
            "enforce that by host, and never run --apply here.",
            file=sys.stderr,
        )
        return 3

    report = inspect(root)
    mode, problems = classify_mode(report)
    if mode != "hidden" or problems:
        print(f"Refusing: repo is not cleanly in HIDDEN mode (detected: {mode}).", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 2

    write_raw(os.path.join(root, "robots.txt"), ROBOTS_PUBLIC)
    for fname in report["public_files"]:
        remove_noindex(root, fname)

    vercel_path = os.path.join(root, "vercel.json")
    with open(vercel_path, encoding="utf-8") as f:
        vercel_data = json.load(f)
    strip_toggle_robots_tag(vercel_data)
    # Re-serialize by hand (not json.dump's default multi-line style) to keep the file's existing
    # one-line-per-header-object formatting and avoid a noisy diff.
    write_raw(vercel_path, render_vercel_json(vercel_data))

    print("Flipped to PUBLIC mode.")
    print(f"  robots.txt now allows all except /admin-, /contractor-, and lists the sitemap.")
    print(f"  removed noindex from {len(report['public_files'])} public page(s).")
    print("  removed the toggle-able X-Robots-Tag from vercel.json (admin/contractor block kept).")
    return 0


def render_vercel_json(data):
    """Same formatting convention as the hand-written original: each header object on one line,
    each header-rule block on its own multi-line block. Avoids json.dump's default per-key-per-
    line style, which would rewrite the whole file on every run and bury the real diff."""
    def render_header(h):
        return "{ " + ", ".join(f'"{k}": {json.dumps(v)}' for k, v in h.items()) + " }"

    blocks_text = ",\n".join(
        "    {\n"
        f'      "source": {json.dumps(block["source"])},\n'
        "      \"headers\": [\n"
        + ",\n".join(f"        {render_header(h)}" for h in block["headers"])
        + "\n      ]\n    }"
        for block in data["headers"]
    )
    rewrites_text = ",\n".join(
        "    { " + ", ".join(f'"{k}": {json.dumps(v)}' for k, v in r.items()) + " }"
        for r in data["rewrites"]
    )
    text = (
        "{\n"
        '  "rewrites": [\n'
        f"{rewrites_text}\n"
        "  ],\n"
        '  "headers": [\n'
        f"{blocks_text}\n"
        "  ]\n"
        "}\n"
    )
    # vercel.json is checked in with CRLF line endings (Windows checkout) -- match that instead
    # of flipping the whole file to LF, which would otherwise make every single line of this
    # file show as changed the next time anyone diffs it.
    return text.replace("\n", "\r\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="report hidden/public/mixed, exit non-zero if mixed")
    group.add_argument("--apply", action="store_true", help="flip hidden mode to public mode")
    parser.add_argument("--root", default=None, help="repo root to operate on (default: this repo)")
    args = parser.parse_args()

    root = os.path.abspath(args.root) if args.root else repo_root()
    if args.check:
        return cmd_check(root)
    return cmd_apply(root)


if __name__ == "__main__":
    sys.exit(main())
