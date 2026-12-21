from unittest import TestCase
from unittest.mock import patch
import socket

from ats.db import connected


class TunnelTest(TestCase):
    def setUp(self):
        self.cfg = dict(SSH_HOST="demo.invalid", SSH_PORT="22", SSH_USER="demo",
                        SSH_DB_HOST="127.0.0.1", SSH_DB_PORT="5432")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.cfg["DB_PORT"] = str(sock.getsockname()[1])

    @patch("ats.db.socket.create_connection")
    @patch("ats.db.subprocess.Popen")
    def test_busy_port(self, start, connect):
        start.return_value.poll.return_value = None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", int(self.cfg["DB_PORT"])))
            sock.listen()
            with connected(self.cfg) as local:
                self.assertNotEqual(local, int(self.cfg["DB_PORT"]))
                self.assertIn(f"127.0.0.1:{local}:127.0.0.1:5432", start.call_args.args[0])
                connect.assert_called_with(("127.0.0.1", local), timeout=0.25)
            self.assertEqual(sock.getsockname()[1], int(self.cfg["DB_PORT"]))

    def test_safe_diagnosis(self):
        import psycopg
        from ats.db import diagnosis
        for message, hint in [("password authentication failed", "DB_USER"),
                              ('database "demo" does not exist', "DB_NAME"),
                              ("server closed the connection", "SSH_DB_PORT"),
                              ("timeout expired", "Tiempo"),
                              ("unknown", "determinar")]:
            result = diagnosis(psycopg.OperationalError(message + " private_marker"))
            self.assertIn(hint, result)
            self.assertNotIn("private_marker", result)

    @patch("ats.db.subprocess.Popen")
    def test_failed_ssh(self, start):
        start.return_value.poll.return_value = 255
        with self.assertRaisesRegex(ValueError, "SSH terminó"), connected(self.cfg):
            self.fail()

    @patch("ats.db.socket.create_connection")
    @patch("ats.db.subprocess.Popen")
    def test_cleanup_on_failure(self, start, connect):
        start.return_value.poll.return_value = None
        with self.assertRaises(RuntimeError), connected(self.cfg):
            raise RuntimeError("db unavailable")
        start.return_value.terminate.assert_called_once()
        start.return_value.wait.assert_called_once()
