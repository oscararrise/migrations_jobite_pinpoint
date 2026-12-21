"""One private settings file. Do not export secrets to subprocesses."""
import os
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ["LOCALAPPDATA"]) if os.getenv("LOCALAPPDATA") else Path.home() / ".config"
ENV = BASE / "migrations_jobite_pinpoint" / ".env"


def init(path=ENV):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    template = (ROOT / ".env.example").read_bytes()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not path.is_file():
            raise
        return False
    with os.fdopen(fd, "wb") as stream:
        stream.write(template)
    return True


def settings(*keys, path=ENV):
    if not path.is_file():
        raise ValueError("Ejecuta python -m ats.config para crear el .env")
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    missing = [key for key in keys if not (values.get(key) or "").strip()]
    if missing:
        raise ValueError("Completa en .env: " + ", ".join(missing))
    return values


if __name__ == "__main__":
    print("Creado" if init() else "Ya existe, sin cambios", ENV)
