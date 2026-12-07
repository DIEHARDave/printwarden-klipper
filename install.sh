#!/bin/sh
# PrintWarden printer plugin install, as root.
#
# Zmod: ENABLE_PLUGIN name=printwarden runs this. It links printwarden.py
# into Klipper's extras directories; Zmod includes printwarden.cfg.
#
# Other Klipper printers: klipper/install.sh.

# Zmod's environment provides KLIPPER_DIR for the Klipper build that is running.
[ -f /usr/data/zmod/zmod/.shell/0.sh ] && . /usr/data/zmod/zmod/.shell/0.sh

set -eu

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
MODULE=printwarden.py
SOURCE="$PLUGIN_DIR/$MODULE"

zmod_install() {
    # The AD5X can have both the native Klipper and Zmod's Klipper 13: link
    # into every extras directory rather than guessing which one runs.
    linked=0
    done_dirs=""
    for EXTRAS_DIR in \
        /usr/prog/klipper/klippy/extras \
        /usr/data/zmod/klipper/klippy/extras \
        ${KLIPPER_DIR:+"$KLIPPER_DIR/klippy/extras"}
    do
        [ -d "$EXTRAS_DIR" ] || continue
        # KLIPPER_DIR is usually one of the two above: link each directory once
        case " $done_dirs " in *" $(readlink -f "$EXTRAS_DIR") "*) continue ;; esac
        done_dirs="$done_dirs $(readlink -f "$EXTRAS_DIR")"
        TARGET="$EXTRAS_DIR/$MODULE"
        # A dangling link can't be a working module: safe to replace.
        if [ -L "$TARGET" ] && [ ! -e "$TARGET" ]; then
            rm "$TARGET"
        fi
        if [ -L "$TARGET" ]; then
            if [ "$(readlink -f "$TARGET")" != "$SOURCE" ]; then
                echo "Refusing to replace another symlink: $TARGET -> $(readlink "$TARGET")" >&2
                exit 1
            fi
        elif [ -e "$TARGET" ]; then
            echo "Refusing to replace an existing Klipper module: $TARGET" >&2
            exit 1
        else
            ln -s "$SOURCE" "$TARGET"
        fi
        linked=$((linked + 1))
        echo "printwarden linked in $EXTRAS_DIR"
    done
    if [ "$linked" -eq 0 ]; then
        echo "Could not find a Zmod Klipper extras directory" >&2
        exit 1
    fi
    echo "printwarden installed"
}

zmod_config() {
    # /opt/config and /usr/data/config are the same folder on Zmod
    for d in /opt/config /usr/data/config; do
        if [ -d "$d/mod_data" ]; then
            echo "$d"
            return
        fi
    done
}

if [ -d /usr/data/zmod ]; then
    zmod_install
    # The HelixScreen part, where HelixScreen is installed
    config=$(zmod_config)
    if [ -n "$config" ]; then
        sh "$PLUGIN_DIR/helixscreen/link.sh" "$config" \
            || echo "printwarden: the HelixScreen part was not linked (the printer part is installed)" >&2
    fi
else
    echo "install.sh is for Zmod. Other Klipper printers: klipper/install.sh (see README)" >&2
    exit 1
fi
