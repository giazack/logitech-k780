#!/usr/bin/env python3
"""Unit tests for k780_fn.py (standard library, unittest).

No test touches real /dev, /sys or the keyboard: a fake sysfs in a tmpdir is used.
"""

import io
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import re

import k780_fn

# Fake stat_result with st_mode = character, to pass the S_ISCHR check.
class _FakeStat:
    """Fake stat_result with selectable st_mode/st_rdev (for
    write_report tests). Note: os.stat_result built from a tuple is unreliable
    on some Python builds (st_rdev may be None), so this explicit
    class is preferred."""

    def __init__(self, mode=stat.S_IFCHR, rdev=0):
        self.st_mode = mode
        self.st_rdev = rdev


# Fake stat_result: st_mode for S_ISCHR/S_ISREG, st_rdev=0 for the
# write_report TOCTOU comparison (the real temporary file also has st_rdev=0).
CHAR_STAT = _FakeStat(mode=stat.S_IFCHR, rdev=0)
REG_STAT = _FakeStat(mode=stat.S_IFREG, rdev=0)


class _FakeSysfs(unittest.TestCase):
    """Creates a fake hidraw sysfs with a K780 at hidrawN."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = os.path.join(self.tmp, "sys", "class", "hidraw")
        os.makedirs(self.base)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def add_hidraw(self, name, hid_name="Logitech K780", hid_id="0003:0000046D:0000405B"):
        d = os.path.join(self.base, name, "device")
        os.makedirs(d)
        with open(os.path.join(d, "uevent"), "w", encoding="utf-8") as fh:
            fh.write(f"HID_NAME={hid_name}\nHID_ID={hid_id}\n")
        return os.path.join(self.base, name)

    def add_raw_hidraw(self, name, raw_bytes):
        """Adds a hidraw with arbitrary uevent content (bytes)."""
        d = os.path.join(self.base, name, "device")
        os.makedirs(d)
        with open(os.path.join(d, "uevent"), "wb") as fh:
            fh.write(raw_bytes)


class TestBuildPayload(unittest.TestCase):
    def test_function_long(self):
        self.assertEqual(k780_fn.build_payload("function"), k780_fn.LONG_PREFIX_FUNCTION + b"\x00" * 15)
        self.assertEqual(len(k780_fn.build_payload("function")), 20)

    def test_media_long(self):
        self.assertEqual(k780_fn.build_payload("media"), k780_fn.LONG_PREFIX_MEDIA + b"\x00" * 15)
        self.assertEqual(len(k780_fn.build_payload("media")), 20)

    def test_short_lengths(self):
        self.assertEqual(len(k780_fn.build_payload("function", short=True)), 7)
        self.assertEqual(len(k780_fn.build_payload("media", short=True)), 7)
        self.assertTrue(k780_fn.build_payload("function", short=True).startswith(b"\x10\x02\x0c\x1c\x00"))
        self.assertTrue(k780_fn.build_payload("media", short=True).startswith(b"\x10\x02\x0c\x1c\x01"))

    def test_invalid_mode(self):
        with self.assertRaises(k780_fn.UsageError):
            k780_fn.build_payload("banana")


class TestUeventParsing(unittest.TestCase):
    def test_parse_uevent(self):
        props = k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0003:0000046D:0000405B\n")
        self.assertEqual(props["HID_NAME"], "Logitech K780")
        self.assertEqual(props["HID_ID"], "0003:0000046D:0000405B")

    def test_parse_uevent_value_with_equals(self):
        props = k780_fn.parse_uevent("HID_NAME=a=b\n")
        self.assertEqual(props["HID_NAME"], "a=b")

    def test_is_k780_valid(self):
        self.assertTrue(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0003:0000046D:0000405B\n")))

    def test_is_k780_case_insensitive_hex(self):
        props = k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0003:046d:405b\n")
        self.assertTrue(k780_fn.is_k780(props))

    def test_is_k780_rejects_other_products(self):
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0003:0000046D:0000406B\n")))

    def test_is_k780_rejects_bluetooth_bus(self):
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0005:0000046D:0000405B\n")))

    def test_is_k780_valid_bluetooth(self):
        props = k780_fn.parse_uevent("HID_NAME=Keyboard K780\nHID_ID=0005:0000046D:0000B33B\n")
        self.assertTrue(k780_fn.is_k780(props))

    def test_is_k780_bluetooth_case_insensitive_hex(self):
        props = k780_fn.parse_uevent("HID_NAME=Keyboard K780\nHID_ID=0005:046d:b33b\n")
        self.assertTrue(k780_fn.is_k780(props))

    def test_is_k780_rejects_bluetooth_with_usb_name(self):
        props = k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0005:0000046D:0000B33B\n")
        self.assertFalse(k780_fn.is_k780(props))

    def test_is_k780_rejects_bluetooth_with_usb_product(self):
        props = k780_fn.parse_uevent("HID_NAME=Keyboard K780\nHID_ID=0005:0000046D:0000405B\n")
        self.assertFalse(k780_fn.is_k780(props))

    def test_is_k780_rejects_wrong_name(self):
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K830\nHID_ID=0003:0000046D:0000405B\n")))

    def test_is_k780_rejects_malformed_id(self):
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=hello\n")))

    def test_is_k780_rejects_four_fields(self):
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0003:0000046D:0000405B:extra\n")))

    def test_is_k780_rejects_non_hex(self):
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=0003:ZZZZ:0000405B\n")))

    def test_is_k780_rejects_missing_fields(self):
        self.assertFalse(k780_fn.is_k780({}))
        self.assertFalse(k780_fn.is_k780({"HID_NAME": "Logitech K780"}))


class TestDiscovery(_FakeSysfs):
    def test_finds_only_k780(self):
        self.add_hidraw("hidraw3")
        self.add_hidraw("hidraw5", hid_name="Logitech K830", hid_id="0003:0000046D:00004032")
        result = k780_fn.discover_devices(base=self.base)
        self.assertIn("/dev/hidraw3", result)
        self.assertNotIn("/dev/hidraw5", result)

    def test_sorted_numerically(self):
        self.add_hidraw("hidraw10")
        self.add_hidraw("hidraw2")
        self.assertEqual(k780_fn.discover_devices(base=self.base), ["/dev/hidraw2", "/dev/hidraw10"])

    def test_empty_when_no_k780(self):
        self.add_hidraw("hidraw1", hid_name="Logitech K830")
        self.assertEqual(k780_fn.discover_devices(base=self.base), [])

    def test_missing_base_returns_empty(self):
        self.assertEqual(k780_fn.discover_devices(base=os.path.join(self.tmp, "nothing")), [])

    def test_invalid_utf8_uevent_is_ignored(self):
        # Non-UTF-8 bytes: must not crash the scan
        self.add_raw_hidraw("hidraw7", b"HID_NAME=\xff\xfe invalid\n")
        self.assertEqual(k780_fn.discover_devices(base=self.base), [])

    def test_validate_device_valid(self):
        self.add_hidraw("hidraw3")
        self.assertTrue(k780_fn.validate_device("/dev/hidraw3", base=self.base))

    def test_validate_device_not_k780(self):
        self.add_hidraw("hidraw3", hid_name="Logitech K830")
        self.assertFalse(k780_fn.validate_device("/dev/hidraw3", base=self.base))

    def test_validate_device_missing_sysfs(self):
        # Path with valid regex but sysfs lacking that entry
        self.assertFalse(k780_fn.validate_device("/dev/hidraw9", base=self.base))

    def test_validate_device_bad_paths(self):
        for bad in ["/etc/passwd", "hidraw3", "/dev/hidrawX", "/dev/hidraw3/foo"]:
            self.assertFalse(k780_fn.validate_device(bad, base=self.base))

    def test_wait_finds_device(self):
        with patch.object(k780_fn, "discover_devices", return_value=["/dev/hidraw3"]):
            with patch.object(k780_fn.time, "monotonic", side_effect=[0.0, 0.1]):
                with patch.object(k780_fn.time, "sleep") as mock_sleep:
                    self.assertEqual(k780_fn.wait_for_devices(base=self.base), ["/dev/hidraw3"])
            # no sleep when the device is present immediately
            mock_sleep.assert_not_called()

    def test_wait_timeout_returns_empty(self):
        with patch.object(k780_fn, "discover_devices", return_value=[]):
            with patch.object(k780_fn.time, "monotonic", side_effect=[0.0, 10.0]):
                with patch.object(k780_fn.time, "sleep"):
                    self.assertEqual(k780_fn.wait_for_devices(timeout=1.0, base=self.base), [])


class TestWriteReport(unittest.TestCase):
    def setUp(self):
        self.fd, self.path = tempfile.mkstemp()
        os.close(self.fd)

    def tearDown(self):
        if os.path.exists(self.path):
            os.remove(self.path)

    def test_writes_exact_payload(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=CHAR_STAT):
            k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), k780_fn.build_payload("function"))

    def test_partial_write_raises(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=CHAR_STAT), \
             patch.object(k780_fn.os, "write", return_value=19):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_oserror_on_write_raises_device_error(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=CHAR_STAT), \
             patch.object(k780_fn.os, "write", side_effect=OSError("EIO")):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_oserror_on_fstat_raises_device_error(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", side_effect=OSError("ENODEV")):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_oserror_on_close_raises_device_error(self):
        # close raises OSError: it must become DeviceWriteError.
        # The side effect really closes the fd before raising, so as not
        # to leak the descriptor (write_report no longer closes it itself).
        real_close = os.close
        close_calls = []

        def close_then_raise(fd):
            close_calls.append(fd)
            real_close(fd)
            raise OSError("EIO")

        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=CHAR_STAT), \
             patch.object(k780_fn.os, "write", return_value=20), \
             patch.object(k780_fn.os, "close", side_effect=close_then_raise):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        # write_report called os.close exactly once (actually closing
        # the fd: no leak, no double close).
        self.assertEqual(len(close_calls), 1)

    def test_close_error_does_not_mask_write_error(self):
        # Purpose of the "pending" pattern: if write raises OSError, the
        # original error must win over the close error. The close mock closes
        # the real fd before raising, so as not to leak the descriptor.
        real_close = os.close

        def close_then_raise(fd):
            real_close(fd)
            raise OSError("EBADF")

        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=CHAR_STAT), \
             patch.object(k780_fn.os, "write", side_effect=OSError("EIO")), \
             patch.object(k780_fn.os, "close", side_effect=close_then_raise):
            with self.assertRaises(k780_fn.DeviceWriteError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
            self.assertIn("error on", str(ctx.exception))
            self.assertNotIn("error closing", str(ctx.exception))

    def test_permission_error(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "open", side_effect=PermissionError("no write")):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_file_not_found_on_open_raises_device_error(self):
        # Device removed between the initial node read and the open.
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "open", side_effect=FileNotFoundError("no such device")):
            with self.assertRaises(k780_fn.DeviceWriteError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        self.assertIn("device not found", str(ctx.exception))

    def test_not_char_device(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=REG_STAT):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_open_flags_include_nofollow_and_cloexec(self):
        # Records the flags passed to os.open and checks O_NOFOLLOW + O_CLOEXEC.
        real_open = os.open
        captured = []

        def spy_open(path, flags):
            captured.append(flags)
            return real_open(path, flags)

        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "open", side_effect=spy_open), \
             patch.object(k780_fn.os, "fstat", return_value=CHAR_STAT):
            k780_fn.write_report(self.path, k780_fn.build_payload("function"))

        self.assertTrue(captured)
        self.assertTrue(captured[0] & os.O_NOFOLLOW)
        self.assertTrue(captured[0] & os.O_CLOEXEC)

    def test_wrong_payload_length(self):
        with self.assertRaises(k780_fn.DeviceWriteError):
            k780_fn.write_report(self.path, b"\x00" * 5)

    def test_validation_error(self):
        # Direct branch of write_report when validate_device() is False.
        with patch.object(k780_fn, "validate_device", return_value=False):
            with self.assertRaises(k780_fn.DeviceValidationError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_stat_oserror_raises_device_validation_error(self):
        # The node is no longer accessible before the open: it stops
        # here, without reaching os.open.
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "stat", side_effect=OSError("ENOENT")), \
             patch.object(k780_fn.os, "open") as mock_open:
            with self.assertRaises(k780_fn.DeviceValidationError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        mock_open.assert_not_called()

    def test_rdev_mismatch_raises_device_validation_error(self):
        # TOCTOU: the node is reassigned between the initial rdev read and
        # the open -> st_rdev changes -> must not write to the wrong device.
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "stat", return_value=_FakeStat(rdev=7)), \
             patch.object(k780_fn.os, "fstat", return_value=_FakeStat(rdev=8)), \
             patch.object(k780_fn.os, "write") as mock_write:
            with self.assertRaises(k780_fn.DeviceValidationError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        mock_write.assert_not_called()
        self.assertIn("between the initial node read and the open", str(ctx.exception))

    def test_rdev_match_writes(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "stat", return_value=_FakeStat(rdev=9)), \
             patch.object(k780_fn.os, "fstat", return_value=_FakeStat(rdev=9)):
            k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), k780_fn.build_payload("function"))

    def test_revalidation_fails_before_write(self):
        # The kernel reuses the lowest free minor: another device
        # could take over hidrawN with the same rdev (the rdev
        # comparison does not catch it). The post-open sysfs recheck blocks the
        # write.
        with patch.object(k780_fn, "validate_device", side_effect=[True, False]), \
             patch.object(k780_fn.os, "stat", return_value=_FakeStat(rdev=9)), \
             patch.object(k780_fn.os, "fstat", return_value=_FakeStat(rdev=9)), \
             patch.object(k780_fn.os, "write") as mock_write:
            with self.assertRaises(k780_fn.DeviceValidationError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        mock_write.assert_not_called()
        self.assertIn("is no longer the Logitech K780", str(ctx.exception))


class TestMain(unittest.TestCase):
    def test_help_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--help"]), 0)
        self.assertIn("Usage: k780_fn.py", out.getvalue())

    def test_short_help_flag_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["-h"]), 0)
        self.assertIn("Usage: k780_fn.py", out.getvalue())

    def test_help_after_invalid_argument_returns_zero(self):
        # --help must win even when it appears after an invalid argument.
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["banana", "--help"]), 0)
        self.assertIn("Usage: k780_fn.py", out.getvalue())

    def test_short_help_after_invalid_argument_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["banana", "-h"]), 0)
        self.assertIn("Usage: k780_fn.py", out.getvalue())

    def test_help_after_invalid_device_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/etc/passwd", "--help"]), 0)
        self.assertIn("Usage: k780_fn.py", out.getvalue())

    def test_invalid_argument_returns_two(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["banana"]), 2)
        self.assertIn("unrecognized argument", err.getvalue())

    def test_invalid_device_format(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/etc/passwd"]), 2)
        self.assertIn("format /dev/hidrawN", err.getvalue())

    def test_device_missing_value(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device"]), 2)
        self.assertIn("requires a path", err.getvalue())

    def test_device_equals_form(self):
        parsed = k780_fn.parse_args(["--device=/dev/hidraw3"])
        self.assertEqual(parsed.mode, "function")
        self.assertEqual(parsed.device, "/dev/hidraw3")
        self.assertFalse(parsed.short)
        self.assertFalse(parsed.mode_given)

    def test_short_report_flag(self):
        parsed = k780_fn.parse_args(["--short-report"])
        self.assertEqual(parsed.mode, "function")
        self.assertIsNone(parsed.device)
        self.assertTrue(parsed.short)

    def test_mode_given_flag(self):
        # An explicit mode on the CLI must be flagged: in that case
        # main() must not read the configuration file.
        parsed = k780_fn.parse_args(["media"])
        self.assertEqual(parsed.mode, "media")
        self.assertTrue(parsed.mode_given)

    def test_duplicate_device_rejected(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(
                k780_fn.main(["--device", "/dev/hidraw3", "--device", "/dev/hidraw4"]), 2
            )
        self.assertIn("more than once", err.getvalue())

    def test_duplicate_mode_rejected(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["function", "media"]), 2)
        self.assertIn("more than once", err.getvalue())

    def test_function_mode_success(self):
        out = io.StringIO()
        with patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "function"]), 0)
            mock_write.assert_called_once_with("/dev/hidraw3", k780_fn.build_payload("function"))
        self.assertIn("Done", out.getvalue())

    def test_media_mode_via_main(self):
        out = io.StringIO()
        with patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "media"]), 0)
            mock_write.assert_called_once_with("/dev/hidraw3", k780_fn.build_payload("media"))
        self.assertIn("Done", out.getvalue())

    def test_short_report_via_main(self):
        out = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "--short-report"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function", short=True)
            )
        self.assertIn("Done", out.getvalue())

    def test_write_error_returns_one(self):
        err = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "write_report", side_effect=k780_fn.DeviceWriteError("bo")), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 1)
        self.assertIn("ERROR: bo", err.getvalue())

    def test_defensive_usage_error_returns_two(self):
        # Defensive branch: if build_payload raised UsageError, main
        # must handle it (exit 2) instead of propagating the traceback.
        err = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "build_payload",
                           side_effect=k780_fn.UsageError("unknown mode")), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 2)
        self.assertIn("ERROR: unknown mode", err.getvalue())

    def test_no_device_returns_one(self):
        err = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "wait_for_devices", return_value=[]), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main([]), 1)
        self.assertIn("Logitech K780 keyboard not found", err.getvalue())

    def test_duplicate_short_report_rejected(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(
                k780_fn.main(["--device", "/dev/hidraw3", "--short-report", "--short-report"]), 2
            )
        self.assertIn("more than once", err.getvalue())

    def test_only_first_device_written(self):
        err = io.StringIO()
        out = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "wait_for_devices", return_value=["/dev/hidraw3", "/dev/hidraw4"]), \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stderr", err), \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main([]), 0)
            mock_write.assert_called_once_with("/dev/hidraw3", k780_fn.build_payload("function"))
            self.assertIn("WARNING", err.getvalue())
            self.assertIn("/dev/hidraw3", err.getvalue())
            self.assertIn("Done", out.getvalue())


class TestConfigParsing(unittest.TestCase):
    """Tests for load_config_mode()/_parse_config_line() with a fake file in a tmpdir."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _write(self, content: str) -> str:
        path = os.path.join(self.tmp, "k780_fn.conf")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def test_missing_file_returns_none(self):
        # Missing configuration file -> None (main uses the default).
        path = os.path.join(self.tmp, "nothing.conf")
        self.assertIsNone(k780_fn.load_config_mode(path))

    def test_valid_mode_line(self):
        self.assertEqual(k780_fn.load_config_mode(self._write("mode = function\n")), "function")
        self.assertEqual(k780_fn.load_config_mode(self._write("mode = media\n")), "media")

    def test_no_spaces_and_case_insensitive(self):
        self.assertEqual(k780_fn.load_config_mode(self._write("mode=function\n")), "function")
        self.assertEqual(k780_fn.load_config_mode(self._write("MODE = Media\n")), "media")

    def test_bare_value_shorthand(self):
        # A line without '=' is treated as a value shorthand.
        self.assertEqual(k780_fn.load_config_mode(self._write("media\n")), "media")

    def test_inline_comment_ignored(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("mode = function # recommended\n")),
            "function",
        )

    def test_comment_only_file_raises(self):
        with self.assertRaises(k780_fn.ConfigError) as ctx:
            k780_fn.load_config_mode(self._write("# comments only\n"))
        self.assertIn("no valid 'mode' line", str(ctx.exception))

    def test_empty_file_raises(self):
        with self.assertRaises(k780_fn.ConfigError):
            k780_fn.load_config_mode(self._write(""))

    def test_last_mode_line_wins(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("mode = function\nmode = media\n")),
            "media",
        )

    def test_invalid_value_raises(self):
        with self.assertRaises(k780_fn.ConfigError) as ctx:
            k780_fn.load_config_mode(self._write("mode = banana\n"))
        self.assertIn("banana", str(ctx.exception))

    def test_bare_invalid_value_raises(self):
        with self.assertRaises(k780_fn.ConfigError):
            k780_fn.load_config_mode(self._write("banana\n"))

    def test_unknown_key_ignored_but_no_mode_raises(self):
        # Unknown keys are ignored: but if there is no valid 'mode'
        # line the file must still be considered invalid.
        with self.assertRaises(k780_fn.ConfigError):
            k780_fn.load_config_mode(self._write("other = function\n"))

    def test_unknown_key_with_valid_mode_line(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("other = function\nmode = media\n")),
            "media",
        )

    def test_unknown_key_with_invalid_value_ignored(self):
        # Lines with an unknown key: ignored even if the value would
        # not be valid; the first valid 'mode' line wins.
        self.assertEqual(
            k780_fn.load_config_mode(self._write("other = banana\nmode = media\n")),
            "media",
        )

    def test_bare_value_with_inline_comment(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("media # comment\n")),
            "media",
        )

    def test_shorthand_with_equals_in_inline_comment(self):
        # An '=' inside an inline comment must not confuse shorthand
        # parsing: the line must be interpreted as the value 'media',
        # not as an unknown key (nor produce ConfigError).
        self.assertEqual(
            k780_fn.load_config_mode(self._write("media # note: alt=function\n")),
            "media",
        )
        # The full form with '=' in the comment must also work.
        self.assertEqual(
            k780_fn.load_config_mode(self._write("mode = media # note: alt=function\n")),
            "media",
        )

    def test_directory_path_raises_config_error(self):
        with self.assertRaises(k780_fn.ConfigError):
            k780_fn.load_config_mode(self.tmp)

    def test_bom_and_crlf(self):
        # utf-8-sig handles the BOM; splitlines handles CRLF.
        content = "\ufeffmode = media\r\nmode = function\r\n"
        self.assertEqual(k780_fn.load_config_mode(self._write(content)), "function")

    def test_default_path_uses_script_dir_realpath(self):
        # load_config_mode() without a path looks for k780_fn.conf next to the
        # real script file (realpath): with a script invoked through
        # a symlink, the config in the real directory wins over the one next
        # to the link.
        real_dir = os.path.join(self.tmp, "real")
        os.makedirs(real_dir)
        real_script = os.path.join(real_dir, "k780_fn.py")
        with open(real_script, "w", encoding="utf-8") as fh:
            fh.write("# fake main script\n")
        link_dir = os.path.join(self.tmp, "link")
        os.makedirs(link_dir)
        link_script = os.path.join(link_dir, "k780_fn.py")
        os.symlink(real_script, link_script)
        with open(os.path.join(link_dir, "k780_fn.conf"), "w", encoding="utf-8") as fh:
            fh.write("mode = function\n")
        with open(os.path.join(real_dir, "k780_fn.conf"), "w", encoding="utf-8") as fh:
            fh.write("mode = media\n")
        with patch.object(k780_fn, "__file__", link_script):
            self.assertEqual(k780_fn.load_config_mode(), "media")


