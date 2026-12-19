#!/usr/bin/env python3
"""Reapplies the Logitech K780 Fn mode when the keyboard reconnects.

`k780_fn.py` is a one-shot: at boot it applies the choice from k780_fn.conf, but the K780
resets to the factory default (media functions, function keys with Fn) every
time it is powered off or reconnects. This watcher stays resident, checks
for the HID device to appear and reapplies the configured mode.

Cost: a scan of /sys/class/hidraw every 2 seconds (no HID traffic if
the keyboard is absent), a state check every 30 seconds when it is present.
No dependencies beyond the standard library and the k780_fn.py module alongside.

Usage:
    k780_watch.py             infinite loop (from user systemd)
    k780_watch.py --help       shows this message
"""

from __future__ import annotations

import hashlib
import os
import select
import stat
import struct
import sys
import time

import k780_fn

# HID++ 2.0: 20-byte long report, device index 0xFF (direct BT path),
# Software-ID 0x08 in the function byte (without it the state read is
# inconsistent). ROOT feature {0000}, function 0 -> index of NEW FN INVERSION
# {40A2}; from that index, function 0 -> state byte (0 = F1-F12 direct).
REPORT_ID = 0x11
DEVICE_INDEX = 0xFF
SOFTWARE_ID = 0x08
ROOT_INDEX = 0x00
FEATURE_FN_INVERSION = 0x40A2

INTERVAL = 2.0           # scan of /sys/class/hidraw
RECHECK = 30.0           # state check while the keyboard is present
RETRIES = 6              # write attempts when the device has just appeared
RETRY_DELAY = 0.5        # pause between attempts
RETRY_COOLDOWN = 10.0    # pause after a failure, to avoid hammering the device
REQUEST_TIMEOUT = 0.4    # HID++ reply

HELP_TEXT = """Usage: k780_watch.py [--help]

Reapplies k780_fn.conf to the K780 when it powers on or reconnects.
It is installed as a user service k780-fn-watch.service (see install-watch.sh).
"""


