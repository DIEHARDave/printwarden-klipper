#!/bin/sh
# The HelixScreen part of the PrintWarden printer plugin on Kiln OS, as root:
# remove the link root/install.sh made. Its settings in HelixScreen stay.

TARGET=/home/klipper/printer_data/config/helixscreen/plugins/printwarden

if [ -L "$TARGET" ]; then
    case "$(readlink "$TARGET")" in
        ../../plugins/*/helixscreen/printwarden)
            rm "$TARGET"
            echo "printwarden (HelixScreen): removed $TARGET" ;;
        *)
            echo "printwarden (HelixScreen): $TARGET is not this plugin's link; left alone" ;;
    esac
fi
exit 0
