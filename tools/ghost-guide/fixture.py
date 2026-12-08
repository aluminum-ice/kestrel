"""A demo Kestrel device for the guide's screenshots.

Runs the release's own daemon and web app (``kestrel_pi`` and the bundled
plugins, exported from the release tag) on loopback with made-up data: a
capture store of fictional networks on documentation MAC addresses
(00:00:5E:00:53:xx, RFC 7042), a learning agent mid-session, and plugin
readouts. Only the device touch points are redirected (systemctl, /etc and
/var/lib files, interface addresses, the root auth socket) and the plugins'
``on_loaded`` hooks are skipped, since those talk to hardware. Labels, layout
and every rendered string come from the release's code, so a screenshot shows
what that release really draws. When the release changes something this
module reaches into, it fails loudly instead of rendering a misleading page.
"""

import calendar
import copy
import json
import logging
import os
import random
import sys
import threading
import time
from collections import Counter

# Fictional networks: (essid, [(bssid suffix, handshakes, minutes since last)]).
NETWORKS = [
    ("Airport Free", [(0x11, 2, 1500), (0x12, 2, 1560), (0x13, 1, 1620)]),
    ("Bus Depot", [(0x21, 1, 2900)]),
    ("Cafe Guest", [(0x31, 3, 12), (0x32, 1, 95)]),
    ("Corner Bookshop", [(0x41, 2, 300)]),
    ("Harbor Hotel", [(0x51, 2, 40), (0x52, 1, 44)]),
    ("Library WiFi", [(0x61, 2, 180)]),
    ("Office Guest", [(0x71, 3, 1560), (0x72, 1, 1580)]),
    ("Riverside Diner", [(0x81, 3, 6)]),
]
SESSION_BSSIDS = (0x31, 0x51, 0x52, 0x81, 0x32)
SESSION_HANDSHAKES = 8
WHITELIST = ["My Network", "My Network 5G", "00:00:5E:00:53:F0"]
UPTIME_S = 2 * 3600 + 14 * 60
EPOCH = 268

ENABLED_PLUGINS = ("gps", "map", "memtemp", "session-stats", "updates")
# The 2.7" HAT's e-ink plugin: eink-ws27 in the releases that ship it (eink is
# then deprecated), eink before that. This renders the latest stable release.
EINK_NAMES = ("eink-ws27", "eink")
# The UPS HAT's plugin: ups-ws in the releases that ship it (ups-hat is then
# deprecated), ups-hat before that.
UPS_NAMES = ("ups-ws", "ups-hat")
# The census plugin, in the releases that ship it (1.0.12 on).
CENSUS_NAME = "census"

POSITION = {"lat": 12.34567, "lon": -45.67890, "alt": 18.0, "fix": 3, "sats": 11,
            "cn0": 41.0, "strong": 9}
BATTERY = {"percent": 82.0, "voltage": 3.92, "current_ma": -480.0, "power_w": 1.88,
           "status": "discharging"}

# Invented map positions in one city centre, so the map shot has streets under
# it; none is a capture. Recorded (GPS) fixes by network, as bssid suffix and
# lat/lon (Cafe Guest's two radios share one fix, to show the one-spot list),
# then estimated (WiGLE-style) ones, then the networks whose passphrase is
# "recovered" (green on the map).
RECORDED_FIXES = {
    "Cafe Guest": [(0x31, 38.71395, -9.13940), (0x32, 38.71395, -9.13940)],
    "Riverside Diner": [(0x81, 38.70610, -9.14420)],
    "Harbor Hotel": [(0x51, 38.70790, -9.13610), (0x52, 38.70815, -9.13560)],
    "Corner Bookshop": [(0x41, 38.71060, -9.14230)],
    "Airport Free": [(0x11, 38.71650, -9.13150), (0x12, 38.71690, -9.13090)],
}
# An invented census, read on a fixed clock so its shots are the same on every
# run (the page prints clock times and dates). Today's devices, as
# ((release, agent state, algorithm, remote-training code), how many): agent
# states 0 no agent, 1 not running, 2 scripted sweep, 3 learned; remote codes 0
# not enabled .. 4 working. Then the days before, oldest first, as (active,
# most online).
CENSUS_NOW = calendar.timegm((2026, 11, 14, 18, 32, 0, 0, 0, 0))
CENSUS_TODAY = [
    (("1.0.12", 3, "RecurrentPPO", 4), 4), (("1.0.12", 3, "PPO", 3), 1),
    (("1.0.12", 2, None, 0), 3), (("1.0.12", 3, "DQN", 1), 1),
    (("1.0.12-beta.1", 3, "RecurrentPPO", 4), 2), (("1.0.12-beta.1", 2, None, 0), 1),
    (("1.0.11", 3, "RecurrentPPO", 0), 6), (("1.0.11", 3, "RecurrentPPO", 4), 1),
    (("1.0.11", 3, "PPO", 2), 2), (("1.0.11", 3, "DQN", 3), 2), (("1.0.11", 3, "QR-DQN", 0), 1),
    (("1.0.11", 2, None, 0), 4), (("1.0.11", 1, "RecurrentPPO", 3), 1),
    (("1.0.10", 2, None, 0), 2), (("1.0.10", 3, "RecurrentPPO", 2), 1),
    (("1.0.10", 1, "RecurrentPPO", 0), 1), (("1.0.10", 0, None, 0), 1),
    (("1.0.9", 0, None, 0), 1),
]
CENSUS_HISTORY = [(13, 4), (15, 5), (17, 6), (18, 7), (21, 8), (22, 9), (24, 10),
                  (27, 11), (29, 11), (31, 12), (33, 13)]
