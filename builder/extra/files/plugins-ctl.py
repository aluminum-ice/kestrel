#!/usr/bin/env python3
"""Plugin config/introspection helper for the `kestrel plugins` tool.

Run by the system Python in isolated mode (`/usr/bin/python3 -I`), never the
pi-owned venv: the CLI runs it as root under sudo. It reads the shipped and
operator plugin files' declarations statically (ast, never importing the plugin
or kestrel_pi) and reads/edits the `[plugins.<name>]` tables in config.toml. The TOML writer is a line editor that
preserves the rest of the file (tomllib is read-only); it only ever touches the
named plugin's table.

Usage:
  plugins-ctl list                     name<TAB>enabled<TAB>source, per plugin
  plugins-ctl info <name>              human-readable declarations + config
  plugins-ctl exists <name>            exit 0 if a plugin file of that name exists
  plugins-ctl caps <name>              declared capabilities, one per line
  plugins-ctl missing <name>           required options with no value set
  plugins-ctl schema <name>            TSV of options for the interactive enable
  plugins-ctl set <name> <key> <val>   set a key in [plugins.<name>]
  plugins-ctl set-stdin <name> <key>   the same, value read from stdin (one
                                       line), so a secret is never an argument
  plugins-ctl apply                    one JSON plugin change on stdin, a JSON
                                       reply on stdout (the root side of the
                                       web page's plugin controls)
  plugins-ctl checkauth                verify a web login against the device
                                       account: {"username","password"} JSON on
                                       stdin, {"ok": bool} on stdout
  plugins-ctl export-settings [--with-secrets]
                                       the settings changed from the shipped
                                       defaults, as a settings file on stdout
                                       (secrets left out unless asked for)
  plugins-ctl import-settings FILE [--dry-run] [--yes]
  plugins-ctl import-settings --retry | --discard | --status | --pending
  plugins-ctl import-settings --boot [FILE]
                                       a settings file back into config.toml
                                       (the terminal import, the kept boot
                                       file, the last report, and the boot
                                       partition's file at start-up)

`apply` and `checkauth` run as root (kestrel-plugins-apply@.service and
kestrel-web-auth@.service, one instance per connection on sockets only
the pi group can reach) under the system Python in isolated mode. No subcommand
imports kestrel_pi or a plugin: declarations are read with ast, so nothing
the pi user can write is executed as root. `checkauth` reads /etc/shadow (root
only, which is why web-login verification lives here) and never logs the
password.
"""
import ast
import hmac
import json
import math
import os
import re
import stat
import subprocess
import sys
import time

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - needs Python 3.11+
    tomllib = None

CONFIG = os.environ.get("PWN_CONFIG", "/etc/kestrel/config.toml")
# The same as kestrel_pi.plugins.RESERVED_PLUGIN_NAMES (a drift test keeps them
# equal): ``_lib_<name>.py`` files are shared plugin libraries, so no plugin may
# be called ``lib`` and own helpers with that prefix.
RESERVED_PLUGIN_NAMES = ("lib",)
PLUGIN_PATHS = os.environ.get(
    "PWN_PLUGIN_PATHS",
    "/usr/local/lib/kestrel/plugins:/etc/kestrel/plugins",
).split(":")
# The same authorized-use acknowledgment the CLI records for capture and for
# enabling a device-leaving (network) plugin.
ACK_FILE = os.environ.get("PWN_CAPTURE_ACK_FILE", "/etc/kestrel/capture-ack")
DAEMON_SERVICE = "kestrel-daemon.service"
# apply restarts the daemon from a transient timer a moment later, so the
# daemon can finish answering the browser before it is restarted.
RESTART_CMD = ["systemd-run", "--quiet", "--collect", "--on-active=2",
               "systemctl", "restart", DAEMON_SERVICE]
# Reboot/poweroff run the same way (a transient timer a moment later) so the
# reply reaches the browser before the device goes down. Driven from the web
# power buttons and from a plugin that asks for a low-battery shutdown.
POWER_CMDS = {
    "reboot": ["systemctl", "reboot"],
    "shutdown": ["systemctl", "poweroff"],
}
# The shipped CLI (root-owned, trusted - not plugin code) drives capture
# enable/disable, so the web path runs the exact same flow as
# `kestrel capture ...` (adapter detection, config write, service enable).
# Overridable for tests.
PWN_TOOL = os.environ.get("PWN_CTL_TOOL", "/usr/local/bin/kestrel")
MAX_REQUEST = 64 * 1024
MAX_STRING = 1024

# The learning agent's enums. The [agent] algorithm selects a Python class to
# import, so a value from the web page is an input-validation boundary: it is
# checked against these fixed allow-lists before anything is written or the
# agent service is (re)started - the same discipline this helper applies to
# plugin declarations. Kept in step with kestrel_pi.agent.policies
# (ALGORITHMS / POLICIES); this helper never imports that package.
AGENT_ALGORITHMS = ("RecurrentPPO", "PPO", "DQN", "QR-DQN")
AGENT_POLICIES = ("baseline", "learned")

# The allow-list for the web Settings page's one-key config.toml edits: every
# "table.key" an operator may set from the form, with the validator spec checked
# here before anything is written (type, and min/max/choices/maxlen). This is
# the authoritative gate; the form's inline hints only mirror it. It MUST equal
# kestrel_pi.config_catalog.EDITABLE (the display catalog the daemon renders
# from) - this helper can't import that package (it runs as root against a
# pi-writable venv), so a drift test keeps the two identical. Keep both in step.
CONFIG_SETTABLE = {
    # capture
    "capture.interface": {"type": "str", "maxlen": 32},
    "capture.scan.mode": {"type": "enum", "choices": ["sweep", "autohunt", "fixed"]},
    "capture.scan.dwell_seconds": {"type": "int", "min": 1},
    "capture.scan.bands": {"type": "str", "maxlen": 64},
    "capture.output.mode": {
        "type": "enum", "choices": ["per-ap", "per-ssid", "single"]},
    "capture.output.single_file": {"type": "str", "maxlen": 128,
                                   "pattern": "[A-Za-z0-9_-][A-Za-z0-9._-]*"},
    "capture.angryoxide.headless": {"type": "bool"},
    "capture.housekeeping.action": {"type": "enum", "choices": ["off", "rotate", "archive"]},
    "capture.housekeeping.max_store_mb": {"type": "int", "min": 0},
    "capture.housekeeping.max_age_days": {"type": "int", "min": 0},
    "capture.housekeeping.archive_dir": {"type": "str", "maxlen": 256,
                                         "under": "/var/lib/kestrel/capture"},
    "capture.housekeeping.keep_archives": {"type": "int", "min": 0},
    "capture.housekeeping.max_run_mb": {"type": "int", "min": 0},
    "capture.environment.enabled": {"type": "bool"},
    "capture.environment.window_s": {"type": "int", "min": 1},
    "capture.environment.max_age_s": {"type": "int", "min": 1},
    # agent
    "agent.decision_seconds": {"type": "int", "min": 1},
    "agent.log_episodes": {"type": "bool"},
    "agent.train": {"type": "enum", "choices": ["auto", "off", "idle"]},
    "agent.train_while_capturing": {"type": "enum", "choices": ["auto", "true", "false"]},
    "agent.train_min_new_episodes": {"type": "int", "min": 1},
    "agent.train_timesteps": {"type": "int", "min": 1},
    "agent.train_max_temp_c": {"type": "int", "min": 1, "max": 85},
    "agent.train_min_free_mb": {"type": "int", "min": 1},
    "agent.interleave_compare": {"type": "bool"},
    "agent.compare_block_minutes": {"type": "int", "min": 1},
    "agent.metrics_window_minutes": {"type": "int", "min": 1},
    "agent.log_max_mb": {"type": "int", "min": 1},
    "agent.action.lock_subset_n": {"type": "int", "min": 1},
    "agent.reward.per_handshake": {"type": "float", "min": 0},
    "agent.reward.time_penalty": {"type": "float", "min": 0},
    "agent.reward.idle_penalty": {"type": "float", "min": 0},
    # daemon and web
    "daemon.epoch_seconds": {"type": "int", "min": 1},
    "daemon.max_hook_seconds": {"type": "int", "min": 1},
    "daemon.hook_workers": {"type": "int", "min": 1},
    "daemon.capture_poll_seconds": {"type": "int", "min": 1},
    "daemon.connectivity_poll_seconds": {"type": "int", "min": 1},
    "web.refresh_seconds": {"type": "int", "min": 0},
    "web.show_passphrases": {"type": "bool"},
    "web.show_locations": {"type": "bool"},
    "web.probe_url": {"type": "str", "maxlen": 256},
    # recovered networks (import caps; read live, so no restart)
    "recovered.max_import_mb": {"type": "int", "min": 1},
    "recovered.max_import_lines": {"type": "int", "min": 1},
}

# [web] keys the dashboard reads live on each render, so a change takes effect
# without bouncing the plugin host (unlike every other [web]/[daemon] key).
_WEB_LIVE_KEYS = frozenset({"show_passphrases", "show_locations"})


