"""Status-page rendering and the management-interface bind/rebind.

These exercise the two pieces that have no Flask/werkzeug dependency: the pure
``_render_status`` HTML builder (whose inline CSS once 500'd the page by going
through ``str.format``) and ``WebServer`` with an injected server factory (so
the bind/rebind logic is tested without opening real sockets)."""

import io
import logging
import subprocess
import threading
import time
import types

import pytest

from kestrel_pi import web

LOG = logging.getLogger("test-web")


def _status(plugins):
    return {
        "version": "0.3.0",
        "epoch": 2,
        "connectivity": {"online": False, "paths": ["wlan0"]},
        "capture": {"store": "/var/lib/kestrel/capture", "hashline_files": 47,
                    "networks": 12, "access_points": 19,
                    "handshakes": 240},
        "plugins": plugins,
    }


# -- _render_environment: the "what's in range" card ---------------------
def test_environment_unknown_when_capture_off():
    html = web._render_environment(None)
    assert "Environment" in html
    assert "Unknown" in html and "enable capture to scan" in html
    # no misleading "0" and no density bar in this state
    assert 'class="bar"' not in html


def test_environment_scanning_before_first_reading():
    html = web._render_environment({"available": False})
    assert "Scanning the area" in html
    # A real ellipsis, not an HTML entity: _srow escapes its meta, so a literal
    # "&hellip;" would double-escape to "&amp;hellip;" and show as raw text.
    assert "…" in html
    assert "hellip" not in html
    assert 'class="bar"' not in html


def test_environment_available_shows_density_count_bar_and_yield():
    env = {"available": True, "label": "Moderate", "radios_recent": 23,
           "window_s": 300, "level": 2, "bar_pct": 38, "data_age_s": 12,
           "caught_session": 5, "handshakes_session": 8}
    html = web._render_environment(env)
    assert "Moderate" in html and "23 radios nearby" in html
    # fresh data (age <= 90s) reads "in the last <window>", not "as of N ago"
    assert "in the last 5 min" in html and "as of" not in html
    assert 'class="bar"' in html and "width:38%" in html
    # the session yield is a plain count, never "caught X of ~Y", and spelled
    # out so the two numbers are unambiguous
    assert "Caught 5 APs and 8 handshakes" in html
    assert "of ~" not in html


def test_environment_stale_data_reads_as_of_n_ago():
    env = {"available": True, "label": "Quiet", "radios_recent": 2,
           "window_s": 300, "level": 0, "bar_pct": 3, "data_age_s": 300,
           "caught_session": 0, "handshakes_session": 0}
    html = web._render_environment(env)
    assert "2 radios nearby" in html
    assert "as of 5 min ago" in html


def test_environment_singular_radio_and_handshake():
    env = {"available": True, "label": "Light", "radios_recent": 1,
           "window_s": 300, "level": 1, "bar_pct": 3, "data_age_s": 5,
           "caught_session": 1, "handshakes_session": 1}
    html = web._render_environment(env)
    assert "1 radio nearby" in html          # not "radios"
    # the yield pluralizes both nouns independently
    assert "Caught 1 AP and 1 handshake" in html
    assert "1 APs" not in html and "1 handshakes" not in html


def test_environment_card_is_on_the_dashboard():
    status = _status([])
    status["environment"] = {"available": True, "label": "Moderate",
                             "radios_recent": 12, "window_s": 300,
                             "level": 2, "bar_pct": 20, "data_age_s": 8,
                             "caught_session": 2, "handshakes_session": 2}
    html = web._render_status(status)
    assert "12 radios nearby" in html


# -- _render_status: the dashboard ---------------------------------------
def test_status_page_renders_with_css_and_no_plugins():
    html = web._render_status(_status([]))
    assert "<!doctype html>" in html
    # The inline CSS carries literal braces; it must survive rendering. This is
    # exactly the case that used to raise KeyError: 'font-family' and 500 the page.
    assert "font-family:system-ui" in html and "sans-serif" in html
    # The dashboard shows the status card and a link to the plugins page; the
    # plugin table itself lives on /plugins now, not here.
    assert 'class="card"' in html and 'class="srow"' in html
    assert 'class="navcard"' in html and 'href="/plugins"' in html
    assert "no plugins loaded" not in html
    # Mobile: viewport, a dark palette, and the responsive @media block present.
    assert "width=device-width" in html
    assert "prefers-color-scheme:dark" in html
    assert "@media(max-width:40em)" in html


def test_dashboard_labels_the_plugin_host_not_daemon():
    # The version pill used to read a cryptic "daemon"; it now says what it is.
    html = web._render_status(_status([]))
    assert "plugin host" in html
    assert "<b>daemon</b>" not in html


def test_dashboard_shows_the_release_version_or_a_dev_build():
    release = web._render_status(dict(_status([]), version="1.0.11-beta.2"))
    assert "plugin host &middot; v1.0.11-beta.2" in release
    dev = web._render_status(dict(_status([]), version="master"))
    assert "plugin host &middot; dev build (master)" in dev


def test_dashboard_shows_internet_and_capture_rows():
    html = web._render_status(dict(
        _status([]),
        connectivity={"online": True, "paths": ["bnep0", "wlan0"]},
        capture={"store": "/x", "hashline_files": 3, "state": "running"},
    ))
    assert "Internet" in html and "Online" in html and "bnep0, wlan0" in html
    assert "Capture" in html and "Running" in html and "3 capture file(s)" in html


def test_dashboard_shows_management_addresses():
    # The address disclosure lists each management interface's IP (or "not
    # connected"); it never lists the capture dongle (not passed here).
    html = web._render_status(
        _status([]), addresses=[("bnep0", "172.26.0.1"), ("wlan0", None)])
    assert 'class="addrs"' in html and "Network addresses" in html
    assert "bnep0" in html and "172.26.0.1" in html
    assert "wlan0" in html and "not connected" in html


def test_dashboard_omits_address_disclosure_when_not_provided():
    assert 'class="addrs"' not in web._render_status(_status([]))


def test_management_addresses_maps_each_interface(monkeypatch):
    ips = {"bnep0": "172.26.0.1", "wlan0": None}
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: ips.get(iface))
    assert web.management_addresses(interfaces=("bnep0", "wlan0")) == [
        ("bnep0", "172.26.0.1"), ("wlan0", None)]


def test_option_field_renders_help_and_default_hints():
    # An option spec with a "help" string shows a hint about valid entries, and
    # the default is still shown; both guide the operator on the settings page.
    spec = {"type": "str", "default": "RecurrentPPO,PPO,DQN,QR-DQN",
            "help": "Comma-separated, case-sensitive. Any of: "
                    "RecurrentPPO, PPO, DQN, QR-DQN. The algorithm the agent "
                    "runs is always trained, first, even when it isn't listed."}
    html = web._option_field("algorithms", spec, {}, set(), False)
    assert "Comma-separated, case-sensitive" in html
    assert "default: RecurrentPPO,PPO,DQN,QR-DQN" in html



def test_root_only_option_is_shown_read_only_with_the_terminal_command():
    spec = {"type": "str", "default": "https://forge.example.org", "root_only": True}
    html = web._option_field("host", spec, {}, set(), False, plugin="updates")
    assert "<input" not in html and 'name="opt-host"' not in html
    assert "https://forge.example.org" in html
    assert "sudo kestrel plugins enable updates --set host=..." in html


def test_root_only_secret_is_never_shown():
    spec = {"type": "str", "default": "", "secret": True, "root_only": True}
    html = web._option_field("token", spec, {"token": "SECRETVALUE"}, set(), False,
                             plugin="updates")
    assert "SECRETVALUE" not in html and "<input" not in html
    assert ": set</div>" in html


def test_an_option_with_choices_is_a_dropdown():
    spec = {"type": "str", "default": "v4", "choices": ["v4", "v3", "<v2>"],
            "help": "The panel revision."}
    html = web._option_field("variant", spec, {"variant": "v3"}, set(), False)
    assert '<select id="f-variant" name="opt-variant">' in html
    assert '<option value="v3" selected>v3</option>' in html
    assert '<option value="v4">v4</option>' in html
    assert "&lt;v2&gt;" in html and "<v2>" not in html          # escaped
    assert "<input" not in html and "The panel revision." in html
    rot = web._option_field("rotation", {"type": "int", "default": 0, "choices": [0, 180]},
                            {}, set(), True)
    assert '<option value="0" selected>0</option>' in rot and " disabled>" in rot


def test_a_stored_value_outside_the_choices_asks_for_one():
    spec = {"type": "str", "default": "v4", "choices": ["v4", "v3"]}
    html = web._option_field("variant", spec, {"variant": "V3"}, set(), False)
    assert " selected" not in html
    assert "V3 is not one of the choices: pick one." in html


def test_build_change_sends_an_int_choice_as_a_number():
    class _Rec:
        name = "panel"

        class cls:
            __options__ = {"rotation": {"type": "int", "default": 0, "choices": [0, 180]},
                           "variant": {"type": "str", "default": "v4",
                                       "choices": ["v4", "v3"]}}

    class _Daemon:
        config = {"plugins": {"panel": {"enabled": True}}}

    change = web.build_change(_Daemon(), _Rec(), {"opt-rotation": "180",
                                                  "opt-variant": "v4"})
    assert change == {"plugin": "panel", "set": {"rotation": 180}}


def test_build_change_never_sends_a_root_only_option():
    class _Rec:
        name = "updates"

        class cls:
            __options__ = {
                "host": {"type": "str", "default": "https://a.example", "root_only": True},
                "beta": {"type": "bool", "default": False},
            }

    class _Daemon:
        config = {"plugins": {"updates": {"enabled": True}}}

    change = web.build_change(_Daemon(), _Rec(), {
        "opt-host": "https://evil.example", "bool-beta": "1", "opt-beta": "on"})
    assert change == {"plugin": "updates", "set": {"beta": True}}

def test_dashboard_nav_card_counts_enabled_plugins():
    control = {"ready": True, "csrf": "t", "qs": "",
               "enabled": {"gps": True, "wigle": False}, "acked": True}
    html = web._render_status(_status([
        {"name": "gps", "state": "loaded", "target_api": 1, "capabilities": [],
         "capability_violations": [], "reason": "", "note": "", "last_error": ""},
        {"name": "wigle", "state": "disabled", "target_api": 1, "capabilities": [],
         "capability_violations": [], "reason": "", "note": "", "last_error": ""},
    ]), control)
    assert "1 of 2 enabled" in html


def _ctl():
    return {"ready": True, "csrf": "t", "qs": "", "enabled": {}, "acked": True}


def test_bt_pair_control_shows_when_no_phone_is_paired():
    # No bluetooth key (or paired False) => unpaired => the discreet re-pair
    # control shows and posts to /bt-pair.
    html = web._render_status(_status([]), _ctl())
    assert 'class="btpair"' in html and 'action="/bt-pair"' in html
    assert "pair over Bluetooth" in html


def test_bt_pair_control_hidden_when_a_phone_is_paired():
    status = dict(_status([]), bluetooth={"paired": True})
    html = web._render_status(status, _ctl())
    assert 'class="btpair"' not in html and "/bt-pair" not in html


def test_bt_pair_control_hidden_when_controls_are_off():
    # Read-only dashboard (no control / auth off): no actionable re-pair button.
    assert 'class="btpair"' not in web._render_status(_status([]))
    off = {"ready": False, "csrf": "t", "qs": "", "enabled": {}}
    assert 'class="btpair"' not in web._render_status(_status([]), off)


# -- the AI Agent nav card and /agent page -------------------------------
def _with_agent(agent=None, widgets=None):
    s = _status([])
    s["agent"] = agent or {"enabled": False, "algorithm": "RecurrentPPO",
                           "policy": "baseline", "service": "inactive",
                           "status": None}
    if widgets is not None:
        s["widgets"] = widgets
    return s


def test_dashboard_has_ai_agent_nav_card_not_an_inline_form():
    html = web._render_status(_with_agent(), _ctl())
    # A compact nav card linking to /agent, like the Plugins card - not the old
    # inline control form on the dashboard.
    assert 'href="/agent"' in html and "AI Agent" in html
    assert 'class="agentform"' not in html
    # Disabled agent reads "Off".
    assert "Off" in html


def test_ai_agent_nav_card_summarizes_enabled_state():
    s = _with_agent({"enabled": True, "algorithm": "DQN", "policy": "learned",
                     "service": "active", "status": None})
    html = web._render_status(s, _ctl())
    assert "AI Agent" in html and "On" in html and "learned" in html and "DQN" in html


def test_ai_agent_nav_card_shows_training():
    s = _with_agent({"enabled": True, "algorithm": "PPO", "policy": "learned",
                     "service": "active", "status": {"training": True}})
    html = web._render_status(s, _ctl())
    assert "training" in html.lower()


def test_dashboard_grid_omits_the_agent_readout_card():
    # The agent's own readout card is in status["widgets"] but must not appear in
    # the dashboard widget grid (it lives on /agent now).
    s = _with_agent(widgets={web.AGENT_CARD_NAME: [
        {"name": "state", "label": "State", "value": "running", "kind": "text"}]})
    html = web._render_status(s, _ctl())
    assert 'data-plugin="' + web.AGENT_CARD_NAME + '"' not in html


def test_agent_page_renders_policy_radios_and_hides_algorithm_under_baseline():
    html = web._render_agent(_with_agent(), _ctl())
    assert "<h1>AI agent</h1>" in html
    # Policy is a radio group (two choices), not a dropdown.
    assert 'type="radio"' in html and 'name="policy"' in html
    assert 'value="baseline"' in html and 'value="learned"' in html
    # Algorithm field present but hidden by default under baseline; a tiny script
    # reveals it for "learned".
    assert 'id="agent-algo"' in html and " hidden>" in html
    assert 'name="algorithm"' in html
    assert "addEventListener('change'" in html


def test_agent_page_shows_algorithm_when_policy_is_learned():
    s = _with_agent({"enabled": True, "algorithm": "PPO", "policy": "learned",
                     "service": "active", "status": None})
    html = web._render_agent(s, _ctl())
    # The algorithm wrapper is rendered without the hidden attribute when the
    # current policy is learned (baseline renders it with ` hidden`).
    assert 'class="agent-algo" id="agent-algo">' in html
    assert 'class="agent-algo" id="agent-algo" hidden>' not in html


def test_agent_page_is_read_only_without_web_auth():
    off = {"ready": False, "csrf": "t", "qs": "", "enabled": {}}
    html = web._render_agent(_with_agent(), off)
    assert 'class="agentform"' not in html
    assert "read-only" in html.lower() or "log in" in html.lower()


def test_agent_page_shows_the_readout_card():
    s = _with_agent(widgets={web.AGENT_CARD_NAME: [
        {"name": "state", "label": "State", "value": "running", "kind": "text"}]})
    html = web._render_agent(s, _ctl())
    assert web.AGENT_CARD_NAME in html and "running" in html


def test_agent_page_auto_refreshes_while_the_agent_is_starting():
    # Just enabled: enabled in config but the agent process hasn't published a
    # readout yet. The page shows a "starting" note and refreshes itself so it
    # flips to the dashboard once the readout lands - no manual navigation.
    s = _with_agent({"enabled": True, "algorithm": "DQN", "policy": "learned",
                     "service": "activating", "status": None})
    html = web._render_agent(s, _ctl())
    assert "starting up" in html
    assert "location.reload()" in html


def test_agent_page_with_a_readout_does_not_auto_refresh():
    # Once the readout is present the page is static (it carries the control
    # form), so it must not reload under the user.
    s = _with_agent({"enabled": True, "algorithm": "DQN", "policy": "learned",
                     "service": "active", "status": {"state": "running"}},
                    widgets={web.AGENT_CARD_NAME: [
                        {"name": "state", "label": "State", "value": "running",
                         "kind": "text"}]})
    html = web._render_agent(s, _ctl())
    assert "location.reload()" not in html


def test_agent_page_disabled_without_a_readout_does_not_auto_refresh():
    # Disabled and never run: the "enable it below" prompt, no auto-refresh.
    html = web._render_agent(_with_agent(), _ctl())
    assert "has not run yet" in html
    assert "location.reload()" not in html


def test_agent_page_shows_a_clickable_train_button_when_ready():
    s = _with_agent({"enabled": True, "algorithm": "DQN", "policy": "learned",
                     "service": "active",
                     "status": {"training": False, "can_train": True,
                                "train_blocked": ""}})
    html = web._render_agent(s, _ctl())
    assert 'value="train"' in html and "Train now" in html
    assert "disabled>Train now" not in html        # enabled, clickable


def test_agent_page_train_button_disabled_with_reason_when_not_ready():
    s = _with_agent({"enabled": True, "algorithm": "DQN", "policy": "learned",
                     "service": "active",
                     "status": {"training": False, "can_train": False,
                                "train_blocked": "no episode data yet"}})
    html = web._render_agent(s, _ctl())
    assert "disabled>Train now" in html
    assert "no episode data yet" in html


def test_agent_page_train_button_shows_in_progress_while_training():
    s = _with_agent({"enabled": True, "algorithm": "DQN", "policy": "learned",
                     "service": "active",
                     "status": {"training": True, "can_train": False,
                                "train_blocked": "a training run is already in progress"}})
    html = web._render_agent(s, _ctl())
    assert 'value="train"' in html and "Training" in html and "disabled" in html


def test_agent_page_has_no_train_button_when_the_agent_is_off():
    # The agent process only runs while enabled, so there's nothing to pick up a
    # train request; don't offer the button.
    s = _with_agent({"enabled": False, "algorithm": "DQN", "policy": "baseline",
                     "service": "inactive", "status": {"can_train": True}})
    html = web._render_agent(s, _ctl())
    assert 'value="train"' not in html


def test_agent_model_slug_matches_the_package():
    # The /agent page derives the per-algorithm model filename itself (it does
    # not import the agent package); keep that slug in step with the package.
    from kestrel_pi.agent import model_slug
    for algo in ("RecurrentPPO", "PPO", "DQN", "QR-DQN"):
        assert web._agent_model_slug(algo) == model_slug(algo)


def test_agent_has_model_sees_per_algorithm_and_legacy(tmp_path):
    d = str(tmp_path)
    assert web._agent_has_model("DQN", d) is False
    (tmp_path / ("model-" + web._agent_model_slug("DQN") + ".zip")).write_bytes(b"x")
    assert web._agent_has_model("DQN", d) is True
    assert web._agent_has_model("PPO", d) is False
    # A legacy single model counts for the algorithm its sidecar names.
    (tmp_path / "model.zip").write_bytes(b"x")
    (tmp_path / "model.meta.json").write_text('{"algorithm": "PPO"}')
    assert web._agent_has_model("PPO", d) is True
    assert web._agent_has_model("QR-DQN", d) is False


def test_agent_train_confirm_page_warns_and_carries_the_choice():
    html = web._render_agent_train_confirm(_ctl(), "DQN", "learned", "enable")
    assert "Train a model for DQN" in html
    assert 'name="train_ack" value="yes"' in html
    assert 'name="algorithm" value="DQN"' in html
    assert 'name="policy" value="learned"' in html
    assert 'name="action" value="enable"' in html


def test_post_agent_switch_to_untrained_algorithm_confirms_first(monkeypatch, tmp_path):
    # Switching to an algorithm with no trained model shows a confirm page
    # (training will begin) and applies nothing until the user accepts.
    monkeypatch.setattr(web, "_agent_has_model", lambda algo, *a, **k: False)
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    token = _csrf(client.get("/manage/wpa-sec",
                             headers=_basic()).get_data(as_text=True))
    resp = client.post("/agent",
                       data={"csrf": token, "action": "save",
                             "algorithm": "DQN", "policy": "learned"},
                       headers=_basic())
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Train a model for DQN" in body
    assert 'name="train_ack" value="yes"' in body
    assert sent == []                                  # nothing applied yet

    resp2 = client.post("/agent",
                        data={"csrf": token, "action": "save", "algorithm": "DQN",
                              "policy": "learned", "train_ack": "yes"},
                        headers=_basic())
    assert resp2.status_code == 200
    assert sent == [{"target": "agent", "algorithm": "DQN", "policy": "learned"}]


def test_post_agent_switch_to_trained_algorithm_skips_confirm(monkeypatch, tmp_path):
    # Switching to an algorithm that already has a model loads it: no confirm,
    # no training.
    monkeypatch.setattr(web, "_agent_has_model", lambda algo, *a, **k: True)
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    token = _csrf(client.get("/manage/wpa-sec",
                             headers=_basic()).get_data(as_text=True))
    resp = client.post("/agent",
                       data={"csrf": token, "action": "save",
                             "algorithm": "PPO", "policy": "learned"},
                       headers=_basic())
    assert resp.status_code == 200
    assert sent == [{"target": "agent", "algorithm": "PPO", "policy": "learned"}]