class TestMainConfig(unittest.TestCase):
    """Precedence among CLI arguments, k780_fn.conf and default in main()."""

    def test_config_used_when_no_cli_mode(self):
        out = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value="media"), \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("media")
            )
        self.assertIn("k780_fn.conf", out.getvalue())

    def test_cli_mode_wins_over_config(self):
        # With an explicit CLI mode the config must not be read.
        out = io.StringIO()
        with patch.object(k780_fn, "load_config_mode") as mock_load, \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "function"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function")
            )
            mock_load.assert_not_called()

    def test_invalid_config_returns_two(self):
        err = io.StringIO()
        with patch.object(
            k780_fn,
            "load_config_mode",
            side_effect=k780_fn.ConfigError("invalid line in config"),
        ), patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 2)
        self.assertIn("invalid line in config", err.getvalue())

    def test_no_config_uses_default_function(self):
        out = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function")
            )
        self.assertNotIn("k780_fn.conf", out.getvalue())

    def test_cli_mode_ignores_invalid_config(self):
        # Even if the config were invalid, an explicit CLI mode
        # must not be blocked (the config is not even read).
        out = io.StringIO()
        with patch.object(
            k780_fn, "load_config_mode",
            side_effect=k780_fn.ConfigError("invalid config"),
        ), patch.object(k780_fn, "write_report") as mock_write, \
           patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "function"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function")
            )


