"""``kestrel settings import``: a settings file back into config.toml.

``plugins-ctl import-settings`` is the one validator behind the boot-partition
file, the terminal import and (later) the dashboard upload. Each channel sets
only what it may; nothing gated comes back on (capture, the agent and plugins
that send data are listed to turn back on, and the acknowledgment is never
written); the whitelist only grows; the dashboard's login comes back all or
nothing; and config.toml is written at once or not at all. Reports and logs
carry names, never values.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import tomllib

import pytest

FILES = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REPO = os.path.abspath(os.path.join(FILES, "..", "..", ".."))
PLUGINS_DIR = os.path.join(FILES, "plugins")
SHIPPED = os.path.join(FILES, "config.toml")


def _load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ctl = _load("pwn_plugins_ctl_import_test", os.path.join(FILES, "plugins-ctl.py"))
ua = _load("pwn_update_apply_import_test", os.path.join(FILES, "update-apply.py"))
cs = ctl.config_set_module()

SECRET = "placeholder-secret-value"


@pytest.fixture
def env(tmp_path, monkeypatch):
    live = tmp_path / "config.toml"
    shutil.copy(SHIPPED, live)
    version = tmp_path / "version"
    version.write_text("1.0.15\n")
    agent = tmp_path / "agent"
    agent.mkdir()
    monkeypatch.setattr(ctl, "CONFIG", str(live))
    monkeypatch.setattr(ctl, "CONFIG_DEFAULT", SHIPPED)
    monkeypatch.setattr(ctl, "VERSION_FILE", str(version))
    monkeypatch.setattr(ctl, "PLUGIN_PATHS", [PLUGINS_DIR])
    monkeypatch.setattr(ctl, "IMPORT_DIR", str(tmp_path / "settings-import"))
    monkeypatch.setattr(ctl, "BOOT_SETTINGS", str(tmp_path / "boot" / "kestrel-settings.toml"))
    monkeypatch.setattr(ctl, "AGENT_DIR", str(agent))
    monkeypatch.setattr(ctl, "ACK_FILE", str(tmp_path / "capture-ack"))
    monkeypatch.setattr(ctl, "SYSTEMCTL", "true")
    monkeypatch.setenv("PWN_SETTINGS_LOG_STDERR", "1")
    (tmp_path / "boot").mkdir()
    return tmp_path


def _live(env):
    return str(env / "config.toml")


def _config(env):
    with open(_live(env), "rb") as handle:
        return tomllib.load(handle)


def _header(**over):
    header = {"format": 1, "from_version": "1.0.14", "exported": "2026-12-01T10:00:00Z",
              "secrets": False, "secrets_left_out": []}
    header.update(over)
    return header


def _file(body=None, **header):
    data = {ctl.SETTINGS_HEADER: _header(**header)}
    data.update(body or {})
    return data


def _plan(env, body=None, channel="terminal", confirm=None, **header):
    return ctl.plan_import(_file(body, **header), channel, confirm)


def _names(items):
    return [i["name"] for i in items]


def _skipped(plan):
    return {s["name"]: s["reason"] for s in plan.skip}


def _write_file(path, data):
    lines = ["[%s]" % ctl.SETTINGS_HEADER]
    lines += ["%s = %s" % (k, ctl._toml_render(v)) for k, v in data[ctl.SETTINGS_HEADER].items()]
    body = {k: v for k, v in data.items() if k != ctl.SETTINGS_HEADER}
    for key, value in body.items():
        ctl._emit_tables(lines, [key], value)
    path.write_text("\n".join(lines) + "\n")
    return str(path)


# -- the header ----------------------------------------------------------------

def test_a_file_without_the_header_is_refused(env):
    with pytest.raises(ctl.ImportRefused, match="isn't a settings file"):
        ctl.plan_import({"capture": {"interface": "wlan1"}}, "terminal")


@pytest.mark.parametrize("over, match", [
    ({"format": 2}, "format"),
    ({"format": True}, "format"),
    ({"from_version": "master"}, "which release"),
    ({"from_version": "1.0.13"}, "before settings files existed"),
    ({"from_version": "1.0.14-beta.8"}, "before settings files existed"),
    ({"from_version": "1.0.16"}, "newer than this device"),
])
def test_a_bad_header_is_refused(env, over, match):
    with pytest.raises(ctl.ImportRefused, match=match):
        _plan(env, {"capture": {"interface": "wlan1"}}, **over)


def test_the_first_exporting_beta_and_this_release_are_read(env):
    for version in ("1.0.14-beta.9", "1.0.14", "1.0.15"):
        _plan(env, {}, from_version=version)


def test_a_dev_device_reads_any_release_file(env):
    (env / "version").write_text("master\n")
    _plan(env, {}, from_version="9.9.9")


def test_versions_sort_with_betas_before_their_release():
    keys = [ctl.version_key(v) for v in ("1.0.14-beta.9", "1.0.14-beta.10", "1.0.14", "1.0.15-beta.1")]
    assert keys == sorted(keys)
    assert ctl.version_key("1.0") is None


# -- what comes back -------------------------------------------------------------

def test_an_export_round_trips_onto_a_fresh_image(env, tmp_path):
    live = _live(env)
    cs.set_value(live, "capture.scan", "mode", '"autohunt"')
    cs.set_value(live, "agent", "decision_seconds", "45")
    cs.set_value(live, "agent.action", "transmit_modes", '["passive"]')
    cs.set_value(live, "plugins.memtemp", "enabled", "true")
    cs.set_value(live, "plugins.map", "tile_url", '""')
    cs.set_string_array(live, "capture", "whitelist", ["My Network", "00:00:5E:00:53:01"])
    text, _summary = ctl.export_settings()
    old = _config(env)
    shutil.copy(SHIPPED, live)
    path = tmp_path / "kestrel-settings.toml"
    path.write_text(text)
    plan = ctl.plan_import(ctl.read_settings_file(str(path)), "terminal")
    assert plan.skip == [] and plan.was_on == []
    ctl.write_plan(plan)
    assert _config(env) == old


def test_gated_switches_never_come_on(env):
    plan = _plan(env, {
        "capture": {"enabled": True},
        "agent": {"enabled": True},
        "plugins": {"wpa-sec": {"enabled": True, "api_key": SECRET},
                    "census": {"enabled": True},
                    "memtemp": {"enabled": True}}})
    ctl.write_plan(plan)
    config = _config(env)
    assert config["capture"]["enabled"] is False
    assert config["agent"]["enabled"] is False
    assert config["plugins"]["wpa-sec"]["enabled"] is False
    assert config["plugins"]["wpa-sec"]["api_key"] == SECRET
    assert ctl.plugin_table(config, "census").get("enabled", False) is False
    assert config["plugins"]["memtemp"]["enabled"] is True  # local only
    assert [w["item"] for w in plan.was_on] == ["capture", "plugin:wpa-sec",
                                                "plugin:census", "agent"]
    assert not os.path.exists(ctl.ACK_FILE)


def test_a_network_plugin_missing_its_key_says_to_re_enter_it(env):
    plan = _plan(env, {"plugins": {"wpa-sec": {"enabled": True}}},
                 secrets_left_out=["plugins.wpa-sec.api_key"])
    (item,) = plan.was_on
    assert item["item"] == "plugin:wpa-sec" and "api_key" in item["hint"]
    assert plan.reenter == ["plugins.wpa-sec.api_key"]


def test_secrets_left_out_and_still_unset_are_listed_to_re_enter(env):
    cs.set_value(_live(env), "plugins.wigle", "api_name", '"placeholder"')
    plan = _plan(env, {}, secrets_left_out=["plugins.wigle.api_name", "plugins.wigle.api_token",
                                            "plugins.nosuch.key", "not a name"])
    assert plan.reenter == ["plugins.wigle.api_token"]


def test_backup_says_to_set_up_its_key(env):
    plan = _plan(env, {"plugins": {"backup": {"enabled": True, "host": "backup.example.com"}}})
    assert plan.was_on == [{"item": "plugin:backup", "hint": ctl.SETUP_HINTS["backup"]}]


def test_a_disable_in_the_file_is_reported_not_written(env):
    plan = _plan(env, {"daemon": {"enabled": False}, "web": {"enabled": False},
                       "capture": {"enabled": False}})
    assert set(_skipped(plan)) == {"daemon.enabled", "web.enabled"}
    assert plan.writes == []


def test_the_whitelist_only_grows(env):
    cs.set_string_array(_live(env), "capture", "whitelist", ["Cafe Guest", "00:00:5E:00:53:0A"])
    plan = _plan(env, {"capture": {"whitelist": [
        "My Network", "00:00:5e:00:53:0a", "Cafe Guest", "  Library WiFi ", "", 7, "x" * 80]}})
    assert plan.whitelist_added == 2
    assert _skipped(plan)["capture.whitelist"].startswith("3 entries left out")
    ctl.write_plan(plan)
    assert _config(env)["capture"]["whitelist"] == [
        "Cafe Guest", "00:00:5E:00:53:0A", "My Network", "Library WiFi"]


def test_an_empty_whitelist_in_the_file_removes_nothing(env):
    cs.set_string_array(_live(env), "capture", "whitelist", ["Cafe Guest"])
    ctl.write_plan(_plan(env, {"capture": {"whitelist": []}}))
    assert _config(env)["capture"]["whitelist"] == ["Cafe Guest"]


def test_values_are_checked_like_the_settings_page(env):
    plan = _plan(env, {
        "capture": {"scan": {"mode": "warp", "dwell_seconds": 0},
                    "housekeeping": {"archive_dir": "/etc"},
                    "output": {"single_file": "../x"}},
        "agent": {"train_max_temp_c": 99, "decision_seconds": 40}})
    assert set(_skipped(plan)) == {"capture.scan.mode", "capture.scan.dwell_seconds",
                                   "capture.housekeeping.archive_dir",
                                   "capture.output.single_file", "agent.train_max_temp_c"}
    assert _names(plan.apply) == ["agent.decision_seconds"]


def test_terminal_only_keys_are_checked(env):
    plan = _plan(env, {
        "capture": {"environment": {"thresholds": [0, 30, 10, 60]},
                    "angryoxide": {"extra_args": ["--notransmit"]}},
        "agent": {"explore_rate": 0.5, "explore_windows": 2,
                  "action": {"transmit_modes": ["passive", "loud"], "dwell_buckets": [5, 10],
                             "postures": []}}})
    assert set(_skipped(plan)) == {"capture.environment.thresholds", "agent.explore_rate",
                                   "agent.action.transmit_modes"}
    ctl.write_plan(plan)
    config = _config(env)
    assert config["capture"]["angryoxide"]["extra_args"] == ["--notransmit"]
    assert config["agent"]["action"]["dwell_buckets"] == [5, 10]
    assert config["agent"]["action"]["postures"] == []


def test_unknown_keys_and_plugins_are_skipped_not_guessed(env):
    plan = _plan(env, {"capture": {"warp": 1, "scan": {"mode": "sweep"}},
                       "nonsense": {"x": 1},
                       "plugins": {"nosuch": {"enabled": True},
                                   "memtemp": {"colour": "blue"}}})
    skipped = _skipped(plan)
    assert set(skipped) == {"capture.warp", "nonsense.x", "plugins.nosuch",
                            "plugins.memtemp.colour"}
    assert "isn't installed" in skipped["plugins.nosuch"] or "installed" in skipped["plugins.nosuch"]
    assert _names(plan.apply) == ["capture.scan.mode"]


def test_the_model_path_is_never_imported(env):
    plan = _plan(env, {"agent": {"model": "/tmp/elsewhere.zip"}})
    assert "agent.model" in _skipped(plan) and plan.writes == []


def test_the_learned_policy_waits_for_a_model(env):
    plan = _plan(env, {"agent": {"policy": "learned", "algorithm": "PPO"}})
    assert _names(plan.apply) == ["agent.algorithm"]
    assert [w["item"] for w in plan.was_on] == ["learned-policy"]
    (env / "agent" / "model-ppo.zip").write_bytes(b"weights")
    plan = _plan(env, {"agent": {"policy": "learned", "algorithm": "PPO"}})
    assert set(_names(plan.apply)) == {"agent.algorithm", "agent.policy"}
    assert plan.was_on == []


def test_an_unknown_algorithm_is_refused(env):
    plan = _plan(env, {"agent": {"algorithm": "os.system"}})
    assert "agent.algorithm" in _skipped(plan) and plan.writes == []


def test_a_dict_option_comes_back_as_its_sub_table(env):
    plan = _plan(env, {"plugins": {"eink-ws27": {
        "voices": {"happy": "Hello there", "bored": ["Hm", "Meh"]}}}})
    ctl.write_plan(plan)
    voices = _config(env)["plugins"]["eink-ws27"]["voices"]
    assert voices == {"happy": "Hello there", "bored": ["Hm", "Meh"]}


def test_renames_apply_before_the_checks(env, monkeypatch):
    monkeypatch.setattr(ctl, "SETTINGS_RENAMES", {("agent", "old_seconds"): ("agent", "decision_seconds")})
    plan = _plan(env, {"agent": {"old_seconds": 50}})
    assert _names(plan.apply) == ["agent.decision_seconds"]


def test_every_shipped_core_key_is_known_to_the_import(env):
    """A drift guard: a new key in the shipped config.toml must be routed (set,
    gated or deliberately refused) rather than read as unknown."""
    with open(SHIPPED, "rb") as handle:
        shipped = tomllib.load(handle)
    shipped.pop("plugins")
    plan = ctl.plan_import(_file(shipped), "terminal")
    unknown = [s["name"] for s in plan.skip if "release knows" in s["reason"]]
    assert unknown == []


# -- the dashboard login, all or nothing ---------------------------------------

def test_a_complete_basic_login_comes_back(env):
    plan = _plan(env, {"web": {"auth": "basic", "username": "operator", "password": SECRET,
                               "tls_port": 9443}})
    assert plan.skip == []
    ctl.write_plan(plan)
    web = _config(env)["web"]
    assert (web["auth"], web["username"], web["password"], web["tls_port"]) == (
        "basic", "operator", SECRET, 9443)
    assert {"name": "web.password", "secret": True, "show": ""} in plan.apply


@pytest.mark.parametrize("group", [
    {"auth": "basic", "username": "operator"},           # no password: exported without secrets
    {"auth": "token"},
    {"auth": "basic", "username": "operator", "password": SECRET, "port": 8443},  # = tls_port
    {"auth": "basic", "username": "operator", "password": SECRET, "bind": "192.0.2.5"},
    {"auth": "basic", "username": "operator", "password": SECRET, "bind": "loopback"},
    {"auth": "open"},
    {"port": 0},
    {"port": True},
])
def test_an_incomplete_login_leaves_the_image_login(env, group):
    plan = _plan(env, {"web": group})
    assert set(_skipped(plan)) == {"web." + k for k in group}
    assert plan.writes == []


def test_a_system_login_account_must_exist(env, monkeypatch):
    monkeypatch.setattr(ctl, "auth_account_ok", lambda name: name == "pi")
    assert _plan(env, {"web": {"auth": "system", "username": "pi"}}).skip == []
    plan = _plan(env, {"web": {"auth": "system", "username": "nobody-here"}})
    assert set(_skipped(plan)) == {"web.auth", "web.username"}


def test_https_off_needs_the_terminal_and_a_yes(env):
    boot = _plan(env, {"web": {"tls": "off", "tls_port": 9443}}, channel="boot")
    assert set(_skipped(boot)) == {"web.tls"} and _names(boot.apply) == ["web.tls_port"]
    terminal = _plan(env, {"web": {"tls": "off"}})
    assert [c["kind"] for c in terminal.confirm] == ["tls_off"] and terminal.writes == []
    confirmed = _plan(env, {"web": {"tls": "off"}}, confirm={"tls_off": True})
    assert _names(confirmed.apply) == ["web.tls"]


# -- where updates come from ---------------------------------------------------

def test_a_private_update_source_needs_the_terminal_and_a_yes(env):
    body = {"plugins": {"updates": {"host": "https://git.example.com", "repo": "me/kestrel",
                                    "beta": True}}}
    boot = _plan(env, body, channel="boot")
    assert set(_skipped(boot)) == {"plugins.updates.host", "plugins.updates.repo"}
    assert _names(boot.apply) == ["plugins.updates.beta"]
    terminal = _plan(env, body)
    assert [c["kind"] for c in terminal.confirm] == ["update_source"]
    assert "git.example.com" in terminal.confirm[0]["detail"]
    confirmed = _plan(env, body, confirm={"update_source": True})
    assert set(_names(confirmed.apply)) == {"plugins.updates.host", "plugins.updates.repo",
                                            "plugins.updates.beta"}


def test_the_default_update_source_needs_no_question(env):
    plan = _plan(env, {"plugins": {"updates": {"host": "https://git.3ntropy.io"}}}, channel="boot")
    assert plan.skip == [] and plan.confirm == []


# -- the dashboard channel sets only what its pages can ------------------------

def test_the_web_channel_sets_only_what_the_pages_can(env):
    plan = _plan(env, {
        "capture": {"scan": {"mode": "autohunt"}, "whitelist": ["My Network"],
                    "angryoxide": {"extra_args": ["--notransmit"]}},
        "agent": {"algorithm": "PPO", "explore_rate": 0.1},
        "web": {"auth": "basic", "username": "operator", "password": SECRET},
        "plugins": {"wpa-sec": {"api_key": SECRET},
                    "updates": {"beta": True},
                    "eink-ws27": {"face_pack": "kestrel", "voices": {"happy": "Hi"}},
                    "memtemp": {"enabled": True}}}, channel="web")
    assert set(_names(plan.apply)) == {"capture.scan.mode", "plugins.wpa-sec.api_key",
                                       "plugins.memtemp.enabled"}
    assert plan.whitelist_added == 1
    assert set(_skipped(plan)) == {
        "capture.angryoxide.extra_args", "agent.algorithm", "agent.explore_rate",
        "web.auth", "web.username", "web.password", "plugins.updates.beta",
        "plugins.eink-ws27.face_pack", "plugins.eink-ws27.voices"}


def test_the_web_channel_can_set_every_settings_page_key(env):
    """Drift: the upload may set exactly CONFIG_SETTABLE among core keys."""
    with open(SHIPPED, "rb") as handle:
        shipped = tomllib.load(handle)
    body = {}
    for dotted in ctl.CONFIG_SETTABLE:
        table, key = dotted.rsplit(".", 1)
        node = shipped
        for part in table.split("."):
            node = node[part]
        target = body
        for part in table.split("."):
            target = target.setdefault(part, {})
        target[key] = node[key]
    plan = ctl.plan_import(_file(body), "web")
    assert plan.skip == []
    assert set(_names(plan.apply)) == set(ctl.CONFIG_SETTABLE)
    for dotted in ctl.TERMINAL_SETTABLE:
        assert dotted not in ctl.CONFIG_SETTABLE


# -- writing: at once or not at all --------------------------------------------

def test_a_failed_write_leaves_the_config_byte_identical(env):
    before = open(_live(env), "rb").read()
    plan = _plan(env, {"capture": {"scan": {"mode": "autohunt"}, "whitelist": ["My Network"]}})
    plan.writes.append(("capture", "bad key!", "1"))
    with pytest.raises(cs.ConfigSetError):
        ctl.write_plan(plan)
    assert open(_live(env), "rb").read() == before


def test_the_report_and_the_log_never_hold_a_value(env, capsys):
    plan = _plan(env, {"plugins": {"wpa-sec": {"api_key": SECRET}},
                       "capture": {"interface": "wlan7-placeholder"}})
    ctl._finish_import(plan)
    report = ctl.read_import_report()
    text = json.dumps(report)
    assert SECRET not in text and "wlan7-placeholder" not in text
    assert "plugins.wpa-sec.api_key(secret)" in report["applied"]
    err = capsys.readouterr().err
    assert "api_key(secret)" in err and SECRET not in err and "wlan7-placeholder" not in err
    path = os.path.join(ctl.IMPORT_DIR, "report.json")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o644
    assert stat.S_IMODE(os.stat(ctl.IMPORT_DIR).st_mode) == 0o755


# -- the boot partition file ---------------------------------------------------

def test_the_boot_file_is_moved_off_the_card_and_applied(env):
    boot = env / "boot" / "kestrel-settings.toml"
    _write_file(boot, _file({"capture": {"enabled": True, "scan": {"mode": "autohunt"}},
                             "plugins": {"wpa-sec": {"api_key": SECRET}}}))
    assert ctl.main(["plugins-ctl", "import-settings", "--boot", str(boot)]) == 0
    assert not boot.exists()
    assert not os.path.exists(ctl._staged_path())
    config = _config(env)
    assert config["capture"]["scan"]["mode"] == "autohunt"
    assert config["capture"]["enabled"] is False
    report = ctl.read_import_report()
    assert report["channel"] == "boot" and report["outcome"] == "applied"
    assert [w["item"] for w in report["was_on"]] == ["capture"]
    assert ctl.pending_items() == [{"item": "capture", "hint": ""}]


def test_a_refused_boot_file_is_kept_root_only_until_retried(env, capsys):
    boot = env / "boot" / "kestrel-settings.toml"
    _write_file(boot, _file({"capture": {"scan": {"mode": "autohunt"}}}, from_version="1.0.16"))
    before = open(_live(env), "rb").read()
    assert ctl.cmd_import_boot(str(boot)) == 0
    assert not boot.exists()
    staged = ctl._staged_path()
    assert stat.S_IMODE(os.stat(staged).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(staged)).st_mode) == 0o700
    assert open(_live(env), "rb").read() == before
    report = ctl.read_import_report()
    assert report["outcome"] == "refused" and report["staged"] is True
    assert "newer than this device" in report["reason"]
    # Updated to the release that wrote it, the retry goes through.
    (env / "version").write_text("1.0.16\n")
    assert ctl.cmd_import_terminal(None, yes=True, retry=True) == 0
    assert not os.path.exists(staged)
    assert _config(env)["capture"]["scan"]["mode"] == "autohunt"


def test_discard_deletes_the_kept_file(env):
    boot = env / "boot" / "kestrel-settings.toml"
    boot.write_text("not = [valid\n")
    ctl.cmd_import_boot(str(boot))
    assert os.path.exists(ctl._staged_path())
    assert ctl.cmd_import_discard() == 0
    assert not os.path.exists(ctl._staged_path())
    assert ctl.read_import_report()["outcome"] == "discarded"


def test_an_oversized_boot_file_is_removed_and_refused(env):
    boot = env / "boot" / "kestrel-settings.toml"
    boot.write_bytes(b"#" * (ctl.MAX_REQUEST + 10))
    assert ctl.cmd_import_boot(str(boot)) == 0
    assert not boot.exists() and not os.path.exists(ctl._staged_path())
    assert ctl.read_import_report()["outcome"] == "refused"


def test_no_boot_file_does_nothing(env):
    assert ctl.cmd_import_boot(str(env / "boot" / "kestrel-settings.toml")) == 0
    assert ctl.read_import_report() is None


def test_a_linked_settings_file_is_refused(env, tmp_path):
    real = _write_file(tmp_path / "real.toml", _file({}))
    link = tmp_path / "link.toml"
    link.symlink_to(real)
    with pytest.raises(ctl.ImportRefused, match="can't open"):
        ctl.read_settings_file(str(link))


# -- the terminal command ------------------------------------------------------

def test_the_terminal_import_shows_the_plan_and_needs_a_yes(env, tmp_path, capsys, monkeypatch):
    path = _write_file(tmp_path / "s.toml", _file({
        "capture": {"scan": {"mode": "autohunt"}},
        "plugins": {"wpa-sec": {"enabled": True, "api_key": SECRET}}}))
    monkeypatch.setattr(os, "isatty", lambda fd: False)
    before = open(_live(env), "rb").read()
    assert ctl.main(["plugins-ctl", "import-settings", path, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "capture.scan.mode = \"autohunt\"" in out
    assert "plugins.wpa-sec.api_key = (secret, not shown)" in out and SECRET not in out
    assert "the wpa-sec plugin" in out
    assert ctl.main(["plugins-ctl", "import-settings", path]) == 1  # no tty, no --yes
    assert open(_live(env), "rb").read() == before
    assert ctl.main(["plugins-ctl", "import-settings", path, "--yes"]) == 0
    assert _config(env)["capture"]["scan"]["mode"] == "autohunt"


def test_status_lists_what_is_still_off(env, capsys):
    plan = _plan(env, {"capture": {"enabled": True}, "plugins": {"census": {"enabled": True}}})
    ctl._finish_import(plan)
    cs.set_value(_live(env), "plugins.census", "enabled", "true")
    assert [p["item"] for p in ctl.pending_items()] == ["capture"]
    ctl.cmd_import_status()
    out = capsys.readouterr().out
    assert "Still off" in out and "capture" in out


# -- installed and ordered -----------------------------------------------------

def test_the_boot_unit_runs_before_the_services_and_only_with_a_file():
    with open(os.path.join(FILES, "systemd", "kestrel-settings-provision.service")) as handle:
        unit = handle.read()
    before = [line for line in unit.splitlines() if line.startswith("Before=")][0]
    for service in ("kestrel-daemon.service", "kestrel-capture.service", "kestrel-agent.service"):
        assert service in before
    assert "ConditionPathExists=/boot/firmware/kestrel-settings.toml" in unit
    assert "ExecStart=/usr/local/lib/kestrel/settings-provision" in unit


def test_the_boot_script_is_installed_and_its_unit_enabled():
    assert ("settings-provision.sh", "settings-provision", 0o755) in ua.LIB_SCRIPTS
    with open(os.path.join(REPO, "builder", "config.yml")) as handle:
        playbook = handle.read()
    assert "src: settings-provision.sh, dest: settings-provision" in playbook
    assert "name: kestrel-settings-provision.service" in playbook


# -- the dashboard's targets (settings-import, settings-finish) ------------------

def _web(env, body, dry_run):
    return ctl.apply_change({"target": "settings-import", "data": _file(body),
                             "dry_run": dry_run})


def test_the_dashboard_preview_writes_nothing_and_never_returns_a_secret(env):
    before = open(_live(env), "rb").read()
    reply = _web(env, {"capture": {"scan": {"mode": "autohunt"}, "enabled": True},
                       "plugins": {"wpa-sec": {"api_key": SECRET, "enabled": True}}}, True)
    assert reply["ok"] and not reply.get("settings_changed")
    assert open(_live(env), "rb").read() == before
    assert SECRET not in json.dumps(reply)
    shown = {a["name"]: a for a in reply["plan"]["apply"]}
    assert shown["plugins.wpa-sec.api_key"]["secret"] and shown["plugins.wpa-sec.api_key"]["show"] == ""
    assert shown["capture.scan.mode"]["show"] == '"autohunt"'
    assert [w["item"] for w in reply["plan"]["was_on"]] == ["capture", "plugin:wpa-sec"]
    assert not os.path.exists(os.path.join(ctl.IMPORT_DIR, "report.json"))


def test_the_dashboard_apply_plans_again_on_the_web_channel(env):
    reply = _web(env, {"capture": {"scan": {"mode": "autohunt"}},
                       "plugins": {"updates": {"beta": True}},
                       "web": {"auth": "basic", "username": "operator", "password": SECRET}},
                 False)
    assert reply["ok"] and reply["settings_changed"] == ["capture.scan"]
    config = _config(env)
    assert config["capture"]["scan"]["mode"] == "autohunt"
    assert config["web"]["auth"] == "system"          # the login is terminal only
    assert ctl.plugin_table(config, "updates").get("beta", False) is False  # root_only
    report = ctl.read_import_report()
    assert report["channel"] == "web" and report["id"] == reply["report_id"]
    assert SECRET not in json.dumps(report)


def test_the_dashboard_import_needs_the_web_controls_and_a_good_request(env):
    assert ctl.apply_change({"target": "settings-import", "data": "not a dict",
                             "dry_run": True})["error"] == "bad request"
    assert ctl.apply_change({"target": "settings-import", "data": _file({}),
                             "dry_run": "yes"})["error"] == "bad request"
    assert "Not imported" in ctl.apply_change(
        {"target": "settings-import", "data": {"capture": {}}, "dry_run": True})["error"]
    cs.set_value(_live(env), "web", "auth", '"none"')
    reply = _web(env, {"capture": {"scan": {"mode": "autohunt"}}}, False)
    assert not reply["ok"] and "controls are off" in reply["error"]


def test_the_dashboard_web_restart_waits_for_the_reply(env, monkeypatch):
    calls = []
    monkeypatch.setattr(ctl, "restart_daemon", lambda: calls.append("daemon"))
    monkeypatch.setattr(ctl, "restart_after_import",
                        lambda changed, daemon=True: calls.append(("units", daemon)))
    monkeypatch.setattr(ctl, "apply_change", lambda change: {
        "ok": True, "settings_changed": ["capture.scan"]})
    monkeypatch.setattr(ctl.sys, "stdin", type("S", (), {"buffer": __import__("io").BytesIO(b"{}")})())
    ctl.cmd_apply()
    assert calls == [("units", False), "daemon"]


def _finish_env(env, monkeypatch, body):
    ctl._finish_import(_plan(env, body))
    sent = []

    def capture(change):
        sent.append(dict(change))
        if not os.path.exists(ctl.ACK_FILE) and change.get("ack") is not True:
            return {"ok": False, "need_ack": True, "error": "confirm"}
        open(ctl.ACK_FILE, "w").close()
        cs.set_value(_live(env), "capture", "enabled", "true")
        return {"ok": True, "restart": False}

    def agent(change):
        sent.append(dict(change))
        return {"ok": True, "restart": False}

    monkeypatch.setattr(ctl, "apply_capture", capture)
    monkeypatch.setattr(ctl, "apply_agent", agent)
    return sent


def test_turning_items_back_on_goes_through_each_items_own_check(env, monkeypatch):
    sent = _finish_env(env, monkeypatch, {
        "capture": {"enabled": True}, "agent": {"enabled": True},
        "plugins": {"census": {"enabled": True}}})
    reply = ctl.apply_change({"target": "settings-finish", "ack": True,
                              "items": ["agent", "plugin:census", "capture",
                                        "plugin:memtemp", "power"]})
    assert reply["ok"]
    assert [r["item"] for r in reply["results"]] == ["capture", "plugin:census", "agent"]
    assert all(r["ok"] for r in reply["results"])
    assert sent[0] == {"target": "capture", "enabled": True, "ack": True}
    assert sent[1] == {"target": "agent", "enabled": True}
    assert ctl.plugin_table(_config(env), "census")["enabled"] is True
    assert reply["restart"] is True   # once, for the plugin


def test_turning_items_back_on_never_acknowledges_by_itself(env, monkeypatch):
    sent = _finish_env(env, monkeypatch, {"capture": {"enabled": True},
                                          "plugins": {"census": {"enabled": True}}})
    reply = ctl.apply_change({"target": "settings-finish",
                              "items": ["capture", "plugin:census"]})
    assert [(r["item"], r["ok"], r["need_ack"]) for r in reply["results"]] == [
        ("capture", False, True), ("plugin:census", False, True)]
    assert "ack" not in sent[0]
    assert not os.path.exists(ctl.ACK_FILE)
    assert ctl.plugin_table(_config(env), "census").get("enabled", False) is False
    assert reply["restart"] is False


def test_only_items_still_off_from_roots_report_are_turned_on(env, monkeypatch):
    sent = _finish_env(env, monkeypatch, {"plugins": {"census": {"enabled": True}}})
    reply = ctl.apply_change({"target": "settings-finish", "ack": True,
                              "items": ["capture", "agent", "plugin:wpa-sec"]})
    assert reply["results"] == [] and sent == []
    assert ctl.apply_change({"target": "settings-finish", "items": "capture"})["error"] == "bad request"
    assert ctl.apply_change({"target": "settings-finish", "items": [],
                             "ack": "yes"})["error"] == "bad request"


def test_the_learned_policy_is_turned_on_only_with_a_model(env, monkeypatch):
    sent = _finish_env(env, monkeypatch, {"agent": {"policy": "learned"}})
    reply = ctl.apply_change({"target": "settings-finish", "items": ["learned-policy"]})
    (result,) = reply["results"]
    assert not result["ok"] and result["error"] and sent == []
    monkeypatch.setattr(ctl, "has_agent_model", lambda algorithm: True)
    reply = ctl.apply_change({"target": "settings-finish", "items": ["learned-policy"]})
    assert reply["results"][0]["ok"] and sent == [{"target": "agent", "policy": "learned"}]


def test_the_dashboard_card_and_root_agree_on_what_is_still_off(env):
    import sys
    sys.path.insert(0, os.path.join(FILES, "kestrel_pi"))
    from kestrel_pi import settingsimport

    plan = _plan(env, {"capture": {"enabled": True}, "agent": {"enabled": True,
                                                               "policy": "learned"},
                       "plugins": {"census": {"enabled": True}, "wpa-sec": {"enabled": True}}})
    ctl._finish_import(plan)
    report = ctl.read_import_report()
    for table, key in (("plugins.census", "enabled"), ("agent", "enabled")):
        cs.set_value(_live(env), table, key, "true")
        config = _config(env)
        assert ([p["item"] for p in settingsimport.pending(report, config)]
                == [p["item"] for p in ctl.pending_items(report, config)])