def test_post_agent_train_requests_only_the_train_action(monkeypatch, tmp_path):
    # A "Train now" click posts the same form (which also carries algorithm and
    # policy), but it must apply only the train action - never rewrite the
    # policy/algorithm the user is looking at.
    client, sent = _client(monkeypatch, tmp_path, BASIC,
                           replies=[{"ok": True, "changed": ["train"],
                                     "restart": False}])
    token = _csrf(client.get("/manage/wpa-sec",
                             headers=_basic()).get_data(as_text=True))
    resp = client.post("/agent",
                       data={"csrf": token, "action": "train",
                             "algorithm": "DQN", "policy": "learned"},
                       headers=_basic())
    assert resp.status_code == 200
    assert sent == [{"target": "agent", "action": "train"}]


def test_agent_page_renders_on_device_training_radio_default_on():
    html = web._render_agent(_with_agent(), _ctl())
    # A dedicated On/Off control for on-device training, its own Save action.
    assert 'name="train_mode"' in html
    assert 'value="on"' in html and 'value="off"' in html
    assert 'name="action" value="train_mode"' in html
    # No configured train => auto => the On radio is checked by default.
    assert 'value="on" checked' in html
    assert 'value="off" checked' not in html


def test_agent_page_training_radio_reflects_off():
    s = _with_agent({"enabled": True, "algorithm": "RecurrentPPO",
                     "policy": "baseline", "train": "off", "service": "active",
                     "status": None})
    html = web._render_agent(s, _ctl())
    assert 'value="off" checked' in html
    assert 'value="on" checked' not in html


def test_post_agent_training_off_writes_only_the_train_key(monkeypatch, tmp_path):
    # The On-device training radio writes [agent] train via the validated
    # config-set apply; "off" => never train. It touches nothing else.
    client, sent = _client(monkeypatch, tmp_path, BASIC,
                           replies=[{"ok": True, "changed": ["train"],
                                     "restart": True,
                                     "restart_hint": "the agent is restarting."}])
    token = _csrf(client.get("/manage/wpa-sec",
                             headers=_basic()).get_data(as_text=True))
    resp = client.post("/agent",
                       data={"csrf": token, "action": "train_mode",
                             "train_mode": "off"},
                       headers=_basic())
    assert resp.status_code == 200
    assert sent == [{"target": "config-set", "table": "agent",
                     "key": "train", "value": "off"}]


def test_post_agent_training_on_maps_to_auto(monkeypatch, tmp_path):
    # "On" maps to the board-aware default ("auto"), not a forced "idle".
    client, sent = _client(monkeypatch, tmp_path, BASIC,
                           replies=[{"ok": True, "changed": ["train"],
                                     "restart": True}])
    token = _csrf(client.get("/manage/wpa-sec",
                             headers=_basic()).get_data(as_text=True))
    resp = client.post("/agent",
                       data={"csrf": token, "action": "train_mode",
                             "train_mode": "on"},
                       headers=_basic())
    assert resp.status_code == 200
    assert sent == [{"target": "config-set", "table": "agent",
                     "key": "train", "value": "auto"}]


# -- the Whitelist nav card and /whitelist page --------------------------
def test_dashboard_has_whitelist_nav_below_captured_networks():
    s = _status([])
    s["capture"] = dict(s["capture"], whitelist=3)
    html = web._render_status(s, _ctl())
    assert 'href="/whitelist"' in html and "Whitelist" in html
    assert "3 protected AP(s)" in html
    # It sits directly below the Captured networks card.
    assert html.index('href="/networks"') < html.index('href="/whitelist"')


def test_whitelist_nav_reads_none_yet_when_empty():
    html = web._render_status(_status([]), _ctl())   # no whitelist key -> 0
    assert "Whitelist" in html and "none yet" in html


def test_whitelist_page_lists_entries_with_add_and_search():
    html = web._render_whitelist(["HomeWiFi", "AA:BB:CC:DD:EE:FF"], _ctl())
    assert "<h1>Whitelist</h1>" in html
    assert "HomeWiFi" in html and "AA:BB:CC:DD:EE:FF" in html
    # type column distinguishes an ESSID from a BSSID (MAC).
    assert "ESSID" in html and "BSSID" in html
    # an add form (POST, CSRF), a search box, and per-row remove buttons.
    assert 'class="wladd"' in html and 'name="entry"' in html
    assert 'action="/whitelist"' in html and 'name="csrf"' in html
    assert 'class="search"' in html
    assert "Remove" in html


def test_whitelist_page_is_read_only_without_auth():
    off = {"ready": False, "csrf": "t", "qs": "", "enabled": {}}
    html = web._render_whitelist(["HomeWiFi"], off)
    assert 'class="wladd"' not in html and "Remove" not in html
    assert "read-only" in html.lower() or "log in" in html.lower()


def test_whitelist_page_search_filters_entries():
    html = web._render_whitelist(["HomeWiFi", "CoffeeShop"], _ctl(), query="coffee")
    assert "CoffeeShop" in html and "HomeWiFi" not in html


# -- _render_plugins: the plugins page -----------------------------------
def test_plugins_page_renders_loaded_and_disabled_plugins():
    html = web._render_plugins(_status([
        {"name": "gps", "state": "loaded", "target_api": 1,
         "capabilities": ["location", "capture-read"], "capability_violations": [],
         "reason": "", "note": "", "last_error": ""},
        {"name": "wigle", "state": "disabled", "target_api": 1,
         "capabilities": ["network"], "capability_violations": [],
         "reason": "bad options: required option 'api_name' is not set",
         "note": "", "last_error": ""},
    ]))
    assert "gps" in html and "loaded" in html
    assert "wigle" in html and "api_name" in html
    # It links back to the dashboard.
    assert 'href="/"' in html


def test_plugins_page_is_mobile_friendly():
    # The table cells carry data-labels for the card reflow, and the header is in
    # a thead that the mobile CSS hides.
    html = web._render_plugins(_status([
        {"name": "gps", "state": "loaded", "target_api": 1,
         "capabilities": ["location"], "capability_violations": [],
         "reason": "", "note": "", "last_error": ""},
    ]))
    assert "<thead>" in html and "<tbody>" in html
    for label in ("api", "capabilities", "note"):
        assert ('data-label="%s"' % label) in html


def test_plugins_page_surfaces_health_note_and_violations():
    html = web._render_plugins(_status([
        {"name": "wigle", "state": "loaded", "target_api": 1,
         "capabilities": ["network"], "capability_violations": ["gps"],
         "reason": "", "note": "idle: no gps and geolocate=false", "last_error": ""},
    ]))
    assert "idle: no gps" in html
    assert "undeclared: gps" in html


def _own(html):
    """A page without the shell's "working" indicator script, which every page
    carries, so a test can look at the page's own scripts."""
    assert html.count(web._BUSY_JS) == 1
    return html.replace(web._BUSY_JS, "")


def test_plugins_page_escapes_html():
    html = web._render_plugins(_status([
        {"name": "x", "state": "loaded", "target_api": 1, "capabilities": [],
         "capability_violations": [], "reason": "<script>", "note": "",
         "last_error": ""},
    ]))
    # The shared "working" indicator is the shell's own script, not the plugin's.
    assert "<script>" not in _own(html)
    assert "&lt;script&gt;" in html


# -- resolve_bind_hosts --------------------------------------------------
def test_resolve_bind_hosts_management(monkeypatch):
    ips = {"bnep0": None, "wlan0": "192.168.1.50"}
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: ips.get(iface))
    hosts = web.resolve_bind_hosts("management", interfaces=("bnep0", "wlan0"))
    assert hosts == ["127.0.0.1", "192.168.1.50"]   # loopback + the addressed iface


def test_resolve_bind_hosts_loopback_and_explicit(monkeypatch):
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: "10.0.0.1")
    assert web.resolve_bind_hosts("loopback") == ["127.0.0.1"]
    assert web.resolve_bind_hosts("10.1.2.3") == ["127.0.0.1", "10.1.2.3"]


# -- WebServer reconcile (injected factory, no real sockets) -------------
class _FakeServer:
    def __init__(self, host, port, app):
        self.host = host
        self.port = port
        self._stop = threading.Event()
        self.shut = False

    def serve_forever(self):
        self._stop.wait()

    def shutdown(self):
        self.shut = True
        self._stop.set()


def _factory(created):
    def make(host, port, app):
        srv = _FakeServer(host, port, app)
        created.append(srv)
        return srv
    return make


def test_webserver_reconcile_binds_new_and_releases_gone():
    created = []
    ws = web.WebServer(app=object(), hosts=["127.0.0.1"], port=8080,
                       logger=LOG, server_factory=_factory(created))
    assert ws.start() is True
    assert ws.bound_hosts() == ["127.0.0.1"]

    # wlan0 gets its address after startup: its IP is now bound too.
    ws.reconcile(["127.0.0.1", "192.168.1.50"])
    assert ws.bound_hosts() == ["127.0.0.1", "192.168.1.50"]

    # Reconciling an unchanged set makes no new servers.
    before = len(created)
    ws.reconcile(["127.0.0.1", "192.168.1.50"])
    assert len(created) == before

    # wlan0 drops: one missed reconcile keeps it (a single failed address
    # lookup must not drop the page); the second in a row releases it.
    ws.reconcile(["127.0.0.1"])
    assert ws.bound_hosts() == ["127.0.0.1", "192.168.1.50"]
    ws.reconcile(["127.0.0.1"])
    assert ws.bound_hosts() == ["127.0.0.1"]
    assert any(s.host == "192.168.1.50" and s.shut for s in created)

    ws.stop()
    assert ws.bound_hosts() == []
    assert all(s.shut for s in created)


def test_controls_off_shows_notice_not_buttons():
    control = {"ready": False, "csrf": "t", "qs": "", "enabled": {"gps": True},
               "acked": False}
    plug = [{"name": "gps", "state": "loaded", "target_api": 1, "capabilities": [],
             "capability_violations": [], "reason": "", "note": "", "last_error": ""}]
    # The dashboard shows the read-only notice and no control buttons.
    dash = web._render_status(_status(plug), control)
    assert "Plugin controls are off" in dash
    assert "<button" not in dash
    # The plugins page shows the same notice, a settings link, and no buttons.
    plugins = web._render_plugins(_status(plug), control)
    assert "Plugin controls are off" in plugins
    assert "<button" not in plugins
    assert 'href="/manage/gps"' in plugins


def test_enabled_plugin_shows_a_red_disable_button():
    on = {"ready": True, "csrf": "t", "qs": "", "enabled": {"gps": True},
          "acked": True}
    html = web._render_plugins(_status([
        {"name": "gps", "state": "loaded", "target_api": 1, "capabilities": [],
         "capability_violations": [], "reason": "", "note": "", "last_error": ""},
    ]), on)
    assert '<button type="submit" class="danger">Disable</button>' in html
    assert "button.danger{" in html   # the red styling is defined

    off = {"ready": True, "csrf": "t", "qs": "", "enabled": {"gps": False},
           "acked": True}
    html = web._render_plugins(_status([
        {"name": "gps", "state": "disabled", "target_api": 1, "capabilities": [],
         "capability_violations": [], "reason": "", "note": "", "last_error": ""},
    ]), off)
    assert '<button type="submit">Enable</button>' in html   # default (green)
    assert 'class="danger"' not in html


# -- plugin controls through the Flask app (skipped without flask) ------------
class _FakeWpaSec:
    __description__ = "Upload hashlines to wpa-sec (opt-in)."
    __options__ = {
        "api_key": {"type": "str", "required": True, "secret": True},
        "endpoint": {"type": "str", "default": "https://wpa-sec.stanev.org"},
        "download_results": {"type": "bool", "default": False},
        "timeout": {"type": "int", "default": 30},
    }


class _FakeLoader:
    def __init__(self, records):
        self.records = records


class _FakeCapture:
    def __init__(self, networks, access_points=None, apless_keys=()):
        self._networks = networks
        self._access_points = access_points or []
        self._apless_keys = frozenset(apless_keys)

    def captured_networks(self):
        return self._networks

    def captured_access_points(self):
        return self._access_points

    def handshake_keys(self):
        # AP-less (bssid, station, essid) keys are passed in; the real-AP keys
        # follow the other by-AP rows.
        from kestrel_pi.capture import HandshakeKeys
        rogue = {key[0] for key in self._apless_keys}
        infra = frozenset((ap["bssid"], essid) for ap in self._access_points
                          if ap["bssid"] not in rogue
                          for essid in (ap.get("essids") or [""]))
        return HandshakeKeys(infra, self._apless_keys)


class _FakeRecovered:
    """A stand-in for RecoveredStore: records as (bssid, essid, psk) triples, or
    (bssid, essid, psk, station) for an AP-less result, matched to the fake
    capture by the real ``match_records``, plus an ``ingest`` that records the
    text and returns a canned result."""

    def __init__(self, records=(), ingest_result=None):
        from kestrel_pi.recovered import RecoveredRecord

        self._by_bssid, self._by_essid, self._records = {}, {}, []
        for bssid, essid, psk, *station in records:
            rec = RecoveredRecord(bssid=bssid, essid=essid, psk=psk,
                                  source="test", station=(station or [""])[0])
            self._records.append(rec)
            self._by_bssid.setdefault(bssid, rec)
            if essid:
                self._by_essid.setdefault(essid, []).append(rec)
        self._ingest_result = ingest_result or {"imported": 0, "skipped": 0}
        self.ingested = []            # (text, max_lines) per ingest call

    def lookup_bssid(self, bssid):
        return self._by_bssid.get(bssid)

    def lookup_essid(self, essid):
        return list(self._by_essid.get(essid, ()))

    def capture_matches(self, capture):
        from kestrel_pi.recovered import match_records
        return match_records(self._records, capture.handshake_keys())

    def ingest(self, text, *, max_lines=None):
        self.ingested.append((text, max_lines))
        return self._ingest_result


class _FakeGeo:
    """A stand-in for GeoStore: a {bssid: Location} map, returning the real
    Location objects so osm_url()/recorded work exactly as in production."""

    def __init__(self, locations=None):
        self._by_bssid = dict(locations or {})

    def lookup_bssid(self, bssid):
        return self._by_bssid.get(bssid)

    def lookup_many(self, bssids):
        return {b: self._by_bssid[b] for b in bssids if b in self._by_bssid}


class _FakeServices:
    def __init__(self, recovered=None, geo=None):
        self._recovered = recovered
        self._geo = geo

    def get(self, name, default=None):
        if name == "recovered" and self._recovered is not None:
            return self._recovered
        if name == "geo" and self._geo is not None:
            return self._geo
        return default

    def names(self):
        out = []
        if self._recovered is not None:
            out.append("recovered")
        if self._geo is not None:
            out.append("geo")
        return out


class _FakeDaemon:
    def __init__(self, web_cfg, plugin_table, networks=None,
                 access_points=None, output_mode=None, recovered=None,
                 recovered_cfg=None, geo=None, apless_keys=()):
        import logging
        from kestrel_pi.loader import PluginRecord

        self.log = logging.getLogger("test.daemon")
        rec = PluginRecord("wpa-sec", "/x/wpa-sec.py")
        rec.cls = _FakeWpaSec
        rec.capabilities = ("capture-read", "network")
        rec.state, rec.reason = "disabled", "not enabled in config"
        self.loader = _FakeLoader({"wpa-sec": rec})
        self.config = {"web": web_cfg, "plugins": {"wpa-sec": plugin_table}}
        if output_mode is not None:
            self.config["capture"] = {"output": {"mode": output_mode}}
        if recovered_cfg is not None:
            self.config["recovered"] = recovered_cfg
        self.capture = _FakeCapture(networks or [], access_points, apless_keys)
        self.services = _FakeServices(recovered, geo)
        self.recovered = recovered      # the import route writes through this
        self.geo = geo

    def _fresh_config(self):
        return self.config

    def status(self):
        return dict(_status([r.health() for r in self.loader.records.values()]),
                    started=1.0)


BASIC = {"auth": "basic", "username": "pi", "password": "hunter2"}


def _basic(user="pi", password="hunter2"):
    import base64

    raw = base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
    return {"Authorization": "Basic " + raw}


def _client(monkeypatch, tmp_path, web_cfg, table=None, replies=None, networks=None,
            access_points=None, output_mode=None, recovered=None, recovered_cfg=None,
            geo=None, apless_keys=()):
    pytest.importorskip("flask")
    sent = []

    def fake_apply(change):
        sent.append(change)
        return (replies or [{"ok": True, "changed": ["x"], "restart": True}]).pop(0)

    monkeypatch.setattr(web, "apply_change", fake_apply)
    monkeypatch.setattr(web, "ACK_FILE", str(tmp_path / "no-ack"))
    # Don't shell out to `ip` during tests; the address disclosure is covered
    # on its own in test_dashboard_shows_management_addresses.
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: None)
    daemon = _FakeDaemon(web_cfg, table if table is not None else {"enabled": False},
                         networks=networks, access_points=access_points,
                         output_mode=output_mode, recovered=recovered,
                         recovered_cfg=recovered_cfg, geo=geo,
                         apless_keys=apless_keys)
    return web.create_app(daemon).test_client(), sent


def _csrf(body):
    import re

    return re.search(r'name="csrf" value="([^"]+)"', body).group(1)


def test_controls_refused_while_auth_is_off(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, {"auth": "none"})
    assert "Plugin controls are off" in client.get("/").get_data(as_text=True)
    assert client.post("/manage/wpa-sec", data={"action": "enable"}).status_code == 403
    assert sent == []


def test_basic_auth_with_an_empty_password_fails_closed(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path,
                        {"auth": "basic", "username": "pi", "password": ""})
    assert client.get("/", headers=_basic("pi", "")).status_code == 401


def test_unknown_auth_mode_fails_closed(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "bsaic"})
    assert client.get("/").status_code == 401


def test_manage_page_never_shows_the_secret(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC,
                        table={"enabled": False, "api_key": "SECRETVALUE"})
    assert client.get("/manage/wpa-sec").status_code == 401
    body = client.get("/manage/wpa-sec", headers=_basic()).get_data(as_text=True)
    assert "SECRETVALUE" not in body
    assert 'type="password"' in body and "set (leave empty to keep it)" in body
    assert "I am authorized" in body    # network plugin: ack offered


def test_post_without_csrf_is_refused(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    resp = client.post("/manage/wpa-sec", data={"action": "enable"}, headers=_basic())
    assert resp.status_code == 400 and sent == []


def test_saved_message_says_disabled_in_red(monkeypatch, tmp_path):
    # Switching a plugin off says so, on a red line - not "Saved (enabled)".
    client, sent = _client(monkeypatch, tmp_path, BASIC, table={"enabled": True},
                           replies=[{"ok": True, "changed": ["enabled"], "restart": True}])
    token = _csrf(client.get("/manage/wpa-sec", headers=_basic()).get_data(as_text=True))
    body = client.post("/manage/wpa-sec", headers=_basic(),
                       data={"csrf": token, "action": "disable"}).get_data(as_text=True)
    assert sent == [{"plugin": "wpa-sec", "enabled": False}]
    assert '<p class="msg off">Saved: wpa-sec is now disabled.</p>' in body
    assert "Saved (enabled)" not in body


def test_saved_message_says_enabled_in_green(monkeypatch, tmp_path):
    client, _sent = _client(monkeypatch, tmp_path, BASIC,
                            replies=[{"ok": True, "changed": ["timeout", "enabled"],
                                      "restart": True}])
    token = _csrf(client.get("/manage/wpa-sec", headers=_basic()).get_data(as_text=True))
    body = client.post("/manage/wpa-sec", headers=_basic(), data={
        "csrf": token, "enabled-field": "1", "enabled": "on", "opt-api_key": "k3y",
        "opt-timeout": "10", "ack": "yes"}).get_data(as_text=True)
    assert ('<p class="msg on">Saved: wpa-sec is now enabled; changed: timeout.</p>'
            in body)
    assert "k3y" not in body                       # option names only, never values


def test_saved_message_for_options_only_names_them(monkeypatch, tmp_path):
    client, _sent = _client(monkeypatch, tmp_path, BASIC, table={"enabled": True},
                            replies=[{"ok": True, "changed": ["timeout"], "restart": True}])
    token = _csrf(client.get("/manage/wpa-sec", headers=_basic()).get_data(as_text=True))
    body = client.post("/manage/wpa-sec", headers=_basic(), data={
        "csrf": token, "enabled-field": "1", "enabled": "on",
        "opt-timeout": "10"}).get_data(as_text=True)
    assert '<p class="msg">Saved (changed: timeout).</p>' in body


def test_form_sends_only_what_changed(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    token = _csrf(client.get("/manage/wpa-sec", headers=_basic()).get_data(as_text=True))
    resp = client.post("/manage/wpa-sec", headers=_basic(), data={
        "csrf": token,
        "enabled-field": "1", "enabled": "on",
        "opt-api_key": "k3y",
        "opt-endpoint": "https://wpa-sec.stanev.org",   # unchanged (the default)
        "bool-download_results": "1",                   # unchecked = default off
        "opt-timeout": "10",
        "ack": "yes",
    })
    assert resp.status_code == 200
    assert "Restarting the plugin host" in resp.get_data(as_text=True)
    assert sent == [{"plugin": "wpa-sec", "ack": True, "enabled": True,
                     "set": {"api_key": "k3y", "timeout": 10}}]


def test_status_toggle_and_refusal_shows_missing(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": False, "missing": ["api_key"], "error": "set api_key before enabling wpa-sec"},
    ])
    # The per-plugin enable/disable control lives on the plugins page now.
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    assert ">Enable</button>" in page
    resp = client.post("/manage/wpa-sec", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "enable"})
    assert sent == [{"plugin": "wpa-sec", "enabled": True}]
    body = resp.get_data(as_text=True)
    assert resp.status_code == 400 and "(required)" in body and "set api_key" in body
    # The page comes back with Enabled still ticked, ready to fill in and save.
    assert 'name="enabled" checked' in body


