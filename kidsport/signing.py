"""Signed feed envelope (Ed25519).

Envelope (what clients download):
    {
      "format": "kidsport-signed-feed",
      "version": 1,
      "keyId": "k1",
      "payload": "<base64 of the exact feed JSON bytes>",
      "signature": "<base64 Ed25519 signature>"
    }

The signature covers DOMAIN + payload bytes. The domain prefix ties the
signature to this purpose, so a key can't be tricked into signing something
that verifies as a feed. Clients must verify before decoding the payload.
"""
from __future__ import annotations

import base64
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DOMAIN = b"kidsport-feed-v1\n"
FORMAT = "kidsport-signed-feed"


def private_key_from_b64(value: str) -> Ed25519PrivateKey:
    raw = base64.b64decode(value.strip(), validate=True)
    if len(raw) != 32:
        raise ValueError("signing key must be a 32-byte Ed25519 seed (base64)")
    return Ed25519PrivateKey.from_private_bytes(raw)


def public_key_from_b64(value: str) -> Ed25519PublicKey:
    raw = base64.b64decode(value.strip(), validate=True)
    if len(raw) != 32:
        raise ValueError("public key must be 32 bytes (base64)")
    return Ed25519PublicKey.from_public_bytes(raw)


def sign(payload: bytes, key: Ed25519PrivateKey, key_id: str) -> bytes:
    envelope = {
        "format": FORMAT,
        "version": 1,
        "keyId": key_id,
        "payload": base64.b64encode(payload).decode(),
        "signature": base64.b64encode(key.sign(DOMAIN + payload)).decode(),
    }
    return (json.dumps(envelope, separators=(",", ":")) + "\n").encode()


def verify(envelope_bytes: bytes, public_keys: dict[str, Ed25519PublicKey]) -> bytes:
    """Returns the payload bytes, or raises ValueError."""
    envelope = json.loads(envelope_bytes)
    if envelope.get("format") != FORMAT or envelope.get("version") != 1:
        raise ValueError("not a KidSport signed feed")
    key = public_keys.get(envelope.get("keyId"))
    if key is None:
        raise ValueError(f"unknown keyId {envelope.get('keyId')!r}")
    payload = base64.b64decode(envelope["payload"], validate=True)
    try:
        key.verify(base64.b64decode(envelope["signature"], validate=True), DOMAIN + payload)
    except InvalidSignature as exc:
        raise ValueError("signature does not verify") from exc
    return payload
