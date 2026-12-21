"""One private settings file. Do not export secrets to subprocesses."""
import argparse
import os
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(os.environ["LOCALAPPDATA"]) if os.getenv("LOCALAPPDATA") else Path.home() / ".config"
ENV = ROOT / ".env"
LEGACY = BASE / "migrations_jobite_pinpoint" / ".env"


def init(path=ENV, source=None):
    if path.is_file():
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    template = (source or ROOT / ".env.example").read_bytes()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not path.is_file():
            raise
        return False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(template)
        if path.read_bytes() != template:
            raise OSError("No se pudo verificar el .env local")
    except OSError:
        path.unlink(missing_ok=True)
        raise
    if source is not None:
        if source.read_bytes() != template:
            raise OSError("El archivo anterior cambió. Se conservaron ambos.")
        source.unlink()
    return True


def settings(*keys, path=ENV):
    if not path.is_file():
        raise ValueError("Ejecuta python -m ats.config para crear el .env")
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    missing = [key for key in keys if not (values.get(key) or "").strip()]
    if missing:
        raise ValueError("Completa en .env: " + ", ".join(missing))
    return values


def setup(path=ENV, legacy=LEGACY, move=False):
    if path.is_file():
        print("Ya existe, sin cambios", path)
        return
    source = None
    if legacy.is_file():
        if not move:
            raise SystemExit("Para trasladar tu .env anterior ejecuta python -m ats.config --move")
        source = legacy
    if init(path, source):
        print("Trasladado" if source else "Creado", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--move", action="store_true", help="Trasladar el .env anterior al proyecto")
    setup(move=parser.parse_args().move)
