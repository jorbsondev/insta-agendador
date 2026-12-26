"""Cria o .env a partir do .env.example, com chaves aleatórias. Nunca sobrescreve um .env existente."""

import secrets
import sys

from cryptography.fernet import Fernet

from app.config import BASE_DIR


def main() -> int:
    target = BASE_DIR / ".env"
    if target.exists():
        print(".env já existe; nada foi alterado.")
        return 1
    password = secrets.token_hex(16)
    content = (BASE_DIR / ".env.example").read_text(encoding="utf-8")
    for old, new in {
        "APP_SECRET_KEY=": f"APP_SECRET_KEY={secrets.token_urlsafe(48)}",
        "TOKEN_ENCRYPTION_KEY=": f"TOKEN_ENCRYPTION_KEY={Fernet.generate_key().decode()}",
        "POSTGRES_PASSWORD=": f"POSTGRES_PASSWORD={password}",
    }.items():
        content = content.replace(f"\n{old}\n", f"\n{new}\n")
    target.write_text(content.replace("troque-esta-senha", password), encoding="utf-8")
    print("Criado .env com chaves novas. Guarde uma cópia da TOKEN_ENCRYPTION_KEY em local seguro.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