# From 1.0.14 a census token carries the board family: the share of each
# (Pi 5, Pi 4, Zero 2 W, Pi 3 family codes) among the invented devices, drawn
# from their own generator so the shots of earlier releases don't change.
CENSUS_BOARDS = [(4, 5), (3, 4), (1, 3), (2, 1)]

ESTIMATED_FIXES = [(0x61, 38.71180, -9.13790), (0x21, 38.71840, -9.13520),
                   (0x71, 38.71520, -9.14620), (0x72, 38.71560, -9.14580)]
RECOVERED = [(0x31, "Cafe Guest"), (0x41, "Corner Bookshop"), (0x51, "Harbor Hotel"),
             (0x61, "Library WiFi"), (0x81, "Riverside Diner")]


def mac(suffix):
    return "00:00:5E:00:53:%02X" % suffix


def agent_status(now):
    return {
        "running": True, "policy": "learned", "algorithm": "RecurrentPPO",
        "model_source": "remote",
        "promotion_tally": {"local": {"won": 3, "lost": 7, "fresh_won": 1,
                                      "fresh_lost": 2},
                            "remote": {"won": 2, "lost": 1}},
        "explore": {"rate": 0.05, "windows": 2, "allowed": 32, "tried": 21,
                    "last_hour": 6, "now": False},
        "last_decision": {"at": now - 2 * 3600, "result": "promoted",
                          "winner": "remote", "trigger": "remote",
                          "candidates": [{"source": "remote", "won": True}]},
        "training": False, "last_trained": now - 3 * 3600 - 300,
        "last_train_secs": 754, "posture": "lock-subset", "dwell": 5,
        "transmit": "active", "last_reward": 0.42,
        "session_yield": SESSION_HANDSHAKES, "decisions": 134,
        "metrics": {"baseline": {"yield_per_hour": 3.1, "hit_rate": 0.21},
                    "learned": {"yield_per_hour": 4.4, "hit_rate": 0.29},
                    "exploring": {"yield_per_hour": 2.6, "hit_rate": 0.17}},
    }


