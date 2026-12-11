#!/usr/bin/env bash
#
# beta-check-device.sh - the device side of pull-beta-check.sh. Don't run it by
# hand: pull-beta-check.sh copies it to a private temp folder on the device and
# runs it once with sudo as
#   sudo bash check.sh <output-dir> [expected-version]
# It only reads (see pull-beta-check.sh for the full list of limits) and writes
# one redacted report.txt into <output-dir> as the SSH login user.
#
# The CHECK ids match the numbered items of the beta's checklist issue. The
# generic parts (device info, the throwaway-config harness, the dashboard
# readout, redaction) stay; the per-release checks below are this beta's.

set -u

if [ "$(id -u)" -ne 0 ]; then
  echo "kbc: needs root (run through sudo)" >&2
  exit 1
fi
OUT_DIR=${1:?output dir}
EXPECT_VERSION=${2:-}

# Low priority, so the daemon and the management link always win.
if [ -z "${KBC_NICED:-}" ]; then
  export KBC_NICED=1
  exec nice -n 15 ionice -c 3 bash "$0" "$@"
fi

PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
CONFIG=/etc/kestrel/config.toml
LIBDIR=/usr/local/lib/kestrel
CLI=/usr/local/bin/kestrel
CTL=$LIBDIR/plugins-ctl
STATE=/var/lib/kestrel
STORE=$STATE/capture
RUNDIR=$STATE/capture-run
LEGACY_RUN=$STORE/.run
AGENT_DIR=$STATE/agent
# The device account is whoever the daemon runs as; nothing here assumes its name.
DEV_USER=$(systemctl show -p User --value kestrel-daemon.service 2>/dev/null)
[ -n "$DEV_USER" ] || DEV_USER=$(stat -c %U "$STATE/capture" 2>/dev/null)
DEV_HOME=$(getent passwd "$DEV_USER" | cut -d: -f6)
LOGIN_USER=${SUDO_USER:-root}
VENV_PY=$DEV_HOME/.venv/bin/python
SCRIPTS_DIR=/usr/local/share/kestrel/scripts
# Shared paths: not every beta's checks use all of them.
: "$CLI" "$CTL" "$AGENT_DIR" "$VENV_PY" "$SCRIPTS_DIR" "$LEGACY_RUN" "$RUNDIR"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
work=$(mktemp -d /tmp/kbc.XXXXXX)          # root-only (0700)
trap 'rm -rf "$work"' EXIT
raw=$work/report.raw

as_dev() { setpriv --reuid="$DEV_USER" --regid="$DEV_USER" --init-groups --reset-env -- "$@"; }
cfg() { timeout 10 "$LIBDIR/config-get" "$1" "${2:-}" 2>/dev/null; }
sec() { printf '\n===== %s =====\n' "$1"; }
# check ID RESULT "what" "detail"   RESULT: PASS FAIL INFO MANUAL SKIP
# Journal excerpts: quoted text blanked (it can hold names), lines cut short.
jscrub() { sed -E "s/'[^']*'/'<q>'/g; s/\"[^\"]*\"/\"<q>\"/g" | cut -c1-300 | sed 's/^/  /'; }
check() { printf 'CHECK %-5s %-6s %s :: %s\n' "$1" "$2" "$3" "${4:-}"; }
svc_active() { systemctl is-active "$1" 2>/dev/null || true; }

# Optional dashboard login, asked up front so the rest runs unattended.
# KESTREL_WEB_PASSWORD, when set (e.g. forwarded by pull-beta-check.sh over
# SSH's env channel, never on a command line), is used as-is and the prompt is
# skipped, so the fetch can run unattended. Capture it into web_pw and drop it
# from the environment so the many child processes below don't inherit it.
web_auth=$(cfg web.auth system)
web_pw="${KESTREL_WEB_PASSWORD:-}"
unset KESTREL_WEB_PASSWORD 2>/dev/null || true
if [ -z "$web_pw" ] && [ "$web_auth" = "system" ] && [ -t 0 ]; then
  echo "Optional: the dashboard's /status.json adds plugin health, agent and"
  echo "environment state to the report. Type the device login password"
  echo "(or set KESTREL_WEB_PASSWORD to skip this prompt)."
  printf 'Type it to include it (input hidden), or press Enter to skip: '
  IFS= read -rs web_pw || web_pw=""
  echo
fi

echo "Collecting... (a minute or two; nothing is changed)"

{
sec "device"
echo "collected:  $stamp"
echo "version:    $(cat /etc/kestrel/version 2>/dev/null || echo '?')"
echo "model:      $(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo '?')"
echo "kernel:     $(uname -r)"
echo "memory:     $(awk '/MemTotal|MemAvailable/ {printf "%s %d MB  ", $1, $2/1024}' /proc/meminfo)"
echo "uptime:     $(uptime -p 2>/dev/null)"
echo "python3:    $(/usr/bin/python3 -V 2>&1)"
echo "web auth:   $web_auth"

# ================================================================ 1.0.15-beta.2 checks
# 1.0.15-beta.2 is a reflash, built against 1.0.15-beta.1, so section 1 checks a
# fresh flash rather than an in-place update and ends with 1.6, the dashboard's
# response times, kept in every beta (README, "Checks every beta keeps").
# Section 2 is this beta's change since beta 1 (#220): filelock 4.4.1, face
# packs opened as PNG only (the installed library run in memory on invented
# images), and the guide's sudo version. Sections 3-5 repeat beta 1's: the
# settings import from the boot partition, the terminal and the dashboard, with
# the card that turns things back on (#217); AngryOxide 0.9.5 (#216); and sudo
# asking for the device user's password (#198). Section 3 plans invented
# settings files with the installed import code in the config tests (nothing is
# written, and the real config.toml is checksummed before and after) and reads
# the last import's report by counts and item names only. Sections 6-47 repeat
# 1.0.14's checks as regressions: 6 the settings export (#212, beta 9), 7 beta
# 8's (listeners, location lookups and the working indicator #207-#209), 8 beta
# 7's (rogue M2 and the whitelist #204), 9-13 beta 6's, 14 beta 5's, 15-16 beta
# 4's, 17-18 beta 3's, 19-20 beta 2's, 21-26 beta 1's, 27-40 1.0.13's, and
# 41-46 1.0.12's, 1.0.11's and 1.0.10's. On a fresh flash there is no
# update-run record, so a check that counts "since the update" counts
# everything on the device, all of which this image wrote. Nothing here reads
# capture content: only the installed code, the counts the dashboard already
# shows, and counts over the agent's own logs. The CHECK ids match the
# checklist issue for 1.0.15-beta.2 (#221).
upd=/var/lib/kestrel/update-run/status.json
cap_on=$(svc_active kestrel-capture.service)
echo "capture service: $cap_on"

# The venv is the device user's, so it's found and read as that user.
pkg_dir=$(as_dev "$VENV_PY" -I -c 'import os, kestrel_pi; print(os.path.dirname(kestrel_pi.__file__))' 2>/dev/null)
pkg_has() { [ -n "$pkg_dir" ] && as_dev grep -q -- "$2" "$pkg_dir/$1" 2>/dev/null; }
pkg_note=""; [ -n "$pkg_dir" ] || pkg_note=" (package not found)"

# ---------------------------------------------------------------- 1. flashed with this beta
sec "1. flashed with this beta"
ver=$(cat /etc/kestrel/version 2>/dev/null || echo "")
echo "update-run status (root-owned):"
updinfo=$(/usr/bin/python3 -I - <<'PY' 2>&1
import json, os, time
try:
    st = os.stat("/var/lib/kestrel/update-run/status.json")
    data = json.load(open("/var/lib/kestrel/update-run/status.json"))
    print("mtime:", time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(st.st_mtime)))
    for k, v in sorted(data.items()):
        if isinstance(v, (str, int, float, bool)) or v is None:
            print("%s: %s" % (k, v))
except FileNotFoundError:
    print("(none: never applied an in-place update)")
except Exception as exc:
    print("unreadable:", type(exc).__name__)
PY
)
printf '%s\n' "$updinfo" | sed 's/^/  /'
if [ -z "$EXPECT_VERSION" ]; then
  check 1.1 INFO "version" "/etc/kestrel/version = $ver"
elif [ "$ver" = "$EXPECT_VERSION" ]; then
  check 1.1 PASS "version" "$ver"
else
  check 1.1 FAIL "version" "${ver:-missing}, expected $EXPECT_VERSION"
fi
# 1.2: a reflash, so no in-place update is recorded on this card.
if printf '%s\n' "$updinfo" | grep -q '^(none'; then
  check 1.2 PASS "a fresh flash: no in-place update recorded" ""
else
  check 1.2 INFO "a fresh flash: no in-place update recorded" "an update-run status is present (updated in place since the flash?)"
fi
failed=$(systemctl --failed --no-legend --plain 2>/dev/null | awk '{print $1}' | tr '\n' ' ')
others=$(printf '%s\n' $failed | grep -vx 'NetworkManager-wait-online.service' | tr '\n' ' ')
if [ -z "${others// /}" ]; then
  check 1.3 PASS "no new failed units" "failed: ${failed:-none}"
else
  check 1.3 FAIL "new failed units" "$failed"
fi
tb=$(journalctl -b -q --no-pager -u kestrel-daemon -u kestrel-agent -u kestrel-capture 2>/dev/null | grep -c 'Traceback' || true)
if [ "${tb:-0}" -eq 0 ]; then
  check 1.4 PASS "no tracebacks this boot (daemon, agent, capture)" ""
else
  check 1.4 FAIL "tracebacks this boot" "$tb"
  journalctl -b -q --no-pager -u kestrel-daemon -u kestrel-agent -u kestrel-capture 2>/dev/null \
    | grep -E '(Error|Exception|KeyError)(:|$)' | tail -8 | jscrub
fi
# 1.5: the first boot grew the root filesystem to the card (the stock resize,
# which the build keeps). Sizes only.
root_src=$(findmnt -no SOURCE / 2>/dev/null)
root_disk=$(lsblk -no PKNAME "$root_src" 2>/dev/null | head -n 1)
root_b=$(lsblk -bdno SIZE "$root_src" 2>/dev/null)
disk_b=$(lsblk -bdno SIZE "/dev/$root_disk" 2>/dev/null)
if [ -n "$root_b" ] && [ -n "$disk_b" ] && [ "$disk_b" -gt 0 ]; then
  root_pct=$(( root_b * 100 / disk_b ))
  if [ "$root_pct" -ge 90 ]; then
    check 1.5 PASS "the first boot grew the root filesystem to the card" "$root_pct% of the card"
  else
    check 1.5 FAIL "the first boot grew the root filesystem to the card" "$root_pct% of the card"
  fi
else
  check 1.5 INFO "the first boot grew the root filesystem to the card" "sizes not readable"
fi
# 1.6, in every beta: how quickly the dashboard answered this boot. The daemon
# logs an answer that took 2 s or more as "web: slow response: METHOD ROUTE
# took N s"; only the method, the route's pattern (never a URL) and the time
# are kept, counted per route.
if pkg_has web.py 'web: slow response:'; then
  slow=$(journalctl -b -q --no-pager -u kestrel-daemon -o cat 2>/dev/null \
    | sed -nE 's/.*web: slow response: ([A-Z]{3,7}) ([A-Za-z0-9_.<>:\/()-]{1,120}) took ([0-9]{1,6}\.[0-9]) s$/\1 \2 \3/p')
  nslow=$(printf '%s\n' "$slow" | grep -c . || true)
  up_h=$(awk '{printf "%.1f", $1 / 3600}' /proc/uptime 2>/dev/null)
  if [ "${nslow:-0}" -eq 0 ]; then
    check 1.6 PASS "the dashboard answered every request within 2 s" "this boot (up ${up_h} h)"
  else
    check 1.6 INFO "slow dashboard responses" "$nslow over 2 s this boot (up ${up_h} h); per route below"
    printf '%s\n' "$slow" | awk '{k = $1 " " $2; n[k]++; if ($3 + 0 > m[k] + 0) m[k] = $3}
      END {for (k in n) printf "  %-48s %4d  slowest %s s\n", k, n[k], m[k]}' | sort
  fi
else
  check 1.6 SKIP "dashboard response times" "the installed daemon doesn't log slow responses${pkg_note}"
fi

# ---------------------------------------------------------------- 2. since beta 1: filelock, face packs opened as PNG only, the sudo version (#220)
sec "2. since beta 1: filelock, face packs opened as PNG only, the sudo version (#220)"
# 2.1: filelock in the venv and in its constraints file, read as the device
# user (46.18 compares every pin; this names the one that changed).
fl=$(as_dev "$VENV_PY" -I - "$DEV_HOME/.venv/kestrel-constraints.txt" <<'PY' 2>&1 | tail -1
import importlib.metadata as md, sys
try:
    pins = [l.strip() for l in open(sys.argv[1]) if l.strip().lower().startswith("filelock==")]
except FileNotFoundError:
    pins = []
try:
    have = md.version("filelock")
except md.PackageNotFoundError:
    have = "missing"
print("installed=%s pinned=%s" % (have, pins[0].split("==", 1)[1] if pins else "none"))
PY
)
echo "  filelock: $fl"
if [ "$fl" = "installed=4.4.1 pinned=4.4.1" ]; then
  check 2.1 PASS "filelock 4.4.1 is installed and pinned" ""
else
  check 2.1 FAIL "filelock 4.4.1 is installed and pinned" "$(printf '%s' "$fl" | cut -c1-120)"
fi
# 2.2: the installed face library, run as the device user in memory: its file
# reads are served from invented images held in memory (no pack file is read
# or written), and every Image.open call is recorded. A PNG loads, a GIF or
# BMP named like a pack file is refused, and every open asks for PNG only.
fpng=$(as_dev "$VENV_PY" -I - "$LIBDIR/plugins/eink-ws27.py" <<'PY' 2>&1 | tail -1
import io, os, stat, sys
from kestrel_pi import load_library
from PIL import Image
face = load_library(sys.argv[1], "eink_face", api=1)

def blob(fmt):
    b = io.BytesIO()
    Image.new("L", (40, 20), 0).save(b, fmt)
    return b.getvalue()

files = {"a.png": blob("PNG"), "b.png": blob("GIF"), "c.png": blob("BMP")}

class MemOS:
    O_RDONLY, O_NOFOLLOW, O_NONBLOCK = os.O_RDONLY, os.O_NOFOLLOW, os.O_NONBLOCK
    def __init__(self):
        self.fds = {}
    def open(self, path, flags):
        fd = 1000 + len(self.fds)
        self.fds[fd] = [files[path], 0]
        return fd
    def fstat(self, fd):
        return os.stat_result((stat.S_IFREG | 0o644, 0, 0, 1, 0, 0, len(self.fds[fd][0]), 0, 0, 0))
    def read(self, fd, n):
        data, pos = self.fds[fd]
        self.fds[fd][1] = pos + n
        return data[pos:pos + n]
    def close(self, fd):
        self.fds.pop(fd, None)

seen, real_open = [], Image.open
def spy(fp, mode="r", formats=None):
    seen.append(formats)
    return real_open(fp, mode, formats)
face.os, Image.open = MemOS(), spy
got = {k: face.load_pack_png(k, (130, 46)) is not None for k in files}
only_png = len(seen) == 3 and all(list(f or []) == ["PNG"] for f in seen)
ok = got == {"a.png": True, "b.png": False, "c.png": False} and only_png
print("%s png=%s gif=%s bmp=%s formats=%s" % ("ok" if ok else "bad", got["a.png"], got["b.png"],
      got["c.png"], ",".join(sorted({str(f) for f in seen}))))
PY
)
echo "  face packs: $fpng"
case "$fpng" in
  ok\ *) check 2.2 PASS "face packs are opened as PNG only: a PNG loads, a GIF or BMP is refused" "" ;;
  *) check 2.2 FAIL "face packs are opened as PNG only: a PNG loads, a GIF or BMP is refused" "$(printf '%s' "$fpng" | cut -c1-160)" ;;
esac
# 2.3: the installed guide says sudo asks for the password from 1.0.15.
gsv=$(as_dev "$VENV_PY" -I -c 'from kestrel_pi.userguide import GUIDE_MD as g
print("flashed with 1.0.15 or later" in g, "flashed with 1.0.14 or later" in g)' 2>&1 | tail -1)
if [ "$gsv" = "True False" ]; then
  check 2.3 PASS "the guide says sudo asks for the password from 1.0.15" ""
else
  check 2.3 FAIL "the guide says sudo asks for the password from 1.0.15" "$(printf '%s' "$gsv" | cut -c1-120)"
fi
check 2.4 MANUAL "see the checklist" "by hand, optional (a pack of your own still draws; a non-PNG falls back)"

# ---------------------------------------------------------------- 3. bringing your settings back: kestrel settings import (#217)
sec "3. bringing your settings back: kestrel settings import (#217)"
# 3.1: the installed CLI, plugins-ctl and dashboard package, read as text.
if grep -q '^settings_import()' "$CLI" 2>/dev/null && grep -q '^settings_finish()' "$CLI" \
    && grep -q 'status) plugins_ctl import-settings --status ;;' "$CLI" \
    && grep -q '^def plan_import(' "$CTL" 2>/dev/null && grep -q 'if cmd == "import-settings":' "$CTL" \
    && grep -q 'if change.get("target") == "settings-finish":' "$CTL" \
    && pkg_has settingsimport.py 'class PreviewStore'; then
  check 3.1 PASS "the CLI has settings import, status and finish; plugins-ctl and the dashboard have the import" ""
else
  check 3.1 FAIL "the CLI has settings import, status and finish; plugins-ctl and the dashboard have the import" "missing from the installed CLI, plugins-ctl or package${pkg_note}"
fi
# 3.2: the boot-time import: its script root-owned and not writable by others,
# its unit enabled and ordered before the services that read config.toml, and
# not failed this boot (it is skipped, not failed, when there's no file).
SP=$LIBDIR/settings-provision
SPU=kestrel-settings-provision.service
sp_meta=$(stat -c '%U %a' "$SP" 2>/dev/null)
sp_en=$(systemctl is-enabled "$SPU" 2>/dev/null)
sp_before=$(systemctl show -p Before --value "$SPU" 2>/dev/null)
sp_res=$(systemctl show -p Result --value "$SPU" 2>/dev/null)
sp_cond=$(systemctl show -p ConditionResult --value "$SPU" 2>/dev/null)
sp_order=yes
for u in kestrel-daemon.service kestrel-capture.service kestrel-agent.service; do
  case " $sp_before " in *" $u "*) ;; *) sp_order=no ;; esac
done
echo "  $SP: ${sp_meta:-missing}; $SPU: ${sp_en:-?}, ran this boot: ${sp_cond:-?} (no = no file on the card), result ${sp_res:-?}"
if [ ! -L "$SP" ] && [ "$sp_meta" = "root 755" ] && [ "$sp_en" = enabled ] && [ "$sp_order" = yes ] \
    && [ "$sp_res" = success ]; then
  check 3.2 PASS "the boot-time import is installed, enabled, runs before the services and didn't fail" "ran this boot: $sp_cond"
else
  check 3.2 FAIL "the boot-time import is installed, enabled, runs before the services and didn't fail" "script ${sp_meta:-missing}, unit ${sp_en:-?}, ordered before the services: $sp_order, result ${sp_res:-?}"
fi
# 3.3: the boot import trusts the boot partition because only root can write
# it: the device user can't write its folder or config.txt (asked as that user
# with test -w, which writes nothing), and no settings file is left on it.
BOOT=/boot/firmware
b_owner=$(stat -c %U "$BOOT" 2>/dev/null)
b_w=no; as_dev test -w "$BOOT" && b_w=yes
c_w=no; as_dev test -w "$BOOT/config.txt" && c_w=yes
b_left=no; [ -e "$BOOT/kestrel-settings.toml" ] && b_left=yes
echo "  $BOOT: owner ${b_owner:-?}; the device user can write it: $b_w, config.txt: $c_w; a settings file left on it: $b_left"
if [ "$b_owner" = root ] && [ "$b_w" = no ] && [ "$c_w" = no ] && [ "$b_left" = no ]; then
  check 3.3 PASS "only root can write the boot partition, and no settings file is left on it" ""
else
  check 3.3 FAIL "only root can write the boot partition, and no settings file is left on it" "owner ${b_owner:-?}, device user can write: folder $b_w, config.txt $c_w; file left: $b_left"
fi
# 3.4: the import's own folder: root-owned 0755, a kept file's folder root-only,
# and the last report root-owned 0644 with names only. Counts and item names
# (capture, agent, plugin names) only; a refusal's reason is a fixed message.
IMP=$STATE/settings-import
imp_meta=$(stat -c '%U %a' "$IMP" 2>/dev/null)
stg_meta=$(stat -c '%U %a' "$IMP/staged" 2>/dev/null)
rep_meta=$(stat -c '%U %a' "$IMP/report.json" 2>/dev/null)
echo "  $IMP: ${imp_meta:-none}; staged/: ${stg_meta:-none}; report.json: ${rep_meta:-none}"
if [ -z "$imp_meta" ]; then
  check 3.4 SKIP "the import's folder and report are root-owned, with names only" "no import on this device yet"
else
  rep=$(/usr/bin/python3 -I - "$IMP/report.json" "$IMP/staged/kestrel-settings.toml" <<'PY' 2>&1
import json, os, re, sys
path, staged = sys.argv[1], sys.argv[2]
try:
    st = os.lstat(path)
    with open(path, encoding="utf-8") as f:
        r = json.load(f)
except FileNotFoundError:
    print("none"); sys.exit()
except Exception as exc:
    print("bad unreadable", type(exc).__name__); sys.exit()
name = re.compile(r"[A-Za-z0-9_.-]{1,120}(\(secret\))?")
applied = r.get("applied") or []
skipped = r.get("skipped") or []
was_on = r.get("was_on") or []
ok = (all(isinstance(a, str) and name.fullmatch(a) for a in applied)
      and all(isinstance(s, dict) and isinstance(s.get("name"), str) and name.fullmatch(s["name"]) for s in skipped)
      and all(isinstance(w, dict) and isinstance(w.get("item"), str) for w in was_on)
      and not any("ack" in str(w.get("item", "")).lower() for w in was_on)
      and not any(re.search(r"(^|\.)ack", a) for a in applied))
items = ",".join(sorted(str(w.get("item")) for w in was_on if isinstance(w, dict)))
print("%s %s channel; %d set, %d left out, %d to turn back on (%s); refused: %s; a file kept: %s"
      % ("ok" if ok else "bad", r.get("channel", "?"), len(applied), len(skipped), len(was_on),
         items or "none", "yes" if r.get("outcome") == "refused" else "no", "yes" if os.path.lexists(staged) else "no"))
PY
)
  echo "  last report: $rep"
  if [ "$imp_meta" = "root 755" ] && { [ -z "$stg_meta" ] || [ "$stg_meta" = "root 700" ]; } \
      && { [ "$rep" = none ] || { [ "$rep_meta" = "root 644" ] && [ "${rep%% *}" = ok ]; }; }; then
    check 3.4 PASS "the import's folder and report are root-owned, with names only" "${rep#ok }"
  else
    check 3.4 FAIL "the import's folder and report are root-owned, with names only" "folder ${imp_meta}, staged ${stg_meta:-none}, report ${rep_meta:-none}: ${rep%% *}"
  fi
fi
# 3.5-3.9 are in the config tests below; 3.10 comes from the dashboard section.
for id in 3.11 3.12 3.13 3.14 3.15 3.16; do check "$id" MANUAL "see the checklist" "by hand"; done

# ---------------------------------------------------------------- 4. AngryOxide 0.9.5 (#216)
sec "4. AngryOxide 0.9.5 (#216)"
# 4.1: the installed binary's version (--version only: it opens no interface).
ao_line=$(timeout 10 /usr/bin/angryoxide --version 2>/dev/null | head -n 1)
ao_ver=$(printf '%s\n' "$ao_line" | sed -nE 's/^AngryOxide v?([0-9]+\.[0-9]+\.[0-9]+)$/\1/p')
if [ "$ao_ver" = 0.9.5 ]; then
  check 4.1 PASS "AngryOxide is 0.9.5" "$ao_line"
else
  check 4.1 FAIL "AngryOxide is 0.9.5" "${ao_line:-no answer}"
fi
# 4.2: the launcher's own check (its text, run in a subshell as root) says the
# installed AngryOxide checks the whitelist by name.
wn_fn=$(sed -n '/^ao_checks_whitelist_by_name() {/,/^}/p' "$LIBDIR/capture-launch" 2>/dev/null)
wn_min=$(sed -nE 's/^AO_WHITELIST_BY_NAME=([0-9]+\.[0-9]+\.[0-9]+)$/\1/p' "$LIBDIR/capture-launch" 2>/dev/null)
if [ -n "$wn_fn" ] && [ -n "$wn_min" ] \
    && ( eval "$wn_fn"; AO_WHITELIST_BY_NAME=$wn_min; ANGRYOXIDE=/usr/bin/angryoxide; ao_checks_whitelist_by_name ); then
  check 4.2 PASS "the launcher sees an AngryOxide that checks the whitelist by name" "AngryOxide ${ao_ver:-?}, threshold $wn_min"
else
  check 4.2 FAIL "the launcher sees an AngryOxide that checks the whitelist by name" "AngryOxide ${ao_ver:-?}, threshold ${wn_min:-missing}"
fi
# 4.3: with a whitelist, the running AngryOxide no longer has --disable-roguem2
# (unless extra_args asks for it). Only the whitelist's entry count and that
# flag's presence are read.
wl_n=$(grep -c . /var/lib/kestrel/whitelist 2>/dev/null || true)
wl_n=${wl_n:-0}
xa_rm=$(/usr/bin/python3 -I - "$CONFIG" <<'PY' 2>/dev/null
import sys, tomllib
try:
    xa = tomllib.load(open(sys.argv[1], "rb")).get("capture", {}).get("angryoxide", {}).get("extra_args", [])
except Exception:
    xa = []
print("yes" if isinstance(xa, list) and "--disable-roguem2" in xa else "no")
PY
)
ao_pids=$(pgrep -x angryoxide 2>/dev/null | tr '\n' ' ')
echo "  whitelist: $wl_n entries; extra_args has --disable-roguem2: ${xa_rm:-?}; angryoxide: ${ao_pids:-not running}"
if [ -z "$ao_pids" ]; then
  check 4.3 SKIP "with a whitelist, AngryOxide runs without --disable-roguem2" "AngryOxide isn't running"
elif [ "$xa_rm" = yes ]; then
  check 4.3 SKIP "with a whitelist, AngryOxide runs without --disable-roguem2" "extra_args asks for it"
else
  rm_n=0
  for p in $ao_pids; do
    c=$(tr '\0' '\n' <"/proc/$p/cmdline" 2>/dev/null | grep -cx -- '--disable-roguem2' || true)
    rm_n=$(( rm_n + ${c:-0} ))
  done
  if [ "$rm_n" -ne 0 ]; then
    check 4.3 FAIL "with a whitelist, AngryOxide runs without --disable-roguem2" "found $rm_n time(s)"
  elif [ "$wl_n" -eq 0 ]; then
    check 4.3 INFO "with a whitelist, AngryOxide runs without --disable-roguem2" "absent, but the whitelist is empty: run again with one"
  else
    check 4.3 PASS "with a whitelist, AngryOxide runs without --disable-roguem2" "$wl_n entries"
  fi
fi
# 4.4: the launcher hasn't held rogue M2 off this boot (a count of its line).
rm_said=$(journalctl -b -q --no-pager -u kestrel-capture -o cat 2>/dev/null | grep -c 'so rogue M2 stays off' || true)
if [ "$cap_on" != active ]; then
  check 4.4 SKIP "the capture log doesn't hold rogue M2 off" "capture isn't running"
elif [ "${rm_said:-0}" -eq 0 ]; then
  check 4.4 PASS "the capture log doesn't hold rogue M2 off" "no such line this boot"
else
  check 4.4 FAIL "the capture log doesn't hold rogue M2 off" "$rm_said time(s) this boot"
fi
# 4.5 comes from the dashboard section below.
check 4.6 MANUAL "see the checklist" "by hand (the guide's whitelist section on the phone)"
check 4.7 MANUAL "see the checklist" "by hand, optional (AP-less handshakes come back with a whitelist)"

# ---------------------------------------------------------------- 5. sudo asks for the password (#198)
sec "5. sudo asks for the password (#198)"
# 5.1-5.3: the sudo rules, read as root. Only counts leave: sudo -l names the
# account and the host, so its output is never printed.
if [ -e /etc/sudoers.d/010_pi-nopasswd ]; then
  check 5.1 FAIL "Raspberry Pi OS's passwordless-sudo rule is gone" "/etc/sudoers.d/010_pi-nopasswd is there"
else
  check 5.1 PASS "Raspberry Pi OS's passwordless-sudo rule is gone" ""
fi
np_n=$(grep -rhsE '^[^#]*NOPASSWD' /etc/sudoers /etc/sudoers.d/ 2>/dev/null | grep -c . || true)
vs_ok=no; visudo -c >/dev/null 2>&1 && vs_ok=yes
if [ "${np_n:-0}" -eq 0 ] && [ "$vs_ok" = yes ]; then
  check 5.2 PASS "no sudo rule skips the password, and the rules parse" ""
else
  check 5.2 FAIL "no sudo rule skips the password, and the rules parse" "${np_n:-?} NOPASSWD rule(s); visudo -c: $vs_ok"
fi
sl_n=$(timeout 10 sudo -n -l -U "$DEV_USER" 2>/dev/null | grep -c 'NOPASSWD' || true)
sl_any=$(timeout 10 sudo -n -l -U "$DEV_USER" 2>/dev/null | grep -c . || true)
if [ "${sl_any:-0}" -eq 0 ]; then
  check 5.3 INFO "sudo -l for the device user lists no NOPASSWD" "no answer"
