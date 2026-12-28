"""Regression test for server.py's safe_fetch_url (SSRF guard on every server-side fetch of a
client-influenced URL -- today, /solve's diagram_url and option_*_diagram_url).

Run with: python test_safe_fetch_url.py
Plain pass/fail harness like test_cost_fixes.py. Fully offline: DNS resolution goes through a
fake (socket.getaddrinfo is monkeypatched for the duration of this file -- real DNS/network is
never used), and the one test that needs an actual HTTP response swaps server.async_client for an
httpx.MockTransport, same pattern test_chat_shares.py uses for Supabase.

Covers:
1. Literal unsafe addresses are rejected by _is_unsafe_ip itself: the cloud metadata address
   (169.254.169.254, a link-local address), IPv4 loopback (localhost/127.0.0.1), private ranges
   (10.x, 172.16.x, 192.168.x), and an IPv6 loopback (::1) -- also its IPv4-mapped form.
2. A host that resolves (via DNS) to a private address is rejected even though the hostname
   itself is on the allowlist -- not just a string match on the URL.
3. A redirect to a private address is rejected -- each hop is re-validated, not just the first.
4. A valid storage URL (allowlisted host, resolves to a public address, real image response)
   passes and returns the real bytes and content-type.
5. Non-https scheme, embedded userinfo, and a host simply not on the allowlist are all rejected.
"""
import asyncio
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import conftest  # noqa: F401  -- sets dummy provider-key env vars before server.py's module load
import httpx
import server
from fastapi import HTTPException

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


def expect_rejected(label, coro_factory, detail_substring=None):
    try:
        asyncio.run(coro_factory())
        check(label, False, "did not raise")
    except HTTPException as e:
        ok = e.status_code == 400 and (detail_substring is None or detail_substring in e.detail)
        check(label, ok, f"status={e.status_code} detail={e.detail!r}")


def test_is_unsafe_ip_literals():
    print("\n# _is_unsafe_ip: literal addresses")
    unsafe = [
        "169.254.169.254",  # cloud metadata, link-local range
        "169.254.0.1",
        "127.0.0.1",        # IPv4 loopback
        "10.0.0.5",          # RFC 1918 private
        "172.16.0.1",
        "192.168.1.1",
        "::1",               # IPv6 loopback
        "fc00::1",           # IPv6 unique-local
        "fe80::1",           # IPv6 link-local
        "::ffff:127.0.0.1",  # IPv4-mapped IPv6 loopback
        "::ffff:169.254.169.254",  # IPv4-mapped IPv6 metadata address
        "224.0.0.1",         # multicast
        "0.0.0.0",
    ]
    for ip in unsafe:
        check(f"_is_unsafe_ip({ip!r}) is True", server._is_unsafe_ip(ip) is True)
    for ip in ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"]:
        check(f"_is_unsafe_ip({ip!r}) is False (ordinary public address)", server._is_unsafe_ip(ip) is False)
    check("_is_unsafe_ip('not-an-ip') is True (unparseable -> unsafe)", server._is_unsafe_ip("not-an-ip") is True)


def test_rejects_disallowed_host_and_scheme():
    print("\n# safe_fetch_url: scheme/host/userinfo checks, no DNS or network involved")
    expect_rejected("http (non-https) scheme is rejected",
                     lambda: server.safe_fetch_url("http://example.com/x.png"), "https")
    expect_rejected("a host not on the allowlist is rejected",
                     lambda: server.safe_fetch_url("https://evil.example.com/x.png"), "not allowed")
    expect_rejected("embedded userinfo is rejected",
                     lambda: server.safe_fetch_url("https://user:pass@evil.example.com/x.png"), "credentials")
    # These hostnames are literal unsafe addresses AND not on the allowlist -- rejected at the
    # host-allowlist check, before DNS resolution is ever attempted (confirms the allowlist check
    # runs first, which is the stronger of the two guards for anything not already allowlisted).
    for url, label in [
        ("https://169.254.169.254/latest/meta-data/", "metadata IP as a literal host"),
        ("https://localhost/x.png", "localhost as a literal host"),
        ("https://127.0.0.1/x.png", "127.0.0.1 as a literal host"),
        ("https://10.0.0.5/x.png", "a private-range IP as a literal host"),
        ("https://[::1]/x.png", "IPv6 loopback as a literal host"),
    ]:
        expect_rejected(f"{label} is rejected", lambda url=url: server.safe_fetch_url(url), "not allowed")


