#!/bin/sh
# The HelixScreen part of the PrintWarden printer plugin on Kiln OS: after an
# update that changed root/, make the link again (root's copy of install.sh).
exec /bin/sh ./install.sh
