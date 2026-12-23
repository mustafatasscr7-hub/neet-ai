"""One stable (bearer token, device id, IP) identity per concurrent slot, namespaced by stage
label so no identity is ever reused across two stages (each stage's in-memory rate-limit buckets
in the server process persist for up to 60s after the bucket's own window closes -- reusing an
identity across back-to-back stages could spuriously carry a 429 into the next stage's results).

Every simulated student is a distinct "verified" account (fake_supabase's /auth/v1/user accepts
any non-empty bearer token) -- this is what lets rate_limit(by="account") key each one separately,
the same as real distinct students, rather than everyone falling onto shared per-IP/device guest
buckets.
"""
import hashlib
import uuid


def identity_for(stage_label: str, slot: int):
    seed = f"{stage_label}:{slot}".encode()
    h = hashlib.sha256(seed).hexdigest()
    token = f"loadtest-{h[:32]}"
    device_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"device:{seed!r}"))
    ip = f"10.{int(h[32:34], 16)}.{int(h[34:36], 16)}.{int(h[36:38], 16)}"
    return token, device_id, ip


def headers_for(stage_label: str, slot: int) -> dict:
    token, device_id, ip = identity_for(stage_label, slot)
    return {
        "Authorization": f"Bearer {token}",
        "X-Device-Id": device_id,
        "X-Real-IP": ip,
        "X-Forwarded-For": f"{ip}, 79.127.178.82",
    }