def test_refused_save_keeps_entries_but_not_the_secret(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": False, "need_ack": True, "error": "confirm authorized use"},
    ])
    token = _csrf(client.get("/manage/wpa-sec", headers=_basic()).get_data(as_text=True))
    resp = client.post("/manage/wpa-sec", headers=_basic(), data={
        "csrf": token, "enabled-field": "1", "enabled": "on",
        "opt-api_key": "TYPEDSECRET", "opt-timeout": "12",
    })
    body = resp.get_data(as_text=True)
    assert resp.status_code == 400 and "confirm authorized use" in body
    assert 'value="12"' in body and 'name="enabled" checked' in body
    assert "TYPEDSECRET" not in body


# -- advanced Settings page ---------------------------------------------------
def test_settings_page_renders_editable_and_readonly(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC)
    assert client.get("/settings").status_code == 401   # auth required
    body = client.get("/settings", headers=_basic()).get_data(as_text=True)
    assert "Advanced settings" in body
    # an editable scalar rendered as its own one-key Apply/Reset form
    assert 'name="table" value="capture.scan"' in body
    assert 'name="key" value="dwell_seconds"' in body
    assert ">Apply</button>" in body and ">Reset</button>" in body
    # anchored sections
    assert 'id="capture"' in body and 'id="agent"' in body and 'id="daemon"' in body
    # a dedicated-control key is read-only (no input), and links to its control
    assert "capture.enabled" in body and 'href="/whitelist"' in body
    # the off-limits network file: a read-only note that redirects to the CLI
    assert "/etc/default/kestrel" in body and "network wifi --band" in body
    assert '<div class="card pad"><div class="scol">' in body
    # plugin options live on the per-plugin page, linked from here
    assert 'href="/manage/wpa-sec"' in body


def test_settings_never_shows_a_secret_value(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, dict(BASIC, token="SECRETTOKEN"))
    body = client.get("/settings", headers=_basic()).get_data(as_text=True)
    assert "SECRETTOKEN" not in body
    assert "web.token" in body and "configured" in body


def test_settings_is_readonly_when_auth_off(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, {"auth": "none"})
    body = client.get("/settings").get_data(as_text=True)
    assert "Advanced settings" in body and ">Apply</button>" not in body
    assert client.post("/settings", data={
        "table": "capture.scan", "key": "dwell_seconds", "value": "10"}).status_code == 403
    assert sent == []


def test_settings_submit_sends_typed_config_set(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": True, "changed": ["capture.scan.dwell_seconds"], "restart": False,
         "restart_hint": "Saved. Capture will use it the next time it (re)starts."}])
    token = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    resp = client.post("/settings", headers=_basic(), data={
        "csrf": token, "table": "capture.scan", "key": "dwell_seconds", "value": "10"})
    assert resp.status_code == 200
    # the form string is coerced to the declared type before it is sent on
    assert sent == [{"target": "config-set", "table": "capture.scan",
                     "key": "dwell_seconds", "value": 10}]


def test_settings_reset_sends_the_shipped_default(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": True, "changed": ["capture.scan.dwell_seconds"], "restart": False}])
    token = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    client.post("/settings", headers=_basic(), data={
        "csrf": token, "table": "capture.scan", "key": "dwell_seconds",
        "value": "999", "reset": "1"})
    assert sent == [{"target": "config-set", "table": "capture.scan",
                     "key": "dwell_seconds", "value": 5}]


def test_settings_rejects_a_non_editable_key(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    token = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    resp = client.post("/settings", headers=_basic(), data={
        "csrf": token, "table": "web", "key": "port", "value": "9"})
    assert resp.status_code == 400 and sent == []


def test_settings_daemon_change_shows_restart_poll(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": True, "changed": ["daemon.epoch_seconds"], "restart": True,
         "restart_hint": "The dashboard will restart to apply this."}])
    token = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    resp = client.post("/settings", headers=_basic(), data={
        "csrf": token, "table": "daemon", "key": "epoch_seconds", "value": "90"})
    assert "Restarting the dashboard" in resp.get_data(as_text=True)
    assert sent == [{"target": "config-set", "table": "daemon",
                     "key": "epoch_seconds", "value": 90}]


def test_settings_reports_a_bad_number(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    token = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    resp = client.post("/settings", headers=_basic(), data={
        "csrf": token, "table": "capture.scan", "key": "dwell_seconds", "value": "abc"})
    assert resp.status_code == 400 and sent == []
    assert "must be a whole number" in resp.get_data(as_text=True)


def test_settings_post_without_csrf_is_refused(monkeypatch, tmp_path):
    client, sent = _client(monkeypatch, tmp_path, BASIC)
    resp = client.post("/settings", headers=_basic(), data={
        "table": "capture.scan", "key": "dwell_seconds", "value": "10"})
    assert resp.status_code == 400 and sent == []


def test_dashboard_has_a_discreet_settings_link():
    html = web._render_status(_status([]), control={
        "ready": True, "csrf": "t", "qs": "", "enabled": {}})
    assert 'class="advlink"' in html and 'href="/settings"' in html
    assert "Advanced settings" in html


def test_pages_refuse_framing_and_caching(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC)
    resp = client.get("/manage/wpa-sec", headers=_basic())
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert resp.headers["Cache-Control"] == "no-store"


def test_applied_page_script_cannot_be_broken_out_of():
    html = web._render_applied("x", {"changed": ["a"]}, {"qs": "?token=%3C%2Fscript%3E"},
                               "</script><b>")
    assert "</script><b>" not in html


def test_token_auth_keeps_the_token_on_links(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "token", "token": "T0k"})
    assert client.get("/").status_code == 401
    # The dashboard keeps the token on the plugins link and the capture form.
    body = client.get("/?token=T0k").get_data(as_text=True)
    assert 'href="/plugins?token=T0k"' in body
    assert 'action="/capture?token=T0k"' in body
    # The plugins page keeps it on each plugin's control form and settings link.
    plugins = client.get("/plugins?token=T0k").get_data(as_text=True)
    assert 'href="/manage/wpa-sec?token=T0k"' in plugins
    assert 'action="/manage/wpa-sec?token=T0k"' in plugins


def _plug(name, state, **extra):
    base = {"name": name, "state": state, "target_api": 1, "capabilities": [],
            "capability_violations": [], "reason": "", "note": "", "last_error": ""}
    base.update(extra)
    return base


def test_plugin_name_cell_is_shaded_and_state_column_is_gone():
    html = web._render_plugins(_status([
        _plug("gps", "loaded"),
        _plug("wigle", "disabled"),
        _plug("boom", "failed", reason="bad options: missing api_key"),
    ]))
    assert "<th>state</th>" not in html
    assert 'class="plug s-on" title="loaded"' in html
    assert 'class="plug s-off" title="disabled"' in html
    assert 'class="plug s-err" title="failed"' in html
    # The failure reason is still shown (in the note column).
    assert "missing api_key" in html
    # Legend is present.
    assert 'class="legend"' in html


def test_system_auth_verifies_via_the_root_helper_and_caches(monkeypatch, tmp_path):
    calls = []

    def fake_auth(username, password, socket_path=None, timeout=10):
        calls.append((username, password))
        return {"ok": username == "pi" and password == "letmein"}

    monkeypatch.setattr(web, "_auth_check", fake_auth)
    monkeypatch.setattr(web, "_auth_cache", {})
    client, _ = _client(monkeypatch, tmp_path, {"auth": "system", "username": "pi"})

    # No credentials: 401 with a Basic prompt so the browser asks.
    resp = client.get("/")
    assert resp.status_code == 401
    assert resp.headers.get("WWW-Authenticate", "").startswith("Basic")
    # Wrong password is refused (helper consulted).
    assert client.get("/", headers=_basic("pi", "nope")).status_code == 401
    # Right password is let in, and a repeat is served from the cache (the
    # helper is consulted once for the pair, not on every request).
    assert client.get("/", headers=_basic("pi", "letmein")).status_code == 200
    assert client.get("/", headers=_basic("pi", "letmein")).status_code == 200
    assert sum(1 for c in calls if c == ("pi", "letmein")) == 1
    # A username other than the device account never reaches the helper.
    calls.clear()
    assert client.get("/", headers=_basic("root", "letmein")).status_code == 401
    assert calls == []


def test_system_login_user_defaults_to_the_running_account(monkeypatch):
    assert web.system_login_user({"username": "alice"}) == "alice"
    name = web.system_login_user({})
    assert isinstance(name, str) and name


def test_webserver_miss_count_resets_when_the_host_comes_back():
    created = []
    ws = web.WebServer(app=object(), hosts=["127.0.0.1", "192.168.1.50"],
                       port=8080, logger=LOG, server_factory=_factory(created))
    ws.start()
    ws.reconcile(["127.0.0.1"])                    # one miss
    ws.reconcile(["127.0.0.1", "192.168.1.50"])    # back: the count resets
    ws.reconcile(["127.0.0.1"])                    # one miss again, still bound
    assert ws.bound_hosts() == ["127.0.0.1", "192.168.1.50"]
    assert len(created) == 2                       # never rebound in between
    ws.stop()
    assert ws.bound_hosts() == []                  # stop() releases at once


def test_iface_ipv4_caches_lookups_but_not_failures(monkeypatch):
    monkeypatch.setattr(web, "_addr_cache", {})
    results = [(None, False), ("10.0.0.5", True)]
    calls = []

    def probe(iface):
        calls.append(iface)
        return results.pop(0) if results else ("10.0.0.9", True)

    monkeypatch.setattr(web, "_probe_ipv4", probe)
    assert web.iface_ipv4("wlan0") is None          # ip failed: not cached
    assert web.iface_ipv4("wlan0") == "10.0.0.5"    # retried at once
    assert web.iface_ipv4("wlan0") == "10.0.0.5"    # served from the cache
    assert len(calls) == 2


def test_reconnect_script_aborts_a_stuck_probe():
    script = web._reconnect_script("/", "/status.json", 1000.0)
    assert "AbortController" in script and "limit=5000," in script


def test_webserver_skips_unbindable_host():
    def make(host, port, app):
        if host == "192.168.1.50":
            raise OSError("address not available")
        return _FakeServer(host, port, app)

    ws = web.WebServer(app=object(), hosts=["127.0.0.1", "192.168.1.50"],
                       port=8080, logger=LOG, server_factory=make)
    assert ws.start() is True
    # The unbindable host is simply absent; a later reconcile can retry it.
    assert ws.bound_hosts() == ["127.0.0.1"]


# -- plugin widgets on the dashboard (Phase 3.5) -----------------------------
def test_parse_ratio_reads_the_leading_number():
    assert web._parse_ratio("42.0%") == 42
    assert web._parse_ratio("55C") == 55
    assert web._parse_ratio("999") == 100     # clamped to 0-100
    assert web._parse_ratio("-5") == 0
    assert web._parse_ratio("-") is None
    assert web._parse_ratio("n/a") is None


def test_status_page_renders_plugin_widgets_with_a_bar():
    status = dict(_status([]), widgets={"memtemp": [
        {"name": "mem", "label": "Memory", "value": "42.0%", "kind": "percent"},
        {"name": "temp", "label": "Temperature", "value": "55C", "kind": "text"},
    ]})
    html = web._render_status(status)
    # No "widgets" heading: each card is titled with its plugin name already.
    assert "<h2>widgets</h2>" not in html
    assert 'class="widgets"' in html
    assert "<h3>memtemp</h3>" in html
    assert "Memory" in html and "42.0%" in html
    assert "Temperature" in html and "55C" in html
    assert "width:42%" in html                 # percent element draws a bar
    assert html.count('class="bar"') == 1      # the text element draws none


def test_dashboard_marks_a_quarantined_plugin_card_as_stopped():
    # A quarantined/failed plugin gets a subtle "stopped" badge on its dashboard
    # readout card (linking to the Plugins page, where the reason shows in full),
    # so the operator can tell on the main UI that the plugin isn't running.
    reason = "on_internet_available is stuck (ran past 5m) and was quarantined"
    status = dict(
        _status([
            {"name": "wpa-sec", "state": "failed", "reason": reason},
            {"name": "memtemp", "state": "loaded", "reason": ""},
        ]),
        widgets={
            "wpa-sec": [{"name": "queued", "label": "Queued", "value": "3",
                         "kind": "number"}],
            "memtemp": [{"name": "mem", "label": "Memory", "value": "42.0%",
                         "kind": "percent"}],
        })
    html = web._render_status(status)
    # Exactly one card is flagged and badged (the failed plugin, not the healthy
    # one), the badge links to /plugins, and the reason rides along in its title.
    assert html.count('data-state="stopped"') == 1
    assert html.count('class="wbadge"') == 1
    assert ">stopped</a>" in html
    assert '/plugins' in html and "ran past 5m" in html


def test_dashboard_healthy_plugins_have_no_stopped_badge():
    status = dict(
        _status([{"name": "memtemp", "state": "loaded", "reason": ""}]),
        widgets={"memtemp": [{"name": "mem", "label": "Memory", "value": "42%",
                              "kind": "percent"}]})
    html = web._render_status(status)
    # The .wbadge rule is always in the stylesheet; what must be absent is a
    # badge element and the stopped flag on the card.
    assert 'class="wbadge"' not in html and 'data-state="stopped"' not in html


def test_gauge_element_draws_a_threshold_marker():
    status = dict(_status([]), widgets={"ups-ws": [
        {"name": "charge", "label": "Charge", "value": "42%", "kind": "gauge",
         "mark": 5}]})
    html = web._render_status(status)
    assert 'class="bar"' in html and 'class="mark"' in html
    assert "left:5%" in html and "width:42%" in html


def test_gauge_without_a_mark_has_no_marker():
    status = dict(_status([]), widgets={"p": [
        {"name": "x", "label": "X", "value": "42%", "kind": "percent"}]})
    html = web._render_status(status)
    assert 'class="bar"' in html and 'class="mark"' not in html


def test_status_page_has_no_widgets_section_when_empty():
    assert 'class="widgets"' not in web._render_status(_status([]))
    assert 'class="widgets"' not in web._render_status(dict(_status([]), widgets={}))


def test_widget_values_and_labels_are_escaped():
    status = dict(_status([]), widgets={"evil": [
        {"name": "x", "label": "<b>", "value": "<script>", "kind": "text"}]})
    html = web._render_status(status)
    # The dashboard's own reorder/refresh script is the only <script> tag; the
    # evil widget value and label must be escaped, never injected as markup.
    assert _own(html).count("<script>") == 1
    assert "&lt;script&gt;" in html
    assert "&lt;b&gt;" in html


# -- capture control on the dashboard (Phase 3.5) ----------------------------
def _capture_client(monkeypatch, tmp_path, web_cfg, cap_state="stopped",
                    replies=None, acked=False):
    pytest.importorskip("flask")
    sent = []

    def fake_apply(change):
        sent.append(change)
        return (replies or [{"ok": True, "capture": True, "restart": False}]).pop(0)

    monkeypatch.setattr(web, "apply_change", fake_apply)
    ack_path = tmp_path / "ack"
    if acked:
        ack_path.write_text("ack\n")
    monkeypatch.setattr(web, "ACK_FILE", str(ack_path))
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: None)
    daemon = _FakeDaemon(web_cfg, {"enabled": False})
    base_status = daemon.status
    # Like the real daemon, status() keeps reporting the old capture state
    # until the toggle waits for the service to settle.
    state = {"cap": cap_state}
    daemon.waits = []

    def status_with_capture():
        data = base_status()
        data["capture"] = dict(data.get("capture", {}), state=state["cap"],
                               enabled=(state["cap"] == "running"))
        return data

    def wait_capture_state(running):
        daemon.waits.append(running)
        state["cap"] = "running" if running else "stopped"
        return state["cap"]

    daemon.status = status_with_capture
    daemon.wait_capture_state = wait_capture_state
    client = web.create_app(daemon).test_client()
    client.daemon = daemon
    return client, sent


def test_capture_toggle_absent_without_auth(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, {"auth": "none"})
    assert "capture</button>" not in client.get("/").get_data(as_text=True)


def test_capture_shows_enable_when_stopped(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, BASIC, cap_state="stopped")
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    assert ">Enable capture</button>" in page


def test_capture_shows_disable_when_running(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, BASIC, cap_state="running")
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    assert ">Disable capture</button>" in page


def test_capture_enable_prompts_for_the_ack(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": False, "need_ack": True, "error": "confirm authorized use to enable it"},
    ])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/capture", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "enable"})
    body = resp.get_data(as_text=True)
    assert sent == [{"target": "capture", "enabled": True}]
    assert "deauthentication frames" in body        # the capture ack text
    assert "I am authorized" in body                # the confirm checkbox


