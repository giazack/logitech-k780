# Logitech K780 — F1–F12 function keys without pressing Fn

This project lets you change the behavior of the function keys
of the **Logitech K780** keyboard:

- **`function` mode (recommended, default)** → pressing **F1–F12** yields
  the normal function keys (e.g. `F5` to refresh, `F11` for
  fullscreen); pressing **Fn+F1–F12** yields the special functions
  (volume, brightness, backlight, etc.).
- **`media` mode** → factory behavior, i.e. the special functions
  take priority and the function keys require Fn.

The mode to apply (on every manual run or at login, via the
service) is chosen by editing the configuration file **`k780_fn.conf`**,
in the same directory as the script: see the dedicated section below.

The project sends directly to the HID device the report that Solaar /
Logitech Options would use to invert the Fn mode. **There is no need to
install Solaar** or any Logitech software: just Python 3 (standard
library) and the connected keyboard (USB Unifying receiver or Bluetooth).

> ⚠️ The operation is **idempotent** and does not affect other devices. The value is
> stored in the keyboard's memory, so it survives a system
> reboot; however, it may reset if the keyboard is powered off or disconnected
> (in that case, run the script manually again or, at login, the systemd service).

### How it works, briefly

1. the script reads the chosen mode from `k780_fn.conf` (or from the CLI command,
   or the default `function` if the file does not exist);
2. it looks for the K780 in `/sys/class/hidraw/*/device/uevent` (`HID_NAME` + `HID_ID`:
   Unifying receiver `Logitech K780` / bus `0003` / product `405b`, or
   direct Bluetooth `Keyboard K780` / bus `0005` / product `b33b`);
3. it opens `/dev/hidrawN` with `O_NOFOLLOW` and writes the 20-byte HID++ report
   (the "Fn inversion" command already used by Solaar/Logitech Options);
4. the keyboard stores the choice in its NVRAM: it survives a system
   reboot without any software.

---

## Structure

```
logitechk780/
├── k780_fn.py            # main script (Python, no dependencies)
├── k780_fn.conf          # configuration file (persistent Fn/no-Fn choice)
├── install.sh            # installs the script + user systemd service
├── systemd/
│   └── k780-fn.service   # systemd --user unit (oneshot, at login)
├── tests/
│   └── test_k780_fn.py   # unit tests (do not touch the hardware)
└── README.md             # this document
```

## Requirements

- **Linux** (discovery depends on `/sys/class/hidraw`, the service is
  systemd and device opening uses `O_NOFOLLOW`)
- Python 3.7+
- K780 keyboard powered on and connected to the USB Unifying receiver or via
  Bluetooth
- Write permission on the K780's `/dev/hidraw*` (the user running the script
  already has access via ACL; otherwise a udev rule or `sudo` is enough)

---

## Manual use

```bash
cd ~/SCRIPTS/logitechk780

# apply the mode chosen in k780_fn.conf
# (if the file does not exist, set "function")
python3 k780_fn.py

# restore factory behavior (media functions by default)
python3 k780_fn.py media

# force a specific device (after verifying sysfs)
python3 k780_fn.py --device /dev/hidraw3 function

# fallback short report, only use if the 20-byte report does not work
python3 k780_fn.py --short-report

# help
python3 k780_fn.py --help
```

The output messages and return codes are:

| Code | Meaning |
|--------|-------------|
| `0`    | success |
| `1`    | device error (not found, permissions, partial write) |
| `2`    | bad usage (invalid CLI arguments or invalid `k780_fn.conf`) |

If the keyboard is not detected immediately, the script waits up to **5 seconds**
before reporting it as missing.

---

## Configuration file `k780_fn.conf`

The `k780_fn.conf` file, in the same directory as the script, contains the
**persistent** choice between the two F1–F12 key behaviors. Simply
edit it and (re)run the script without arguments: the choice is sent
to the keyboard, which stores it in its memory (survives a system
reboot). At login, the systemd service takes care of it (it invokes the
script without arguments, so it reads exactly this file).

