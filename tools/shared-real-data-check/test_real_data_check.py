#!/usr/bin/env python3
"""Tests for real_data_check.py (standard library only, no network):

    python3 tools/real-data-check/test_real_data_check.py

Real-looking samples are assembled at run time, so this file stays clean under the check it tests.
Managed by claude-practices (updated by its refresh); don't edit this copy.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import real_data_check as rdc  # noqa: E402

NONE = {k: set() for k in rdc.ALLOW_KEYS}
REAL_MAC = ":".join(["B8", "27", "EB", "12", "34", "56"])
REAL_IP = ".".join(["81", "2", "69", "142"])
REAL_EMAIL = "someone" + "@" + "gmail.com"
KEY_HEADER = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
GH_TOKEN = "ghp" + "_" + "a1B2" * 9
DDNS = "myhouse." + "duckdns.org"
HASH = "$" + "6$saltsalt$" + "x" * 40


def kinds(text, allow=NONE):
    return [k for _n, k, _v in rdc.scan_text(text, allow)]


class Scan(unittest.TestCase):
    def test_placeholders_pass(self):
        for text in ("mac 00:00:5E:00:53:F0", "mac AA:BB:CC:DD:EE:FF", "ip 192.0.2.10 198.51.100.7 203.0.113.1",
                     "ip 10.0.0.1 172.16.5.4 192.168.1.1 127.0.0.1 100.64.1.1", "dns 1.1.1.1",
                     "mail user@example.com git@forge.example.org noreply@anything.io",
                     "unit openvpn-client@profile.service", "version 1.2.3.4567", "time 12:30:45 ipv6 fe80::1"):
            self.assertEqual(kinds(text), [], text)

    def test_real_values_fail(self):
        cases = {REAL_MAC: "MAC address", REAL_IP: "public IPv4 address", REAL_EMAIL: "e-mail address",
                 KEY_HEADER: "private key", GH_TOKEN: "GitHub token", DDNS: "dynamic-DNS host name",
                 HASH: "password hash"}
        for value, kind in cases.items():
            self.assertEqual(kinds("x " + value + " y"), [kind], kind)

    def test_findings_are_masked_and_numbered(self):
        found = rdc.scan_text("first\nsecond " + REAL_IP + "\n", NONE)
        self.assertEqual([(n, k) for n, k, _ in found], [(2, "public IPv4 address")])
        self.assertNotIn(REAL_IP, found[0][2])

    def test_allowlist(self):
        allow = {k: set() for k in rdc.ALLOW_KEYS}
        allow["ipv4"].add(REAL_IP)
        allow["emails"].add(REAL_EMAIL)
        self.assertEqual(kinds(REAL_IP + " " + REAL_EMAIL, allow), [])

    def test_names(self):
        for bad in (".env", "a/b/.env.local", "x/id_ed25519", "server.key", "c.pem"):
            self.assertIsNotNone(rdc.check_name(bad), bad)
        for ok in ("README.md", "env.example.md", "keys.py"):
            self.assertIsNone(rdc.check_name(ok), ok)


class Allowlist(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "allowlist.json")
            json.dump(data, open(p, "w"))
            return rdc.load_allowlist(p)

    def test_reason_required(self):
        with self.assertRaises(ValueError):
            self.load({"ipv4": [{"value": REAL_IP, "why": " "}]})
        with self.assertRaises(ValueError):
            self.load({"ipv4": [REAL_IP]})
        with self.assertRaises(ValueError):
            self.load({"domains": []})
        self.assertIn(REAL_IP, self.load({"ipv4": [{"value": REAL_IP, "why": "a documented public service"}]})["ipv4"])


class EndToEnd(unittest.TestCase):
    def test_repo(self):
        with tempfile.TemporaryDirectory() as t:
            def run(*a):
                return subprocess.run(a, cwd=t, capture_output=True, text=True)
            run("git", "init", "-q")
            os.makedirs(os.path.join(t, "tools", "real-data-check"))
            script = os.path.join(t, "tools", "real-data-check", "real_data_check.py")
            with open(os.path.join(HERE, "real_data_check.py")) as src, open(script, "w") as dst:
                dst.write(src.read())
            open(os.path.join(t, "notes.md"), "w").write("server at 192.0.2.4\n")
            run("git", "add", "-A")
            self.assertEqual(run(sys.executable, script).returncode, 0)
            open(os.path.join(t, "notes.md"), "a").write("and " + REAL_IP + "\n")
            open(os.path.join(t, "new.md"), "w").write(REAL_EMAIL + "\n")
            p = run(sys.executable, script)
            self.assertEqual(p.returncode, 1)
            self.assertIn("notes.md:2: public IPv4 address", p.stderr)
            self.assertIn("tools/real-data-check/allowlist.json", p.stderr)
            self.assertNotIn(REAL_IP, p.stderr)
            self.assertNotIn("new.md", p.stderr)  # untracked: only with --include-untracked
            p = run(sys.executable, script, "--include-untracked")
            self.assertIn("new.md:1: e-mail address", p.stderr)

    def test_beside_a_repos_own_check_names_its_own_allowlist(self):
        with tempfile.TemporaryDirectory() as t:
            def run(*a):
                return subprocess.run(a, cwd=t, capture_output=True, text=True)
            run("git", "init", "-q")
            d = os.path.join(t, "tools", "shared-real-data-check")
            os.makedirs(d)
            script = os.path.join(d, "real_data_check.py")
            with open(os.path.join(HERE, "real_data_check.py")) as src, open(script, "w") as dst:
                dst.write(src.read())
            open(os.path.join(t, "notes.md"), "w").write("server at " + REAL_IP + "\n")
            run("git", "add", "-A")
            p = run(sys.executable, script)
            self.assertEqual(p.returncode, 1)
            self.assertIn("tools/shared-real-data-check/allowlist.json", p.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
