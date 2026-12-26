"""PostgreSQL 16 embarcado para desenvolvimento sem Docker (pacote pgserver).

Uso: python -m scripts.dev_postgres start|stop
"""

import subprocess
import sys
from pathlib import Path

import pgserver

from app.config import BASE_DIR

DATA = BASE_DIR / ".devdata" / "postgres"
PORT = 54329
# Console próprio e oculto: Ctrl+C ou fechar o terminal não derruba o banco no meio do uso.
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
URL = f"postgresql+psycopg://postgres@127.0.0.1:{PORT}/reels"


def binary(name: str) -> str:
    folder = Path(pgserver.__file__).parent / "pginstall" / "bin"
    return str(next(p for p in (folder / f"{name}.exe", folder / name) if p.exists()))


def start(data: Path = DATA, port: int = PORT, database: str = "reels", options: str = "") -> None:
    if not (data / "PG_VERSION").exists():
        data.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([binary("initdb"), "-D", str(data), "-U", "postgres", "-A", "trust", "-E", "UTF8",
                        "--no-locale"], check=True, stdout=subprocess.DEVNULL)
    if subprocess.run([binary("pg_ctl"), "-D", str(data), "status"], stdout=subprocess.DEVNULL).returncode:
        subprocess.run([binary("pg_ctl"), "-D", str(data), "-w", "-l", str(data / "server.log"),
                        "-o", f"-p {port} -h 127.0.0.1 {options}", "start"],
                       check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=HIDDEN)
    exists = subprocess.run([binary("psql"), "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", "-tAc",
                             f"SELECT 1 FROM pg_database WHERE datname='{database}'"],
                            check=True, capture_output=True, text=True).stdout.strip()
    if not exists:
        subprocess.run([binary("createdb"), "-h", "127.0.0.1", "-p", str(port), "-U", "postgres", database],
                       check=True)


def stop(data: Path = DATA) -> None:
    subprocess.run([binary("pg_ctl"), "-D", str(data), "-m", "fast", "stop"], stdout=subprocess.DEVNULL,
                   creationflags=HIDDEN)


if __name__ == "__main__":
    if sys.argv[1:] == ["start"]:
        start()
        print(f"PostgreSQL no ar. DATABASE_URL={URL}")
    elif sys.argv[1:] == ["stop"]:
        stop()
        print("PostgreSQL parado.")
    elif sys.argv[1:] == ["stop-on-eof"]:  # usado por scripts.local
        sys.stdin.read()
        stop()
    else:
        sys.exit(__doc__)
