import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

import requests

sys.modules.setdefault("metrics_utility", types.SimpleNamespace(inc=lambda *a, **k: None, metrics=lambda *a, **k: None))
_path = pathlib.Path(__file__).parent.parent / "src" / "py" / "namecheap-ddns-exporter.py"
_spec = importlib.util.spec_from_file_location("ddns", _path)
ddns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ddns)

OK_XML = "<interface-response><IP>1.2.3.4</IP><ErrCount>0</ErrCount><Done>true</Done></interface-response>"
FAIL_XML = "<interface-response><ErrCount>1</ErrCount><Done>false</Done></interface-response>"


def cfg(**kw):
    c = {"host": "h", "domain": "example.com", "password": "s3cr3t&x=1", "ip_source": "https://ip.invalid/", "refresh_delay_seconds": 1}
    c.update(kw)
    return c


def resp(text, status=200):
    return mock.Mock(text=text, status_code=status)


class UpdateTest(unittest.TestCase):
    def setUp(self):
        ddns.last_ip = ""
        self.get = mock.patch.object(ddns.requests, "get").start()
        mock.patch.object(ddns.socket, "gethostbyname", return_value="1.2.3.4").start()
        self.inc = mock.patch.object(ddns.metrics_utility, "inc").start()
        self.addCleanup(mock.patch.stopall)

    def test_params_are_encoded_not_interpolated(self):
        self.get.side_effect = [resp("1.2.3.4"), resp(OK_XML)]
        ddns.updateDDNS(cfg())
        url, kw = self.get.call_args_list[1][0][0], self.get.call_args_list[1][1]
        self.assertNotIn("?", url)
        self.assertEqual(kw["params"]["password"], "s3cr3t&x=1")
        self.assertIn("timeout", kw)
        self.assertEqual(ddns.last_ip, "1.2.3.4")

    def test_malicious_ip_rejected_before_update(self):
        self.get.side_effect = [resp("1.2.3.4&host=evil")]
        ddns.updateDDNS(cfg())
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.inc.call_args[0][1]["type"], "error")

    def test_ip_lookup_failure_is_counted_not_raised(self):
        self.get.side_effect = requests.ConnectionError("down")
        ddns.updateDDNS(cfg())
        self.assertEqual(self.inc.call_args[0][1]["type"], "error")

    def test_failed_update_retried(self):
        self.get.side_effect = [resp("1.2.3.4"), resp(FAIL_XML), resp("1.2.3.4"), resp(OK_XML)]
        ddns.updateDDNS(cfg())
        self.assertEqual(ddns.last_ip, "")
        ddns.updateDDNS(cfg())
        self.assertEqual(ddns.last_ip, "1.2.3.4")

    def test_password_not_printed(self):
        err = requests.ConnectionError("GET /update?password=s3cr3t%26x%3D1&ip=1.2.3.4 failed s3cr3t&x=1")
        self.get.side_effect = [resp("1.2.3.4"), err]
        with mock.patch("builtins.print") as p:
            ddns.updateDDNS(cfg())
        out = " ".join(str(a) for c in p.call_args_list for a in c[0])
        self.assertNotIn("s3cr3t", out)


class ConfigTest(unittest.TestCase):
    def test_missing_keys_named(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "c.yaml")
            open(f, "w").write("host: a\n")
            with self.assertRaisesRegex(ValueError, "domain"):
                ddns.load_config(f)
            open(f, "w").write("")
            with self.assertRaises(ValueError):
                ddns.load_config(f)


if __name__ == "__main__":
    unittest.main()