def test_capture_enable_with_ack_succeeds(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC,
                                   replies=[{"ok": True, "capture": True, "restart": False}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/capture", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "enable", "ack": "yes"})
    # Success shows the dashboard with no banner: the capture row reflects the
    # state, so a "Capture enabled" message beside it is just noise.
    assert resp.status_code == 200
    assert "Capture enabled." not in resp.get_data(as_text=True)
    assert sent == [{"target": "capture", "enabled": True, "ack": True}]


def test_capture_enable_flips_the_toggle_on_the_first_tap(monkeypatch, tmp_path):
    # The page served after the POST must already show the new state; it used
    # to re-render from the pre-change cached state, so it took a second tap.
    client, _ = _capture_client(monkeypatch, tmp_path, BASIC, cap_state="stopped",
                                replies=[{"ok": True, "capture": True, "restart": False}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    body = client.post("/capture", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "enable", "ack": "yes"}
                       ).get_data(as_text=True)
    assert client.daemon.waits == [True]
    assert ">Disable capture</button>" in body


def test_capture_disable_flips_the_toggle_on_the_first_tap(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, BASIC, cap_state="running",
                                replies=[{"ok": True, "capture": False, "restart": False}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    body = client.post("/capture", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "disable"}
                       ).get_data(as_text=True)
    assert client.daemon.waits == [False]
    assert ">Enable capture</button>" in body


def test_capture_refused_change_does_not_wait(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, BASIC, replies=[
        {"ok": False, "error": "no monitor-capable capture adapter found"}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/capture", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "enable", "ack": "yes"})
    assert resp.status_code == 400
    assert client.daemon.waits == []


def test_capture_disable_posts_the_change(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC, cap_state="running",
                                   replies=[{"ok": True, "capture": False, "restart": False}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/capture", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "disable"})
    assert resp.status_code == 200
    assert "Capture disabled." not in resp.get_data(as_text=True)
    assert sent == [{"target": "capture", "enabled": False}]


def test_capture_post_without_csrf_is_refused(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC)
    resp = client.post("/capture", headers=_basic(), data={"action": "enable"})
    assert resp.status_code == 400 and sent == []


# -- device power buttons on the dashboard (Phase 3.5) -----------------------
def test_power_buttons_absent_without_auth(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, {"auth": "none"})
    page = client.get("/").get_data(as_text=True)
    assert "Device power" not in page
    assert ">Reboot</button>" not in page and ">Shut down</button>" not in page


def test_power_buttons_shown_with_auth(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, BASIC)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "Device power" in page
    assert ">Reboot</button>" in page and ">Shut down</button>" in page


def test_power_reboot_asks_to_confirm_before_applying(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/power", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "reboot"})
    body = resp.get_data(as_text=True)
    # The confirm page, not the apply: a stray tap never reboots.
    assert sent == []
    assert "Reboot?" in body and 'name="confirm" value="yes"' in body
    assert "come back on its own" in body


def test_power_shutdown_confirm_applies_through_the_root_helper(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC,
                                   replies=[{"ok": True, "power": "shutdown"}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/power", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "shutdown",
                             "confirm": "yes"})
    assert resp.status_code == 200
    assert sent == [{"target": "power", "action": "shutdown"}]
    assert "Shutting down" in resp.get_data(as_text=True)


def test_power_post_without_csrf_is_refused(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC)
    resp = client.post("/power", headers=_basic(),
                       data={"action": "reboot", "confirm": "yes"})
    assert resp.status_code == 400 and sent == []


def test_power_unknown_action_changes_nothing(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/power", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "halt", "confirm": "yes"})
    assert sent == []
    assert "Nothing changed." in resp.get_data(as_text=True)


# -- re-pair phone from the web (no phone paired) ----------------------------
def test_bt_pair_button_hidden_without_auth(monkeypatch, tmp_path):
    client, _ = _capture_client(monkeypatch, tmp_path, {"auth": "none"})
    page = client.get("/").get_data(as_text=True)
    assert "/bt-pair" not in page


def test_bt_pair_asks_to_confirm_before_applying(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    assert 'action="/bt-pair"' in page            # the discreet button is shown
    resp = client.post("/bt-pair", headers=_basic(), data={"csrf": _csrf(page)})
    body = resp.get_data(as_text=True)
    # The confirm page, not the apply: a stray tap never reopens onboarding.
    assert sent == []
    assert "Pair a phone over Bluetooth?" in body
    assert 'name="confirm" value="yes"' in body


def test_bt_pair_confirm_applies_through_the_root_helper(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC,
                                   replies=[{"ok": True, "bt_pair": True,
                                             "restart": False}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/bt-pair", headers=_basic(),
                       data={"csrf": _csrf(page), "confirm": "yes"})
    assert resp.status_code == 200
    assert sent == [{"target": "bt-pair"}]
    assert "Pairing window open" in resp.get_data(as_text=True)


def test_bt_pair_post_without_csrf_is_refused(monkeypatch, tmp_path):
    client, sent = _capture_client(monkeypatch, tmp_path, BASIC)
    resp = client.post("/bt-pair", headers=_basic(), data={"confirm": "yes"})
    assert resp.status_code == 400 and sent == []


# -- auto-refresh and the dashboard script (Phase 3.5, round 3) --------------
def test_refresh_seconds_reads_config_and_fails_safe():
    assert web.refresh_seconds({"refresh_seconds": 30}) == 30
    assert web.refresh_seconds({"refresh_seconds": "15"}) == 15
    assert web.refresh_seconds({"refresh_seconds": 0}) == 0         # off
    assert web.refresh_seconds({"refresh_seconds": -5}) == 0        # off
    assert web.refresh_seconds({"refresh_seconds": "nope"}) == 0    # bad -> off
    assert web.refresh_seconds({}) == 0                             # missing -> off
    assert web.refresh_seconds(None) == 0


def test_plain_dashboard_carries_no_script():
    # No widgets and no refresh: nothing to enhance, so no <script> at all.
    # (Every page has the shell's "working" indicator script, and only that.)
    assert "<script>" not in _own(web._render_status(_status([])))
    assert "<script>" not in _own(web._render_status(_status([]), refresh=0))


def test_dashboard_script_emits_refresh_interval_in_ms():
    html = web._render_status(_status([]), refresh=30)
    assert "<script>" in html
    assert "var REFRESH=30;" in html
    # The reload is paused while a drag is in progress or the tab is hidden.
    assert "document.hidden" in html and "REFRESH*1000" in html


def test_dashboard_script_reorders_widgets_by_data_plugin():
    status = dict(_status([]), widgets={
        "memtemp": [{"name": "mem", "label": "Memory", "value": "40%", "kind": "percent"}],
        "gps": [{"name": "status", "label": "GPS", "value": "3D fix", "kind": "text"}],
    })
    html = web._render_status(status, refresh=0)
    # Each card is tagged with its plugin so the saved order can be reapplied,
    # and the order is persisted per-browser in localStorage.
    assert 'data-plugin="memtemp"' in html and 'data-plugin="gps"' in html
    assert "<script>" in html                 # reorder works even with refresh off
    assert "pwn-widgets-order" in html
    assert "localStorage" in html


def test_dashboard_reorder_captures_pointer_on_the_grid_not_the_grip():
    # iOS Safari drops pointer capture when the captured element is moved in the
    # DOM; the reorder moves the dragged card, so capture/listen on the stable
    # grid (not the grip) or touch drag freezes on iPhone.
    status = dict(_status([]), widgets={
        "memtemp": [{"name": "mem", "label": "Memory", "value": "40%", "kind": "percent"}],
    })
    html = web._render_status(status, refresh=0)
    assert "grid.setPointerCapture" in html
    assert "grid.addEventListener('pointermove'" in html
    assert "g.setPointerCapture" not in html   # must not capture on the moved grip


def test_dashboard_links_to_the_networks_page():
    html = web._render_status(_status([]))
    assert 'href="/networks"' in html
    assert "Captured networks" in html


# -- captured-networks page (Phase 3.5, round 3) -----------------------------
def _nets(*essids):
    return [{"essid": e, "bssids": 1, "handshakes": 1} for e in essids]


def test_networks_page_lists_and_counts(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
                        networks=_nets("HomeWiFi", "CoffeeShop", ""))
    body = client.get("/networks").get_data(as_text=True)
    assert "Captured networks" in body
    assert "HomeWiFi" in body and "CoffeeShop" in body
    assert "(hidden)" in body                 # the empty ESSID renders as hidden
    assert "3 network(s) captured" in body


def test_networks_page_search_filters_by_essid(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
                        networks=_nets("HomeWiFi", "CoffeeShop", "HomeOffice"))
    body = client.get("/networks?q=home").get_data(as_text=True)
    assert "HomeWiFi" in body and "HomeOffice" in body
    assert "CoffeeShop" not in body
    assert "2 of 3 networks match" in body


def test_networks_page_paginates_and_keeps_query(monkeypatch, tmp_path):
    many = _nets(*["net-%03d" % i for i in range(250)])
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
                        networks=many)
    first = client.get("/networks").get_data(as_text=True)
    assert "net-000" in first and "net-099" in first
    assert "net-100" not in first             # 100 per page
    assert "page 1 of 3" in first
    second = client.get("/networks?page=2").get_data(as_text=True)
    assert "net-100" in second and "net-000" not in second
    # An out-of-range page clamps rather than erroring.
    assert client.get("/networks?page=99").status_code == 200


def test_networks_search_form_carries_the_token(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path,
                        {"auth": "token", "token": "s3cr3t"},
                        networks=_nets("HomeWiFi"))
    body = client.get("/networks?token=s3cr3t").get_data(as_text=True)
    # The search form and pager must keep the token so the authed page can
    # submit a search / page without dropping auth.
    assert 'name="token" value="s3cr3t"' in body


def _aps(*pairs):
    # One row per radio (BSSID), carrying the name(s) it advertised.
    return [{"bssid": b, "essids": ([e] if e else []), "handshakes": 1}
            for e, b in pairs]


def test_networks_default_view_follows_per_ap_mode(monkeypatch, tmp_path):
    # With the capture layout set to per-ap, the page opens on the by-AP view.
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ap",
        access_points=_aps(("poswifi", "AA:BB:CC:00:00:01"),
                           ("poswifi", "AA:BB:CC:00:00:02")))
    body = client.get("/networks").get_data(as_text=True)
    assert "Captured access points" in body
    assert "<th>access point</th>" in body and "<th>network(s)</th>" in body
    assert "AA:BB:CC:00:00:01" in body and "AA:BB:CC:00:00:02" in body
    # Two radios sharing a name are two access points (radios), not merged.
    assert "2 access point(s) captured" in body


def test_networks_opens_the_by_ap_view_when_no_mode_is_set(monkeypatch, tmp_path):
    # per-ap is the default layout, so with no [capture.output] mode the page
    # opens on the by-AP view too.
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"},
        access_points=_aps(("poswifi", "AA:BB:CC:00:00:01")))
    assert "Captured access points" in client.get("/networks").get_data(as_text=True)


def test_networks_default_view_follows_per_ssid_mode(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"},
                        output_mode="per-ssid", networks=_nets("HomeWiFi"))
    body = client.get("/networks").get_data(as_text=True)
    assert "Captured networks" in body
    assert "<th>access points</th>" in body


def test_networks_view_toggle_overrides_mode(monkeypatch, tmp_path):
    # ?view=ap wins even when the mode would default to the by-network view.
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
        networks=_nets("HomeWiFi"),
        access_points=_aps(("HomeWiFi", "AA:BB:CC:00:00:09")))
    body = client.get("/networks?view=ap").get_data(as_text=True)
    assert "Captured access points" in body
    assert "AA:BB:CC:00:00:09" in body
    # Both toggle links are present, the active one marked.
    assert 'class="viewtabs"' in body
    assert "By network" in body and "By access point" in body


def test_networks_ap_search_matches_bssid(monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ap",
        access_points=_aps(("alpha", "AA:BB:CC:00:00:01"),
                           ("beta", "11:22:33:44:55:66")))
    # A pasted MAC matches regardless of punctuation/case.
    body = client.get("/networks?q=112233").get_data(as_text=True)
    assert "11:22:33:44:55:66" in body
    assert "AA:BB:CC:00:00:01" not in body
    assert "1 of 2 access points match" in body


def test_networks_ap_search_by_name_ignores_bssid_hex(monkeypatch, tmp_path):
    # A name's letters a-f aren't a BSSID: "Home" once matched every BSSID
    # with an "e" in it, and "Cafe Guest" every one with "cafee".
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ap",
        access_points=_aps(("Home", "00:00:5E:00:53:01"),
                           ("Library WiFi", "00:00:5E:00:53:EE"),
                           ("My Network", "00:00:5E:00:53:CA")))
    body = client.get("/networks?q=Home").get_data(as_text=True)
    assert "1 of 3 access points match" in body
    assert "00:00:5E:00:53:EE" not in body and "00:00:5E:00:53:CA" not in body
    # A pasted fragment, with separators or six digits, still finds the radio.
    for q in ("53:ee", "00-00-5e-00-53-ee", "5e0053ee"):
        found = client.get("/networks?q=" + q).get_data(as_text=True)
        assert "1 of 3 access points match" in found and "00:00:5E:00:53:EE" in found


def test_mac_query_only_reads_mac_shaped_searches():
    assert web._mac_query("Home") == ""
    assert web._mac_query("Cafe Guest") == ""
    assert web._mac_query("cafe") == ""            # all hex, but no separator and short
    assert web._mac_query("aabbcc") == "aabbcc"
    assert web._mac_query(" AA:BB ") == "aabb"
    assert web._mac_query("aabb.ccdd.eeff") == "aabbccddeeff"
    assert web._mac_query(":") == ""


def test_networks_non_default_view_is_preserved_in_links(monkeypatch, tmp_path):
    # Mode defaults to by-AP, but the operator is viewing by-network: the search
    # form and toggle must carry view=ssid so a search/page doesn't revert them.
    many = _nets(*["net-%03d" % i for i in range(150)])
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"},
                        output_mode="per-ap", networks=many)
    body = client.get("/networks?view=ssid").get_data(as_text=True)
    assert "Captured networks" in body
    assert '<input type="hidden" name="view" value="ssid">' in body
    assert "view=ssid" in body            # pager links keep the view too
    # Following a search keeps the by-network view instead of snapping to by-AP.
    searched = client.get("/networks?view=ssid&q=net-001").get_data(as_text=True)
    assert "Captured networks" in searched


def test_networks_ap_unknown_bssid_row(monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ap",
        access_points=[{"essid": "", "bssid": "", "handshakes": 4}])
    body = client.get("/networks").get_data(as_text=True)
    assert "(unknown BSSID)" in body


# -- recovered-networks annotation on /networks ----------------------------
# Invented data only: RFC 7042 MACs, an invented SSID, a fake passphrase.
_CRK_BSSID = "00:00:5E:00:53:AA"
_CRK_PSK = "correct-horse"


def _recovered_one():
    return _FakeRecovered([(_CRK_BSSID, "My Network", _CRK_PSK)])


def test_networks_badge_and_passphrase_with_auth_on(monkeypatch, tmp_path):
    # By-network view, web auth on, show_passphrases default true: the recovered
    # row gets the badge and the passphrase in a disclosure; an unrecovered row
    # gets neither.
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ssid",
        networks=_nets("My Network", "Other Net"),
        access_points=_aps(("My Network", _CRK_BSSID)),
        recovered=_recovered_one())
    body = client.get("/networks", headers=_basic()).get_data(as_text=True)
    assert "recovered" in body and "<details" in body
    assert _CRK_PSK in body
    # The unrecovered network is still listed, with no badge/passphrase of its own.
    assert "Other Net" in body
    assert body.count(">recovered</span>") == 1


def test_networks_passphrase_withheld_when_auth_off(monkeypatch, tmp_path):
    # auth = none: the badge still shows (not a secret) but the passphrase and
    # the disclosure never render.
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
        networks=_nets("My Network"),
        access_points=_aps(("My Network", _CRK_BSSID)),
        recovered=_recovered_one())
    body = client.get("/networks").get_data(as_text=True)
    assert "recovered" in body
    assert _CRK_PSK not in body and "<details" not in body


def test_networks_passphrase_hidden_by_show_passphrases_false(monkeypatch, tmp_path):
    # auth on but show_passphrases = false: badge + a muted 'hidden' note, never
    # the passphrase.
    client, _ = _client(
        monkeypatch, tmp_path, dict(BASIC, show_passphrases=False),
        output_mode="per-ssid", networks=_nets("My Network"),
        access_points=_aps(("My Network", _CRK_BSSID)),
        recovered=_recovered_one())
    body = client.get("/networks", headers=_basic()).get_data(as_text=True)
    assert "recovered" in body
    assert _CRK_PSK not in body
    assert "show_passphrases = true" in body


def test_networks_ap_view_shows_passphrase_for_the_radio(monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=_aps(("My Network", _CRK_BSSID),
                           ("Other Net", "00:00:5E:00:53:BB")),
        recovered=_recovered_one())
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert _CRK_PSK in body
    # Only the recovered radio carries the badge.
    assert body.count(">recovered</span>") == 1


# A rogue address (an AP-less capture's) that collected three names from two
# clients in one run, with a result for one client's "Cafe Guest" only.
_ROGUE = "00:00:5E:00:53:7E"
_ROGUE_KEYS = [(_ROGUE, "00:00:5E:00:53:E1", "Cafe Guest"),
               (_ROGUE, "00:00:5E:00:53:E1", "My Network"),
               (_ROGUE, "00:00:5E:00:53:E2", "Library WiFi")]


def _rogue_result():
    return _FakeRecovered([(_ROGUE, "Cafe Guest", "pw-cafe", "00:00:5E:00:53:E1")])


def test_networks_rogue_address_lends_its_passphrase_to_no_other_name(
        monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ssid",
        networks=_nets("Cafe Guest", "My Network", "Library WiFi"),
        access_points=[{"bssid": _ROGUE, "handshakes": 3,
                        "essids": ["Cafe Guest", "Library WiFi", "My Network"]}],
        apless_keys=_ROGUE_KEYS, recovered=_rogue_result())
    body = client.get("/networks", headers=_basic()).get_data(as_text=True)
    assert body.count(">recovered</span>") == 1
    assert body.count("pw-cafe") == 1
    row = body.split("Cafe Guest", 1)[1].split("</tr>", 1)[0]
    assert "pw-cafe" in row
    assert _ROGUE + " · client 00:00:5E:00:53:E1" in row


def test_networks_ap_view_labels_a_rogue_address_result_with_its_network(
        monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=[{"bssid": _ROGUE, "handshakes": 3,
                        "essids": ["Cafe Guest", "Library WiFi", "My Network"]}],
        apless_keys=_ROGUE_KEYS, recovered=_rogue_result())
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert body.count("pw-cafe") == 1
    assert "Cafe Guest · client 00:00:5E:00:53:E1" in body
    assert "Passphrase: <code>" not in body


def test_networks_ap_view_says_a_rogue_address_is_not_an_access_point(
        monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ap",
        access_points=_aps(("My Network", _CRK_BSSID)) + [
            {"bssid": _ROGUE, "handshakes": 3, "apless": True,
             "essids": ["Cafe Guest", "Library WiFi", "My Network"]}])
    body = client.get("/networks?view=ap").get_data(as_text=True)
    assert "1 access point(s) captured" in body
    assert "Not an access point" in body
    assert 'data-label="rogue address"' in body
    assert body.count('data-label="access point"') == 1


def test_networks_rogue_address_location_is_never_shown(monkeypatch, tmp_path):
    # Where the device was when phones answered isn't where their networks are.
    rows = [{"bssid": _ROGUE, "handshakes": 1, "apless": True,
             "essids": ["Cafe Guest"]}]
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ssid",
        networks=_nets("Cafe Guest"), access_points=rows,
        geo=_geo_one(bssid=_ROGUE))
    assert _GEO_COORDS not in client.get(
        "/networks", headers=_basic()).get_data(as_text=True)
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap", access_points=rows,
        geo=_geo_one(bssid=_ROGUE))
    assert _GEO_COORDS not in client.get(
        "/networks?view=ap", headers=_basic()).get_data(as_text=True)


def test_networks_result_for_another_name_at_a_captured_ap_is_not_shown(
        monkeypatch, tmp_path):
    # The AP was captured as "My Network"; a result for "Office" at the same
    # address belongs to a network that wasn't captured.
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=_aps(("My Network", _CRK_BSSID)),
        recovered=_FakeRecovered([(_CRK_BSSID, "Office", _CRK_PSK)]))
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert _CRK_PSK not in body and ">recovered</span>" not in body


def test_networks_passphrase_is_escaped(monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ssid",
        networks=_nets("My Network"),
        access_points=_aps(("My Network", _CRK_BSSID)),
        recovered=_FakeRecovered([(_CRK_BSSID, "My Network", "a<b>&c")]))
    body = client.get("/networks", headers=_basic()).get_data(as_text=True)
    assert "a&lt;b&gt;&amp;c" in body and "a<b>&c" not in body


def test_networks_no_recovered_service_is_benign(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC, output_mode="per-ssid",
                        networks=_nets("My Network"))      # recovered=None
    body = client.get("/networks", headers=_basic()).get_data(as_text=True)
    # No recovered badge or passphrase disclosure on any row (the import control's
    # own text mentions "recovered", so check for the markers, not the word).
    assert ">recovered</span>" not in body and 'class="crk-d"' not in body


def test_dashboard_navcard_shows_recovered_count_when_present(monkeypatch, tmp_path):
    status = dict(_status([]))
    status["capture"] = dict(status["capture"], recovered_aps=3)
    html = web._render_status(status)
    assert "3 of 19 access point(s) recovered" in html


def test_dashboard_navcard_omits_recovered_count_when_absent(monkeypatch, tmp_path):
    html = web._render_status(_status([]))      # no recovered_aps key
    assert "recovered" not in html


# -- location annotation on /networks --------------------------------------
# Invented data only: RFC 7042 MACs and generic coordinates (12.34567, -45.67890).
_GEO_BSSID = "00:00:5E:00:53:AA"
_GEO_LAT = 12.34567
_GEO_LON = -45.6789
_GEO_COORDS = "12.34567, -45.67890"      # 5-decimal display form


def _loc(cls="recorded", source="gpsd", label="onboard GPS",
         lat=_GEO_LAT, lon=_GEO_LON):
    from kestrel_pi.geo import Location
    return Location(lat=lat, lon=lon, cls=cls, source=source, label=label,
                    when="2026-01-01T00:00:00Z")


def _geo_one(loc=None, bssid=_GEO_BSSID):
    return _FakeGeo({bssid: loc or _loc()})


def test_networks_location_recorded_with_auth_on(monkeypatch, tmp_path):
    # AP view, web auth on, show_locations default true: the located radio gets
    # the recorded marker and an OpenStreetMap link with the 5-decimal coords.
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=_aps(("My Network", _GEO_BSSID)),
        geo=_geo_one())
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert 'class="geo"' in body
    assert "recorded, onboard GPS" in body
    assert _GEO_COORDS in body
    assert "openstreetmap.org" in body and "mlat=12.34567" in body
    assert 'class="geo-legend"' in body


def test_networks_location_estimated_shows_source(monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=_aps(("My Network", _GEO_BSSID)),
        geo=_geo_one(_loc(cls="estimated", source="wigle-search", label="WiGLE")))
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert "estimated, WiGLE" in body
    assert _GEO_COORDS in body


def test_networks_location_withheld_when_auth_off(monkeypatch, tmp_path):
    # auth = none: nothing location-related renders (no marker, no coords, no link).
    client, _ = _client(
        monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ap",
        access_points=_aps(("My Network", _GEO_BSSID)),
        geo=_geo_one())
    body = client.get("/networks?view=ap").get_data(as_text=True)
    assert 'class="geo"' not in body
    assert _GEO_COORDS not in body and "openstreetmap" not in body


def test_networks_location_hidden_by_show_locations_false(monkeypatch, tmp_path):
    # auth on but show_locations = false: a muted 'location hidden' marker, never
    # the coordinates or the map link.
    client, _ = _client(
        monkeypatch, tmp_path, dict(BASIC, show_locations=False),
        output_mode="per-ap", access_points=_aps(("My Network", _GEO_BSSID)),
        geo=_geo_one())
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert "location hidden" in body
    assert _GEO_COORDS not in body and "openstreetmap" not in body
    # The class marker still identifies which kind, by text not colour.
    assert "recorded, onboard GPS" in body


def test_networks_unlocated_radio_has_no_geo_block(monkeypatch, tmp_path):
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=_aps(("My Network", _GEO_BSSID),
                           ("Other Net", "00:00:5E:00:53:BB")),
        geo=_geo_one())           # only the first radio is located
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert body.count('class="geo"') == 1      # exactly the located radio


