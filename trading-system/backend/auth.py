"""Password hashing (scrypt, stdlib) and JWT sessions.

Generate the admin hash:  python -m backend.auth 'your-password'
and put it in ADMIN_PASSWORD_HASH. Without a hash, login is disabled (secure default).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sys
import time

import jwt

N, R, P = 2**14, 8, 1


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=N, r=R, p=P)
    return f"scrypt:{base64.b64encode(salt).decode()}:{base64.b64encode(dk).decode()}"  # no "$": .env files expand it


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt:"):
        hashlib.scrypt(b"x", salt=b"0" * 16, n=N, r=R, p=P)   # constant-ish time on missing hash
        return False
    _, salt, dk = stored.split(":")
    got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=N, r=R, p=P)
    return hmac.compare_digest(got, base64.b64decode(dk))


def issue_token(user: str, secret: str, ttl_min: int) -> str:
    now = int(time.time())
    return jwt.encode({"sub": user, "iat": now, "exp": now + ttl_min * 60}, secret, algorithm="HS256")


def read_token(token: str, secret: str) -> str | None:
    try:
        return jwt.decode(token, secret, algorithms=["HS256"])["sub"]
    except jwt.PyJWTError:
        return None


if __name__ == "__main__":
    print(hash_password(sys.argv[1] if len(sys.argv) > 1 else input("password: ")))
