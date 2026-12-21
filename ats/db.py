"""Local Postgres inspection with an optional OpenSSH tunnel."""
import argparse
from contextlib import contextmanager, nullcontext
import socket
import time

from .config import settings
import re
import subprocess
from pathlib import Path


def port(value):
    number = int(value)
    if not 1 <= number <= 65535:
        raise ValueError("Puerto fuera de rango")
    return number


def token(value):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", value):
        raise ValueError("Revisa host y usuario SSH en .env")
    return value


def tunnel(ssh, local):
    target = token(ssh["target_host"])
    forward = f"127.0.0.1:{port(local)}:{target}:{port(ssh['target_port'])}"
    args = ["ssh", "-N", "-T", "-o", "ExitOnForwardFailure=yes",
            "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3", "-p", str(port(ssh["port"]))]
    if ssh["key"]:
        key = Path(ssh["key"]).expanduser()
        if not key.is_file():
            raise ValueError("Revisa la ruta de la llave SSH")
        args.extend(["-i", str(key)])
    return args + ["-L", forward, token(ssh["user"]) + "@" + token(ssh["host"])]


def check(db, password):
    import psycopg

    with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1",
                         port=port(db["local_port"]), dbname=db["database"],
                         user=db["user"], password=password, connect_timeout=7,
                         options="-c default_transaction_read_only=on -c statement_timeout=15000") as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW transaction_read_only")
            if cur.fetchone()[0] != "on":
                raise RuntimeError("Se requiere modo de lectura")
            cur.execute("""
                SELECT table_name, count(*) FROM information_schema.columns
                WHERE table_schema = %s GROUP BY table_name ORDER BY table_name
            """, (db["schema"],))
            return cur.fetchall()


def ssh_args(cfg):
    required = ("SSH_HOST", "SSH_PORT", "SSH_USER", "SSH_DB_HOST", "SSH_DB_PORT", "DB_PORT")
    missing = [k for k in required if not cfg.get(k)]
    if missing:
        raise ValueError("Completa en .env: " + ", ".join(missing))
    ssh = dict(host=cfg["SSH_HOST"], port=cfg["SSH_PORT"], user=cfg["SSH_USER"],
               key=cfg.get("SSH_KEY_PATH"), target_host=cfg["SSH_DB_HOST"],
               target_port=cfg["SSH_DB_PORT"])
    return tunnel(ssh, cfg["DB_PORT"])


@contextmanager
def connected(cfg):
    args = ssh_args(cfg)
    address = ("127.0.0.1", port(cfg["DB_PORT"]))
    with socket.socket() as test:
        try:
            test.bind(address)
        except OSError:
            raise ValueError("DB_PORT ocupado o no disponible. Cierra el túnel anterior "
                             "o cambia DB_PORT en .env.") from None
    print("Abriendo túnel SSH...", flush=True)
    proc = subprocess.Popen(args)
    try:
        deadline = time.monotonic() + 45
        while True:
            if proc.poll() is not None:
                raise ValueError("SSH terminó antes de conectar. Revisa el mensaje de SSH.")
            if time.monotonic() >= deadline:
                raise TimeoutError("Tiempo de espera agotado al abrir SSH.")
            try:
                with socket.create_connection(address, timeout=0.25):
                    break
            except OSError:
                time.sleep(0.15)
        yield
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["tunnel", "check"], default="check", nargs="?")
    parser.add_argument("--direct", action="store_true", help="Usar conexión local existente")
    args = parser.parse_args()
    if args.action == "tunnel":
        return subprocess.run(ssh_args(settings())).returncode
    cfg = settings("DB_PORT", "DB_NAME", "DB_USER", "DB_SCHEMA", "DB_PASSWORD")
    db = dict(local_port=cfg["DB_PORT"], database=cfg["DB_NAME"],
              user=cfg["DB_USER"], schema=cfg["DB_SCHEMA"])
    import psycopg

    try:
        use_ssh = cfg.get("SSH_HOST") and not args.direct
        with connected(cfg) if use_ssh else nullcontext():
            tables = check(db, cfg["DB_PASSWORD"])
    except psycopg.Error as error:
        print("Falló PostgreSQL.", error.sqlstate or type(error).__name__,
              "Revisa túnel, puerto, base de datos, usuario y permisos.")
        return 1
    print("PostgreSQL OK | Solo lectura | Tablas y vistas visibles:", len(tables))
    for name, count in tables:
        print(name, count, "columnas")
    if not tables:
        print("Verifica el esquema, la base y los permisos de lectura.")
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (ValueError, KeyError, OSError, TypeError) as error:
        raise SystemExit(str(error))
