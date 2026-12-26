#!/bin/bash
# PrintWarden printer plugin installer for any Klipper printer with Moonraker
# (Sovol, Voron, RatRig, ...). Zmod has its own install path; see README.md.
#
#   cd ~ && git clone https://github.com/DIEHARDave/printwarden-klipper.git
#   ~/printwarden-klipper/klipper/install.sh
#
# Run it as the user Klipper runs as (not root); sudo is used for the
# service restarts. Running it again is safe.
#
# Environment: PRINTER_DATA (default ~/printer_data), KLIPPER_DIR (default:
# ~/klipper, and ~/klipper-upstream too where it exists: the FLSUN T1 with
# upstream Klipper runs that one).

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
KLIPPER_DIRS="${KLIPPER_DIR:-${HOME}/klipper-upstream ${HOME}/klipper}"
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
# Where plugins' [include] lines go on FLSun printers with DeltaKit Klipper; the
# DeltaKit Updater makes this file. Without it, they go in printer.cfg.
PLUGIN_INCLUDES="${CONFIG_DIR}/deltakit_plugin_includes.cfg"
INCLUDE_CFG="$PRINTER_CFG"
[ ! -f "$PLUGIN_INCLUDES" ] || INCLUDE_CFG="$PLUGIN_INCLUDES"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
INCLUDE="[include printwarden.cfg]"
SAVE_MARK="#*# <---------------------- SAVE_CONFIG ---------------------->"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run as the user Klipper runs as, not root (sudo is used where needed)"
[ -f "$PRINTER_CFG" ] || die "$PRINTER_CFG not found (set PRINTER_DATA)"
[ -f "$MOONRAKER_CONF" ] || die "$MOONRAKER_CONF not found (set PRINTER_DATA)"

msg "Linking the Klipper module"
linked=0
for klipper in $KLIPPER_DIRS; do
    [ -d "${klipper}/klippy/extras" ] || continue
    ln -sfn "${REPO_DIR}/printwarden.py" "${klipper}/klippy/extras/printwarden.py"
    linked=1
    exclude="${klipper}/.git/info/exclude"
    if [ -d "$(dirname "$exclude")" ] && ! grep -qx "klippy/extras/printwarden.py" "$exclude" 2> /dev/null; then
        # Keeps Moonraker from calling Klipper's checkout dirty.
        echo "klippy/extras/printwarden.py" >> "$exclude"
    fi
done
[ "$linked" = 1 ] || die "no Klipper found in ${KLIPPER_DIRS} (set KLIPPER_DIR)"

msg "Including printwarden.cfg in $(basename "$INCLUDE_CFG")"
ln -sfn "${REPO_DIR}/printwarden.cfg" "${CONFIG_DIR}/printwarden.cfg"
if ! grep -qsF "$INCLUDE" "$PRINTER_CFG" "$PLUGIN_INCLUDES"; then
    cp "$INCLUDE_CFG" "${INCLUDE_CFG}.printwarden.bak"
    # Above SAVE_CONFIG's block, which must stay last.
    awk -v inc="$INCLUDE" -v mark="$SAVE_MARK" '
        !done && index($0, mark) == 1 { print inc; print ""; done = 1 }
        { print }
        END { if (!done) { print ""; print inc } }' "${INCLUDE_CFG}.printwarden.bak" > "$INCLUDE_CFG"
fi

msg "Adding the Moonraker update manager entry"
if [ ! -f "${CONFIG_DIR}/printwarden-klipper.conf" ]; then
    sed "s#@REPO_DIR@#${REPO_DIR}#" "${REPO_DIR}/klipper/printwarden-klipper.conf" \
        > "${CONFIG_DIR}/printwarden-klipper.conf"
fi
if ! grep -q '^\[include printwarden-klipper\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.printwarden.bak"
    printf '\n[include printwarden-klipper.conf]\n' >> "$MOONRAKER_CONF"
fi

msg "Linking the HelixScreen part (only where HelixScreen is installed)"
sh "${REPO_DIR}/helixscreen/link.sh" "$CONFIG_DIR" \
    || echo "The HelixScreen part was not linked; the printer part is installed."

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) echo "A print is $state; the plugin starts at Klipper's next restart." ;;
    *) sudo systemctl restart klipper ;;
esac

msg "Done. Run PRINTWARDEN_STATUS in the console."
