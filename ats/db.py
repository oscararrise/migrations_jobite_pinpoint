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


def check(db, password, audit=False):
    import psycopg

    with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1",
                         port=port(db["local_port"]), dbname=db["database"],
                         user=db["user"], password=password, connect_timeout=7,
                         options="-c default_transaction_read_only=on -c statement_timeout=15000") as conn:
        if audit:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with conn.cursor() as cur:
            cur.execute("SHOW transaction_read_only")
            if cur.fetchone()[0] != "on":
                raise RuntimeError("Se requiere modo de lectura")
            if audit:
                from .audit import report
                cur.execute("SET LOCAL statement_timeout = '60s'")
                return report(cur, db["schema"])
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
    address = ("127.0.0.1", port(cfg["DB_PORT"]))
    with socket.socket() as test:
        try:
            test.bind(address)
        except OSError:
            test.bind(("127.0.0.1", 0))
            print(f"Puerto local {address[1]} no disponible. Usando un puerto temporal.")
        address = test.getsockname()
    args = ssh_args({**cfg, "DB_PORT": str(address[1])})
    print(f"Abriendo túnel SSH en 127.0.0.1:{address[1]}...", flush=True)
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
        yield address[1]
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def diagnosis(error):
    # libpq often supplies no SQLSTATE during login. Never echo connection details.
    msg = str(error).casefold()
    code = error.sqlstate
    if "pg_hba.conf" in msg:
        return "Acceso rechazado por pg_hba.conf. Verifica servidor, usuario y base."
    if code == "3D000" or ("database " in msg and "does not exist" in msg):
        return "La base no existe en este servidor. Revisa DB_NAME y SSH_HOST."
    if code == "28P01" or "password authentication failed" in msg or "contraseña" in msg:
        return "Autenticación rechazada. Verifica DB_USER y DB_PASSWORD para esta VM."
    if code == "28000" or ("role " in msg and "does not exist" in msg):
        return "Acceso rechazado. Verifica el rol DB_USER y su acceso al servidor."
    if code == "42501" or "permission denied" in msg:
        return "Permisos insuficientes para la base o el esquema."
    if "timeout" in msg or "timed out" in msg:
        return "Tiempo agotado. Comprueba el servicio y el destino del túnel."
    if "refused" in msg:
        return "Conexión rechazada. Verifica el puerto y si PostgreSQL está activo."
    if any(x in msg for x in ("closed", "reset", "eof", "lost connection")):
        return "Conexión interrumpida. Revisa el mensaje SSH, SSH_DB_HOST y SSH_DB_PORT."
    if "ssl" in msg or "certificate" in msg:
        return "Error TLS. Revisa la configuración de certificados del servidor."
    return "No se pudo determinar la causa. Confirma la VM y el servicio PostgreSQL."


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["tunnel", "check", "audit"], default="check", nargs="?")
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
        connection = connected(cfg) if use_ssh else nullcontext(cfg["DB_PORT"])
        with connection as local_port:
            db["local_port"] = local_port
            if args.action == "audit":
                check(db, cfg["DB_PASSWORD"], audit=True)
                return 0
            tables = check(db, cfg["DB_PASSWORD"])
    except psycopg.Error as error:
        print("Falló PostgreSQL.", error.sqlstate or type(error).__name__,
              diagnosis(error))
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
