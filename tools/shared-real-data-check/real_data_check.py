#!/usr/bin/env python3
"""real_data_check.py: fail if the repo holds something secret or real (profile `public`).

Managed by claude-practices: don't edit this copy; per-repo exceptions go in allowlist.json,
next to this file, each with its reason. Scans every tracked file (and with --include-untracked,
every untracked file git would let you add) for:

  - private keys, OpenVPN static keys, certificates and CSRs, inline OpenVPN key blocks
  - password hashes (crypt formats) and token-shaped strings (GitHub, AWS, Slack, age)
  - e-mail addresses outside reserved, local and no-reply domains
  - MAC addresses outside the RFC 7042 documentation range and common test placeholders
  - public IPv4 addresses (anything not private, reserved or documentation-range)
  - host names under dynamic-DNS providers
  - files that hold secrets or keys by their nature (.env, .key, .pem, id_ed25519, ...)

It can't recognise a real host name on an ordinary domain, a real network name or derived data;
those stay the reviewer's job. Findings show the file, line, kind and only the start of the
value, so the log doesn't repeat the leak.

    python3 tools/real-data-check/real_data_check.py [--include-untracked]

Exit status: 0 clean, 1 findings, 2 not inside a git work tree or a bad allowlist.
Standard library only. Tests: python3 tools/real-data-check/test_real_data_check.py
"""

import argparse
import fnmatch
import ipaddress
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

PLACEHOLDER_MAC_PREFIXES = ("00:00:5E:00:53:", "AA:BB:CC:", "11:22:33:", "00:11:22:")
RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
RESERVED_SUFFIXES = (".example", ".invalid", ".test", ".localhost", ".local")
SERVICE_LOCAL_PARTS = ("git", "noreply")
SYSTEMD_SUFFIXES = (".service", ".socket", ".timer", ".target", ".mount", ".automount",
                    ".path", ".slice", ".scope", ".device", ".swap")
PUBLIC_RESOLVERS = ("1.1.1.1", "1.0.0.1", "9.9.9.9", "149.112.112.112", "8.8.8.8", "8.8.4.4")
DDNS_DOMAINS = (
    "duckdns.org", "no-ip.org", "no-ip.com", "no-ip.biz", "ddns.net", "hopto.org", "zapto.org",
    "sytes.net", "serveftp.com", "dyndns.org", "dyndns.com", "dynu.net", "dynu.com",
    "freedns.afraid.org", "mooo.com", "myddns.me", "ddnsfree.com", "dedyn.io", "desec.io",
    "ydns.eu", "tplinkdns.com", "synology.me", "myasustor.com", "myqnapcloud.com",
)

_HEX2 = r"[0-9A-Fa-f]{2}"
MAC_RE = re.compile(r"(?<![0-9A-Fa-f:-])(%s([:-])%s(?:\2%s){4})(?![0-9A-Fa-f:-])" % (_HEX2, _HEX2, _HEX2))
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+)@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?![A-Za-z0-9-])")
IPV4_RE = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])")
DDNS_RE = re.compile(r"\b((?:[A-Za-z0-9-]+\.)+(?:%s))\b" % "|".join(re.escape(d) for d in DDNS_DOMAINS), re.I)
CRYPT_RE = re.compile(r"\$(?:1|5|6|7|y|gy|2[aby])\$[^\s'\"$]+(?:\$[^\s'\"$]+)*\$[./A-Za-z0-9]{20,}")
SECRET_RES = (
    ("private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("OpenVPN key", re.compile(r"-----BEGIN OpenVPN [A-Za-z0-9 -]*key[A-Za-z0-9 -]*-----")),
    ("certificate", re.compile(r"-----BEGIN (?:X509 |TRUSTED )?CERTIFICATE-----")),
    ("certificate request", re.compile(r"-----BEGIN (?:NEW )?CERTIFICATE REQUEST-----")),
    ("inline OpenVPN key block", re.compile(r"^\s*<(?:key|secret|tls-auth|tls-crypt|tls-crypt-v2|pkcs12)>\s*$")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{50,})")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("age secret key", re.compile(r"\bAGE-SECRET-KEY-1[0-9A-Z]{58}\b")),
)
FORBIDDEN_SUFFIXES = (".ovpn", ".key", ".pem", ".crt", ".cer", ".csr", ".der", ".p12", ".pfx",
                      ".env", ".age", ".gpg")
FORBIDDEN_NAMES = ("known_hosts", "authorized_keys", "id_rsa", "id_ecdsa", "id_ed25519", "id_dsa",
                   "id_ecdsa_sk", "id_ed25519_sk")
ALLOW_KEYS = ("emails", "ipv4", "macs", "hashes", "paths")


def load_allowlist(path):
    """{key: set(values)} from allowlist.json; every entry needs {"value", "why"}."""
    allow = {k: set() for k in ALLOW_KEYS}
    if not os.path.exists(path):
        return allow
    with open(path) as handle:
        data = json.load(handle)
    for key, entries in data.items():
        if key.startswith("_"):
            continue
        if key not in ALLOW_KEYS:
            raise ValueError("unknown key %r (expected one of %s)" % (key, ", ".join(ALLOW_KEYS)))
        for entry in entries:
            if not (isinstance(entry, dict) and entry.get("value") and str(entry.get("why", "")).strip()):
                raise ValueError("%s: each entry is {\"value\": ..., \"why\": ...} with a reason" % key)
            allow[key].add(entry["value"].upper() if key == "macs" else entry["value"])
    return allow


def mask(value):
    return value[:5] + "..." if len(value) > 5 else value


def placeholder_mac(mac, allow):
    mac = mac.upper().replace("-", ":")
    return (mac.startswith(PLACEHOLDER_MAC_PREFIXES) or len(set(mac.split(":"))) == 1
            or any(mac.startswith(p) for p in allow["macs"]))


def allowed_email(local, domain, allow):
    domain = domain.lower()
    if domain.endswith(SYSTEMD_SUFFIXES) or "%s@%s" % (local.lower(), domain) in allow["emails"]:
        return True
    if local.lower() in SERVICE_LOCAL_PARTS or domain.startswith("noreply."):
        return True
    return (domain in RESERVED_DOMAINS or domain.endswith(RESERVED_SUFFIXES)
            or any(domain.endswith("." + d) for d in RESERVED_DOMAINS))


def public_ipv4(text, allow):
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    if text in PUBLIC_RESOLVERS or text in allow["ipv4"]:
        return False
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
                or addr.is_reserved or addr.is_unspecified or addr in ipaddress.IPv4Network("100.64.0.0/10"))