def test_networks_location_by_network_representative_and_plusN(monkeypatch, tmp_path):
    # Two located radios under one name: the representative is the most-recently
    # captured, and a "+1" hint flags the other located radio.
    aps = [
        {"bssid": _GEO_BSSID, "essids": ["My Network"], "handshakes": 1,
         "last_seen": 100},
        {"bssid": "00:00:5E:00:53:BB", "essids": ["My Network"], "handshakes": 1,
         "last_seen": 200},
    ]
    geo = _FakeGeo({
        _GEO_BSSID: _loc(lat=1.0, lon=2.0),
        "00:00:5E:00:53:BB": _loc(lat=_GEO_LAT, lon=_GEO_LON),   # newest radio
    })
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ssid",
        networks=_nets("My Network"), access_points=aps, geo=geo)
    body = client.get("/networks", headers=_basic()).get_data(as_text=True)
    assert _GEO_COORDS in body          # the newest radio's coords represent it
    assert "1.00000, 2.00000" not in body
    assert "geo-more" in body and ">+1<" in body


def test_networks_no_geo_service_is_benign(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC, output_mode="per-ap",
                        access_points=_aps(("My Network", _GEO_BSSID)))  # geo=None
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert 'class="geo"' not in body and 'class="geo-legend"' not in body


def test_networks_location_source_label_is_escaped(monkeypatch, tmp_path):
    # An unknown source becomes the label verbatim; it must be HTML-escaped.
    client, _ = _client(
        monkeypatch, tmp_path, BASIC, output_mode="per-ap",
        access_points=_aps(("My Network", _GEO_BSSID)),
        geo=_geo_one(_loc(cls="estimated", source="x<b>&y", label="x<b>&y")))
    body = client.get("/networks?view=ap", headers=_basic()).get_data(as_text=True)
    assert "x&lt;b&gt;&amp;y" in body and "estimated, x<b>&y" not in body


# -- recovered import upload (/recovered/import) -----------------------------
def _potfile_upload(data):
    return {"potfile": (io.BytesIO(data), "results.potfile")}


def _redirect_banner(resp):
    # The import route is POST-redirect-GET; read the (kind, text) banner it put
    # in the redirect's query rather than following it (which would need the
    # basic-auth header re-sent).
    from urllib.parse import parse_qs, urlsplit

    q = parse_qs(urlsplit(resp.headers["Location"]).query)
    if "err" in q:
        return "err", q["err"][0]
    if "msg" in q:
        return "msg", q["msg"][0]
    return None, None


def test_networks_import_form_shown_only_with_web_auth(monkeypatch, tmp_path):
    off, _ = _client(monkeypatch, tmp_path, {"auth": "none"},
                     networks=_nets("My Network"))
    assert "Import results" not in off.get("/networks").get_data(as_text=True)
    on, _ = _client(monkeypatch, tmp_path, BASIC, networks=_nets("My Network"))
    body = on.get("/networks", headers=_basic()).get_data(as_text=True)
    assert "Import results" in body and "Import recovered results:" in body
    assert 'action="/recovered/import"' in body and 'type="file"' in body


def test_recovered_import_success_shows_summary(monkeypatch, tmp_path):
    fake = _FakeRecovered(ingest_result={"imported": 2, "skipped": 1})
    client, _ = _client(monkeypatch, tmp_path, BASIC, networks=_nets("x"),
                        recovered=fake)
    token = _csrf(client.get("/networks", headers=_basic()).get_data(as_text=True))
    resp = client.post("/recovered/import", headers=_basic(),
                       data={"csrf": token, "view": "ssid",
                             **_potfile_upload(b"00005e0053aa:00005e005301:My Net:pw\n")},
                       content_type="multipart/form-data")
    assert resp.status_code == 303
    assert _redirect_banner(resp) == ("msg", "Imported 2 record(s); skipped 1 line(s).")
    assert len(fake.ingested) == 1                 # the file reached ingest()


def test_recovered_import_requires_csrf(monkeypatch, tmp_path):
    fake = _FakeRecovered(ingest_result={"imported": 1, "skipped": 0})
    client, _ = _client(monkeypatch, tmp_path, BASIC, recovered=fake)
    resp = client.post("/recovered/import", headers=_basic(),
                       data={"view": "ssid", **_potfile_upload(b"x")},
                       content_type="multipart/form-data")
    kind, text = _redirect_banner(resp)
    assert kind == "err" and "out of date" in text
    assert fake.ingested == []                     # nothing imported without CSRF


def test_recovered_import_refused_when_auth_off(monkeypatch, tmp_path):
    fake = _FakeRecovered(ingest_result={"imported": 1, "skipped": 0})
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, recovered=fake)
    resp = client.post("/recovered/import",
                       data={"csrf": "x", **_potfile_upload(b"x")},
                       content_type="multipart/form-data")
    kind, text = _redirect_banner(resp)
    assert kind == "err" and "Turn on the web login" in text
    assert fake.ingested == []


def test_recovered_import_rejects_oversize(monkeypatch, tmp_path):
    fake = _FakeRecovered(ingest_result={"imported": 0, "skipped": 0})
    client, _ = _client(monkeypatch, tmp_path, BASIC, recovered=fake,
                        recovered_cfg={"max_import_mb": 1})
    token = _csrf(client.get("/networks", headers=_basic()).get_data(as_text=True))
    big = b"x" * (1024 * 1024 + 1)                  # one byte over the 1 MB cap
    resp = client.post("/recovered/import", headers=_basic(),
                       data={"csrf": token, **_potfile_upload(big)},
                       content_type="multipart/form-data")
    kind, text = _redirect_banner(resp)
    assert kind == "err" and "larger than the 1 MB limit" in text
    assert fake.ingested == []                     # rejected before ingest


def test_recovered_import_no_file_selected(monkeypatch, tmp_path):
    fake = _FakeRecovered()
    client, _ = _client(monkeypatch, tmp_path, BASIC, recovered=fake)
    token = _csrf(client.get("/networks", headers=_basic()).get_data(as_text=True))
    resp = client.post("/recovered/import", headers=_basic(), data={"csrf": token})
    kind, text = _redirect_banner(resp)
    assert kind == "err" and "No file selected." in text
    assert fake.ingested == []


def test_networks_renders_import_banner(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"},
                        networks=_nets("x"))
    ok = client.get("/networks?msg=Imported+3+records").get_data(as_text=True)
    assert "Imported 3 records" in ok and 'class="msg"' in ok
    bad = client.get("/networks?err=That+failed").get_data(as_text=True)
    assert "That failed" in bad and "msg err" in bad    # error styling


def test_dashboard_navcard_shows_network_and_ap_counts(monkeypatch, tmp_path):
    html = web._render_status(_status([]))
    assert ("240 handshake(s)" in html and "19 access point(s)" in html
            and "12 network(s)" in html)


def test_networks_has_last_seen_column_and_sort_toggle(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
                        networks=_nets("HomeWiFi"))
    body = client.get("/networks").get_data(as_text=True)
    assert "<th>last seen</th>" in body
    assert "Sort:" in body and "Recently captured" in body
    # No timestamp on the fake row -> "never".
    assert "never" in body


def test_networks_sort_recent_orders_by_last_seen(monkeypatch, tmp_path):
    # Names chosen so alphabetical and recency disagree.
    rows = [{"essid": "Alpha", "bssids": 1, "handshakes": 1, "last_seen": 100},
            {"essid": "Zeta", "bssids": 1, "handshakes": 1, "last_seen": 9_000}]
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, output_mode="per-ssid",
                        networks=rows)
    by_name = client.get("/networks").get_data(as_text=True)
    assert by_name.index("Alpha") < by_name.index("Zeta")        # default: name
    by_recent = client.get("/networks?sort=recent").get_data(as_text=True)
    assert by_recent.index("Zeta") < by_recent.index("Alpha")    # newest first
    # The active sort tab is marked, and links keep the sort.
    assert 'class="on"' in by_recent and "sort=recent" in by_recent


def test_networks_sort_carries_through_search_and_view(monkeypatch, tmp_path):
    rows = [{"essid": "Alpha", "bssids": 1, "handshakes": 1, "last_seen": 1}]
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, networks=rows,
                        access_points=_aps(("Alpha", "AA:BB:CC:00:00:01")))
    body = client.get("/networks?sort=recent").get_data(as_text=True)
    # The search form and the view toggle both preserve sort=recent.
    assert '<input type="hidden" name="sort" value="recent">' in body
    assert "sort=recent" in body and "view=ap" in body


# -- release-update card + /update route (updates plugin) --------------------
def _update_client(monkeypatch, tmp_path, web_cfg=None, state=None,
                   enabled=True, replies=None):
    pytest.importorskip("flask")
    from kestrel_pi.loader import PluginRecord
    web_cfg = web_cfg if web_cfg is not None else BASIC
    sent = []

    def fake_apply(change):
        sent.append(change)
        return (replies or [{"ok": True, "update": "apply"}]).pop(0)

    monkeypatch.setattr(web, "apply_change", fake_apply)
    monkeypatch.setattr(web, "_read_update_state", lambda path=None: dict(state or {}))
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: None)
    daemon = _FakeDaemon(web_cfg, {"enabled": False})
    rec = PluginRecord("updates", "/x/updates.py")
    rec.capabilities = ("network", "ui")
    rec.state, rec.reason = ("loaded", "") if enabled else ("disabled", "off")
    daemon.loader.records["updates"] = rec
    daemon.config["plugins"]["updates"] = {"enabled": enabled}
    return web.create_app(daemon).test_client(), sent


_OFFERABLE = {"update_available": True, "offerable": True, "latest": "0.5.0"}
_REFLASH = {"update_available": True, "offerable": False, "latest": "0.6.0",
            "reason": "the base image changed"}


def test_update_card_absent_without_auth(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, web_cfg={"auth": "none"},
                               state=_OFFERABLE)
    assert "Update available" not in client.get("/").get_data(as_text=True)


def test_update_card_absent_when_plugin_disabled(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, state=_OFFERABLE, enabled=False)
    assert "Update available" not in client.get("/", headers=_basic()).get_data(as_text=True)


def test_update_card_absent_when_up_to_date(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path,
                               state={"update_available": False, "installed": "0.5.0"})
    assert "Update available" not in client.get("/", headers=_basic()).get_data(as_text=True)


def test_update_card_offers_the_upgrade_button(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "Update available" in page
    assert ">Upgrade to 0.5.0</button>" in page
    assert 'action="/update' in page
    # free content (heading, text, form) needs the padded card, unlike .srow rows
    assert '<div class="card pad"><h3>Update available</h3>' in page
    assert ".card.pad{padding:" in page


def test_update_card_shows_needs_reflash_without_a_button(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, state=_REFLASH)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "needs a reflash" in page
    assert "the base image changed" in page
    assert '<div class="card pad"><h3>Update available</h3>' in page
    assert "Upgrade to" not in page           # no in-place button


def test_update_apply_asks_to_confirm_first(monkeypatch, tmp_path):
    client, sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "apply"})
    body = resp.get_data(as_text=True)
    # The confirm page, not the apply: a stray tap never upgrades.
    assert sent == []
    assert "Upgrade to 0.5.0?" in body and 'name="confirm" value="yes"' in body
    # It spells out the sequence; the backup step is absent (backup not set up).
    assert "stop capture" in body
    assert "pausing training" in body
    assert "stop the plugin daemon" in body
    assert "back up the latest capture data" not in body


def test_update_confirm_names_the_backup_step_when_backup_is_set_up():
    pytest.importorskip("flask")
    control = {"csrf": "tok", "qs": "", "ready": True,
               "enabled": {"updates": True, "backup": True},
               "backup_ready": True}
    page = web._render_update_confirm(control, {"latest": "0.5.0"})
    assert "back up the latest capture data and the learning model" in page
    assert "cancel the update" in page
    # The network sentence names the backup when a pre-update backup runs.
    assert "the download and the backup use the network" in page


def test_update_confirm_omits_the_backup_step_when_not_set_up():
    pytest.importorskip("flask")
    control = {"csrf": "tok", "qs": "", "ready": True,
               "enabled": {"updates": True, "backup": True},
               "restore_ready": False}  # the device key is not installed yet
    page = web._render_update_confirm(control, {"latest": "0.5.0"})
    assert "back up the latest capture data" not in page
    # ...and the network sentence drops the backup mention too.
    assert "Only the download uses the network" in page
    assert "the backup use the network" not in page


def test_update_confirm_warns_on_a_single_link_and_points_at_recovery(monkeypatch):
    pytest.importorskip("flask")
    monkeypatch.setattr(web, "management_addresses",
                        lambda *a, **k: [("bnep0", "172.20.10.2"), ("wlan0", None)])
    control = {"csrf": "tok", "qs": "", "ready": True,
               "enabled": {"updates": True}, "restore_ready": False}
    page = web._render_update_confirm(control, {"latest": "0.5.0"})
    # Only bnep0 has an address -> the sharp single-link warning, naming the iface.
    assert "reachable on only one connection right now (bnep0)" in page
    # ...and it always points at the boot-folder Wi-Fi recovery.
    assert "kestrel-wifi.txt" in page


def test_update_confirm_softer_note_when_two_links_are_up(monkeypatch):
    pytest.importorskip("flask")
    monkeypatch.setattr(web, "management_addresses",
                        lambda *a, **k: [("bnep0", "172.20.10.2"),
                                         ("wlan0", "192.168.1.90")])
    control = {"csrf": "tok", "qs": "", "ready": True,
               "enabled": {"updates": True}, "restore_ready": False}
    page = web._render_update_confirm(control, {"latest": "0.5.0"})
    # Two links up -> the softer Bluetooth-PAN heads-up, not the single-link one.
    assert "reachable on only one connection right now" not in page
    assert "if your only link is Bluetooth PAN" in page
    assert "kestrel-wifi.txt" in page


def test_wbr_breaks_hosts_and_paths_but_not_decimals():
    pytest.importorskip("flask")
    assert web._wbr("war-mango.DDNS.net") == "war-mango.<wbr>DDNS.<wbr>net"
    assert web._wbr("pi@host:/srv/x") == "pi@<wbr>host:<wbr>/<wbr>srv/<wbr>x"
    # Decimals and versions keep their dots (no mid-number break).
    assert web._wbr("393.7") == "393.7"
    assert web._wbr("0.4.8") == "0.4.8"
    # Escaped entities carry no @/./:/ , so they pass through untouched.
    assert web._wbr(web._esc("a & b")) == web._esc("a & b")


def test_update_apply_confirm_goes_through_the_root_helper(monkeypatch, tmp_path):
    client, sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE,
                                  replies=[{"ok": True, "update": "apply"}])
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "apply",
                             "confirm": "yes", "tag": "0.5.0"})
    assert resp.status_code == 200
    assert sent == [{"target": "update", "action": "apply", "tag": "0.5.0",
                     "no_backup": False}]
    assert "Upgrading" in resp.get_data(as_text=True)


def test_update_confirm_page_carries_the_confirmed_tag(monkeypatch, tmp_path):
    client, _sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    body = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "apply"}).get_data(as_text=True)
    assert 'name="tag" value="0.5.0"' in body


def test_update_apply_refused_when_the_offer_changed_since_confirming(monkeypatch,
                                                                     tmp_path):
    # Confirmed 0.4.9, but a check since moved the offer to 0.5.0: never install
    # something other than what the operator confirmed.
    client, sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "apply",
                             "confirm": "yes", "tag": "0.4.9"})
    assert resp.status_code == 400 and sent == []
    assert "changed since you confirmed" in resp.get_data(as_text=True)


def test_update_apply_refused_when_not_offerable_server_side(monkeypatch, tmp_path):
    # A stale button whose state has since flipped to reflash must not apply.
    client, sent = _update_client(monkeypatch, tmp_path, state=_REFLASH)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    # Forge the submit (the real card shows no button here) to prove the guard.
    resp = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "apply",
                             "confirm": "yes"})
    assert resp.status_code == 400 and sent == []
    assert "No in-place update is available" in resp.get_data(as_text=True)


def test_update_post_without_csrf_is_refused(monkeypatch, tmp_path):
    client, sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    resp = client.post("/update", headers=_basic(),
                       data={"action": "apply", "confirm": "yes"})
    assert resp.status_code == 400 and sent == []


def test_update_unknown_action_changes_nothing(monkeypatch, tmp_path):
    client, sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "wat"})
    assert sent == []
    assert "Nothing changed." in resp.get_data(as_text=True)


# -- surfacing a failed update + the "update without a fresh backup" path -----

def test_update_card_surfaces_a_backup_failure_with_retry(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    monkeypatch.setattr(web, "_read_update_run_state", lambda path=None: {
        "status": "error",
        "detail": "backup before updating failed (exit 10); nothing changed"})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "The last update attempt failed." in body
    assert "backup before updating failed" in body
    assert "update without a fresh backup" in body          # the verdict text
    assert "Retry without a fresh backup" in body           # the one-tap button
    assert 'name="no_backup" value="yes"' in body


def test_update_card_restart_failure_warns_against_blind_retry(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    monkeypatch.setattr(web, "_read_update_run_state", lambda path=None: {
        "status": "error",
        "detail": "installed 0.5.0 but restart failed (...); rolled back"})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "The last update attempt failed." in body
    assert "check diagnostics before retrying" in body
    # Not a backup-class failure, so no skip-backup retry button.
    assert "Retry without a fresh backup" not in body


def test_update_card_interrupted_update_says_it_was_cut_short(monkeypatch, tmp_path):
    # The recovery's detail also says "rolled back", but the new version never
    # failed: the card must not claim it "did not come up".
    client, _ = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    monkeypatch.setattr(web, "_read_update_run_state", lambda path=None: {
        "status": "error",
        "detail": "the update to 0.5.0 was interrupted and has been rolled back"})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "The last update attempt failed." in body
    assert "cut short, by a power cut or a crash" in body
    assert "safe to retry" in body
    assert "did not come up" not in body
    assert "Retry without a fresh backup" not in body


def test_update_card_clean_when_last_run_ok(monkeypatch, tmp_path):
    client, _ = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    monkeypatch.setattr(web, "_read_update_run_state", lambda path=None: {
        "status": "ok", "detail": "updated to 0.4.0"})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "The last update attempt failed." not in body
    assert "Upgrade to 0.5.0" in body


def test_update_confirm_offers_skip_backup_checkbox(monkeypatch):
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: None)
    ctl = {"ready": True, "csrf": "t0ken", "qs": "", "token": "",
           "enabled": {"backup": True}, "backup_ready": True}
    state = {"latest": "0.5.0"}
    off = web._render_update_confirm(ctl, state)
    assert 'name="no_backup" value="yes"' in off and " checked" not in off.split(
        'name="no_backup"')[1][:40]
    # Arriving via the retry-without-backup path pre-ticks the box.
    on = web._render_update_confirm(ctl, state, no_backup=True)
    assert 'name="no_backup" value="yes" checked' in on
    assert "skip the pre-update backup" in on.lower()


def test_update_confirm_no_checkbox_without_a_backup(monkeypatch):
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: None)
    ctl = {"ready": True, "csrf": "t", "qs": "", "token": "",
           "enabled": {"backup": False}, "backup_ready": False}
    body = web._render_update_confirm(ctl, {"latest": "0.5.0"}, no_backup=True)
    assert 'name="no_backup"' not in body        # nothing to skip


def test_update_submit_threads_no_backup_through(monkeypatch, tmp_path):
    client, sent = _update_client(monkeypatch, tmp_path, state=_OFFERABLE)
    page = client.get("/", headers=_basic()).get_data(as_text=True)
    resp = client.post("/update", headers=_basic(),
                       data={"csrf": _csrf(page), "action": "apply",
                             "confirm": "yes", "tag": "0.5.0", "no_backup": "yes"})
    assert resp.status_code == 200
    assert sent == [{"target": "update", "action": "apply", "tag": "0.5.0",
                     "no_backup": True}]


# -- generic plugin row buttons (__actions__ + /plugins/<name>/<path>) -------
# The five bespoke button routes (backup/restore, remote-train, update-check,
# wpa-sec recovered) are gone: a plugin now declares up to two row buttons via
# __actions__/webhook_actions and renders/handles them in its own on_webhook.
# These tests cover the generic core mechanism; each plugin's own behaviour is
# tested with the plugin (test_reference_plugins.py, test_updates.py).
class _FakeActionPlugin:
    """A minimal loaded plugin for exercising the generic row-button mechanism:
    a controllable action list and an on_webhook that records the call and
    returns whatever marker/result the test wants."""

    def __init__(self, actions=(), handler=None):
        self._actions = tuple(actions)
        self._handler = handler
        self.calls = []
        self.context = types.SimpleNamespace(form_csrf="", web_authed=False)

    def webhook_actions(self):
        return self._actions

    def on_webhook(self, path, request):
        self.calls.append((path, request.method, self.context.form_csrf,
                           self.context.web_authed))
        return self._handler(path, request) if self._handler else None


