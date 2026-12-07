#!/bin/sh
# Run by Zmod after Moonraker's update manager pulls a new version. Zmod
# matches the update entry to this folder by name: [update_manager
# printwarden]. install.sh is idempotent: it keeps the module links and
# links the HelixScreen part again, which tells the screen to load the new
# files. (Kiln OS runs root/update.sh instead.)
[ -d /usr/data/zmod ] || exit 0
cd "$(dirname "$0")" && ./install.sh
