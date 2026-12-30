"""App variables are sealed with a public key. The API can lock them; only the worker can unlock them."""
import base64
import hashlib
import hmac
import os

from nacl.public import PrivateKey, PublicKey, SealedBox


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def new_keypair() -> tuple[str, str]:
    key = PrivateKey.generate()
    return _b64(bytes(key.public_key)), _b64(bytes(key))


def seal(value: str) -> str:
    key = PublicKey(base64.b64decode(os.environ["SLIPWAY_SEAL_PUBLIC_KEY"]))
    return _b64(SealedBox(key).encrypt(value.encode()))


def unseal(env: dict[str, str]) -> dict[str, str]:
    if not env:
        return {}
    box = SealedBox(PrivateKey(base64.b64decode(os.environ["SLIPWAY_SEAL_PRIVATE_KEY"])))
    return {name: box.decrypt(base64.b64decode(value)).decode() for name, value in env.items()}


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    return f"{salt.hex()}:{hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.partition(":")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def check_signature(body: bytes, header: str, secret: str) -> bool:
    """GitHub's X-Hub-Signature-256: an HMAC of the exact bytes that were sent."""
    if not secret:
        return False
    return hmac.compare_digest(sign(body, secret).encode(), header.encode())