def _action_client(monkeypatch, tmp_path, web_cfg=None, enabled=True,
                   actions=(), handler=None):
    pytest.importorskip("flask")
    from kestrel_pi.loader import PluginRecord
    web_cfg = web_cfg if web_cfg is not None else BASIC
    monkeypatch.setattr(web, "iface_ipv4", lambda iface: None)
    monkeypatch.setattr(web, "ACK_FILE", str(tmp_path / "no-ack"))
    daemon = _FakeDaemon(web_cfg, {"enabled": False})
    rec = PluginRecord("demo", "/x/demo.py")
    rec.capabilities = ("ui",)
    rec.state = "loaded" if enabled else "disabled"
    rec.reason = "" if enabled else "off"
    plugin = _FakeActionPlugin(actions=actions, handler=handler)
    rec.instance = plugin
    daemon.loader.records["demo"] = rec
    daemon.config["plugins"]["demo"] = {"enabled": enabled}
    return web.create_app(daemon).test_client(), plugin


def test_get_action_renders_as_a_navigation_button(monkeypatch, tmp_path):
    client, _ = _action_client(
        monkeypatch, tmp_path,
        actions=[{"label": "Show", "path": "view", "method": "get"}])
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    assert ">Show</button>" in page
    assert 'method="get" action="/plugins/demo/view"' in page


def test_post_action_renders_with_a_csrf_field(monkeypatch, tmp_path):
    client, _ = _action_client(
        monkeypatch, tmp_path,
        actions=[{"label": "Go", "path": "act", "method": "post"}])
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    assert ">Go</button>" in page
    assert 'method="post" action="/plugins/demo/act"' in page
    assert 'name="csrf"' in page            # a POST button carries the token


def test_actions_absent_without_web_auth(monkeypatch, tmp_path):
    client, _ = _action_client(
        monkeypatch, tmp_path, web_cfg={"auth": "none"},
        actions=[{"label": "Show", "path": "view"}])
    page = client.get("/plugins").get_data(as_text=True)
    assert ">Show</button>" not in page     # read-only: no action buttons


def test_actions_absent_when_the_plugin_is_disabled(monkeypatch, tmp_path):
    client, _ = _action_client(
        monkeypatch, tmp_path, enabled=False,
        actions=[{"label": "Show", "path": "view"}])
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    assert ">Show</button>" not in page


def test_at_most_two_actions_are_shown_in_order(monkeypatch, tmp_path):
    client, _ = _action_client(monkeypatch, tmp_path, actions=[
        {"label": "Second", "path": "b", "order": 2},
        {"label": "First", "path": "a", "order": 1},
        {"label": "Third", "path": "c", "order": 3},   # capped away (only 2)
    ])
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    assert ">First</button>" in page and ">Second</button>" in page
    assert ">Third</button>" not in page
    assert page.index(">First</button>") < page.index(">Second</button>")


def test_action_buttons_are_grouped_in_one_right_aligned_box(monkeypatch, tmp_path):
    # Both action buttons live inside a single ``.rowactions`` box so they stay
    # together on one line and wrap below as a unit, instead of each floating
    # right onto its own staggered row.
    client, _ = _action_client(monkeypatch, tmp_path, actions=[
        {"label": "First", "path": "a", "order": 1},
        {"label": "Second", "path": "b", "order": 2},
    ])
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    assert page.count('<div class="rowactions">') == 1
    box = page.split('<div class="rowactions">', 1)[1]
    assert box.index(">First</button>") < box.index(">Second</button>") \
        < box.index("</div>")


def test_get_route_wraps_a_PluginPage_in_the_shared_shell(monkeypatch, tmp_path):
    def handler(path, request):
        from kestrel_pi.plugins import PluginPage
        return PluginPage("demo title - Kestrel", "<h1>Hello body</h1>")

    client, plugin = _action_client(monkeypatch, tmp_path, handler=handler)
    resp = client.get("/plugins/demo/view", headers=_basic())
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "<title>demo title - Kestrel</title>" in body
    assert "<h1>Hello body</h1>" in body
    assert "docfoot" in body                       # the shared page shell
    assert plugin.calls[0][0:2] == ("view", "GET")


def test_plugin_pages_open_with_the_standard_links_back(monkeypatch, tmp_path):
    # The shell, not each plugin, adds "← Plugins · Dashboard" above every
    # plugin page, in this order and wording, so it can't drift between plugins.
    def handler(path, request):
        from kestrel_pi.plugins import PluginPage
        return PluginPage("t", "<h1>Hello body</h1>")

    client, _ = _action_client(monkeypatch, tmp_path, handler=handler)
    body = client.get("/plugins/demo/view", headers=_basic()).get_data(as_text=True)
    links = ('<p><a href="/plugins">&larr; Plugins</a> &middot; '
             '<a href="/">Dashboard</a></p>')
    assert links + "<h1>Hello body</h1>" in body
    # A token login keeps its token on both links.
    client, _ = _action_client(monkeypatch, tmp_path, handler=handler,
                               web_cfg={"auth": "token", "token": "T0k"})
    body = client.get("/plugins/demo/view?token=T0k").get_data(as_text=True)
    assert ('<a href="/plugins?token=T0k">&larr; Plugins</a> &middot; '
            '<a href="/?token=T0k">Dashboard</a>') in body


def test_get_route_needs_no_auth_or_csrf(monkeypatch, tmp_path):
    # A GET is plain navigation to a page the plugin renders (it gates its own
    # sensitive data on web_authed), so it is reachable with auth off.
    called = {}

    def handler(path, request):
        from kestrel_pi.plugins import PluginPage
        called["web_authed"] = request  # marker; context read below
        return PluginPage("t", "<p>ok</p>")

    client, plugin = _action_client(monkeypatch, tmp_path,
                                    web_cfg={"auth": "none"}, handler=handler)
    resp = client.get("/plugins/demo/view")
    assert resp.status_code == 200 and "<p>ok</p>" in resp.get_data(as_text=True)
    # context.web_authed is False when the login is off.
    assert plugin.calls[0][3] is False


def test_post_route_turns_a_PluginRedirect_into_a_banner(monkeypatch, tmp_path):
    def handler(path, request):
        from kestrel_pi.plugins import PluginRedirect
        return PluginRedirect("Done.")

    client, plugin = _action_client(monkeypatch, tmp_path, handler=handler)
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    resp = client.post("/plugins/demo/act", headers=_basic(),
                       data={"csrf": _csrf(page)})
    assert resp.status_code == 303
    assert resp.headers["Location"] == "/plugins?msg=Done."
    # ...and the plugins page renders that banner on the follow-up GET.
    follow = client.get("/plugins?msg=Done.", headers=_basic()).get_data(as_text=True)
    assert "Done." in follow
    assert plugin.calls and plugin.calls[0][0:2] == ("act", "POST")


def test_post_route_error_redirect_uses_the_err_param(monkeypatch, tmp_path):
    def handler(path, request):
        from kestrel_pi.plugins import PluginRedirect
        return PluginRedirect("nope", error=True)

    client, _ = _action_client(monkeypatch, tmp_path, handler=handler)
    page = client.get("/plugins", headers=_basic()).get_data(as_text=True)
    resp = client.post("/plugins/demo/act", headers=_basic(),
                       data={"csrf": _csrf(page)})
    assert resp.status_code == 303 and resp.headers["Location"] == "/plugins?err=nope"


def test_post_route_requires_csrf(monkeypatch, tmp_path):
    called = {"n": 0}

    def handler(path, request):
        called["n"] += 1

    client, _ = _action_client(monkeypatch, tmp_path, handler=handler)
    resp = client.post("/plugins/demo/act", headers=_basic(), data={})
    assert resp.status_code == 400 and called["n"] == 0


def test_post_route_requires_web_auth(monkeypatch, tmp_path):
    # With the login off the dashboard is read-only, so a privileged POST to a
    # plugin is refused before the plugin's on_webhook runs - like every core
    # control POST.
    called = {"n": 0}

    def handler(path, request):
        called["n"] += 1

    client, _ = _action_client(monkeypatch, tmp_path, web_cfg={"auth": "none"},
                               handler=handler)
    resp = client.post("/plugins/demo/act", data={})
    assert resp.status_code == 403 and called["n"] == 0


def test_route_passes_the_csrf_token_to_the_plugin(monkeypatch, tmp_path):
    # The plugin gets the page's CSRF token (for a confirm form it renders) and
    # the signed-in flag per request.
    def handler(path, request):
        from kestrel_pi.plugins import PluginPage
        return PluginPage("t", "token=[" + request.args.get("probe", "") + "]")

    client, plugin = _action_client(monkeypatch, tmp_path, handler=handler)
    client.get("/plugins/demo/view", headers=_basic())
    # form_csrf is a non-empty token, web_authed True under basic auth.
    assert plugin.calls[0][2] and plugin.calls[0][3] is True


def test_route_passes_through_a_tuple_and_none(monkeypatch, tmp_path):
    def handler(path, request):
        return ("plain", 201) if path == "tuple" else None

    client, _ = _action_client(monkeypatch, tmp_path, handler=handler)
    tup = client.get("/plugins/demo/tuple", headers=_basic())
    assert tup.status_code == 201 and tup.get_data(as_text=True) == "plain"
    nothing = client.get("/plugins/demo/none", headers=_basic())
    assert nothing.status_code == 204


def test_unknown_plugin_route_is_404(monkeypatch, tmp_path):
    client, _ = _action_client(monkeypatch, tmp_path)
    assert client.get("/plugins/nope/x", headers=_basic()).status_code == 404


# -- documentation footer + user-guide page ------------------------------
def test_every_page_has_a_documentation_footer():
    # _page() appends a Documentation link to the user guide on every page.
    html = web._render_status(_status([]))
    assert "docfoot" in html
    assert "href='/guide'" in html
    assert ">Documentation<" in html


def test_guide_index_renders():
    # /guide is now a table of contents, not the whole guide in one scroll.
    html = web._render_guide({"qs": ""})
    assert "<title>Documentation - Kestrel</title>" in html
    assert "<article class='guide'>" in html
    assert "&larr; Dashboard" in html
    assert "<h1" in html                      # the guide's own title heading
    assert "guideindex" in html               # the contents list
    assert 'href="/guide/capturing-handshakes"' in html   # a section link
    assert 'href="/guide/all"' in html        # the whole-guide-on-one-page link


def test_guide_section_renders_with_nav():
    html = web._render_guide_section("troubleshooting", {"qs": ""})
    assert "<title>Documentation - Kestrel</title>" in html
    assert 'id="troubleshooting"' in html     # the section's own heading
    assert "&larr; All topics" in html        # back to the contents
    assert "guidenav" in html                 # prev/next navigation
    # troubleshooting sits between Command reference and Learning algorithms.
    assert 'href="/guide/command-reference"' in html
    assert 'href="/guide/learning-algorithms-in-depth"' in html


def test_guide_section_unknown_returns_none():
    assert web._render_guide_section("not-a-section", {"qs": ""}) is None


def test_guide_cross_section_links_point_at_the_owning_page():
    # A #anchor in troubleshooting that lives in another section is rewritten to
    # that section's page; it must not stay a bare in-page anchor.
    html = web._render_guide_section("troubleshooting", {"qs": ""})
    assert 'href="/guide/getting-online#getting-online"' in html
    assert 'href="#getting-online"' not in html


def test_guide_full_page_has_every_section_on_one_page():
    html = web._render_guide_full({"qs": ""})
    assert 'id="plugins"' in html and 'id="troubleshooting"' in html
    assert "&larr; All topics" in html


def test_guide_token_auth_keeps_links_signed_in():
    html = web._render_guide({"qs": "?token=sek"})
    assert 'href="/guide/plugins?token=sek"' in html