elif [ "${sl_n:-0}" -eq 0 ]; then
  check 5.3 PASS "sudo -l for the device user lists no NOPASSWD" ""
else
  check 5.3 FAIL "sudo -l for the device user lists no NOPASSWD" "$sl_n line(s)"
fi
# 5.4 comes from the dashboard section below.
check 5.5 MANUAL "see the checklist" "by hand (sudo asks for the password over SSH)"
check 5.6 MANUAL "see the checklist" "by hand (the dashboard's controls work without sudo)"

# ---------------------------------------------------------------- 6. moving your settings: kestrel settings export (#212)
sec "6. moving your settings: kestrel settings export (#212)"
# 6.1: the installed CLI and plugins-ctl, read as text.
if grep -q '^settings_export()' "$CLI" 2>/dev/null && grep -q 'settings) cmd_settings "\$@" ;;' "$CLI" \
    && grep -q '^def export_settings(' "$CTL" 2>/dev/null && grep -q 'if cmd == "export-settings":' "$CTL"; then
  check 6.1 PASS "the CLI has settings export and plugins-ctl export-settings" ""
else
  check 6.1 FAIL "the CLI has settings export and plugins-ctl export-settings" "not in the installed CLI or plugins-ctl"
fi
# 6.2: the read-only copy of the shipped config.toml the export compares
# against: root-owned 0644, and byte for byte the config.toml of 1.0.15-beta.2
# (builder/extra/files/config.toml at that tag; update this with a release
# that changes config.toml).
DEFAULTS=$LIBDIR/config.default.toml
DEFAULTS_SHA=b1cef94e0acff61f3f531183c9f3e071d17155eb614b134ce5a548bd2dc5c6dc
if [ -f "$DEFAULTS" ] && [ ! -L "$DEFAULTS" ]; then
  dmeta=$(stat -c '%U %a' "$DEFAULTS")
  dsha=$(sha256sum "$DEFAULTS" | cut -d' ' -f1)
  if [ "$dmeta" = "root 644" ] && [ "$dsha" = "$DEFAULTS_SHA" ]; then
    check 6.2 PASS "config.default.toml is installed, root-owned 0644, and is this release's config.toml" "root 644, checksum matches"
  else
    check 6.2 FAIL "config.default.toml is installed, root-owned 0644, and is this release's config.toml" "$dmeta, checksum $([ "$dsha" = "$DEFAULTS_SHA" ] && echo matches || echo differs)"
  fi
else
  check 6.2 FAIL "config.default.toml is installed, root-owned 0644, and is this release's config.toml" "missing (or a link)"
fi
# 6.3-6.8: the shipped CLI, run as root with no terminal into a root-only temp
# folder (SUDO_USER unset, so the file is root's), then read there with the
# system Python. The exports hold this device's settings, so only counts,
# modes and markers are printed; the folder goes with $work at the end.
xdir=$work/export
mkdir -m 700 "$xdir"
xfile=$xdir/kestrel-settings.toml
cfg_sum0=$(sha256sum "$CONFIG" | cut -d' ' -f1)
env -u SUDO_USER "$CLI" settings export -o "$xfile" </dev/null >/dev/null 2>"$xdir/err1"
xrc=$?
if [ "$xrc" -eq 0 ] && [ -f "$xfile" ] && [ ! -L "$xfile" ]; then
  xmode=$(stat -c '%U %a' "$xfile")
  xr=$(/usr/bin/python3 -I - "$xfile" "$DEFAULTS" "$CONFIG" "$CTL" "$ver" <<'PY' 2>&1
import subprocess, sys, tomllib
xfile, defaults, config, ctl, version = sys.argv[1:6]
def load(path):
    with open(path, "rb") as f:
        return tomllib.load(f)
try:
    data, dflt, live = load(xfile), load(defaults), load(config)
except Exception as exc:
    print("6.3 FAIL doesn't parse:", type(exc).__name__)
    head = None
else:
    head = data.pop("kestrel-settings", None)
    if not isinstance(head, dict):
        print("6.3 FAIL no [kestrel-settings] header")
if not isinstance(head, dict):
    for cid in ("6.4", "6.5", "6.6"):
        print(cid, "FAIL no readable settings file")
    sys.exit()
ok = (head.get("format") == 1 and head.get("from_version") == version
      and head.get("secrets") is False and isinstance(head.get("secrets_left_out"), list)
      and isinstance(head.get("exported"), str))
def leaves(node, path=()):
    for key, value in node.items():
        if isinstance(value, dict) and value:
            yield from leaves(value, path + (key,))
        else:
            yield path + (key,), value
def get(node, path):
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return KeyError
        node = node[key]
    return node
items = list(leaves(data))
print("2.3 %s %d setting(s) in %d table(s); format %s, from_version %s"
      % ("PASS" if ok else "FAIL", len(items), len(data), head.get("format"),
         "this device's" if head.get("from_version") == version else "other"))
# 6.4: every setting in the file is live and differs from the shipped default
# (compared by value and type, as the export does).
def same(a, b):
    return type(a) is type(b) and a == b
bad = sum(1 for p, v in items if not same(get(live, p), v) or same(get(dflt, p), v))
print("2.4 %s %d of %d setting(s) not as in config.toml or the same as the default"
      % ("PASS" if not bad else "FAIL", bad, len(items)))
# 6.5: no secret in the file: [web] password/token, or an option a plugin's
# schema (plugins-ctl schema, not the export's own code) marks secret; and each
# changed secret is named in secrets_left_out.
secret = {("web", "password"), ("web", "token")}
for name in (live.get("plugins") or {}):
    try:
        rows = subprocess.run(["/usr/bin/python3", "-I", ctl, "schema", name],
                              capture_output=True, text=True, timeout=20).stdout
    except Exception:
        rows = ""
    for row in rows.splitlines():
        cols = row.split("\t")
        if len(cols) > 3 and cols[3] == "1":
            secret.add(("plugins", name, cols[0]))
in_file = [p for p, _ in items if p in secret]
changed = [p for p in secret if get(live, p) not in (KeyError, "", None)
           and not same(get(live, p), get(dflt, p))]
named = set(head.get("secrets_left_out") or [])
unnamed = [p for p in changed if ".".join(p) not in named]
print("2.5 %s %d secret option(s) known; %d in the file; %d set here, %d of them not named"
      % ("PASS" if not in_file and not unnamed else "FAIL", len(secret), len(in_file),
         len(changed), len(unnamed)))
# 6.6: nothing that reads like the acknowledgment.
acky = [p for p, _ in items if any(k == "ack" or k.startswith(("ack_", "acknowledg")) for k in p)]
print("2.6 %s %d acknowledgment-like key(s)" % ("PASS" if not acky else "FAIL", len(acky)))
PY
)
  printf '%s\n' "$xr" | while read -r id res detail; do
    case "$id" in
      6.3) what="an export is a settings file with this device's version in its header" ;;
      6.4) what="the export holds only settings that differ from the shipped defaults" ;;
      6.5) what="the export holds no secret, and names each secret it left out" ;;
      6.6) what="the export never holds the authorized-use acknowledgment" ;;
      *) check 6.3 FAIL "an export is a settings file with this device's version in its header" "$(printf '%s %s %s' "$id" "$res" "$detail" | cut -c1-160)"; continue ;;
    esac
    if [ "$id" = 6.3 ]; then
      [ "$xmode" = "root 600" ] || res=FAIL
      detail="mode $xmode; $detail"
    fi
    check "$id" "$res" "$what" "$detail"
  done
  # 6.7: a second export to the same name is refused and leaves the first.
  xsum=$(sha256sum "$xfile" | cut -d' ' -f1)
  if env -u SUDO_USER "$CLI" settings export -o "$xfile" </dev/null >/dev/null 2>"$xdir/err2"; then
    check 6.7 FAIL "a second export to the same file is refused, and the file is unchanged" "the second export succeeded"
  elif [ "$(sha256sum "$xfile" | cut -d' ' -f1)" = "$xsum" ] && grep -q 'already exists' "$xdir/err2"; then
    check 6.7 PASS "a second export to the same file is refused, and the file is unchanged" ""
  else
    check 6.7 FAIL "a second export to the same file is refused, and the file is unchanged" "refused, but the file changed or the message differs"
  fi
else
  for id in 6.3 6.4 6.5 6.6 6.7; do
    check "$id" FAIL "kestrel settings export" "the export failed (rc $xrc) or wrote no file"
  done
fi
# 6.8: --with-secrets with no terminal and no --yes is refused, and writes
# nothing; and the real config.toml is unchanged by all of the above.
xfile2=$xdir/with-secrets.toml
if env -u SUDO_USER "$CLI" settings export --with-secrets -o "$xfile2" </dev/null >/dev/null 2>"$xdir/err3"; then
  w8="the export went ahead"
elif [ -e "$xfile2" ]; then
  w8="refused, but a file was written"
elif ! grep -q 'add --yes' "$xdir/err3"; then
  w8="refused, with another message"
else
  w8=""
fi
if [ "$(sha256sum "$CONFIG" | cut -d' ' -f1)" != "$cfg_sum0" ]; then
  w8="${w8:+$w8; }config.toml changed"
fi
rm -f "$xfile" "$xfile2"
if [ -z "$w8" ]; then
  check 6.8 PASS "--with-secrets without a terminal or --yes is refused and writes nothing; config.toml unchanged" "checksum identical"
else
  check 6.8 FAIL "--with-secrets without a terminal or --yes is refused and writes nothing; config.toml unchanged" "$w8"
fi
# 6.9 comes from the dashboard section below.
check 6.10 MANUAL "see the checklist" "by hand (an export over SSH, read through)"
check 6.11 MANUAL "see the checklist" "by hand (--with-secrets asks first; delete that file afterwards)"
check 6.12 MANUAL "see the checklist" "by hand (the guide's section on moving your settings reads normally)"

# ---------------------------------------------------------------- 7. regressions from 1.0.14-beta.8: the dashboard: listeners, location lookups and the working indicator (#207-#209)
sec "7. regressions from 1.0.14-beta.8: the dashboard: listeners, location lookups and the working indicator (#207-#209)"
# 7.1: the installed web server, read as text: it opens a listener that failed
# to bind at the next poll, warns once, and closes a released server's socket.
if pkg_has web.py '_bind_failed' && pkg_has web.py '; retrying' && pkg_has web.py '"server_close"'; then
  check 7.1 PASS "the dashboard retries a listener that failed to bind, and closes a released one" ""
else
  check 7.1 FAIL "the dashboard retries a listener that failed to bind, and closes a released one" "not in the installed web.py${pkg_note}"
fi
# 7.2: the daemon's "cannot bind" warnings this boot (a count; addresses aren't
# read). Each failing listener warns once and is retried; 46.18 shows whether
# both listeners are up now.
nbind=$(journalctl -b -q --no-pager -u kestrel-daemon -o cat 2>/dev/null | grep -c 'web: cannot bind' || true)
if [ "${nbind:-0}" -eq 0 ]; then
  check 7.2 PASS "no dashboard listener failed to bind this boot" ""
else
  check 7.2 INFO "a dashboard listener failed to bind this boot" "$nbind warning(s); see 46.18 for whether it came back"
fi
# 7.3: the installed location store has the batch lookup, and the status and
# Captured networks use it (read as text).
if pkg_has geo.py 'def lookup_many(self, bssids):' && pkg_has daemon.py 'self.geo.lookup_many(' \
    && pkg_has web.py 'geo.lookup_many('; then
  check 7.3 PASS "captured access points' locations are looked up in one pass" ""
else
  check 7.3 FAIL "captured access points' locations are looked up in one pass" "not in the installed package${pkg_note}"
fi
# 7.4 (a timed loopback /status.json) and 7.6 (the served pages) come from the
# dashboard section below.
# 7.5: the installed stylesheet shows the bar and the label at the tap, with no
# delay, and the bar's first frame on screen (read as text).
if pkg_has web.py 'html\[data-kbusy\] \.kbusy{display:block;}' && pkg_has web.py '@keyframes kbusy{from{left:0;}' \
    && ! pkg_has web.py 'kbusy-in'; then
  check 7.5 PASS "the working indicator shows at the tap, with no delay" ""
else
  check 7.5 FAIL "the working indicator shows at the tap, with no delay" "not in the installed web.py${pkg_note}"
fi
check 7.7 MANUAL "see the checklist" "by hand (the bar and Working... at once on a slow tap, in Safari)"
check 7.8 MANUAL "see the checklist" "by hand (the dashboard's pages open in about a second)"
check 7.9 MANUAL "see the checklist" "by hand, optional (the tether off and on; http://<device>:8080 still forwards)"

# ---------------------------------------------------------------- 8. regressions from 1.0.14-beta.7: rogue M2 stays off with a whitelist on AngryOxide before 0.9.5 (#204)
sec "8. regressions from 1.0.14-beta.7: rogue M2 stays off with a whitelist on AngryOxide before 0.9.5 (#204)"
# 8.1: the installed launcher, read as text: it has the version check and adds
# --disable-roguem2 with a whitelist.
if grep -q '^ao_checks_whitelist_by_name() {' "$LIBDIR/capture-launch" 2>/dev/null \
    && grep -q -- 'args+=(--disable-roguem2)' "$LIBDIR/capture-launch" 2>/dev/null; then
  check 8.1 PASS "the capture launcher keeps rogue M2 off with a whitelist on an older AngryOxide" ""
else
  check 8.1 FAIL "the capture launcher keeps rogue M2 off with a whitelist on an older AngryOxide" "the installed capture-launch is older"
fi
# 8.2: the launcher's own check (its text, run in a subshell as root) against
# the installed AngryOxide, beside the version that binary prints, compared
# here on its own. Only the version line is read.
ao_line=$(/usr/bin/angryoxide --version 2>/dev/null | head -n 1)
ao_ver=$(printf '%s\n' "$ao_line" | sed -nE 's/^AngryOxide v?([0-9]+\.[0-9]+\.[0-9]+)$/\1/p')
wn_fn=$(sed -n '/^ao_checks_whitelist_by_name() {/,/^}/p' "$LIBDIR/capture-launch" 2>/dev/null)
wn_min=$(sed -nE 's/^AO_WHITELIST_BY_NAME=([0-9]+\.[0-9]+\.[0-9]+)$/\1/p' "$LIBDIR/capture-launch" 2>/dev/null)
if [ -n "$wn_fn" ] && [ -n "$wn_min" ] \
    && ( eval "$wn_fn"; AO_WHITELIST_BY_NAME=$wn_min; ANGRYOXIDE=/usr/bin/angryoxide; ao_checks_whitelist_by_name ); then
  wn_launch=yes
else
  wn_launch=no
fi
wn_want=$(/usr/bin/python3 -I -c '
import sys
def key(v):
    return tuple(int(x) for x in v.split("."))
print("yes" if sys.argv[1] and sys.argv[2] and key(sys.argv[1]) >= key(sys.argv[2]) else "no")' "$ao_ver" "${wn_min:-0.9.5}" 2>/dev/null)
echo "  angryoxide --version: ${ao_line:-?}; the launcher's check: $wn_launch; expected: ${wn_want:-?}"
if [ -z "$wn_fn" ] || [ -z "$wn_min" ]; then
  check 8.2 FAIL "the launcher reads the installed AngryOxide's version" "the installed capture-launch has no ao_checks_whitelist_by_name"
elif [ "$wn_launch" = "$wn_want" ]; then
  check 8.2 PASS "the launcher reads the installed AngryOxide's version" "AngryOxide ${ao_ver:-?}: rogue M2 with a whitelist $([ "$wn_launch" = yes ] && echo allowed || echo off)"
else
  check 8.2 FAIL "the launcher reads the installed AngryOxide's version" "launcher $wn_launch, expected ${wn_want:-?}"
fi
# 8.3: the running AngryOxide's command line has --disable-roguem2 exactly when
# it should: once with a whitelist on an older AngryOxide (or when extra_args
# asks for it), never otherwise. Only the whitelist's entry count and that
# flag's presence are read.
wl_n=$(grep -c . /var/lib/kestrel/whitelist 2>/dev/null || true)
wl_n=${wl_n:-0}
xa_has=$(/usr/bin/python3 -I - "$CONFIG" <<'PY' 2>/dev/null
import sys, tomllib
try:
    xa = tomllib.load(open(sys.argv[1], "rb")).get("capture", {}).get("angryoxide", {}).get("extra_args", [])
except Exception:
    xa = []
print("yes" if isinstance(xa, list) and "--disable-roguem2" in xa else "no")
PY
)
ao_pids=$(pgrep -x angryoxide 2>/dev/null | tr '\n' ' ')
if { [ "$wl_n" -gt 0 ] && [ "$wn_launch" = no ]; } || [ "$xa_has" = yes ]; then rm_want=1; else rm_want=0; fi
echo "  whitelist: $wl_n entries; extra_args has --disable-roguem2: ${xa_has:-?}; angryoxide: ${ao_pids:-not running}"
if [ -z "$ao_pids" ]; then
  check 8.3 SKIP "AngryOxide has --disable-roguem2 exactly when it should" "AngryOxide isn't running"
else
  rm_bad=""
  for p in $ao_pids; do
    c=$(tr '\0' '\n' <"/proc/$p/cmdline" 2>/dev/null | grep -cx -- '--disable-roguem2' || true)
    [ "${c:-0}" -eq "$rm_want" ] || rm_bad="$rm_bad $p:${c:-0}"
  done
  if [ -z "$rm_bad" ]; then
    check 8.3 PASS "AngryOxide has --disable-roguem2 exactly when it should" "$rm_want time(s), as expected"
  else
    check 8.3 FAIL "AngryOxide has --disable-roguem2 exactly when it should" "expected $rm_want, found (pid:count)$rm_bad"
  fi
fi
# 8.4: the launcher says why in the capture journal (a count of its line).
rm_said=$(journalctl -b -q --no-pager -u kestrel-capture -o cat 2>/dev/null | grep -c 'so rogue M2 stays off' || true)
if [ "$cap_on" != active ]; then
  check 8.4 SKIP "the capture log says why rogue M2 is off" "capture isn't running"
elif [ "$wl_n" -gt 0 ] && [ "$wn_launch" = no ]; then
  if [ "${rm_said:-0}" -ge 1 ]; then
    check 8.4 PASS "the capture log says why rogue M2 is off" "$rm_said time(s) this boot"
  else
    check 8.4 FAIL "the capture log says why rogue M2 is off" "no such line this boot"
  fi
else
  check 8.4 SKIP "the capture log says why rogue M2 is off" "rogue M2 isn't held off on this device (empty whitelist or AngryOxide $wn_min or later)"
fi
# 8.5 comes from the dashboard section below.
check 8.6 MANUAL "see the checklist" "by hand (the guide's whitelist section reads normally on the phone)"
check 8.7 MANUAL "see the checklist" "by hand, optional (with a whitelist, no new AP-less handshakes after the update)"

# ---------------------------------------------------------------- 9. regressions from 1.0.14-beta.6: the dashboard shows when it's working (#201)
sec "9. regressions from 1.0.14-beta.6: the dashboard shows when it's working (#201)"
# 9.1: the installed package, read as text.
if pkg_has web.py "id='kbusy-say'" && pkg_has web.py '_BUSY_TEST = ' \
    && pkg_has web.py '!" + _BUSY_TEST + "){location.reload();}' && pkg_has web.py 'web: slow response:'; then
  check 9.1 PASS "the dashboard has the working indicator, the refresh guard and the slow-response log" ""
else
  check 9.1 FAIL "the dashboard has the working indicator, the refresh guard and the slow-response log" "the installed web.py is older${pkg_note}"
fi
# 9.2 comes from the dashboard section below.
check 9.3 MANUAL "see the checklist" "by hand (the bar and Working... on a slow tap; no double send)"
check 9.4 MANUAL "see the checklist" "by hand (a tap just before the dashboard's refresh opens its page)"
check 9.5 MANUAL "see the checklist" "by hand (a download or an outside link leaves no bar; back clears it)"

# ---------------------------------------------------------------- 10. regressions from 1.0.14-beta.6: the agent's transmit modes, in the agent and the launcher (#199)
sec "10. regressions from 1.0.14-beta.6: the agent's transmit modes, in the agent and the launcher (#199)"
# 10.1: the installed launcher, read as text: it has the rule and uses it.
tm_uses=$(grep -c 'agent_may_transmit' "$LIBDIR/capture-launch" 2>/dev/null || true)
if grep -q '^agent_may_transmit() {' "$LIBDIR/capture-launch" 2>/dev/null && [ "${tm_uses:-0}" -ge 2 ]; then
  check 10.1 PASS "the capture launcher applies transmit_modes to the agent's plan" ""
else
  check 10.1 FAIL "the capture launcher applies transmit_modes to the agent's plan" "the installed capture-launch is older"
fi
# 10.2: the launcher's own function (its text, run in a subshell as root against
# throwaway files in the root-only work folder) and the agent's own rule (the
# installed package, run in memory as the device user) on the same settings.
# Capture, the agent and the real config.toml aren't touched.
tm_fn=$(sed -n '/^agent_may_transmit() {/,/^}/p' "$LIBDIR/capture-launch" 2>/dev/null)
tm_cases=(''
  $'[agent.action]\ntransmit_modes = ["passive"]'
  $'[agent.action]\ntransmit_modes = ["passive", "active"]'
  $'[agent.action]\ntransmit_modes = " Active "'
  $'[agent.action]\ntransmit_modes = []'
  $'[agent.action]\ntransmit_modes = 3'
  $'[agent.action]\ntransmit_modes = ["actve"]'
  $'[agent.action]\npostures = ["hop"]')
tm_want="yes no yes yes no no no yes"
tm_launch=""
for c in "${tm_cases[@]}"; do
  printf '%s\n' "$c" >"$work/tm.toml"
  if [ -n "$tm_fn" ] && ( eval "$tm_fn"; PWN_CONFIG=$work/tm.toml agent_may_transmit ); then
    tm_launch="$tm_launch yes"
  else
    tm_launch="$tm_launch no"
  fi
done
tm_launch=${tm_launch# }
tm_agent=$(as_dev "$VENV_PY" -I -c '
import sys, tomllib
from kestrel_pi.agent import explore
out = []
for text in sys.argv[1:]:
    action = tomllib.loads(text).get("agent", {}).get("action")
    out.append("yes" if explore.may_transmit(action) else "no")
print(" ".join(out))' "${tm_cases[@]}" 2>&1 | tail -1)
echo "  expected: $tm_want"
echo "  launcher: $tm_launch"
echo "  agent:    $tm_agent"
if [ -z "$tm_fn" ]; then
  check 10.2 FAIL "the launcher and the agent read transmit_modes alike" "the installed capture-launch has no agent_may_transmit"
elif [ "$tm_launch" = "$tm_want" ] && [ "$tm_agent" = "$tm_want" ]; then
  check 10.2 PASS "the launcher and the agent read transmit_modes alike" "${#tm_cases[@]} settings"
else
  check 10.2 FAIL "the launcher and the agent read transmit_modes alike" "see the three rows above"
fi
# 10.3: this device's own setting (read as root from the root-owned config.toml)
# and, while the agent drives capture, whether the running AngryOxide has
# --notransmit. Only that flag's presence is read from its command line.
tm_mine=$(/usr/bin/python3 -I - "$CONFIG" <<'PY' 2>/dev/null
import sys, tomllib
try:
    action = tomllib.load(open(sys.argv[1], "rb")).get("agent", {}).get("action", {})
except Exception:
    print("unreadable"); sys.exit()
modes = action.get("transmit_modes") if isinstance(action, dict) else None
if modes is None:
    print("unset")
elif isinstance(modes, list) and modes == ["passive"]:
    print("passive")
else:
    print("other")
PY
)
ao_pids=$(pgrep -x angryoxide 2>/dev/null | tr '\n' ' ')
echo "  transmit_modes: ${tm_mine:-?}; agent: $(svc_active kestrel-agent.service); override: $([ -f "$AGENT_DIR/scan-override.json" ] && echo present || echo none); angryoxide: ${ao_pids:-not running}"
if [ "$tm_mine" != passive ]; then
  check 10.3 SKIP "under transmit_modes = [\"passive\"], the agent's AngryOxide has --notransmit" "transmit_modes is ${tm_mine:-?} on this device"
elif [ "$(svc_active kestrel-agent.service)" != active ] || [ ! -f "$AGENT_DIR/scan-override.json" ] || [ -z "$ao_pids" ]; then
  check 10.3 SKIP "under transmit_modes = [\"passive\"], the agent's AngryOxide has --notransmit" "the agent isn't driving capture now"
else
  ao_tx=""
  for p in $ao_pids; do
    tr '\0' '\n' <"/proc/$p/cmdline" 2>/dev/null | grep -qx -- '--notransmit' || ao_tx="$ao_tx $p"
  done
  if [ -z "$ao_tx" ]; then
    check 10.3 PASS "under transmit_modes = [\"passive\"], the agent's AngryOxide has --notransmit" ""
  else
    check 10.3 FAIL "under transmit_modes = [\"passive\"], the agent's AngryOxide has --notransmit" "an AngryOxide without it"
  fi
fi
# 10.4: the agent's start-up warning about [agent.action]; only the setting names
# it gives are shown.
tm_warn=$(journalctl -b -q --no-pager -u kestrel-agent -o cat 2>/dev/null \
  | sed -nE "s/.*\[agent\.action\] ([a-z_, ]{1,80}): a value isn't one Kestrel knows.*/\1/p" | sort -u | tr '\n' ';')
if [ -z "$tm_warn" ]; then
  check 10.4 PASS "no [agent.action] warning from the agent this boot" ""
else
  check 10.4 INFO "an [agent.action] warning from the agent this boot" "names: ${tm_warn%;}"
fi
check 10.5 MANUAL "see the checklist" "by hand (passive windows only, --notransmit on every launch; active back without the line)"
check 10.6 MANUAL "see the checklist" "by hand, optional (a typo warns and keeps the windows passive)"

# ---------------------------------------------------------------- 11. regressions from 1.0.14-beta.6: backup and remote-train hold a host's output to a size (#200)
sec "11. regressions from 1.0.14-beta.6: backup and remote-train hold a host's output to a size (#200)"
# 11.1: the installed library and the two plugins, read as text.
hr_api=$(sed -n 's/^LIB_API = (\([0-9]*\), \([0-9]*\))$/\1.\2/p' "$LIBDIR/plugins/_lib_hostrun.py" 2>/dev/null | head -1)
hr_users=""
for f in backup remote-train; do
  grep -qF 'load_library(__file__, "hostrun", api=0)' "$LIBDIR/plugins/$f.py" 2>/dev/null && hr_users="$hr_users $f"
done
echo "  hostrun ${hr_api:-missing}; loaded by:${hr_users:- none}"
if [ "$hr_api" = 0.1 ] && [ "$hr_users" = " backup remote-train" ]; then
  check 11.1 PASS "the hostrun library is 0.1, and backup and remote-train load it" ""
else
  check 11.1 FAIL "the hostrun library is 0.1, and backup and remote-train load it" "hostrun ${hr_api:-missing}; loaded by:${hr_users:- none}"
fi
# 11.2: the installed library, run as the device user in memory on two local
# commands: a short one, and one that prints far more than the limit.
hr=$(as_dev "$VENV_PY" -I - "$LIBDIR/plugins/backup.py" <<'PY' 2>&1 | tail -1
import sys
from kestrel_pi import load_library
hostrun = load_library(sys.argv[1], "hostrun", api=0)
short = hostrun.run(["/bin/echo", "kbc"], timeout=10)
big = hostrun.run(["/bin/sh", "-c", "head -c 1000000 /dev/zero | tr '\\0' x"], timeout=20)
ok = (short.returncode == 0 and short.stdout == "kbc\n" and not short.truncated
      and big.truncated and 0 < len(big.stdout) <= hostrun.OUTPUT_LIMIT)
print("ok kept %d of 1000000 bytes" % len(big.stdout) if ok else
      "bad short=%s/%s big=%s/%d" % (short.returncode, short.truncated, big.truncated, len(big.stdout)))
PY
)
case "$hr" in
  ok\ *) check 11.2 PASS "hostrun passes a short output and stops a command past 64 KB" "${hr#ok }" ;;
  *) check 11.2 FAIL "hostrun passes a short output and stops a command past 64 KB" "$(printf '%s' "$hr" | cut -c1-160)" ;;
esac
# 11.3: the plugins' "more output than expected" in the daemon's journal (a count).
hr_much=$(journalctl -b -q --no-pager -u kestrel-daemon -o cat 2>/dev/null | grep -c 'more output than expected' || true)
if [ "${hr_much:-0}" -eq 0 ]; then
  check 11.3 PASS "no 'more output than expected' from backup or remote-train this boot" ""
else
  check 11.3 INFO "'more output than expected' from backup or remote-train this boot" "$hr_much line(s)"
fi
check 11.4 MANUAL "see the checklist" "by hand (Back up now still mirrors the store)"
check 11.5 MANUAL "see the checklist" "by hand (a remote training run still finishes and stages its model)"

# ---------------------------------------------------------------- 12. regressions from 1.0.14-beta.6: the boot-partition model import writes as the device user (#197)
sec "12. regressions from 1.0.14-beta.6: the boot-partition model import writes as the device user (#197)"
# 12.1: the installed import, read as text.
if grep -q '^as_pi() {' "$LIBDIR/agent-provision" 2>/dev/null \
    && grep -q 'as_pi tar -xzf' "$LIBDIR/agent-provision" 2>/dev/null \
    && grep -q 'pi_copy "' "$LIBDIR/agent-provision" 2>/dev/null; then
  check 12.1 PASS "the boot-partition import copies and unpacks as the device user" ""
else
  check 12.1 FAIL "the boot-partition import copies and unpacks as the device user" "the installed agent-provision is older"
fi
# 12.2: who owns what in the agent's folder (counts only; nothing is opened).
ag_all=$(find "$AGENT_DIR" -xdev 2>/dev/null | wc -l)
ag_other=$(find "$AGENT_DIR" -xdev ! -user "$DEV_USER" 2>/dev/null | wc -l)
if [ "${ag_all:-0}" -eq 0 ]; then
  check 12.2 SKIP "everything in the agent's folder is the device user's" "no agent folder"
elif [ "${ag_other:-0}" -eq 0 ]; then
  check 12.2 PASS "everything in the agent's folder is the device user's" "$ag_all entries"
else
  check 12.2 INFO "everything in the agent's folder is the device user's" "$ag_other of $ag_all owned by another account (an import before this beta?)"
fi
check 12.3 MANUAL "see the checklist" "by hand, optional (a model dropped on the boot partition imports)"

# ---------------------------------------------------------------- 13. regressions from 1.0.14-beta.6: Markdown in the guide and release notes (#195, #196)
sec "13. regressions from 1.0.14-beta.6: Markdown in the guide and release notes (#195, #196)"
# 13.1: the installed renderer, run as the device user in memory.
md=$(as_dev "$VENV_PY" -I - <<'PY' 2>&1 | tail -1
import time
from kestrel_pi import web
img = web._render_markdown("![a picture](https://www.example.com/x.png)\n")
start = time.monotonic()
web._render_markdown("[" * 20000 + "](" * 20000 + "\n")
took = time.monotonic() - start
ok = "<img" not in img and "<a " in img and took < 5
print("ok %.2f s" % took if ok else "bad img=%s link=%s took=%.2f s" % ("<img" in img, "<a " in img, took))
PY
)
case "$md" in
  ok\ *) check 13.1 PASS "a Markdown image renders as a link; unmatched brackets render at once" "${md#ok }" ;;
  *) check 13.1 FAIL "a Markdown image renders as a link; unmatched brackets render at once" "$(printf '%s' "$md" | cut -c1-160)" ;;
