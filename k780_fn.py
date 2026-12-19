#!/usr/bin/env python3
"""
Changes the behavior of the F1-F12 keys on the Logitech K780 keyboard.

Sends directly to the HID device the report that Solaar/Logitech Options
would use to invert Fn mode:

  * "function" mode (default) -> F1-F12 emit standard function keys;
    Fn+F1-F12 emit special functions (media, brightness, etc.).
  * "media" mode              -> factory behavior (media by default).

The value is stored in the keyboard's memory: it survives a system reboot,
but may be reset if the keyboard is turned off or disconnected.

With no argument the mode is read from the configuration file
k780_fn.conf (if present, in the same directory as the script); otherwise
the default "function" mode is used. Precedence order:
explicit CLI argument > k780_fn.conf > "function".

Usage:
    k780_fn.py                 applies k780_fn.conf (or "function" if absent)
    k780_fn.py media           restores factory behavior
    k780_fn.py --device /dev/hidraw3   forces the device (with validation)
    k780_fn.py --short-report  uses the fallback short report (diagnostics)
    k780_fn.py --help          shows help

Exit codes: 0 = success, 1 = device/operational error, 2 = incorrect usage.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from typing import NamedTuple

# ---------------------------------------------------------------------------
# HID payload (20-byte long reports, empirically confirmed).
# Format: [report_id][device][subcommand][register][value][padding...]
#   byte 4 = 0x00 -> the F1-F12 row emits function keys
#   byte 4 = 0x01 -> the F1-F12 row emits special functions (factory default)
# ---------------------------------------------------------------------------
LONG_PREFIX_FUNCTION = b"\x11\xff\x0c\x1d\x00"
LONG_PREFIX_MEDIA = b"\x11\xff\x0c\x1d\x01"
LONG_LEN = 20

# Fallback short report (kbswitch project): 7 bytes.
SHORT_PREFIX_FUNCTION = b"\x10\x02\x0c\x1c\x00"
SHORT_PREFIX_MEDIA = b"\x10\x02\x0c\x1c\x01"
SHORT_LEN = 7

# Keyboard identifiers (of the HID device, not the receiver).
# The K780 presents two different identities depending on the connection:
#   * USB Unifying receiver -> name "Logitech K780", bus 0003, product 405b
#   * Direct Bluetooth      -> name "Keyboard K780", bus 0005, product b33b
K780_NAME = "Logitech K780"
BT_NAME = "Keyboard K780"
USB_BUS = 0x0003
BT_BUS = 0x0005
VENDOR_ID = 0x046D
PRODUCT_ID = 0x405B
BT_PRODUCT_ID = 0xB33B
K780_IDENTITIES = {
    (USB_BUS, VENDOR_ID, PRODUCT_ID): K780_NAME,
    (BT_BUS, VENDOR_ID, BT_PRODUCT_ID): BT_NAME,
}

# Configuration file: in the same directory as the script. Holds the
# persistent choice between the two modes (see load_config_mode()).
CONFIG_FILENAME = "k780_fn.conf"

# Retry at login: the keyboard may not be ready immediately.
DEFAULT_TIMEOUT = 5.0
DEFAULT_INTERVAL = 0.25
MAX_DEVICES = 1  # only one K780 per receiver

DEVICE_PATH_RE = re.compile(r"/dev/hidraw[0-9]+")


class K780Error(Exception):
    """Base error for the script."""


class UsageError(K780Error):
    """Invalid arguments (exit code 2)."""


class ConfigError(UsageError):
    """Invalid configuration file (exit code 2)."""


class DeviceNotFoundError(K780Error):
    """No K780 detected (exit code 1)."""


class DeviceValidationError(K780Error):
    """Invalid device or not a K780 (exit code 1)."""


class DeviceWriteError(K780Error):
    """Error while writing to the device (exit code 1)."""


# ---------------------------------------------------------------------------
# Payload construction
# ---------------------------------------------------------------------------
def build_payload(mode: str, *, short: bool = False) -> bytes:
    """Returns the HID report for the requested mode."""
    if mode not in ("function", "media"):
        # Subclass of K780Error for consistency with the rest of the module.
        raise UsageError(f"unknown mode: {mode!r}")
    if short:
        prefix = SHORT_PREFIX_FUNCTION if mode == "function" else SHORT_PREFIX_MEDIA
        return prefix + bytes(SHORT_LEN - len(prefix))
    prefix = LONG_PREFIX_FUNCTION if mode == "function" else LONG_PREFIX_MEDIA
    return prefix + bytes(LONG_LEN - len(prefix))


# ---------------------------------------------------------------------------
# Configuration file (k780_fn.conf)
# ---------------------------------------------------------------------------
def _parse_config_line(line: str, path: str) -> str | None:
    """Interprets a line from the configuration file (see load_config_mode).

    Returns the mode ('function' or 'media'), or None if the line is empty,
    a comment, or has an unknown key. Raises ConfigError if the line
    contains an invalid value.

    Rules (documented in the README and in the file itself):
      * empty lines or lines starting with '#': ignored;
      * a '#' also introduces an end-of-line comment (removed before
        distinguishing a key=value pair from the shorthand);
      * 'mode = <value>' (key and value case-insensitive);
      * a line without '=' is treated as a value shorthand;
      * unknown keys are ignored (the format is extensible).
    """
    # Strip comments (whole line or end of line) before deciding whether
    # this is a key=value pair: prevents an '=' inside a comment (e.g.
    # "media # note: alt=function") from confusing the parser.
    raw = line.split("#", 1)[0].strip()
    if not raw:
        return None  # empty line or comment only
    if "=" in raw:
        key, _, value = raw.partition("=")
        if key.strip().lower() != "mode":
            return None  # unknown key: ignored
    else:
        value = raw
    value = value.strip().lower()
    if value not in ("function", "media"):
        raise ConfigError(
            f"{path}: invalid line {line.strip()!r}: "
            "expected 'mode = function' or 'mode = media'"
        )
    return value


def load_config_mode(config_path: str | None = None) -> str | None:
    """Reads the configuration file and returns the chosen mode.

    Returns None if the file does not exist: in that case main() uses the
    default "function". Raises ConfigError if the content is invalid.

    The default path is k780_fn.conf, in the same directory as the
    script; the config_path parameter is used by the tests.
    """
    if config_path is None:
        # realpath (not abspath): if the script is invoked via a symlink,
        # the config must be looked up next to the real file, not the link.
        config_path = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), CONFIG_FILENAME
        )
    try:
        with open(config_path, "r", encoding="utf-8-sig", errors="replace") as fh:
            content = fh.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(
            f"cannot read {config_path}: {exc.strerror or exc}"
        )
    mode: str | None = None
    for line in content.splitlines():
        parsed_line = _parse_config_line(line, config_path)
        if parsed_line is not None:
            mode = parsed_line  # the last valid line wins
    if mode is None:
        raise ConfigError(
            f"{config_path}: no valid 'mode' line "
            "(expected 'mode = function' or 'mode = media')"
        )
    return mode


# ---------------------------------------------------------------------------
# Uevent parsing and K780 identification
# ---------------------------------------------------------------------------
def parse_uevent(text: str) -> dict[str, str]:
    """Converts uevent content into a field=value dictionary."""
    props: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        props[key.strip()] = value.strip()
    return props


def is_k780(props: dict[str, str]) -> bool:
    """True if the uevent matches a Logitech K780 (USB or Bluetooth)."""
    name = props.get("HID_NAME", "").strip()
    hid_id = props.get("HID_ID", "").strip()
    parts = hid_id.split(":")
    if len(parts) != 3:
        return False
    try:
        bus = int(parts[0], 16)
        vendor = int(parts[1], 16)
        product = int(parts[2], 16)
    except ValueError:
        return False
    expected_name = K780_IDENTITIES.get((bus, vendor, product))
    return expected_name is not None and name == expected_name


def _read_uevent(path: str) -> dict[str, str] | None:
    """Reads a uevent and returns its dictionary, or None on I/O error.

    errors="replace" prevents non-UTF-8 content from breaking the scan.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return parse_uevent(fh.read())
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Device discovery and validation
# ---------------------------------------------------------------------------
def discover_devices(base: str = "/sys/class/hidraw") -> list[str]:
    """Returns the list of the K780's /dev/hidrawN nodes, in numeric order."""
    found: list[str] = []
    try:
        names = os.listdir(base)
    except OSError:
        return []
    for name in names:
        if not re.fullmatch(r"hidraw[0-9]+", name):
            continue
        props = _read_uevent(os.path.join(base, name, "device", "uevent"))
        if props is not None and is_k780(props):
            found.append(f"/dev/{name}")
    found.sort(key=lambda p: int(p.rsplit("hidraw", 1)[1]))
    return found


