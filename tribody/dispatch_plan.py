"""Local, content-addressed dispatch tickets. Task version CAS consumes a ticket."""
import hashlib
import json
import re
import secrets
import time

TTL = 300


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def issue(store, fingerprint):
    directory = store.data_dir / "plans"
    directory.mkdir(mode=0o700, exist_ok=True)
    record = [secrets.token_hex(24), int(time.time()) + TTL, fingerprint]
    token = digest(record)
    with (directory / token).open("x", encoding="ascii") as stream:
        json.dump(record, stream)
    return dict(plan_id=token, expires_at=record[1])


def validate(store, token, fingerprint=None):
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token):
        raise ValueError("invalid_plan")
    try:
        record = json.loads((store.data_dir / "plans" / token).read_text(encoding="ascii"))
        if not isinstance(record, list) or len(record) != 3 or digest(record) != token:
            raise ValueError
        _, expiry, bound = record
        if type(expiry) is not int:
            raise ValueError
    except (OSError, ValueError, RecursionError):
        raise ValueError("invalid_plan") from None
    if not expiry - TTL <= time.time() < expiry:
        raise ValueError("plan_expired")
    if fingerprint is not None and fingerprint != bound:
        raise ValueError("plan_mismatch")
