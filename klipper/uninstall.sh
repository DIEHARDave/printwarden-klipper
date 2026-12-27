#!/bin/bash
# Removes what klipper/install.sh added: the module links, the printer.cfg
# include, the printwarden.cfg link, the Moonraker update entry and the
# HelixScreen part. Leaves the clone, the pairing (printwarden.json) and the
# saved settings in place. DeltaKit Updater runs it when the plugin is turned
# off. Run it as the user Klipper runs as (not root).
#
#   ~/printwarden-klipper/klipper/uninstall.sh

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
KLIPPER_DIRS="${KLIPPER_DIR:-${HOME}/klipper-upstream ${HOME}/klipper}"
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
PLUGIN_INCLUDES="${CONFIG_DIR}/deltakit_plugin_includes.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# drop_include FILE LINE: takes LINE out of FILE, and the blank line
# install.sh put next to it (after it, above SAVE_CONFIG's block; before it,
# at the end of a file).
drop_include() {
    awk -v line="$2" '
        function flush() { if (have) print held; have = 0 }
        pending && $0 == "" { pending = 0; next }
        pending { if (have && held == "") have = 0; pending = 0 }
        $0 == line { pending = 1; next }
        { flush(); held = $0; have = 1 }
        END { if (pending && have && held == "") have = 0; flush() }' "$1" > "$1.printwarden.tmp"
    cat "$1.printwarden.tmp" > "$1"
    rm -f "$1.printwarden.tmp"
}

[ "$(id -u)" -ne 0 ] || die "run as the user Klipper runs as, not root (sudo is used where needed)"

state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) die "a print is $state; run this when the printer is idle" ;;
esac

msg "Removing the HelixScreen part"
sh "${REPO_DIR}/helixscreen/link.sh" --remove "$CONFIG_DIR" || true

msg "Removing the Klipper module"
for klipper in $KLIPPER_DIRS; do
    link="${klipper}/klippy/extras/printwarden.py"
    [ -L "$link" ] && rm -f "$link"
    exclude="${klipper}/.git/info/exclude"
    if [ -f "$exclude" ]; then
        sed -i '\#^klippy/extras/printwarden\.py$#d' "$exclude"
    fi
done

msg "Removing the printwarden.cfg include"
for cfg in "$PRINTER_CFG" "$PLUGIN_INCLUDES"; do
    [ -f "$cfg" ] && grep -qxF "[include printwarden.cfg]" "$cfg" || continue
    cp "$cfg" "${cfg}.printwarden.bak"
    drop_include "$cfg" "[include printwarden.cfg]"
done
[ -L "${CONFIG_DIR}/printwarden.cfg" ] && rm -f "${CONFIG_DIR}/printwarden.cfg"

msg "Removing the Moonraker update manager entry"
if [ -f "$MOONRAKER_CONF" ] && grep -qxF '[include printwarden-klipper.conf]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.printwarden.bak"
    drop_include "$MOONRAKER_CONF" "[include printwarden-klipper.conf]"
fi
rm -f "${CONFIG_DIR}/printwarden-klipper.conf"

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
sudo systemctl restart klipper

msg "Done. A [printwarden] section of your own in printer.cfg would stop Klipper: remove it too."