def validate_device(device: str, base: str = "/sys/class/hidraw") -> bool:
    """True if the path is a valid /dev/hidrawN matching a K780."""
    if not DEVICE_PATH_RE.fullmatch(device):
        return False
    props = _read_uevent(os.path.join(base, os.path.basename(device), "device", "uevent"))
    return props is not None and is_k780(props)


def wait_for_devices(
    timeout: float = DEFAULT_TIMEOUT,
    interval: float = DEFAULT_INTERVAL,
    base: str = "/sys/class/hidraw",
) -> list[str]:
    """Waits (up to timeout) for a K780 to appear in /dev."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        devices = discover_devices(base=base)
        if devices:
            return devices
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
    return []


# ---------------------------------------------------------------------------
# Report writing
# ---------------------------------------------------------------------------
def write_report(device: str, payload: bytes) -> None:
    """Writes the report to the device. Raises K780Error with clear messages."""
    if len(payload) not in (LONG_LEN, SHORT_LEN):
        raise DeviceWriteError(f"report of wrong length: {len(payload)} bytes")
    # Snapshot the node identity (rdev) before validation: if
    # /dev/hidrawN is reassigned between this read and the open
    # (receiver disconnect/re-pair), the comparison with fstat
    # below catches it. Note: the kernel reuses the lowest free minor,
    # so a device taking over hidrawN may have the
    # same rdev; for this reason, after opening, the sysfs identity
    # (HID_NAME/HID_ID) is also rechecked before writing.
    try:
        expected_rdev = os.stat(device).st_rdev
    except OSError as exc:
        raise DeviceValidationError(
            f"cannot verify {device}: {exc.strerror or exc}"
        ) from exc

    if not validate_device(device):
        raise DeviceValidationError(f"{device} is not a valid Logitech K780")

    # O_NOFOLLOW is directly available (discovery depends on /sys,
    # so Linux is a prerequisite): no silent fallback.
    flags = os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(device, flags)
    except PermissionError as exc:
        raise DeviceWriteError(
            f"no write permission on {device}: run with sudo or "
            "create an appropriate udev rule."
        ) from exc
    except FileNotFoundError as exc:
        raise DeviceWriteError(f"device not found: {device}") from exc
    except OSError as exc:
        raise DeviceWriteError(f"error opening {device}: {exc.strerror or exc}") from exc

    # Store the error in "pending" so the original one is not lost if
    # os.close(fd) itself raises an OSError in finally.
    pending: K780Error | None = None
    try:
        opened = os.fstat(fd)
        if opened.st_rdev != expected_rdev:
            pending = DeviceValidationError(
                f"{device} changed between the initial node read and the open "
                "(device different from the expected one)"
            )
        elif not stat.S_ISCHR(opened.st_mode):
            pending = DeviceWriteError(f"{device} is not a character device")
        elif not validate_device(device):
            # Recheck sysfs identity (HID_NAME/HID_ID) right before
            # writing: the kernel reuses the lowest free minor,
            # so another device may have taken over
            # hidrawN with the same rdev (the rdev comparison does not catch it).
            pending = DeviceValidationError(
                f"{device} is no longer the Logitech K780 validated at write time"
            )
        else:
            written = os.write(fd, payload)
            if written != len(payload):
                pending = DeviceWriteError(
                    f"partial write on {device}: {written}/{len(payload)} bytes"
                )
    except OSError as exc:
        pending = DeviceWriteError(f"error on {device}: {exc.strerror or exc}")
    finally:
        try:
            os.close(fd)
        except OSError as exc:
            if pending is None:
                pending = DeviceWriteError(
                    f"error closing {device}: {exc.strerror or exc}"
                )

    if pending is not None:
        raise pending


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
HELP_TEXT = """Usage: k780_fn.py [function|media] [--device /dev/hidrawN] [--short-report]

