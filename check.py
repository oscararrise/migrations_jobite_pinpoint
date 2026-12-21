"""One-command PostgreSQL check using the project's own virtual environment."""
import os
from pathlib import Path
import subprocess
import sys
import venv


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("Necesitas Python 3.11 o superior.")
    if sys.argv[1:] not in ([], ["audit"]):
        raise SystemExit("Uso: python check.py [audit]")
    root = Path(__file__).resolve().parent
    env = root / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        print("Creando .venv...", flush=True)
        venv.create(env, with_pip=True)

    def run(*args, **kwargs):
        return subprocess.run([str(python), *args], cwd=root, **kwargs).returncode

    if run("-c", "import dotenv, psycopg", stderr=subprocess.DEVNULL):
        print("Instalando dependencias en .venv...", flush=True)
        if run("-m", "pip", "install", "-r", "requirements.txt"):
            return 1
    return run("-m", "ats.config") or run("-m", "ats.db", *sys.argv[1:])


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