esac
# 13.2 comes from the dashboard section below.
check 13.3 MANUAL "see the checklist" "by hand (/guide and What's new read normally on the phone)"

# ---------------------------------------------------------------- 14. regressions from 1.0.14-beta.5: face packs for the e-ink face (#191)
sec "14. regressions from 1.0.14-beta.5: face packs for the e-ink face (#191)"
# 14.1: the installed face library and e-ink plugins, read as text.
lib_api=$(sed -n 's/^LIB_API = (\([0-9]*\), \([0-9]*\))$/\1.\2/p' "$LIBDIR/plugins/_lib_eink_face.py" 2>/dev/null | head -1)
v27=$(sed -n 's/^    __version__ = "\(.*\)"$/\1/p' "$LIBDIR/plugins/eink-ws27.py" 2>/dev/null | head -1)
v213=$(sed -n 's/^    __version__ = "\(.*\)"$/\1/p' "$LIBDIR/plugins/eink-ws213.py" 2>/dev/null | head -1)
echo "  eink_face ${lib_api:-?}, eink-ws27 ${v27:-?}, eink-ws213 ${v213:-?}"
if [ "$lib_api" = 1.2 ] && [ "$v27" = 0.3.0 ] && [ "$v213" = 0.2.0 ]; then
  check 14.1 PASS "the face library is 1.2, eink-ws27 0.3.0 and eink-ws213 0.2.0" ""
else
  check 14.1 FAIL "the face library is 1.2, eink-ws27 0.3.0 and eink-ws213 0.2.0" \
    "eink_face ${lib_api:-?}, eink-ws27 ${v27:-?}, eink-ws213 ${v213:-?}"
fi
# 14.2 is in the config tests below.
# 14.3: the installed library, run as the device user in memory: the built-in
# pack draws every face at both panel sizes, and a pack name that could point
# outside /etc/kestrel/faces/ is refused. No panel, pin or pack file is touched.
fp=$(as_dev "$VENV_PY" -I - "$LIBDIR/plugins/eink-ws27.py" <<'PY' 2>&1 | tail -1
import sys
from kestrel_pi import load_library
face = load_library(sys.argv[1], "eink_face", api=1)
pack, bad = face.FacePack("kestrel"), []
for box in ((130, 46), (88, 35)):
    for mood in face.FACES:
        img = pack.image(mood, box)
        if (img is None or img.mode != "1" or img.width > box[0] or img.height > box[1]
                or img.histogram()[0] < 20):
            bad.append("%s@%dx%d" % (mood, box[0], box[1]))
named = [n for n in ("../etc", "a/b", "Kestrel") if face.FacePack(n).active]
print("ok faces=%d" % len(face.FACES) if not bad and not named
      else "bad faces=%s names=%s" % (",".join(bad[:6]), named))
PY
)
case "$fp" in
  ok\ *) check 14.3 PASS "the built-in kestrel pack draws every face at both panel sizes; out-of-folder names are refused" "${fp#ok }" ;;
  *) check 14.3 FAIL "the built-in kestrel pack draws every face at both panel sizes; out-of-folder names are refused" "$(printf '%s' "$fp" | cut -c1-160)" ;;
esac
# 14.4 comes from the dashboard section below.
# 14.5: the installed guide describes face packs.
gfp=$(as_dev "$VENV_PY" -I -c 'from kestrel_pi.userguide import GUIDE_MD as g
print(all(t in g for t in ("**Face packs.**", "face_pack=kestrel", "/etc/kestrel/faces/")))' 2>&1 | tail -1)
[ "$gfp" = True ] && check 14.5 PASS "the guide's e-ink section describes face packs" "" \
  || check 14.5 FAIL "the guide's e-ink section describes face packs" "$(printf '%s' "$gfp" | cut -c1-120)"
check 14.6 MANUAL "see the checklist" "by hand (the kestrel pack on the panel and the View mirror)"
check 14.7 MANUAL "see the checklist" "by hand, optional (a pack of your own in /etc/kestrel/faces/)"

# ---------------------------------------------------------------- 15. regressions from 1.0.14-beta.4: the UPS HAT's current and power (#186)
sec "15. regressions from 1.0.14-beta.4: the UPS HAT's current and power (#186)"
# 15.1: the installed ups-ws, read as text: its version and the calibration it
# programs. Nothing is loaded or run, and the I2C bus isn't touched.
upsf="$LIBDIR/plugins/ups-ws.py"
ups_ver=$(sed -n 's/^    __version__ = "\(.*\)"$/\1/p' "$upsf" 2>/dev/null | head -1)
ups_cal=$(sed -n 's/^CALIBRATION = ina219\.\(CAL_[A-Z0-9_]*\)$/\1/p' "$upsf" 2>/dev/null | head -1)
echo "  ups-ws: version=${ups_ver:-unknown} calibration=${ups_cal:-unknown}"
if [ "$ups_ver" = 0.1.1 ] && [ "$ups_cal" = CAL_32V_2A ]; then
  check 15.1 PASS "ups-ws 0.1.1 is installed and programs the 32V_2A calibration" "version $ups_ver, $ups_cal"
else
  check 15.1 FAIL "ups-ws 0.1.1 is installed and programs the 32V_2A calibration" \
    "version ${ups_ver:-unknown}, ${ups_cal:-no calibration found}"
fi
# 15.2 comes from the dashboard section below.
check 15.3 MANUAL "see the checklist" "by hand (the UPS card's current and power on battery)"

# ---------------------------------------------------------------- 16. regressions from 1.0.14-beta.4: capture enable's no-adapter message (#187)
sec "16. regressions from 1.0.14-beta.4: capture enable's no-adapter message (#187)"
# 16.1: the installed CLI's text only; capture enable is never run.
if grep -qF 'no monitor-capable capture adapter found (plug one in, or name it with --interface)' "$CLI" 2>/dev/null \
    && ! grep -qF 'plug in the USB dongle' "$CLI" 2>/dev/null; then
  check 16.1 PASS "the CLI's no-adapter message no longer assumes a USB dongle" ""
else
  check 16.1 FAIL "the CLI's no-adapter message no longer assumes a USB dongle" \
    "new wording $(grep -qF 'plug one in, or name it with --interface' "$CLI" 2>/dev/null && echo found || echo missing), old wording $(grep -qF 'plug in the USB dongle' "$CLI" 2>/dev/null && echo present || echo gone)"
fi
check 16.2 MANUAL "see the checklist" "by hand, optional (capture enable with no adapter)"

# ---------------------------------------------------------------- 17. regressions from 1.0.14-beta.3: capture adapter detection (#183)
sec "17. regressions from 1.0.14-beta.3: capture adapter detection (#183)"
# 17.1-17.3 run the installed helpers' own text in a subshell under the CLI's
# set -euo pipefail, against a stand-in iw, ethtool and plugins-ctl in the
# root-only work folder and a made-up /sys tree there. The stand-ins print a
# long answer one line per write, as a tri-band adapter's iw does, so a pipe
# into an early-exiting grep would fail on SIGPIPE. The real iw is never
# called and no adapter is touched.
fake=$work/fake
mkdir -p "$fake/bin"
cat >"$fake/bin/iw" <<'EOF'
#!/bin/bash
echo "Wiphy $2"
echo "	Supported interface modes:"
echo "		 * managed"
[ "$2" = phy2 ] || echo "		 * monitor"
for i in $(seq 1 3000); do echo "			* 5180 MHz [36] (20.0 dBm)"; done
EOF
cat >"$fake/bin/ethtool" <<'EOF'
#!/bin/bash
case $2 in wlan0) d=brcmfmac ;; *) d=usbdongle ;; esac
printf 'driver: %s\nversion: 1\n' "$d"
EOF
chmod 0700 "$fake/bin/iw" "$fake/bin/ethtool"
for n in 0 1 2; do
  mkdir -p "$fake/sys/wlan$n/phy80211"
  echo "phy$n" >"$fake/sys/wlan$n/phy80211/name"
done
# wlan0 is the built-in chip (monitor-capable, so only the driver rule skips
# it), wlan1 a USB adapter with monitor mode, wlan2 one without.
helpers=$(sed -n '/^iface_monitor_capable() {/,/^}/p;/^capture_resolve_iface() {/,/^}/p' "$LIBDIR/common" 2>/dev/null)
capfn=$(sed -n '/^plugin_has_network_cap() {/,/^}/p' "$CLI" 2>/dev/null)
det=$(KBC_FN="${helpers//\/sys\/class\/net/$fake/sys}" KBC_CAP="$capfn" \
  PATH="$fake/bin:$PATH" timeout 60 bash -c '
set -euo pipefail
PWN_WIFI_DRIVER=brcmfmac
eval "$KBC_FN"
eval "$KBC_CAP"
n=0
for i in 1 2 3 4 5 6 7 8 9 10; do
  if iface_monitor_capable wlan1; then n=$((n + 1)); fi
done
echo "capable=$n/10"
if iface_monitor_capable wlan2; then echo "nomon=capable"; else echo "nomon=refused"; fi
echo "resolved=$(capture_resolve_iface auto || echo none)"
plugins_ctl() { echo ui; echo network; for i in $(seq 1 3000); do echo "-"; done; }
if plugin_has_network_cap x; then echo "netcap=yes"; else echo "netcap=no"; fi
plugins_ctl() { echo ui; echo web; for i in $(seq 1 3000); do echo "-"; done; }
if plugin_has_network_cap x; then echo "localcap=yes"; else echo "localcap=no"; fi
' 2>&1 | tail -8)
printf '%s\n' "$det" | sed 's/^/  /'
fact2() { printf '%s\n' "$det" | sed -n "s/^$1=//p" | head -1; }
if [ -z "$helpers" ]; then
  check 17.1 FAIL "the adapter check finds monitor mode behind a long iw answer" "iface_monitor_capable not found in the installed common"
elif [ "$(fact2 capable)" = "10/10" ] && [ "$(fact2 nomon)" = refused ]; then
  check 17.1 PASS "the adapter check finds monitor mode behind a long iw answer" "found 10 of 10 times; an adapter without it refused"
else
  check 17.1 FAIL "the adapter check finds monitor mode behind a long iw answer" "capable $(fact2 capable), no-monitor adapter $(fact2 nomon)"
fi
if [ "$(fact2 resolved)" = wlan1 ]; then
  check 17.2 PASS "auto picks the USB adapter, never the built-in chip" "picked the stand-in USB adapter"
else
  check 17.2 FAIL "auto picks the USB adapter, never the built-in chip" "picked $(fact2 resolved)"
fi
# 17.3: the network-capability check (behind the authorized-use prompt) on a
# long answer, and a code marker for the update's link count.
if [ -n "$capfn" ] && [ "$(fact2 netcap)" = yes ] && [ "$(fact2 localcap)" = no ] \
    && grep -q "addrs=\$(ip -4 -o addr show dev \"\$ifc\"" "$CLI" 2>/dev/null \
    && ! grep -q "addr show dev \"\$ifc\" 2>/dev/null | grep -q" "$CLI"; then
  check 17.3 PASS "the CLI's network-capability check and update link count match on captured output" ""
else
  check 17.3 FAIL "the CLI's network-capability check and update link count match on captured output" "network $(fact2 netcap), local $(fact2 localcap), or the link-count marker is missing"
fi
# 17.4: this device's real adapter, from /sys and the capture journal only. The
# drivers are read from /sys; nothing calls iw.
usb_drv=""
for path in /sys/class/net/wlan*; do
  [ -e "$path/phy80211" ] || continue
  drv=$(basename "$(readlink -f "$path/device/driver" 2>/dev/null)" 2>/dev/null)
  [ "$drv" = brcmfmac ] && continue
  usb_drv="$usb_drv ${drv:-?}"
done
want_iface=$(cfg capture.interface auto)
cap_en=$(cfg capture.enabled false)
noad=$(journalctl -b -q --no-pager -u kestrel-capture 2>/dev/null | grep -c 'no monitor-capable capture adapter' || true)
echo "  other Wi-Fi adapters:${usb_drv:- none}; capture.interface: ${want_iface:-auto}; capture enabled: $cap_en, service: $cap_on; 'no adapter' lines this boot: ${noad:-0}"
if [ -z "$usb_drv" ]; then
  check 17.4 SKIP "capture finds this device's USB adapter" "no USB Wi-Fi adapter plugged in"
elif [ -n "$want_iface" ] && [ "$want_iface" != auto ]; then
  check 17.4 INFO "capture finds this device's USB adapter" "capture.interface is set, so detection isn't used"
elif [ "$cap_on" = active ] && [ "${noad:-0}" -eq 0 ]; then
  check 17.4 PASS "capture finds this device's USB adapter" "capture running on it,${usb_drv}"
elif [ "$cap_on" = active ]; then
  check 17.4 INFO "capture finds this device's USB adapter" "running now, after $noad 'no adapter' line(s) this boot (plugged in late?)"
elif [ "$cap_en" = true ]; then
  check 17.4 FAIL "capture finds this device's USB adapter" "capture enabled but not running; $noad 'no adapter' line(s) this boot"
else
  check 17.4 INFO "capture finds this device's USB adapter" "capture is off; rerun with it on"
fi
check 17.5 MANUAL "see the checklist" "by hand (capture status names the adapter; capture turns on)"

# ---------------------------------------------------------------- 18. regressions from 1.0.14-beta.3: the guide credits pwnagotchi (#182)
sec "18. regressions from 1.0.14-beta.3: the guide credits pwnagotchi (#182)"
# 18.1: the installed guide's first paragraph, read with the venv's Python as
# the device user. Only yes/no facts are printed (the link targets are not).
gc=$(as_dev "$VENV_PY" -I - <<'PY' 2>&1 | tail -1
import re
from kestrel_pi.userguide import GUIDE_MD
paras = [p.strip() for p in GUIDE_MD.split("\n\n") if p.strip()]
first = paras[1] if len(paras) > 1 and paras[0].startswith("# ") else ""
links = re.findall(r"\[([^\]]+)\]\((https://[^)]+)\)", first)
names = [t for t, _u in links]
print("first=%s links=%d pwn=%s cmp=%s" % (
    first.startswith("Kestrel exists because of"), len(links),
    "pwnagotchi" in names, "What Kestrel does that pwnagotchi doesn't" in names))
PY
)
echo "  $gc"
case "$gc" in
  "first=True links=3 pwn=True cmp=True")
    check 18.1 PASS "the installed guide opens with the pwnagotchi credit and its links" "$gc" ;;
  *) check 18.1 FAIL "the installed guide opens with the pwnagotchi credit and its links" "$gc" ;;
esac
# 18.2 comes from the dashboard section below.
check 18.3 MANUAL "see the checklist" "by hand (the credit on the phone, and its links)"

# ---------------------------------------------------------------- 19. regressions from 1.0.14-beta.2: census: the board family (#177)
sec "19. regressions from 1.0.14-beta.2: census: the board family (#177)"
cp=$LIBDIR/plugins
census_on=$(cfg plugins.census.enabled false)
# The family this board should report, from its device-tree name by the
# census's own prefixes (the 400/500 and Compute Modules share their family's);
# only the family's name is printed.
board_names=("not reported" "Zero 2 W" "Pi 3 family" "Pi 4 family" "Pi 5 family" "another board")
model=$(tr -d '\0' 2>/dev/null </proc/device-tree/model)
case "$model" in
  "") want_board=0 ;;
  "Raspberry Pi Zero 2"*) want_board=1 ;;
  "Raspberry Pi Compute Module 3"*|"Raspberry Pi 3"*) want_board=2 ;;
  "Raspberry Pi Compute Module 4"*|"Raspberry Pi 4"*) want_board=3 ;;
  "Raspberry Pi Compute Module 5"*|"Raspberry Pi 5"*) want_board=4 ;;
  *) want_board=5 ;;
esac
want_name=${board_names[$want_board]}
echo "  this board's family: $want_name"
# 19.1: the installed census is 0.2.0, and its helper has the board families.
c_ver=$(sed -n 's/^ *__version__ = "\([0-9.]*\)".*/\1/p' "$cp/census.py" 2>/dev/null | head -1)
if [ "$c_ver" = "0.2.0" ] && grep -q '^TOKEN_MARKER = b"kb"$' "$cp/_census_proto.py" 2>/dev/null \
    && grep -q '^BOARD_FAMILIES = ' "$cp/_census_proto.py" \
    && grep -q '^def board_family(model):' "$cp/_census_proto.py" \
    && grep -q '^def token_board(token):' "$cp/_census_proto.py" \
    && grep -q '^def device_board(' "$cp/census.py"; then
  check 19.1 PASS "census 0.2.0 is installed and its helper knows the board families" ""
else
  check 19.1 FAIL "census 0.2.0 is installed and its helper knows the board families" "version ${c_ver:-?}, or markers missing in the installed census files"
fi
# 19.2: the installed helper's own answer for this board, run as the device user
# with the venv's Python (as the daemon runs it; the helper needs its packages).
got_board=$(as_dev "$VENV_PY" -I - "$cp/_census_proto.py" <<'PY' 2>&1 | tail -1
import importlib.util, sys
spec = importlib.util.spec_from_file_location("kbc_census_proto", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
try:
    with open("/proc/device-tree/model", "rb") as h:
        print(mod.board_family(h.read(256)))
except OSError:
    print(mod.BOARD_UNKNOWN)
PY
)
case "$got_board" in
  [0-9]|1[0-5])
    got_name=${board_names[$got_board]:-another board}
    if [ "$got_board" = "$want_board" ]; then
      check 19.2 PASS "the census reads this board's family from its device-tree name" "$got_name"
    else
      check 19.2 FAIL "the census reads this board's family from its device-tree name" "census reads $got_name; the name says $want_name"
    fi ;;
  *) check 19.2 FAIL "the census reads this board's family from its device-tree name" "the helper didn't answer: $(printf '%s' "$got_board" | cut -c1-120)" ;;
esac
# 19.3 and 19.4: today's number and the history, read as the device user. The
# number is decoded here and never printed.
cstate=$DEV_HOME/.local/state/kestrel-census
upd_at=$(stat -c %Y "$upd" 2>/dev/null || echo 0)
day_start=$(date -u -d "$(date -u +%F)" +%s)
if [ "$census_on" != true ]; then
  check 19.3 SKIP "today's census number carries this board's family" "census not enabled"
  check 19.4 SKIP "the census history records board counts since the update" "census not enabled"
else
  tb=$(as_dev /usr/bin/python3 -I - "$cstate/day.json" <<'PY' 2>&1 | tail -1
import json, sys, time
try:
    day = json.load(open(sys.argv[1], encoding="utf-8"))
except FileNotFoundError:
    print("missing"); sys.exit(0)
except Exception as exc:
    print("unreadable", type(exc).__name__); sys.exit(0)
if not isinstance(day, dict) or day.get("day") != time.strftime("%Y-%m-%d", time.gmtime()):
    print("not-today"); sys.exit(0)
try:
    t = bytes.fromhex(str(day.get("token") or ""))
except ValueError:
    t = b""
print("none" if len(t) != 8 or t[:2] != b"kb" or t[2] & 1 else "board %d" % (t[2] >> 4))
PY
)
  case "$tb" in
    "board $want_board") check 19.3 PASS "today's census number carries this board's family" "$want_name" ;;
    board\ *) n=${tb#board }
      check 19.3 FAIL "today's census number carries this board's family" "it carries ${board_names[$n]:-another board}; this board is $want_name" ;;
    none)
      if [ "$upd_at" -ge "$day_start" ]; then
        check 19.3 INFO "today's census number carries this board's family" "no board yet: the update was applied this UTC day, so today's number may predate it; rerun after 00:00 UTC"
      else
        check 19.3 FAIL "today's census number carries this board's family" "today's number carries no board"
      fi ;;
    not-today|missing) check 19.3 INFO "today's census number carries this board's family" "no census day started yet today (paused?)" ;;
    *) check 19.3 FAIL "today's census number carries this board's family" "$tb" ;;
  esac
  # 19.4: days after the update's UTC day carry board counts; older days are
  # still in the file, so they survived the daemon's load and save. Counts only.
  hb=$(as_dev /usr/bin/python3 -I - "$cstate/history.json" "$upd_at" "$want_board" <<'PY' 2>&1 | tail -1
import json, sys, time
upd_day = time.strftime("%Y-%m-%d", time.gmtime(int(sys.argv[2]))) if int(sys.argv[2]) else ""
try:
    days = json.load(open(sys.argv[1], encoding="utf-8")).get("days")
except FileNotFoundError:
    print("missing"); sys.exit(0)
except Exception as exc:
    print("unreadable", type(exc).__name__); sys.exit(0)
days = days if isinstance(days, dict) else {}
after = [d for d in days if d > upd_day]
boards = [d for d in after if isinstance(days[d], dict) and isinstance(days[d].get("boards"), dict)]
mine = [d for d in boards if (days[d]["boards"].get(sys.argv[3]) or [0])[0] >= 1]
print("after=%d with=%d mine=%d older=%d" % (len(after), len(boards), len(mine), len(days) - len(after)))
PY
)
  case "$hb" in
    after=0\ *) check 19.4 INFO "the census history records board counts since the update" "no day after the update's yet; ${hb##*older=} older day(s) kept" ;;
    after=*)
      n_after=$(printf '%s' "$hb" | sed -n 's/^after=\([0-9]*\) .*/\1/p')
      n_with=$(printf '%s' "$hb" | sed -n 's/.* with=\([0-9]*\) .*/\1/p')
      n_mine=$(printf '%s' "$hb" | sed -n 's/.* mine=\([0-9]*\) .*/\1/p')
      n_older=$(printf '%s' "$hb" | sed -n 's/.* older=\([0-9]*\)$/\1/p')
      detail="$n_with of $n_after day(s) since carry board counts, this board's family on $n_mine; $n_older older day(s) kept"
      if [ "$n_with" = "$n_after" ]; then
        check 19.4 PASS "the census history records board counts since the update" "$detail"
      else
        check 19.4 FAIL "the census history records board counts since the update" "$detail"
      fi ;;
    missing) check 19.4 INFO "the census history records board counts since the update" "no history.json yet" ;;
    *) check 19.4 FAIL "the census history records board counts since the update" "$hb" ;;
  esac
fi
# 19.5 and 19.6 come from the dashboard section below.
check 19.7 MANUAL "see the checklist" "by hand (the Boards card on the phone)"
check 19.8 MANUAL "see the checklist" "by hand (the desktop census report's board tables)"

# ---------------------------------------------------------------- 20. regressions from 1.0.14-beta.2: agent diagnostics: from-scratch contests (#179)
sec "20. regressions from 1.0.14-beta.2: agent diagnostics: from-scratch contests (#179)"
# 20.1: the shipped diagnostics script's contest pattern takes the optional
# "(from scratch)" a from-scratch candidate's contest line carries.
if grep -qF '( \(from scratch\))? candidate vs active' "$SCRIPTS_DIR/pull-agent-diagnostics.sh" 2>/dev/null; then
  check 20.1 PASS "the installed diagnostics script recognizes a from-scratch contest" ""
else
  check 20.1 FAIL "the installed diagnostics script recognizes a from-scratch contest" "the installed pull-agent-diagnostics.sh is older"
fi
check 20.2 MANUAL "see the checklist" "by hand (a from-scratch row in the diagnostics)"

# ---------------------------------------------------------------- 21. regressions from 1.0.14-beta.1: the learning agent tries other scans (#175)
sec "21. regressions from 1.0.14-beta.1: the learning agent tries other scans (#175)"
since=""
[ -f "$upd" ] && since="@$(stat -c %Y "$upd")"
since_ts=${since#@}
# The agent's first journal line since the update: the journal may not reach
# back to the update, so 21.4 compares only the span it still holds.
if [ -n "$since" ]; then
  jfrom=$(journalctl -q --no-pager -u kestrel-agent -o short-unix --since "$since" 2>/dev/null | head -1 | cut -d' ' -f1)
else
  jfrom=$(journalctl -q --no-pager -b -u kestrel-agent -o short-unix 2>/dev/null | head -1 | cut -d' ' -f1)
fi
# One pass as the device user over the installed agent code, config.toml (read,
# never written: the listen-only case is an in-memory copy), the agent's status,
# its model records and the episode rows logged since the update. Only counts,
# codes and settings come out: no observation, reward or capture detail.
cfg_sum=$(sha256sum "$CONFIG" 2>/dev/null | cut -d' ' -f1)
facts=$(as_dev "$VENV_PY" -I - "${since_ts:-0}" "$AGENT_DIR" "${jfrom:-}" <<'PY' 2>&1
import copy, glob, json, os, re, sys, tomllib
since, agent_dir = float(sys.argv[1] or 0), sys.argv[2]
try:
    jfrom = float(sys.argv[3])
except (IndexError, ValueError):
    jfrom = None            # no agent line in the journal since the update
def put(key, value):
    print("%s=%s" % (key, value))
try:
    from kestrel_pi.agent import controller, explore, policies, spec
except Exception as exc:
    put("import", "failed:%s" % type(exc).__name__)
    sys.exit(0)
put("import", "ok")

def main():
    KEYS = ("explore_rate", "explore_windows", "fresh_every", "stuck_contests", "fresh_timesteps")
    put("defaults", " ".join(str(controller.AGENT_DEFAULTS.get(k)) for k in KEYS))
    with open("/etc/kestrel/config.toml", "rb") as handle:
        cfg = tomllib.load(handle)
    put("overrides", ",".join(k for k in KEYS if k in (cfg.get("agent") or {})) or "none")
    acfg = controller.agent_config(cfg)
    put("effective", "%g %d" % (explore.clamp_rate(acfg.get("explore_rate", 0.05)),
                                explore.clamp_windows(acfg.get("explore_windows", 2))))
    base = policies.BaselinePolicy(dwell_seconds=acfg.get("dwell_seconds", 5)).predict(None)[0]
    allowed = set(explore.allowed_actions(acfg.get("action"), base))
    put("allowed", len(allowed))
    listen = copy.deepcopy(cfg)
    listen.setdefault("agent", {})["action"] = {"transmit_modes": ["passive"]}
    passive = explore.allowed_actions(controller.agent_config(listen).get("action"), base)
    put("passive", "%d %s" % (len(passive), all(spec.decode(a)[2] == "passive" for a in passive)))
    try:
        st = json.load(open(os.path.join(agent_dir, "status.json")))
    except Exception as exc:
        st = None
        put("status", "none" if isinstance(exc, FileNotFoundError) else "unreadable")
    if isinstance(st, dict):
        e = st.get("explore") if isinstance(st.get("explore"), dict) else {}
        local = ((st.get("promotion_tally") or {}).get("local") or {})
        put("status", "policy=%s rate=%s windows=%s allowed=%s tried=%s last_hour=%s" % (
            st.get("policy"), e.get("rate"), e.get("windows"), e.get("allowed"),
            e.get("tried"), e.get("last_hour")))
        put("fresh_tally", "%s/%s" % (local.get("fresh_won"), local.get("fresh_lost"))
            if "fresh_won" in local or "fresh_lost" in local else "none")
    metas = (glob.glob(os.path.join(agent_dir, "model-*.meta.json"))
             + glob.glob(os.path.join(agent_dir, ".candidates", "*", "*", "*.meta.json"))
             + glob.glob(os.path.join(agent_dir, ".remote-staging", "*", "*.meta.json")))
    new = seeded = unsupported = 0
    for path in metas:
        try:
            meta = json.load(open(path))
        except Exception:
            continue
        if "fresh" in meta:
            new += 1
            seeded += bool(meta.get("fresh")) and isinstance(meta.get("seed"), int)
        unsupported += "unsupported_actions" in (meta.get("provenance") or {})
    put("metas", "%d new=%d fresh_seeded=%d unsupported=%d" % (len(metas), new, seeded, unsupported))
    ACT = re.compile(r'"action": (\d+)[,}]')
    TS = re.compile(r'"ts": ([0-9.]+)')
    POL = re.compile(r'"policy": "([a-z]+)"')
    rows = learned = baseline = explored = explored_j = no_p = off_policy = outside = 0
    runs, cur = [], None
    files = sorted(f for f in glob.glob(os.path.join(agent_dir, "episodes", "*.jsonl"))
                   if os.path.getmtime(f) >= since)
    for path in files:
        with open(path, errors="replace") as handle:
            for line in handle:
                ts = TS.search(line)
                if not ts or float(ts.group(1)) < since:
                    continue
                rows += 1
                m = ACT.search(line)
                action = int(m.group(1)) if m else None
                m = POL.search(line)
                policy = m.group(1) if m else ""
                learned += policy == "learned"
                baseline += policy == "baseline"
                if action is not None and action not in allowed:
                    outside += 1
                if '"explore": true' in line:
                    explored += 1
                    explored_j += jfrom is not None and float(ts.group(1)) >= jfrom
                    off_policy += policy != "learned"
                    no_p += '"explore_p": ' not in line
                    if cur is not None and cur[0] == action:
                        cur[1] += 1
                    else:
                        if cur is not None:
                            runs.append(cur[1])
                        cur = [action, 1]
                elif cur is not None:
                    runs.append(cur[1])
                    cur = None
    last = cur[1] if cur is not None else 0
    put("episodes", "rows=%d learned=%d baseline=%d explored=%d explored_j=%d no_p=%d "
        "off_policy=%d outside=%d"
        % (rows, learned, baseline, explored, explored_j, no_p, off_policy, outside))
    put("runs", "n=%d ones=%d twos=%d longer=%d open=%d" % (
        len(runs) + (cur is not None), runs.count(1), runs.count(2),
        sum(1 for r in runs + [last] if r > 2), last))

try:
    main()
except Exception as exc:          # a broken config or record: say so, and stop
    put("error", type(exc).__name__)
PY
)
cfg_after=$(sha256sum "$CONFIG" 2>/dev/null | cut -d' ' -f1)
printf '%s\n' "$facts" | sed 's/^/  /'
fact() { printf '%s\n' "$facts" | sed -n "s/^$1=//p" | head -1; }
num() { printf '%s\n' "$1" | sed -n "s/.*\\b$2=\\([0-9]*\\).*/\\1/p"; }
ast=$(fact status)
apol=$(printf '%s' "$ast" | sed -n 's/.*policy=\([a-z]*\).*/\1/p')
echo "agent policy (status): ${apol:-?}; configured: $(cfg agent.policy baseline)"
ep=$(fact episodes); rn=$(fact runs)
ep_rows=$(num "$ep" rows); ep_learned=$(num "$ep" learned); ep_base=$(num "$ep" baseline)
ep_exp=$(num "$ep" explored); ep_expj=$(num "$ep" explored_j); ep_nop=$(num "$ep" no_p); ep_off=$(num "$ep" off_policy)
ep_out=$(num "$ep" outside)
rn_n=$(num "$rn" n); rn_ones=$(num "$rn" ones); rn_twos=$(num "$rn" twos)
rn_long=$(num "$rn" longer)
ferr=$(fact error)
if [ -n "$ferr" ]; then
  check 21.1 FAIL "the explorer is installed and the agent reports exploring at its defaults" "couldn't read the agent's code, settings or logs: $ferr"
elif [ "$(fact import)" != ok ]; then
  check 21.1 FAIL "the explorer is installed and the agent reports exploring at its defaults" "agent code: $(fact import)$pkg_note"
elif ! pkg_has agent/explore.py 'class Explorer:'; then
  check 21.1 FAIL "the explorer is installed and the agent reports exploring at its defaults" "agent/explore.py missing$pkg_note"
elif [ "$(fact defaults)" != "0.05 2 4 3 0" ] || [ "$(fact effective)" != "0.05 2" ]; then
  check 21.1 INFO "the explorer is installed and the agent reports exploring at its defaults" "code defaults $(fact defaults), in effect $(fact effective) (set in config.toml: $(fact overrides))"
else
  case "$ast" in
    *"rate=0.05 windows=2 allowed=$(fact allowed) "*)
      check 21.1 PASS "the explorer is installed and the agent reports exploring at its defaults" "5%, 2 windows, $(fact allowed) scans allowed" ;;
    none|unreadable|*"rate=None"*)
      check 21.1 INFO "the explorer is installed and the agent reports exploring at its defaults" "installed; the agent hasn't written its exploring status (status: ${ast:-none})" ;;
    *) check 21.1 FAIL "the explorer is installed and the agent reports exploring at its defaults" "status: $ast; expected allowed=$(fact allowed)" ;;
  esac
