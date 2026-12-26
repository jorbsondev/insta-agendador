"""Liga banco, painel e agendador em uma única janela e abre o navegador. Usado pelo iniciar.bat.

Uso: python -m scripts.local [--no-browser]
"""

import os
import subprocess
import sys
import time
import webbrowser

import httpx
from sqlalchemy import select

from app.config import BASE_DIR, get_settings
from app.database.connection import get_session_factory
from app.database.models import User
from scripts import dev_postgres

PORT = 8000
URL = f"http://localhost:{PORT}"
LOGS = BASE_DIR / ".devdata" / "logs"
SERVICES = {
    "painel": ["-m", "uvicorn", "app.main:app", "--port", str(PORT)],
    "agendador": ["-m", "app.scheduler.worker"],
}


def panel_status() -> int | None:
    """Código HTTP do painel, ou None se nada responde na porta."""
    try:
        return httpx.get(f"http://127.0.0.1:{PORT}/healthz", timeout=2, trust_env=False).status_code
    except httpx.TransportError:
        return None


def open_log(name: str):
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / f"{name}.log"
    if path.exists():
        os.replace(path, LOGS / f"{name}.anterior.log")
    return path.open("w", encoding="utf-8")


def main() -> int:
    browser = "--no-browser" not in sys.argv
    status = panel_status()
    if status == 200:
        print("O agendador já está ligado.")
        if browser:
            webbrowser.open(URL)
        return 0
    if status is not None:
        print(f"Outro programa está usando a porta {PORT}. Feche-o e tente de novo.")
        return 1

    embedded = get_settings().database_url.get_secret_value() == dev_postgres.URL
    processes: dict[str, subprocess.Popen] = {}
    watcher = None

    try:
        print("Ligando o banco de dados...")
        if embedded:
            dev_postgres.start()
            # Processo oculto que desliga o banco quando este terminar, mesmo se a janela for fechada.
            watcher = subprocess.Popen([sys.executable, "-m", "scripts.dev_postgres", "stop-on-eof"], cwd=BASE_DIR,
                                       stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=dev_postgres.HIDDEN)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BASE_DIR, check=True,
                       stdout=subprocess.DEVNULL)
        while True:
            with get_session_factory()() as db:
                if db.scalar(select(User.id).limit(1)):
                    break
            print("\nPrimeiro uso: crie a senha do usuário admin (ela não aparece ao digitar).")
            subprocess.run([sys.executable, "-m", "scripts.create_admin", "admin"], cwd=BASE_DIR)

        print("Ligando o painel e o agendador...")
        for name, args in SERVICES.items():
            with open_log(name) as log:
                processes[name] = subprocess.Popen([sys.executable, *args], cwd=BASE_DIR, stdin=subprocess.DEVNULL,
                                                   stdout=log, stderr=subprocess.STDOUT)
        ready = False
        deadline = time.monotonic() + 60
        while True:
            for name, process in processes.items():
                if process.poll() is not None:
                    print(f"O {name} parou sozinho. Detalhes em {LOGS / (name + '.log')}")
                    for other in processes.values():
                        other.terminate()
                    return 1
            if not ready:
                if panel_status() == 200:
                    ready = True
                    print(f"\nPronto: {URL}\n\nDeixe esta janela aberta (pode minimizar)."
                          "\nPara desligar tudo, feche esta janela.")
                    if browser:
                        webbrowser.open(URL)
                elif time.monotonic() > deadline:
                    print(f"O painel não respondeu. Detalhes em {LOGS / 'painel.log'}")
                    for process in processes.values():
                        process.terminate()
                    return 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nDesligando...")
        return 0
    except subprocess.CalledProcessError as error:
        print(f"Não foi possível preparar o banco de dados: {error}")
        return 1
    finally:
        for process in processes.values():
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()
        if watcher:
            watcher.stdin.close()
            watcher.wait()


if __name__ == "__main__":
    sys.exit(main())
