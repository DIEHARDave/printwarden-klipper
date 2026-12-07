#!/bin/bash
# Removes the PrintWarden printer plugin from the Snapmaker U1. Leaves the
# repository folder, the pairing and the settings (printwarden.json) in
# place. As root.

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KLIPPER_DIR="${KLIPPER_DIR:-/home/lava/klipper}"
EXTENDED="${EXTENDED:-/home/lava/printer_data/config/extended}"

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }

state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) echo "a print is $state; run this when the printer is idle" >&2; exit 1 ;;
esac

sh "${REPO_DIR}/helixscreen/link.sh" --remove /home/lava/printer_data/config || true
rm -f "${EXTENDED}/klipper/printwarden.cfg"
rm -f "${KLIPPER_DIR}/klippy/extras/printwarden.py"
# The overlay flag only goes if install.sh set it (other plugins may need it).
if [ -f "${REPO_DIR}/.debug_set_by_install" ]; then
    rm -f /oem/.debug "${REPO_DIR}/.debug_set_by_install"
    sync
    echo "Removed /oem/.debug: the root overlay resets again on the next reboot"
fi
/etc/init.d/S60klipper restart
echo "Done. A [printwarden] section in extended/klipper/printwarden_user.cfg would stop Klipper: remove it too."