def test_guide_routes(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"})
    assert client.get("/guide").status_code == 200
    assert client.get("/guide/plugins").status_code == 200
    assert client.get("/guide/all").status_code == 200
    assert client.get("/guide/bogus").status_code == 404


# -- the tiny Markdown renderer ------------------------------------------
def test_markdown_inline_and_headings():
    html = web._render_markdown(
        "# Title\n\nA **bold** word, `code`, and a [link](https://ex.test).\n")
    assert '<h1 id="title">Title</h1>' in html
    assert "<strong>bold</strong>" in html
    assert "<code>code</code>" in html
    assert '<a href="https://ex.test">link</a>' in html


def test_markdown_lists_code_and_table():
    md = (
        "- one\n- two\n\n"
        "```\nraw <b> text\n```\n\n"
        "| Key | Default |\n| --- | --- |\n| `enabled` | false |\n")
    html = web._render_markdown(md)
    assert "<ul><li>one</li><li>two</li></ul>" in html
    assert "<pre><code>raw &lt;b&gt; text</code></pre>" in html
    assert "<table><thead>" in html
    assert 'data-label="Key"' in html and 'data-label="Default"' in html
    assert "<code>enabled</code>" in html


def test_markdown_table_cell_keeps_escaped_pipe():
    # A literal pipe in a cell is written \| and must survive as one cell.
    html = web._render_markdown(
        "| Opt | Values |\n| --- | --- |\n| band | 2.4\\|5\\|any |\n")
    assert "2.4|5|any" in html
    # one body cell for the value, not three
    assert html.count('data-label="Values"') == 1


def test_markdown_escapes_html_and_blocks_bad_links():
    html = web._render_markdown(
        "A <script>alert(1)</script> tag.\n\n[x](javascript:alertxss)\n")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<a " not in html               # javascript: link is not linkified
    assert "javascript:" not in html       # and its URL is dropped, text kept
    assert "<p>x</p>" in html


def test_markdown_images_become_links_and_are_never_loaded():
    html = web._render_markdown(
        "Before\n\n![The panel with a face pack](https://example.com/face.png)\n\n"
        "Inline ![](/static/x.png) and ![bad](javascript:alertxss) and "
        "![data](data:image/png;base64,AAAA) end.\n")
    assert "<img" not in html                  # nothing is fetched by the page
    assert '<a href="https://example.com/face.png">Picture: The panel with a face pack</a>' in html
    assert "!<a" not in html and "![" not in html
    assert '<a href="/static/x.png">Picture: untitled</a>' in html
    # only benign schemes become links; the rest keep their label as text
    assert "javascript:" not in html and "data:image" not in html
    assert "Picture: bad" in html and "Picture: data" in html


def _md_tags(html):
    """Every (tag, attrs) the browser would parse out of ``html``."""
    from html.parser import HTMLParser

    found = []

    class _P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            found.append((tag, attrs))

    _P().feed(html)
    return found


_MD_ATTRS = {"href", "id", "data-label"}


def test_markdown_never_re_reads_markup_it_generated():
    # A link around an image (or links back to back) must come out as separate,
    # well-formed links: no generated quote may close an href early.
    for src in ("[L](http://x![A](http://u/q=1 zz=1) z)",
                "[a](http://x/[b](http://y/c=d e=f))",
                "![a](http://x/(b) ![c](http://y/d=e))",
                "[**b**](http://x/*y*) and `[c](http://z/w=1 v=2)`"):
        html = web._render_markdown(src)
        for tag, attrs in _md_tags(html):
            names = {k for k, _v in attrs}
            assert names <= _MD_ATTRS, (src, tag, attrs)
            if tag == "a":
                assert len(attrs) == 1 and '"' not in attrs[0][1] and "<" not in attrs[0][1]


def test_markdown_fuzz_only_ever_makes_safe_attributes():
    import random

    rnd = random.Random(1914)
    parts = ["[", "]", "(", ")", "![", "](", "http://e.example/", "https://", "/", "#",
             "*", "**", "`", " ", "a", "q=1", " x=y", "'", '"', "<", ">", "&", "javascript:",
             "data:", "\n"]
    for _ in range(3000):
        src = "".join(rnd.choice(parts) for _ in range(rnd.randint(1, 18)))
        for tag, attrs in _md_tags(web._render_markdown(src)):
            assert {k for k, _v in attrs} <= _MD_ATTRS, (src, tag, attrs)
            if tag == "a":
                href = dict(attrs).get("href", "")
                assert href.lower().startswith(("http://", "https://", "#", "/", "mailto:")), src


def test_markdown_stays_fast_on_unmatched_brackets():
    import time

    for line in ("[" * 20000, "![" * 10000, "[a](" * 5000, "](" * 10000):
        t0 = time.monotonic()
        web._render_markdown(line)
        assert time.monotonic() - t0 < 1.0, line[:8]


def test_update_notes_show_an_image_as_a_link():
    state = _update_state_with_notes()
    state["notes"][0]["body"] = "Pictures:\n\n![Every face, labelled](https://example.com/sheet.png)\n"
    html = web._render_update_notes(_ctl(), state)
    assert "<img" not in html
    assert '<a href="https://example.com/sheet.png">Picture: Every face, labelled</a>' in html


# -- the "What's new" update notes page / link ------------------------------
def _update_state_with_notes():
    return {
        "installed": "0.4.1", "latest": "0.4.3",
        "update_available": True, "offerable": True,
        "notes_url": "https://example.test/r/0.4.3",
        "notes": [
            {"version": "0.4.3", "date": "2026-01-03",
             "body": "**New**\n\n- add a <b>bold</b> feature & more"},
            {"version": "0.4.2", "date": "2026-01-02", "body": "- fix a thing"},
        ],
    }


def test_update_notes_page_renders_each_release_and_escapes():
    html = web._render_update_notes(_ctl(), _update_state_with_notes())
    assert "What's new" in html
    assert "Combined changes from 0.4.1 to 0.4.3" in html
    assert ">0.4.3 " in html and ">0.4.2 " in html       # both version headings
    assert "add a" in html and "fix a thing" in html
    # release bodies are external text -> escaped, never raw HTML
    assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt;" in html
    assert "&amp; more" in html


def test_update_notes_page_falls_back_to_github_when_no_notes():
    state = dict(_update_state_with_notes(), notes=[])
    html = web._render_update_notes(_ctl(), state)
    assert "aren't on the device yet" in html
    assert 'href="https://example.test/r/0.4.3"' in html


def test_update_notes_fallback_links_only_https():
    state = dict(_update_state_with_notes(), notes=[],
                 notes_url="javascript:alert(1)")
    html = web._render_update_notes(_ctl(), state)
    assert "javascript:" not in html
    assert "View the latest release" not in html


def test_update_card_shows_whats_new_link(monkeypatch):
    monkeypatch.setattr(web, "_read_update_state", lambda *a, **k:
                        _update_state_with_notes())
    ctl = {"ready": True, "csrf": "t", "qs": "", "enabled": {"updates": True}}
    html = web._update_controls(ctl)
    assert 'href="/update/notes"' in html
    assert "What's new in 0.4.3" in html
    assert 'class="advlink"' in html


def test_update_card_omits_link_without_notes_or_url(monkeypatch):
    bare = {"installed": "0.4.1", "latest": "0.4.3", "update_available": True,
            "offerable": True, "notes": [], "notes_url": ""}
    monkeypatch.setattr(web, "_read_update_state", lambda *a, **k: bare)
    ctl = {"ready": True, "csrf": "t", "qs": "", "enabled": {"updates": True}}
    html = web._update_controls(ctl)
    assert "/update/notes" not in html
    assert "Upgrade to 0.4.3" in html      # the button itself still shows



# -- #4: on_webhook soft timeout -------------------------------------------
def test_webhook_timeout_seconds_parsing():
    assert web.webhook_timeout_seconds({}) == 30                       # default
    assert web.webhook_timeout_seconds({"webhook_timeout_seconds": 5}) == 5
    assert web.webhook_timeout_seconds({"webhook_timeout_seconds": 0}) == 0   # off
    assert web.webhook_timeout_seconds({"webhook_timeout_seconds": "x"}) == 30


def test_run_with_timeout_returns_result_when_fast():
    ok, result = web._run_with_timeout(lambda: 7, 1.0)
    assert ok is True and result == 7


def test_run_with_timeout_reports_an_overrun():
    import time as _time
    ok, result = web._run_with_timeout(lambda: (_time.sleep(1.0), 1)[1], 0.2)
    assert ok is False and result is None


def test_run_with_timeout_reraises_the_callable_error():
    def boom():
        raise ValueError("nope")
    with pytest.raises(ValueError):
        web._run_with_timeout(boom, 1.0)


def test_slow_on_webhook_returns_a_timeout_page(monkeypatch, tmp_path):
    import time as _time
    monkeypatch.setattr(web, "webhook_timeout_seconds", lambda cfg: 0.3)

    def slow(path, request):
        _time.sleep(1.0)
        return "late"

    client, _ = _action_client(
        monkeypatch, tmp_path,
        actions=[{"label": "Go", "path": "view", "method": "get"}], handler=slow)
    resp = client.get("/plugins/demo/view", headers=_basic())
    assert resp.status_code == 504
    assert "Still working" in resp.get_data(as_text=True)


def test_a_stuck_on_webhook_refuses_new_calls_until_it_ends(monkeypatch, tmp_path):
    # A hung plugin must leak one worker thread, not one per request: while the
    # overrun call is still running, later calls get a 503 without starting
    # another; once it ends, the plugin is called normally again.
    monkeypatch.setattr(web, "webhook_timeout_seconds", lambda cfg: 0.2)
    release = threading.Event()
    calls = []

    def handler(path, request):
        calls.append(path)
        if len(calls) == 1:
            release.wait(5)
        return "ok"

    client, _ = _action_client(
        monkeypatch, tmp_path,
        actions=[{"label": "Go", "path": "view", "method": "get"}], handler=handler)
    assert client.get("/plugins/demo/view", headers=_basic()).status_code == 504
    busy = client.get("/plugins/demo/view", headers=_basic())
    assert busy.status_code == 503 and "Still busy" in busy.get_data(as_text=True)
    assert busy.headers.get("Retry-After")
    assert len(calls) == 1                       # refused without calling it
    release.set()
    deadline = time.monotonic() + 5
    while threading.active_count() and time.monotonic() < deadline:
        resp = client.get("/plugins/demo/view", headers=_basic())
        if resp.status_code != 503:
            break
        time.sleep(0.05)
    assert resp.status_code == 200 and len(calls) == 2


def test_on_webhook_runs_with_the_concrete_request(monkeypatch, tmp_path):
    # The handler runs in a worker thread; passing the resolved request (not the
    # Flask proxy) keeps its method/args readable there.
    seen = {}

    def handler(path, request):
        seen["method"] = request.method
        seen["q"] = request.args.get("q")
        return "ok:" + (request.args.get("q") or "")

    client, _ = _action_client(
        monkeypatch, tmp_path,
        actions=[{"label": "Go", "path": "view", "method": "get"}], handler=handler)
    resp = client.get("/plugins/demo/view?q=hi", headers=_basic())
    assert resp.status_code == 200
    assert "ok:hi" in resp.get_data(as_text=True)
    assert seen == {"method": "GET", "q": "hi"}


# -- #6: single-flight system-login verification ---------------------------
def _run_login_burst(monkeypatch, ok):
    import threading as _th
    import time as _time
    calls = []
    gate = _th.Event()

    def fake_check(user, password, **kwargs):
        calls.append((user, password))
        gate.wait(2)
        return {"ok": ok}

    monkeypatch.setattr(web, "_auth_check", fake_check)
    web._auth_cache.clear()
    web._auth_inflight.clear()
    results = []

    def run():
        results.append(web._verify_system_login("pi", "pw"))

    threads = [_th.Thread(target=run) for _ in range(5)]
    for t in threads:
        t.start()
    _time.sleep(0.3)        # let all five reach the in-flight wait
    gate.set()
    for t in threads:
        t.join(3)
    return calls, results


def test_system_login_single_flights_a_burst(monkeypatch):
    calls, results = _run_login_burst(monkeypatch, ok=True)
    assert results == [True] * 5
    assert len(calls) == 1          # one verification served the whole burst


def test_system_login_single_flight_propagates_a_failure(monkeypatch):
    calls, results = _run_login_burst(monkeypatch, ok=False)
    assert results == [False] * 5
    assert len(calls) == 1


# -- #7: reconnect poll on the reboot / update "applying" pages ------------
_CTL = {"qs": ""}


def test_reboot_done_page_polls_to_reconnect():
    html = web._render_power_done("reboot", _CTL, 1234.0)
    assert "Rebooting" in html
    assert "/status.json" in html and "id=\"wait\"" in html
    assert "fetch(" in html         # it polls for the device to come back


def test_shutdown_done_page_does_not_poll():
    html = web._render_power_done("shutdown", _CTL, 1234.0)
    assert "Shutting down" in html
    assert "/status.json" not in html      # device stays down: no reconnect


def test_update_done_page_polls_to_reconnect():
    html = web._render_update_done({"latest": "0.9.9"}, _CTL, 1234.0)
    assert "Upgrading" in html
    assert "/status.json" in html and "fetch(" in html


def test_reconnect_script_waits_for_a_fresh_daemon():
    script = web._reconnect_script("/", "/status.json", 1000.0)
    # Redirects only when a different (fresh) daemon answers.
    assert "s.started!==started" in script
    assert "location.href=target" in script


def test_reconnect_script_waits_about_two_minutes_by_default():
    # A restart's bounded plugin unload (25s) plus a cold start must fit the
    # default window, so the page doesn't give up on a restart in progress.
    assert "max=120," in web._reconnect_script("/", "/status.json", 1000.0)


def test_web_connections_time_out_on_a_stalled_request(monkeypatch):
    # A client that goes silent mid-request (a phone that left range, no FIN)
    # must not pin its server thread forever: the server closes it.
    import socket

    pytest.importorskip("werkzeug")
    from flask import Flask

    monkeypatch.setattr(web, "_CONNECTION_TIMEOUT", 0.5)
    app = Flask("t")
    app.add_url_rule("/", "i", lambda: "ok")
    server = web._default_make_server("127.0.0.1", 0, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = socket.create_connection(("127.0.0.1", server.server_port), timeout=5)
        with conn:
            # Headers never finished: without the timeout the server thread
            # waits in recv() for the rest, and this recv() times out instead.
            conn.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n")
            started = time.monotonic()
            while conn.recv(4096):
                pass
            assert time.monotonic() - started < 3
    finally:
        server.shutdown()


# -- HTTPS and sign-in --------------------------------------------------------------
# Off-device requests come from an RFC 5737 address; the Flask test client's
# default (127.0.0.1) is loopback, which keeps the plain Basic behaviour above.

OFFBOX = {"REMOTE_ADDR": "192.0.2.5"}
HTML = {"Accept": "text/html,application/xhtml+xml"}
HTTPS = "https://kestrel.local:8443"
PLAIN = "http://kestrel.local:8080"


def _signin_client(monkeypatch, tmp_path, web_cfg=None):
    calls = []

    def fake_auth(username, password, socket_path=None, timeout=10):
        calls.append((username, password))
        return {"ok": username == "pi" and password == "letmein"}

    monkeypatch.setattr(web, "_auth_check", fake_auth)
    monkeypatch.setattr(web, "_auth_cache", {})
    client, _ = _client(monkeypatch, tmp_path,
                        web_cfg or {"auth": "system", "username": "pi"})
    return client, calls


def _login_token(body):
    import re

    return re.search(r'name="lt" value="([^"]+)"', body).group(1)


def _sign_in(client, password="letmein", nxt="/", base=HTTPS):
    page = client.get("/login", base_url=base, environ_base=OFFBOX, headers=HTML)
    assert page.status_code == 200
    return client.post("/login", base_url=base, environ_base=OFFBOX, data={
        "lt": _login_token(page.get_data(as_text=True)), "next": nxt,
        "username": "pi", "password": password})


def test_offbox_browser_is_sent_to_sign_in(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    resp = client.get("/networks?view=ap", base_url=HTTPS, environ_base=OFFBOX,
                      headers=HTML)
    assert resp.status_code == 302
    assert resp.headers["Location"].startswith("/login?next=%2Fnetworks%3Fview%3Dap")
    page = client.get("/login", base_url=HTTPS, environ_base=OFFBOX, headers=HTML)
    body = page.get_data(as_text=True)
    assert 'type="password"' in body and 'name="lt"' in body
    assert 'value="pi"' in body                    # the account is pre-filled


def test_sign_in_sets_a_strict_session_cookie_and_returns_to_next(monkeypatch, tmp_path):
    client, calls = _signin_client(monkeypatch, tmp_path)
    resp = _sign_in(client, nxt="/networks")
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/networks")
    cookie = resp.headers["Set-Cookie"]
    for flag in ("kestrel_session=", "HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
        assert flag in cookie
    assert "letmein" not in cookie
    calls.clear()
    page = client.get("/", base_url=HTTPS, environ_base=OFFBOX, headers=HTML)
    assert page.status_code == 200
    assert calls == []                                 # the cookie, not the password
    assert "Sign out" in page.get_data(as_text=True)


def test_wrong_password_and_forged_form_are_refused(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    resp = _sign_in(client, password="nope")
    assert resp.status_code == 401
    assert "Wrong username or password" in resp.get_data(as_text=True)
    assert "kestrel_session" not in resp.headers.get("Set-Cookie", "")
    forged = client.post("/login", base_url=HTTPS, environ_base=OFFBOX, data={
        "lt": "1.x.y", "username": "pi", "password": "letmein"})
    assert forged.status_code == 400


def test_sign_in_never_redirects_off_site(monkeypatch, tmp_path):
    for nxt in ("//evil.example/", "https://evil.example/", "/\\evil.example",
                "/x\r\nSet-Cookie: a=b", "/login"):
        client, _ = _signin_client(monkeypatch, tmp_path)
        resp = _sign_in(client, nxt=nxt)
        assert resp.status_code == 303
        assert resp.headers["Location"] in ("/", "http://localhost/",
                                            HTTPS + "/"), nxt


def test_repeated_failures_are_throttled(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    for _ in range(5):
        assert _sign_in(client, password="nope").status_code == 401
    resp = _sign_in(client, password="letmein")
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) > 0
    assert "Too many attempts" in resp.get_data(as_text=True)


def test_sign_out_clears_the_session(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    _sign_in(client)
    page = client.get("/logout", base_url=HTTPS, environ_base=OFFBOX, headers=HTML)
    assert page.status_code == 200
    resp = client.post("/logout", base_url=HTTPS, environ_base=OFFBOX,
                       data={"csrf": _csrf(page.get_data(as_text=True))})
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/login")
    assert "kestrel_session=;" in resp.headers["Set-Cookie"]
    again = client.get("/", base_url=HTTPS, environ_base=OFFBOX, headers=HTML)
    assert again.status_code == 302


def test_basic_credentials_only_over_https_or_loopback(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    good = _basic("pi", "letmein")
    # Scripts over HTTPS: fine, with the challenge on a miss.
    assert client.get("/status.json", base_url=HTTPS, environ_base=OFFBOX,
                      headers=good).status_code == 200
    miss = client.get("/status.json", base_url=HTTPS, environ_base=OFFBOX)
    assert miss.status_code == 401 and "WWW-Authenticate" in miss.headers
    # Plain HTTP off the device while HTTPS is on: never accepted, no challenge.
    plain = client.get("/status.json", base_url=PLAIN, environ_base=OFFBOX, headers=good)
    assert plain.status_code == 401 and "WWW-Authenticate" not in plain.headers
    # Loopback keeps working for on-device tools.
    assert client.get("/status.json", headers=good).status_code == 200


def test_tls_off_keeps_basic_working_off_the_device(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path,
                               {"auth": "system", "username": "pi", "tls": "off"})
    assert client.get("/status.json", base_url=PLAIN, environ_base=OFFBOX,
                      headers=_basic("pi", "letmein")).status_code == 200


def test_session_for_another_account_is_refused(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    _sign_in(client)
    # The configured account changes: the old cookie no longer opens the page.
    client2, _ = _signin_client(monkeypatch, tmp_path, {"auth": "system",
                                                         "username": "alice"})
    cookie = client.get_cookie("kestrel_session", domain="kestrel.local")
    client2.set_cookie("kestrel_session", cookie.value, domain="kestrel.local")
    assert client2.get("/", base_url=HTTPS, environ_base=OFFBOX,
                       headers=HTML).status_code == 302


def test_basic_mode_signs_in_with_its_stored_login(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, BASIC)
    page = client.get("/login", base_url=HTTPS, environ_base=OFFBOX, headers=HTML)
    resp = client.post("/login", base_url=HTTPS, environ_base=OFFBOX, data={
        "lt": _login_token(page.get_data(as_text=True)), "next": "/",
        "username": "pi", "password": "hunter2"})
    assert resp.status_code == 303
    assert client.get("/", base_url=HTTPS, environ_base=OFFBOX,
                      headers=HTML).status_code == 200


def test_no_sign_in_page_without_a_password_mode(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"})
    assert client.get("/login").status_code == 302
    assert client.get("/").headers.get("X-Content-Type-Options") == "nosniff"


# -- serving HTTPS ------------------------------------------------------------------

def test_tls_settings_parse():
    assert web.tls_enabled({}) is True
    assert web.tls_enabled({"tls": "off"}) is False
    assert web.tls_enabled({"tls": False}) is False
    assert web.tls_port({}) == 8443
    assert web.tls_port({"tls_port": 9443}) == 9443
    assert web.tls_port({"tls_port": "nope"}) == 8443
    assert web.tls_port({"tls_port": 70000}) == 8443


def test_management_hosts_get_https_and_a_redirect():
    made = []

    def factory(host, port, app, ssl_context=None):
        srv = _FakeServer(host, port, app)
        srv.app = app
        srv.ctx = ssl_context
        made.append(srv)
        return srv

    ctx = object()
    app = object()
    ws = web.WebServer(app=app, hosts=["127.0.0.1", "192.0.2.50"], port=8080,
                       logger=LOG, server_factory=factory, tls=(8443, ctx))
    ws.start()
    loop = [s for s in made if s.host == "127.0.0.1"]
    mgmt = {s.port: s for s in made if s.host == "192.0.2.50"}
    assert [(s.port, s.ctx) for s in loop] == [(8080, None)]   # loopback: plain HTTP
    assert mgmt[8443].ctx is ctx and mgmt[8443].app is app
    assert mgmt[8080].ctx is None and mgmt[8080].app is not app  # the redirect
    ws.stop()
    assert all(s.shut for s in made)


def _tls_factory(made, fail):
    """A factory for HTTPS-on servers; ``fail`` holds (host, port) pairs whose
    next bind raises, each once."""
    def factory(host, port, app, ssl_context=None):
        if (host, port) in fail:
            fail.discard((host, port))
            raise OSError(99, "Cannot assign requested address")
        srv = _FakeServer(host, port, app)
        made.append(srv)
        return srv
    return factory


def test_a_listener_that_failed_to_bind_is_retried(caplog):
    made, fail = [], {("192.0.2.50", 8080)}
    ws = web.WebServer(app=object(), hosts=["127.0.0.1", "192.0.2.50"], port=8080,
                       logger=LOG, server_factory=_tls_factory(made, fail),
                       tls=(8443, object()))
    with caplog.at_level(logging.WARNING):
        ws.start()
    # HTTPS opened, the redirect didn't: the host is served, the redirect missing.
    assert sorted((s.host, s.port) for s in made) == [
        ("127.0.0.1", 8080), ("192.0.2.50", 8443)]
    assert sum("cannot bind" in r.getMessage() for r in caplog.records) == 1
    # The next reconcile opens the missing redirect, and only that.
    ws.reconcile(["127.0.0.1", "192.0.2.50"])
    assert sorted((s.host, s.port) for s in made) == [
        ("127.0.0.1", 8080), ("192.0.2.50", 8080), ("192.0.2.50", 8443)]
    # A fully served set opens nothing more.
    ws.reconcile(["127.0.0.1", "192.0.2.50"])
    assert len(made) == 3
    ws.stop()


def test_a_bind_that_keeps_failing_warns_once():
    made = []

    class AlwaysFail(set):
        def __contains__(self, key):
            return key == ("192.0.2.50", 8080)

        def discard(self, key):
            pass

    records = []

    class Log:
        def warning(self, msg, *args):
            records.append(msg % args)

        def info(self, *a):
            pass

    ws = web.WebServer(app=object(), hosts=["127.0.0.1", "192.0.2.50"], port=8080,
                       logger=Log(), server_factory=_tls_factory(made, AlwaysFail()),
                       tls=(8443, object()))
    ws.start()
    for _ in range(5):
        ws.reconcile(["127.0.0.1", "192.0.2.50"])
    assert len(records) == 1 and "retrying" in records[0]
    assert len(made) == 2          # loopback and HTTPS, each opened once


def test_unbind_closes_each_server():
    made = []
    ws = web.WebServer(app=object(), hosts=["127.0.0.1", "192.0.2.50"], port=8080,
                       logger=LOG, server_factory=_tls_factory(made, set()),
                       tls=(8443, object()))
    ws.start()
    closed = []
    for s in made:
        s.server_close = (lambda s=s: closed.append((s.host, s.port)))
    ws.reconcile(["127.0.0.1"])
    ws.reconcile(["127.0.0.1"])          # second miss: released
    assert sorted(closed) == [("192.0.2.50", 8080), ("192.0.2.50", 8443)]
    assert all(s.shut for s in made if s.host == "192.0.2.50")
    ws.stop()


def test_https_redirect_keeps_host_path_and_query():
    app = web.https_redirect_app(8443)
    seen = {}

    def start(status, headers):
        seen["status"], seen["headers"] = status, dict(headers)

    app({"HTTP_HOST": "kestrel.local:8080", "PATH_INFO": "/networks",
         "QUERY_STRING": "view=ap", "SERVER_NAME": "192.0.2.50"}, start)
    assert seen["status"].startswith("307")
    assert seen["headers"]["Location"] == "https://kestrel.local:8443/networks?view=ap"
    app({"HTTP_HOST": "evil example\r\n", "PATH_INFO": "/", "SERVER_NAME": "192.0.2.50"},
        start)
    assert seen["headers"]["Location"] == "https://192.0.2.50:8443/"


# -- every credential check backs off; "couldn't check" isn't "wrong" ------------

def _basic_offbox(client, password, path="/status.json"):
    import base64

    raw = base64.b64encode(("pi:%s" % password).encode()).decode()
    return client.get(path, base_url=HTTPS, environ_base=OFFBOX,
                      headers={"Authorization": "Basic " + raw})


def test_basic_auth_on_any_route_backs_off_after_repeated_failures(monkeypatch, tmp_path):
    client, calls = _signin_client(monkeypatch, tmp_path)
    for _ in range(5):
        assert _basic_offbox(client, "wrong").status_code == 401
    refused = _basic_offbox(client, "wrong")
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) > 0
    assert len(calls) == 5                     # the backed-off attempt wasn't checked
    # Not even the right password is checked while backing off...
    assert _basic_offbox(client, "letmein").status_code == 429
    assert len(calls) == 5


def test_a_recently_verified_basic_login_skips_the_backoff(monkeypatch, tmp_path):
    client, calls = _signin_client(monkeypatch, tmp_path)
    assert _basic_offbox(client, "letmein").status_code == 200
    for _ in range(6):
        _basic_offbox(client, "wrong")
    # ...but a login verified within the cache window still gets in.
    assert _basic_offbox(client, "letmein").status_code == 200


def test_a_busy_helper_is_not_counted_as_a_wrong_password(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "system", "username": "pi"})
    monkeypatch.setattr(web, "_auth_cache", {})
    monkeypatch.setattr(web, "_auth_check",
                        lambda u, p, socket_path=None, timeout=10: {"ok": False, "error": "busy"})
    for _ in range(10):
        resp = _basic_offbox(client, "letmein")
        assert resp.status_code == 503 and resp.headers["Retry-After"] == "5"
    # The sign-in form says so in words, and still doesn't count it.
    import re

    page = client.get("/login", base_url=HTTPS, environ_base=OFFBOX).get_data(as_text=True)
    lt = re.search(r'name="lt" value="([^"]+)"', page).group(1)
    resp = client.post("/login", base_url=HTTPS, environ_base=OFFBOX,
                       data={"username": "pi", "password": "letmein", "lt": lt})
    assert resp.status_code == 503
    assert "Couldn&#x27;t check your password" in resp.get_data(as_text=True) \
        or "Couldn't check your password" in resp.get_data(as_text=True)


def test_an_unreachable_helper_is_couldnt_check(monkeypatch, tmp_path):
    reply = web._auth_check("pi", "x", socket_path=str(tmp_path / "no-socket"))
    assert reply == {"ok": False, "error": "unavailable"}


def test_a_presented_token_backs_off_too(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "token", "token": "T0k"})
    for _ in range(5):
        assert client.get("/status.json?token=nope", environ_base=OFFBOX).status_code == 401
    assert client.get("/status.json?token=nope", environ_base=OFFBOX).status_code == 429


def test_at_most_four_checks_run_at_once(monkeypatch):
    # A fifth concurrent check that can't get a turn is "couldn't check" (None).
    monkeypatch.setattr(web, "_AUTH_GATE", threading.BoundedSemaphore(4))
    monkeypatch.setattr(web, "_AUTH_GATE_WAIT", 0.05)
    monkeypatch.setattr(web, "_auth_cache", {})
    for _ in range(4):
        web._AUTH_GATE.acquire()
    try:
        assert web._verify_system_login("pi", "anything") is None
    finally:
        for _ in range(4):
            web._AUTH_GATE.release()


# -- request bodies are capped before parsing -----------------------------------

def test_an_oversized_body_is_refused_before_parsing(monkeypatch, tmp_path):
    client, _ = _signin_client(monkeypatch, tmp_path)
    resp = client.post("/login", base_url=HTTPS, environ_base=OFFBOX,
                       data={"username": "pi", "password": "x" * (web.MAX_BODY + 10)})
    assert resp.status_code == 413


def test_the_import_refuses_without_the_login_before_reading_the_body(monkeypatch, tmp_path):
    fake = _FakeRecovered(ingest_result={"imported": 1, "skipped": 0})
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"}, recovered=fake)
    big = b"x" * (web.MAX_BODY * 4)
    resp = client.post("/recovered/import", data={"csrf": "x", **_potfile_upload(big)},
                       content_type="multipart/form-data")
    kind, text = _redirect_banner(resp)
    assert resp.status_code == 303 and kind == "err" and "Turn on the web login" in text
    assert fake.ingested == []


def test_an_import_past_its_own_limit_gets_a_banner(monkeypatch, tmp_path):
    fake = _FakeRecovered(ingest_result={"imported": 0, "skipped": 0})
    client, _ = _client(monkeypatch, tmp_path, BASIC, recovered=fake,
                        recovered_cfg={"max_import_mb": 1})
    token = _csrf(client.get("/networks", headers=_basic()).get_data(as_text=True))
    huge = b"x" * (2 * 1024 * 1024)                 # past 1 MB + the form allowance
    resp = client.post("/recovered/import", headers=_basic(),
                       data={"csrf": token, **_potfile_upload(huge)},
                       content_type="multipart/form-data")
    kind, text = _redirect_banner(resp)
    assert resp.status_code == 303 and kind == "err" and "too large" in text
    assert fake.ingested == []


# -- the release-notes renderer always finishes --------------------------------

@pytest.mark.parametrize("text, want", [
    ("#142 fixed", "<p>#142 fixed</p>"),
    ("#### Notes", "<p>#### Notes</p>"),
    ("#", "<p>#</p>"),
    ("Fixes\n#7 and #8", "<p>Fixes #7 and #8</p>"),
    ("x \x0099\x00 y", "<p>x 99 y</p>"),
    ("## Real heading", '<h2 id="real-heading">Real heading</h2>'),
])
def test_markdown_lines_that_start_with_hash(text, want):
    assert web._render_markdown(text) == want


def test_markdown_finishes_on_any_input():
    import random

    rng = random.Random(1013)
    alphabet = ["#", "##", "####", " ", "-", "*", "1.", "`", "```", "|", "---",
                "[", "](", ")", "\n", "\x00", "a", "7", ":", "\\|"]
    for _ in range(3000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 60)))
        started = time.monotonic()
        web._render_markdown(text)
        assert time.monotonic() - started < 0.5, repr(text)


# -- connections are capped; slow headers are cut off ---------------------------

def test_connection_caps_bookkeeping():
    class Base:
        def __init__(self, *a, **k):
            pass

    server = web._capped_server(Base)()
    reqs = [object() for _ in range(web._MAX_PER_ADDRESS + 1)]
    for r in reqs[:-1]:
        assert server.admit(r, "192.0.2.5")
    assert not server.admit(reqs[-1], "192.0.2.5")          # per-address cap
    other = object()
    assert server.admit(other, "192.0.2.6")                 # another address is fine
    server.release(reqs[0])
    assert server.admit(reqs[-1], "192.0.2.5")              # a slot came back
    # Loopback is exempt from the per-address cap, not from the total.
    # (The requests are kept alive: the server keys them by id, as it does
    # the real sockets it holds until they're released.)
    loop = web._capped_server(Base)()
    held = [object() for _ in range(web._MAX_CONNECTIONS + 1)]
    for r in held[:-1]:
        assert loop.admit(r, "127.0.0.1")
    assert not loop.admit(held[-1], "127.0.0.1")


def _serve(monkeypatch, **patch):
    import socket as _socket

    pytest.importorskip("werkzeug")
    from flask import Flask

    for name, value in patch.items():
        monkeypatch.setattr(web, name, value)
    app = Flask("t")
    app.add_url_rule("/", "i", lambda: "ok")
    server = web._default_make_server("127.0.0.1", 0, app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, _socket


def test_the_server_closes_connections_past_its_cap(monkeypatch):
    server, socket = _serve(monkeypatch, _MAX_CONNECTIONS=3, _CONNECTION_TIMEOUT=5)
    held = []
    try:
        for _ in range(3):
            held.append(socket.create_connection(("127.0.0.1", server.server_port), timeout=5))
        time.sleep(0.2)
        extra = socket.create_connection(("127.0.0.1", server.server_port), timeout=5)
        with extra:
            started = time.monotonic()
            assert extra.recv(1) == b""                     # closed at once
            assert time.monotonic() - started < 2
        for conn in held:
            conn.close()
        time.sleep(0.3)
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as ok:
            ok.sendall(b"GET / HTTP/1.0\r\n\r\n")
            assert b"200" in ok.recv(4096)
    finally:
        for conn in held:
            conn.close()
        server.shutdown()


def test_headers_trickled_past_the_deadline_are_cut_off(monkeypatch):
    server, socket = _serve(monkeypatch, _HEADER_DEADLINE=1, _CONNECTION_TIMEOUT=5)
    try:
        conn = socket.create_connection(("127.0.0.1", server.server_port), timeout=5)
        with conn:
            started = time.monotonic()
            closed = False
            for byte in b"GET / HTTP/1.1\r\nHost: x\r\nX-Slow: " + b"a" * 40:
                try:
                    conn.sendall(bytes([byte]))
                except OSError:
                    closed = True
                    break
                time.sleep(0.1)
                if time.monotonic() - started > 1.5:
                    break
            if not closed:
                conn.settimeout(3)
                try:
                    closed = conn.recv(4096) == b""
                except OSError:
                    closed = True
            assert closed and time.monotonic() - started < 4
    finally:
        server.shutdown()


# -- the "working" indicator and the slow-response log ------------------------

def test_every_page_carries_the_working_indicator():
    html = web._page("Title", "<h1>Body</h1>")
    # the bar and its label come first in the body, the script last
    assert html.index(web._BUSY_HTML) < html.index("<h1>Body</h1>")
    assert html.rindex(web._BUSY_JS) > html.index("<h1>Body</h1>")
    assert "role='status'" in web._BUSY_HTML and "Working…" in web._BUSY_HTML
    # the bar shows as soon as a tap marks the page busy, from CSS alone
    assert ".kbusy{display:none;" in web._STATUS_CSS
    assert "html[data-kbusy] .kbusy{display:block;}" in web._STATUS_CSS
    assert "prefers-reduced-motion:reduce" in web._STATUS_CSS


def test_the_working_label_shows_at_the_tap_with_no_delay():
    # WebKit freezes the old page's animations while the next one loads, and
    # Safari may stop its timers, so nothing about the indicator may wait for
    # either: the bar and the label show with data-kbusy, set at the tap.
    css = web._STATUS_CSS
    label = css[css.index(".kbusy-label{"):]
    label = label[:label.index("}") + 1]
    assert "opacity" not in label and "animation" not in label
    assert "kbusy-show] .kbusy" not in css
    # the sliding bar's first frame is on screen
    assert "@keyframes kbusy{from{left:0;}" in css


def test_the_working_indicator_never_disables_a_button():
    # A disabled button's name/value would drop out of the form being sent
    # (e.g. the capture switch's action=enable).
    assert "disabled" not in web._BUSY_JS


def test_the_dashboard_refresh_waits_while_a_tap_is_loading():
    script = web._dashboard_script(30, has_widgets=False)
    assert "location.reload()" in script
    assert "!" + web._BUSY_TEST in script
    assert "!" + web._BUSY_TEST in web._AGENT_STARTING_JS


def _run_busy_js(scenario):
    """Run the indicator's script under node with a tiny stand-in DOM, then the
    ``scenario`` JS; returns what the scenario printed (JSON)."""
    import json
    import shutil

    node = shutil.which("node")
    if not node:
        pytest.skip("node isn't installed")
    body = web._BUSY_JS[len("<script>"):-len("</script>")]
    harness = r"""
const attrs = new Set(), doc = {}, win = {}, timers = [];
const say = {textContent: ''};
global.setTimeout = (f, ms) => { timers.push({f, ms, live: true}); return timers.length; };
global.clearTimeout = (id) => { if (timers[id - 1]) timers[id - 1].live = false; };
function runTimers(upTo) { timers.forEach(t => { if (t.live && t.ms <= upTo) { t.live = false; t.f(); } }); }
global.location = {origin: 'https://device.example:8443', pathname: '/', search: ''};
global.document = {
  documentElement: {hasAttribute: n => attrs.has(n), setAttribute: n => attrs.add(n),
                    removeAttribute: n => attrs.delete(n)},
  addEventListener: (t, f) => { doc[t] = f; },
  getElementById: id => id === 'kbusy-say' ? say : null,
};
global.window = {addEventListener: (t, f) => { win[t] = f; }};
function link(href, extra) {
  const u = new URL(href, 'https://device.example:8443/');
  return Object.assign({origin: u.origin, pathname: u.pathname, search: u.search,
                        hash: u.hash, target: '', attrs: {}},
                       extra || {}, {hasAttribute(n) { return n in this.attrs; }});
}
function click(a, ev) {
  const e = Object.assign({defaultPrevented: false, button: 0, metaKey: false,
                           ctrlKey: false, shiftKey: false, altKey: false,
                           target: {closest: () => a}}, ev || {});
  doc.click(e);
}
function submit(form) {
  const e = {defaultPrevented: false, target: form || {target: ''}, prevented: false,
             preventDefault() { this.prevented = true; }};
  doc.submit(e);
  return e.prevented;
}
const busy = () => attrs.has('data-kbusy'), shown = () => attrs.has('data-kbusy-show');
function reset() { win.pageshow({}); }
""" + body + "\n" + scenario
    out = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_working_indicator_announces_only_a_slow_page_load():
    got = _run_busy_js(r"""
const r = {};
click(link('/networks'));
r.busyAtOnce = busy(); r.shownAtOnce = shown();
runTimers(150);
r.shownLater = shown(); r.said = say.textContent;
reset();
r.clearedOnPageshow = !busy() && !shown() && say.textContent === '';
click(link('/plugins')); runTimers(60000);
r.guardClears = !busy();
console.log(JSON.stringify(r));
""")
    assert got == {"busyAtOnce": True, "shownAtOnce": False, "shownLater": True,
                   "said": "Working…", "clearedOnPageshow": True,
                   "guardClears": True}


def test_the_working_indicator_leaves_downloads_and_other_links_alone():
    got = _run_busy_js(r"""
const r = {};
const cases = {
  download: () => click(link('/plugins/downloads/new.zip', {attrs: {download: ''}})),
  newTab: () => click(link('/guide', {target: '_blank'})),
  offDevice: () => click(link('https://www.example.org/')),
  samePageJump: () => click(link('/#capture')),
  handled: () => click(link('/networks'), {defaultPrevented: true}),
  modified: () => click(link('/networks'), {ctrlKey: true}),
  middle: () => click(link('/networks'), {button: 1}),
  notALink: () => doc.click({defaultPrevented: false, button: 0, target: {closest: () => null}}),
};
for (const k in cases) { cases[k](); r[k] = busy(); reset(); }
console.log(JSON.stringify(r));
""")
    assert not any(got.values()), got


def test_a_second_send_of_a_form_is_dropped_while_the_first_loads():
    got = _run_busy_js(r"""
const r = {};
r.firstPrevented = submit(); r.busy = busy();
r.secondPrevented = submit();
reset();
r.afterBackPrevented = submit();
reset();
r.newTabForm = (submit({target: '_blank'}), busy());
console.log(JSON.stringify(r));
""")
    assert got == {"firstPrevented": False, "busy": True, "secondPrevented": True,
                   "afterBackPrevented": False, "newTabForm": False}


def test_a_slow_response_is_logged_with_its_route_not_its_url(monkeypatch, tmp_path, caplog):
    client, _ = _client(monkeypatch, tmp_path, {"auth": "none"})
    monkeypatch.setattr(web, "SLOW_RESPONSE_SECONDS", 0.0)
    caplog.set_level(logging.INFO, logger="kestrel_pi.web")
    assert client.get("/networks?q=secret-looking-query").status_code == 200
    client.get("/no-such-page?token=T0k")
    lines = [r.getMessage() for r in caplog.records if "slow response" in r.getMessage()]
    assert any(line.startswith("web: slow response: GET /networks took ") for line in lines)
    assert any(line.startswith("web: slow response: GET (unmatched) took ") for line in lines)
    assert not any("secret" in line or "T0k" in line for line in lines)


def test_a_quick_response_isnt_logged(caplog):
    ticks = iter([10.0, 11.9, 20.0, 22.0])
    app = web._timed(lambda environ, start: [b"ok"], clock=lambda: next(ticks))
    caplog.set_level(logging.INFO, logger="kestrel_pi.web")
    app({"REQUEST_METHOD": "GET", "kestrel.route": "/"}, None)
    assert "slow response" not in caplog.text
    app({"REQUEST_METHOD": "POST", "kestrel.route": "/capture"}, None)
    assert "web: slow response: POST /capture took 2.0 s" in caplog.text


def test_a_plugin_page_is_logged_with_the_plugin_name():
    class Rule:
        rule = "/plugins/<name>/<path:subpath>"

    assert web._route_label(Rule, {"name": "map", "subpath": "x"}) == \
        "/plugins/map/<path:subpath>"
    # anything odd in the name is left as the pattern
    assert web._route_label(Rule, {"name": "a b\n"}) == "/plugins/<name>/<path:subpath>"
    assert web._route_label(None, {}) == "(unmatched)"


# -- settings import (Settings page upload, the "Turn these back on" card) -----

SETTINGS_FILE = (b'[kestrel-settings]\nformat = 1\nfrom_version = "1.0.14"\n'
                 b'secrets = true\nsecrets_left_out = []\n\n'
                 b'[capture.scan]\nmode = "autohunt"\n\n'
                 b'[plugins.wpa-sec]\nenabled = true\napi_key = "SECRETVALUE"\n')
IMPORT_PLAN = {"from_version": "1.0.14", "whitelist_added": 0, "skip": [], "reenter": [],
               "apply": [{"name": "capture.scan.mode", "secret": False, "show": '"autohunt"'},
                         {"name": "plugins.wpa-sec.api_key", "secret": True, "show": ""}],
               "was_on": [{"item": "plugin:wpa-sec", "hint": ""}]}


def _import_client(monkeypatch, tmp_path, replies=None, web_cfg=BASIC):
    from kestrel_pi import settingsimport

    monkeypatch.setattr(settingsimport, "IMPORT_DIR", str(tmp_path / "settings-import"))
    monkeypatch.setattr(web, "web_state_dir", lambda: str(tmp_path / "kestrel-web"))
    return _client(monkeypatch, tmp_path, web_cfg, replies=replies)


def _upload(client, data=SETTINGS_FILE, csrf=None, **kw):
    import io

    if csrf is None:
        csrf = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    return client.post("/settings/import", headers=_basic(), content_type="multipart/form-data",
                       data={"csrf": csrf, "settings": (io.BytesIO(data), "kestrel-settings.toml")},
                       **kw)


def test_the_settings_page_offers_an_import_only_with_controls_on(monkeypatch, tmp_path):
    client, _ = _import_client(monkeypatch, tmp_path)
    body = client.get("/settings", headers=_basic()).get_data(as_text=True)
    assert 'id="import"' in body and 'name="settings"' in body
    client, _ = _import_client(monkeypatch, tmp_path, web_cfg={"auth": "none"})
    body = client.get("/settings").get_data(as_text=True)
    assert 'name="settings"' not in body and "sudo kestrel settings import FILE" in body


def test_the_import_preview_asks_root_and_never_shows_a_secret(monkeypatch, tmp_path):
    client, sent = _import_client(monkeypatch, tmp_path,
                                  replies=[{"ok": True, "plan": IMPORT_PLAN}])
    resp = _upload(client)
    body = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert sent[0]["target"] == "settings-import" and sent[0]["dry_run"] is True
    assert sent[0]["data"]["capture"]["scan"]["mode"] == "autohunt"
    assert "SECRETVALUE" not in body
    assert "plugins.wpa-sec.api_key</code> = set (not shown)" in body
    assert "The wpa-sec plugin" in body and 'name="preview"' in body


def test_the_import_is_refused_without_https_csrf_or_a_settings_file(monkeypatch, tmp_path):
    client, sent = _import_client(monkeypatch, tmp_path)
    csrf = _csrf(client.get("/settings", headers=_basic()).get_data(as_text=True))
    assert _upload(client, csrf="wrong").status_code == 400
    resp = _upload(client, csrf=csrf, environ_base=OFFBOX)        # plain HTTP, off the device
    assert resp.status_code in (401, 403)
    assert _upload(client, data=b"not = [toml", csrf=csrf).status_code == 400
    assert _upload(client, data=b"[capture]\nenabled = true\n", csrf=csrf).status_code == 400
    assert _upload(client, data=b'[kestrel-settings]\nwhen = 2026-12-01\n',
                   csrf=csrf).status_code == 400
    assert sent == []


def test_the_import_applies_only_its_own_preview_once(monkeypatch, tmp_path):
    import re

    client, sent = _import_client(monkeypatch, tmp_path, replies=[
        {"ok": True, "plan": IMPORT_PLAN},
        {"ok": True, "plan": IMPORT_PLAN, "changed": ["capture.scan"], "report_id": "ab12"}])
    body = _upload(client).get_data(as_text=True)
    pid = re.search(r'name="preview" value="([^"]+)"', body).group(1)
    csrf = _csrf(body)
    resp = client.post("/settings/import/apply", headers=_basic(),
                       data={"csrf": csrf, "preview": pid})
    assert resp.status_code == 200 and "Settings imported" in resp.get_data(as_text=True)
    assert sent[1]["dry_run"] is False and sent[1]["data"] == sent[0]["data"]
    again = client.post("/settings/import/apply", headers=_basic(),
                        data={"csrf": csrf, "preview": pid})
    assert again.status_code == 400 and "expired" in again.get_data(as_text=True)
    assert len(sent) == 2


def test_a_preview_belongs_to_the_session_that_made_it():
    from kestrel_pi.settingsimport import PreviewStore

    now = [0.0]
    store = PreviewStore(clock=lambda: now[0])
    pid = store.put(("session", "pi", 1), {"x": 1})
    assert store.take(pid, ("session", "pi", 2)) is None
    pid = store.put(("session", "pi", 1), {"x": 1})
    now[0] = 601
    assert store.take(pid, ("session", "pi", 1)) is None
    for _ in range(20):
        store.put("o", {})
    assert len(store) <= 8


def _report(tmp_path, report):
    import json as _json

    d = tmp_path / "settings-import"
    d.mkdir(exist_ok=True)
    (d / "report.json").write_text(_json.dumps(report))


def test_the_card_lists_what_was_on_and_never_ticks_the_acknowledgment(monkeypatch, tmp_path):
    client, _ = _import_client(monkeypatch, tmp_path)
    _report(tmp_path, {"id": "ab12", "outcome": "applied",
                       "was_on": [{"item": "capture", "hint": ""},
                                  {"item": "plugin:wpa-sec", "hint": "Re-enter the API key"}]})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "These were on before" in body
    assert 'name="item" value="capture" checked' in body
    assert 'name="item" value="plugin:wpa-sec" checked' in body
    assert 'name="ack" value="yes">' in body
    assert 'name="ack" value="yes" checked' not in body
    assert "Re-enter the API key" in body
    assert ("I am authorized to test the networks in range, and to collect and "
            "share this data." in body)


def test_the_cards_confirmation_names_only_what_it_covers(monkeypatch, tmp_path):
    client, _ = _import_client(monkeypatch, tmp_path)
    _report(tmp_path, {"id": "ef56", "outcome": "applied",
                       "was_on": [{"item": "plugin:ntfy", "hint": ""}]})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "I am authorized to collect and share this data." in body
    assert "networks in range" not in body


def test_the_card_sends_the_ack_only_when_ticked_and_hides_once_dismissed(monkeypatch, tmp_path):
    client, sent = _import_client(monkeypatch, tmp_path, replies=[
        {"ok": True, "results": [{"item": "capture", "ok": False, "need_ack": True,
                                  "error": "confirm"}], "restart": False}])
    _report(tmp_path, {"id": "ab12", "outcome": "applied",
                       "was_on": [{"item": "capture", "hint": ""}]})
    csrf = _csrf(client.get("/", headers=_basic()).get_data(as_text=True))
    resp = client.post("/settings/import/finish", headers=_basic(),
                       data={"csrf": csrf, "id": "ab12", "action": "on", "item": "capture"})
    assert sent == [{"target": "settings-finish", "items": ["capture"]}]
    assert "authorized-use confirmation" in resp.get_data(as_text=True)
    resp = client.post("/settings/import/finish", headers=_basic(),
                       data={"csrf": csrf, "id": "ab12", "action": "dismiss"})
    assert resp.status_code == 303
    assert "These were on before" not in client.get("/", headers=_basic()).get_data(as_text=True)
    assert (tmp_path / "kestrel-web" / "settings-import-done").read_text().split() == ["ab12"]


def test_the_card_says_how_to_retry_a_refused_boot_file(monkeypatch, tmp_path):
    client, _ = _import_client(monkeypatch, tmp_path)
    _report(tmp_path, {"id": "cd34", "outcome": "refused", "staged": True,
                       "reason": "this isn't a settings file"})
    body = client.get("/", headers=_basic()).get_data(as_text=True)
    assert "settings import --retry" in body and "settings import --discard" in body


def test_with_https_off_the_upload_is_still_refused_off_the_device(monkeypatch, tmp_path):
    client, sent = _import_client(monkeypatch, tmp_path, web_cfg=dict(BASIC, tls="off"))
    body = client.get("/settings", headers=_basic(), environ_base=OFFBOX).get_data(as_text=True)
    assert 'name="settings"' not in body and "uploaded only over HTTPS" in body
    resp = _upload(client, csrf=_csrf(body), environ_base=OFFBOX)
    assert resp.status_code == 403 and sent == []