def test_allowlisted_host_resolving_to_private_ip_is_rejected():
    print("\n# safe_fetch_url: an allowlisted hostname that resolves to a private address")
    saved_url = server.SUPABASE_URL
    saved_getaddrinfo = socket.getaddrinfo
    server.SUPABASE_URL = "https://fake-storage.supabase.co"

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "fake-storage.supabase.co":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
        raise socket.gaierror("no such host in this fake")

    socket.getaddrinfo = fake_getaddrinfo
    try:
        expect_rejected(
            "allowlisted host resolving to a private IP is rejected",
            lambda: server.safe_fetch_url("https://fake-storage.supabase.co/diagrams/x.png"),
            "disallowed address",
        )
    finally:
        socket.getaddrinfo = saved_getaddrinfo
        server.SUPABASE_URL = saved_url


def test_redirect_to_private_ip_is_rejected():
    print("\n# safe_fetch_url: a redirect hop landing on a private address")
    saved_url = server.SUPABASE_URL
    saved_client = server.async_client
    saved_getaddrinfo = socket.getaddrinfo
    server.SUPABASE_URL = "https://fake-storage.supabase.co"

    def fake_getaddrinfo(host, port, *args, **kwargs):
        # The redirect target shares the SAME allowlisted hostname (a redirect to a different,
        # non-allowlisted host would already be caught by the host-allowlist check alone -- this
        # proves the IP check also re-runs on every hop, not just the first).
        if host == "fake-storage.supabase.co":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]
        raise socket.gaierror("no such host in this fake")

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://fake-storage.supabase.co/internal"})

    socket.getaddrinfo = fake_getaddrinfo
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        expect_rejected(
            "a redirect to a private address is rejected, not silently followed",
            lambda: server.safe_fetch_url("https://fake-storage.supabase.co/diagrams/x.png"),
            "disallowed address",
        )
    finally:
        socket.getaddrinfo = saved_getaddrinfo
        server.async_client = saved_client
        server.SUPABASE_URL = saved_url


def test_valid_storage_url_passes():
    print("\n# safe_fetch_url: a genuine storage URL with a real image response passes through")
    saved_url = server.SUPABASE_URL
    saved_client = server.async_client
    saved_getaddrinfo = socket.getaddrinfo
    server.SUPABASE_URL = "https://fake-storage.supabase.co"
    png_bytes = b"\x89PNG\r\n\x1a\nnot a real png but that's fine here"

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host == "fake-storage.supabase.co":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        raise socket.gaierror("no such host in this fake")

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "image/png"}, content=png_bytes)

    socket.getaddrinfo = fake_getaddrinfo
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        content, mime = asyncio.run(server.safe_fetch_url("https://fake-storage.supabase.co/diagrams/x.png"))
        check("a valid storage URL's bytes come back unchanged", content == png_bytes, repr(content[:20]))
        check("content-type is read from the real response header", mime == "image/png", mime)
    finally:
        socket.getaddrinfo = saved_getaddrinfo
        server.async_client = saved_client
        server.SUPABASE_URL = saved_url


def test_non_image_response_rejected_when_image_expected():
    print("\n# safe_fetch_url: a non-image response is rejected when an image was expected")
    saved_url = server.SUPABASE_URL
    saved_client = server.async_client
    saved_getaddrinfo = socket.getaddrinfo
    server.SUPABASE_URL = "https://fake-storage.supabase.co"

    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>not an image</html>")

    socket.getaddrinfo = fake_getaddrinfo
    server.async_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        expect_rejected(
            "a text/html response is rejected when expect_image=True",
            lambda: server.safe_fetch_url("https://fake-storage.supabase.co/diagrams/x.png"),
            "image",
        )
    finally:
        socket.getaddrinfo = saved_getaddrinfo
        server.async_client = saved_client
        server.SUPABASE_URL = saved_url


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    test_is_unsafe_ip_literals()
    test_rejects_disallowed_host_and_scheme()
    test_allowlisted_host_resolving_to_private_ip_is_rejected()
    test_redirect_to_private_ip_is_rejected()
    test_valid_storage_url_passes()
    test_non_image_response_rejected_when_image_expected()
    print(f"\nTOTAL: {len(_passed)} passed, {len(_failed)} failed")
    sys.exit(1 if _failed else 0)
