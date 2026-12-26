"""Cria o usuário do painel ou troca a senha. A senha é pedida no terminal e não aparece na tela.

Uso: python -m scripts.create_admin [usuario]
"""

import getpass
import sys

from sqlalchemy import select

from app.database.connection import get_session_factory
from app.database.models import User
from app.utils.security import hash_password


def main() -> int:
    username = (sys.argv[1] if len(sys.argv) > 1 else input("Usuário: ")).strip()
    # Permite uso não interativo: echo senha | python -m scripts.create_admin admin
    interactive = sys.stdin.isatty()
    password = getpass.getpass("Senha (mínimo 10 caracteres): ") if interactive else sys.stdin.readline().rstrip("\r\n")
    if interactive and password != getpass.getpass("Repita a senha: "):
        print("As senhas não são iguais.")
        return 1
    if not username or len(username) > 50 or not 10 <= len(password) <= 200:
        print("Informe um usuário e uma senha com pelo menos 10 caracteres.")
        return 1
    with get_session_factory().begin() as db:
        user = db.scalar(select(User).with_for_update())
        if user:
            user.username, user.password_hash = username, hash_password(password)
            user.session_version += 1
        else:
            db.add(User(username=username, password_hash=hash_password(password)))
    print("Senha trocada; as sessões abertas foram encerradas." if user else "Usuário criado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