fi
if [ "${ep_learned:-0}" -eq 0 ]; then
  check 21.2 SKIP "exploring windows are logged, with their chance, in runs of two" "no learned-policy window since the update (policy: ${apol:-?})"
elif [ "${ep_exp:-0}" -eq 0 ]; then
  check 21.2 INFO "exploring windows are logged, with their chance, in runs of two" "none yet in $ep_learned learned window(s)"
elif [ "${ep_nop:-0}" -gt 0 ] || [ "${rn_long:-0}" -gt 0 ]; then
  check 21.2 FAIL "exploring windows are logged, with their chance, in runs of two" "$ep_exp exploring window(s), $ep_nop without a chance; runs: $rn"
elif [ "${rn_twos:-0}" -ge "${rn_ones:-0}" ]; then
  check 21.2 PASS "exploring windows are logged, with their chance, in runs of two" "$ep_exp exploring window(s) in $rn_n run(s): $rn_twos of two, $rn_ones of one"
else
  check 21.2 INFO "exploring windows are logged, with their chance, in runs of two" "more single windows than pairs (a restart or policy change cuts a run short): $rn"
fi
if [ "${ep_rows:-0}" -eq 0 ]; then
  check 21.3 SKIP "no window outside the learned policy is marked as exploring" "no window logged since the update"
elif [ "${ep_off:-0}" -eq 0 ]; then
  check 21.3 PASS "no window outside the learned policy is marked as exploring" "$ep_base scripted-sweep window(s), none exploring"
else
  check 21.3 FAIL "no window outside the learned policy is marked as exploring" "$ep_off exploring window(s) outside the learned policy"
fi
alog=$work/agent-since.log
if [ -n "$since" ]; then
  journalctl -q --no-pager -u kestrel-agent --since "$since" >"$alog" 2>/dev/null
else
  journalctl -q --no-pager -b -u kestrel-agent >"$alog" 2>/dev/null
fi
# The agent logs a line for every exploring window (both of a run of two), so
# the lines are compared with the exploring windows logged since the journal's
# first agent line. The window in progress has its line but no row yet.
trying=$(grep -c 'explore: trying ' "$alog" || true)
jspan="since the update"
[ -n "$jfrom" ] && [ "${jfrom%.*}" -gt "${since_ts:-0}" ] \
  && jspan="since $(date -u -d "@${jfrom%.*}" +%FT%TZ)"
echo "  journal $jspan: $trying 'explore: trying' line(s), ${ep_expj:-0} exploring window(s) logged"
grep 'explore: trying ' "$alog" | tail -3 | jscrub
gap=$(( ${trying:-0} - ${ep_expj:-0} )); [ "$gap" -lt 0 ] && gap=$(( -gap ))
slack=$(( ${ep_expj:-0} / 20 )); [ "$slack" -lt 2 ] && slack=2
if [ "${ep_expj:-0}" -eq 0 ] && [ "${trying:-0}" -eq 0 ]; then
  check 21.4 SKIP "the journal has one 'explore: trying' line per exploring window" "no exploring window $jspan"
elif [ "${trying:-0}" -eq 0 ]; then
  check 21.4 FAIL "the journal has one 'explore: trying' line per exploring window" "${ep_expj} exploring window(s) $jspan, no line"
elif [ "$gap" -le "$slack" ]; then
  check 21.4 PASS "the journal has one 'explore: trying' line per exploring window" "$trying line(s), ${ep_expj:-0} window(s) $jspan"
elif [ "${trying:-0}" -gt "${ep_expj:-0}" ]; then
  check 21.4 INFO "the journal has one 'explore: trying' line per exploring window" "$trying line(s), ${ep_expj:-0} window(s) $jspan (a capture stop mid-window logs a line without a row)"
else
  check 21.4 INFO "the journal has one 'explore: trying' line per exploring window" "$trying line(s), ${ep_expj:-0} window(s) $jspan (fewer lines than windows: journald may have dropped some)"
fi
# 21.5 comes from the dashboard section below.
check 21.6 MANUAL "see the checklist" "by hand (the Exploring row on the phone over a day or two)"
check 21.7 MANUAL "see the checklist" "by hand, optional (explore_rate = 0 turns it off)"

# ---------------------------------------------------------------- 22. regressions from 1.0.14-beta.1: training from scratch now and then (#175)
sec "22. regressions from 1.0.14-beta.1: training from scratch now and then (#175)"
if [ "$(fact import)" = ok ] && [ "$(fact defaults)" = "0.05 2 4 3 0" ] \
    && pkg_has agent/train.py '"--seed"' && pkg_has agent/train.py '"--no-warm-start"'; then
  case ",$(fact overrides)," in
    *,fresh_every,*|*,stuck_contests,*|*,fresh_timesteps,*)
      check 22.1 INFO "from-scratch settings at their defaults; the trainer takes --seed and --no-warm-start" "set in config.toml: $(fact overrides)" ;;
    *) check 22.1 PASS "from-scratch settings at their defaults; the trainer takes --seed and --no-warm-start" "fresh_every 4, stuck_contests 3, fresh_timesteps 0" ;;
  esac
else
  check 22.1 FAIL "from-scratch settings at their defaults; the trainer takes --seed and --no-warm-start" "defaults $(fact defaults)$pkg_note"
fi
runs=$(grep -c ' training finished (' "$alog" || true)
fresh=$(grep -c ' training from scratch (' "$alog" || true)
echo "  since the update: $runs on-device run(s), $fresh from scratch"
grep ' training from scratch (' "$alog" | tail -3 | jscrub
if [ "${fresh:-0}" -ge 1 ]; then
  check 22.2 PASS "a run from scratch comes at least every 4th run" "$fresh of $runs run(s) from scratch"
elif [ "${runs:-0}" -lt 4 ]; then
  check 22.2 INFO "a run from scratch comes at least every 4th run" "$runs run(s) so far; none from scratch yet"
else
  check 22.2 FAIL "a run from scratch comes at least every 4th run" "$runs run(s), none from scratch"
fi
judged=$(grep -c ' candidate vs active (' "$alog" || true)
agreed=$(grep ' candidate vs active (' "$alog" | grep -c 'same choice as the active model on [0-9]*% of rows' || true)
scratch=$(grep -c ' (from scratch) candidate vs active (' "$alog" || true)
echo "  contests since the update: $judged; with the agreement figure: $agreed; from scratch: $scratch"
grep ' candidate vs active (' "$alog" | tail -3 | jscrub
if [ "${judged:-0}" -eq 0 ]; then
  check 22.3 SKIP "contests say how often the candidate chose like the active model" "no contest since the update"
elif [ "$agreed" -eq "$judged" ] && { [ "${fresh:-0}" -eq 0 ] || [ "${scratch:-0}" -ge 1 ]; }; then
  check 22.3 PASS "contests say how often the candidate chose like the active model" "$agreed of $judged; $scratch marked from scratch"
elif [ "${agreed:-0}" -ge 1 ]; then
  check 22.3 INFO "contests say how often the candidate chose like the active model" "$agreed of $judged (a contest with no active model has no figure); $scratch marked from scratch"
else
  check 22.3 FAIL "contests say how often the candidate chose like the active model" "none of $judged"
fi
mt=$(fact metas)
if pkg_has agent/train.py '"fresh": not warm_start' && pkg_has agent/train.py '"seed": int(seed) if seed is not None else None'; then
  check 22.4 PASS "a model trained from scratch records that, with its seed" "trainer records both; model records here: $mt"
else
  check 22.4 FAIL "a model trained from scratch records that, with its seed" "markers missing$pkg_note"
fi
# 22.5 comes from the dashboard section below.
check 22.6 MANUAL "see the checklist" "by hand (train-now --fresh and a plain train-now)"
check 22.7 MANUAL "see the checklist" "by hand (Last contest's agreement after a day or two)"

# ---------------------------------------------------------------- 23. regressions from 1.0.14-beta.1: untried scans aren't taken on trust (#175)
sec "23. regressions from 1.0.14-beta.1: untried scans aren't taken on trust (#175)"
if pkg_has agent/train.py 'def _cautious_floor(per_action_mean, min_support):' \
    && pkg_has agent/train.py 'min_support=min_samples'; then
  check 23.1 PASS "a scan with under 8 logged windows is scored at the weakest well-tried scan's mean" ""
else
  check 23.1 FAIL "a scan with under 8 logged windows is scored at the weakest well-tried scan's mean" "markers missing$pkg_note"
fi
case "$mt" in
  *" new=0 "*) check 23.2 INFO "a model trained since the update lists the scans it had too little data on" "no model from this release kept to look at (a losing candidate is deleted): $mt" ;;
  *" unsupported=0") check 23.2 FAIL "a model trained since the update lists the scans it had too little data on" "$mt" ;;
  *unsupported=*) check 23.2 PASS "a model trained since the update lists the scans it had too little data on" "$mt" ;;
  *) check 23.2 INFO "a model trained since the update lists the scans it had too little data on" "${mt:-no answer}" ;;
esac

# ---------------------------------------------------------------- 24. regressions from 1.0.14-beta.1: scan limits apply to every agent scan (#175)
sec "24. regressions from 1.0.14-beta.1: scan limits apply to every agent scan (#175)"
if pkg_has agent/controller.py 'action = explore_mod.nearest_allowed(wanted, self._action_set)'; then
  check 24.1 PASS "every scan the agent runs is mapped into the [agent.action] lists" ""
else
  check 24.1 FAIL "every scan the agent runs is mapped into the [agent.action] lists" "marker missing$pkg_note"
fi
if [ -z "$cfg_sum" ] || [ "$cfg_sum" != "$cfg_after" ]; then
  check 24.2 FAIL "listen-only lists allow only the 16 listen-only scans; config.toml unchanged" "config.toml checksum changed or unreadable"
elif [ "$(fact passive)" = "16 True" ]; then
  check 24.2 PASS "listen-only lists allow only the 16 listen-only scans; config.toml unchanged" "an in-memory copy; config.toml checksum unchanged"
else
  check 24.2 FAIL "listen-only lists allow only the 16 listen-only scans; config.toml unchanged" "allowed: $(fact passive)${ferr:+ (error: $ferr)}"
fi
if [ "${ep_rows:-0}" -eq 0 ]; then
  check 24.3 SKIP "every window logged since the update ran an allowed scan" "no window logged since the update"
elif [ "${ep_out:-0}" -eq 0 ]; then
  check 24.3 PASS "every window logged since the update ran an allowed scan" "$ep_rows window(s), $(fact allowed) scans allowed"
else
  check 24.3 FAIL "every window logged since the update ran an allowed scan" "$ep_out of $ep_rows outside the lists"
fi
check 24.4 MANUAL "see the checklist" "by hand, optional (listen-only lists on the device)"

# ---------------------------------------------------------------- 25. regressions from 1.0.14-beta.1: GPS: captures tagged only with a current location (#174)
sec "25. regressions from 1.0.14-beta.1: GPS: captures tagged only with a current location (#174)"
echo "gps: enabled=$(cfg plugins.gps.enabled false)"
if grep -q 'FIX_MAX_AGE_S = SIGNAL_STALE_S' "$LIBDIR/plugins/gps.py" 2>/dev/null \
    && grep -q 'time.monotonic() - taken > FIX_MAX_AGE_S' "$LIBDIR/plugins/gps.py" 2>/dev/null \
    && grep -q 'if not self._fix or self._mode < 2:' "$LIBDIR/plugins/gps.py" 2>/dev/null; then
  check 25.1 PASS "gps stops sharing its position once the fix is lost or over 30 s old" ""
else
  check 25.1 FAIL "gps stops sharing its position once the fix is lost or over 30 s old" "markers missing"
fi
check 25.2 MANUAL "see the checklist" "by hand (lose the fix while capturing)"

# ---------------------------------------------------------------- 26. regressions from 1.0.14-beta.1: the user guide (#175)
sec "26. regressions from 1.0.14-beta.1: the user guide (#175)"
# 26.1 comes from the dashboard section below.
check 26.2 MANUAL "see the checklist" "by hand (What's new reads normally)"

# ---------------------------------------------------------------- 27. regressions from 1.0.13: captured networks search (#167)
sec "27. regressions from 1.0.13: captured networks search (#167)"
# 27.1: the by-AP search matches BSSIDs only for a MAC-shaped query. Code marker only.
if pkg_has web.py 'def _mac_query(query):' && pkg_has web.py 'mac_needle = _mac_query(query)'; then
  check 27.1 PASS "a by-AP search matches BSSIDs only when it looks like one" ""
else
  check 27.1 FAIL "a by-AP search matches BSSIDs only when it looks like one" "markers missing$pkg_note"
fi
# 27.2 comes from the dashboard section below.
check 27.3 MANUAL "see the checklist" "by hand (a name search and a pasted BSSID on the phone)"

# ---------------------------------------------------------------- 28. regressions from 1.0.13: the agent's coverage figure (#169)
sec "28. regressions from 1.0.13: the agent's coverage figure (#169)"
if pkg_has agent/env.py 'if event is not None and event.bssid and not event.apless:'; then
  check 28.1 PASS "the agent's coverage figure skips AP-less handshakes" ""
else
  check 28.1 FAIL "the agent's coverage figure skips AP-less handshakes" "marker missing$pkg_note"
fi

# ---------------------------------------------------------------- 29. regressions from 1.0.13: recovered passphrases matched by network (#161)
sec "29. regressions from 1.0.13: recovered passphrases matched by network (#161)"
# 29.1: the installed package reads the client and the AP-less bit from each
# hashline and matches a recovered passphrase by network, and the dashboard's
# count and the map use that match. Code markers only; no capture is read.
if pkg_has capture.py '_APLESS_BIT = 0x10' \
    && pkg_has capture.py 'def handshake_keys(self):' \
    && pkg_has recovered.py 'def match_records(records, keys):' \
    && pkg_has recovered.py 'def capture_matches(self, capture):' \
    && pkg_has daemon.py 'recovered_bssids(self.capture)' \
    && grep -q 'recovered_bssids(self.context.capture)' "$LIBDIR/plugins/map.py" 2>/dev/null; then
  check 29.1 PASS "recovered passphrases are matched by network (package, dashboard count, map)" ""
else
  check 29.1 FAIL "recovered passphrases are matched by network (package, dashboard count, map)" "markers missing$pkg_note"
fi
# 29.2 comes from the dashboard section below.
check 29.3 MANUAL "see the checklist" "by hand (a recovered result for a phone-answered capture)"
check 29.4 MANUAL "see the checklist" "by hand (earlier imports, and a new import keeping the client)"

# ---------------------------------------------------------------- 30. regressions from 1.0.13: rogue addresses aren't access points (#162)
sec "30. regressions from 1.0.13: rogue addresses aren't access points (#162)"
# 30.1: the installed package leaves rogue addresses out of the access-point
# counts and locations, and the map doesn't draw them. Code markers only.
if pkg_has capture.py 'def apless_addresses(self):' \
    && pkg_has capture.py 'bssids -= self.apless_addresses()' \
    && pkg_has web.py 'Not an access point' \
    && grep -q 'rogue = self.context.capture.apless_addresses()' "$LIBDIR/plugins/map.py" 2>/dev/null; then
  check 30.1 PASS "rogue addresses are left out of the access-point counts, locations and the map" ""
else
  check 30.1 FAIL "rogue addresses are left out of the access-point counts, locations and the map" "markers missing$pkg_note"
fi
# 30.2 comes from the dashboard section below.
check 30.3 MANUAL "see the checklist" "by hand (rogue address rows, the map and the e-ink AP count)"

# ---------------------------------------------------------------- 31. regressions from 1.0.13: wigle skips AP-less handshakes (#163)
sec "31. regressions from 1.0.13: wigle skips AP-less handshakes (#163)"
if grep -q 'if getattr(event, "apless", False):' "$LIBDIR/plugins/wigle.py" 2>/dev/null; then
  check 31.1 PASS "the installed wigle skips AP-less handshakes" ""
else
  check 31.1 FAIL "the installed wigle skips AP-less handshakes" "marker missing"
fi

# ---------------------------------------------------------------- 32. regressions from 1.0.13: census: a fresh socket after the tether reconnects (#156)
sec "32. regressions from 1.0.13: census: a fresh socket after the tether reconnects (#156)"
census_on=$(cfg plugins.census.enabled false)
census_tether=$(cfg plugins.census.tether_only true)
echo "census: enabled=$census_on tether_only=$census_tether"
# 32.1: the installed census checks its socket's binding before every send, and
# opens a fresh socket at the start of a cycle when the tether has reconnected.
if grep -q 'def bound(self):' "$LIBDIR/plugins/_census_dht.py" 2>/dev/null \
    && grep -q 'if not self.bound():' "$LIBDIR/plugins/_census_dht.py" 2>/dev/null \
    && grep -q 'the tether reconnected; opening a fresh socket' "$LIBDIR/plugins/census.py" 2>/dev/null; then
  check 32.1 PASS "the census checks its socket's binding and reopens it after a reconnect" ""
else
  check 32.1 FAIL "the census checks its socket's binding and reopens it after a reconnect" "the installed census is older"
fi
if [ "$census_on" != true ]; then
  check 32.2 SKIP "the census socket is bound to the tether" "census not enabled"
else
  # 32.2: with tether_only, the daemon's census socket is bound to the tether.
  # Counts only: no socket address is printed.
  dpid=$(systemctl show -p MainPID --value kestrel-daemon.service 2>/dev/null)
  # A Bluetooth PAN link has no carrier state, so a working tether reads
  # "unknown": count it as up when the interface itself is up (IFF_UP).
  tether_up=$(cat /sys/class/net/bnep0/operstate 2>/dev/null || echo absent)
  tether_flags=$(cat /sys/class/net/bnep0/flags 2>/dev/null || echo 0)
  if [ "$tether_up" = unknown ] && [ $((tether_flags & 1)) -eq 1 ]; then
    tether_up=up
  fi
  # The kernel's own answer: each of the daemon's UDP sockets, by the interface
  # it's bound to (names and counts only). A copy of each descriptor is asked and
  # closed at once (pidfd_getfd, as root); the daemon's sockets are untouched. Not
  # ss: without the udp_diag module it reads /proc/net/udp, which never shows the
  # interface, so a bound socket looks unbound there.
  socks=$(/usr/bin/python3 -I - "${dpid:-0}" <<'PY' 2>/dev/null
import collections, ctypes, os, socket, sys
pid = int(sys.argv[1])
try:
    pidfd = os.pidfd_open(pid)
except (OSError, AttributeError, ValueError) as exc:
    print("unknown(%s)" % type(exc).__name__)
    sys.exit(0)
libc = ctypes.CDLL(None, use_errno=True)
counts = collections.Counter()
for name in os.listdir("/proc/%d/fd" % pid):
    try:
        if not os.readlink("/proc/%d/fd/%s" % (pid, name)).startswith("socket:"):
            continue
    except OSError:
        continue
    dup = libc.syscall(438, pidfd, int(name), 0)   # pidfd_getfd
    if dup < 0:
        counts["not-inspected"] += 1
        continue
    s = socket.socket(fileno=dup)
    try:
        if s.family == socket.AF_INET and s.type == socket.SOCK_DGRAM:
            dev = s.getsockopt(socket.SOL_SOCKET, 25, 16).rstrip(b"\0").decode()
            counts[dev or "any"] += 1
    finally:
        s.close()
print(" ".join("%s=%d" % kv for kv in sorted(counts.items())))
PY
)
  bound=$(printf '%s\n' "$socks" | grep -oE '(^| )bnep0=[0-9]+' | cut -d= -f2)
  # Why, when it isn't: the sockets above, when this daemon started, and the
  # census's own pause and failure lines from this daemon process (time and
  # message only; the census logs no addresses).
  if [ "$census_tether" = true ]; then
    echo "  daemon started: $(systemctl show -p ActiveEnterTimestamp --value kestrel-daemon.service 2>/dev/null)"
    echo "  daemon UDP sockets by interface: ${socks:-none}"
    echo "  bnep0: $tether_up"
    clog=$(journalctl -q --no-pager -o short-iso _PID="${dpid:-0}" 2>/dev/null \
      | grep -E 'census (paused|cycle failed)|census: (the link went down|the tether reconnected|couldn.t write slot|entry missing)' \
      | sed -E 's/^([^ ]+) [^ ]+ [^:]+: /\1 /')
    echo "  census pauses, failures and reconnects since the daemon started: $(printf '%s' "$clog" | grep -c . || true)"
    printf '%s\n' "$clog" | grep . | tail -8 | jscrub
  fi
  # When the tether last came up (NetworkManager's activation line; the time
  # only) and when the census last reported (its status file, read as the
  # device user), so a socket from before a reconnect isn't judged as unbound.
  # NetworkManager names a Bluetooth device by its address, not bnep0, so the
  # line is matched by that shape; only the leading timestamp is kept.
  tether_since=$(journalctl -q --no-pager -o short-unix -u NetworkManager --since "-3 days" 2>/dev/null \
    | grep -E 'device \((bnep0|([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\): Activation: successful' \
    | tail -1 | cut -d. -f1)
  census_wrote=$(as_dev /usr/bin/python3 -I -c 'import json, sys
try:
    d = json.load(open(sys.argv[1]))
    print(int(max(float((d.get(k) or {}).get("at") or 0) for k in ("write", "read"))) or "")
except Exception:
    pass' "$DEV_HOME/.local/state/kestrel-census/status.json" 2>/dev/null)
  echo "  tether up since: ${tether_since:-unknown}  census last push or read: ${census_wrote:-unknown} (epoch seconds)"
  if [ "$census_tether" != true ]; then
    check 32.2 SKIP "the census socket is bound to the tether" "tether_only is off"
  elif [ "$tether_up" != up ]; then
    check 32.2 SKIP "the census socket is bound to the tether" "bnep0 is $tether_up"
  elif [ "${socks#unknown}" != "$socks" ]; then
    check 32.2 INFO "the census socket is bound to the tether" "can't read the daemon's sockets: $socks"
  elif [ "${bound:-0}" -ge 1 ]; then
    check 32.2 PASS "the census socket is bound to the tether" "$bound daemon UDP socket(s) on bnep0"
  elif [ -n "$tether_since" ] && [ -n "$census_wrote" ] && [ "$tether_since" -gt "$census_wrote" ]; then
    # A socket from before the tether came back: the census sends nothing on
    # it and opens a fresh one at its next cycle, so judge it then.
    check 32.2 INFO "the census socket is bound to the tether" "the tether came back $(( $(date +%s) - tether_since ))s ago, after the census's last push or read ($(( $(date +%s) - census_wrote ))s ago); rerun after its next cycle"
  else
    check 32.2 FAIL "the census socket is bound to the tether" "no daemon UDP socket on bnep0 (see the sockets and census lines above)"
  fi
fi
check 32.3 MANUAL "see the checklist" "by hand (the tether off and on, then this check again)"

# ---------------------------------------------------------------- 33. regressions from 1.0.13: map: Last 24 hours and Reset view (#154)
sec "33. regressions from 1.0.13: map: Last 24 hours and Reset view (#154)"
# 33.1 and 33.2 come from the dashboard section below.
check 33.3 MANUAL "see the checklist" "by hand (the map's filters and Reset view on the phone)"

# ---------------------------------------------------------------- 34. regressions from 1.0.13: plugins page: View buttons (#155)
sec "34. regressions from 1.0.13: plugins page: View buttons (#155)"
# 34.1 comes from the dashboard section below.

# ---------------------------------------------------------------- 35. regressions from 1.0.13: privileged helpers (#145)
sec "35. regressions from 1.0.13: privileged helpers (#145)"
# 35.1 and 35.2 are in the config tests below; 35.3 comes from the dashboard.
# 35.4: trigger files root drops for the device user's processes are made as
# that user: regular files it owns, never links. Metadata only, read as the
# device user, and the files are often already consumed (then nothing to see).
rt_dir=$(cfg plugins.remote-train.agent_dir /var/lib/kestrel/agent)
dev_uid=$(id -u "$DEV_USER" 2>/dev/null)
trig=""
trig_bad=""
for f in "$AGENT_DIR/train-request" "$rt_dir/.remote-train-now"; do
  meta=$(as_dev find -P "$f" -maxdepth 0 -printf '%y %U %n' 2>/dev/null)
  [ -n "$meta" ] || continue
  read -r t_type t_uid t_links <<<"$meta"
  if [ "$t_type" = f ] && [ "$t_uid" = "$dev_uid" ] && [ "$t_links" = 1 ]; then
    trig="$trig ${f##*/}: a regular file of the device user's;"
  else
    trig_bad="$trig_bad ${f##*/}: type $t_type, uid $t_uid, links $t_links;"
  fi
done
if [ -n "$trig_bad" ]; then
  check 35.4 FAIL "trigger files are regular files owned by the device user" "$trig_bad"
elif [ -n "$trig" ]; then
  check 35.4 PASS "trigger files are regular files owned by the device user" "$trig"
else
  check 35.4 INFO "trigger files are regular files owned by the device user" "none present now (they go once picked up); see 35.6"
fi
# 35.5: the login helper's shared failure count lives in a root-only folder.
if [ -e /run/kestrel-auth ] || [ -L /run/kestrel-auth ]; then
  ad=$(stat -c '%F %a %U' /run/kestrel-auth 2>/dev/null)
  af=$(stat -c '%F %a %U' /run/kestrel-auth/fails.json 2>/dev/null)
  if [ "$ad" = "directory 700 root" ] && { [ -z "$af" ] || [ "$af" = "regular file 600 root" ]; }; then
    check 35.5 PASS "the login helper's state folder is root-only" "folder: $ad; fails.json: ${af:-none}"
  else
    check 35.5 FAIL "the login helper's state folder is root-only" "folder: $ad; fails.json: ${af:-none}"
  fi
else
  check 35.5 INFO "the login helper's state folder is root-only" "not made yet (no failed sign-in since boot)"
fi
check 35.6 MANUAL "see the checklist" "by hand (train-now and remote-train now still work)"
check 35.7 MANUAL "see the checklist" "by hand (a root-only setting from the terminal)"
check 35.8 MANUAL "see the checklist" "by hand (beta updates switched from the terminal)"

# ---------------------------------------------------------------- 36. regressions from 1.0.13: the dashboard: sign-in and limits (#146)
sec "36. regressions from 1.0.13: the dashboard: sign-in and limits (#146)"
# 36.1: the daemon's unit and its running process.
d_pt=$(systemctl show -p PrivateTmp --value kestrel-daemon.service 2>/dev/null)
d_nf=$(systemctl show -p LimitNOFILE --value kestrel-daemon.service 2>/dev/null)
d_pid=$(systemctl show -p MainPID --value kestrel-daemon.service 2>/dev/null)
d_run=$(awk '/^Max open files/ {print $4}' "/proc/${d_pid:-0}/limits" 2>/dev/null)
if [ "$d_pt" = yes ] && [ "$d_nf" = 4096 ] && [ "$d_run" = 4096 ]; then
  check 36.1 PASS "the daemon runs with PrivateTmp and LimitNOFILE=4096" "unit and running process"
else
  check 36.1 FAIL "the daemon runs with PrivateTmp and LimitNOFILE=4096" "PrivateTmp=$d_pt LimitNOFILE=$d_nf running=${d_run:-?}"
fi
# 36.2-36.4 come from the dashboard section below (36.4 runs last).
check 36.5 MANUAL "see the checklist" "by hand (the sign-in page's wait message)"
check 36.6 MANUAL "see the checklist" "by hand (a potfile import and its limit)"
check 36.7 MANUAL "see the checklist" "by hand (What's new reads normally)"

# ---------------------------------------------------------------- 37. regressions from 1.0.13: updates (#140, #148)
sec "37. regressions from 1.0.13: updates (#140, #148)"
eng=$LIBDIR/update-apply
if grep -q '^class _Redirects(urllib.request.HTTPRedirectHandler):' "$eng" 2>/dev/null \
    && grep -q '^MAX_REDIRECTS = 5$' "$eng" && grep -q 'raise Refused("the release server redirected to a non-https address")' "$eng" \
    && grep -q 'out.remove_header("Authorization")' "$eng" && grep -q '_OPENER.open(req, timeout=timeout)' "$eng"; then
  check 37.1 PASS "the update engine follows https redirects only, at most five, token kept on the host" ""
else
  check 37.1 FAIL "the update engine follows https redirects only, at most five, token kept on the host" "markers missing in $eng"
fi
if grep -qF 'GIT_CONFIG_KEY_1="http.followRedirects" GIT_CONFIG_VALUE_1="false"' "$CLI" 2>/dev/null \
    && grep -qF 'GIT_CONFIG_COUNT=2' "$CLI"; then
  check 37.2 PASS "the CLI's token clone follows no redirect" ""
else
  check 37.2 FAIL "the CLI's token clone follows no redirect" "markers missing in $CLI"
fi
check 37.3 MANUAL "see the checklist" "by hand (a private-repo update, if you use one)"

# ---------------------------------------------------------------- 38. regressions from 1.0.13: census (#141, #147)
sec "38. regressions from 1.0.13: census (#141, #147)"
# 38.1 comes from the dashboard section below.
cp=$LIBDIR/plugins
if grep -q '^DAY_ENTRIES = SLOTS \* MAX_ENTRIES \* (ALTERNATES + 1)$' "$cp/_census_proto.py" 2>/dev/null \
    && grep -q '^SLOTS = 64$' "$cp/_census_proto.py" && grep -q '^ALTERNATES = 3$' "$cp/_census_proto.py" \
    && grep -q '^MAX_ENTRIES = 49 ' "$cp/_census_proto.py" \
    && grep -q '^def union(values, day, bits=POW_BITS, limit=MAX_ENTRIES):' "$cp/_census_proto.py" \
    && grep -q 'len(rows) >= proto.DAY_ENTRIES' "$cp/census.py" \
    && grep -q 'def _take(data, src, pending, results):' "$cp/_census_dht.py"; then
  check 38.2 PASS "census reads keep at most a slot's worth per slot and 12,544 a day" "and malformed replies are set aside"
else
  check 38.2 FAIL "census reads keep at most a slot's worth per slot and 12,544 a day" "markers missing in the installed census files"
fi
# 38.3: the saved census state holds no more than a full census for any day.
# Counts only, read as the device user.
seen=$(as_dev /usr/bin/python3 -I - "$DEV_HOME/.local/state/kestrel-census/seen.json" <<'PY' 2>&1 | tail -1
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except FileNotFoundError:
    print("missing"); sys.exit(0)
except Exception as exc:
    print("unreadable", type(exc).__name__); sys.exit(0)
days = data.get("days") if isinstance(data, dict) else None
counts = [len((d or {}).get("entries") or {}) for d in (days or {}).values() if isinstance(d, dict)]
over = sum(int((d or {}).get("over") or 0) for d in (days or {}).values() if isinstance(d, dict))
print("days %d, most in a day %d, not counted %d" % (len(counts), max(counts or [0]), over))
PY
)
case "$seen" in
  missing) check 38.3 SKIP "no census day holds more than 12,544 entries" "no seen.json (census never read)" ;;
  days\ *)
    most=$(printf '%s' "$seen" | sed -n 's/.*most in a day \([0-9]*\).*/\1/p')
    if [ "${most:-0}" -le 12544 ]; then
      check 38.3 PASS "no census day holds more than 12,544 entries" "$seen"
    else
      check 38.3 FAIL "no census day holds more than 12,544 entries" "$seen"
    fi ;;
  *) check 38.3 FAIL "no census day holds more than 12,544 entries" "$seen" ;;