def load_config():
    if tomllib is None:
        return {}
    try:
        with open(CONFIG, "rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        sys.stderr.write("plugins-ctl: %s: %s\n" % (CONFIG, exc))
        return {}


def plugin_table(config, name):
    return (config.get("plugins", {}) or {}).get(name, {}) or {}


def find_plugin(name):
    """The named plugin's static declarations, or None (with the reason on
    stderr) if there is no such plugin or its declarations can't be read."""
    decl, source = static_plugins().get(name, (None, None))
    if source is None:
        sys.stderr.write("no such plugin: %s\n" % name)
    elif decl is None:
        sys.stderr.write("plugin %s (%s) has declarations that aren't plain "
                         "literals; the daemon refuses it too\n" % (name, source))
    return decl


def cmd_list():
    config = load_config()
    for name, (decl, source) in sorted(static_plugins().items()):
        if decl is None:
            state = "invalid"
        elif plugin_table(config, name).get("enabled", False):
            state = "enabled"
        else:
            state = "disabled"
        print("%s\t%s\t%s" % (name, state, source))
    return 0


def cmd_exists(name):
    """Exit 0 if a plugin file of this name exists, readable or not (so an
    invalid one can still be disabled)."""
    return 0 if name in static_plugins() else 1


def cmd_caps(name):
    decl = find_plugin(name)
    if decl is None:
        return 1
    for cap in decl["capabilities"]:
        print(cap)
    return 0


def cmd_missing(name):
    decl = find_plugin(name)
    if decl is None:
        return 1
    table = plugin_table(load_config(), name)
    for opt, spec in decl["options"].items():
        spec = spec or {}
        if spec.get("required") and "default" not in spec and opt not in table:
            print(opt)
    return 0


def _render(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def cmd_schema(name):
    """Emit one TSV row per declared option for the interactive enable flow:
    name<TAB>type<TAB>required(0/1)<TAB>secret(0/1)<TAB>has_value(0/1)<TAB>
    choices=<a,b,c><TAB>current

    current is the config value or the default, rendered as a string; it is
    always empty for a secret option (a stored secret is never echoed), while
    has_value still reflects whether one is set. The choices field always
    carries its ``choices=`` prefix, empty after it when the option has none:
    bash's ``read`` merges empty tab-separated fields, so only the last field
    (current) may be empty."""
    decl = find_plugin(name)
    if decl is None:
        return 1
    table = plugin_table(load_config(), name)
    for opt, spec in decl["options"].items():
        spec = spec or {}
        required = "1" if spec.get("required") else "0"
        secret = "1" if spec.get("secret") else "0"
        has_value = "1" if opt in table else "0"
        if secret == "1":
            current = ""
        elif opt in table:
            current = _render(table[opt])
        elif "default" in spec:
            current = _render(spec["default"])
        else:
            current = ""
        choices = "choices=" + ",".join(str(c) for c in spec.get("choices") or ())
        print("\t".join([opt, spec.get("type", "str"), required, secret,
                         has_value, choices, current]))
    return 0


def cmd_info(name):
    decl = find_plugin(name)
    if decl is None:
        return 1
    source = static_plugins()[name][1]
    table = plugin_table(load_config(), name)
    print("name:          %s" % name)
    print("source:        %s" % source)
    print("enabled:       %s" % bool(table.get("enabled", False)))
    print("description:   %s" % (decl["description"] or "-"))
    print("version:       %s" % decl["version"])
    print("target_api:    %s" % decl["target_api"])
    print("capabilities:  %s" % (", ".join(decl["capabilities"]) or "-"))
    print("provides:      %s" % (", ".join(decl["provides"]) or "-"))
    print("requires:      %s" % (", ".join(decl["requires"]) or "-"))
    print("optional:      %s" % (", ".join(decl["optional_requires"]) or "-"))
    opts = decl["options"]
    if opts:
        print("options:")
        for opt, spec in opts.items():
            spec = spec or {}
            flags = []
            if spec.get("required"):
                flags.append("required")
            if spec.get("root_only"):
                flags.append("terminal only")
            if "default" in spec:
                flags.append("default=%r" % spec["default"])
            if spec.get("choices"):
                flags.append("one of: " + "/".join(str(c) for c in spec["choices"]))
            cur = table.get(opt)
            if cur is not None:
                flags.append("set")
            print("  %-16s %s %s" % (opt, spec.get("type", "?"),
                                     "(" + ", ".join(flags) + ")" if flags else ""))
    return 0


_CONFIG_SET = None


def config_set_module():
    """The shared table-scoped config writer (config-set, installed next to
    this file; config-set.py in the source tree). Loaded by path so the CLI,
    the web-apply helper and the capture tool all write config.toml the same
    way."""
    global _CONFIG_SET
    if _CONFIG_SET is None:
        import importlib.machinery
        import importlib.util

        here = os.path.dirname(os.path.abspath(__file__))
        for fname in ("config-set", "config-set.py"):
            path = os.path.join(here, fname)
            if os.path.isfile(path):
                loader = importlib.machinery.SourceFileLoader("pwn_config_set", path)
                spec = importlib.util.spec_from_loader("pwn_config_set", loader)
                module = importlib.util.module_from_spec(spec)
                loader.exec_module(module)
                _CONFIG_SET = module
                break
        else:
            raise ImportError("config-set not found next to %s" % __file__)
    return _CONFIG_SET


def _toml_value(raw):
    """Render a CLI string as a TOML scalar: true/false -> bool, digits -> int,
    everything else -> a quoted string."""
    low = raw.lower()
    if low in ("true", "false"):
        return low
    if re.fullmatch(r"-?\d+", raw):
        return raw
    return config_set_module().toml_string(raw)


def cmd_set(name, key, raw):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        sys.stderr.write("invalid plugin name: %s\n" % name)
        return 2
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        sys.stderr.write("invalid option key: %s\n" % key)
        return 2
    # A declared option with choices takes only one of them (the plugin's own
    # declaration, read statically; an undeclared key is written as given).
    decl = static_plugins().get(name, (None, None))[0]
    spec = ((decl or {}).get("options") or {}).get(key) or {}
    if spec.get("choices"):
        value = raw
        if spec.get("type") == "int" and re.fullmatch(r"-?\d+", raw):
            value = int(raw)
        try:
            check_choice(key, spec, value)
        except ValueError as exc:
            sys.stderr.write("plugins-ctl: %s\n" % exc)
            return 2
    cs = config_set_module()
    try:
        cs.set_value(CONFIG, "plugins." + name, key, _toml_value(raw))
    except (OSError, cs.ConfigSetError) as exc:
        sys.stderr.write("plugins-ctl: %s\n" % exc)
        return 1
    return 0


def cmd_set_stdin(name, key):
    """``cmd_set`` with the value read from one line of stdin, so a secret
    never shows in this process's arguments (visible to every local user)."""
    raw = sys.stdin.readline()
    if raw.endswith("\n"):
        raw = raw[:-1]
    if raw.endswith("\r"):
        raw = raw[:-1]
    return cmd_set(name, key, raw)


# -- static plugin declarations ---------------------------------------------
# Every subcommand reads plugin declarations with ast and never imports the
# plugin: this helper runs as root. This is a mirror of read_declarations in
# kestrel_pi/declarations.py (which this helper can't import: it is in the
# pi-writable venv); the daemon's loader refuses any plugin this reader can't
# read, and a drift test keeps the two identical. Change both together.

# Declaration attribute -> (key, default). The defaults mirror the Plugin base
# class, so an undeclared attribute reads the same statically as on the class.
DECLARED = {
    "__plugin_name__": ("name", None),
    "__description__": ("description", ""),
    "__version__": ("version", "0.0.0"),
    "__target_api__": ("target_api", 1),
    "__capabilities__": ("capabilities", ()),
    "__options__": ("options", {}),
    "__provides__": ("provides", ()),
    "__requires__": ("requires", ()),
    "__optional_requires__": ("optional_requires", ()),
}
_TUPLES = ("capabilities", "provides", "requires", "optional_requires")


class DeclarationError(ValueError):
    """A plugin file whose declarations can't be read statically."""


# The option types that may declare ``choices``: a fixed set of values for the
# operator to pick from (a dropdown on the Plugins page).
_CHOICE_TYPES = {"str": str, "int": int}


def _check_choices(where, opt, spec):
    """An option's ``choices``: a non-empty list of values of the option's type
    (a str choice non-empty, with no comma or tab, which the CLI uses to list
    them), with the default among them. Raises DeclarationError otherwise."""
    if "choices" not in spec:
        return
    type_name = spec.get("type", "str")
    kind = _CHOICE_TYPES.get(type_name)
    if kind is None:
        raise DeclarationError("%s: option %r: only str and int options take choices"
                               % (where, opt))
    choices = spec["choices"]
    if not isinstance(choices, (list, tuple)) or not choices or not all(
            isinstance(c, kind) and not isinstance(c, bool)
            and (kind is not str or (c and not set(c) & set(",\t\r\n")))
            for c in choices):
        raise DeclarationError("%s: option %r: choices must be a non-empty list of "
                               "%s values" % (where, opt, type_name))
    if "default" in spec and spec["default"] not in choices:
        raise DeclarationError("%s: option %r: the default is not one of its choices"
                               % (where, opt))


def _base_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def normalize(raw, where):
    """{key: value} from the raw declared attributes, defaults filled in and the
    shapes checked. Raises DeclarationError for a malformed declaration."""
    decl = {}
    for attr, (key, default) in DECLARED.items():
        value = raw.get(attr, default)
        if key in _TUPLES:
            if value is None:
                value = ()
            if not isinstance(value, (tuple, list)) or not all(
                    isinstance(item, str) for item in value):
                raise DeclarationError("%s: %s is not a list of strings" % (where, attr))
            value = tuple(value)
        elif key == "options":
            value = value or {}
            if not isinstance(value, dict) or not all(
                    isinstance(spec, dict) or spec is None for spec in value.values()):
                raise DeclarationError("%s: __options__ is not a dict of option specs" % where)
            for opt, spec in value.items():
                _check_choices(where, opt, spec or {})
        decl[key] = value
    return decl


def read_declarations(path):
    """{name: declarations} for the classes in ``path`` that subclass ``Plugin``
    directly, read statically: the file is parsed, never imported. Raises
    DeclarationError for a declaration that isn't a plain literal."""
    with open(path, "r", encoding="utf-8") as handle:
        try:
            tree = ast.parse(handle.read(), filename=path)
        except SyntaxError as exc:
            raise DeclarationError("%s: %s" % (path, exc)) from None
    file_default = os.path.splitext(os.path.basename(path))[0]
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if "Plugin" not in [_base_name(base) for base in node.bases]:
            continue
        raw = {}
        for stmt in node.body:
            if isinstance(stmt, ast.Assign):
                targets = stmt.targets
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                targets = [stmt.target]
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id in DECLARED:
                    try:
                        raw[target.id] = ast.literal_eval(stmt.value)
                    except (ValueError, TypeError, SyntaxError, MemoryError,
                            RecursionError):
                        raise DeclarationError("%s: %s.%s is not a plain literal"
                                               % (path, node.name, target.id)) from None
        decl = normalize(raw, "%s: %s" % (path, node.name))
        name = decl["name"] or file_default
        if not isinstance(name, str):
            raise DeclarationError("%s: %s.__plugin_name__ is not a string" % (path, node.name))
        decl["name"] = name
        found[name] = decl
    return found


def static_plugins():
    """{name: (declarations or None, source)} across the search paths, read
    statically; a later path overrides an earlier one, as in the loader. A file
    whose declarations can't be read statically maps to None."""
    found = {}
    for directory in PLUGIN_PATHS:
        if not os.path.isdir(directory):
            continue
        for fname in sorted(os.listdir(directory)):
            if not fname.endswith(".py") or fname.startswith("_"):
                continue
            source = os.path.join(directory, fname)
            if os.path.splitext(fname)[0] in RESERVED_PLUGIN_NAMES:
                sys.stderr.write("plugins-ctl: plugin name %r is reserved for plugin "
                                 "libraries; %s ignored\n" % (os.path.splitext(fname)[0], source))
                continue
            try:
                for name, decl in read_declarations(source).items():
                    found[name] = (decl, source)
            except (OSError, UnicodeDecodeError, DeclarationError) as exc:
                found[os.path.splitext(fname)[0]] = (None, source)
                sys.stderr.write("plugins-ctl: %s\n" % exc)
    return found


# -- apply: the root side of the web plugin controls ------------------------
def web_control_ready(config):
    """Plugin changes from the web page need web auth on, with its credential
    set. Checked here as well as in the daemon, so the root side enforces it."""
    web = config.get("web", {}) or {}
    mode = str(web.get("auth") or "none").lower()
    if mode == "system":
        # The page authenticates against the device login account; the login
        # is verified live (checkauth), so there is no stored credential here.
        return True
    if mode == "basic":
        return bool(web.get("username")) and bool(web.get("password"))
    if mode == "token":
        return bool(web.get("token"))
    return False


def check_choice(opt, spec, value):
    """Refuse a value outside the option's declared ``choices`` (ValueError)."""
    choices = (spec or {}).get("choices")
    if choices and value not in choices:
        raise ValueError("%s must be one of: %s"
                         % (opt, ", ".join(str(c) for c in choices)))


def web_literal(opt, spec, value):
    """Check a submitted value against the option's declared type (and
    choices) and render it as a TOML literal. Raises ValueError with an
    operator-facing message."""
    type_name = (spec or {}).get("type", "str")
    check_choice(opt, spec, value)
    if type_name == "bool":
        if not isinstance(value, bool):
            raise ValueError("%s must be on or off" % opt)
        return "true" if value else "false"
    if type_name == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("%s must be a whole number" % opt)
        return str(value)
    if type_name == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            raise ValueError("%s must be a number" % opt)
        return repr(float(value))
    if type_name == "str":
        if not isinstance(value, str):
            raise ValueError("%s must be text" % opt)
        if len(value) > MAX_STRING:
            raise ValueError("%s is too long" % opt)
        cs = config_set_module()
        try:
            return cs.toml_string(value)
        except cs.ConfigSetError:
            raise ValueError("%s contains control characters" % opt) from None
    raise ValueError("%s (%s) can't be edited from the web page; use the CLI"
                     % (opt, type_name))


def record_ack():
    """Remember the authorized-use acknowledgment, as the CLI does."""
    os.makedirs(os.path.dirname(ACK_FILE), exist_ok=True)
    fd = os.open(ACK_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w") as handle:
        handle.write("acknowledged %s\n" % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


def _silent_cli_error(what, rc):
    """A message for when the CLI failed with no output of its own, so the web
    page shows something actionable instead of a bare generic string. The empty
    output means the CLI aborted before it could log (e.g. a `set -e` abort), so
    point at the journal where the real cause is recorded."""
    return ("could not change %s (helper exited %d with no message); "
            "see 'journalctl -u kestrel-plugins-apply' and run the same "
            "command by hand to see why" % (what, rc))


# The apply timeouts nest so each layer answers before the one waiting on it
# gives up: this CLI run (40s) < the helper unit's RuntimeMaxSec (50s) < the
# daemon's socket client (applyclient, 55s). A CLI run that overruns comes back
# as an error the page can show, instead of the client timing out on a change
# that then lands anyway. The CLI keeps at least the ~30s it effectively had
# before (the old RuntimeMaxSec), since killing it can leave a change half
# done. The slow targets (capture, agent, config) come from core web routes,
# which have no on_webhook timeout; the plugin-button targets are quick
# fire-and-forget CLI calls well inside a plugin page's 30s on_webhook timeout.
CLI_TIMEOUT = 40


def _run_capture_cli(args):
    """Run the shipped CLI to change capture, capturing its output. The CLI is
    root-owned and trusted (not plugin code), the same trust level as the
    systemctl/systemd-run calls here. Returns (returncode, combined_output)."""
    try:
        proc = subprocess.run(
            [PWN_TOOL] + list(args), capture_output=True, text=True,
            timeout=CLI_TIMEOUT, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return proc.returncode, ((proc.stderr or "") + (proc.stdout or "")).strip()


def apply_capture(change):
    """Enable or disable capture from the web page:

      {"target": "capture", "enabled": bool, "ack": bool}

    Enabling needs the authorized-use acknowledgment (the same ack file as the
    CLI and as a network plugin). Once confirmed, the CLI's `capture enable
    --yes` records the ack and does adapter detection, the config write and the
    service enable, so a missing dongle surfaces as its error. No daemon restart:
    the daemon reads capture state live."""
    enabled = change.get("enabled")
    if not isinstance(enabled, bool):
        return {"ok": False, "error": "bad request"}
    if enabled:
        if not os.path.exists(ACK_FILE) and change.get("ack") is not True:
            return {"ok": False, "need_ack": True,
                    "error": "capture transmits to force handshakes: confirm "
                    "authorized use to enable it"}
        rc, out = _run_capture_cli(["capture", "enable", "--yes"])
        verb = "enabled"
    else:
        rc, out = _run_capture_cli(["capture", "disable"])
        verb = "disabled"
    if rc != 0:
        detail = out.splitlines()[-1] if out else _silent_cli_error("capture", rc)
        return {"ok": False, "error": detail}
    sys.stderr.write("plugins-ctl apply: capture %s via web\n" % verb)
    return {"ok": True, "capture": enabled, "restart": False}


def apply_agent(change):
    """Set the learning agent's algorithm/policy and enable/disable it from the
    web page:

      {"target": "agent", "algorithm": <enum>, "policy": <enum>, "enabled": bool}

    Each value is enum-validated here (an unknown algorithm/policy is rejected
    and never written, since the value selects a class to import), then the
    change is applied by shelling to the trusted, root-owned CLI (`kestrel
    agent ...`) so the config write, the capture-enabled precondition and the
    service restart match exactly what the terminal does and the two paths never
    drift. No daemon restart: the daemon reads the agent's state live."""
    # A manual "train now" request: fire-and-forget to the trusted CLI, which
    # drops a request file the running agent picks up. No config change and no
    # restart; it just asks the agent to fine-tune.
    action = change.get("action")
    if action is not None:
        if action != "train":
            return {"ok": False, "error": "bad request"}
        rc, out = _run_capture_cli(["agent", "train-now"])
        if rc != 0:
            detail = out.splitlines()[-1] if out else _silent_cli_error("agent", rc)
            return {"ok": False, "error": detail}
        sys.stderr.write("plugins-ctl apply: agent: train requested via web\n")
        return {"ok": True, "changed": ["train"], "restart": False}

    algorithm = change.get("algorithm")
    policy = change.get("policy")
    enabled = change.get("enabled")
    if algorithm is not None and algorithm not in AGENT_ALGORITHMS:
        return {"ok": False, "error": "unknown algorithm: %s" % algorithm}
    if policy is not None and policy not in AGENT_POLICIES:
        return {"ok": False, "error": "unknown policy: %s" % policy}
    if enabled is not None and not isinstance(enabled, bool):
        return {"ok": False, "error": "bad request"}

    set_args = []
    if algorithm is not None:
        set_args += ["--algorithm", algorithm]
    if policy is not None:
        set_args += ["--policy", policy]
    changed = [k for k in ("algorithm", "policy") if change.get(k) is not None]

    if enabled is True:
        # `agent enable` takes the same flags and applies them as it enables.
        rc, out = _run_capture_cli(["agent", "enable", "--yes"] + set_args)
        if "enabled" not in changed:
            changed.append("enabled")
    else:
        # Apply algorithm/policy first (restarts the agent if it is running),
        # then disable if asked.
        if set_args:
            rc, out = _run_capture_cli(["agent", "set"] + set_args)
            if rc != 0:
                detail = out.splitlines()[-1] if out else _silent_cli_error("agent", rc)
                return {"ok": False, "error": detail}
        if enabled is False:
            rc, out = _run_capture_cli(["agent", "disable"])
            changed.append("enabled")
        elif not set_args:
            return {"ok": True, "changed": [], "restart": False}
        else:
            rc, out = 0, ""
    if rc != 0:
        detail = out.splitlines()[-1] if out else _silent_cli_error("agent", rc)
        return {"ok": False, "error": detail}
    sys.stderr.write("plugins-ctl apply: agent: changed %s via web\n"
                     % ", ".join(changed))
    return {"ok": True, "changed": changed, "restart": False}


def apply_bt_pair(change):
    """Restart Bluetooth pairing from the web page:

      {"target": "bt-pair"}

    Forgets any currently paired phone and reopens the onboarding window by
    shelling to the trusted, root-owned CLI (`kestrel network bt-pair`),
    so the web path does exactly what the terminal does. Gated on web auth by
    apply_change before this runs. No daemon restart - it only touches the
    Bluetooth onboarding service."""
    rc, out = _run_capture_cli(["network", "bt-pair"])
    if rc != 0:
        detail = out.splitlines()[-1] if out else "could not restart pairing"
        return {"ok": False, "error": detail}
    sys.stderr.write("plugins-ctl apply: bt-pair (reopened onboarding) via web\n")
    return {"ok": True, "bt_pair": True, "restart": False}


# Generous upper bound on a whitelisted entry from the web (an ESSID is <=32
# bytes, a MAC 17); just bounds abuse of the free-text field.
WHITELIST_MAX = 64


def apply_capture_whitelist(change):
    """Add or remove one capture-whitelist entry from the web page:

      {"target": "capture-whitelist", "action": "add"|"remove", "entry": str}

    The entry (an ESSID or BSSID that must never be actively attacked) is handed
    to the trusted CLI, which writes the [capture] whitelist array through the
    array-aware config writer, so the web path matches the terminal exactly.
    Gated on web auth by apply_change. No daemon or capture restart: the
    whitelist is read when capture next (re)starts."""
    action = change.get("action")
    entry = change.get("entry")
    if action not in ("add", "remove") or not isinstance(entry, str):
        return {"ok": False, "error": "bad request"}
    entry = entry.strip()
    if not entry:
        return {"ok": False, "error": "enter an AP name or MAC to whitelist"}
    if len(entry) > WHITELIST_MAX:
        return {"ok": False, "error": "that entry is too long"}
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in entry):
        return {"ok": False, "error": "that entry has invalid characters"}
    rc, out = _run_capture_cli(["capture", "whitelist", action, entry])
    if rc != 0:
        detail = out.splitlines()[-1] if out else _silent_cli_error("the whitelist", rc)
        return {"ok": False, "error": detail}
    sys.stderr.write("plugins-ctl apply: capture whitelist %s via web\n" % action)
    return {"ok": True, "whitelist": action, "restart": False}


def apply_power(change):
    """Reboot or shut the device down:

      {"target": "power", "action": "reboot" | "shutdown"}

    The daemon runs as `pi` and can't power the device off itself, so the real
    command is deferred to a transient timer (see run_power) a moment after the
    reply, letting it reach the browser (or the plugin that asked) first."""
    action = change.get("action")
    if action not in POWER_CMDS:
        return {"ok": False, "error": "unknown power action"}
    sys.stderr.write("plugins-ctl apply: %s via web\n" % action)
    return {"ok": True, "power": action}


# The release tags the Release workflow cuts (X.Y.Z or X.Y.Z-beta.N).
_UPDATE_TAG_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-beta\.[0-9]+)?")


def apply_update(change):
    """Apply an in-place app-layer update from the web page:

      {"target": "update", "action": "apply", "tag": "0.7.0"}

    The daemon runs as `pi`; the real work (clone the release, overwrite the
    installed scripts/package/units, restart services) needs root and is the
    shipped CLI's `update apply`, so it is deferred to a transient timer a
    moment after the reply (see run_update), letting the browser get its answer
    before the daemon restarts under it. ``tag`` is the release the operator
    confirmed; the CLI refuses unless that is still the one it would install,
    and re-verifies the release with the server as root, so nothing here
    trusts the daemon's view."""
    if change.get("action") != "apply":
        return {"ok": False, "error": "bad request"}
    tag = change.get("tag")
    if not isinstance(tag, str) or not _UPDATE_TAG_RE.fullmatch(tag):
        return {"ok": False, "error": "bad request"}
    # Optional "update without a fresh backup": the CLI re-verifies the release
    # either way, so this only skips the pre-update mirror, granting no new
    # privilege. Coerced to a plain bool so the marker is never attacker-shaped.
    no_backup = bool(change.get("no_backup"))
    sys.stderr.write("plugins-ctl apply: update apply %s via web%s\n"
                     % (tag, " (no-backup)" if no_backup else ""))
    return {"ok": True, "update": "apply", "update_tag": tag,
            "update_no_backup": no_backup}


def apply_update_check(change, config):
    """Ask the updates plugin to check for a new release now, from the web page:

      {"target": "update-check", "action": "check-now"}

    Fire-and-forget to the trusted, root-owned CLI (`update check`), which drops
    a trigger file the running plugin picks up on its next epoch - the same path
    the terminal uses. No config change and no daemon restart. A quick pre-flight
    (the updates plugin is enabled) makes the page show a useful error instead of
    a silent no-op. Gated on web auth by apply_change. Additive and read-only: it
    only requests a check, it never applies anything."""
    if change.get("action") != "check-now":
        return {"ok": False, "error": "bad request"}
    if not plugin_table(config, "updates").get("enabled", False):
        return {"ok": False, "error": "enable the updates plugin first"}
    rc, out = _run_capture_cli(["update", "check"])
    if rc != 0:
        detail = out.splitlines()[-1] if out else _silent_cli_error("update", rc)
        return {"ok": False, "error": detail}
    sys.stderr.write("plugins-ctl apply: update check via web\n")
    return {"ok": True, "update_check": True, "restart": False}


def apply_backup_restore(change, config):
    """Restore the capture data and agent model from the remote backup:

      {"target": "backup-restore", "action": "restore"}

    The privileged, possibly slow work (an rsync pull of the whole store, then a
    chown) is the shipped CLI's `backup restore --yes`, deferred to a transient
    timer a moment after the reply (see run_backup_restore) so the browser gets
    its answer first. A quick pre-flight here catches the common
    not-configured/not-enabled cases synchronously so the page shows a useful
    error instead of a silent background no-op. Gated on web auth by
    apply_change. Never deletes anything: a restore only adds/overwrites."""
    if change.get("action") != "restore":
        return {"ok": False, "error": "bad request"}
    table = plugin_table(config, "backup")
    if not table.get("enabled", False):
        return {"ok": False, "error": "enable the backup plugin first"}
    missing = [k for k in ("host", "user", "path")
               if not str(table.get(k) or "").strip()]
    if missing:
        return {"ok": False, "error": "set the backup remote first (%s)"
                % ", ".join(missing)}
    # The passwordless-SSH (key existence) check lives in the daemon (web
    # `_backup_restore_ready`, and the `backup restore` CLI's own check), NOT
    # here: this helper runs under a hardened systemd unit with ProtectHome=yes,
    # so /home is empty to it and os.path.exists("/home/pi/.ssh/...") is always
    # false - checking the key here false-reported "not set up" even when the
    # key was present. The deferred restore still records an error on its state
    # card if the key really is missing.
    sys.stderr.write("plugins-ctl apply: backup restore via web\n")
    return {"ok": True, "backup_restore": True, "restart": False}


def apply_backup(change, config):
    """Start a manual backup now, from the web page:

      {"target": "backup", "action": "now"}

    The privileged, possibly slow work (an rsync/scp push of the whole store) is
    the shipped CLI's `backup now`, deferred to a transient timer a moment after
    the reply (see run_backup_now) so the browser gets its answer first. It is the
    same push the plugin runs automatically, writing the same state file the backup
    card reads, so the dashboard reflects the manual run on the plugin's next epoch.
    A quick pre-flight here (enabled, remote set) makes the page show a useful error
    instead of a silent no-op. The passwordless-SSH (key existence) check lives in
    the daemon and the `backup now` CLI, NOT here: this helper runs under a hardened
    unit with ProtectHome=yes, so /home is empty to it and a key check would always
    false-fail. Gated on web auth by apply_change. Additive, never destructive: a
    backup only copies to the remote."""
    if change.get("action") != "now":
        return {"ok": False, "error": "bad request"}
    table = plugin_table(config, "backup")
    if not table.get("enabled", False):
        return {"ok": False, "error": "enable the backup plugin first"}
    missing = [k for k in ("host", "user", "path")
               if not str(table.get(k) or "").strip()]
    if missing:
        return {"ok": False, "error": "set the backup remote first (%s)"
                % ", ".join(missing)}
    sys.stderr.write("plugins-ctl apply: backup now via web\n")
    return {"ok": True, "backup_now": True, "restart": False}


def apply_remote_train(change, config):
    """Ask the remote-train plugin to reconcile and launch any due training runs
    now, from the web page:

      {"target": "remote-train", "action": "train-now"}

    Fire-and-forget to the trusted, root-owned CLI (`remote-train now`), which
    drops a trigger file the running plugin picks up on its next epoch - the same
    path the terminal uses. No config change and no daemon restart. A quick
    pre-flight here (enabled, host set, key installed) makes the page show a
    useful error instead of a silent no-op. Gated on web auth by apply_change.
    Additive, never destructive: it only requests training."""
    if change.get("action") != "train-now":
        return {"ok": False, "error": "bad request"}
    table = plugin_table(config, "remote-train")
    if not table.get("enabled", False):
        return {"ok": False, "error": "enable the remote-train plugin first"}
    missing = [k for k in ("train_host", "train_user", "train_path")
               if not str(table.get(k) or "").strip()]
    if missing:
        return {"ok": False, "error": "set the training host first (%s)"
                % ", ".join(missing)}
    # The SSH-key existence check lives in the daemon (web `_remote_train_ready`,
    # and the plugin/CLI), NOT here: this helper runs under a hardened systemd
    # unit with ProtectHome=yes, so /home is empty to it and
    # os.path.exists("/home/pi/.ssh/...") is always false - checking the key here
    # false-reported "not set up" even when the key was present.
    rc, out = _run_capture_cli(["remote-train", "now"])
    if rc != 0:
        detail = out.splitlines()[-1] if out else _silent_cli_error("remote-train", rc)
        return {"ok": False, "error": detail}
    sys.stderr.write("plugins-ctl apply: remote-train now via web\n")
    return {"ok": True, "remote_train": True, "restart": False}


def _path_under(value, base):
    """True if ``value`` is an absolute path strictly inside ``base``, with no
    '.' or '..' component. Checked on the text, never resolved: a symlink in a
    pi-owned tree is pi's to plant, and the CLI re-checks before using it."""
    if not value.startswith(base.rstrip("/") + "/"):
        return False
    parts = value.rstrip("/").split("/")
    return "." not in parts and ".." not in parts and len(parts) > len(base.rstrip("/").split("/"))


def _config_literal(spec, value):
    """Validate a submitted config value against its CONFIG_SETTABLE spec and
    render it as a TOML literal. Raises ValueError with an operator-facing
    message. This is the authoritative check - the web form's hints only mirror
    it."""
    vtype = spec["type"]
    if vtype == "bool":
        if not isinstance(value, bool):
            raise ValueError("must be on or off")
        return "true" if value else "false"
    if vtype == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("must be a whole number")
        if "min" in spec and value < spec["min"]:
            raise ValueError("must be at least %d" % spec["min"])
        if "max" in spec and value > spec["max"]:
            raise ValueError("must be at most %d" % spec["max"])
        return str(value)
    if vtype == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            raise ValueError("must be a number")
        value = float(value)
        if "min" in spec and value < spec["min"]:
            raise ValueError("must be at least %s" % spec["min"])
        if "max" in spec and value > spec["max"]:
            raise ValueError("must be at most %s" % spec["max"])
        return repr(value)
    if vtype == "enum":
        if not isinstance(value, str) or value not in spec["choices"]:
            raise ValueError("must be one of: %s" % ", ".join(spec["choices"]))
        return config_set_module().toml_string(value)
    if vtype == "str":
        if not isinstance(value, str):
            raise ValueError("must be text")
        if len(value) > spec.get("maxlen", MAX_STRING):
            raise ValueError("is too long")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value):
            raise ValueError("must be a plain file name (letters, digits, '.', '_', "
                             "'-'; no '/' and no leading '.')")
        if "under" in spec and not _path_under(value, spec["under"]):
            raise ValueError("must be a folder inside %s" % spec["under"])
        cs = config_set_module()
        try:
            return cs.toml_string(value)
        except cs.ConfigSetError:
            raise ValueError("contains control characters") from None
    raise ValueError("can't be edited from the web page")


def _config_restart(table, key=""):
    """What restarting a change to ``table``/``key`` needs: ``(restart_daemon,
    hint)``. A [daemon]/[web] change needs the plugin host restarted (done after
    the reply, like a plugin change); capture/agent changes are picked up when
    those services next (re)start, so the page just says so and nothing is
    bounced. A handful of [web] display keys are read live on each render, so
    they take effect without a restart."""
    if table == "web" and key in _WEB_LIVE_KEYS:
        return False, "Saved."
    if table in ("daemon", "web"):
        return True, "The dashboard will restart to apply this."
    if table == "capture" or table.startswith("capture."):
        return False, "Saved. Capture will use it the next time it (re)starts."
    if table == "agent" or table.startswith("agent."):
        return False, "Saved. The agent will use it the next time it (re)starts."
    return False, "Saved."


def apply_config_set(change):
    """Set one allow-listed config.toml key from the web Settings page:

      {"target": "config-set", "table": ..., "key": ..., "value": ...}

    Only a (table, key) in CONFIG_SETTABLE is accepted; the value is checked
    against its declared type/range here (the authoritative gate), then written
    through the single-key config-set writer - the same guardrail the CLI uses,
    which re-parses and refuses any edit that changes more than the one key.
    Returns a restart flag/hint so the page can show an accurate notice."""
    table = change.get("table")
    key = change.get("key")
    value = change.get("value")
    if not isinstance(table, str) or not isinstance(key, str):
        return {"ok": False, "error": "bad request"}
    spec = CONFIG_SETTABLE.get("%s.%s" % (table, key))
    if spec is None:
        return {"ok": False, "error": "%s.%s can't be edited from the web page; "
                "use the CLI or edit config.toml" % (table, key)}
    try:
        literal = _config_literal(spec, value)
    except ValueError as exc:
        return {"ok": False, "error": "%s.%s %s" % (table, key, exc)}
    cs = config_set_module()
    try:
        cs.set_value(CONFIG, table, key, literal)
    except (OSError, cs.ConfigSetError) as exc:
        return {"ok": False, "error": "could not write the config: %s" % exc}
    restart, hint = _config_restart(table, key)
    sys.stderr.write("plugins-ctl apply: config-set %s.%s via web\n" % (table, key))
    return {"ok": True, "changed": ["%s.%s" % (table, key)],
            "restart": restart, "restart_hint": hint}


def apply_change(change):
    """Validate and apply one change from the web page.

    A plugin change:
      {"plugin": name, "set": {option: value, ...}, "enabled": bool, "ack": bool}
    or a capture change:
      {"target": "capture", "enabled": bool, "ack": bool}  (see apply_capture)

    For a plugin: only declared options of a scalar type, checked against their
    declared type; an empty text value keeps the current one (secrets are never
    echoed back to the form, so empty means "unchanged"). Enabling needs every
    required option set, and a `network` plugin needs the authorized-use
    acknowledgment. Only [plugins.<name>] is written. Returns the reply; a
    "restart" flag asks the caller to restart the daemon after replying."""
    if not isinstance(change, dict):
        return {"ok": False, "error": "bad request"}
    config = load_config()
    # Power (reboot/shutdown) is allowed regardless of web auth. Unlike the plugin
    # and capture controls (which exist only to serve the web page, so they are
    # inert when the page is read-only), a power action is also driven by
    # device-safety automation - the UPS plugins' low-battery auto-shutdown -
    # which must work whenever that plugin is active, not only when the web UI is
    # on. The socket is already restricted to the pi group, and the web /power
    # buttons stay gated on web auth at the route, with their own confirm step.
    if change.get("target") == "power":
        return apply_power(change)
    if not web_control_ready(config):
        return {"ok": False, "error": "plugin controls are off: turn on web auth "
                "first (sudo kestrel web auth basic)"}
    if change.get("target") == "capture":
        return apply_capture(change)
    if change.get("target") == "config-set":
        return apply_config_set(change)
    if change.get("target") == "agent":
        return apply_agent(change)
    if change.get("target") == "bt-pair":
        return apply_bt_pair(change)
    if change.get("target") == "capture-whitelist":
        return apply_capture_whitelist(change)
    if change.get("target") == "update":
        return apply_update(change)
    if change.get("target") == "update-check":
        return apply_update_check(change, config)
    if change.get("target") == "backup-restore":
        return apply_backup_restore(change, config)
    if change.get("target") == "backup":
        return apply_backup(change, config)
    if change.get("target") == "remote-train":
        return apply_remote_train(change, config)
    if change.get("target") == "settings-import":
        return apply_settings_import(change, config)
    if change.get("target") == "settings-finish":
        return apply_settings_finish(change, config)
    name = change.get("plugin")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return {"ok": False, "error": "bad plugin name"}
    plugins = static_plugins()
    decl = plugins.get(name, (None, None))[0]
    if decl is None:
        # Not found, or its declarations aren't plain literals (reading them
        # would mean running the plugin as root; the daemon refuses it too).
        return {"ok": False, "error": "%s can't be managed: no such plugin, or "
                "its declarations aren't plain literals" % name}
    options = decl["options"]
    updates = change.get("set", {})
    enabled = change.get("enabled")
    if not isinstance(updates, dict) or (enabled is not None and not isinstance(enabled, bool)):
        return {"ok": False, "error": "bad request"}

    table = plugin_table(config, name)
    post = dict(table)
    items, changed = [], []
    for opt, value in updates.items():
        if opt not in options:
            return {"ok": False, "error": "unknown option: %s" % opt}
        spec = options[opt] or {}
        # A root_only option is one root acts on (e.g. where updates come
        # from). Anything that can reach this socket runs as pi, so it may
        # never set one; only the CLI (`plugins-ctl set`, run by sudo) can.
        if spec.get("root_only"):
            return {"ok": False, "error": "%s can only be set from the terminal: "
                    "sudo kestrel plugins enable %s --set %s=..." % (opt, name, opt)}
        if value == "" and spec.get("type", "str") == "str":
            continue
        try:
            literal = web_literal(opt, spec, value)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if opt in table and table[opt] == value and type(table[opt]) is type(value):
            continue
        items.append((opt, literal))
        changed.append(opt)
        post[opt] = value

    if enabled is True:
        missing = [opt for opt, spec in options.items()
                   if (spec or {}).get("required") and "default" not in (spec or {})
                   and post.get(opt) in (None, "")]
        if missing:
            return {"ok": False, "missing": missing,
                    "error": "set %s before enabling %s" % (", ".join(missing), name)}
        if "network" in decl["capabilities"] and not os.path.exists(ACK_FILE):
            if change.get("ack") is not True:
                return {"ok": False, "need_ack": True,
                        "error": "%s sends data off the device: confirm authorized "
                        "use to enable it" % name}
            record_ack()
    if enabled is not None and bool(table.get("enabled", False)) != enabled:
        items.append(("enabled", "true" if enabled else "false"))
        changed.append("enabled")

    if not items:
        return {"ok": True, "changed": [], "restart": False}
    cs = config_set_module()
    try:
        cs.set_many(CONFIG, "plugins." + name, items)
    except (OSError, cs.ConfigSetError) as exc:
        return {"ok": False, "error": "could not write the config: %s" % exc}
    # Audit line in the journal: option names only, never values.
    sys.stderr.write("plugins-ctl apply: %s: changed %s\n" % (name, ", ".join(
        "%s(secret)" % opt if (options.get(opt) or {}).get("secret") else opt
        for opt in changed)))
    return {"ok": True, "changed": changed, "restart": True}


# -- checkauth: verify a web login against the device account ---------------
# The dashboard login is a person's account: never root, a system account
# (uid under 1000, or nobody) or an account that can't log in.
AUTH_MIN_UID = 1000
AUTH_NOBODY_UID = 65534
AUTH_NOLOGIN_SHELLS = ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false")
# What an unknown or refused account is checked against, so the answer takes
# about as long as for a real one and doesn't say which accounts exist.
AUTH_DUMMY_SETTING = "$6$kestrelcheckauth$"
# Every check, from the web page or any pi process, shares one failure count
# here (root-only: /run is root's). Past AUTH_FREE failures in AUTH_WINDOW
# seconds, checks are spaced min(AUTH_MAX_DELAY, 0.25 * 2**(n - AUTH_FREE))
# seconds apart; a check that would wait longer than AUTH_MAX_WAIT is answered
# "busy" at once. A success clears the count.
AUTH_STATE_DIR = "/run/kestrel-auth"
AUTH_FREE = 5
AUTH_WINDOW = 600
AUTH_MAX_DELAY = 4.0
AUTH_MAX_WAIT = 30.0


def auth_account_ok(username, getpwnam=None):
    """True if ``username`` is an account the dashboard may sign in as."""
    if getpwnam is None:
        import pwd
        getpwnam = pwd.getpwnam
    try:
        entry = getpwnam(username)
    except (KeyError, OSError, ValueError):
        return False
    return (entry.pw_uid >= AUTH_MIN_UID and entry.pw_uid != AUTH_NOBODY_UID
            and (entry.pw_shell or "") not in AUTH_NOLOGIN_SHELLS)


def verify_system_password(username, password, getspnam=None, crypt_fn=None,
                           getpwnam=None):
    """True if ``password`` is the system account ``username``'s password.

    Reads the account's hash from /etc/shadow (root-only, which is why this
    runs here and not in the pi daemon) and compares with crypt, in constant
    time. Only an account :func:`auth_account_ok` allows can match; a locked or
    password-less account (``*``/``!``/empty hash) never does. Every other case
    still runs crypt once (against ``AUTH_DUMMY_SETTING``), so the time taken
    doesn't tell an unknown account from a wrong password. ``getspnam``/
    ``crypt_fn``/``getpwnam`` are injectable for tests; the defaults use the
    stdlib ``spwd``/``crypt``/``pwd`` (present on the image's Python 3.11),
    imported lazily so this module still loads where they are absent."""
    if not username or not password:
        return False
    if crypt_fn is None:
        try:
            import crypt
        except ImportError:
            return False
        crypt_fn = crypt.crypt
    hashed = ""
    if auth_account_ok(username, getpwnam):
        if getspnam is None:
            try:
                import spwd
            except ImportError:
                return False
            getspnam = spwd.getspnam
        try:
            hashed = getspnam(username).sp_pwdp or ""
        except (KeyError, PermissionError, OSError):
            hashed = ""
    usable = bool(hashed) and hashed[0] not in "*!" and ":" not in hashed
    try:
        calc = crypt_fn(password, hashed if usable else AUTH_DUMMY_SETTING)
    except Exception:  # noqa: BLE001 - a bad/unsupported hash is just "no match"
        return False
    return usable and bool(calc) and hmac.compare_digest(calc, hashed)


class AuthBackoff:
    """The shared failure count behind every password check (see AUTH_*).

    State is one small JSON file in a root-only directory, read and written
    under ``flock`` and never through a symlink. If the state can't be used
    (it should always be usable as root) checks go ahead without the backoff
    rather than locking the owner out."""

    def __init__(self, state_dir=None, clock=time.time, sleep=time.sleep):
        self.state_dir = state_dir or AUTH_STATE_DIR
        self.clock, self.sleep = clock, sleep

    def _open(self):
        import stat
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)
        st = os.lstat(self.state_dir)
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
                or st.st_mode & 0o077):
            raise OSError("unsafe auth state directory")
        return os.open(os.path.join(self.state_dir, "fails.json"),
                       os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)

    def _update(self, change):
        """Run ``change(state, now)`` on the state under the lock; its return
        value is returned, and the (possibly changed) state is saved."""
        import fcntl
        fd = self._open()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            raw = os.read(fd, 64 * 1024)
            try:
                state = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                state = {}
            now = self.clock()
            fails = [t for t in state.get("fails", ())
                     if isinstance(t, (int, float)) and 0 <= now - t < AUTH_WINDOW]
            nxt = state.get("next")
            state = {"fails": fails[-1000:],
                     "next": nxt if isinstance(nxt, (int, float)) else 0.0}
            result = change(state, now)
            data = json.dumps(state).encode("utf-8")
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, data)
            return result
        finally:
            os.close(fd)

    def reserve(self):
        """Seconds this check must wait first (0 when under the free count),
        or None when it would wait longer than AUTH_MAX_WAIT ("busy")."""
        def change(state, now):
            n = len(state["fails"])
            if n < AUTH_FREE:
                return 0.0
            delay = min(AUTH_MAX_DELAY, 0.25 * 2 ** (n - AUTH_FREE))
            slot = max(now, state["next"])
            if slot - now > AUTH_MAX_WAIT:
                return None
            state["next"] = slot + delay
            return slot - now
        return self._update(change)

    def record(self, ok):
        def change(state, now):
            if ok:
                state["fails"], state["next"] = [], 0.0
            else:
                state["fails"].append(now)
        self._update(change)