def _write_store(store, now):
    os.makedirs(store, exist_ok=True)
    seen = {}
    for essid, aps in NETWORKS:
        lines = []
        newest = 0
        for suffix, count, minutes in aps:
            bssid = mac(suffix)
            for i in range(count):
                lines.append("WPA*02*%032x*%s*%012x*%s***" % (
                    suffix * 100 + i, bssid.replace(":", "").lower(),
                    0x00005E005300 + 0xA0 + i, essid.encode().hex()))
            stamp = int(now - minutes * 60)
            seen[bssid] = {"last": stamp}
            newest = max(newest, stamp)
        path = os.path.join(store, essid + ".hc22000")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        os.utime(path, (newest, newest))
    with open(os.path.join(store, "capture-seen.json"), "w", encoding="utf-8") as handle:
        json.dump({"aps": seen}, handle)
    with open(os.path.join(store, "capture-status.json"), "w", encoding="utf-8") as handle:
        json.dump({"scanning": True, "updated_at": now, "data_ts": now - 30,
                   "radios_recent": 23, "window_s": 300}, handle)

    # Locations: the gps plugin's per-capture sidecars and a wigle-style cache.
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600))
    for essid, fixes in RECORDED_FIXES.items():
        with open(os.path.join(store, essid + ".hc22000.gps.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({mac(s): {"lat": lat, "lon": lon, "alt": 12.0, "fix_time": stamp,
                                "source": "gpsd"} for s, lat, lon in fixes}, handle)
    os.makedirs(os.path.join(store, "geo"), exist_ok=True)
    with open(os.path.join(store, "geo", "wigle-cache.json"), "w", encoding="utf-8") as handle:
        json.dump({mac(s): {"bssid": mac(s), "lat": lat, "lon": lon,
                            "source": "wigle-search", "query_time": stamp}
                   for s, lat, lon in ESTIMATED_FIXES}, handle)
    # Recovered passphrases, in the wpa-sec potfile layout (made up).
    os.makedirs(os.path.join(store, "cracked"), exist_ok=True)
    with open(os.path.join(store, "cracked", "demo.potfile"), "w", encoding="utf-8") as handle:
        for suffix, essid in RECOVERED:
            handle.write("%s:00005e0053f9:%s:demo-passphrase-%d\n"
                         % (mac(suffix).replace(":", "").lower(), essid, suffix))


def _merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