esac
check 38.4 MANUAL "see the checklist" "by hand (the Census page after a daemon restart)"

# ---------------------------------------------------------------- 39. regressions from 1.0.13: plugin pages (#142-#144)
sec "39. regressions from 1.0.13: plugin pages (#142-#144)"
# 39.1 comes from the dashboard section below.
check 39.2 MANUAL "see the checklist" "by hand (each plugin page's links on the phone)"
check 40.1 MANUAL "see the checklist" "by hand, optional (a build with your own password hash)"

since=""
[ -f "$upd" ] && since="@$(stat -c %Y "$upd")"
# ---------------------------------------------------------------- 41. regressions from 1.0.12: remote-train 0.2.0 (#129)
sec "41. regressions from 1.0.12: remote-train 0.2.0: an unreachable host, and the remote-training service (#129)"
rt=$LIBDIR/plugins/remote-train.py
rt_ver=$(sed -n 's/^ *__version__ = "\([0-9.]*\)".*/\1/p' "$rt" 2>/dev/null | head -1)
if [ "$rt_ver" = "0.2.0" ] && grep -q '^ *__provides__ = ("remote-training",)' "$rt" \
    && grep -q 'def provide_remote_training' "$rt"; then
  check 41.1 PASS "remote-train 0.2.0 is installed and provides remote-training" ""
else
  check 41.1 FAIL "remote-train 0.2.0 is installed and provides remote-training" "version ${rt_ver:-?}"
fi
# 41.2: the last contact and last model survive a restart, in a status file in
# the agent's own folder (read as the device user; ages only, no host).
if [ "$(cfg plugins.remote-train.enabled false)" != true ]; then
  check 41.2 SKIP "remote-train keeps its last contact and model in remote-status.json" "remote-train not enabled"
else
  rs=$(as_dev /usr/bin/python3 -I - "$AGENT_DIR/.remote-staging/remote-status.json" <<'PY' 2>&1
import json, os, stat, sys, time
path = sys.argv[1]
try:
    st = os.lstat(path)
    data = json.load(open(path, encoding="utf-8"))
except FileNotFoundError:
    print("missing"); sys.exit(0)
except Exception as exc:
    print("unreadable", type(exc).__name__); sys.exit(0)
def age(v):
    return "never" if not isinstance(v, (int, float)) else "%dh ago" % ((time.time() - v) // 3600)
print("ok" if stat.S_ISREG(st.st_mode) and isinstance(data, dict) else "bad",
      "last contact %s, last model %s (%s)" % (age(data.get("last_contact")),
      age(data.get("last_model")), data.get("last_model_algorithm") or "-"))
PY
)
  case "$rs" in
    ok\ *) check 41.2 PASS "remote-train keeps its last contact and model in remote-status.json" "${rs#ok }" ;;
    missing) check 41.2 INFO "remote-train keeps its last contact and model in remote-status.json" "not written yet (no SSH session since the update?)" ;;
    *) check 41.2 FAIL "remote-train keeps its last contact and model in remote-status.json" "$rs" ;;
  esac
fi
check 41.3 MANUAL "see the checklist" "by hand (an unreachable host on the card)"
check 41.4 MANUAL "see the checklist" "by hand (the card after a daemon restart)"

# ---------------------------------------------------------------- 42. regressions from 1.0.12: the census plugin (#130, #131)
sec "42. regressions from 1.0.12: the census plugin (#130, #131)"
bad=""
for f in census.py _census_dht.py _census_proto.py; do
  st=$(stat -c '%U:%G %a' "$LIBDIR/plugins/$f" 2>/dev/null || echo missing)
  [ "$st" = "root:root 644" ] || bad="$bad $f=$st"
done
[ -z "$bad" ] && check 42.1 PASS "census and its two helper files are installed, root-owned 0644" "" \
  || check 42.1 FAIL "census and its two helper files are installed, root-owned 0644" "$bad"
# 42.2 and 42.3 are in the config tests below; 42.4 and 42.8 come from the dashboard.
# census_on and census_tether are read in section 15.
cstate=$DEV_HOME/.local/state/kestrel-census
if [ "$census_on" != true ]; then
  for id in 42.5 42.6 42.7; do
    check "$id" SKIP "census state and traffic" "census not enabled"
  done
else
  # 42.5-42.7: its state, read as the device user. Counts, hours and modes only:
  # never a token, slot or node address.
  as_dev /usr/bin/python3 -I - "$cstate" "$(cfg plugins.census.daily_mb 5)" <<'PY' 2>&1
import json, os, stat, sys, time
d, budget_mb = sys.argv[1], sys.argv[2]
def chk(cid, result, what, detail=""):
    print("CHECK %-5s %-6s %s :: %s" % (cid, result, what, detail))
try:
    st = os.lstat(d)
except FileNotFoundError:
    for cid in ("42.5", "42.6", "42.7"):
        chk(cid, "INFO", "census state", "no state folder yet (paused since it was enabled?)")
    sys.exit(0)
files = sorted(n for n in os.listdir(d) if not n.endswith(".tmp"))
modes = {n: oct(os.lstat(os.path.join(d, n)).st_mode & 0o777) for n in files}
ok = stat.S_IMODE(st.st_mode) == 0o700 and all(m == "0o600" for m in modes.values())
chk("42.5", "PASS" if ok else "FAIL", "the census state folder is 0700 and its files 0600",
    "folder %s; %s" % (oct(stat.S_IMODE(st.st_mode)),
                       ", ".join("%s %s" % (n, m) for n, m in modes.items())))
def load(name):
    try:
        return json.load(open(os.path.join(d, name), encoding="utf-8"))
    except Exception:
        return None
t = time.gmtime()
today, hour = time.strftime("%Y-%m-%d", t), t.tm_hour
day = load("day.json") or {}
wrote = day.get("wrote") if day.get("day") == today else None
used = (day.get("bytes") or 0) if day.get("day") == today else 0
try:
    budget = int(budget_mb) * 1024 * 1024
except ValueError:
    budget = 5 * 1024 * 1024
use = "%d KB used today%s" % (used // 1024, " of %d MB" % (budget >> 20) if budget else "")
if isinstance(wrote, int) and wrote in (hour, hour - 1):
    chk("42.6", "PASS", "the census reported this hour or the last", "last report hour %02d UTC; %s" % (wrote, use))
else:
    chk("42.6", "INFO", "the census reported this hour or the last",
        "last report hour %s; %s" % (wrote if wrote is not None else "none today", use))
seen = ((load("seen.json") or {}).get("days") or {}).get(today) or {}
read_at = seen.get("read_at")
entries = seen.get("entries") or {}
mine = day.get("token") in entries if day.get("day") == today else False
if not isinstance(read_at, (int, float)):
    chk("42.7", "INFO", "the census was read today and this device is in it", "not read yet today")
else:
    chk("42.7", "PASS" if mine else "FAIL", "the census was read today and this device is in it",
        "read %d min ago: %d devices seen, %s online; this device %s"
        % ((time.time() - read_at) // 60, len(entries), seen.get("online"),
           "is in it" if mine else "is NOT in it"))
PY
fi
check 42.9 MANUAL "see the checklist" "by hand (the tether off and on)"
check 42.10 MANUAL "see the checklist" "by hand (the desktop census report)"

# ---------------------------------------------------------------- 43. regressions from 1.0.11: AngryOxide stopped cleanly (#126)
sec "43. regressions from 1.0.11: AngryOxide stopped cleanly (#126)"
# The unit: systemd signals only the launcher, with time for a clean stop.
km=$(systemctl show -p KillMode --value kestrel-capture.service 2>/dev/null)
ts=$(systemctl show -p TimeoutStopUSec --value kestrel-capture.service 2>/dev/null)
echo "  kestrel-capture: KillMode=$km TimeoutStopUSec=$ts"
if [ "$km" = mixed ] && [ -n "$ts" ] && [ "$ts" != infinity ]; then
  check 43.1 PASS "the capture unit signals only the launcher, with a stop timeout" "KillMode=$km, TimeoutStopUSec=$ts"
else
  check 43.1 FAIL "the capture unit signals only the launcher, with a stop timeout" "KillMode=$km, TimeoutStopUSec=$ts"
fi
# The running AngryOxide catches SIGINT (its handler is installed and SIGINT
# isn't ignored): the signal masks from /proc only.
ao=$(pgrep -x angryoxide | head -1)
if [ -z "$ao" ]; then
  check 43.2 SKIP "the running AngryOxide catches SIGINT" "AngryOxide is not running"
else
  cgt=$(awk '/^SigCgt:/ {print $2}' "/proc/$ao/status" 2>/dev/null)
  ign=$(awk '/^SigIgn:/ {print $2}' "/proc/$ao/status" 2>/dev/null)
  echo "  angryoxide signal masks: SigCgt=$cgt SigIgn=$ign"
  if [ -n "$cgt" ] && [ $(( 0x$cgt & 2 )) -ne 0 ] && [ $(( 0x${ign:-0} & 2 )) -eq 0 ]; then
    check 43.2 PASS "the running AngryOxide catches SIGINT" "SIGINT caught, not ignored"
  else
    check 43.2 FAIL "the running AngryOxide catches SIGINT" "SigCgt=$cgt SigIgn=$ign"
  fi
fi
# The capture unit's own lines since the update: how each AngryOxide run ended.
# Only the exit codes and counts are read (the unit's other lines can carry
# network names).
clog=$work/capture-since.log
if [ -n "${since:-}" ]; then
  journalctl -q --no-pager -u kestrel-capture --since "$since" >"$clog" 2>/dev/null
else
  journalctl -q --no-pager -b -u kestrel-capture >"$clog" 2>/dev/null
fi
stops=$(grep -oE 'stop requested; capture exiting \(AngryOxide rc=[0-9]+' "$clog" | grep -oE '[0-9]+$' | tr '\n' ' ')
relaunches=$(grep -oE '(restarting for the agent.s new scan plan|stopped to roll the run dir) \(rc=[0-9]+' "$clog" | grep -oE '[0-9]+$' | tr '\n' ' ')
killed=$(grep -c "didn't stop within" "$clog" || true)
echo "  since the update: stop exit codes: ${stops:-none}; relaunch/roll exit codes: ${relaunches:-none}; killed after the timeout: $killed"
left=$(find "$RUNDIR" -maxdepth 1 -name '*.kismet-journal' 2>/dev/null | wc -l)
if [ "$cap_on" = active ]; then
  check 43.3 SKIP "the last stop was clean and left no kismet-journal" "capture is running (run once with it off)"
elif [ -z "$stops" ]; then
  check 43.3 SKIP "the last stop was clean and left no kismet-journal" "no stop since the update"
else
  last=${stops% }; last=${last##* }
  if [ "$last" = 0 ] && [ "$left" -eq 0 ]; then
    check 43.3 PASS "the last stop was clean and left no kismet-journal" "rc=0, no journal left"
  else
    check 43.3 FAIL "the last stop was clean and left no kismet-journal" "rc=$last, $left journal file(s) left"
  fi
fi
if [ -z "$relaunches" ] && [ "${killed:-0}" -eq 0 ]; then
  check 43.4 SKIP "every relaunch and roll since the update stopped AngryOxide cleanly" "none since the update"
elif [ "${killed:-0}" -eq 0 ] && [ -z "$(printf '%s\n' $relaunches | grep -vx 0 || true)" ]; then
  check 43.4 PASS "every relaunch and roll since the update stopped AngryOxide cleanly" "exit codes: $relaunches"
else
  check 43.4 FAIL "every relaunch and roll since the update stopped AngryOxide cleanly" "exit codes: ${relaunches:-none}; killed: $killed"
fi
check 43.5 MANUAL "see the checklist" "by hand (stop and start capture from the dashboard)"

# ---------------------------------------------------------------- 44. regressions from 1.0.11-beta.2: fair model contests (#120)
sec "44. regressions from 1.0.11-beta.2: fair model contests (#120)"
# The contest code, imported as the device user (no torch: model loads are lazy).
fair=$(as_dev "$VENV_PY" -I -c 'from kestrel_pi.agent import controller, metrics, train
print(metrics.HOLDOUT_SCHEME, hasattr(metrics, "contest_decision"),
      hasattr(controller.AgentController, "_run_contest"), hasattr(train, "evaluate"),
      hasattr(metrics, "promotion_decision"))' 2>&1 | tail -1)
echo "  contest code: $fair"
if [ "$fair" = "block-hash-v1 True True True False" ]; then
  check 44.1 PASS "the fair-contest code is installed and the old promotion rule is gone" "$fair"
else
  check 44.1 FAIL "the fair-contest code is installed and the old promotion rule is gone" "$(printf '%s' "$fair" | cut -c1-120)"
fi
# The agent's status (pi-owned, read as the device user): the tally's shape and
# counts, and whether a last decision is published. No model or row is read.
tally=$(as_dev /usr/bin/python3 -I - "$AGENT_DIR/status.json" <<'PY' 2>&1 | tail -1
import json, sys, time
try:
    st = json.load(open(sys.argv[1]))
except FileNotFoundError:
    print("none"); sys.exit(0)
except Exception as exc:
    print("unreadable(%s)" % type(exc).__name__); sys.exit(0)
t = st.get("promotion_tally") or {}
new = all(isinstance(t.get(k), dict) for k in ("local", "remote"))
ld = st.get("last_decision")
print("shape=%s local=%s remote=%s before=%s last_decision=%s age=%ds" % (
    "contests" if new else "flat", t.get("local"), t.get("remote"),
    t.get("before_fair_promotion"), (ld or {}).get("result") if isinstance(ld, dict) else ld,
    int(time.time() - float(st.get("updated") or 0))))
PY
)
echo "  agent status: $tally"
case "$tally" in
  none|unreadable*) check 44.2 SKIP "the agent publishes the contest tally and last decision" "no agent status" ;;
  shape=contests*) check 44.2 PASS "the agent publishes the contest tally and last decision" "$tally" ;;
  *) check 44.2 FAIL "the agent publishes the contest tally and last decision" "$tally" ;;
esac
# Since the update: on-device runs that finished, and the contests that followed.
alog=$work/agent-since.log
if [ -n "$since" ]; then
  journalctl -q --no-pager -u kestrel-agent --since "$since" >"$alog" 2>/dev/null
else
  journalctl -q --no-pager -b -u kestrel-agent >"$alog" 2>/dev/null
fi
runs=$(grep -c 'training finished' "$alog" || true)
contests=$(grep -c 'contest (' "$alog" || true)
deferred=$(grep -c ') deferred' "$alog" || true)
promoted=$(grep -c 'promoted the .* candidate' "$alog" || true)
echo "  since the update: $runs on-device run(s), $contests contest line(s) ($deferred deferred, $promoted promotion(s))"
grep -E 'contest \(' "$alog" | tail -4 | jscrub
if [ "${runs:-0}" -eq 0 ] && [ "${contests:-0}" -eq 0 ]; then
  check 44.3 SKIP "each on-device run since the update was followed by a contest" "no run or contest yet"
elif [ "${contests:-0}" -ge "${runs:-0}" ] && [ "${contests:-0}" -ge 1 ]; then
  check 44.3 PASS "each on-device run since the update was followed by a contest" "$runs run(s), $contests contest line(s)"
else
  check 44.3 FAIL "each on-device run since the update was followed by a contest" "$runs run(s), $contests contest line(s)"
fi
# remote-train: the host trains the agent's own algorithm. Algorithm names and
# counts only; the host is never named.
if [ "$(cfg plugins.remote-train.enabled false)" != true ]; then
  check 44.4 SKIP "the training host trains the agent's own algorithm" "remote-train not enabled"
else
  algo=$(cfg agent.algorithm RecurrentPPO)
  launched=$(journalctl -q --no-pager -u kestrel-daemon ${since:+--since "$since"} 2>/dev/null \
    | grep -c "remote-train: launched $algo on the host" || true)
  slugs=$(as_dev /usr/bin/python3 -I -c 'import json, sys
try:
    print(" ".join(sorted(json.load(open(sys.argv[1])))))
except Exception:
    print("")' "$AGENT_DIR/.remote-staging/host-models.json" 2>/dev/null)
  echo "  remote: $launched launch(es) of $algo since the update; host models seen: ${slugs:-none}"
  slug=$(printf '%s' "$algo" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9-\n' '-')
  if [ "${launched:-0}" -ge 1 ] || printf ' %s ' "$slugs" | grep -q " $slug "; then
    check 44.4 PASS "the training host trains the agent's own algorithm" "$algo: $launched launch(es); host models: ${slugs:-none}"
  else
    check 44.4 INFO "the training host trains the agent's own algorithm" "not yet ($algo launches once enough new rows have been logged)"
  fi
fi
# 44.5 comes from the dashboard section below.
check 44.6 MANUAL "see the checklist" "by hand (a day of capture, then the diagnostics script)"

# ---------------------------------------------------------------- 44. regressions from 1.0.11-beta.2: every desktop script in the image (#121)
sec "44. regressions from 1.0.11-beta.2: every desktop script in the image (#121)"
want="README.md:root:644 gps-check.sh:root:755 pull-agent-diagnostics.sh:root:755 pull-connectivity-diagnostics.sh:root:755 pull-eink-diagnostics.sh:root:755 pull-health.sh:root:755 pull-web-diagnostics.sh:root:755"
have=$(cd "$SCRIPTS_DIR" 2>/dev/null && for f in *; do [ -f "$f" ] && printf '%s:%s ' "$f" "$(stat -c '%U:%a' "$f")"; done)
echo "  installed: ${have:-none}"
if [ "$(printf '%s\n' $have | sort | tr '\n' ' ')" = "$(printf '%s\n' $want | sort | tr '\n' ' ')" ]; then
  check 44.7 PASS "every desktop script is installed, .sh 0755 and the README 0644" "7 files"
else
  check 44.7 FAIL "every desktop script is installed, .sh 0755 and the README 0644" "see the list above"
fi
check 44.8 MANUAL "see the checklist" "by hand (runs on a computer)"

# ---------------------------------------------------------------- 44. regressions from 1.0.11-beta.2: the release version on the dashboard (#123)
sec "44. regressions from 1.0.11-beta.2: the release version on the dashboard (#123)"
# 44.9 and 44.10 come from the dashboard section below.

# ---------------------------------------------------------------- 45. regressions from 1.0.11-beta.1: AngryOxide v0.9.4 (#111)
sec "45. regressions from 1.0.11-beta.1: AngryOxide v0.9.4 (#111)"
# --version only: it opens no interface. A test build set through ANGRYOXIDE in
# the capture service (a systemd drop-in) is noted; the stock binary is checked.
aov=$(timeout 10 /usr/bin/angryoxide --version 2>/dev/null | head -1)
ao_env=$(systemctl show kestrel-capture -p Environment --value 2>/dev/null | tr ' ' '\n' | grep -c '^ANGRYOXIDE=' || true)
echo "  /usr/bin/angryoxide: ${aov:-no answer}   ANGRYOXIDE set in the capture service: $ao_env"
# 0.9.4 shipped from 1.0.11 to 1.0.14; 1.0.15 ships 0.9.5 (also 4.1).
case "$aov" in
  *" 0.9.5"|*" 0.9.5 "*|*" v0.9.5") check 45.1 PASS "AngryOxide is the version this image pins (v0.9.5)" "$aov" ;;
  *) check 45.1 FAIL "AngryOxide is the version this image pins (v0.9.5)" "${aov:-no answer}" ;;
esac
# How far the kismet database's newest row trails AngryOxide's capture file (its
# last write), as pull-health.sh measures it, so a quiet spot isn't read as lag.
# One read-only query; no row content is read. The run folder is root-owned.
if [ "$cap_on" = active ]; then
  lag=$(/usr/bin/python3 -I - "$RUNDIR" <<'PY' 2>&1 | tail -1
import glob, os, sqlite3, sys
dbs = glob.glob(os.path.join(sys.argv[1], "*.kismet"))
caps = glob.glob(os.path.join(sys.argv[1], "*.pcapng"))
if not dbs or not caps:
    print("nodb")
    sys.exit(0)
db = max(dbs, key=os.path.getmtime)
ref = max(os.path.getmtime(c) for c in caps)
try:
    c = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=5)
    rows, newest = c.execute("SELECT COUNT(*), MAX(ts_sec) FROM packets").fetchone()
    print("rows=%d lag=%d" % (rows or 0, max(0, int(ref - newest)) if newest else -1))
except Exception as exc:
    print("unreadable(%s)" % type(exc).__name__)
PY
)
  echo "  kismet database (lag = seconds behind the capture file): $lag"
  lag_s=$(printf '%s' "$lag" | sed -nE 's/.*lag=(-?[0-9]+).*/\1/p')
  if [ -n "$lag_s" ] && [ "$lag_s" -ge 0 ] && [ "$lag_s" -le 60 ]; then
    check 45.2 PASS "the kismet database keeps up with capture" "$lag"
  elif [ -n "$lag_s" ] && [ "$lag_s" -gt 60 ]; then
    check 45.2 FAIL "the kismet database keeps up with capture" "$lag"
  else
    check 45.2 INFO "the kismet database keeps up with capture" "$lag"
  fi
  rss=$(ps -o rss= -C angryoxide 2>/dev/null | awk '{s+=$1} END {print s+0}')
  total=$(awk '/MemTotal/ {print $2}' /proc/meminfo)
  pct=$(( rss * 100 / (total > 0 ? total : 1) ))
  echo "  AngryOxide memory: $((rss / 1024)) MB of $((total / 1024)) MB ($pct%)"
  if [ "$rss" -eq 0 ]; then
    check 45.3 INFO "AngryOxide uses under 30% of RAM" "not running right now"
  elif [ "$pct" -lt 30 ]; then
    check 45.3 PASS "AngryOxide uses under 30% of RAM" "$((rss / 1024)) MB, $pct%"
  else
    check 45.3 FAIL "AngryOxide uses under 30% of RAM" "$((rss / 1024)) MB, $pct%"
  fi
else
  check 45.2 SKIP "the kismet database keeps up with capture" "capture is off"
  check 45.3 SKIP "AngryOxide uses under 30% of RAM" "capture is off"
fi
check 45.4 MANUAL "see the checklist" "by hand (an hour somewhere busy, if not done on beta 1)"

# ---------------------------------------------------------------- 45. regressions from 1.0.11-beta.1: Environment from the capture file (#108)
sec "45. regressions from 1.0.11-beta.1: Environment from the capture file (#108)"
envst=$(as_dev /usr/bin/python3 -I - "$STORE" <<'PY' 2>&1 | tail -1
import json, os, sys, time
try:
    s = json.load(open(os.path.join(sys.argv[1], "capture-status.json")))
    ts = s.get("data_ts")
    print("scanning=%s radios=%s data_age=%s" % (
        s.get("scanning"), s.get("radios_recent", "-"),
        int(time.time() - ts) if isinstance(ts, (int, float)) else "-"))
except FileNotFoundError:
    print("none")
except Exception as exc:
    print("unreadable(%s)" % type(exc).__name__)
PY
)
echo "  capture-status.json: $envst"
age=$(printf '%s' "$envst" | sed -nE 's/.*data_age=([0-9]+).*/\1/p')
if [ "$cap_on" != active ]; then
  check 45.5 SKIP "capture-status.json has a fresh radio count" "capture is off"
elif [ -n "$age" ] && [ "$age" -le 120 ] && printf '%s' "$envst" | grep -q 'radios=[0-9]'; then
  check 45.5 PASS "capture-status.json has a fresh radio count" "$envst"
else
  check 45.5 FAIL "capture-status.json has a fresh radio count" "$envst"
fi
# 45.6 comes from the dashboard section below.

# ---------------------------------------------------------------- 45. regressions from 1.0.11-beta.1: eink removed (#112)
sec "45. regressions from 1.0.11-beta.1: eink removed (#112)"
left=""
for f in eink.py _eink_epdconfig.py _eink_epd2in7.py _eink_epd2in7_V2.py; do
  [ -e "$LIBDIR/plugins/$f" ] && left="$left $f"
