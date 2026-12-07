#!/bin/sh
# The HelixScreen part of the PrintWarden printer plugin: links
# <config>/helixscreen/plugins/printwarden to this repository's
# helixscreen/printwarden folder, so HelixScreen loads it through Moonraker
# and updates of the repository update it too.
#
#   helixscreen/link.sh CONFIG_DIR [OWNER]     link (install.sh runs this)
#   helixscreen/link.sh --remove CONFIG_DIR    remove the link (uninstall)
#
# Only printers with HelixScreen get it: without a <config>/helixscreen
# folder this does nothing. Installed HelixScreen later? Run the installer
# again. Then turn the plugin on in HelixScreen: Settings > Plugins >
# PrintWarden.

set -eu

ID=printwarden
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
REPO=$(dirname -- "$HERE")

msg() { echo "printwarden (HelixScreen): $*"; }

# Moonraker answers HelixScreen's plugin sync only on a file event in the
# plugins folder: make one, so the screen picks up the plugin without a restart.
nudge() {
    command -v curl > /dev/null 2>&1 || return 0
    url="http://127.0.0.1:7125/server/files/directory?path=config/helixscreen/plugins/.sync"
    curl -s -m 5 -X POST "$url" > /dev/null 2>&1 || return 0
    curl -s -m 5 -X DELETE "$url" > /dev/null 2>&1 || true
}

if [ "${1:-}" = "--remove" ]; then
    TARGET="${2:?config dir}/helixscreen/plugins/$ID"
    if [ -L "$TARGET" ]; then
        case "$(readlink "$TARGET")" in
            */helixscreen/$ID)
                rm "$TARGET"
                nudge
                msg "removed $TARGET" ;;
            *) msg "$TARGET is not this plugin's link; left alone" ;;
        esac
    fi
    exit 0
fi

CONFIG_DIR="${1:?config dir}"
OWNER="${2:-}"
if [ ! -d "$CONFIG_DIR/helixscreen" ]; then
    msg "no HelixScreen here ($CONFIG_DIR/helixscreen), skipped"
    exit 0
fi
[ -f "$HERE/$ID/manifest.json" ] || { msg "no $ID/manifest.json next to this script" >&2; exit 1; }
CONFIG_REAL=$(CDPATH= cd -- "$CONFIG_DIR" && pwd -P)

# Relative when the repository is inside the config folder (Zmod's
# mod_data/plugins), so the link resolves the same inside and outside Zmod's
# chroot; absolute otherwise.
case "$REPO/" in
    */mod_data/plugins/*) SOURCE="../../mod_data/plugins/$(basename "$REPO")/helixscreen/$ID" ;;
    "$CONFIG_REAL"/*) SOURCE="../../${REPO#"$CONFIG_REAL"/}/helixscreen/$ID" ;;
    *) SOURCE="$HERE/$ID" ;;
esac

PLUGINS="$CONFIG_REAL/helixscreen/plugins"
TARGET="$PLUGINS/$ID"
if [ ! -d "$PLUGINS" ]; then
    mkdir -p "$PLUGINS"
    [ -z "$OWNER" ] || chown "$OWNER" "$PLUGINS" 2> /dev/null || true
fi
if [ -L "$TARGET" ]; then
    rm "$TARGET"
elif [ -e "$TARGET" ]; then
    # A copy installed by hand: kept next to the plugins folder, not in it
    # (HelixScreen would see a second plugin).
    BACKUP="$CONFIG_REAL/helixscreen/$ID-plugin-backup-$(date +%Y%m%d-%H%M%S)"
    mv "$TARGET" "$BACKUP"
    msg "moved the copy that was there to $BACKUP"
fi
ln -s "$SOURCE" "$TARGET"
[ -z "$OWNER" ] || chown -h "$OWNER" "$TARGET" 2> /dev/null || true
if [ ! -f "$TARGET/manifest.json" ]; then
    rm "$TARGET"
    msg "the link $TARGET -> $SOURCE does not resolve" >&2
    exit 1
fi
nudge
msg "linked $TARGET -> $SOURCE. Turn it on in HelixScreen: Settings > Plugins > PrintWarden"
