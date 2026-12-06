# PrintWarden printer plugin (printwarden-klipper)

The printer side of [PrintWarden](https://github.com/DIEHARDave/PrintWarden).

The PrintWarden server watches your printers from outside, through Moonraker
and the camera: failure detection, timelapses, notifications. This Klipper
plugin covers what can only be done on the printer: running a check at a
fixed point in a print, before the printer moves, and talking to the server
while it does.

> **Status: early skeleton (0.1.0-dev).** It pairs with the server, keeps
> its settings and reports its state. The bed check at print start and the
> timelapse checks come next; see the
> [plan](https://github.com/DIEHARDave/PrintWarden/blob/main/docs/printer-plugin-plan.md).

## Install

### Zmod (AD5X, Creator 5 Pro)

1. Add the section in
   [`printwarden-klipper.moonraker.conf.example`](printwarden-klipper.moonraker.conf.example)
   to `mod_data/user.moonraker.conf`, then restart Moonraker.
2. Run:
   ```gcode
   ENABLE_PLUGIN name=printwarden
   ```

To remove it: `DISABLE_PLUGIN name=printwarden`.

### Other Klipper printers

For mainline Klipper and Moonraker (KIAUH-style: `~/klipper`,
`~/printer_data`), as the user Klipper runs as:

```sh
cd ~
git clone https://github.com/DIEHARDave/printwarden-klipper.git
~/printwarden-klipper/klipper/install.sh
```

The installer links the module, adds `[include printwarden.cfg]` to
`printer.cfg` (a backup is kept as `printer.cfg.printwarden.bak`), adds the
update entry to Software Updates and restarts Moonraker and Klipper. Other
paths: set `PRINTER_DATA=...` and `KLIPPER_DIR=...` before the command.

Kiln OS, the FLSUN T1 and the Snapmaker U1 follow.

## Pairing

PrintWarden pairs with the printer by itself while the printer is idle. To
pair by hand:

```gcode
PRINTWARDEN_PAIR SERVER=http://192.168.1.10:8095 NAME=AD5X-1
```

`NAME` is the printer's name on PrintWarden. The pairing is saved in
`printwarden.json` next to `printer.cfg`. `PRINTWARDEN_UNPAIR` forgets it.

## Settings

| Setting | Values | Default | What it does |
|---|---|---|---|
| `unreachable` | `continue`, `pause` | `continue` | What happens when PrintWarden can't be reached at a print start. `continue`: a warning in the console, and the print runs. `pause`: the print waits at its start until you resume it. |

Change a setting with:

```gcode
PRINTWARDEN_SET UNREACHABLE=pause
```

It is saved in `variables.cfg` as `printwarden_unreachable = 'pause'` when
the printer has `[save_variables]` (Zmod, Kiln OS and the T1 do). Otherwise
it goes in `printwarden.json`. You can also put `unreachable: pause` in your
own `[printwarden]` section. A saved value takes precedence over that.

`PRINTWARDEN_STATUS` shows the server, whether it answered, and each
setting with where its value came from.

## Commands

| Command | What it does |
|---|---|
| `PRINTWARDEN_STATUS` | Plugin version, server and settings |
| `PRINTWARDEN_SET UNREACHABLE=continue\|pause` | Change a setting |
| `PRINTWARDEN_PAIR SERVER=<url> [NAME=<printer>]` | Pair with a PrintWarden server |
| `PRINTWARDEN_UNPAIR` | Forget the server |

The state is in `printer.printwarden`, so Fluidd, Mainsail, HelixScreen
and the server can all read it: `version`, `platform`, `paired`, `server`,
`printer_name`, `server_ok`, `server_checked`, `last_error`, `gate`,
`settings`, `setting_sources`.

## Development

```sh
python -m pytest tests
```

The module uses only the standard library and Python 3.7 syntax. Klipper
does not reload it on `RESTART`: after an update, restart the Klipper
service or reboot the printer.

## License

GPLv3, like Klipper.
