"""Generate a feed signing key without ever displaying the private half.

Usage (the private key goes straight into GitHub; it's never printed or saved).
`set -o pipefail` stops gh from storing an empty secret if this script fails:

    set -o pipefail; .venv/bin/python scripts/keygen.py k2 | gh secret set KIDSPORT_SIGNING_KEY --env production

The public key is written to keys/<key-id>.pub (commit it) and must be added
to the apps' pinned key list.
"""
import base64
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__file__)))
from kidsport.paths import KEYS_DIR  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].isalnum():
        print("usage: keygen.py <key-id>   (e.g. k1)", file=sys.stderr)
        return 2
    if sys.stdout.isatty():
        print("Refusing to print a private key to the terminal. Pipe it into `gh secret set`.", file=sys.stderr)
        return 2
    key_id = sys.argv[1]
    public_path = KEYS_DIR / f"{key_id}.pub"
    if public_path.exists():
        print(f"{public_path} already exists; pick a new key id", file=sys.stderr)
        return 2

    key = Ed25519PrivateKey.generate()
    seed = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    KEYS_DIR.mkdir(exist_ok=True)
    public_path.write_text(base64.b64encode(public).decode() + "\n")
    sys.stdout.write(base64.b64encode(seed).decode())
    sys.stdout.flush()
    print(f"Public key written to {public_path}. Also set KIDSPORT_KEY_ID={key_id} in the production environment.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