class Demo:
    """The demo device. ``files_dir`` is a release's ``builder/extra/files``
    tree; ``workdir`` a scratch directory for the fake store and state."""

    def __init__(self, files_dir, workdir, tag, previous_tag, release_url):
        self.eink_name = next(n for n in EINK_NAMES
                              if os.path.exists(os.path.join(files_dir, "plugins", n + ".py")))
        self.ups_name = next(n for n in UPS_NAMES
                             if os.path.exists(os.path.join(files_dir, "plugins", n + ".py")))
        self.enabled = (self.eink_name,) + ENABLED_PLUGINS[:4] + (self.ups_name,) + ENABLED_PLUGINS[4:]
        self.has_census = os.path.exists(os.path.join(files_dir, "plugins", CENSUS_NAME + ".py"))
        if self.has_census:
            self.enabled += (CENSUS_NAME,)
        sys.path.insert(0, os.path.join(files_dir, "kestrel_pi"))
        try:
            import tomllib

            import kestrel_pi
            from kestrel_pi import daemon as daemon_mod
            from kestrel_pi import ui as ui_mod
            from kestrel_pi import web
            from kestrel_pi.agent import readout
        except ImportError as exc:
            raise RuntimeError("can't import the release's kestrel_pi: %s" % exc) from exc
        if not os.path.realpath(kestrel_pi.__file__).startswith(os.path.realpath(files_dir)):
            raise RuntimeError("kestrel_pi was already imported from %s; run the "
                               "tool in a fresh process" % kestrel_pi.__file__)
        self.web = web
        self.ui_mod = ui_mod
        self.now = time.time()
        self.tag = tag
        self.update_state = {}
        # A release that reports the device's version (/etc/kestrel/version)
        # reads it from VERSION_FILE: point that at the release's tag, so the
        # dashboard header shows the release being documented.
        if hasattr(kestrel_pi, "VERSION_FILE"):
            os.makedirs(workdir, exist_ok=True)
            version_file = os.path.join(workdir, "version")
            with open(version_file, "w", encoding="utf-8") as handle:
                handle.write("%s\n" % tag)
            kestrel_pi.VERSION_FILE = version_file

        with open(os.path.join(files_dir, "config.toml"), "rb") as handle:
            shipped = tomllib.load(handle)
        overrides = {
            "web": {"auth": "system"},
            "capture": {"enabled": True, "whitelist": list(WHITELIST)},
            "agent": {"enabled": True, "policy": "learned",
                      "algorithm": "RecurrentPPO", "train": "auto"},
            "plugins": {name: {"enabled": True} for name in self.enabled},
        }
        config = _merge(copy.deepcopy(shipped), overrides)

        store = os.path.join(workdir, "capture")
        _write_store(store, self.now)
        ack = os.path.join(workdir, "capture-ack")
        with open(ack, "w", encoding="utf-8") as handle:
            handle.write("acknowledged\n")

        status = agent_status(self.now)
        daemon_mod.load_config = lambda path, log=None: copy.deepcopy(config)
        readout.read_status = lambda agent_dir=None: copy.deepcopy(status)
        web._check_auth = lambda web_cfg, request: True
        web.management_addresses = lambda interfaces=None: [("bnep0", "192.168.44.1"),
                                                            ("wlan0", None)]
        web.ACK_FILE = ack
        self._ack = ack
        self._workdir = workdir
        # From 1.0.15 the dashboard reads root's settings-import report for its
        # "Settings imported" card: point it, and the card's done-file, into
        # the work directory (empty unless a figure asks for the card).
        if hasattr(web, "settingsimport"):
            web.settingsimport.IMPORT_DIR = os.path.join(workdir, "settings-import")
            web.web_state_dir = lambda: os.path.join(workdir, "kestrel-web")
        web._agent_has_model = lambda algorithm, agent_dir=None: True
        web._read_update_state = lambda path=None: copy.deepcopy(self.update_state)
        web._read_update_run_state = lambda path=None: {}
        # Since 1.0.9 the dashboard has a sign-in page. The demo accepts any
        # password for the documented device account (the page would otherwise
        # name this desktop's login), and keeps the session key and certificate
        # state in the scratch directory instead of this desktop's home.
        web.system_login_user = lambda web_cfg: "pi"
        web._verify_system_login = lambda username, password: True
        try:
            from kestrel_pi import webtls
        except ImportError:
            pass
        else:
            webtls.state_dir = lambda: os.path.join(workdir, "web-state")

        d = daemon_mod.Daemon(config_path=os.path.join(workdir, "config.toml"),
                              plugin_paths=(os.path.join(files_dir, "plugins"),),
                              capture_store=store)
        d._service_state = lambda service: "running"
        d._bt_paired = lambda: True
        d.connectivity.online = True
        d.connectivity.paths = {"bnep0": True, "wlan0": False}
        d.epoch = EPOCH
        d.started = self.now - UPTIME_S
        d._session_handshakes = SESSION_HANDSHAKES
        d._session_bssids = {mac(s) for s in SESSION_BSSIDS}
        self.daemon = d
        self.agent = status

        # Load the enabled plugins without their on_loaded/on_ready hooks (they
        # start hardware readers), then build their dashboard cards with the
        # plugins' own on_ui_setup and fill them with demo readings.
        d.loader._safe_lifecycle = lambda rec, hook: True
        d.loader.load_all()
        missing = [n for n in self.enabled
                   if getattr(d.loader.records.get(n), "state", None) != "loaded"]
        if missing:
            raise RuntimeError("demo plugins did not load: %s" % ", ".join(
                "%s (%s)" % (n, getattr(d.loader.records.get(n), "reason", "absent"))
                for n in missing))
        # A bundled plugin that fails to import here (a missing host package,
        # say) would show as an error on the Plugins page, which no device shows.
        failed = ["%s (%s)" % (r.name, r.reason) for r in d.loader.records.values()
                  if r.state == "failed"]
        if failed:
            raise RuntimeError("bundled plugins failed under the demo (check the tool's "
                               "requirements): %s" % "; ".join(failed))
        # map's on_loaded only sets up where it reads [web] show_locations; point
        # that at the demo's (absent) config so the default (shown) applies.
        if "map" in d.loader.records:
            demo_map = d.loader.records["map"].instance
            demo_map.on_loaded()
            demo_map._config_path = os.path.join(workdir, "config.toml")
        self._previous_tag = previous_tag
        self._release_url = release_url
        self._fill_widgets()
        if self.has_census:
            self._fill_census(workdir)

    # -- plugin readouts -------------------------------------------------------
    def _instance(self, name):
        return self.daemon.loader.records[name].instance

    def _set(self, name, values):
        ui = self.daemon.ui.for_plugin(name)
        absent = object()
        for key, value in values.items():
            if ui.get(key, absent) is absent:
                raise RuntimeError("plugin %s has no %r readout in this release"
                                   % (name, key))
            ui.set(key, value)

    def _fill_widgets(self):
        # gps's on_loaded (skipped here: it starts the receiver) creates the
        # lock its position service takes. With no fix the service returns
        # None and readers fall back to the UIState snapshot, as they did when
        # the missing lock made the call fail and log a traceback.
        gps = self._instance("gps")
        if not hasattr(gps, "_fix_lock"):
            gps._fix_lock = threading.Lock()
            gps._fix = None
        memtemp = self._instance("memtemp")
        memtemp._has_fan = False
        memtemp._fan_pct = False
        eink = self._instance(self.eink_name)
        eink._setup()
        # The panel's address row would otherwise read this desktop's real
        # interfaces; show the same placeholder link the dashboard shots use.
        # (Harmless on releases from before the row existed.)
        eink._addresses = lambda: [("bnep0", "192.168.44.1")]
        # Nor the first-minutes HTTPS fingerprint, which would replace the voice.
        eink._fingerprint_lines = lambda: []
        for name in self.enabled:
            try:
                self._instance(name).on_ui_setup(self.daemon.ui.for_plugin(name))
            except Exception as exc:
                raise RuntimeError("plugin %s on_ui_setup failed under the demo: %s"
                                   % (name, exc)) from exc

        gps = self._instance("gps")
        number, read = gps._signal_text(POSITION["fix"], POSITION["cn0"], POSITION["strong"])
        self._set("gps", {"status": "3D fix", "sats": str(POSITION["sats"]),
                          "signal": number, "signal_read": read,
                          "lat": "%.5f" % POSITION["lat"], "lon": "%.5f" % POSITION["lon"],
                          "alt": "%.1f m" % POSITION["alt"]})
        self._set("memtemp", {"mem": "41%", "cpu": "0.35", "temp": "48.2C"})
        uptime = type(self._instance("session-stats")).on_ui_update.__globals__["_format_uptime"]
        self._set("session-stats", {"handshakes": str(SESSION_HANDSHAKES),
                                    "aps": str(len(SESSION_BSSIDS)),
                                    "epochs": str(EPOCH), "uptime": uptime(UPTIME_S)})
        ups = self._instance(self.ups_name)
        # The status labels: in the ups plugin library from the release that
        # added it, in the plugin module before (this renders the latest stable).
        plugin_globals = type(ups).on_ui_update.__globals__
        labels = (plugin_globals["ups"].STATUS_LABEL if "ups" in plugin_globals
                  else plugin_globals["_STATUS_LABEL"])
        values = {"percent": "%d%%" % BATTERY["percent"],
                  "status": labels[BATTERY["status"]],
                  "voltage": "%.2f V" % BATTERY["voltage"],
                  "current": "%+.0f mA" % BATTERY["current_ma"],
                  "power": "%.2f W" % BATTERY["power_w"]}
        if self.daemon.ui.for_plugin(self.ups_name).get("eta", None) is not None:
            values["eta"] = "3h 10m"
        self._set(self.ups_name, values)
        self.set_update_available(False)

        # A few stationary fixes first, so the face's motion tracker settles on
        # "parked" the way it would on a device that has been sitting still.
        for age in (90, 60, 30):
            eink._mobility_state(dict(POSITION, ts=self.now - age))
        state = self.ui_state()
        mood = eink._current_mood(state)
        voice = eink._voice_for(mood, 0)
        eink._state, eink._mood, eink._voice = state, mood, voice
        eink._absent = False
        self._eink_frame = (state, mood, voice)
        # The motion label as the plugin's card shows it. Releases from the one
        # that moved the face into the eink_face plugin library keep the
        # estimate in eink._motion and the labels in the library; earlier ones
        # keep both in the plugin (this renders the latest stable release).
        plugin_globals = type(eink).on_ui_update.__globals__
        if hasattr(eink, "_motion"):
            labels, motion = plugin_globals["face"].MOBILITY_LABEL, eink._motion.state
        else:
            labels, motion = plugin_globals["_MOBILITY_LABEL"], eink._mobility
        self._set(self.eink_name, {"face": eink._face_glyph(mood), "mood": mood, "voice": voice,
                           "mobility": labels.get(motion, "gps?"),
                           "panel": "detected"})

    def _fill_census(self, workdir):
        """Today's invented census, a few days of history and this device's own
        report, set where the census plugin keeps them, so its own summary, card
        and page code draw the shots. Its worker (started in on_ready, skipped
        here) never runs, so nothing touches the DHT, and its state folder is
        the scratch directory, not this desktop's home."""
        census = self._instance(CENSUS_NAME)
        census._state_dir = lambda: os.path.join(workdir, "census-state")
        census.on_loaded()
        plugin_globals = type(census).on_loaded.__globals__
        proto, utc = plugin_globals["proto"], plugin_globals["_utc"]
        now = CENSUS_NOW
        census._now = lambda: now
        today, hour, _minute = utc(now)
        rng = random.Random(1012)
        boards = random.Random(1014) if hasattr(proto, "make_token") else None
        pick = [code for code, weight in CENSUS_BOARDS for _ in range(weight)]

        def token(board=None):
            value = rng.getrandbits(64)
            if boards is None:
                return "%016x" % value
            board = boards.choice(pick) if board is None else board
            return proto.make_token(board, value.to_bytes(8, "big")[3:]).hex()
        entries, online = {}, 0
        for (release, state, algorithm, remote), count in CENSUS_TODAY:
            for _ in range(count):
                last = max(0, hour - rng.choice((0, 0, 1, 1, 2, 3, 5, 7, 9)))
                online += last >= hour - 1
                local = [rng.randint(0, 2), rng.randint(0, 4)] if state == 3 else [0, 0]
                remote_counts = [rng.randint(0, 1) if remote == 4 else 0,
                                 rng.randint(0, 1) if remote in (3, 4) else 0]
                agent = proto.encode_agent(state, proto.ALGORITHMS.get(algorithm, 0), remote)
                entries[token()] = (
                    [last, proto.encode_version(release), agent] + local + remote_counts)
        census._seen = {today: {"entries": entries, "read_at": now - 23 * 60,
                                "online": online, "rejected": 0}}
        tally = proto.Tally(entries.values())
        census._history = {today: {"active": tally.active, "online": online, "capped": 0,
                                   "contests": tally.contests, "working": tally.working}}
        if boards is not None:
            tally = proto.Tally(entries)
            census._history[today]["boards"] = {
                str(code): [count] + tally.board_contests.get(code, [0, 0])
                for code, count in tally.boards.items()}
        for back, (active, most) in enumerate(reversed(CENSUS_HISTORY), start=1):
            local_won, local_lost = rng.randint(4, 9), rng.randint(14, 30)
            remote_won, remote_lost = rng.randint(1, 4), rng.randint(0, 3)
            census._history[utc(now - back * 86400)[0]] = {
                "active": active, "online": most, "capped": 0,
                "contests": [local_won, local_lost, remote_won, remote_lost],
                "working": [rng.randint(0, local_won), rng.randint(2, local_lost),
                            remote_won, remote_lost]}
            if boards is not None:
                # Spread the day's devices and on-device contests over the boards.
                judged = Counter(boards.choice(pick) for _ in range(local_won + local_lost))
                rows, won_left = {}, local_won
                for code, weight in CENSUS_BOARDS:
                    won = min(won_left, round(judged[code] * local_won / (local_won + local_lost)))
                    won_left -= won
                    rows[str(code)] = [round(active * weight / len(pick)), won,
                                       judged[code] - won]
                census._history[utc(now - back * 86400)[0]]["boards"] = rows
        # This device's day: reported this hour and checked, remote training
        # working at the day's first write, and the contest baseline taken at
        # UTC midnight (so "today" is the agent's tally minus it).
        census._day = {"day": today, "token": token(board=4), "slot": 17,
                       "alt": 0, "nonce": None, "remote": proto.REMOTE_WORKING,
                       "baseline": [1, 5, 1, 1], "cache": {},
                       "bytes": int(2.6 * 1024 * 1024), "wrote": hour}
        census._paused = ""
        census._joined = True                 # joined the DHT: "can read and write: yes"
        census._last_write = {"at": now - 9 * 60, "ok": True, "held": (7, 8)}
        census._last_read = {"at": now - 23 * 60, "complete": True}
        census._summarize(now)
        census.on_ui_update(self.daemon.ui.for_plugin(CENSUS_NAME), self.ui_state())

    def ui_state(self):
        d = self.daemon
        cfg = d._fresh_config()
        # Lifetime totals come straight from the capture store (the same
        # capture_counts() the daemon and dashboard read), so the demo's e-ink
        # face and dashboard navcard can't disagree. The session counts are
        # tracked separately and shown alongside.
        counts = d.capture.capture_counts()
        return self.ui_mod.UIState(
            online=True, epoch=EPOCH, capture_active=True, agent=self.agent,
            battery=dict(BATTERY), position=dict(POSITION, ts=self.now),
            paths=dict(d.connectivity.paths),
            capture_total=counts["handshakes"],
            capture_session=SESSION_HANDSHAKES, uptime=UPTIME_S,
            aps_total=counts["access_points"],
            aps_session=len(d._session_bssids),
            networks_total=counts["networks"],
            channel=d._scan_channel(self.agent, True),
            env=d._environment_state(cfg, True))

    def set_scenario(self, scenario):
        """Put the demo in a figure's ``scenario``: "update-available" (an
        in-place upgrade on offer), "settings-imported" (the card after a
        settings import, on an image not yet acknowledged), or neither."""
        self.set_update_available(scenario == "update-available")
        self._set_settings_imported(scenario == "settings-imported")

    def _set_settings_imported(self, imported):
        web = self.web
        if not hasattr(web, "settingsimport"):
            if imported:
                raise RuntimeError("this release has no settings import")
            return
        report = os.path.join(web.settingsimport.IMPORT_DIR, "report.json")
        if not imported:
            web.ACK_FILE = self._ack
            if os.path.exists(report):
                os.unlink(report)
            return
        # Network plugins the demo has off, as an import lists them; the card
        # shows the acknowledgment box only while the image has none.
        os.makedirs(os.path.dirname(report), exist_ok=True)
        with open(report, "w", encoding="utf-8") as handle:
            json.dump({"id": "0123456789abcdef", "channel": "boot", "outcome": "applied",
                       "from_version": "1.0.14", "time": "2026-12-01T10:00:00Z",
                       "applied": [], "skipped": [], "reenter": ["plugins.wpa-sec.api_key"],
                       "whitelist_added": 0,
                       "was_on": [
                           {"item": "plugin:wpa-sec", "hint": "re-enter api_key first (the "
                            "Plugins page, or sudo kestrel plugins enable wpa-sec)"},
                           {"item": "plugin:ntfy", "hint": ""},
                           {"item": "plugin:backup", "hint": "set up its SSH key first: "
                            "sudo kestrel backup setup"}]}, handle)
        web.ACK_FILE = os.path.join(self._workdir, "no-capture-ack")

    def set_update_available(self, available):
        """Switch the updates plugin's shared state between "up to date" on
        this release and "an in-place upgrade to this release is available"."""
        installed = self._previous_tag if available else self.tag
        self.update_state = {
            "checked_at": self.now - 1800, "installed": installed, "latest": self.tag,
            "update_available": bool(available), "offerable": bool(available),
            "notes_url": self._release_url,
        }
        updates = self._instance("updates")
        self._set("updates", {"installed": installed, "latest": self.tag,
                              "status": updates._status_text(self.update_state)})

    def eink_image(self, options=None):
        """The e-ink panel frame for the demo state, from the plugin's own
        compositor (a 1-bit PIL image at panel resolution). ``options`` are
        plugin options for this frame only (a figure's ``eink_options``, such
        as a face pack), then put back."""
        state, mood, voice = self._eink_frame
        eink = self._instance(self.eink_name)
        if not options:
            return eink._compose_image(state, mood, voice)
        saved = (eink.context.options, getattr(eink, "_pack", None))
        eink.context.options = dict(saved[0] or {}, **options)
        # A face pack is resolved once at start-up (face library 1.2+).
        lib = type(eink)._compose_image.__globals__.get("face")
        if "face_pack" in options and hasattr(lib, "FacePack"):
            eink._pack = lib.FacePack(options["face_pack"])
        try:
            return eink._compose_image(state, mood, voice)
        finally:
            eink.context.options, eink._pack = saved

    def face_pack_faces(self, pack, box=(105, 54)):
        """Every mood's face in face pack ``pack``, as ``[(mood, image)]`` in
        the library's own mood order, each a 1-bit image fitted into ``box``
        by the release's eink_face library (1.2+, which has face packs)."""
        eink = self._instance(self.eink_name)
        lib = type(eink)._compose_image.__globals__.get("face")
        if not hasattr(lib, "FacePack"):
            raise RuntimeError("this release has no face packs")
        faces = lib.FacePack(pack)
        out = []
        for mood in lib.FACES:
            img = faces.image(mood, box)
            if img is None:
                raise RuntimeError("face pack %r has no face for %r" % (pack, mood))
            out.append((mood, img))
        return out

    # -- serving -----------------------------------------------------------------
    def serve(self):
        """Start the web app on a loopback port; returns ``(base_url, stop)``."""
        from werkzeug.serving import make_server

        logging.getLogger("werkzeug").setLevel(logging.WARNING)
        app = self.web.create_app(self.daemon)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            thread.join(5)

        return "http://127.0.0.1:%d" % server.server_port, stop
