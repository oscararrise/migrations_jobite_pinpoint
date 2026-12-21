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
