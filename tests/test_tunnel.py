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

    @patch("ats.db.subprocess.Popen")
    def test_busy_port(self, start):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", int(self.cfg["DB_PORT"])))
            sock.listen()
            with self.assertRaisesRegex(ValueError, "ocupado"), connected(self.cfg):
                self.fail()
        start.assert_not_called()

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