Format (lines starting with `#` are comments):

```
# function -> F1-F12 emit the function keys (without pressing Fn)
# media    -> factory behavior (media functions by default)
mode = function
```

- `mode = function` → **without Fn**: pressing F1–F12 yields the normal
  function key; the special functions (volume, brightness, etc.) require
  Fn+F1–F12.
- `mode = media` → **with Fn**: factory behavior, the special
  functions take priority and the function keys require Fn.

Parsing rules (implemented by `load_config_mode()`):

- if the file does not exist, the default is `function`;
- blank lines and comments (`#`, including at end of line) are ignored;
- the key is `mode` (case-insensitive); unknown keys are ignored;
- the value is `function` or `media` (case-insensitive); a line without `=` is
  treated as a shorthand for the value (`media` is equivalent to `mode = media`);
- if more than one valid `mode` line appears, the last one wins;
- invalid content (value not in the list, file with no `mode` line) →
  `ConfigError` with exit code `2` and a clear message on stderr.

**Precedence:** explicit CLI argument > `k780_fn.conf` > `function`
default. Therefore:

```bash
# use the config (no arguments)
python3 k780_fn.py

# force media, ignoring the config
python3 k780_fn.py media
```

After editing the file, to apply the new choice immediately without
waiting for the next login: `systemctl --user restart k780-fn.service`
(if the service is installed), or run the script again without arguments.

> ⚠️ **Service already installed before this change:** the previous
> `k780-fn.service` unit forced `function` at login (ExecStart with
> an explicit argument). To have the configuration file's choice applied at
> login, run `./install.sh` again: it regenerates the unit without arguments.

---

## Automatic activation at login

The user systemd service (`k780-fn.service`) runs the script **without
arguments**: the mode is therefore read from `k780_fn.conf` (or, if the file
does not exist, the `function` default is applied) at session startup.

### Installation (recommended)

```bash
cd ~/SCRIPTS/logitechk780
./install.sh
```

The installation script copies the unit to `~/.config/systemd/user/`,
reloads it, enables it and starts it.

### Verification

```bash
systemctl --user is-enabled k780-fn.service   # should say "enabled"
systemctl --user status k780-fn.service --no-pager
journalctl --user -u k780-fn.service -b --no-pager
```

### Disabling

```bash
# disable automatic startup (but keep the file)
systemctl --user disable k780-fn.service

# completely remove the service
systemctl --user disable --now k780-fn.service
rm -f ~/.config/systemd/user/k780-fn.service
systemctl --user daemon-reload
```

Before removing the service, it is a good idea to restore factory mode:

```bash
python3 ~/SCRIPTS/logitechk780/k780_fn.py media
```

---

## Test

```bash
cd ~/SCRIPTS/logitechk780
python3 -m unittest tests.test_k780_fn -v
```

The tests use a fake sysfs in a temporary directory: they do not touch the real
`/dev`, `/sys` or the keyboard.

---

## Troubleshooting

### "Logitech K780 keyboard not found"

- Make sure the K780 is **powered on** and connected (Unifying receiver or
  Bluetooth). Discovery reads `/sys/class/hidraw/hidraw*/device/uevent` and
  looks for `HID_NAME=Logitech K780` + `HID_ID=...0000405B` (Unifying USB) or
  `HID_NAME=Keyboard K780` + `HID_ID=...0000B33B` (Bluetooth).
- Check with `ls -l /dev/hidraw*` and `for h in /sys/class/hidraw/hidraw*; do
  grep HID_NAME $h/device/uevent; done`.

### More than one K780 found

With multiple receivers or devices, several instances may exist. The script
writes to only one (the first) and prints a warning; use `--device /dev/hidrawN`
to select the correct one.

### "no write permission"

The `/dev/hidrawN` device is owned by root. Two solutions:

