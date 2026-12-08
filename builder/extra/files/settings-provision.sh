#!/bin/bash
# Bring back settings from a file staged on the boot partition, once, before
# the daemon, capture and the agent start. Runs from
# kestrel-settings-provision.service when the file exists. The third boot seed,
# after kestrel-wifi.txt and kestrel-whitelist.txt.
#
# File: /boot/firmware/kestrel-settings.toml, made on the old image with
#   sudo kestrel settings export [--with-secrets] -o kestrel-settings.toml
#
# plugins-ctl does the work: it first moves the file off the FAT partition into
# the root-only /var/lib/kestrel/settings-import/staged/ (like the Wi-Fi seed,
# so secrets don't stay on the card), then checks every setting and writes
# config.toml at once or not at all. Capture, the agent and plugins that send
# data stay off; 'kestrel settings finish' (or the dashboard) turns them back
# on with the acknowledgment. A refused file is kept until
# 'kestrel settings import --retry' or '--discard'.
set -euo pipefail
# shellcheck source=common.sh
. "${PWN_LIB_DIR:-/usr/local/lib/kestrel}/common"

file=${1:-/boot/firmware/kestrel-settings.toml}
[ -f "$file" ] || exit 0

PWN_CONFIG="$PWN_CONFIG" \
PWN_PLUGIN_PATHS="$PWN_PLUGINS_DIR:$PWN_PLUGINS_USER_DIR" \
PWN_AGENT_DIR="$PWN_AGENT_DIR" \
    python3 -I "$PWN_PLUGINS_CTL" import-settings --boot "$file"
log "settings import from the boot partition done; see 'kestrel settings status'"
