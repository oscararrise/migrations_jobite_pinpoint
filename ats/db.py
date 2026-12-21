"""Local Postgres inspection with an optional OpenSSH tunnel."""
import argparse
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["tunnel", "check"])
    action = parser.parse_args().action
    if action == "tunnel":
        cfg = settings("SSH_HOST", "SSH_PORT", "SSH_USER", "SSH_DB_HOST", "SSH_DB_PORT", "DB_PORT")
        ssh = dict(host=cfg["SSH_HOST"], port=cfg["SSH_PORT"], user=cfg["SSH_USER"],
                   key=cfg.get("SSH_KEY_PATH"), target_host=cfg["SSH_DB_HOST"],
                   target_port=cfg["SSH_DB_PORT"])
        args = tunnel(ssh, cfg["DB_PORT"])
        print("Abriendo túnel SSH. Deja esta terminal abierta. Ctrl+C para salir.", flush=True)
        return subprocess.run(args).returncode
    cfg = settings("DB_PORT", "DB_NAME", "DB_USER", "DB_SCHEMA", "DB_PASSWORD")
    db = dict(local_port=cfg["DB_PORT"], database=cfg["DB_NAME"],
              user=cfg["DB_USER"], schema=cfg["DB_SCHEMA"])
    import psycopg

    try:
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