1. **ACL already present** (your user's case): works without sudo.
2. **udev rule** to make the device writable by your user.
   Note: `405b` is the keyboard's **HID** product ID, while the
   parent USB device (the Unifying receiver) is `046d:c52b`. The rule
   must therefore be attached to the child HID device, checking the actual
   attributes with:

   ```bash
   udevadm info -a -n /dev/hidraw3 | grep -E 'name|idVendor|idProduct'
   ```

   Typical rule (adapt it to the output you find):

   ```
   ACTION=="add", SUBSYSTEM=="hidraw", ATTRS{name}=="Logitech K780", MODE="0660", GROUP="input"
   ```

   Then `sudo udevadm control --reload && sudo udevadm trigger`.

### The change has no effect

- Power-cycle the keyboard (turn it off and on) and try again.
- Try the fallback short report: `python3 k780_fn.py --short-report`.
- Check on Windows with Logitech Options that the mode is read as
  expected.

### The setting resets after the keyboard is powered off

This is a known firmware behavior. The login service reapplies it at every
session startup. If you want it reapplied also when the keyboard is
powered off and on while the system is already running, you can add an extra
udev rule (not included in this project to keep it simple).

### The service fails at login (configuration error in the journal)

The `k780_fn.conf` file exists but contains an invalid line (a value outside
`function`/`media`, or no valid `mode` line). The reason is in the log:

```bash
journalctl --user -u k780-fn.service -b --no-pager
```

Fix the file, or delete it to return to the `function` default
(run `./install.sh` again if the unit has not been updated recently).

---

## Technical notes on the protocol

The report sent to the K780 is the HID++ "Fn inversion" command already used by
Solaar/Logitech Options, in the 20-byte long form:

```
11 ff 0c 1d 00 00 ... 00   ->  F1-F12 emit the function keys
11 ff 0c 1d 01 00 ... 00   ->  F1-F12 emit the media functions (factory default)
```

This form is the one empirically confirmed by the community (gist by
andrejcremoznik, Solaar issue #437). The 7-byte short report
(`10 02 0c 1c 00/01 ...`) is a diagnostic alternative.

> The information collected here comes from community reverse engineering;
> Logitech does not officially support this modification on Linux.
> Use it at your own risk, but the command is idempotent and does not damage the keyboard.

---

## Watcher: reapply the mode when the K780 reconnects

`k780_fn.service` is a `oneshot`: at boot it applies `k780_fn.conf`, but the K780
resets to the factory default (**media**, function keys with Fn) on every
power-on/reconnect. `k780_watch.py` stays in memory and restores the
configured mode as soon as the HID device reappears.

- Scans `/sys/class/hidraw/*/device/uevent` every **2 s**: no HID traffic
  and no log output when the keyboard is absent.
- Detects the "new" K780 by comparing `st_dev`/`st_ino` of the `/dev/hidrawN` node
  (the number may be the same, the inode not): writes once per
  connection, with short retries if the device is not ready yet.
- Optional status check via HID++ 2.0 feature `40A2` (0 = function,
  1 = media) and a recheck every **30 s** while the keyboard is present, to
  catch a reset without the node disappearing. If the read does not respond
  (e.g. Unifying receiver), the write is considered successful if the kernel
  accepted it.
- Detects changes to `k780_fn.conf` (mtime + size) and reapplies without
  restarting the service; an invalid config is reported and the
  last valid mode is kept, without stopping the watcher.
- Recognizes both the K780 via USB Unifying (`Logitech K780`, bus `0003`,
  product `405b`) and the one via Bluetooth (`Keyboard K780`, bus `0005`,
  product `b33b`).

Installation (user-level, requires the `systemd --user` bus):

```bash
./install.sh          # oneshot at boot (if not already installed)
./install-watch.sh    # permanent watcher k780-fn-watch.service
systemctl --user status k780-fn-watch.service --no-pager
journalctl --user -u k780-fn-watch.service -f
```

Disabling: `systemctl --user disable --now k780-fn-watch.service`.
Tests: `python3 -m unittest discover -s tests -q` (no real device:
sysfs, clock, writes and reads are injected in the tests).
See also the project documentation and the pages on the hosts where the script runs.