def cmd_checkauth(backoff=None):
    """Read {"username","password"} JSON on stdin, reply {"ok": bool}, or
    {"ok": false, "error": "busy"} when the backoff would make the caller wait
    too long. Never logs or echoes the password; the journal records only the
    username and the verdict."""
    raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
    username = None
    if len(raw) > MAX_REQUEST:
        reply = {"ok": False, "error": "request too large"}
    else:
        try:
            req = json.loads(raw.decode("utf-8"))
            username = req.get("username")
            password = req.get("password")
        except (ValueError, AttributeError):
            reply = {"ok": False, "error": "bad request"}
        else:
            if not isinstance(username, str) or not isinstance(password, str):
                reply = {"ok": False, "error": "bad request"}
            else:
                reply = _checked(username, password, backoff or AuthBackoff())
    if "error" not in reply:
        sys.stderr.write("plugins-ctl checkauth: %s: %s\n"
                         % (username, "ok" if reply["ok"] else "denied"))
    elif reply["error"] == "busy":
        sys.stderr.write("plugins-ctl checkauth: %s: busy (too many failures)\n"
                         % username)
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
    # A denied login is an answer, not a failure: each connection runs as its
    # own kestrel-web-auth@ instance, and a non-zero exit would leave one
    # "failed" unit behind per wrong password. Only a crash exits non-zero.
    return 0