class TestInstallConfigResolution(unittest.TestCase):
    """Verifies install.sh's Python block: the expected mode is delegated
    to k780_fn.load_config_mode() (source of truth), not duplicated in awk."""

    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _INSTALL_SH = os.path.join(_ROOT, "install.sh")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        # Copy the main script so it resolves the config in the tmpdir.
        shutil.copy(os.path.join(self._ROOT, "k780_fn.py"), self.tmp)
        self.script = os.path.join(self.tmp, "k780_fn.py")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _extract_python_block(self) -> str:
        """Extracts the body of the `python3 - ... <<'PY' ... PY` block from install.sh."""
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        start = None
        for i, line in enumerate(lines):
            if "<<'PY'" in line:
                start = i
                break
        self.assertIsNotNone(start, "install.sh: expected a python <<'PY' block")
        end = None
        for j in range(start + 1, len(lines)):
            if lines[j] == "PY":
                end = j
                break
        self.assertIsNotNone(end, "install.sh: unclosed python block (PY)")
        return "\n".join(lines[start + 1:end])

    def _resolve(self, config_content: str | None) -> tuple[int, str]:
        """Runs the extracted python block on a copy of the script in
        the tmpdir (with an optional k780_fn.conf). Returns (returncode, stdout)."""
        conf = os.path.join(self.tmp, "k780_fn.conf")
        if config_content is not None:
            with open(conf, "w", encoding="utf-8") as fh:
                fh.write(config_content)
        elif os.path.exists(conf):
            os.remove(conf)
        result = subprocess.run(
            ["python3", "-c", self._extract_python_block(), self.script],
            capture_output=True, text=True,
        )
        return result.returncode, result.stdout

    def test_valid_config_resolves(self):
        rc, out = self._resolve("mode = function\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "function")
        rc, out = self._resolve("mode = media\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "media")

    def test_case_insensitive_and_shorthand(self):
        rc, out = self._resolve("MODE = MEDIA\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "media")
        rc, out = self._resolve("media # comment\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "media")

    def test_missing_config_uses_default(self):
        rc, out = self._resolve(None)
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "function")

    def test_invalid_config_fails_nonzero(self):
        # In install.sh the fallback is behind "||": here we verify the
        # real behavior of the block (invalid config -> exit with
        # an error; install.sh stops before the verification block).
        rc, _ = self._resolve("mode = banana\n")
        self.assertNotEqual(rc, 0)
        rc, _ = self._resolve("# comments only\n")
        self.assertNotEqual(rc, 0)

    def test_bom_crlf_last_wins(self):
        rc, out = self._resolve("\ufeffmode = function\r\nmode = media\r\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "media")



class TestInstallScript(unittest.TestCase):
    """Defensive checks of install.sh (HOME, mv -T, restart)."""

    def test_install_sh_uses_restart_not_start(self):
        # Fix F1 (start -> restart): on an already active Type=oneshot, "start" is
        # a no-op that does not re-run ExecStart, so re-running install.sh
        # does not reapply the config. install.sh must use "restart".
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn(
            'systemctl --user restart "$SERVICE_NAME"', content
        )
        self.assertNotIn(
            'systemctl --user start "$SERVICE_NAME"', content
        )

    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _INSTALL_SH = os.path.join(_ROOT, "install.sh")

    def _run_install(self, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", self._INSTALL_SH],
            env=env, capture_output=True, text=True, cwd=self._ROOT,
        )

    def test_home_unset_fails_with_clear_error(self):
        # HOME unset: no raw bash message from set -u,
        # no side effects (the check is the first thing after SCRIPT_DIR).
        result = self._run_install({k: v for k, v in os.environ.items() if k != "HOME"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HOME", result.stderr)
        self.assertIn("unset or empty", result.stderr)

    def test_home_empty_fails_with_clear_error(self):
        # Empty HOME: installation should not start under /.
        result = self._run_install({**os.environ, "HOME": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HOME", result.stderr)
        self.assertIn("unset or empty", result.stderr)

    def test_mv_uses_T_and_rechecks_target(self):
        # mv -T + recheck of the target immediately before: the race is not
        # reproducible deterministically, the guarantee is structural.
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn('mv -T -f "$tmp_dst" "$SERVICE_DST"', content)
        recheck_pos = content.index('-L "$SERVICE_DST" || ( -e "$SERVICE_DST"')
        mv_pos = content.index('mv -T -f "$tmp_dst" "$SERVICE_DST"')
        self.assertLess(recheck_pos, mv_pos)


class TestUnitGeneration(unittest.TestCase):
    """Verifies systemd unit generation as done by install.sh.

    The two escaping pipelines are EXTRACTED from install.sh and re-run
    in bash on a "special" path (spaces, %, &, |): the test therefore exercises
    the script's real logic, not a Python reimplementation. The
    sed substitution is then applied to the template copied into the tmpdir,
    and the result is also validated with `systemd-analyze verify`.
    """

    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _TEMPLATE = os.path.join(_ROOT, "systemd", "k780-fn.service")
    _INSTALL_SH = os.path.join(_ROOT, "install.sh")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _generate(self, script_dir: str) -> str:
        # Extracts the escaping definitions from install.sh (real logic).
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            content = fh.read()
        escape_lines = [
            line for line in content.splitlines()
            # tolerant regex: survives script reformatting
            if re.match(r"^\s*escaped_(readme_)?dir=\$\(", line)
        ]
        self.assertEqual(
            len(escape_lines), 2,
            f"install.sh must define both pipelines; found: {escape_lines}"
        )
        prog = "\n".join(
            # replaces the "$SCRIPT_DIR" token with a bash-quoted value
            line.replace('"$SCRIPT_DIR"', shlex.quote(script_dir))
            for line in escape_lines
        )
        prog += '\nprintf "%s\\n" "$escaped_dir" "$escaped_readme_dir"'
        out = subprocess.run(
            ["bash", "-c", prog], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        self.assertEqual(len(out), 2)
        escaped_dir, escaped_readme = out

        # Applies the sed substitution to the template copied into the tmpdir,
        # faithfully reproducing production (install.sh:73-74): the
        # substitution happens in bash with variables in double quotes,
        # so the real quoting level is exercised.
        dst = os.path.join(self.tmp, "k780-fn.service")
        shutil.copy(self._TEMPLATE, dst)
        result = subprocess.run(
            ["bash", "-c",
             f'sed -e "s|@SCRIPT_DIR@|$ESCAPED_DIR|g" '
             f'-e "s|@README_DIR@|$ESCAPED_README|g" "$UNIT_FILE"'],
            env={**os.environ,
                 "ESCAPED_DIR": escaped_dir,
                 "ESCAPED_README": escaped_readme,
                 "UNIT_FILE": dst},
            capture_output=True, text=True, check=True,
        )
        return result.stdout

    def test_no_placeholders_and_correct_paths(self):
        script_dir = "/home/test dir %50 &|prog"
        generated = self._generate(script_dir)

        self.assertNotIn("@SCRIPT_DIR@", generated)
        self.assertNotIn("@README_DIR@", generated)
        # In ExecStart= a literal % is doubled (systemd specifier);
        # sed consumes escape backslashes, so & | remain literal.
        # The unit no longer passes a mode: it reads k780_fn.conf. The
        # interpreter is /usr/bin/env python3, not hardcoded in /usr/bin.
        expected_exec = script_dir.replace("%", "%%")
        self.assertIn(
            f'ExecStart=/usr/bin/env python3 "{expected_exec}/k780_fn.py"',
            generated,
        )
        self.assertNotIn("/usr/bin/python3", generated)
        # Documentation= is a URI: %%25/%20 precede systemd expansion.
        expected_readme_uri = script_dir.replace("%", "%%25").replace(" ", "%%20")
        self.assertIn(f"Documentation=file:{expected_readme_uri}/README.md", generated)

    def test_single_backslash_preserved(self):
        # A path with a single backslash is supported: the escaping
        # chain (sed -> systemd substitutions) preserves it in ExecStart and
        # systemd (quoting) reads it correctly.
        script_dir = r"/home/test\dir"
        generated = self._generate(script_dir)
        expected_exec = f'ExecStart=/usr/bin/env python3 "{script_dir}/k780_fn.py"'
        self.assertIn(expected_exec, generated)
        # Documentation= (file: URI) also preserves the backslash.
        self.assertIn(f"Documentation=file:{script_dir}/README.md", generated)

    def test_dollar_in_path_escaped(self):
        # $ in paths: systemd expands $VAR in ExecStart (verified
        # empirically with $HOME), so it must be doubled to $$ to arrive as a
        # literal $ at execution time.
        script_dir = "/home/test$dir"
        generated = self._generate(script_dir)
        self.assertIn(
            f'ExecStart=/usr/bin/env python3 "{script_dir.replace("$", "$$")}/k780_fn.py"',
            generated,
        )

    def test_double_quote_in_path_escaped(self):
        # " in paths: it is a quoting delimiter in systemd's ExecStart
        # parser; if not doubled it produces unbalanced quoting and
        # an unloadable unit (verified: "Unbalanced quoting").
        script_dir = '/home/a"b'
        generated = self._generate(script_dir)
        self.assertIn(
            f'ExecStart=/usr/bin/env python3 "{script_dir.replace(chr(34), chr(92) + chr(34))}/k780_fn.py"',
            generated,
        )

    def test_script_shebang(self):
        # The service invokes the script explicitly (/usr/bin/env python3),
        # but the shebang also keeps manual execution
        # ./k780_fn.py working (install.sh makes the script executable).
        with open(os.path.join(self._ROOT, "k780_fn.py"), encoding="utf-8") as fh:
            self.assertEqual(fh.readline(), "#!/usr/bin/env python3\n")

    def test_template_execstart_has_no_mode_argument(self):
        # The template must stay config-driven: ExecStart without an explicit
        # mode, so the service reads k780_fn.conf at login.
        with open(self._TEMPLATE, encoding="utf-8") as fh:
            content = fh.read()
        exec_lines = [line for line in content.splitlines() if line.startswith("ExecStart=")]
        self.assertEqual(len(exec_lines), 1)
        line = exec_lines[0]
        self.assertFalse(line.rstrip().endswith(" function"))
        self.assertFalse(line.rstrip().endswith(" media"))
        self.assertIn("k780_fn.py", line)
        # Explicit interpreter, not hardcoded: /usr/bin/env python3.
        self.assertIn(
            'ExecStart=/usr/bin/env python3 "@SCRIPT_DIR@/k780_fn.py"', content
        )
        self.assertNotIn("/usr/bin/python3", content)

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze not available"
    )
    def test_dollar_and_quote_paths_pass_verify(self):
        # systemd-analyze verify must accept both generated cases
        # after the fix (before the fix: " failed with "Unbalanced quoting";
        # $ passed verify but the service would break at runtime).
        # Realistic paths under the tmpdir; ExecStart uses /usr/bin/env python3,
        # so verify only checks its existence, not the script path.
        for i, script_dir in enumerate((os.path.join(self.tmp, "test$dir"),
                                         os.path.join(self.tmp, 'a"b'))):
            generated = self._generate(script_dir)
            verify_path = os.path.join(self.tmp, f"verify_{i}.service")
            with open(verify_path, "w", encoding="utf-8") as fh:
                fh.write(generated)
            result = subprocess.run(
                ["systemd-analyze", "verify", verify_path],
                capture_output=True, text=True,
            )
            self.assertEqual(
                result.returncode, 0,
                f"path {script_dir!r}: {result.stderr}",
            )
            self.assertNotIn("Failed to resolve unit specifiers", result.stderr)

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze not available"
    )
    def test_generated_unit_passes_systemd_analyze_verify(self):
        # Full chain: escaping -> sed -> systemd interpretation.
        # Raw %20/%25 would produce "Invalid slot"; %%20/%%25 do not.
        script_dir = os.path.join(self.tmp, "test dir %50 &|prog")
        generated = self._generate(script_dir)
        verify_path = os.path.join(self.tmp, "verify.service")
        with open(verify_path, "w", encoding="utf-8") as fh:
            fh.write(generated)
        result = subprocess.run(
            ["systemd-analyze", "verify", verify_path],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Failed to resolve unit specifiers", result.stderr)


if __name__ == "__main__":
    unittest.main()