done
miss=""
for f in eink-ws27.py _eink-ws27_epdconfig.py _eink-ws27_epd2in7.py _eink-ws27_epd2in7_V2.py; do
  [ -f "$LIBDIR/plugins/$f" ] || miss="$miss $f"
done
if [ -z "$left$miss" ]; then
  check 45.7 PASS "eink and its helpers are gone; eink-ws27 and its helpers are installed" ""
else
  check 45.7 FAIL "eink and its helpers are gone; eink-ws27 and its helpers are installed" \
    "${left:+still there:$left }${miss:+missing:$miss}"
fi
# 45.8, 45.9 and 45.12 read config.toml's table names and the declarations in the
# config tests below; 45.10 and 45.13 come from the dashboard section.

# ---------------------------------------------------------------- 45. regressions from 1.0.11-beta.1: ups-hat removed (#113)
sec "45. regressions from 1.0.11-beta.1: ups-hat removed (#113)"
if [ ! -e "$LIBDIR/plugins/ups-hat.py" ] && [ -f "$LIBDIR/plugins/ups-ws.py" ]; then
  check 45.11 PASS "ups-hat is gone; ups-ws is installed" ""
else
  check 45.11 FAIL "ups-hat is gone; ups-ws is installed" \
    "ups-hat.py $( [ -e "$LIBDIR/plugins/ups-hat.py" ] && echo present || echo gone), ups-ws.py $( [ -f "$LIBDIR/plugins/ups-ws.py" ] && echo present || echo missing)"
fi

# ---------------------------------------------------------------- 45. regressions from 1.0.11-beta.1: per-ap by default (#116)
sec "45. regressions from 1.0.11-beta.1: per-ap by default (#116)"
mode=$(cfg capture.output.mode per-ap)
if [ "$mode" = per-ap ]; then
  check 45.14 PASS "[capture.output] mode is per-ap" ""
else
  check 45.14 INFO "[capture.output] mode is per-ap" "it is $mode (changed after the flash?)"
fi
# File names hold network names, so only how many follow each layout is
# reported, never a name.
layout=$(as_dev /usr/bin/python3 -I - "$STORE" <<'PY' 2>&1 | tail -1
import os, re, sys
per_ap = re.compile(r".+_[0-9A-Fa-f]{12}\.hc22000$")
hidden = re.compile(r"__hidden_[0-9A-Fa-f]{12}\.hc22000$")
n_ap = n_other = 0
try:
    names = os.listdir(sys.argv[1])
except FileNotFoundError:
    names = []
for n in names:
    if not n.endswith(".hc22000") or n in ("unknown.hc22000", "all.hc22000"):
        continue
    if per_ap.match(n) or hidden.match(n):
        n_ap += 1
    else:
        n_other += 1
print("per_ap=%d other=%d" % (n_ap, n_other))
PY
)
echo "  store files: $layout"
n_ap=$(printf '%s' "$layout" | sed -nE 's/.*per_ap=([0-9]+).*/\1/p')
n_other=$(printf '%s' "$layout" | sed -nE 's/.*other=([0-9]+).*/\1/p')
if [ "$mode" != per-ap ]; then
  check 45.16 SKIP "the store's files are named per access point" "mode is $mode"
elif [ "${n_ap:-0}" -eq 0 ] && [ "${n_other:-0}" -eq 0 ]; then
  check 45.16 SKIP "the store's files are named per access point" "no handshakes captured yet"
elif [ "${n_other:-0}" -eq 0 ]; then
  check 45.16 PASS "the store's files are named per access point" "$layout"
else
  check 45.16 INFO "the store's files are named per access point" "$layout (other names: a restored store?)"
fi
# 45.15 is in the config tests below; 45.17 comes from the dashboard section.

# ---------------------------------------------------------------- 45. regressions from 1.0.11-beta.1: pinned Python packages (#115)
sec "45. regressions from 1.0.11-beta.1: pinned Python packages (#115)"
pins=$(as_dev "$VENV_PY" -I - "$DEV_HOME/.venv/kestrel-constraints.txt" <<'PY' 2>&1 | tail -1
import importlib.metadata as md, importlib.util, sys
try:
    lines = [l.strip() for l in open(sys.argv[1]) if "==" in l]
except FileNotFoundError:
    print("noconstraints")
    sys.exit(0)
bad = []
for line in lines:
    name, want = line.split("==", 1)
    try:
        have = md.version(name)
    except md.PackageNotFoundError:
        have = "missing"
    if have != want:
        bad.append("%s %s!=%s" % (name, have, want))
pytest = importlib.util.find_spec("pytest") is not None
print("pins=%d mismatched=%d pytest=%s %s" % (len(lines), len(bad), pytest, "; ".join(bad)[:200]))
PY
)
echo "  venv: $pins"
case "$pins" in
  "pins="*" mismatched=0 "*)
    check 45.18 PASS "the venv's packages match kestrel-constraints.txt" "$(printf '%s' "$pins" | cut -d' ' -f1-2)" ;;
  noconstraints) check 45.18 FAIL "the venv's packages match kestrel-constraints.txt" "no constraints file in the venv" ;;
  *) check 45.18 FAIL "the venv's packages match kestrel-constraints.txt" "$(printf '%s' "$pins" | cut -c1-200)" ;;
esac
case "$pins" in
  *"pytest=False"*) check 45.19 PASS "pytest is not installed on the device" "" ;;
  *"pytest=True"*) check 45.19 FAIL "pytest is not installed on the device" "pytest found" ;;
  *) check 45.19 INFO "pytest is not installed on the device" "$(printf '%s' "$pins" | cut -c1-80)" ;;
esac

# ---------------------------------------------------------------- 46. regressions from 1.0.10
sec "46. regressions from 1.0.10"
gone=$(as_dev "$VENV_PY" -I -c 'import importlib.util
names = ("kestrel_pi.hatkeys", "kestrel_pi.alerts", "kestrel_pi.vendor")
print(" ".join(n for n in names if importlib.util.find_spec(n) is not None) or "none")' 2>&1 | tail -1)
if [ "$gone" = none ]; then
  check 46.1 PASS "plugin-only modules are gone from the installed package" "no hatkeys, alerts or vendor"
else
  check 46.1 FAIL "plugin-only modules are gone from the installed package" "still there: $(printf '%s' "$gone" | cut -c1-120)"
fi
bad=""
for f in _lib_alerts.py _lib_eink_face.py _lib_hat_keys.py _lib_ups.py _lib_ina219.py; do
  st=$(stat -c '%U %a' "$LIBDIR/plugins/$f" 2>/dev/null || echo missing)
  echo "  $f: $st"
  [ "$st" = "root 644" ] || bad="$bad $f($st)"
done
if [ -z "$bad" ]; then
  check 46.2 PASS "the five plugin libraries are installed, root-owned 0644" "alerts, eink_face, hat_keys, ups, ina219"
else
  check 46.2 FAIL "the five plugin libraries are installed, root-owned 0644" "$bad"
fi
# Load each library the way a plugin does, as the device user in the venv.
# Loading runs no plugin and touches no hardware (drawing, GPIO and I2C are lazy).
apis=$(as_dev "$VENV_PY" -I - "$LIBDIR/plugins" <<'PY' 2>&1 | tail -1
import os, sys
from kestrel_pi import load_library
out = []
for caller, name, api in (("ntfy.py", "alerts", 1), ("eink-ws27.py", "eink_face", 1),
                          ("eink-ws27.py", "hat_keys", 0), ("ups-ws.py", "ups", 0),
                          ("ups-ws.py", "ina219", 1)):
    try:
        mod = load_library(os.path.join(sys.argv[1], caller), name, api=api)
        out.append("%s=%d.%d" % ((name,) + tuple(mod.LIB_API)))
    except Exception as exc:
        out.append("%s=FAIL(%s)" % (name, type(exc).__name__))
print(" ".join(out))
PY
)
echo "  libraries: $apis"
case "$apis" in
  "alerts=1."*" eink_face=1."[1-9]*" hat_keys=0."*" ups=0."[3-9]*" ina219=1."[1-9]*)
    check 46.3 PASS "each library loads with the API its plugins ask for" "$apis" ;;
  *) check 46.3 FAIL "each library loads with the API its plugins ask for" "$(printf '%s' "$apis" | cut -c1-160)" ;;
esac
liberr=$(journalctl -b -q --no-pager -u kestrel-daemon 2>/dev/null \
  | grep -cE 'library API|plugin library .* not found|has no LIB_API' || true)
if [ "${liberr:-0}" -eq 0 ]; then
  check 46.4 PASS "no plugin-library load errors in this boot's daemon journal" ""
else
  check 46.4 FAIL "no plugin-library load errors in this boot's daemon journal" "$liberr line(s)"
fi
# 46.5-46.9 are in the config tests below; 46.10 and 46.12 come from the dashboard.
# This daemon run only: which e-ink plugin stood down and for whom, and whether
# they still fought over the pins. Counts and plugin names only.
inv=$(systemctl show -p InvocationID --value kestrel-daemon 2>/dev/null)
run_log=$work/daemon-run.log
if [ -n "$inv" ]; then
  journalctl -q --no-pager "_SYSTEMD_INVOCATION_ID=$inv" >"$run_log" 2>/dev/null
else
  : >"$run_log"
fi
eon=""
n_on=0
for n in eink-ws27 eink-ws213; do
  if [ "$(cfg "plugins.$n.enabled" false)" = true ]; then eon="$eon $n"; n_on=$((n_on + 1)); fi
done
standing=$(grep -oE '(eink-ws27|eink-ws213): standing down: (eink-ws27|eink-ws213) drives' "$run_log" | sort -u)
n_standing=$(printf '%s\n' "$standing" | grep -c 'standing down' || true)
in_use=$(grep -c 'already in use' "$run_log" || true)
echo "  enabled e-ink:${eon:- none}   standing down: $n_standing   'already in use': $in_use"
if [ "$n_on" -eq 0 ]; then
  check 46.11 SKIP "one e-ink plugin drives the panel, the other stands down" "no e-ink plugin enabled"
elif [ -z "$inv" ]; then
  check 46.11 INFO "one e-ink plugin drives the panel, the other stands down" "no daemon run to read"
elif [ "$in_use" -eq 0 ] && [ "$n_standing" -eq $((n_on - 1)) ]; then
  check 46.11 PASS "one e-ink plugin drives the panel, the other stands down" "$n_on enabled, $n_standing standing down"
else
  check 46.11 FAIL "one e-ink plugin drives the panel, the other stands down" \
    "$n_on enabled, $n_standing standing down, $in_use 'already in use' line(s)"
fi
nopanel=$(journalctl -b -q --no-pager -u kestrel-daemon 2>/dev/null | grep -c 'no panel (' || true)
plain=$(journalctl -b -q --no-pager -u kestrel-daemon 2>/dev/null | grep -c 'BUSY line never driven (no panel wired)' || true)
if [ -z "$eon" ]; then
  check 46.13 SKIP "with no HAT, the journal says no panel is wired" "no e-ink plugin enabled"
elif [ "${nopanel:-0}" -eq 0 ]; then
  check 46.13 INFO "with no HAT, the journal says no panel is wired" "no 'no panel' line: a panel answered"
elif [ "${plain:-0}" -ge 1 ]; then
  check 46.13 PASS "with no HAT, the journal says no panel is wired" "$plain line(s)"
else
  check 46.13 FAIL "with no HAT, the journal says no panel is wired" "'no panel' without the plain reason"
fi
topic=$DEV_HOME/.local/state/kestrel-ntfy/topic
if as_dev test -f "$topic"; then
  [ "$(as_dev stat -c '%a' "$topic" 2>/dev/null)" = 600 ] \
    && check 46.14 PASS "generated ntfy topic file is private" "0600 (contents not read)" \
    || check 46.14 FAIL "generated ntfy topic file is private" "mode $(as_dev stat -c '%a' "$topic" 2>/dev/null)"
else
  check 46.14 SKIP "generated ntfy topic file is private" "no generated topic"
fi
# Only the number of queued alerts is read, never their text.
queues=$(as_dev /usr/bin/python3 -I - "$DEV_HOME/.local/state" <<'PY' 2>&1
import json, os, sys
out = []
for name in ("ntfy", "telegram"):
    path = os.path.join(sys.argv[1], "kestrel-" + name, "queue.json")
    if not os.path.exists(path):
        continue
    try:
        data = json.load(open(path))
        out.append("%s=%d" % (name, len(data)) if isinstance(data, list) else "%s=BAD" % name)
    except Exception as exc:
        out.append("%s=BAD(%s)" % (name, type(exc).__name__))
print(" ".join(out) or "none")
PY
)
case "$queues" in
  none) check 46.15 SKIP "the alert queues read back" "no queue file yet" ;;
  *BAD*) check 46.15 FAIL "the alert queues read back" "$queues" ;;
  *) check 46.15 PASS "the alert queues read back" "queued: $queues" ;;
esac
tls=$(cfg web.tls on)
port=$(cfg web.port 8080)
tport=$(cfg web.tls_port 8443)
echo "web.tls: $tls   port: $port   tls_port: $tport"
WEBSTATE=$DEV_HOME/.local/state/kestrel-web
for f in "" /cert.pem /key.pem; do
  echo "  <web-state>$f: $(as_dev stat -c '%a' "$WEBSTATE$f" 2>/dev/null || echo missing)"
done
if [ "$(as_dev stat -c '%a' "$WEBSTATE" 2>/dev/null)" = 700 ] \
    && [ "$(as_dev stat -c '%a' "$WEBSTATE/cert.pem" 2>/dev/null)" = 600 ] \
    && [ "$(as_dev stat -c '%a' "$WEBSTATE/key.pem" 2>/dev/null)" = 600 ]; then
  check 46.16 PASS "certificate made and private" "dir 700, cert.pem and key.pem 600"
elif [ "$tls" = off ]; then
  check 46.16 SKIP "certificate made and private" "[web] tls is off"
else
  check 46.16 FAIL "certificate made and private" "see the modes above"
fi
# The fingerprint itself never goes in the report: only whether they match.
fp_cli=$(timeout 20 "$CLI" web fingerprint 2>/dev/null | tail -1)
fp_log=$(journalctl -b -q --no-pager -u kestrel-daemon 2>/dev/null \
  | grep -oE 'HTTPS certificate SHA-256 [0-9A-F:]+' | tail -1 | awk '{print $NF}')
if [ -n "$fp_cli" ] && [ "$fp_cli" = "$fp_log" ]; then
  check 46.17 PASS "kestrel web fingerprint matches the daemon's journal" "values not shown"
elif [ -z "$fp_log" ]; then
  check 46.17 INFO "kestrel web fingerprint matches the daemon's journal" "no HTTPS line in this boot's daemon journal"
else
  check 46.17 FAIL "kestrel web fingerprint matches the daemon's journal" "they differ (values not shown)"
fi
# Listening sockets only (read-only, no request): HTTPS and the forwarder on each
# management address, plain HTTP on loopback. Addresses are counted, not shown.
lst=$(ss -ltnH 2>/dev/null | awk '{print $4}')
https_ext=$(printf '%s\n' "$lst" | grep -E ":$tport\$" | grep -vcE '^(127\.|\[::1\])' || true)
http_ext=$(printf '%s\n' "$lst" | grep -E ":$port\$" | grep -vcE '^(127\.|\[::1\])' || true)
http_lo=$(printf '%s\n' "$lst" | grep -cE "^127\.[0-9.]+:$port\$" || true)
echo "  listeners: $tport off-loopback=$https_ext  $port off-loopback=$http_ext  $port loopback=$http_lo"
if [ "$tls" = off ]; then
  check 46.18 SKIP "HTTPS and the forwarder listen on each management address" "[web] tls is off"
elif [ "${https_ext:-0}" -ge 1 ] && [ "$https_ext" = "$http_ext" ] && [ "${http_lo:-0}" -ge 1 ]; then
  check 46.18 PASS "HTTPS and the forwarder listen on each management address" "$https_ext address(es); loopback plain HTTP too"
else
  check 46.18 FAIL "HTTPS and the forwarder listen on each management address" "see the listener counts above"
