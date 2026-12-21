import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ats.config import init, settings
from ats.db import tunnel, port


class ConfigTest(unittest.TestCase):
    def test_setup_preserves_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / ".env"
            self.assertTrue(init(path))
            with self.assertRaisesRegex(ValueError, "PINPOINT_API_KEY"):
                settings("PINPOINT_API_KEY", path=path)
            path.write_text("DEMO_TEST_KEY='abc # ${HOME}'", encoding="utf-8-sig")
            self.assertFalse(init(path))
            self.assertEqual(settings("DEMO_TEST_KEY", path=path)["DEMO_TEST_KEY"], "abc # ${HOME}")
            self.assertNotIn("DEMO_TEST_KEY", os.environ)

    def test_forward(self):
        ssh = dict(target_host="127.0.0.1", target_port="5432", host="demo.invalid",
                   port="22", key="", user="demo")
        self.assertIn("127.0.0.1:5433:127.0.0.1:5432", tunnel(ssh, "5433"))
        with self.assertRaises(ValueError):
            tunnel(dict(ssh, host="-bad"), "5433")

    def test_invalid_port(self):
        for value in ("0", "65536", "abc"):
            with self.assertRaises(ValueError):
                port(value)


class LocalSettings(unittest.TestCase):
    def test_move(self):
        from ats.config import setup
        with TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.env"
            new = Path(tmp) / "project" / ".env"
            sample = b"DB_PORT=15432\r\n# demo\r\n"
            old.write_bytes(sample)
            with self.assertRaises(SystemExit):
                setup(new, old)
            self.assertFalse(new.exists())
            setup(new, old, move=True)
            self.assertFalse(old.exists())
            self.assertEqual(new.read_bytes(), sample)
            self.assertEqual(settings("DB_PORT", path=new)["DB_PORT"], "15432")

    def test_existing_local_wins(self):
        from ats.config import setup
        with TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.env"
            new = Path(tmp) / ".env"
            old.write_text("OLD=1")
            new.write_text("NEW=2")
            setup(new, old, move=True)
            self.assertEqual(old.read_text(), "OLD=1")
            self.assertEqual(new.read_text(), "NEW=2")
