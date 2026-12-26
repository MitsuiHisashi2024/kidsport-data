"""Verify a signed feed against the committed public keys (keys/*.pub).

    python scripts/verify.py dist/v1/activities.signed.json

Run after signing in CI so a bad key or broken envelope never deploys.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from kidsport import signing  # noqa: E402
from kidsport.paths import KEYS_DIR  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: verify.py <signed-feed>", file=sys.stderr)
        return 2
    keys = {p.stem: signing.public_key_from_b64(p.read_text()) for p in KEYS_DIR.glob("*.pub")}
    if not keys:
        print("no public keys in keys/", file=sys.stderr)
        return 1
    try:
        payload = signing.verify(open(sys.argv[1], "rb").read(), keys)
    except ValueError as exc:
        print(f"verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"signature OK ({len(payload)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
