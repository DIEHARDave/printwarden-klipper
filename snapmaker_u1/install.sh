#!/bin/bash
# PrintWarden printer plugin (printwarden-klipper) on the Snapmaker U1 with
# paxx12's Extended Firmware. The U1 has no git: copy the repository onto
# the printer (or use snapmaker_u1/update.sh), then as root:
#
#   bash /oem/printer_data/printwarden-klipper/snapmaker_u1/install.sh
#
# What it does: links the Klipper module into klippy/extras; makes the root
# overlay survive reboots by creating /oem/.debug (paxx12's flag: without it
# every reboot drops the link and Klipper stops on the unknown [printwarden]
# section; Extended Firmware's "Reset Extended" removes the flag); links
# printwarden.cfg into extended/klipper/ (printer.cfg includes that folder);
# restarts Klipper. A firmware update removes the module link: run this
# again afterwards. snapmaker_u1/uninstall.sh undoes it. Running it again is
# safe.
#
# Settings: the U1 has no [save_variables], so PRINTWARDEN_SET saves them in
# printwarden.json next to printer.cfg, with the pairing. Options of your
# own go in a [printwarden] section in extended/klipper/printwarden_user.cfg
# (loaded after printwarden.cfg, so yours win).

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KLIPPER_DIR="${KLIPPER_DIR:-/home/lava/klipper}"
EXTENDED="${EXTENDED:-/home/lava/printer_data/config/extended}"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"
[ -d "${KLIPPER_DIR}/klippy/extras" ] || die "no Klipper at ${KLIPPER_DIR}"
[ -f "${KLIPPER_DIR}/klippy/extras/print_task_config.py" ] || die "no print_task_config: this is not a Snapmaker U1"
[ -d "${EXTENDED}/klipper" ] || die "${EXTENDED}/klipper missing: this needs paxx12's Extended Firmware"

state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) die "a print is $state; run this when the printer is idle" ;;
esac

msg "Linking the Klipper module"
ln -sfn "${REPO_DIR}/printwarden.py" "${KLIPPER_DIR}/klippy/extras/printwarden.py"
chown -h lava:lava "${KLIPPER_DIR}/klippy/extras/printwarden.py" 2> /dev/null || true

if [ ! -f /oem/.debug ]; then
    msg "Keeping the root overlay across reboots (/oem/.debug)"
    touch /oem/.debug
    touch "${REPO_DIR}/.debug_set_by_install"
    sync
fi

msg "Linking printwarden.cfg into ${EXTENDED}/klipper"
ln -sfn "${REPO_DIR}/printwarden.cfg" "${EXTENDED}/klipper/printwarden.cfg"
chown -h lava:lava "${EXTENDED}/klipper/printwarden.cfg" 2> /dev/null || true

msg "Linking the HelixScreen part"
sh "${REPO_DIR}/helixscreen/link.sh" /home/lava/printer_data/config lava:lava \
    || echo "The HelixScreen part was not linked; the printer part is installed."

msg "Restarting Klipper"
/etc/init.d/S60klipper restart

msg "Done. PrintWarden pairs with the printer by itself; run PRINTWARDEN_STATUS in the console."
echo "    Update: bash ${REPO_DIR}/snapmaker_u1/update.sh"
echo "    Undo:   bash ${REPO_DIR}/snapmaker_u1/uninstall.sh"