With no argument the mode is read from the k780_fn.conf file (if present,
in the same directory as the script); otherwise the default "function"
mode is set. Precedence: CLI argument > k780_fn.conf > default.

"function" -> F1-F12 emit function keys (without pressing Fn).
"media"    -> factory behavior (media functions by default).

Options:
  --device PATH   force the /dev/hidrawN device (with validation)
  --short-report  use the fallback short report (diagnostics)
  --help, -h      show this help
"""


class ParsedArgs(NamedTuple):
    """Parsed arguments. mode_given indicates whether the mode was
    passed explicitly on the CLI (and therefore must not be read from config)."""

    mode: str
    device: str | None
    short: bool
    mode_given: bool


def parse_args(argv: list[str]) -> ParsedArgs | None:
    """Parses the arguments.

    Returns ParsedArgs(mode, device, short, mode_given). Raises UsageError on
    incorrect usage. Returns None if help was requested (already printed).
    """
    mode = "function"
    device: str | None = None
    short = False
    mode_seen = False
    device_seen = False
    short_seen = False

    # --help always takes priority, even when it appears after an
    # invalid argument (expected behavior, consistent with argparse).
    if any(arg in ("--help", "-h") for arg in argv):
        print(HELP_TEXT)
        return None

    i = 0
    while i < len(argv):
        arg = argv[i]

        if arg == "--device" or arg.startswith("--device="):
            if device_seen:
                raise UsageError("--device specified more than once")
            device_seen = True
            if arg == "--device":
                if i + 1 >= len(argv):
                    raise UsageError("--device requires a path")
                value = argv[i + 1]
                i += 1
            else:
                value = arg.split("=", 1)[1]
            if not DEVICE_PATH_RE.fullmatch(value):
                raise UsageError(
                    f"--device must be in the format /dev/hidrawN (got {value!r})"
                )
            device = value

        elif arg == "--short-report":
            if short_seen:
                raise UsageError("--short-report specified more than once")
            short_seen = True
            short = True

        elif arg in ("function", "media"):
            if mode_seen:
                raise UsageError("mode specified more than once")
            mode_seen = True
            mode = arg

        else:
            raise UsageError(f"unrecognized argument: {arg!r}")

        i += 1

    return ParsedArgs(mode=mode, device=device, short=short, mode_given=mode_seen)


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    try:
        parsed = parse_args(argv)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if parsed is None:  # help requested
        return 0

    mode, device, short = parsed.mode, parsed.device, parsed.short
    # Success message suffix: indicates where the mode came from.
    source = ""
    try:
        if not parsed.mode_given:
            # No mode on CLI: the choice comes from the configuration file
            # (if present), otherwise the default "function" remains.
            config_mode = load_config_mode()
            if config_mode is not None:
                mode = config_mode
                source = f" (mode read from {CONFIG_FILENAME})"
        # Defensive: if an invalid mode ever reaches here in the future,
        # build_payload raises UsageError (exit 2) instead of a traceback.
        payload = build_payload(mode, short=short)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    label = "function keys (F1-F12)" if mode == "function" else "media functions (factory default)"

    # Device resolution. Final validation is in write_report.
    try:
        if device is not None:
            devices = [device]
        else:
            devices = wait_for_devices()
            if not devices:
                raise DeviceNotFoundError(
                    "Logitech K780 keyboard not found. Make sure it is "
                    "powered on and connected to the Unifying receiver or via Bluetooth."
                )
    except DeviceNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if len(devices) > MAX_DEVICES:
        print(
            f"WARNING: found {len(devices)} K780 keyboards; writing to {MAX_DEVICES} "
            f"(the first one: {devices[0]}). Use --device to choose the correct one.",
            file=sys.stderr,
        )

    # Write to the discovered device.
    ok = True
    for target in devices[:MAX_DEVICES]:
        try:
            write_report(target, payload)
        except K780Error as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            ok = False

    if not ok:
        return 1

    print(f"Done: the K780 now uses {label} as its default{source}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())