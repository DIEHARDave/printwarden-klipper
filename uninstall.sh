#!/bin/sh
# PrintWarden printer plugin uninstall, as root.
#
# Zmod: DISABLE_PLUGIN name=printwarden runs this; it removes the extras
# links. printwarden.json (pairing) and the printwarden_* variables in
# variables.cfg are kept.

[ -f /usr/data/zmod/zmod/.shell/0.sh ] && . /usr/data/zmod/zmod/.shell/0.sh

set -eu

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
MODULE=printwarden.py

for EXTRAS_DIR in \
    /usr/prog/klipper/klippy/extras \
    /usr/data/zmod/klipper/klippy/extras \
    ${KLIPPER_DIR:+"$KLIPPER_DIR/klippy/extras"}
do
    target="$EXTRAS_DIR/$MODULE"
    [ -L "$target" ] || continue
    # Only remove the link if it is this plugin's.
    if [ "$(readlink "$target")" = "$PLUGIN_DIR/$MODULE" ] \
        || [ "$(readlink -f "$target" || true)" = "$PLUGIN_DIR/$MODULE" ]; then
        rm "$target"
    fi
done
echo "printwarden Klipper module links removed"
for d in /opt/config /usr/data/config; do
    if [ -d "$d/mod_data" ]; then
        sh "$PLUGIN_DIR/helixscreen/link.sh" --remove "$d" || true
        break
    fi
done