def scan_text(text, allow):
    """[(line_no, kind, masked_value)] for everything real-looking in text."""
    found = []
    for no, line in enumerate(text.splitlines(), 1):
        for m in MAC_RE.finditer(line):
            if not placeholder_mac(m.group(1), allow):
                found.append((no, "MAC address", mask(m.group(1))))
        for m in EMAIL_RE.finditer(line):
            if not allowed_email(m.group(1), m.group(2), allow):
                found.append((no, "e-mail address", mask(m.group(0))))
        for m in IPV4_RE.finditer(line):
            if public_ipv4(m.group(1), allow):
                found.append((no, "public IPv4 address", mask(m.group(1))))
        for m in DDNS_RE.finditer(line):
            found.append((no, "dynamic-DNS host name", mask(m.group(1))))
        for m in CRYPT_RE.finditer(line):
            if m.group(0) not in allow["hashes"]:
                found.append((no, "password hash", mask(m.group(0))))
        for kind, pattern in SECRET_RES:
            for m in pattern.finditer(line):
                found.append((no, kind, mask(m.group(0).strip())))
    return found


def check_name(path):
    name = path.replace(os.sep, "/").split("/")[-1]
    if name.lower().endswith(FORBIDDEN_SUFFIXES) or name.lower().startswith(".env"):
        return "file type that holds secrets or keys"
    if name in FORBIDDEN_NAMES:
        return "file that holds keys or host data"
    return None


def check_file(path, allow):
    findings = []
    reason = check_name(path)
    if reason:
        findings.append((path, 0, reason, ""))
    if not os.path.isfile(path) or os.path.islink(path):
        return findings
    with open(path, "rb") as handle:
        data = handle.read()
    if b"\0" in data[:8192]:
        return findings
    for no, kind, value in scan_text(data.decode("utf-8", errors="replace"), allow):
        findings.append((path, no, kind, value))
    return findings


def repo_files(include_untracked):
    args = ["git", "ls-files", "-z", "--cached"] + (["--others", "--exclude-standard"] if include_untracked else [])
    out = subprocess.run(args, check=True, capture_output=True).stdout
    return sorted({p for p in out.decode("utf-8", errors="replace").split("\0") if p})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--include-untracked", action="store_true", help="also scan untracked files git would add")
    args = parser.parse_args(argv)
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], check=True,
                             capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        print("real-data-check: not inside a git work tree", file=sys.stderr)
        return 2
    try:
        allow = load_allowlist(os.path.join(HERE, "allowlist.json"))
    except (ValueError, json.JSONDecodeError) as err:
        print("real-data-check: bad allowlist.json: %s" % err, file=sys.stderr)
        return 2
    os.chdir(top)
    findings = []
    files = [p for p in repo_files(args.include_untracked)
             if not any(fnmatch.fnmatch(p, g) for g in allow["paths"])]
    for path in files:
        findings += check_file(path, allow)
    for path, no, kind, value in findings:
        where = "%s:%d" % (path, no) if no else path
        print("%s: %s%s" % (where, kind, " (%s)" % value if value else ""), file=sys.stderr)
    if findings:
        here = os.path.relpath(os.path.realpath(HERE), os.path.realpath(top)).replace(os.sep, "/")
        print("real-data-check: %d finding(s) in %d files scanned. Use a placeholder instead; a genuine "
              "placeholder goes in %s/allowlist.json with its reason." % (len(findings), len(files), here),
              file=sys.stderr)
        return 1
    print("real-data-check: clean, %d files scanned" % len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
