#!/bin/sh
# The HelixScreen part of the PrintWarden printer plugin on Kiln OS, as root
# (ENABLE_PLUGIN NAME=printwarden ROOT=1, and root/update.sh): link
# config/helixscreen/plugins/printwarden to the plugin's helixscreen/printwarden
# folder, where HelixScreen is installed. The link goes through config/plugins
# (Kiln's link to /data/ad5x/plugins), so it stays inside Moonraker's config
# root. Nothing from the plugin folder is run: it is only checked and linked to.

set -eu

CONFIG=/home/klipper/printer_data/config
ID=printwarden

msg() { echo "printwarden (HelixScreen): $*"; }
die() { echo "printwarden (HelixScreen): ERROR: $*" >&2; exit 1; }

case "${PLUGIN:-}" in
    "" | *[!A-Za-z0-9_-]*) die "unexpected plugin name '${PLUGIN:-}'" ;;
esac
if [ ! -d "$CONFIG/helixscreen" ]; then
    msg "no HelixScreen here ($CONFIG/helixscreen), skipped"
    exit 0
fi
[ -f "/data/ad5x/plugins/$PLUGIN/helixscreen/$ID/manifest.json" ] \
    || die "no helixscreen/$ID/manifest.json in /data/ad5x/plugins/$PLUGIN"
[ -L "$CONFIG/plugins" ] || die "$CONFIG/plugins is not Kiln's link to /data/ad5x/plugins"

SOURCE="../../plugins/$PLUGIN/helixscreen/$ID"
PLUGINS="$CONFIG/helixscreen/plugins"
TARGET="$PLUGINS/$ID"
if [ ! -d "$PLUGINS" ]; then
    mkdir "$PLUGINS"
    chown klipper:klipper "$PLUGINS"
fi
if [ -L "$TARGET" ]; then
    rm "$TARGET"
elif [ -e "$TARGET" ]; then
    # A copy put there by hand: kept next to the plugins folder, not in it
    # (the screen would see a second plugin).
    BACKUP="$CONFIG/helixscreen/$ID-plugin-backup-$(date +%Y%m%d-%H%M%S)"
    mv "$TARGET" "$BACKUP"
    msg "moved the copy that was there to $BACKUP"
fi
ln -s "$SOURCE" "$TARGET"
chown -h klipper:klipper "$TARGET"
if [ ! -f "$TARGET/manifest.json" ]; then
    rm "$TARGET"
    die "the link $TARGET -> $SOURCE does not resolve"
fi
msg "linked $TARGET -> $SOURCE. Turn it on in HelixScreen: Settings > Plugins > PrintWarden"
