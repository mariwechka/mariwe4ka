"""Create a private Ubuntu Compose environment without putting passwords in argv."""
import base64
from getpass import getpass
import hashlib
import os
from pathlib import Path
import secrets


def main() -> None:
    target = Path(__file__).resolve().parents[1] / ".env"
    if target.exists() or target.is_symlink():
        raise SystemExit(".env already exists")
    password = getpass("Panel password (16 or more characters): ")
    if len(password) < 16 or password != getpass("Repeat panel password: "):
        raise SystemExit("Password is too short or the entries differ")

    # Same scrypt format as backend.auth, using only the VPS system Python.
    salt = secrets.token_bytes(16)
    password_hash = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    encoded_salt = base64.b64encode(salt).decode()
    encoded_hash = base64.b64encode(password_hash).decode()
    db_password = secrets.token_hex(32)
    values = {
        "POSTGRES_PASSWORD": db_password,
        "DATABASE_URL": f"postgresql+asyncpg://ats:{db_password}@postgres:5432/ats",
        "ADMIN_PASSWORD_HASH": f"scrypt:{encoded_salt}:{encoded_hash}",
        "JWT_SECRET": secrets.token_hex(32),
    }
    template = target.with_name(".env.example").read_text(encoding="utf-8")
    lines = []
    for line in template.splitlines():
        key = line.partition("=")[0]
        lines.append(f"{key}={values[key]}" if key in values else line)
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as env:
        env.write("\n".join(lines) + "\n")
    print("Created .env with mode 0600. Set DOMAIN and ACME_EMAIL before deploying.")


if __name__ == "__main__":
    main()