def log(message: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S") + " " + message, flush=True)


def device_identity(device: str) -> tuple[int, int] | None:
    """Identity of the /dev/hidrawN node: changes if the device disconnects and returns.

    path + (st_dev, st_ino) are enough: the kernel reuses the same
    hidraw number, but the inode of the recreated node is different.
    """
    try:
        info = os.stat(device)
    except OSError:
        return None
    if not stat.S_ISCHR(info.st_mode):
        return None
    return (info.st_dev, info.st_ino)


def _request(fd: int, feature: int, func: int, params: bytes = b"") -> bytes | None:
    """Sends a long HID++ 2.0 request and returns the response bytes."""
    code = func | SOFTWARE_ID
    payload = (bytes((feature, code)) + params).ljust(k780_fn.LONG_LEN - 2, b"\x00")
    report = bytes((REPORT_ID, DEVICE_INDEX)) + payload[: k780_fn.LONG_LEN - 2]
    try:
        written = os.write(fd, report)
    except OSError:
        return None
    if written != len(report):
        return None  # partial write: do not trust the reply
    deadline = time.monotonic() + REQUEST_TIMEOUT
    while deadline > time.monotonic():
        try:
            ready, _, _ = select.select([fd], [], [], max(0.0, deadline - time.monotonic()))
        except (OSError, ValueError):
            return None
        if not ready:
            return None
        try:
            data = os.read(fd, k780_fn.LONG_LEN)
        except OSError:
            return None
        if (len(data) >= 5 and data[0] == REPORT_ID and data[2] == feature
                and (data[3] & 0xF8) == code):
            # The device in the reply is 0xFF (direct path) or 0x00 on
            # some firmware: other indices are not our reply.
            if data[1] not in (DEVICE_INDEX, 0x00):
                return None
            return data[4:]
    return None


def read_state(device: str) -> int | None:
    """Reads the fn-swap state via HID++ 2.0: 0 = function, 1 = media.

    Best effort: on some paths (e.g. Unifying receiver) the read may not
    respond; in that case it returns None and the write is considered
    successful if the report was accepted by the kernel.
    """
    if not k780_fn.validate_device(device):
        return None
    # O_RDWR is needed: the HID++ request is written on the same fd that is read.
    flags = os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(device, flags)
    except OSError:
        return None
    try:
        opened = os.fstat(fd)
        # Re-check sysfs identity after opening: the minor may have been
        # reused by another device between validate and open (TOCTOU).
        if not stat.S_ISCHR(opened.st_mode) or not k780_fn.validate_device(device):
            return None
        index_reply = _request(fd, ROOT_INDEX, 0x00, struct.pack("!H", FEATURE_FN_INVERSION))
        if not index_reply or not index_reply[0]:
            return None
        state_reply = _request(fd, index_reply[0], 0x00)
        return state_reply[0] if state_reply else None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def expected_state(mode: str) -> int:
    """Value of the fn-swap register corresponding to the requested mode."""
    if mode not in ("function", "media"):
        raise k780_fn.UsageError(f"unknown mode: {mode!r}")
    return 0 if mode == "function" else 1


def apply_mode(
    device: str,
    mode: str,
    *,
    write=None,
    read=None,
    sleep=time.sleep,
    retries: int = RETRIES,
    retry_delay: float = RETRY_DELAY,
) -> bool:
    """Writes the report for `mode` and verifies the state; retries on error."""
    write = write if write is not None else k780_fn.write_report
    read = read if read is not None else read_state
    payload = k780_fn.build_payload(mode)
    target = expected_state(mode)
    attempts = max(1, retries)
    last_error = ""
    for attempt in range(1, attempts + 1):
        try:
            write(device, payload)
        except k780_fn.K780Error as exc:
            last_error = str(exc)
        else:
            state = read(device)
            if state is None or state == target:
                return True
            last_error = f"state {state} instead of {target}"
        if attempt < attempts:
            sleep(retry_delay)
    log(f"ERROR applying {mode} to {device}: {last_error}")
    return False


def config_signature(config_path: str | None) -> bytes | None:
    """Hash of the config contents: detects changes even with the same mtime."""
    if config_path is None:
        config_path = os.path.join(
            os.path.dirname(os.path.realpath(k780_fn.__file__)), k780_fn.CONFIG_FILENAME
        )
    try:
        with open(config_path, "rb") as fh:
            content = fh.read()
    except OSError:
        return None
    return hashlib.blake2b(content, digest_size=16).digest()


def run(
    *,
    interval: float = INTERVAL,
    recheck: float = RECHECK,
    base: str = "/sys/class/hidraw",
    config_path: str | None = None,
    discover=None,
    identity=None,
    read=None,
    apply=None,
    sleep=time.sleep,
    now=time.monotonic,
    logger=log,
    retry_cooldown: float = RETRY_COOLDOWN,
    max_cycles: int | None = None,
) -> None:
    """Watcher loop. `max_cycles` is for tests (None = infinite)."""
    discover = discover if discover is not None else (lambda: k780_fn.discover_devices(base=base))
    identity = identity if identity is not None else device_identity
    read = read if read is not None else read_state
    apply = apply if apply is not None else apply_mode

    try:
        mode = k780_fn.load_config_mode(config_path) or "function"
    except k780_fn.ConfigError as exc:
        # A broken config must not kill the watcher: it behaves as if there
        # were none (default "function") and retries when the file is fixed.
        logger(f"invalid config, using default 'function': {exc}")
        mode = "function"
    signature = config_signature(config_path)
    logger(f"started: mode={mode}, scanning every {interval}s")

    tried: tuple[int, int] | None = None       # last identity I tried to write to
    applied: tuple[int, int] | None = None     # last identity I wrote to successfully
    next_attempt = 0.0
    next_recheck = 0.0
    warned_multiple = False
    cycles = 0

    while max_cycles is None or cycles < max_cycles:
        cycles += 1
        stamp = now()

        # Reload the config only if its contents change (file hash).
        new_signature = config_signature(config_path)
        if new_signature != signature:
            signature = new_signature
            try:
                new_mode = k780_fn.load_config_mode(config_path) or "function"
            except k780_fn.ConfigError as exc:
                logger(f"invalid config, keeping {mode}: {exc}")
            else:
                if new_mode != mode:
                    mode = new_mode
                    logger(f"config updated: mode={mode}")
                    tried = applied = None
                    next_attempt = next_recheck = 0.0

        devices = discover()
        if not devices:
            if applied is not None or tried is not None:
                logger("keyboard not present")
            tried = applied = None
            next_attempt = next_recheck = 0.0
            sleep(interval)
            continue

        device = devices[0]
        if len(devices) > 1 and not warned_multiple:
            logger(f"found {len(devices)} K780: using {device} (the first)")
            warned_multiple = True
        if len(devices) == 1:
            warned_multiple = False

        ident = identity(device)
        if ident is None:
            sleep(interval)
            continue

        if ident != tried:
            next_attempt = 0.0  # new device: retry immediately, even after a failure
        if ident != applied and stamp >= next_attempt:
            logger(f"keyboard present ({device}): applying {mode}")
            tried = ident
            if apply(device, mode, write=k780_fn.write_report, read=read, sleep=sleep):
                applied = ident
                next_recheck = now() + recheck
            else:
                next_attempt = now() + retry_cooldown
        elif ident == applied and stamp >= next_recheck:
            state = read(device)
            target = expected_state(mode)
            if state is None:
                # On some paths the HID++ read does not respond: I rewrite
                # the same value (idempotent) rather than assume a
                # reset that I could not see.
                logger("state unreadable: rewriting mode for safety")
                reason = "read failed"
            elif state != target:
                logger(f"state {state} differs from {target} (reset): reapplying {mode}")
                reason = f"state {state}"
            else:
                reason = None
            if reason is not None:
                tried = ident
                if apply(device, mode, write=k780_fn.write_report, read=read, sleep=sleep):
                    applied = ident
                    next_recheck = now() + recheck
                else:
                    # Do not wait another 30 s cycle: if the write
                    # failed, retry as for a first application.
                    applied = None
                    next_attempt = now() + retry_cooldown
            else:
                next_recheck = now() + recheck

        sleep(interval)


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    if any(arg in ("--help", "-h") for arg in argv):
        print(HELP_TEXT)
        return 0
    if argv:
        print(f"ERROR: unrecognized argument: {argv[0]!r}", file=sys.stderr)
        return 2
    try:
        run()
    except KeyboardInterrupt:
        log("stopped")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
