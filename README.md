# PrintWarden printer plugin (printwarden-klipper)

The printer side of [PrintWarden](https://github.com/DIEHARDave/PrintWarden).

The PrintWarden server watches your printers from outside, through Moonraker
and the camera: failure detection, timelapses, notifications. This Klipper
plugin covers what can only be done on the printer: running a check at a
fixed point in a print, before the printer moves, and talking to the server
while it does.

> **Status: early (0.1.0-dev).** It pairs with the server, keeps its
> settings, reports its state and asks the server about the bed before each
> print. The server's empty-bed check itself and the timelapse checks come
> next; see the
> [plan](https://github.com/DIEHARDave/PrintWarden/blob/main/docs/printer-plugin-plan.md).

## Bed check at print start

Before a print starts, the plugin asks PrintWarden whether the bed is clear.
It waits for the answer (up to `timeout`, 20 s) before anything runs.

* **Clear:** the print starts as usual.
* **May not be clear:** the print is **held before it starts**. Not even the
  start macro runs, so nothing homes, heats or moves. (Zmod's print start
  homes and lifts Z before the file starts, and the AD5X homes Z on the
  bed.) Mainsail, Fluidd and HelixScreen show a dialog with **Bed is clear,
  start** and **Cancel print**. PrintWarden sends a notification with the
  camera picture, and its page shows the same two buttons. `RESUME` from any
  screen also starts the held print.
* **PrintWarden can't be reached:** see the `unreachable` setting below.

The check runs only on a paired printer, and only for prints started
through `SDCARD_PRINT_FILE` (every print Moonraker starts: Fluidd,
Mainsail, HelixScreen, OrcaSlicer upload-and-print). On Zmod, Moonraker's
print start runs `_ZSDCARD_PRINT_FILE` first, which homes for the IFS color
map before it runs `SDCARD_PRINT_FILE`, so the check runs there, before it.
That also covers Flashforge's own senders (Flash Studio, OrcaSlicer's
Flashforge host type), which reach Klipper through Zmod's orca_ff service.
On the Snapmaker U1, Snapmaker Orca and the Snapmaker app start prints with
`SDCARD_PRINT_FILE_WITH_PARAMETERS`; the check runs there too, and a held
print starts later with every parameter as sent.

### Teaching it the empty bed

PrintWarden compares the camera picture with pictures of the same bed when
empty. Save them from the printer with the bed clear:

```
PRINTWARDEN_BED_EMPTY PLATE="Textured PEI" Z=120
```

`PLATE` names the build plate (save one set per plate you use). `Z` moves the
bed to that height first, homing first when needed, so a bed that sits out of
the camera's view after homing can be brought into it. Without `Z` the bed
stays where it is. Draw the bed area on PrintWarden's page once (AI Monitor
card, **Bed check**). A check that moved to a height compares only with
pictures saved at that height (within 3 mm); other checks use the pictures
saved without a height, plus those near the bed's current height.

### More checks during the print start

The check before the print starts sees the bed wherever it was left, which
on some printers is out of the camera's view. Add checks to the slicer's
machine start G-code, where the bed is in view:

```
G28
PRINTWARDEN_CHECK Z=120              ; after homing: bed moved to Z=120, checked
...
PRINTWARDEN_CHECK STAGE=before_mesh  ; last check, before leveling or purging
BED_MESH_CALIBRATE
```

`PRINTWARDEN_CHECK Z=<height>` moves there only when Z is homed (otherwise it
checks where the bed is). Pick a height at or above where the start G-code
already has the nozzle, so nothing moves toward what may be on the bed. Save
an empty-bed picture at the same height (`PRINTWARDEN_BED_EMPTY Z=120`).

When the bed may not be clear and the printer's Bed check is **Alert +
pause**, `PRINTWARDEN_CHECK` **stops the print**: it turns the heaters off and
ends the file with an error, so nothing after it runs. (A pause would let the
rest of the start macro run, and the G-code that waits for an answer would
block the screen.) With **Alert**, PrintWarden notifies and the print goes on.
`STAGE` is a label shown in PrintWarden's notification and log; the default
is `check`. Run by hand without a print, the command reports what it found.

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

### Kiln OS (AD5X)

Over SSH, as root:

```sh
su -s /bin/sh klipper -c "git clone https://github.com/DIEHARDave/printwarden-klipper.git /data/ad5x/plugins/printwarden"
```

Then in the console:

```gcode
ENABLE_PLUGIN NAME=printwarden
```

Kiln adds the update entry to Software Updates by itself. Your own options
go in a `[printwarden]` section in `local.cfg`. To remove it:
`DISABLE_PLUGIN NAME=printwarden`, then delete the folder.

### FLSUN T1 / T1 Pro

As user `pi`, the same as other Klipper printers:

```sh
cd ~
git clone https://github.com/DIEHARDave/printwarden-klipper.git
~/printwarden-klipper/klipper/install.sh
```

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

### Snapmaker U1 (paxx12's Extended Firmware)

The U1 has no git and no Software Updates entry. Over SSH, as root:

```sh
curl -fsSL https://raw.githubusercontent.com/DIEHARDave/printwarden-klipper/main/snapmaker_u1/update.sh   | REPO_DIR=/oem/printer_data/printwarden-klipper bash -s main
```

It downloads the plugin to `/oem/printer_data/printwarden-klipper`, links
the module into Klipper, links `printwarden.cfg` into `extended/klipper/`
and restarts Klipper. It also creates `/oem/.debug`, which keeps the root
overlay (and the module link) across reboots. A firmware update removes
the link: run `snapmaker_u1/install.sh` again afterwards.

To update: `bash /oem/printer_data/printwarden-klipper/snapmaker_u1/update.sh`
(the newest release, or `main` while there is none). To remove it:
`bash /oem/printer_data/printwarden-klipper/snapmaker_u1/uninstall.sh`.

The U1 has no `[save_variables]`, so settings go in `printwarden.json` with
the pairing. Options of your own go in a `[printwarden]` section in
`extended/klipper/printwarden_user.cfg`.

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
| `unreachable` | `continue`, `pause` | `continue` | What happens when PrintWarden can't be reached at a print start. `continue`: a warning in the console, and the print runs. `pause`: the print is held before it starts, as above, until you start or cancel it. |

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
| `PRINTWARDEN_BED_OK` | Start the held print; with none held, skip the check for the next print |
| `PRINTWARDEN_CANCEL` | Drop the held print |
| `PRINTWARDEN_BED_EMPTY [PLATE=<name>] [Z=<height>]` | Save the empty bed as PrintWarden's reference (homes and moves to Z first when given); not during a print |
| `PRINTWARDEN_CHECK [Z=<height>] [STAGE=<label>]` | Check the bed now, for the start G-code; stops the print if it may not be clear |

The state is in `printer.printwarden`, so Fluidd, Mainsail, HelixScreen
and the server can all read it: `version`, `platform`, `paired`, `server`,
`printer_name`, `server_ok`, `server_checked`, `last_error`, `gate`
(`idle`, `checking` or `held`), `gate_message`, `gate_result`,
`gate_since`, `settings`, `setting_sources`.

## Development

```sh
python -m pytest tests
```

The module uses only the standard library and Python 3.7 syntax. Klipper
does not reload it on `RESTART`: after an update, restart the Klipper
service or reboot the printer.

## License

GPLv3, like Klipper.