fi
# 46.19 (loopback Basic) and 46.20 (nosniff) come from the dashboard section below.
cat_ok=$(as_dev "$VENV_PY" -I -c 'from kestrel_pi import config_catalog as c
a, b = c.find("web", "tls"), c.find("web", "tls_port")
print(bool(a) and bool(b) and a.get("editable") is False and b.get("editable") is False)' 2>&1)
if [ "$cat_ok" = True ]; then
  check 46.21 PASS "Advanced settings lists web.tls and web.tls_port read-only" ""
else
  check 46.21 FAIL "Advanced settings lists web.tls and web.tls_port read-only" "$(printf '%s' "$cat_ok" | tr '\n' ' ' | cut -c1-120)"
fi
# 46.22 (web.tls refused through the settings channel) is in the config tests below.
# The helper run directly with a malformed request: it answers without reading
# any password (a bad request never reaches the check) and writes nothing, and
# exits 0 once it has answered, so a refused request leaves no failed unit.
auth_out=$(printf '{}' | timeout 10 /usr/bin/python3 -I "$CTL" checkauth 2>/dev/null); auth_rc=$?
if [ "$auth_rc" -eq 0 ] && printf '%s' "$auth_out" | grep -q '"ok": false'; then
  check 46.23 PASS "the login helper exits 0 after answering a refused request" "rc=0, refused"
else
  check 46.23 FAIL "the login helper exits 0 after answering a refused request" \
    "rc=$auth_rc reply=$(printf '%s' "$auth_out" | tr -cd '[:alnum:] :{}",_' | cut -c1-80)"
fi
gone_old=""
for old in notify hat-buttons; do
  [ -e "$LIBDIR/plugins/$old.py" ] && gone_old="$gone_old $old"
done
if [ -z "$gone_old" ]; then
  check 46.24 PASS "the replaced notify and hat-buttons plugins are gone" ""
else
  check 46.24 FAIL "the replaced notify and hat-buttons plugins are gone" "still installed:$gone_old"
fi
# 46.25-46.27 come from the dashboard section below.
check 47.1 MANUAL "see the checklist" "the closing step"

# ---------------------------------------------------------------- config tests (throwaway copy)
sec "config tests (throwaway copy of config.toml; commands blocked)"
cfg_sum_before=$(sha256sum "$CONFIG" | awk '{print $1}')
/usr/bin/python3 -I - "$work" <<'PY' 2>&1
import importlib.machinery, importlib.util, os, shutil, subprocess, sys, tomllib
def _blocked(*a, **k): raise RuntimeError("blocked: a config test tried to run a command")
for name in ("run", "Popen", "call", "check_call", "check_output"): setattr(subprocess, name, _blocked)
os.system = _blocked
work = sys.argv[1]; cfg = os.path.join(work, "config.toml")
shutil.copyfile("/etc/kestrel/config.toml", cfg); os.chmod(cfg, 0o600)
os.environ["PWN_CONFIG"] = cfg; os.environ["PWN_CAPTURE_ACK_FILE"] = os.path.join(work, "capture-ack")
loader = importlib.machinery.SourceFileLoader("plugins_ctl", "/usr/local/lib/kestrel/plugins-ctl")
spec = importlib.util.spec_from_loader("plugins_ctl", loader)
ctl = importlib.util.module_from_spec(spec); loader.exec_module(ctl)
ctl.CONFIG = cfg; ctl.ACK_FILE = os.environ["PWN_CAPTURE_ACK_FILE"]
ctl.web_control_ready = lambda config: True
assert os.path.realpath(ctl.CONFIG) != "/etc/kestrel/config.toml"
def read(d, default=None):
    node = tomllib.load(open(cfg, "rb"))
    for p in d.split("."):
        if not isinstance(node, dict) or p not in node: return default
        node = node[p]
    return node
def check(cid, ok, what, detail=""): print("CHECK %-5s %-6s %s :: %s" % (cid, "PASS" if ok else "FAIL", what, detail))
def apply(ch):
    try: return ctl.apply_change(ch)
    except Exception as e: return {"ok": False, "error": "exc %s" % type(e).__name__}
# Plugin declarations, read statically (nothing imported or run).
plugs = ctl.static_plugins()
def decl(name):
    found = plugs.get(name)
    return (found[0] or {}) if found else {}
def caps(name): return set(decl(name).get("capabilities") or ())
def opts(name): return decl(name).get("options") or {}
def defaults(name): return {k: (v or {}).get("default") for k, v in opts(name).items()}
def provides(name): return tuple(decl(name).get("provides") or ())
def state(name): return "enabled" if read("plugins.%s.enabled" % name) is True else "disabled"
tables = set((read("plugins") or {}).keys())
# 45.8 and 45.11's config half: the shipped tables carry the new names.
check("45.8", "eink-ws27" in tables and "eink" not in tables and "eink" not in plugs,
      "config.toml has [plugins.eink-ws27] and no [plugins.eink]; no eink plugin is listed", "")
check("45.12", "ups-ws" in tables and "ups-hat" not in tables and "ups-hat" not in plugs
      and caps("ups-ws") == {"ui"} and provides("ups-ws") == ("battery",)
      and defaults("ups-ws").get("address") == 0x42
      and not str(decl("ups-ws").get("description") or "").startswith("Deprecated"),
      "config.toml has [plugins.ups-ws] and no [plugins.ups-hat]; ups-ws is local only, "
      "provides battery at 0x42, and isn't marked deprecated", "ups-ws %s" % state("ups-ws"))
# 45.9: eink-ws27 is no longer marked deprecated and keeps its choices.
check("45.9", not str(decl("eink-ws27").get("description") or "").startswith("Deprecated")
      and (opts("eink-ws27").get("variant") or {}).get("choices") == ["auto", "v2", "v1"],
      "eink-ws27 isn't marked deprecated and declares its variant choices",
      "eink-ws27 %s" % state("eink-ws27"))
# 46.5: every shipped plugin is there and readable; no library or helper file,
# and nothing named lib, is listed as a plugin.
expected = {"memtemp", "session-stats", "gps", "wpa-sec", "wigle", "backup", "eink-ws213",
            "eink-ws27", "updates", "remote-train", "downloads", "map", "ntfy", "telegram",
            "ups-ws", "ups-wsc", "ups-wsd", "ups-wse", "census"}
invalid = sorted(n for n, v in plugs.items() if v[0] is None)
missing = sorted(expected - set(plugs))
extra = sorted(set(plugs) - expected)
check("46.5", not invalid and not missing and not any(n.startswith("_") for n in plugs)
      and "lib" not in plugs,
      "all nineteen shipped plugins present and readable; no _ file or lib listed",
      "missing=%s invalid=%s other=%s" % (missing, invalid, extra))
# 46.6: choices where a plugin declares a fixed set, and a value outside them is
# refused through the settings channel with the (throwaway) config unchanged.
c213 = (opts("eink-ws213").get("variant") or {}).get("choices")
c27r = (opts("eink-ws27").get("rotation") or {}).get("choices")
table_before = read("plugins.eink-ws213")
r = apply({"plugin": "eink-ws213", "set": {"variant": "V4"}})
check("46.6", c213 == ["v4", "v3", "v2"] and c27r == [0, 90, 180, 270]
      and not r.get("ok") and read("plugins.eink-ws213") == table_before
      and "one of" in str(r.get("error", "")),
      "e-ink choices declared; a value outside them is refused through the settings channel",
      "error=%s" % str(r.get("error", ""))[:80])
# 46.7: one plugin per alert service, each with only its own secret options.
def secrets(name):
    return {k for k, v in opts(name).items() if (v or {}).get("secret")}
check("46.7", "network" in caps("ntfy") and "network" in caps("telegram")
      and secrets("ntfy") == {"topic", "token"} and secrets("telegram") == {"bot_token", "chat_id"},
      "ntfy and telegram declare network and only their own secrets",
      "ntfy %s, telegram %s" % (state("ntfy"), state("telegram")))
# 46.8: eink-ws27's HAT key options, local only.
o = opts("eink-ws27")
check("46.8", (o.get("buttons") or {}).get("default") is True
      and (o.get("pins") or {}).get("default") == "5,6,13,19"
      and (o.get("hold_seconds") or {}).get("default") == 3
      and (o.get("allow_capture") or {}).get("default") is True
      and (o.get("allow_power") or {}).get("default") is True
      and "network" not in caps("eink-ws27"),
      "eink-ws27 declares the HAT key options, local only",
      "buttons %s" % ("off" if read("plugins.eink-ws27.buttons") is False else "on"))
# 46.9: the one-cell and four-cell UPS plugins: local only, the battery service,
# untested, and their defaults (0x43, 0x43, 0x2D, power_on_when_charged off).
new_ups = ("ups-wsc", "ups-wsd", "ups-wse")
d_c, d_d, d_e = defaults("ups-wsc"), defaults("ups-wsd"), defaults("ups-wse")
check("46.9", all(caps(n) == {"ui"} and provides(n) == ("battery",)
                 and "Not yet tested on hardware" in str(decl(n).get("description") or "")
                 for n in new_ups)
      and d_c.get("address") == 0x43 and d_d.get("address") == 0x43
      and d_e.get("address") == 0x2D and d_e.get("power_on_when_charged") is False,
      "ups-wsc, ups-wsd and ups-wse: local only, battery, untested, their defaults",
      ", ".join("%s %s" % (n, state(n)) for n in new_ups))
# 42.2: census's declarations: network/ui/web, the census service, the two
# services it reads, and its defaults (every 90 minutes, tether only).
dc = defaults("census")
check("42.2", caps("census") == {"network", "ui", "web"} and provides("census") == ("census",)
      and tuple(decl("census").get("optional_requires") or ()) == ("agent", "remote-training")
      and dc.get("report") is True and dc.get("read") is True and dc.get("poll_minutes") == 90
      and dc.get("tether_only") is True and dc.get("daily_mb") == 5 and "poll_hours" not in dc,
      "census declares network, ui and web, provides census, and keeps its defaults",
      "census %s" % state("census"))
# 42.3: enabling census through the settings channel needs the authorized-use
# acknowledgment (the throwaway config, and an ack file in the work folder).
before = read("plugins.census")
r1 = apply({"plugin": "census", "enabled": True})
refused = not r1.get("ok") and r1.get("need_ack") is True and read("plugins.census") == before
r2 = apply({"plugin": "census", "enabled": True, "ack": True})
check("42.3", refused and r2.get("ok") is True and read("plugins.census.enabled") is True,
      "enabling census through the settings channel needs the acknowledgment",
      "without: %s" % str(r1.get("error", ""))[:70])
# 35.1 and 35.2: the settings root acts on are root-only, and the settings channel
# refuses them with the (throwaway) config unchanged.
ROOT_ONLY = {"updates": ("beta", "timeout", "backup_timeout_seconds"),
             "remote-train": ("agent_dir",)}
TRIAL = {"beta": True, "timeout": 25, "backup_timeout_seconds": 600,
         "agent_dir": "/var/lib/kestrel/agent-kbc"}
undeclared = ["%s.%s" % (p, o) for p, names in ROOT_ONLY.items() for o in names
              if (opts(p).get(o) or {}).get("root_only") is not True]
check("35.1", not undeclared, "updates' beta/timeout/backup_timeout_seconds and "
      "remote-train's agent_dir are root-only", "not root-only: %s" % (undeclared or "none"))
tried = []
for plugin, names in ROOT_ONLY.items():
    for o in names:
        before = read("plugins.%s" % plugin)
        r = apply({"plugin": plugin, "set": {o: TRIAL[o]}})
        tried.append((o, not r.get("ok") and read("plugins.%s" % plugin) == before,
                      str(r.get("error", ""))[:60]))
check("35.2", all(ok for _o, ok, _e in tried),
      "each is refused through the settings channel (nothing written)",
      "; ".join("%s: %s" % (o, "refused" if ok else "ACCEPTED") for o, ok, _e in tried)
      + " (%s)" % tried[0][2])
# 14.2: face_pack is terminal-only on both e-ink plugins, and the settings channel
# refuses it with the (throwaway) config unchanged.
fp_decl = {p: opts(p).get("face_pack") or {} for p in ("eink-ws27", "eink-ws213")}
declared = all(d.get("root_only") is True and d.get("type") == "str" and d.get("default") == ""
               for d in fp_decl.values())
fp_tried = []
for plugin in ("eink-ws27", "eink-ws213"):
    before = read("plugins.%s" % plugin)
    r = apply({"plugin": plugin, "set": {"face_pack": "kestrel"}})
    fp_tried.append((plugin, not r.get("ok") and read("plugins.%s" % plugin) == before,
                     str(r.get("error", ""))[:50]))
check("14.2", declared and all(ok for _p, ok, _e in fp_tried),
      "face_pack is terminal-only on both e-ink plugins; the settings channel refuses it (nothing written)",
      "declared root_only: %s; " % declared
      + "; ".join("%s: %s" % (p, ("refused (%s)" % e) if ok else "ACCEPTED") for p, ok, e in fp_tried))
# 46.22: HTTPS can only be switched from a terminal, never through the settings socket.
before = read("web.tls")
r = apply({"target": "config-set", "table": "web", "key": "tls", "value": "off"})
check("46.22", not r.get("ok") and read("web.tls") == before,
      "web.tls is refused through the settings channel (CLI only)", "error=%s" % r.get("error"))
# 3.5-3.9: the installed import planner (plan_import) with invented settings
# files (placeholders only) against this device's config as read. Planning
# writes nothing; write_plan is never called. Only names and counts print.
import json
live = tomllib.load(open(cfg, "rb"))
ver = ctl.device_version()
def sfile(body, from_version=None, fmt=None):
    head = {"format": ctl.SETTINGS_FORMAT if fmt is None else fmt,
            "from_version": ver if from_version is None else from_version,
            "secrets": False, "secrets_left_out": [], "exported": "2026-01-01T00:00:00Z"}
    data = {"kestrel-settings": head}
    data.update(body)
    return data
def plan(data, channel, confirm=None):
    try:
        return ctl.plan_import(data, channel, confirm=confirm, config=live)
    except ctl.ImportRefused as exc:
        return exc
CHANNELS = ("boot", "terminal", "web")
# 3.5: switches never come back on by themselves, on any channel: capture,
# the agent and network plugins go on the was_on list, never into a write, and
# nothing that reads like the acknowledgment is written.
switches = sfile({"capture": {"enabled": True, "ack": True}, "agent": {"enabled": True},
                  "plugins": {"wpa-sec": {"enabled": True}, "census": {"enabled": True}}})
want_on = {"capture", "agent", "plugin:wpa-sec", "plugin:census"}
bad5 = []
for ch in CHANNELS:
    p = plan(switches, ch)
    if isinstance(p, Exception):
        bad5.append("%s refused" % ch); continue
    on_writes = [(t, k) for t, k, lit in p.writes if k == "enabled" and lit == "true"]
    ack_writes = [(t, k) for t, k, _lit in p.writes if "ack" in k.lower()]
    listed = {w["item"] for w in p.was_on}
    if on_writes or ack_writes or not want_on <= listed:
        bad5.append("%s: %d switched on, %d ack, missing %s" % (
            ch, len(on_writes), len(ack_writes), sorted(want_on - listed)))
check("3.5", not bad5, "an import never switches on capture, the agent or a network plugin, "
      "or writes the acknowledgment; it lists them to turn back on", "; ".join(bad5) or "all three channels")
# 3.6: what each channel may set: HTTPS off, a private update source, a
# terminal-only option and the agent's model path.
limits = sfile({"web": {"tls": "off"}, "agent": {"model": "/tmp/kbc-placeholder.zip"},
                "plugins": {"eink-ws27": {"face_pack": "kestrel"},
                            "updates": {"host": "updates.example.com"}}})
def written(p, name):
    return any("%s.%s" % (t, k) == name for t, k, _lit in p.writes)
def skipped(p, name):
    return any(s["name"] == name for s in p.skip)
pb, pt, pw = (plan(limits, ch) for ch in CHANNELS)
pt_yes = plan(limits, "terminal", confirm={"tls_off": True, "update_source": True})
fails6 = []
if any(isinstance(p, Exception) for p in (pb, pt, pw, pt_yes)):
    fails6.append("a channel refused the whole file")
else:
    for name in ("web.tls", "plugins.updates.host", "plugins.eink-ws27.face_pack", "agent.model"):
        if written(pw, name) or not skipped(pw, name):
            fails6.append("dashboard took " + name)
    for name in ("web.tls", "plugins.updates.host", "agent.model"):
        if written(pb, name) or not skipped(pb, name):
            fails6.append("boot took " + name)
    if not written(pb, "plugins.eink-ws27.face_pack"):
        fails6.append("boot left out face_pack")
    kinds = {c["kind"] for c in pt.confirm}
    if written(pt, "web.tls") or written(pt, "plugins.updates.host") or kinds != {"tls_off", "update_source"}:
        fails6.append("terminal took HTTPS off or the update source without the question")
    if not (written(pt_yes, "web.tls") and written(pt_yes, "plugins.updates.host")):
        fails6.append("terminal didn't take them once answered")
    if any(written(p, "agent.model") for p in (pb, pt, pw, pt_yes)):
        fails6.append("agent.model imported")
check("3.6", not fails6, "each channel sets only what it may: HTTPS off and the update source only "
      "from the terminal after a question, terminal-only options never from the dashboard, never the model path",
      "; ".join(fails6) or "boot, terminal and dashboard")
# 3.7: files refused whole: no header, another format, a newer release, one
# from before settings files existed. A file from this release is accepted.
refusals = {"no header": {"capture": {"enabled": False}},
            "format": sfile({}, fmt=ctl.SETTINGS_FORMAT + 1),
            "newer": sfile({}, from_version="9.9.9"),
            "too old": sfile({}, from_version="1.0.13")}
not_refused = [k for k, d in refusals.items() if not isinstance(plan(d, "terminal"), ctl.ImportRefused)]
same = plan(sfile({}), "terminal")
check("3.7", not not_refused and not isinstance(same, Exception),
      "a file with no header, another format, from a newer release or from before 1.0.14-beta.9 is "
      "refused whole; one from this release is read",
      ("not refused: %s" % not_refused) if not_refused else "release %s" % ver)
# 3.8: a bad value is left out and named while the rest is taken, and a
# secret's value never reaches what's shown or the report.
SECRET = "kbc-placeholder-topic-value"
mixed = sfile({"web": {"show_locations": "yes"}, "capture": {"scan": {"dwell_seconds": 7}},
               "plugins": {"eink-ws213": {"variant": "V4"}, "ntfy": {"topic": SECRET}}})
fails8 = []
for ch in CHANNELS:
    p = plan(mixed, ch)
    if isinstance(p, Exception):
        fails8.append("%s refused" % ch); continue
    if not (skipped(p, "web.show_locations") and skipped(p, "plugins.eink-ws213.variant")):
        fails8.append("%s kept a bad value" % ch)
    if not (written(p, "capture.scan.dwell_seconds") and written(p, "plugins.ntfy.topic")):
        fails8.append("%s left out a good value" % ch)
    shown = json.dumps([a for a in p.apply]) + json.dumps(p.report())
    if SECRET in shown:
        fails8.append("%s shows the secret" % ch)
check("3.8", not fails8, "a bad value is left out and named while the rest is taken; a secret's value "
      "is never shown or reported", "; ".join(fails8) or "all three channels")
# 3.9: what the last import listed that is still off (item names only).
try:
    rep = ctl.read_import_report()
except Exception as exc:
    rep = None
if not rep:
    print("CHECK %-5s %-6s %s :: %s" % ("3.9", "SKIP", "items from the last import still off", "no import on this device yet"))
else:
    pend = [w.get("item") for w in ctl.pending_items(rep, live)]
    print("CHECK %-5s %-6s %s :: %s" % ("3.9", "INFO", "items from the last import still off",
          ("%d: %s" % (len(pend), ", ".join(sorted(map(str, pend))))) if pend else "none"))
PY
# 45.15: the Advanced page's default for the mode, from the installed package.
cat_mode=$(as_dev "$VENV_PY" -I -c 'from kestrel_pi import config_catalog as c
e = c.find("capture.output", "mode") or {}
print(e.get("default"), (e.get("choices") or [None])[0])' 2>&1 | tail -1)
if [ "$cat_mode" = "per-ap per-ap" ]; then
  check 45.15 PASS "Advanced settings shows per-ap as the mode's default" ""
else
  check 45.15 FAIL "Advanced settings shows per-ap as the mode's default" "$(printf '%s' "$cat_mode" | cut -c1-120)"
fi
[ "$(sha256sum "$CONFIG" | awk '{print $1}')" = "$cfg_sum_before" ] \
  && check 0.1 PASS "real config.toml untouched by the tests" "checksum identical" \
  || check 0.1 FAIL "real config.toml untouched by the tests" "checksum changed - tell Claude"

} >"$raw" 2>&1

# ---------------------------------------------------------------- dashboard status (optional)
{
sec "dashboard /status.json (selected fields)"
# The Python goes in a file in the root-only work folder so stdin can carry the
# password: with "python3 - <<PY" the heredoc would replace the piped password
# and Python would read an empty line.
cat >"$work/dashboard.py" <<'PY'
import base64, html, json, re, sys, time, tomllib, urllib.error, urllib.request
pw = sys.stdin.readline().rstrip("\n")
with open("/etc/kestrel/config.toml", "rb") as h:
    cfg = tomllib.load(h)
web = cfg.get("web", {}) or {}
mode = str(web.get("auth", "system")).lower()
port = int(web.get("port", 8080))
def chk(cid, result, what, detail=""):
    print("CHECK %-5s %-6s %s :: %s" % (cid, result, what, detail))
# 46.20: every response carries nosniff, the sign-in refusal included (no password needed).
try:
    hdrs = urllib.request.urlopen("http://127.0.0.1:%d/status.json" % port, timeout=15).headers
except urllib.error.HTTPError as exc:
    hdrs = exc.headers
except Exception as exc:
    hdrs = None
    chk("46.20", "INFO", "responses carry X-Content-Type-Options: nosniff", "no answer: %s" % type(exc).__name__)
if hdrs is not None:
    chk("46.20", "PASS" if hdrs.get("X-Content-Type-Options") == "nosniff" else "FAIL",
        "responses carry X-Content-Type-Options: nosniff", "")
# 36.2: a request body over 64 KB is refused (413) before it's read. Sent to the
# sign-in form over loopback with no credentials, so nothing is checked.
BODY_WHAT = "a request body over 64 KB to the loopback dashboard gets 413"
if mode not in ("basic", "system"):
    chk("36.2", "SKIP", BODY_WHAT, "no sign-in form (web auth %s)" % mode)
else:
    import http.client
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        conn.request("POST", "/login", body=b"username=kbc&password=" + b"x" * (70 * 1024),
                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        got = conn.getresponse().status
        conn.close()
        chk("36.2", "PASS" if got == 413 else "FAIL", BODY_WHAT, "HTTP %s" % got)
    except Exception as exc:
        chk("36.2", "INFO", BODY_WHAT, "no answer: %s" % type(exc).__name__)
# The checks below need the dashboard's answer; without it each says why.
DASH = {"3.10": "/guide has the section on bringing your settings back, with settings finish and the unticked confirmation",
        "4.5": "/guide's whitelist section says this image ships AngryOxide 0.9.5",
        "5.4": "/guide says sudo asks for the same password",
        "6.9": "/guide has the section on moving your settings to a new image",
        "7.4": "a loopback /status.json answers in under 2 s (the second of two, so the sign-in is cached)",
        "7.6": "the dashboard, Plugins and guide pages show the working indicator at the tap",
        "8.5": "/guide's whitelist section advises names and explains AP-less handshakes with a whitelist",
        "9.2": "the dashboard, Plugins and guide pages carry the working indicator; the refresh checks it",
        "13.2": "/guide renders with its links and no <img> tag",
        "14.4": "an e-ink plugin with face_pack set shows a Face pack row naming the pack in use",
        "15.2": "on battery, the UPS card's current is in a Pi's range (under 3,000 mA)",
        "18.2": "/guide opens with the pwnagotchi credit, before its first section",
        "19.5": "the Census page has the Boards card, and its Board line names this board's family",
        "19.6": "/guide's census section says the board family is sent, never the exact model",
        "21.5": "under a learned policy, the agent page shows the Exploring row",
        "22.5": "the agent page counts from-scratch wins once one has been judged",
        "26.1": "/guide has the Exploring and training from scratch section",
        "27.2": "a by-AP search for a name matches no BSSID by its hex letters",
        "29.2": "the dashboard's recovered count is no more than its access points",
        "30.2": "the by-AP page's access-point count matches the dashboard's",
        "33.1": "the map's filters include Last 24 hours",
        "33.2": "on a zoomed map, Reset view is on the map, not in the filter row",
        "34.1": "the census and wpa-sec rows offer a View button",
        "35.3": "the Plugins page shows the root-only settings read-only",
        "36.3": "/guide renders, with its headings",
        "36.4": "repeated wrong Basic credentials get 429; the right ones still get in",
        "38.1": "the Census page's Status shows the tether, reach, and dated push and read",
        "39.1": "every plugin page the script can open starts with the links back",
        "42.4": "an enabled census is loaded, with no error",
        "42.8": "the Census page shows what this device reports",
        "44.5": "the agent page shows the contest tally",
        "44.9": "/status.json reports the release version, with the package version beside it",
        "44.10": "the dashboard header shows the release version",
        "45.6": "the Environment card shows a count while capturing",
        "45.10": "an enabled eink-ws27 loads with its Motion card and no deprecation note",
        "45.13": "an enabled ups-ws loads, its card shows a status, and no deprecation note",
        "45.17": "Captured networks opens on the by-access-point view",
        "46.10": "each enabled ups-wsc/ups-wsd/ups-wse is loaded and its card shows a status",
        "46.12": "one e-ink card shows the panel, the other 'used by' it",
        "46.25": "the running daemon offers the row buttons",
        "46.26": "the map page: background, recovered colours, drag and zoom",
        "46.27": "Captured networks has its controls at the top"}
def skip_all(why, basic=True):
    if basic:
        chk("46.19", "SKIP", "loopback /status.json with Basic credentials", why)
    for cid, what in DASH.items():
        chk(cid, "SKIP", what, why)
req = urllib.request.Request("http://127.0.0.1:%d/status.json" % port)
if mode == "token":
    req.add_header("Authorization", "Bearer %s" % web.get("token", ""))
elif mode in ("basic", "system"):
    if mode == "basic":
        user, pw = str(web.get("username", "")), str(web.get("password", ""))
    else:
        import subprocess
        user = str(web.get("username") or subprocess.run(
            ["systemctl", "show", "-p", "User", "--value", "kestrel-daemon.service"],
            capture_output=True, text=True).stdout.strip())
    if not pw:
        print("(skipped: no password given)")
        skip_all("no password given")
        sys.exit(0)
    req.add_header("Authorization", "Basic " + base64.b64encode(
        ("%s:%s" % (user, pw)).encode()).decode())
try:
    s = json.load(urllib.request.urlopen(req, timeout=15))
except Exception as exc:
    why = type(exc).__name__ + (" %s" % exc.code if isinstance(exc, urllib.error.HTTPError) else "")
    print("(not available: %s)" % why)
    chk("46.19", "FAIL" if mode in ("basic", "system") else "INFO",
        "loopback /status.json with Basic credentials", why)
    skip_all("no /status.json", basic=False)
    sys.exit(0)
if mode in ("basic", "system"):
    chk("46.19", "PASS", "loopback /status.json with Basic credentials", "plain HTTP on 127.0.0.1")
# 7.4: a second /status.json, timed; the first one cached the sign-in, so this
# is the time to build the status. 5 s was the old floor on a large store.
try:
    t0 = time.monotonic()
    json.load(urllib.request.urlopen(req, timeout=30))
    took = time.monotonic() - t0
    chk("7.4", "PASS" if took < 2 else ("INFO" if took < 5 else "FAIL"), DASH["7.4"], "%.2f s" % took)
except Exception as exc:
    chk("7.4", "INFO", DASH["7.4"], "no answer: %s" % type(exc).__name__)
print("version:", s.get("version"))
cap = s.get("capture", {}) or {}
print("capture:", {k: cap.get(k) for k in ("state", "enabled", "hashline_files", "access_points",
                                           "recovered_aps", "located_aps")})
print("environment:", s.get("environment"))
ag = s.get("agent", {}) or {}
print("agent:", {k: v for k, v in ag.items() if isinstance(v, (str, int, float, bool)) or v is None})
st = ag.get("status") if isinstance(ag.get("status"), dict) else {}
print("agent status:", {k: v for k, v in st.items() if isinstance(v, (str, int, float, bool))})
for p in s.get("plugins", []):
    keep = {k: p.get(k) for k in ("state", "reason", "last_error", "warnings", "overruns",
                                   "capability_violations") if p.get(k) not in (None, "", [], 0)}
    print("plugin %-13s %s" % (p.get("name"), keep))
plugins = {p.get("name"): p for p in s.get("plugins", []) if isinstance(p, dict)}
w = s.get("widgets", {}) or {}
def widget(name):
    els = w.get(name) or []
    if isinstance(els, dict):
        els = list(els.values())
    return {e.get("name"): e.get("value") for e in els if isinstance(e, dict)}
def enabled(name):
    return (plugins.get(name) or {}).get("state") not in (None, "disabled")
# 45.6: while capturing, the Environment card has a count, not "Unknown".
env = s.get("environment")
if not isinstance(env, dict):
    chk("45.6", "SKIP", DASH["45.6"], "capture is off")
elif env.get("available"):
    chk("45.6", "PASS", DASH["45.6"], "available, data age %s s" % env.get("data_age_s"))
else:
    chk("45.6", "FAIL", DASH["45.6"], "not available while capturing")
# 45.10: eink-ws27 loads with its Motion card, and nothing calls it deprecated.
if not enabled("eink-ws27"):
    chk("45.10", "SKIP", DASH["45.10"], "eink-ws27 not enabled")
else:
    p = plugins["eink-ws27"]
    ok = (p.get("state") == "loaded" and "mobility" in widget("eink-ws27")
          and "deprecated" not in str(p.get("note") or "").lower())
    chk("45.10", "PASS" if ok else "FAIL", DASH["45.10"],
        "state %s, note starts %r" % (p.get("state"), str(p.get("note") or "")[:40]))
# 45.13: ups-ws loads, its card shows a status, and nothing calls it deprecated.
if not enabled("ups-ws"):
    chk("45.13", "SKIP", DASH["45.13"], "ups-ws not enabled")
else:
    p = plugins["ups-ws"]
    status = str(widget("ups-ws").get("status") or "")
    ok = (p.get("state") == "loaded" and status not in ("", "checking")
          and "deprecated" not in str(p.get("note") or "").lower())
    chk("45.13", "PASS" if ok else "FAIL", DASH["45.13"], "status %r" % status[:50])
# 14.4: an enabled e-ink plugin with face_pack set shows its Face pack row, with
# the pack in use (not "using text faces"). A folder pack's name isn't shown.
inks = [n for n in ("eink-ws27", "eink-ws213") if enabled(n)]
packs = {n: str(widget(n).get("face_pack") or "") for n in inks}
packs = {n: v for n, v in packs.items() if v}
def _kind(v):
    return "built in" if v.endswith("(built in)") else (
        "not in use" if "using text faces" in v else "a folder pack")
if not inks:
    chk("14.4", "SKIP", DASH["14.4"], "no e-ink plugin enabled")
elif not packs:
    chk("14.4", "SKIP", DASH["14.4"], "face_pack not set on %s" % ", ".join(inks))
else:
    detail = "; ".join("%s: %s" % (n, _kind(v)) for n, v in packs.items())
    chk("14.4", "PASS" if all(_kind(v) != "not in use" for v in packs.values()) else "INFO",
        DASH["14.4"], detail)
# 15.2: on battery, ups-ws's current is in a Pi's range. The old calibration read
# about ten times the real current (an idle Pi 5 showed ~4,000 mA).
if not enabled("ups-ws"):
    chk("15.2", "SKIP", DASH["15.2"], "ups-ws not enabled")
else:
    u = widget("ups-ws")
    m = re.match(r"\s*([+-]?\d+(?:\.\d+)?)\s*mA", str(u.get("current") or ""))
    status = str(u.get("status") or "").lower()
    if not m:
        chk("15.2", "SKIP", DASH["15.2"], "no current reading (status %r)" % status[:30])
    elif status != "discharging":
        chk("15.2", "INFO", DASH["15.2"], "status %r; rerun on battery" % status[:30])
    else:
        ma = abs(float(m.group(1)))
        chk("15.2", "PASS" if ma < 3000 else "FAIL", DASH["15.2"],
            "%.0f mA, %s" % (ma, str(u.get("power") or "no power reading")[:20]))
# 46.10: each enabled one-cell/four-cell UPS plugin loads and shows a status (with
# no board: "no UPS HAT (C) detected" and the like).
new_on = [n for n in ("ups-wsc", "ups-wsd", "ups-wse") if enabled(n)]
if not new_on:
    chk("46.10", "SKIP", DASH["46.10"], "none of ups-wsc, ups-wsd, ups-wse enabled")
else:
    bad = [n for n in new_on if plugins[n].get("state") != "loaded"
           or str(widget(n).get("status") or "") in ("", "checking")]
    chk("46.10", "FAIL" if bad else "PASS", DASH["46.10"],
        ("not loaded or no status: %s" % ", ".join(bad)) if bad else
        "; ".join("%s: %s" % (n, str(widget(n).get("status"))[:50]) for n in new_on))
# 46.12: one enabled e-ink plugin's card shows the panel's state, the other reads
# "used by <that plugin>".
eon = [n for n in ("eink-ws27", "eink-ws213") if enabled(n)]
if len(eon) < 2:
    chk("46.12", "SKIP", DASH["46.12"], "needs both eink-ws27 and eink-ws213 enabled")
else:
    shown = {n: str(widget(n).get("panel") or "") for n in eon}
    drivers = [n for n, v in shown.items() if not v.startswith("used by ")]
    ok = len(drivers) == 1 and all(v == "used by " + drivers[0]
                                   for n, v in shown.items() if n != drivers[0])
    chk("46.12", "PASS" if ok else "FAIL", DASH["46.12"],
        "; ".join("%s: %s" % (n, v[:40]) for n, v in shown.items()))
# 46.25: an enabled, loaded downloads/map/ntfy/telegram offers its main-page button.
offered = {p.get("name"): [a.get("label") for a in (p.get("actions") or []) if isinstance(a, dict)]
           for p in s.get("plugins", []) if p.get("state") == "loaded"}
want = {"downloads": "Download", "map": "Map", "ntfy": "Status", "telegram": "Status"}
on = sorted(n for n in want if n in offered)
if not on:
    chk("46.25", "SKIP", DASH["46.25"], "none of downloads, map, ntfy, telegram loaded")
else:
    bad = [n for n in on if want[n] not in offered[n]]
    chk("46.25", "FAIL" if bad else "PASS", DASH["46.25"],
        ("missing: %s" % ", ".join(bad)) if bad else "checked: %s" % ", ".join(on))
# 45.17, 46.26 and 46.27: pages read over loopback with the same credentials. Only
# markers are checked; nothing from a page (locations, network names) is printed.
def page(path):
    r = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path))
    for k, v in req.header_items():
        r.add_header(k, v)
    try:
        resp = urllib.request.urlopen(r, timeout=20)
        return resp.status, resp.headers, resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, ""
    except Exception as exc:
        return None, None, type(exc).__name__
if "map" not in offered:
    chk("46.26", "SKIP", DASH["46.26"], "map not loaded")
else:
    code, hdrs, body = page("/plugins/map/")
    policy = (hdrs or {}).get("Referrer-Policy") if hdrs else None
    if code != 200:
        chk("46.26", "FAIL", DASH["46.26"], "HTTP %s" % code)
    elif "No captured network matching" in body:
        chk("46.26", "SKIP", DASH["46.26"], "no located networks")
    else:
        background = ("OpenStreetMap</a> contributors" not in body
                      or ('referrerpolicy="origin"' in body and policy == "no-referrer"))
        legend = "Green with a" in body and "not recovered" in body
        gestures = (body.count('class="kmap"') == 2 and body.count('class="kmap-layer"') == 2
                    and body.count("data-scale=") == 2 and "bboxFor" in body
                    and "touch-action:none" in body)
        ok = background and legend and gestures
        chk("46.26", "PASS" if ok else "FAIL", DASH["46.26"],
            "background %s, legend %s, gestures %s" % (background, legend, gestures))
# 33.1 and 33.2: the map's filter row, and Reset view on a zoomed map (a box over the
# whole world, so every location is in it): an overlay on each of the two
# renderings, not in the filter row. Markers only, as for 42.26.
def filter_row(body):
    m = re.search(r'<p class="smeta">Show: .*?</p>', body, re.S)
    return m.group(0) if m else ""
if "map" not in offered:
    chk("33.1", "SKIP", DASH["33.1"], "map not loaded")
    chk("33.2", "SKIP", DASH["33.2"], "map not loaded")
else:
    code, _h, body = page("/plugins/map/")
    row = filter_row(body)
    if code != 200 or not row:
        chk("33.1", "FAIL" if code != 200 else "SKIP", DASH["33.1"],
            "HTTP %s" % code if code != 200 else "no filter row (locations hidden?)")
    else:
        ok = "Last 24 hours" in row and "f=day" in row and "Last 7 days" in row
        chk("33.1", "PASS" if ok else "FAIL", DASH["33.1"], "" if ok else "option missing")
    code, _h, body = page("/plugins/map/?bbox=-80,-170,80,170")
    row = filter_row(body)
    corner = body.count('<a href="./" style="position:absolute;left:8px;top:8px')
    if code != 200:
        chk("33.2", "FAIL", DASH["33.2"], "HTTP %s" % code)
    elif "No captured network matching" in body or not row:
        chk("33.2", "SKIP", DASH["33.2"], "no located networks")
    else:
        ok = corner == 2 and "Reset view" not in row
        chk("33.2", "PASS" if ok else "FAIL", DASH["33.2"],
            "on the map %d of 2, in the filter row %s" % (corner, "Reset view" in row))
# 34.1: the census and wpa-sec row buttons read View (they were Census and Show).
views = [n for n in ("census", "wpa-sec") if n in offered]
if not views:
    chk("34.1", "SKIP", DASH["34.1"], "neither census nor wpa-sec loaded")
else:
    bad = [n for n in views if "View" not in offered[n]
           or {"Census", "Show"} & set(offered[n])]
    chk("34.1", "FAIL" if bad else "PASS", DASH["34.1"],
        ("not View: %s" % ", ".join(bad)) if bad else "checked: %s" % ", ".join(views))
# 27.2: a by-AP search for a name no network has, whose only hex letter is "e":
# the old search reduced it to "e" and matched every BSSID with one. Counts
# only: the page's "no match" line is checked, no row is read.
code, _h, body = page("/networks?view=ap&q=zzqzz-e")
if code != 200:
    chk("27.2", "FAIL", DASH["27.2"], "HTTP %s" % code)
elif "nothing captured yet" in body:
    chk("27.2", "SKIP", DASH["27.2"], "no access points captured yet")
else:
    m = re.search(r"(\d+) of (\d+) access points match", body)
    chk("27.2", "PASS" if "no match in" in body else "FAIL", DASH["27.2"],
        "no match" if "no match in" in body
        else "%s of %s matched" % (m.group(1), m.group(2)) if m else "unexpected page")
# 29.2: "recovered N of M": the count is there (the store read worked) and N <= M.
aps, rec = cap.get("access_points"), cap.get("recovered_aps")
if not isinstance(aps, int):
    chk("29.2", "FAIL", DASH["29.2"], "no access-point count")
elif rec is None:
    chk("29.2", "FAIL", DASH["29.2"], "no recovered count (the recovered store couldn't be read)")
else:
    chk("29.2", "PASS" if rec <= aps else "FAIL", DASH["29.2"], "%s of %s" % (rec, aps))
# 30.2: the by-AP page's "N access point(s) captured" leaves rogue addresses out,
# like the dashboard's total. Counts only: rows marked "rogue address" are
# counted on the first page, nothing from a row is printed.
code, _h, body = page("/networks?view=ap")
m = re.search(r"(\d+) access point\(s\) captured", body)
rogue_rows = body.count('data-label="rogue address"')
if code != 200:
    chk("30.2", "FAIL", DASH["30.2"], "HTTP %s" % code)
elif not m or not isinstance(aps, int):
    chk("30.2", "SKIP", DASH["30.2"], "no access points captured yet")
else:
    shown = int(m.group(1))
    chk("30.2", "PASS" if shown == aps else "FAIL", DASH["30.2"],
        "page %d, dashboard %d; rogue-address rows on the first page: %d"
        % (shown, aps, rogue_rows))
code, hdrs, body = page("/networks")
if code != 200:
    chk("45.17", "FAIL", DASH["45.17"], "HTTP %s" % code)
    chk("46.27", "FAIL", DASH["46.27"], "HTTP %s" % code)
else:
    out_mode = str(((cfg.get("capture") or {}).get("output") or {}).get("mode", "per-ap"))
    if out_mode != "per-ap":
        chk("45.17", "SKIP", DASH["45.17"], "mode is %s" % out_mode)
    else:
        chk("45.17", "PASS" if "Captured access points" in body else "FAIL", DASH["45.17"], "")
    top = body.split("<h1>", 1)[0]
    # With the web login off the import control is hidden on purpose.
    ok = ('class="nethead"' in top and 'class="countbar"' in body
          and ("Import results" in top or mode == "none"))
    chk("46.27", "PASS" if ok else "FAIL", DASH["46.27"],
        ("Import results above the heading" if mode != "none" else "web login off: no import")
        if ok else "markers missing")
# 44.9 and 44.10: the device's release version (/etc/kestrel/version) in the status
# and on the dashboard header.
try:
    release = open("/etc/kestrel/version", encoding="utf-8").read().strip()
except OSError:
    release = ""
ok = bool(release) and s.get("version") == release and bool(s.get("package_version"))
chk("44.9", "PASS" if ok else "FAIL", DASH["44.9"],
    "version %r, package %r" % (s.get("version"), s.get("package_version")))
code, _hdrs, body = page("/")
want_hdr = ("v" + release) if release[:1].isdigit() else "dev build (%s)" % release
chk("44.10", "PASS" if code == 200 and ("plugin host &middot; " + want_hdr) in body else "FAIL",
    DASH["44.10"], "HTTP %s, expecting %r" % (code, want_hdr))
# 44.5: the agent card (on /agent) shows the contest tally, or the earlier
# adoptions before the first contest.
code, _hdrs, body = page("/agent")
if code != 200:
    chk("44.5", "FAIL", DASH["44.5"], "HTTP %s" % code)
elif "Model contests" in body or "Earlier adoptions" in body:
    chk("44.5", "PASS", DASH["44.5"], "Model contests" if "Model contests" in body
        else "Earlier adoptions (no contest yet)")
elif "Promotions" in body:
    chk("44.5", "FAIL", DASH["44.5"], "still the old Promotions line")
else:
    chk("44.5", "SKIP", DASH["44.5"], "no tally on the agent card yet")
# 21.5 and 22.5: the agent page's Exploring row and the from-scratch tally on its
# Model contests row. Markers and counts only.
ast = st if isinstance(st, dict) else {}
if code != 200:
    chk("21.5", "FAIL", DASH["21.5"], "HTTP %s" % code)
    chk("22.5", "FAIL", DASH["22.5"], "HTTP %s" % code)
else:
    if ast.get("policy") != "learned":
        chk("21.5", "SKIP", DASH["21.5"], "policy is %s" % ast.get("policy"))
    else:
        dot = r" (?:\u00b7|&middot;|&#183;) "
        row = re.search(r"Exploring.{0,400}?(\d+(?:\.\d+)?% of windows" + dot + r"\d+ of \d+ "
                        r"actions tried" + dot + r"\d+ in the last hour|\boff\b)", body, re.S)
        has_metrics = isinstance((ast.get("metrics") or {}).get("exploring"), dict)
        table = "exploring h/hr" in body
        ok = row is not None and (table or not has_metrics)
        chk("21.5", "PASS" if ok else "FAIL", DASH["21.5"],
            "row %s; exploring line %s" % ("found" if row else "missing",
                                           "shown" if table else ("missing" if has_metrics
                                                                  else "not yet (no exploring window)")))
    local = ((ast.get("promotion_tally") or {}).get("local") or {})
    if "fresh_won" not in local and "fresh_lost" not in local:
        chk("22.5", "SKIP", DASH["22.5"], "no from-scratch candidate judged yet")
    else:
        won, lost = int(local.get("fresh_won") or 0), int(local.get("fresh_lost") or 0)
        want = "from scratch %d of %d won" % (won, won + lost)
        chk("22.5", "PASS" if want in body else "FAIL", DASH["22.5"],
            "%s on the page" % want if want in body else "%r missing" % want)
# 42.4: an enabled census loads with no error; its note is empty, or a pause
# reason in words.
if not enabled("census"):
    chk("42.4", "SKIP", DASH["42.4"], "census not enabled")
else:
    p = plugins["census"]
    ok = p.get("state") == "loaded" and not p.get("last_error")
    chk("42.4", "PASS" if ok else "FAIL", DASH["42.4"],
        "state %s, note %r" % (p.get("state"), str(p.get("note") or "")[:70]))
# 42.8: the Census page says what this device reports: its release, and (with
# tether_only) that it goes over the tether. Markers only.
def census_release(text):
    """The release as the census sends it (kestrel-census/1): the beta number
    has three bits, so beta 7 and every later beta read "-beta.7+"; a version
    the format can't hold reads "unknown". Written out here rather than taken
    from the installed helper, so the check doesn't test the helper against
    itself."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?", text or "")
    if not m:
        return "unknown"
    major, minor, patch = (int(m.group(n)) for n in (1, 2, 3))
    beta = int(m.group(4)) if m.group(4) else 0
    if major > 7 or minor > 15 or patch > 63 or (m.group(4) and beta < 1):
        return "unknown"
    out = "%d.%d.%d" % (major, minor, patch)
    if beta:
        out += "-beta.%d%s" % (min(beta, 7), "+" if beta >= 7 else "")
    return out

if "census" not in offered:
    chk("42.8", "SKIP", DASH["42.8"], "census not loaded")
else:
    code, _hdrs, body = page("/plugins/census/index")
    tether = ((cfg.get("plugins") or {}).get("census") or {}).get("tether_only", True)
    # Each card line is its own <p>, so match whole lines: "beta.7" must not
    # pass inside "beta.7+". None of these has a character the page escapes
    # (& < > "; it leaves ' alone), so they're compared as written.
    want = ["<h2>What this device reports today</h2>",
            "<p>Release: " + census_release(release) + "</p>"]
    if tether:
        want.append("<p>Sent over: the phone's Bluetooth tether only</p>")
    missing = [m for m in want if m not in body]
    chk("42.8", "PASS" if code == 200 and not missing else "FAIL", DASH["42.8"],
        "HTTP %s%s" % (code, (", missing %s" % missing) if missing else ""))
# 19.5: the Census page's Boards card, and the Board line of what this device
# reports: this board's family, or "not sent today" on the update's UTC day.
# The card, like Releases, appears once the census has today's totals.
if "census" not in offered:
    chk("19.5", "SKIP", DASH["19.5"], "census not loaded")
else:
    code, _hdrs, body = page("/plugins/census/index")
    text = html.unescape(body)
    want_board = sys.argv[1] if len(sys.argv) > 1 else ""
    upd_at = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0
    updated_today = upd_at >= int(time.time()) // 86400 * 86400
    totals = "<h2>Releases</h2>" in text
    card = "<h2>Boards</h2>" in text
    line = bool(want_board) and ("Board: %s</p>" % want_board) in text
    not_sent = "Board: not sent today (from the next UTC day)</p>" in text
    seen = "Boards card %s; Board: %s" % (
        "shown" if card else "missing" if totals else "not yet (no totals today)",
        want_board if line else "not sent today" if not_sent else "missing")
    if code != 200 or (totals and not card) or not (line or not_sent):
        chk("19.5", "FAIL", DASH["19.5"], "HTTP %s, %s" % (code, seen))
    elif not_sent and not updated_today:
        chk("19.5", "FAIL", DASH["19.5"], seen + ", though the update wasn't this UTC day")
    elif line and card:
        chk("19.5", "PASS", DASH["19.5"], seen)
    else:
        chk("19.5", "INFO", DASH["19.5"], seen + "; rerun after %s" % (
            "00:00 UTC" if not_sent else "the census's next read"))
# 35.3: each plugin's settings page shows its root-only options read-only, with
# the terminal command, and no form field for them.
missing = []
for name, names in (("updates", ("beta", "timeout", "backup_timeout_seconds")),
                    ("remote-train", ("agent_dir",))):
    code, _hdrs, body = page("/manage/" + name)
    if code != 200:
        missing.append("%s: HTTP %s" % (name, code))
        continue
    for o in names:
        if ('<div class="ro-option"><b>%s</b>' % o) not in body or ('name="opt-%s"' % o) in body:
            missing.append("%s.%s" % (name, o))
chk("35.3", "FAIL" if missing else "PASS", DASH["35.3"],
    "; ".join(missing) or "read-only, with the terminal command")
# 36.3: the on-device guide renders (the whole guide on one page).
code, _hdrs, body = page("/guide/all")
heads = body.count("<h2")
chk("36.3", "PASS" if code == 200 and heads >= 5 else "FAIL", DASH["36.3"],
    "HTTP %s, %d section headings" % (code, heads))
# 26.1: the guide's new section, on the same page.
chk("26.1", "PASS" if code == 200 and "Exploring and training from scratch" in body else "FAIL",
    DASH["26.1"], "HTTP %s" % code)
# 18.2: the rendered guide opens with the pwnagotchi credit and its three links,
# before the first section heading. Only yes/no facts are printed.
at, h2 = body.find("Kestrel exists because of"), body.find("<h2")
para = body[at:].split("</p>")[0] if at >= 0 else ""
nlinks = para.count('<a href="https://')
chk("18.2", "PASS" if code == 200 and at >= 0 and (h2 < 0 or at < h2) and nlinks == 3 else "FAIL",
    DASH["18.2"], "HTTP %s, credit %s, %d link(s)" % (code, "found" if at >= 0 else "missing", nlinks))
# 19.6: the guide's census section, on the same page: the board family is sent,
# never the exact model.
text = html.unescape(body)
chk("8.5", "PASS" if code == 200 and "Prefer names." in text
    and "AP-less handshakes and the whitelist." in text else "FAIL", DASH["8.5"], "HTTP %s" % code)
chk("19.6", "PASS" if code == 200 and "random apart from the board family it carries" in text
    and "never the exact model, revision or serial number" in text else "FAIL",
    DASH["19.6"], "HTTP %s" % code)
# 3.10, 4.5 and 5.4: this beta's guide changes, on the same page (phrases
# without markup, since the page's tags are kept).
chk("3.10", "PASS" if code == 200 and "Bringing your settings back" in text
    and "sudo kestrel settings finish" in text and "which is never ticked for you" in text else "FAIL",
    DASH["3.10"], "HTTP %s" % code)
chk("4.5", "PASS" if code == 200 and "AngryOxide 0.9.5 and later, which this image ships" in text else "FAIL",
    DASH["4.5"], "HTTP %s" % code)
chk("5.4", "PASS" if code == 200 and "asks for this same password" in text else "FAIL",
    DASH["5.4"], "HTTP %s" % code)
# 6.9: the guide's section on the settings export, on the same page.
chk("6.9", "PASS" if code == 200 and "Moving your settings to a new image" in text
    and "sudo kestrel settings export -o kestrel-settings.toml" in text
    and "never carries the authorized-use acknowledgment" in text else "FAIL",
    DASH["6.9"], "HTTP %s" % code)
# 13.2: the same guide page shows links and never loads a picture.
chk("13.2", "PASS" if code == 200 and "<img" not in body and body.count("<a href=") >= 3 else "FAIL",
    DASH["13.2"], "HTTP %s, %d link(s), img %s" % (code, body.count("<a href="), "<img" in body))
# 9.2: the working indicator, once on each of three pages, and the dashboard's
# auto-refresh checks it before reloading. Markers only.
busy = {"/guide/all": (code, body)}
for path in ("/", "/plugins"):
    c2, _h2, b2 = page(path)
    busy[path] = (c2, b2)
lacking = [p for p, (c2, b2) in sorted(busy.items())
           if c2 != 200 or b2.count("id='kbusy-say'") != 1
           or b2.count("addEventListener('pageshow',clear)") != 1]
dash_body = busy["/"][1]
guarded = ("location.reload()" not in dash_body
           or "!document.documentElement.hasAttribute('data-kbusy')){location.reload();}" in dash_body)
chk("9.2", "PASS" if not lacking and guarded else "FAIL", DASH["9.2"],
    "lacking: %s; refresh %s" % (", ".join(lacking) or "none",
                                 "guarded" if guarded else "unguarded"))
# 7.6: the same three pages show the bar and the label at the tap (the rule is
# in each page's stylesheet), with no delayed label.
late = [p for p, (c2, b2) in sorted(busy.items())
        if c2 != 200 or "html[data-kbusy] .kbusy{display:block;}" not in b2 or "kbusy-in" in b2]
chk("7.6", "FAIL" if late else "PASS", DASH["7.6"], "lacking: %s" % (", ".join(late) or "none"))
# 38.1: the Census page's Status card. Only which lines are there, the state
# words and how many dated times; nothing else from the page is printed.
if "census" not in offered:
    chk("38.1", "SKIP", DASH["38.1"], "census not loaded")
else:
    code, _hdrs, body = page("/plugins/census/index")
    text = html.unescape(body)
    tether = re.search(r"Phone's Bluetooth tether: (up|down)\.", text)
    reach = re.search(r"Can read and write the census now: (yes|no|not yet)", text)
    pushed = ("Last pushed (this device's report):" in text or "Last push, " in text
              or "Reporting is off" in text)
    reading = ((cfg.get("plugins") or {}).get("census") or {}).get("read", True)
    read_ = "Last retrieved (the whole census):" in text or reading is False
    dated = len(re.findall(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC", text))
    ok = (code == 200 and (tether or "Connection: any (tether_only is off)." in text)
          and reach and pushed and read_)
    chk("38.1", "PASS" if ok else "FAIL", DASH["38.1"],
        "tether %s, reach %s, push line %s, read line %s, %d dated" % (
            tether.group(1) if tether else "-", reach.group(1) if reach else "-",
            pushed, read_, dated))
# 39.1: every plugin page the row buttons open starts with the links back. Not
# downloads (it serves capture files) or wpa-sec (it shows passphrases).
BACK = re.compile(r'<p><a href="/plugins[^"]*">&larr; Plugins</a> &middot; '
                  r'<a href="/[^"]*">Dashboard</a></p>')
targets = []
for p in s.get("plugins", []):
    if p.get("state") != "loaded" or p.get("name") in ("downloads", "wpa-sec"):
        continue
    for a in p.get("actions") or []:
        if (isinstance(a, dict) and a.get("method", "get") == "get"
                and isinstance(a.get("path"), str)):
            targets.append((p.get("name"), a["path"].lstrip("/")))
seen_pages, lacking = [], []
for name, path in targets:
    code, hdrs, body = page("/plugins/%s/%s" % (name, path))
    ctype = hdrs.get("Content-Type", "") if hdrs else ""
    if code != 200 or not ctype.startswith("text/html"):
        continue                       # an image or a download, not a page
    seen_pages.append(name)
    if not BACK.search(body):
        lacking.append(name)
if not seen_pages:
    chk("39.1", "SKIP", DASH["39.1"], "no plugin page to open")
else:
    chk("39.1", "FAIL" if lacking else "PASS", DASH["39.1"],
        ("no links: %s" % ", ".join(lacking)) if lacking else "checked: %s" % ", ".join(seen_pages))
for name in ("wpa-sec", "wigle", "backup", "remote-train", "census", "updates", "ntfy", "telegram",
             "eink-ws27", "eink-ws213", "ups-ws", "ups-wsc", "ups-wsd", "ups-wse"):
    if name in w:
        vals = ["%s=%s" % (k, v) for k, v in widget(name).items()]
        print("widget %-13s %s" % (name, ", ".join(vals)))
# 36.4 (last, since it leaves a few failed sign-ins from 127.0.0.1): wrong Basic
# credentials until the dashboard backs off, then the right ones, which it
# verified at the start of this run, still get in. The journal is only counted.
if mode not in ("basic", "system"):
    chk("36.4", "SKIP", DASH["36.4"], "web auth is %s" % mode)
else:
    import os, subprocess, time
    started = int(time.time()) - 1
    wrong = urllib.request.Request("http://127.0.0.1:%d/status.json" % port)
    wrong.add_header("Authorization", "Basic " + base64.b64encode(
        ("%s:kbc-wrong-%s" % (user, os.urandom(6).hex())).encode()).decode())
    codes, retry = [], None
    for _ in range(8):
        try:
            urllib.request.urlopen(wrong, timeout=30)
            codes.append(200)
        except urllib.error.HTTPError as exc:
            codes.append(exc.code)
            if exc.code == 429:
                retry = exc.headers.get("Retry-After")
                break
        except Exception as exc:
            codes.append(type(exc).__name__)
            break
    right, _hdrs, _body = page("/status.json")
    journal = subprocess.run(["journalctl", "-q", "--no-pager", "-o", "cat", "-u", "kestrel-daemon",
                              "--since", "@%d" % started], capture_output=True, text=True).stdout
    logged = journal.count("web: failed Basic sign-in from")
    ok = (codes[-1:] == [429] and all(c == 401 for c in codes[:-1])
          and str(retry or "").isdigit() and int(retry) > 0 and right == 200 and logged >= 1)
    chk("36.4", "PASS" if ok else "FAIL", DASH["36.4"],
        "answers %s, Retry-After %s, right credentials HTTP %s, failures logged %d"
        % (codes, retry, right, logged))
PY
printf '%s\n' "$web_pw" | /usr/bin/python3 -I "$work/dashboard.py" "$want_name" "$upd_at" 2>&1
} >>"$raw" 2>&1
web_pw=""

cat >>"$raw" <<'EOF'

===== by hand (the script can't see these) =====
2.4   optional: a face pack of your own in /etc/kestrel/faces/ still draws on
      the panel and in the View mirror, and a non-PNG file renamed to
      <face>.png shows that mood's text face instead
3.11  flash this image with a settings file exported from 1.0.14 or beta 1
      on the boot partition as kestrel-settings.toml: after the first boot
      the file is gone from the card, and sudo kestrel settings status lists what was set,
      what was left out and why, and what's still off
3.12  on the phone, the dashboard's Settings imported card lists what was on,
      each ticked; its authorized-use box starts unticked; Turn on with the
      box ticked brings them back (capture or a network plugin refuses
      without it); Not now hides the card
3.13  over SSH, sudo kestrel settings import FILE --dry-run lists without
      writing; without --dry-run it lists, then asks; sudo kestrel settings
      finish asks you to type yes, and --only capture limits it
3.14  on the phone, Advanced settings > Import settings: Preview names what
      changes and shows no secret's value; Apply sets it; the same preview
      can't be applied twice
3.15  copy an export, change its from_version to 9.9.9 and put it on the boot
      partition: after a reboot it's kept, not applied, sudo kestrel settings
      status says why, and sudo kestrel settings import --discard deletes it
3.16  on the phone, /guide's "Bringing your settings back" and its table read
      normally
4.6   on the phone, /guide's whitelist section says this image ships
      AngryOxide 0.9.5
4.7   optional, with a whitelist: over a day, AP-less handshakes come in
      again, and none for a whitelisted network
5.5   over SSH, sudo -k then sudo true asks for the password (and the beta
      check asked for it too)
5.6   the dashboard's capture switch and a plugin's enable still work, with
      no sudo involved
6.10  over SSH, sudo kestrel settings export -o kestrel-settings.toml: it says
      it wrote the file readable only by you, names any secrets it left out
      (never their values) and lists what a settings file doesn't carry; the
      file holds only settings you changed, under its [kestrel-settings]
      header, and no secret; delete it when you're done
6.11  sudo kestrel settings export --with-secrets -o with-secrets.toml asks
      first and stops on anything but y; answered y, the file holds the
      secrets; without -o it refuses to print them to the terminal; delete the
      file afterwards
6.12  on the phone, /guide's "Moving your settings to a new image" reads
      normally
7.7   in Safari on the phone, tap a control that takes a moment, such as the
      capture switch: the bar and Working... show at once and stay until the
      page comes back (on a quick page they only flash)
7.8   on the phone, the dashboard, Plugins, Agent and Captured networks pages
      open in about a second, not five or more
7.9   optional: turn the phone's tether off and on; once it's back, opening
      http://<device>:8080 on the phone still forwards to the HTTPS dashboard,
      and a rerun of the check passes 46.18
8.6   on the phone, /guide's whitelist section reads normally: "Prefer names"
      and "AP-less handshakes and the whitelist"
8.7   on this image, covered by 4.7 (AngryOxide 0.9.5 brings AP-less
      handshakes back with a whitelist)
9.3   on the phone, tap a control that takes a moment, such as the capture
      switch: a bar slides across the top with Working... until the page comes
      back, and a second tap on the same button while it shows doesn't send
      the change twice
9.4   on the dashboard, tap a link just before its 30-second refresh, or open
      a slow page across one: the page you tapped opens, and the dashboard
      doesn't reload over it
9.5   a zip from the downloads page, and a link that opens elsewhere (the
      guide's links off the device), leave no bar showing; going back to a
      page clears it
10.5   set transmit_modes = ["passive"] under [agent.action] and restart the
      agent (sudo systemctl restart kestrel-agent); over an hour of capture,
      ps -o args= -C angryoxide shows --notransmit every time, and the Agent
      page shows passive windows only; remove the line, restart, and active
      windows come back
10.6   optional: transmit_modes = ["actve"] (a typo): at start the agent's
      journal warns that it isn't a value Kestrel knows, and the windows stay
      passive
11.4   with backup set up, Back up now still mirrors the store to the remote,
      and its card reads the run as done
11.5   with remote-train set up, a remote training run still finishes, and its
      model is pulled and staged as a candidate (the card's last model
      updates)
12.3   optional: drop a model (kestrel-model.zip and its kestrel-
      model.meta.json, and if you have it kestrel-model-episodes.tar.gz) onto
      the boot partition and reboot: the files are gone from the card, the
      Agent page uses the model, and journalctl -b -u kestrel-agent-provision
      reports the import
13.3   on the phone, /guide and the dashboard's "What's new" for this beta read
      normally, and their links open
14.6   sudo kestrel plugins enable eink-ws27 --set face_pack=kestrel (or eink-
      ws213): the panel and the View mirror show the bird's face in place of
      the text face, with the voice beside it and the rows below unchanged;
      the eyes change as the mood does; the Plugins page shows face_pack read-
      only with the terminal command; --set face_pack= brings the text face
      back
14.7   optional: a pack of your own: sudo install -d /etc/kestrel/faces/mypack,
      two or three PNGs named after moods (happy.png, cool.png), --set
      face_pack=mypack and sudo systemctl restart kestrel-daemon: those moods
      show your pictures and the rest the text face; a name with no folder
      shows the reason on the card
15.3   on battery with the device idle, the UPS card reads roughly 0.3-0.6 A
      and 2-5 W; under training it rises to about 1-2 A, never several amps;
      the percent and time to shutdown read as before, and on the charger the
      card says *Charging*
16.2   optional: with no capture adapter plugged in, sudo kestrel capture
      enable stops before the acknowledgment with that message
17.5  with a USB Wi-Fi adapter plugged in (ideally a tri-band one, such as an
      MT7921U), sudo kestrel capture status names it under *adapter*, and
      capture turns on from the dashboard
18.3  on the phone, /guide's opening paragraph reads normally, and its links
      open the pwnagotchi project, the aluminum-ice fork and the comparison
      article
19.7  on the phone, the Boards card reads normally, and once this device has
      run an on-device contest that week it adds "On-device training on the
      ... family won X of Y (Z%) this week"
19.8  from a computer, python3 tools/census-report/census_report.py shows a
      Board table that counts this device's family, and an *On-device contests
      by board* table
20.2  after a from-scratch training run, pull-agent-diagnostics.sh from a
      computer lists its contest on a "local (from scratch)" row, and the
      local contests add up to the local training runs
21.6  on the phone, the Agent page's Exploring row reads normally, its tried
      count climbs over a day or two, and during an exploring window the
      agent's note says "trying ..."
21.7  optional: add explore_rate = 0 to [agent] and restart the agent (sudo
      systemctl restart kestrel-agent); the Exploring row reads "off" and no
      new "explore: trying" lines appear; then remove the line and restart
      again
22.6  sudo kestrel agent train-now --fresh starts a run the journal calls
      "manual training from scratch (asked for, N steps)", and a plain sudo
      kestrel agent train-now still fine-tunes the current model
22.7  after a day or two, the Agent page's Last contest says how often the new
      model chose like the active one, and a from-scratch candidate's figure
      is well under 100%
24.4  optional: set transmit_modes = ["passive"] in [agent.action] and restart
      the agent; the Exploring row reads "of 16", and every new "explore:
      trying" line says passive; then put the line back and restart again
25.2  with a GPS fix, capture until a handshake gets a location; then unplug
      the receiver (or lose the fix indoors); after about half a minute the
      GPS card shows no fix, and handshakes captured meanwhile get no location
      (no .gps.json beside them, nothing new on the map); plug it back in, and
      tagging resumes with the next fix
26.2  the dashboard's "What's new" for this beta reads normally
27.3  on the phone, search the by-access-point view for one of your network
      names; only rows with that name are listed; paste part of a BSSID (like
      AA:BB:CC) and it still finds the radio
29.3  with a recovered result for an AP-less capture, Captured networks shows
      it only under its own network name, labelled "· client ...", and the
      other names under that rogue address show no recovered badge
29.4  results imported before this beta still show for ordinary access points;
      import a wpa-sec file again and kestrel recovered list counts it
30.3  in the by-access-point view, a rogue address's row says "Not an access
      point" and shows no location; it isn't on the map; the e-ink AP counter
      matches the dashboard
32.3  with the census on and the tether up, turn the tether off and on again;
      at the census's next cycle (within the hour) the journal shows "census:
      the tether reconnected; opening a fresh socket" (or "the link went down
      mid-cycle"), the census reports again, and a rerun of the check passes
      32.2
33.3  on the phone, the filters fit the screen; zoom in, and Reset view sits
      in the map's top-left corner, keeps the filter you chose, and brings
      back the whole map
35.6  sudo kestrel agent train-now still starts a training run, and sudo
      kestrel remote-train now still asks for a pull (the agent's and remote-
      train's logs show them)
35.7  sudo kestrel plugins enable updates --set timeout=30 works from the terminal, and
      the dashboard can't change it
35.8  beta updates are now switched from the terminal: sudo kestrel plugins
      set updates beta=false stops offering betas, and beta=true offers this
      one again
36.5  on the phone, sign in with a wrong password several times; the page says
      "Too many attempts. Try again in N seconds.", and the right password
      works once you wait
36.6  import a potfile from Captured networks; it still imports, and a file
      over its limit ([recovered] max_import_mb) gets "That file is too large
      to import."
36.7  the dashboard's "What's new" for this beta reads normally
37.3  only if you update from a private repository with a token: the stable
      release (or next beta) still clones and applies
38.4  restart the daemon; the Census page still shows the last push and read
      times
39.2  on the phone, open each plugin's page from its row on the Plugins page
      and come back with the links
40.1  optional: build with sudo make image MY_PI_PASSWORD_HASH='<your hash>';
      the build log says "login: custom hash" and never shows the hash, and
      the image's pi line in /etc/shadow carries it
41.3  make the training host unreachable (shut it down or stop its SSH
      server); the remote-train card reads "can't reach or log in to the host
      (last reached ...)", and recovers when the host is back
41.4  restart the daemon; the remote-train card still shows the last model
      pulled
42.9  turn the tether off; the Census page reads "Paused: waiting for the
      phone's Bluetooth tether."; turn it on and it says "Running." again
      within a few minutes
42.10 from a computer, python3 tools/census-report/census_report.py lists this
      device's release, and the card's numbers ("Kestrels online", "Active
      today", "desktop won X of Y training contests this week") match it after
      the device's next read
43.5  stop capture from the dashboard and start it again; it comes back
      running
44.6  after a day of capture, the /agent card's Last contest shows a result,
      and pull-agent-diagnostics.sh --score (from a computer) shows contests
      from both sources with their reasons
44.8  copy pull-health.sh off the device and run it from a computer: one
      report with a verdict, AngryOxide's version, uptime and database lag,
      and no addresses, MAC addresses or names in it
45.4  if not done on 1.0.11-beta.1: after an hour somewhere busy, pull-
      health.sh shows the database lag still small and AngryOxide's memory
      roughly flat, and the Environment card keeps its count
47.1  cut 1.0.15 stable (or the next beta); this device is offered it and
      applies it in place
EOF

# ---------------------------------------------------------------- redact and save
# Written as the SSH login user into that user's private temp folder.
as_login() {
  if [ "$LOGIN_USER" = "root" ]; then "$@"; else
    setpriv --reuid="$LOGIN_USER" --regid="$LOGIN_USER" --init-groups --reset-env -- "$@"; fi
}
/usr/bin/python3 -I - "$raw" "$DEV_USER" "$LOGIN_USER" <<'PY' | as_login sh -c 'umask 077; cat > "$1"' _ "$OUT_DIR/report.txt"
import importlib.machinery, importlib.util, re, socket, sys, tomllib
text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
try:
    with open("/etc/kestrel/config.toml", "rb") as h:
        cfg = tomllib.load(h)
except Exception:
    cfg = {}
# Values a plugin declares as its default are public (upstream endpoints, the
# project's own release repo); anything else configured is the operator's own.
public = set()
try:
    loader = importlib.machinery.SourceFileLoader("plugins_ctl", "/usr/local/lib/kestrel/plugins-ctl")
    spec = importlib.util.spec_from_loader("plugins_ctl", loader)
    ctl = importlib.util.module_from_spec(spec)
    loader.exec_module(ctl)
    for decl, _src in ctl.static_plugins().values():
        for opt in (decl.get("options") or {}).values():
            if isinstance((opt or {}).get("default"), str):
                public.add(opt["default"])
except Exception:
    pass
secret_keys = {"api_key", "api_token", "api_name", "token", "password", "username",
               "topic", "chat_id"}
# Any *_token / *_topic / *_chat / *_key / *_password option is a secret too
# (ntfy's topic and token, telegram's bot_token and chat_id).
secret_suffixes = ("_token", "_topic", "_chat", "_key", "_password", "_secret")
host_keys = {"host", "train_host", "user", "train_user", "probe_url", "endpoint",
             "repo", "path", "train_path", "server", "ntfy_server", "tile_url"}
subs = []
def walk(node):
    for k, v in node.items():
        if isinstance(v, dict):
            walk(v)
        elif isinstance(v, str) and len(v) >= 3 and v not in public:
            if k in secret_keys or k.endswith(secret_suffixes):
                subs.append((v, "<secret>"))
            elif k in host_keys:
                subs.append((v, "<host>"))
walk(cfg)
try:
    hostname = socket.gethostname()
except Exception:
    hostname = ""
for value, tag in sorted(subs, key=lambda s: -len(s[0])):
    if value:
        text = text.replace(value, tag)
# The hostname often matches a path or project name (/var/lib/<name>), so only a
# standalone token is masked, never part of a path, URL or file name. The shipped
# default "kestrel" is public and is also the CLI's name, so it is left as is.
if hostname and hostname != "kestrel":
    text = re.sub(r"(?<![\w./-])%s(?![\w./-])" % re.escape(hostname), "<hostname>", text)
for name in set(sys.argv[2:]):
    if name and name != "root":
        text = re.sub(r"(?<![\w-])%s(?![\w-])" % re.escape(name), "<user>", text)
# A certificate fingerprint (colon-separated hex pairs, 8 or more) is device-
# unique: masked before the MAC pattern could take a slice of it.
text = re.sub(r"\b(?:[0-9A-Fa-f]{2}:){7,}[0-9A-Fa-f]{2}\b", "<fingerprint>", text)
text = re.sub(r"\b([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b", "<mac>", text)
text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<ipv4>", text)
text = re.sub(r"(?<![\w:])(?:[0-9A-Fa-f]{1,4}:)*[0-9A-Fa-f]{0,4}::(?:[0-9A-Fa-f]{1,4}:)*[0-9A-Fa-f]{1,4}(?![\w:])", "<ipv6>", text)
text = re.sub(r"\b(?:[0-9A-Fa-f]{1,4}:){3,7}[0-9A-Fa-f]{1,4}\b", "<ipv6>", text)
# Coordinates: a "lat, lon" pair, or a number after a lat/lon/latitude/longitude
# label. Other decimals (rewards, timings) are left alone.
text = re.sub(r"-?\b\d{1,3}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}\b", "<coord>, <coord>", text)
text = re.sub(r"(?i)\b(lat|lon|lng|latitude|longitude)([^\w-]{1,4})-?\d{1,3}\.\d+", r"\1\2<coord>", text)
text = re.sub(r"/var/lib/kestrel/capture/[^\n]*?\.(hc22000|pcapng|kismet)", r"<store>/<file>.\1", text)
sys.stdout.write(text)
PY
echo "kbc: report written"
