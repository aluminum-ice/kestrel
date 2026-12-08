"""The dashboard's side of ``kestrel settings import``.

Root does the import (``plugins-ctl``, the ``settings-import`` and
``settings-finish`` apply targets) and writes the report this module reads:
``/var/lib/kestrel/settings-import/report.json``, root-owned and readable by the
daemon, holding names and reasons, never a value. Here is only what the daemon
needs around that:

- the upload, parsed with ``tomllib`` to fail fast on a file that isn't TOML;
- the parsed file, held in memory between Preview and Apply under a random
  one-time id tied to the signed-in session, for ten minutes, so the page never
  carries a secret back;
- the "Turn these back on" card: the report's items still off now, unless the
  operator dismissed that report (its id in the pi-owned done-file).
"""

import datetime
import json
import os
import secrets
import threading
import time

try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11 (the image has 3.11)
    tomllib = None

IMPORT_DIR = os.environ.get("PWN_SETTINGS_IMPORT_DIR", "/var/lib/kestrel/settings-import")
DONE_NAME = "settings-import-done"
# A preview is good for this long, and at most this many are held at once.
PREVIEW_TTL = 600
PREVIEW_MAX = 8
# Done-file entries kept (one per dismissed report).
DONE_MAX = 32


class UploadError(ValueError):
    """The uploaded file can't be read as a settings file."""


def _json_safe(value):
    """``value`` with nothing JSON can't carry: TOML dates and times aren't
    settings, so a file holding one is refused here."""
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, (datetime.date, datetime.time)):
        raise UploadError("it holds a date or time, which no setting takes")
    return value


def parse_upload(raw):
    """The uploaded bytes as a dict, or UploadError. Only parsing happens here;
    root checks everything else."""
    if tomllib is None:
        raise UploadError("this needs Python 3.11 or later")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise UploadError("it isn't a text file") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise UploadError("it isn't valid TOML (%s)" % exc) from None
    if "kestrel-settings" not in data:
        raise UploadError("it isn't a settings file: make one with "
                          "'sudo kestrel settings export'")
    return _json_safe(data)


class PreviewStore:
    """Parsed uploads between Preview and Apply: a random id per upload, good
    once, for PREVIEW_TTL seconds, and only for the session that made it."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._items = {}
        self._lock = threading.Lock()

    def _purge(self, now):
        for key in [k for k, (until, _o, _d) in self._items.items() if until <= now]:
            del self._items[key]

    def put(self, owner, data):
        with self._lock:
            now = self._clock()
            self._purge(now)
            while len(self._items) >= PREVIEW_MAX:
                oldest = min(self._items, key=lambda k: self._items[k][0])
                del self._items[oldest]
            pid = secrets.token_urlsafe(18)
            self._items[pid] = (now + PREVIEW_TTL, owner, data)
            return pid

    def take(self, pid, owner):
        """The data for ``pid`` if ``owner`` made it and it hasn't expired;
        it's gone afterwards either way."""
        if not isinstance(pid, str):
            return None
        with self._lock:
            self._purge(self._clock())
            item = self._items.pop(pid, None)
        if item is None or not secrets.compare_digest(
                repr(item[1]).encode(), repr(owner).encode()):
            return None
        return item[2]

    def __len__(self):
        with self._lock:
            return len(self._items)


def read_report(import_dir=None):
    """Root's latest import report, or None."""
    path = os.path.join(import_dir or IMPORT_DIR, "report.json")
    try:
        with open(path, encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, ValueError):
        return None
    return report if isinstance(report, dict) else None


def _table(cfg, dotted):
    node = cfg
    for part in dotted.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else {}


def pending(report, cfg):
    """The report's "turn these back on" items that are still off in ``cfg``.
    Mirrors plugins-ctl's pending_items (a drift test keeps them equal)."""
    out = []
    for entry in (report or {}).get("was_on") or []:
        item = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(item, str):
            continue
        if item in ("capture", "agent"):
            on = _table(cfg, item).get("enabled") is True
        elif item == "learned-policy":
            on = _table(cfg, "agent").get("policy") == "learned"
        elif item.startswith("plugin:"):
            on = (_table(cfg, "plugins").get(item[len("plugin:"):]) or {}).get(
                "enabled") is True
        else:
            continue
        if not on:
            out.append({"item": item, "hint": str(entry.get("hint") or "")})
    return out


def label(item):
    """How the card names an item."""
    if item.startswith("plugin:"):
        return "The %s plugin" % item[len("plugin:"):]
    return {"capture": "Capture", "agent": "The learning agent",
            "learned-policy": "The learned policy"}.get(item, item)


def _done_path(state_dir):
    return os.path.join(state_dir, DONE_NAME)


def dismissed(state_dir):
    """The report ids the operator dismissed on this device."""
    try:
        with open(_done_path(state_dir), encoding="utf-8") as handle:
            return {line.strip() for line in handle if line.strip()}
    except OSError:
        return set()


def dismiss(state_dir, report_id):
    """Record ``report_id`` as done, so its card stops showing. The file is the
    daemon's own (pi), in its private state directory."""
    if not isinstance(report_id, str) or not report_id.isalnum() or len(report_id) > 64:
        return
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    ids = [i for i in sorted(dismissed(state_dir)) if i != report_id][-(DONE_MAX - 1):]
    ids.append(report_id)
    path = _done_path(state_dir)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(ids) + "\n")
    os.replace(tmp, path)


def card(report, cfg, state_dir):
    """What the dashboard shows for the latest import, or None:
    {"kind": "refused", "reason"} while a refused boot file is kept, or
    {"kind": "turn-on", "id", "items": [{"item", "label", "hint"}]}."""
    if not report:
        return None
    if report.get("outcome") == "refused" and report.get("staged"):
        return {"kind": "refused", "reason": str(report.get("reason") or "")}
    rid = report.get("id")
    if not isinstance(rid, str) or rid in dismissed(state_dir):
        return None
    items = pending(report, cfg)
    if not items:
        return None
    for entry in items:
        entry["label"] = label(entry["item"])
    return {"kind": "turn-on", "id": rid, "items": items}