def _checked(username, password, backoff):
    """Verify through the shared backoff (or without it if its state can't be
    used)."""
    try:
        wait = backoff.reserve()
    except OSError as exc:
        sys.stderr.write("plugins-ctl checkauth: backoff state unavailable (%s)\n"
                         % exc.__class__.__name__)
        return {"ok": verify_system_password(username, password)}
    if wait is None:
        return {"ok": False, "error": "busy"}
    if wait > 0:
        backoff.sleep(wait)
    ok = verify_system_password(username, password)
    try:
        backoff.record(ok)
    except OSError:
        pass
    return {"ok": ok}


def restart_daemon():
    # Not on our stdout (the connection), so the daemon sees the reply end now.
    try:
        subprocess.run(RESTART_CMD, check=False, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("plugins-ctl apply: could not restart %s: %s\n"
                         % (DAEMON_SERVICE, exc))


def run_power(action):
    # Deferred past the reply (same as restart_daemon) so the browser gets its
    # answer before the device reboots or powers off.
    cmd = POWER_CMDS.get(action)
    if not cmd:
        return
    try:
        subprocess.run(["systemd-run", "--quiet", "--collect", "--on-active=2"] + cmd,
                       check=False, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("plugins-ctl apply: could not %s: %s\n" % (action, exc))


def run_update(tag, no_backup=False):
    # Deferred past the reply (same as run_power) so the browser gets its answer
    # before the daemon restarts under the in-place update. The shipped CLI does
    # the privileged work: verify and clone the release, exec the clone's apply
    # engine so overwriting the installed CLI/package is safe, restart services.
    # A fixed unit name means a second request while one is pending or running
    # is refused by systemd rather than started alongside (the engine also
    # takes a lock). --no-backup only skips the pre-update mirror; the CLI still
    # re-verifies the release, so it is not a privilege.
    cmd = ["systemd-run", "--quiet", "--collect", "--on-active=2",
           "--unit=kestrel-update",
           PWN_TOOL, "update", "apply", "--yes", "--expect", tag]
    if no_backup:
        cmd.append("--no-backup")
    try:
        subprocess.run(cmd, check=False, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("plugins-ctl apply: could not start update: %s\n" % exc)


def run_backup_restore():
    # Deferred past the reply (same as run_power/run_update) so the browser gets
    # its answer before the restore runs. The shipped CLI pulls the data back and
    # fixes ownership; it validates config/key again and logs to the journal.
    try:
        subprocess.run(["systemd-run", "--quiet", "--collect", "--on-active=2",
                        PWN_TOOL, "backup", "restore", "--yes"],
                       check=False, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("plugins-ctl apply: could not start backup restore: %s\n" % exc)


def run_backup_now():
    # Deferred past the reply (same as run_backup_restore) so the browser gets its
    # answer before the backup runs. The shipped CLI pushes the store to the remote
    # and writes the state file the backup card reads; it validates config/key again
    # and logs to the journal.
    try:
        subprocess.run(["systemd-run", "--quiet", "--collect", "--on-active=2",
                        PWN_TOOL, "backup", "now"],
                       check=False, timeout=15,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write("plugins-ctl apply: could not start backup now: %s\n" % exc)


def cmd_apply():
    raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        reply = {"ok": False, "error": "request too large"}
    else:
        try:
            change = json.loads(raw.decode("utf-8"))
        except ValueError:
            reply = {"ok": False, "error": "bad request"}
        else:
            try:
                reply = apply_change(change)
            except Exception as exc:  # noqa: BLE001 - always answer the daemon
                sys.stderr.write("plugins-ctl apply failed: %r\n" % exc)
                reply = {"ok": False, "error": "internal error; see journalctl "
                         "-u 'kestrel-plugins-apply@*'"}
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
    if reply.get("restart"):
        restart_daemon()
    if reply.get("power"):
        run_power(reply["power"])
    if reply.get("update"):
        run_update(reply["update_tag"], reply.get("update_no_backup"))
    if reply.get("backup_restore"):
        run_backup_restore()
    if reply.get("backup_now"):
        run_backup_now()
    if reply.get("settings_changed"):
        restart_after_import(reply["settings_changed"], daemon=False)
        restart_daemon()
    # A refused change is an answer, not a failure (as in cmd_checkauth): a
    # non-zero exit would leave a "failed" kestrel-plugins-apply@ instance.
    return 0


# -- export-settings: the settings changed from the shipped defaults ---------
# `kestrel settings export` (root: config.toml holds secrets) writes the keys
# whose value differs from the shipped config.toml, which the build and the
# in-place updater install beside this helper as config.default.toml. The file
# is TOML that mirrors config.toml's tables, plus a [kestrel-settings] header,
# so a new image can import it; only what the operator changed is carried, so
# the new release's own defaults still land everywhere else. Secrets (plugin
# options declared "secret", and the web login's password/token) are left out
# unless asked for, and only their names are ever printed. The acknowledgment
# file is never part of it.
CONFIG_DEFAULT = os.environ.get("PWN_CONFIG_DEFAULT",
                                "/usr/local/lib/kestrel/config.default.toml")
VERSION_FILE = os.environ.get("PWN_VERSION_FILE", "/etc/kestrel/version")
SETTINGS_FORMAT = 1
SETTINGS_HEADER = "kestrel-settings"
# Secrets outside the plugin tables (a plugin's are its "secret" options).
CORE_SECRETS = (("web", "password"), ("web", "token"))
RELEASE_VERSION_RE = re.compile(r"\d+\.\d+\.\d+(-beta\.\d+)?")
_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_MISSING = object()


class ExportError(Exception):
    """The settings can't be exported (an unreadable config or defaults)."""


def _same(a, b):
    """Equal in value and in TOML type: true is not 1, and 1.0 is not 1."""
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def changed_settings(live, reference):
    """The parts of ``live`` that differ from ``reference``, as a nested dict.
    Tables are compared key by key, so only a table's changed keys are kept; a
    key the reference doesn't have is kept. A key missing from ``live`` is at
    its code default and is not kept."""
    out = {}
    for key, value in live.items():
        ref = reference.get(key, _MISSING)
        if isinstance(value, dict):
            sub = changed_settings(value, ref if isinstance(ref, dict) else {})
            if sub:
                out[key] = sub
        elif ref is _MISSING or not _same(value, ref):
            out[key] = value
    return out


def _toml_str(value):
    """A TOML basic string. JSON's escaping is valid TOML once non-ASCII stays
    UTF-8; DEL, which JSON leaves alone and TOML refuses bare, is escaped."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_key(key):
    return key if _BARE_KEY_RE.fullmatch(key) else _toml_str(key)


def _toml_render(value):
    """``value`` (as tomllib parsed it) as a TOML value."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_render(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join("%s = %s" % (_toml_key(k), _toml_render(v))
                               for k, v in value.items()) + "}"
    if hasattr(value, "isoformat"):  # a TOML date, time or date-time
        return value.isoformat()
    raise ExportError("can't write a %s value" % type(value).__name__)


def _emit_tables(lines, prefix, table):
    scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict)]
    if scalars:
        lines.append("")
        lines.append("[%s]" % ".".join(_toml_key(part) for part in prefix))
        for key, value in scalars:
            lines.append("%s = %s" % (_toml_key(key), _toml_render(value)))
    for key, value in table.items():
        if isinstance(value, dict):
            _emit_tables(lines, prefix + [key], value)


def _count_settings(table):
    return sum(_count_settings(v) if isinstance(v, dict) else 1
               for v in table.values())


def _read_toml(path, what):
    if tomllib is None:
        raise ExportError("this needs Python 3.11 or later (tomllib)")
    try:
        with open(path, "rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        raise ExportError("%s isn't there (%s)" % (what, path)) from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ExportError("can't read %s (%s): %s" % (what, path, exc)) from None


def device_version():
    try:
        with open(VERSION_FILE, encoding="utf-8") as handle:
            return handle.read().strip() or "unknown"
    except OSError:
        return "unknown"


def export_settings(with_secrets=False, now=None):
    """``(text, summary)``: the settings file and what went into it.

    ``summary`` has ``count`` (settings written), ``secrets_left_out`` and
    ``secrets_included`` (``table.key`` names, never values),
    ``skipped_plugins`` (tables of plugins that aren't installed, or whose
    declarations can't be read, so their secrets can't be told apart) and
    ``version``. Raises ExportError when the config or the defaults can't be
    read: exporting nothing would look like a device with no changes."""
    live = _read_toml(CONFIG, "the config")
    reference = _read_toml(CONFIG_DEFAULT, "the shipped defaults")
    changed = changed_settings(live, reference)

    left_out, included, skipped = [], [], []

    def take_secret(table, key, where):
        if key not in table:
            return
        name = "%s.%s" % (where, key)
        if with_secrets:
            included.append(name)
        else:
            del table[key]
            left_out.append(name)

    for table_name, key in CORE_SECRETS:
        table = changed.get(table_name)
        if isinstance(table, dict):
            take_secret(table, key, table_name)
            if not table:
                del changed[table_name]

    plugin_tables = changed.get("plugins")
    if isinstance(plugin_tables, dict):
        installed = static_plugins()
        for name in list(plugin_tables):
            decl = installed.get(name, (None, None))[0]
            table = plugin_tables[name]
            if decl is None or not isinstance(table, dict):
                skipped.append(name)
                del plugin_tables[name]
                continue
            for opt, spec in (decl.get("options") or {}).items():
                if (spec or {}).get("secret"):
                    take_secret(table, opt, "plugins." + name)
            if not table:
                del plugin_tables[name]
        if not plugin_tables:
            del changed["plugins"]

    version = device_version()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    lines = [
        "# Kestrel settings, exported by `kestrel settings export`.",
        "# Only the settings changed from the shipped defaults are here.",
        ("# It holds API keys and passwords in plain text: keep it private, and"
         "\n# delete it once the new image is set up." if with_secrets else
         "# Secrets are left out: re-enter them on the new image."),
        "# To restore it, see \"Moving your settings to a new image\" in the",
        "# user guide.",
    ]
    top = [(k, v) for k, v in changed.items() if not isinstance(v, dict)]
    if top:  # top-level keys must come before the first table
        lines.append("")
        lines += ["%s = %s" % (_toml_key(k), _toml_render(v)) for k, v in top]
    lines += [
        "",
        "[%s]" % SETTINGS_HEADER,
        "format = %d" % SETTINGS_FORMAT,
        "from_version = %s" % _toml_str(version),
        "exported = %s" % _toml_str(stamp),
        "secrets = %s" % ("true" if with_secrets else "false"),
        "secrets_left_out = %s" % _toml_render(left_out),
    ]
    for key, value in changed.items():
        if isinstance(value, dict):
            _emit_tables(lines, [key], value)
    text = "\n".join(lines) + "\n"
    summary = {"count": _count_settings(changed), "secrets_left_out": left_out,
               "secrets_included": included, "skipped_plugins": skipped,
               "version": version}
    return text, summary


def _names(items):
    return ", ".join(item.replace(".", " ", 1) if item.startswith("web.")
                     else item[len("plugins."):].replace(".", " ", 1)
                     for item in items)


def cmd_export_settings(args):
    """Write the settings file to stdout and a summary (names only) to stderr."""
    with_secrets = False
    for arg in args:
        if arg == "--with-secrets":
            with_secrets = True
        else:
            sys.stderr.write("plugins-ctl: unknown option for export-settings: %s\n" % arg)
            return 2
    try:
        text, summary = export_settings(with_secrets)
    except ExportError as exc:
        sys.stderr.write("plugins-ctl: %s\n" % exc)
        return 1
    sys.stdout.write(text)
    sys.stdout.flush()
    err = sys.stderr.write
    err("Exported %d setting(s) changed from the defaults.\n" % summary["count"])
    if summary["secrets_included"]:
        err("Secrets included: %s.\n" % _names(summary["secrets_included"]))
    if summary["secrets_left_out"]:
        err("Secrets left out (re-enter them on the new image): %s.\n"
            % _names(summary["secrets_left_out"]))
    for name in summary["skipped_plugins"]:
        err("Left out [plugins.%s]: no plugin by that name can be read here.\n" % name)
    if not RELEASE_VERSION_RE.fullmatch(summary["version"]):
        err("Note: this device's version (%s) isn't a release, so a new image may "
            "refuse the file.\n" % summary["version"])
    return 0


# -- import-settings: a settings file back into config.toml -------------------
# The other half of the export: `sudo kestrel settings import FILE`, and the
# boot partition's kestrel-settings.toml (settings-provision, run once at boot
# before the daemon, capture and the agent). Both act as root, like any `sudo
# kestrel` command; the dashboard's upload (the "web" channel) may set only
# what its own pages can. One validator serves every channel:
#   - only what the channel may set is written; anything else is skipped and
#     reported, never approximated;
#   - nothing gated switches on: capture, the agent and every `network`
#     plugin stay off, the acknowledgment is never written, and what was on
#     is listed for the person to turn back on (`kestrel settings finish`);
#   - the whitelist only grows (a union);
#   - the [web] login and listeners are taken all or nothing, so an import
#     can't lock anyone out;
#   - the whole new config is built on a copy and written at once, or not at
#     all.
# Reports and logs name settings, never their values.
IMPORT_DIR = os.environ.get("PWN_SETTINGS_IMPORT_DIR",
                            "/var/lib/kestrel/settings-import")
BOOT_SETTINGS = os.environ.get("PWN_BOOT_SETTINGS",
                               "/boot/firmware/kestrel-settings.toml")
AGENT_DIR = os.environ.get("PWN_AGENT_DIR", "/var/lib/kestrel/agent")
SYSTEMCTL = os.environ.get("PWN_SYSTEMCTL", "systemctl")
CAPTURE_SERVICE = "kestrel-capture.service"
AGENT_SERVICE = "kestrel-agent.service"
# The first release whose `kestrel settings export` wrote this format.
FIRST_EXPORT_VERSION = "1.0.14-beta.9"
IMPORT_CHANNELS = ("boot", "terminal", "web")
# Keys moved after 1.0.14: (old table, old key) -> (new table, new key). Each
# rename adds a line here and a test.
SETTINGS_RENAMES = {}
# Core settings outside CONFIG_SETTABLE that only a root channel (the boot file
# or the terminal) may import, each checked like CONFIG_SETTABLE's.
TERMINAL_SETTABLE = {
    "capture.angryoxide.extra_args": {"type": "strlist", "maxitems": 32, "maxlen": 256},
    "capture.environment.thresholds": {"type": "intlist", "min": 0, "length": 4,
                                       "ascending": True},
    "agent.use_gps": {"type": "bool"},
    "agent.promotion_margin": {"type": "float", "min": 0},
    "agent.promotion_min_z": {"type": "float", "min": 0, "max": 5},
    "agent.promotion_max_stale_episodes": {"type": "int", "min": 0},
    "agent.explore_rate": {"type": "float", "min": 0, "max": 0.25},
    "agent.explore_windows": {"type": "int", "min": 1, "max": 4},
    "agent.fresh_every": {"type": "int", "min": 0, "max": 50},
    "agent.stuck_contests": {"type": "int", "min": 0, "max": 20},
    "agent.fresh_timesteps": {"type": "int", "min": 0, "max": 30000},
    "agent.action.postures": {"type": "strlist", "maxitems": 4, "choices": [
        "sweep-band", "lock-subset", "pin-channel", "autohunt"]},
    "agent.action.dwell_buckets": {"type": "intlist", "min": 1, "maxitems": 16},
    "agent.action.transmit_modes": {"type": "strlist", "maxitems": 2,
                                    "choices": ["active", "passive"]},
    "daemon.hook_stuck_seconds": {"type": "int", "min": 0},
    "web.webhook_timeout_seconds": {"type": "int", "min": 0},
}
# The dashboard's login and listeners: imported as one group (root channels
# only), so a half-carried login can't lock the operator out.
WEB_GROUP = ("auth", "username", "password", "token", "bind", "port", "tls",
             "tls_port")
WEB_AUTH_MODES = ("system", "basic", "token", "none")
# An explicit address could put the dashboard on the capture adapter, and
# loopback would take it off the phone, so only the management default comes
# back from a file.
WEB_IMPORT_BINDS = ("management", "mgmt")
# The updates plugin's source decides where root fetches code from, so even the
# boot file leaves a non-default one to a person at the terminal.
UPDATE_SOURCE = ("host", "repo", "token")
SETUP_HINTS = {
    "backup": "set up its SSH key first: sudo kestrel backup setup",
    "remote-train": "set up its SSH key first: sudo kestrel remote-train setup",
}
_SECRET_NAME_RE = re.compile(r"(web\.(password|token)|plugins\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")
_VERSION_PARTS_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?")


class ImportRefused(Exception):
    """The file can't be imported at all; config.toml is left as it was."""


def version_key(version):
    """A sortable key for ``X.Y.Z`` or ``X.Y.Z-beta.N`` (a beta sorts before
    its release), or None for anything else."""
    match = _VERSION_PARTS_RE.fullmatch(version) if isinstance(version, str) else None
    if not match:
        return None
    major, minor, patch, beta = match.groups()
    return (int(major), int(minor), int(patch), 0 if beta else 1, int(beta or 0))


def check_settings_header(data):
    """The settings file's header, checked; raises ImportRefused."""
    header = data.get(SETTINGS_HEADER)
    if not isinstance(header, dict):
        raise ImportRefused("this isn't a settings file: make one with `sudo kestrel "
                            "settings export` on %s or later" % FIRST_EXPORT_VERSION)
    fmt = header.get("format")
    if type(fmt) is not int or fmt != SETTINGS_FORMAT:
        raise ImportRefused("its format isn't one this release reads (%d)"
                            % SETTINGS_FORMAT)
    from_version = header.get("from_version")
    key = version_key(from_version)
    if key is None:
        raise ImportRefused("it doesn't say which release exported it")
    if key < version_key(FIRST_EXPORT_VERSION):
        raise ImportRefused("it's from %s, before settings files existed (%s)"
                            % (from_version, FIRST_EXPORT_VERSION))
    here = device_version()
    here_key = version_key(here)
    if here_key is not None and key > here_key:
        raise ImportRefused("it's from %s, newer than this device (%s): update this "
                            "device first" % (from_version, here))
    left_out = header.get("secrets_left_out", [])
    if not isinstance(left_out, list):
        left_out = []
    return {"from_version": from_version,
            "secrets_left_out": [n for n in left_out if isinstance(n, str)
                                 and _SECRET_NAME_RE.fullmatch(n)]}


def _list_literal(spec, value):
    if not isinstance(value, list):
        raise ValueError("must be a list")
    if "length" in spec and len(value) != spec["length"]:
        raise ValueError("must have %d entries" % spec["length"])
    if len(value) > spec.get("maxitems", 64):
        raise ValueError("has too many entries")
    cs = config_set_module()
    if spec["type"] == "strlist":
        out = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("must be a list of text")
            if len(item) > spec.get("maxlen", MAX_STRING):
                raise ValueError("has an entry that is too long")
            if spec.get("choices") and item not in spec["choices"]:
                raise ValueError("entries must be from: %s" % ", ".join(spec["choices"]))
            try:
                out.append(cs.toml_string(item))
            except cs.ConfigSetError:
                raise ValueError("has an entry with control characters") from None
        return "[" + ", ".join(out) + "]"
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError("must be a list of whole numbers")
        if "min" in spec and item < spec["min"]:
            raise ValueError("entries must be at least %d" % spec["min"])
    if spec.get("ascending") and any(a >= b for a, b in zip(value, value[1:])):
        raise ValueError("entries must go up")
    return "[" + ", ".join(str(item) for item in value) + "]"


def _import_literal(spec, value):
    if spec["type"] in ("strlist", "intlist"):
        return _list_literal(spec, value)
    return _config_literal(spec, value)


def _dict_items(opt, value):
    """A dict option (a sub-table such as eink's ``voices``) as (key, literal)
    pairs: bare keys, each value text or a list of text."""
    if not isinstance(value, dict):
        raise ValueError("%s must be a table" % opt)
    if len(value) > 64:
        raise ValueError("%s has too many entries" % opt)
    items = []
    for key, item in value.items():
        if not _BARE_KEY_RE.fullmatch(key):
            raise ValueError("%s has a key that isn't a plain name" % opt)
        try:
            if isinstance(item, str):
                literal = _list_literal({"type": "strlist"}, [item])[1:-1]
            else:
                literal = _list_literal({"type": "strlist", "maxitems": 32}, item)
        except ValueError as exc:
            raise ValueError("%s %s" % (opt, exc)) from None
        items.append((key, literal))
    return items


def _model_slug(algorithm):
    # Mirrors kestrel_pi.agent.model_slug, which root can't import.
    text = (algorithm or "").strip().lower()
    slug = "".join(ch if (ch.isalnum() or ch == "-") else "-" for ch in text)
    return slug.strip("-") or "default"


def has_agent_model(algorithm):
    """True if a trained model is there for ``algorithm`` (its own file, or a
    legacy model.zip). Only looks; the agent reads the model itself."""
    return (os.path.isfile(os.path.join(AGENT_DIR, "model-%s.zip" % _model_slug(algorithm)))
            or os.path.isfile(os.path.join(AGENT_DIR, "model.zip")))


def _display(value):
    try:
        return _toml_render(value)
    except ExportError:
        return "?"


class _Plan:
    def __init__(self, channel, header):
        self.channel = channel
        self.from_version = header["from_version"]
        self.secrets_left_out = header["secrets_left_out"]
        self.apply = []        # {"name", "secret", "show"}
        self.skip = []         # {"name", "reason", "command"}
        self.was_on = []       # {"item", "hint"}
        self.reenter = []      # setting names
        self.confirm = []      # {"kind", "detail"}: questions the terminal asks
        self.writes = []       # (table, key, literal)
        self.whitelist = []    # entries to merge
        self.whitelist_added = 0

    def take(self, table, key, literal, value, secret=False):
        self.writes.append((table, key, literal))
        self.apply.append({"name": "%s.%s" % (table, key), "secret": bool(secret),
                           "show": "" if secret else _display(value)})

    def refuse(self, name, reason, command=""):
        self.skip.append({"name": name, "reason": reason, "command": command})

    def report(self):
        """The plan by name only: no value ever goes in the report."""
        return {"channel": self.channel, "from_version": self.from_version,
                "applied": [a["name"] + ("(secret)" if a["secret"] else "")
                            for a in self.apply],
                "whitelist_added": self.whitelist_added,
                "skipped": self.skip, "was_on": self.was_on,
                "reenter": self.reenter}


def _plan_whitelist(plan, value, current):
    if not isinstance(value, list):
        plan.refuse("capture.whitelist", "must be a list of names and MACs")
        return
    mac = re.compile(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")

    def norm(entry):
        entry = entry.strip()
        return entry.upper() if mac.fullmatch(entry) else entry

    have = {norm(e) for e in ((current.get("capture") or {}).get("whitelist") or [])
            if isinstance(e, str)}
    bad = 0
    for entry in value:
        if not isinstance(entry, str):
            bad += 1
            continue
        entry = norm(entry)
        if (not entry or len(entry) > WHITELIST_MAX
                or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in entry)):
            bad += 1
            continue
        if entry not in have:
            have.add(entry)
            plan.whitelist.append(entry)
    plan.whitelist_added = len(plan.whitelist)
    if bad:
        plan.refuse("capture.whitelist", "%d entr%s left out: not a network name or MAC"
                    % (bad, "y" if bad == 1 else "ies"))


def _plan_web_group(plan, group, current_web, confirm):
    """Check the [web] login and listeners as one group; on any problem the
    whole group is skipped and the image's own login stands."""
    command = "sudo kestrel settings import FILE"
    if plan.channel == "web":
        for key in group:
            plan.refuse("web." + key, "set from the terminal only", command)
        return
    group = dict(group)
    tls = group.get("tls")
    if tls is not None:
        if isinstance(tls, bool):
            tls = "on" if tls else "off"
        if tls not in ("on", "off"):
            plan.refuse("web.tls", "must be on or off")
            del group["tls"]
        elif tls == "off" and not (plan.channel == "terminal" and confirm.get("tls_off")):
            if plan.channel == "terminal":
                plan.confirm.append({"kind": "tls_off", "detail": ""})
            plan.refuse("web.tls", "HTTPS stays on: turning it off is carried only "
                        "from the terminal, after a question", "sudo kestrel web tls off")
            del group["tls"]
        else:
            group["tls"] = tls
    if not group:
        return
    post = dict(current_web)
    post.update(group)
    problem = None
    auth = post.get("auth", "system")
    for key in ("username", "password", "token"):
        if key in group and (not isinstance(group[key], str) or len(group[key]) > MAX_STRING):
            problem = "web.%s must be text" % key
    ports = [post.get("port", 8080), post.get("tls_port", 8443)]
    if problem:
        pass
    elif auth not in WEB_AUTH_MODES:
        problem = "web.auth must be one of: %s" % ", ".join(WEB_AUTH_MODES)
    elif auth == "basic" and not (post.get("username") and post.get("password")):
        problem = "auth = basic needs its username and password in the file"
    elif auth == "token" and not post.get("token"):
        problem = "auth = token needs its token in the file"
    elif auth == "system" and post.get("username") and not auth_account_ok(post["username"]):
        problem = "the system login's account isn't a login account on this image"
    elif post.get("bind", "management") not in WEB_IMPORT_BINDS:
        problem = "web.bind comes back only as management"
    elif any(isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 65535
             for p in ports):
        problem = "the ports must be whole numbers from 1 to 65535"
    elif ports[0] == ports[1]:
        problem = "port and tls_port must differ"
    if problem:
        for key in sorted(group):
            plan.refuse("web." + key, "the dashboard login and ports come back together "
                        "or not at all, and the image's own stand: " + problem,
                        "sudo kestrel web auth ...")
        return
    cs = config_set_module()
    for key in WEB_GROUP:
        if key not in group:
            continue
        value = group[key]
        literal = str(value) if isinstance(value, int) else cs.toml_string(value)
        plan.take("web", key, literal, value, secret=key in ("password", "token"))


def _plan_plugin(plan, name, table, ctx):
    where = "plugins." + name
    if not isinstance(table, dict):
        plan.refuse(where, "isn't a table")
        return
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name not in ctx["plugins"]:
        plan.refuse(where, "no plugin by that name is installed (copy it back, then "
                    "import again from the terminal)", "sudo kestrel settings import FILE")
        return
    decl = ctx["plugins"][name][0]
    if decl is None:
        plan.refuse(where, "its declarations can't be read")
        return
    options = decl["options"]
    network = "network" in decl["capabilities"]
    post = dict(plugin_table(ctx["config"], name))
    enable = None
    for opt, value in table.items():
        dotted = "%s.%s" % (where, opt)
        if opt == "enabled":
            if not isinstance(value, bool):
                plan.refuse(dotted, "must be on or off")
            else:
                enable = value
            continue
        spec = options.get(opt)
        if spec is None or not _BARE_KEY_RE.fullmatch(opt):
            plan.refuse(dotted, "not an option of this plugin")
            continue
        spec = spec or {}
        set_cmd = "sudo kestrel plugins enable %s --set %s=..." % (name, opt)
        if spec.get("root_only") and plan.channel == "web":
            plan.refuse(dotted, "set from the terminal only", set_cmd)
            continue
        if name == "updates" and opt in UPDATE_SOURCE and value != spec.get("default", ""):
            if plan.channel == "boot":
                plan.refuse(dotted, "where updates come from is set from the terminal "
                            "only", set_cmd)
                continue
            if not ctx["confirm"].get("update_source"):
                if not any(c["kind"] == "update_source" for c in plan.confirm):
                    source = {k: table.get(k) for k in ("host", "repo") if k in table}
                    plan.confirm.append({"kind": "update_source", "detail": ", ".join(
                        "%s = %s" % (k, _display(v)) for k, v in source.items())})
                plan.refuse(dotted, "where updates come from is set only after a question",
                            set_cmd)
                continue
        if spec.get("type") == "dict":
            if plan.channel == "web":
                plan.refuse(dotted, "set from the terminal only", "sudo kestrel settings import FILE")
                continue
            try:
                items = _dict_items(opt, value)
            except ValueError as exc:
                plan.refuse(dotted, str(exc))
                continue
            for key, literal in items:
                plan.take("%s.%s" % (where, opt), key, literal, value[key])
            post[opt] = value
            continue
        try:
            literal = web_literal(opt, spec, value)
        except ValueError as exc:
            plan.refuse(dotted, str(exc))
            continue
        plan.take(where, opt, literal, value, secret=spec.get("secret"))
        post[opt] = value
    missing = [opt for opt, spec in options.items()
               if (spec or {}).get("required") and "default" not in (spec or {})
               and post.get(opt) in (None, "")]
    if enable is True and network:
        hint = SETUP_HINTS.get(name, "")
        if missing:
            hint = "re-enter %s first (the Plugins page, or sudo kestrel plugins enable %s)" % (
                ", ".join(missing), name)
            plan.reenter += ["%s.%s" % (where, m) for m in missing]
        plan.was_on.append({"item": "plugin:" + name, "hint": hint})
    elif enable is True and missing:
        plan.refuse(where + ".enabled", "set %s first" % ", ".join(missing),
                    "sudo kestrel plugins enable %s" % name)
        plan.reenter += ["%s.%s" % (where, m) for m in missing]
    elif enable is not None:
        plan.take(where, "enabled", "true" if enable else "false", enable)


def _plan_core(plan, table, key, value, ctx, web_group):
    dotted = "%s.%s" % (table, key)
    if dotted == "capture.whitelist":
        _plan_whitelist(plan, value, ctx["config"])
    elif dotted in ("capture.enabled", "agent.enabled"):
        if value is True:
            plan.was_on.append({"item": table, "hint": ""})
        elif value is not False:
            plan.refuse(dotted, "must be on or off")
    elif dotted in ("daemon.enabled", "web.enabled"):
        if value is not True:
            plan.refuse(dotted, "an import never turns the %s off; do that by hand "
                        "if you mean it" % ("dashboard" if table == "web" else "plugin host"))
    elif dotted == "agent.model":
        plan.refuse(dotted, "the model's path is the agent's own; bring models back "
                    "with backup restore or an import", "sudo kestrel backup restore")
    elif dotted in ("agent.algorithm", "agent.policy"):
        if plan.channel == "web":
            plan.refuse(dotted, "set on the Agent page")
        elif key == "algorithm":
            if value not in AGENT_ALGORITHMS:
                plan.refuse(dotted, "must be one of: %s" % ", ".join(AGENT_ALGORITHMS))
            else:
                plan.take(table, key, config_set_module().toml_string(value), value)
        elif value not in AGENT_POLICIES:
            plan.refuse(dotted, "must be one of: %s" % ", ".join(AGENT_POLICIES))
        elif value == "learned" and not has_agent_model(ctx["algorithm"]):
            plan.was_on.append({"item": "learned-policy", "hint": (
                "bring a model back first: sudo kestrel backup restore, or "
                "sudo kestrel agent import FILE --algorithm %s" % ctx["algorithm"])})
        else:
            plan.take(table, key, config_set_module().toml_string(value), value)
    elif table == "web" and key in WEB_GROUP:
        web_group[key] = value
    elif dotted in CONFIG_SETTABLE:
        try:
            plan.take(table, key, _config_literal(CONFIG_SETTABLE[dotted], value), value)
        except ValueError as exc:
            plan.refuse(dotted, str(exc))
    elif dotted in TERMINAL_SETTABLE:
        if plan.channel == "web":
            plan.refuse(dotted, "set from the terminal only", "sudo kestrel settings import FILE")
            return
        try:
            plan.take(table, key, _import_literal(TERMINAL_SETTABLE[dotted], value), value)
        except ValueError as exc:
            plan.refuse(dotted, str(exc))
    else:
        plan.refuse(dotted, "not a setting this release knows")


def _leaves(node, prefix):
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _leaves(value, prefix + [key])
        else:
            yield ".".join(prefix), key, value


def plan_import(data, channel, confirm=None, config=None, plugins=None):
    """The import plan for parsed settings ``data`` on ``channel``. Raises
    ImportRefused for a file that can't be imported at all."""
    if channel not in IMPORT_CHANNELS:
        raise ValueError("unknown channel %r" % channel)
    if tomllib is None:
        raise ImportRefused("this needs Python 3.11 or later (tomllib)")
    if not isinstance(data, dict):
        raise ImportRefused("this isn't a settings file")
    header = check_settings_header(data)
    if config is None:
        try:
            config = _read_toml(CONFIG, "the config")
        except ExportError as exc:
            raise ImportRefused(str(exc)) from None
    ctx = {"config": config, "confirm": confirm or {},
           "plugins": static_plugins() if plugins is None else plugins}
    plan = _Plan(channel, header)
    body = {k: v for k, v in data.items() if k != SETTINGS_HEADER}
    agent_file = body.get("agent") if isinstance(body.get("agent"), dict) else {}
    ctx["algorithm"] = agent_file.get("algorithm") if agent_file.get(
        "algorithm") in AGENT_ALGORITHMS else (config.get("agent") or {}).get(
        "algorithm", "RecurrentPPO")
    web_group = {}
    # The whitelist first, as the design's order has it; it only ever grows.
    capture = body.get("capture")
    if isinstance(capture, dict) and "whitelist" in capture:
        _plan_whitelist(plan, capture["whitelist"], config)
    for name, value in body.items():
        if name == "plugins":
            if not isinstance(value, dict):
                plan.refuse("plugins", "isn't a table")
                continue
            for plugin, table in value.items():
                _plan_plugin(plan, plugin, table, ctx)
            continue
        if not isinstance(value, dict):
            plan.refuse(name, "a top-level key isn't a setting")
            continue
        for table, key, leaf in _leaves(value, [name]):
            table, key = SETTINGS_RENAMES.get((table, key), (table, key))
            if (table, key) == ("capture", "whitelist"):
                continue
            _plan_core(plan, table, key, leaf, ctx, web_group)
    if web_group:
        _plan_web_group(plan, web_group, config.get("web") or {}, ctx["confirm"])
    # Secrets the file left out that are still unset here, to re-enter.
    post = {}
    for table, key, _literal in plan.writes:
        post["%s.%s" % (table, key)] = True
    for name in header["secrets_left_out"]:
        if name in plan.reenter or post.get(name):
            continue
        if name.startswith("web."):
            continue  # the login group says what it needs
        _p, plugin, opt = name.split(".", 2)
        if plugin in ctx["plugins"] and not plugin_table(config, plugin).get(opt):
            plan.reenter.append(name)
    order = {"capture": 0, "agent": 2, "learned-policy": 3}
    plan.was_on.sort(key=lambda w: order.get(w["item"], 1))
    return plan


def write_plan(plan):
    """Write the plan into config.toml in one atomic replace, under the config
    lock; any failure leaves the file as it was. Returns the tables changed."""
    cs = config_set_module()
    changed = set()
    with cs.config_lock(CONFIG):
        with open(CONFIG, "r", encoding="utf-8") as handle:
            text = handle.read()
        if plan.whitelist:
            current = tomllib.loads(text)
            have = [e for e in ((current.get("capture") or {}).get("whitelist") or [])
                    if isinstance(e, str)]
            merged = have + [e for e in plan.whitelist if e not in have]
            if len(merged) > len(have):
                text = cs.edit_text(text, "capture", "whitelist",
                                    "[" + ", ".join(cs.toml_string(e) for e in merged) + "]")
                changed.add("capture")
        for table, key, literal in plan.writes:
            text = cs.edit_text(text, table, key, literal)
            changed.add(table)
        if changed:
            tomllib.loads(text)
            cs.write_atomic(CONFIG, text)
    return changed


def _ensure_root_dir(path, mode):
    """A root-owned folder (created if missing) that is not a link."""
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        raise ImportRefused("%s isn't a folder this helper owns" % path)
    os.chmod(path, mode)


def _staged_path():
    return os.path.join(IMPORT_DIR, "staged", "kestrel-settings.toml")


def _read_capped(fd):
    """Up to MAX_REQUEST + 1 bytes from ``fd`` (one more than allowed, so an
    oversized file shows)."""
    raw = b""
    while len(raw) <= MAX_REQUEST:
        chunk = os.read(fd, MAX_REQUEST + 1 - len(raw))
        if not chunk:
            break
        raw += chunk
    return raw


def read_settings_file(path):
    """The parsed settings file at ``path``: a regular file, not a link, at
    most MAX_REQUEST bytes. Raises ImportRefused."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise ImportRefused("can't open %s: %s" % (path, exc.strerror or exc)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ImportRefused("%s isn't a regular file" % path)
        raw = _read_capped(fd)
    finally:
        os.close(fd)
    if len(raw) > MAX_REQUEST:
        raise ImportRefused("it's larger than %d KB" % (MAX_REQUEST // 1024))
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise ImportRefused("it isn't UTF-8 text") from None
    except tomllib.TOMLDecodeError as exc:
        raise ImportRefused("it isn't valid TOML: %s" % exc) from None


def stage_boot_file(source=None):
    """Move the boot partition's settings file into the root-only staging
    folder, so the secrets it may hold leave the card's FAT partition before
    anything else happens. Returns the staged path, or None when there's no
    file. A file too large to be a settings file is removed and refused."""
    source = source or BOOT_SETTINGS
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ImportRefused("can't open %s: %s" % (source, exc.strerror or exc)) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ImportRefused("%s isn't a regular file; left where it is" % source)
        raw = _read_capped(fd)
    finally:
        os.close(fd)
    if len(raw) > MAX_REQUEST:
        os.unlink(source)
        raise ImportRefused("it was larger than %d KB, so it was removed"
                            % (MAX_REQUEST // 1024))
    _ensure_root_dir(IMPORT_DIR, 0o755)
    _ensure_root_dir(os.path.dirname(_staged_path()), 0o700)
    staged = _staged_path()
    tmp = staged + ".tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(out, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, staged)
    os.unlink(source)
    return staged


def write_import_report(report):
    """The latest import's report, by name only: root-owned, readable by the
    daemon for its "Turn these back on" card."""
    import secrets as _secrets
    _ensure_root_dir(IMPORT_DIR, 0o755)
    report = dict(report)
    report["id"] = _secrets.token_hex(8)
    report["time"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path = os.path.join(IMPORT_DIR, "report.json")
    tmp = path + ".tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
        handle.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return report


def read_import_report():
    try:
        with open(os.path.join(IMPORT_DIR, "report.json"), encoding="utf-8") as handle:
            report = json.load(handle)
    except (OSError, ValueError):
        return None
    return report if isinstance(report, dict) else None


def _audit(plan, outcome):
    """One journal line per import: the channel, counts and names, never a value."""
    line = ("settings import (%s): %s; set %d: %s; skipped %d: %s; to turn back on: %s"
            % (plan.channel, outcome, len(plan.apply),
               ", ".join(a["name"] + ("(secret)" if a["secret"] else "") for a in plan.apply) or "-",
               len(plan.skip), ", ".join(s["name"] for s in plan.skip) or "-",
               ", ".join(w["item"] for w in plan.was_on) or "-"))
    if plan.whitelist_added:
        line += "; whitelist +%d" % plan.whitelist_added
    _journal(line)


def _journal(line):
    if os.environ.get("PWN_SETTINGS_LOG_STDERR"):
        sys.stderr.write("plugins-ctl: %s\n" % line)
        return
    try:
        subprocess.run(["logger", "-t", "kestrel-settings", "--", line], check=False,
                       timeout=10, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        sys.stderr.write("plugins-ctl: %s\n" % line)


def restart_after_import(changed, daemon=True):
    """After an import on a running device: restart what reads what changed,
    and only if it's running (try-restart). The dashboard's import passes
    daemon=False and restarts the daemon on a timer instead, after its reply."""
    units = []
    if changed and daemon:
        units.append(DAEMON_SERVICE)
    if any(t == "capture" or t.startswith("capture.") for t in changed):
        units.append(CAPTURE_SERVICE)
    if any(t == "agent" or t.startswith("agent.") for t in changed):
        units.append(AGENT_SERVICE)
    for unit in units:
        try:
            subprocess.run([SYSTEMCTL, "try-restart", "--no-block", unit], check=False,
                           timeout=30, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass
    return units


def format_plan(plan, out):
    w = out.write
    if plan.apply or plan.whitelist_added:
        w("Will set:\n")
        if plan.whitelist_added:
            w("  capture whitelist: add %d entr%s\n" % (
                plan.whitelist_added, "y" if plan.whitelist_added == 1 else "ies"))
        for item in plan.apply:
            w("  %s = %s\n" % (item["name"], "(secret, not shown)" if item["secret"]
                               else item["show"]))
    else:
        w("Nothing to set.\n")
    if plan.skip:
        w("Left out:\n")
        for item in plan.skip:
            w("  %s: %s%s\n" % (item["name"], item["reason"],
                                " (%s)" % item["command"] if item["command"] else ""))
    if plan.was_on:
        w("These were on; turn them back on afterwards with 'sudo kestrel settings finish':\n")
        for item in plan.was_on:
            w("  %s%s\n" % (_was_on_label(item["item"]),
                            " - " + item["hint"] if item["hint"] else ""))
    if plan.reenter:
        w("Re-enter (the file doesn't hold them): %s\n" % ", ".join(plan.reenter))


def _was_on_label(item):
    if item.startswith("plugin:"):
        return "the %s plugin" % item[len("plugin:"):]
    return {"capture": "capture", "agent": "the learning agent",
            "learned-policy": "the learned policy"}.get(item, item)


def _ask(question):
    """A yes/no question on the terminal; anything but yes is no."""
    try:
        with open("/dev/tty", "r+", encoding="utf-8") as tty:
            tty.write(question + " [y/N] ")
            tty.flush()
            answer = tty.readline().strip().lower()
    except OSError:
        return False
    return answer in ("y", "yes")


def _finish_import(plan, staged=None, restart=False):
    """Write the plan and the report; returns an exit code."""
    try:
        changed = write_plan(plan)
    except (OSError, ValueError) as exc:  # ConfigSetError is a ValueError
        _audit(plan, "not written (%s)" % exc)
        raise ImportRefused("couldn't write the config, so nothing changed: %s" % exc) from None
    report = plan.report()
    report["outcome"] = "applied"
    write_import_report(report)
    _audit(plan, "applied")
    if staged:
        try:
            os.unlink(staged)
        except FileNotFoundError:
            pass
    if restart:
        units = restart_after_import(changed)
        if units:
            sys.stderr.write("Restarted what was running of: %s\n" % ", ".join(units))
    return 0


def _refused_report(channel, reason, staged):
    report = {"channel": channel, "outcome": "refused", "reason": reason,
              "staged": bool(staged), "applied": [], "skipped": [], "was_on": [],
              "reenter": [], "whitelist_added": 0, "from_version": ""}
    write_import_report(report)
    _journal("settings import (%s): refused: %s%s" % (
        channel, reason, "; kept for 'sudo kestrel settings import --retry' or "
        "'--discard'" if staged else ""))


def cmd_import_boot(source=None):
    """settings-provision: the boot partition's file, once, before the
    services start. Restarts nothing; never fails the unit for a bad file."""
    try:
        staged = stage_boot_file(source)
    except ImportRefused as exc:
        _refused_report("boot", str(exc), False)
        return 0
    if staged is None:
        return 0
    try:
        plan = plan_import(read_settings_file(staged), "boot")
        return _finish_import(plan, staged=staged)
    except ImportRefused as exc:
        _refused_report("boot", str(exc), True)
        return 0


def cmd_import_terminal(path, dry_run=False, yes=False, retry=False):
    staged = _staged_path() if retry else None
    if retry and not os.path.lexists(staged):
        sys.stderr.write("There's no kept settings file to retry.\n")
        return 1
    try:
        data = read_settings_file(staged or path)
        confirm = {}
        plan = plan_import(data, "terminal", confirm)
        format_plan(plan, sys.stdout)
        if dry_run:
            return 0
        interactive = os.isatty(0)
        for question in plan.confirm:
            if not interactive:
                continue
            if question["kind"] == "update_source":
                confirm["update_source"] = _ask(
                    "The file changes where updates come from (%s). Root will fetch "
                    "code from there. Set it?" % (question["detail"] or "the token"))
            elif question["kind"] == "tls_off":
                confirm["tls_off"] = _ask(
                    "The file turns HTTPS off: the dashboard's sign-in would go over "
                    "plain HTTP. Turn it off?")
        if any(confirm.values()):
            plan = plan_import(data, "terminal", confirm)
            sys.stdout.write("\nWith your answers:\n")
            format_plan(plan, sys.stdout)
        if not plan.apply and not plan.whitelist_added:
            report = plan.report()
            report["outcome"] = "applied"
            write_import_report(report)
            _audit(plan, "nothing to set")
            if staged:
                os.unlink(staged)
            return 0
        if not yes:
            if not interactive:
                sys.stderr.write("Not applied: add --yes, or run it in a terminal.\n")
                return 1
            if not _ask("Apply these settings?"):
                sys.stderr.write("Aborted; nothing changed.\n")
                return 1
        return _finish_import(plan, staged=staged, restart=True)
    except ImportRefused as exc:
        sys.stderr.write("Not imported: %s. Nothing changed.\n" % exc)
        return 1


def cmd_import_discard():
    staged = _staged_path()
    if not os.path.lexists(staged):
        sys.stderr.write("There's no kept settings file.\n")
        return 0
    os.unlink(staged)
    report = read_import_report()
    if report and report.get("staged"):
        report["staged"] = False
        report["outcome"] = "discarded"
        write_import_report(report)
    _journal("settings import: the kept settings file was discarded")
    sys.stderr.write("Deleted the kept settings file.\n")
    return 0


def pending_items(report=None, config=None):
    """The report's "turn these back on" items that are still off now."""
    report = report if report is not None else read_import_report()
    if not report:
        return []
    if config is None:
        config = load_config()
    pending = []
    for entry in report.get("was_on") or []:
        item = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(item, str):
            continue
        if item in ("capture", "agent"):
            on = (config.get(item) or {}).get("enabled") is True
        elif item == "learned-policy":
            on = (config.get("agent") or {}).get("policy") == "learned"
        elif item.startswith("plugin:"):
            on = plugin_table(config, item[len("plugin:"):]).get("enabled") is True
        else:
            continue
        if not on:
            pending.append(entry)
    return pending


def cmd_import_status():
    report = read_import_report()
    w = sys.stdout.write
    if not report:
        w("No settings import has run on this device.\n")
        return 0
    w("Last settings import: %s, from the %s, %s.\n" % (
        report.get("time", "?"), {"boot": "boot partition", "terminal": "terminal",
                                  "web": "dashboard"}.get(report.get("channel"), "?"),
        report.get("outcome", "?")))
    if report.get("outcome") == "refused":
        w("Why: %s\n" % report.get("reason", "?"))
        if report.get("staged") and os.path.lexists(_staged_path()):
            w("The file is kept: fix it and run 'sudo kestrel settings import --retry', "
              "or 'sudo kestrel settings import --discard'.\n")
        return 0
    if report.get("from_version"):
        w("Exported by: %s\n" % report["from_version"])
    w("Set: %d setting(s)%s.\n" % (len(report.get("applied") or []), (
        ", whitelist +%d" % report["whitelist_added"]) if report.get("whitelist_added") else ""))
    for item in report.get("skipped") or []:
        if isinstance(item, dict):
            w("  left out %s: %s\n" % (item.get("name"), item.get("reason")))
    if report.get("reenter"):
        w("Re-enter: %s\n" % ", ".join(report["reenter"]))
    pending = pending_items(report)
    if pending:
        w("Still off (sudo kestrel settings finish):\n")
        for item in pending:
            w("  %s%s\n" % (_was_on_label(item["item"]),
                            " - " + item["hint"] if item.get("hint") else ""))
    return 0


def cmd_import_pending():
    """The still-off items, one per line, for `kestrel settings finish`."""
    for item in pending_items():
        print(item["item"])
    return 0


def _plan_reply(plan):
    """A plan for the dashboard: names, non-secret values and reasons. A secret
    is only ever "set", never its value."""
    return {"from_version": plan.from_version,
            "apply": [{"name": a["name"], "secret": a["secret"],
                       "show": "" if a["secret"] else a["show"]} for a in plan.apply],
            "whitelist_added": plan.whitelist_added,
            "skip": list(plan.skip), "was_on": list(plan.was_on),
            "reenter": list(plan.reenter)}


def apply_settings_import(change, config):
    """A settings file uploaded on the dashboard:

      {"target": "settings-import", "data": {...}, "dry_run": bool}

    ``data`` is the file as the daemon parsed it; nothing the daemon checked is
    trusted. The plan is made from scratch here on the "web" channel, which can
    set only what the dashboard's own pages can: never a root_only option, a
    terminal-only key, the [web] login or an enable behind the authorized-use
    acknowledgment (those are listed to turn back on). A dry run returns the
    plan; otherwise it is written in one atomic replace, reported, and the
    services that read what changed are restarted after the reply."""
    data = change.get("data")
    dry_run = change.get("dry_run")
    if not isinstance(data, dict) or not isinstance(dry_run, bool):
        return {"ok": False, "error": "bad request"}
    try:
        plan = plan_import(data, "web", config=config)
    except ImportRefused as exc:
        return {"ok": False, "error": "Not imported: %s. Nothing changed." % exc}
    reply = {"ok": True, "plan": _plan_reply(plan), "changed": [], "restart": False}
    if dry_run:
        return reply
    if not plan.apply and not plan.whitelist_added:
        changed = set()
        outcome = "nothing to set"
    else:
        try:
            changed = write_plan(plan)
        except (OSError, ValueError) as exc:  # ConfigSetError is a ValueError
            _audit(plan, "not written (%s)" % exc)
            return {"ok": False, "error": "couldn't write the config, so nothing "
                    "changed: %s" % exc}
        outcome = "applied"
    report = plan.report()
    report["outcome"] = "applied"
    report = write_import_report(report)
    _audit(plan, outcome)
    reply["changed"] = sorted(changed)
    reply["report_id"] = report["id"]
    # Restarted after the reply (cmd_apply), so the page gets its answer first.
    reply["settings_changed"] = sorted(changed)
    return reply


# The card's items, in the order they're turned on: capture first (the agent
# needs it, and its acknowledgment covers the plugins), then the plugins, then
# the agent and its policy.
_FINISH_ORDER = {"capture": 0, "agent": 2, "learned-policy": 3}


def apply_settings_finish(change, config):
    """The dashboard's "Turn these back on" card:

      {"target": "settings-finish", "items": ["capture", "plugin:wpa-sec", ...],
       "ack": bool}

    Only an item root's own import report lists as on before, and that is still
    off now, is acted on; anything else in ``items`` is ignored. Each goes
    through the same check as its own page (capture, the plugin's enable, the
    agent), so the acknowledgment is recorded only when ``ack`` is true, as the
    capture switch does. One reply covers them all, with one daemon restart if
    a plugin came on, so a restart can't cut the list short."""
    items = change.get("items")
    ack = change.get("ack")
    if (not isinstance(items, list) or not all(isinstance(i, str) for i in items)
            or (ack is not None and not isinstance(ack, bool))):
        return {"ok": False, "error": "bad request"}
    pending = {p["item"]: p for p in pending_items(config=config)}
    wanted = sorted((i for i in set(items) if i in pending),
                    key=lambda i: (_FINISH_ORDER.get(i, 1), i))
    ack_part = {"ack": True} if ack is True else {}
    results, restart = [], False
    for item in wanted:
        if item == "capture":
            reply = apply_capture(dict({"target": "capture", "enabled": True}, **ack_part))
        elif item.startswith("plugin:"):
            reply = apply_change(dict({"plugin": item[len("plugin:"):],
                                       "enabled": True}, **ack_part))
        elif item == "agent":
            reply = apply_agent({"target": "agent", "enabled": True})
        else:  # learned-policy
            algorithm = (load_config().get("agent") or {}).get("algorithm", "RecurrentPPO")
            if not has_agent_model(algorithm):
                reply = {"ok": False, "error": pending[item].get("hint")
                         or "there's no trained model for the agent yet"}
            else:
                reply = apply_agent({"target": "agent", "policy": "learned"})
        restart = restart or bool(reply.get("ok") and reply.get("restart"))
        results.append({"item": item, "ok": bool(reply.get("ok")),
                        "need_ack": bool(reply.get("need_ack")),
                        "error": "" if reply.get("ok") else str(reply.get("error") or "not applied")})
    sys.stderr.write("plugins-ctl apply: settings-finish via web: %s\n" % (
        ", ".join("%s %s" % (r["item"], "on" if r["ok"] else "not on")
                  for r in results) or "nothing to do"))
    return {"ok": True, "results": results, "restart": restart}


def cmd_import_settings(args):
    if args[:1] == ["--boot"]:
        return cmd_import_boot(args[1] if len(args) > 1 else None)
    if args == ["--status"]:
        return cmd_import_status()
    if args == ["--pending"]:
        return cmd_import_pending()
    if args == ["--discard"]:
        return cmd_import_discard()
    dry_run = yes = retry = False
    path = None
    for arg in args:
        if arg == "--dry-run":
            dry_run = True
        elif arg in ("--yes", "-y"):
            yes = True
        elif arg == "--retry":
            retry = True
        elif arg.startswith("-") or path is not None:
            sys.stderr.write("plugins-ctl: unknown option for import-settings: %s\n" % arg)
            return 2
        else:
            path = arg
    if retry == (path is not None):
        sys.stderr.write("plugins-ctl: give a settings file, or --retry\n")
        return 2
    return cmd_import_terminal(path, dry_run=dry_run, yes=yes, retry=retry)


def main(argv):
    if len(argv) < 2:
        sys.stderr.write(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "list":
        return cmd_list()
    if cmd == "info" and len(argv) == 3:
        return cmd_info(argv[2])
    if cmd == "exists" and len(argv) == 3:
        return cmd_exists(argv[2])
    if cmd == "caps" and len(argv) == 3:
        return cmd_caps(argv[2])
    if cmd == "missing" and len(argv) == 3:
        return cmd_missing(argv[2])
    if cmd == "schema" and len(argv) == 3:
        return cmd_schema(argv[2])
    if cmd == "set" and len(argv) == 5:
        return cmd_set(argv[2], argv[3], argv[4])
    if cmd == "set-stdin" and len(argv) == 4:
        return cmd_set_stdin(argv[2], argv[3])
    if cmd == "apply" and len(argv) == 2:
        return cmd_apply()
    if cmd == "checkauth" and len(argv) == 2:
        return cmd_checkauth()
    if cmd == "export-settings":
        return cmd_export_settings(argv[2:])
    if cmd == "import-settings":
        return cmd_import_settings(argv[2:])
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
