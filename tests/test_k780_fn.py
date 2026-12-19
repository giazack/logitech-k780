#!/usr/bin/env python3
"""Test unitari per k780_fn.py (libreria standard, unittest).

Nessun test tocca /dev, /sys reali o la tastiera: si usa sysfs finto in tmpdir.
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

# stat_result finto con st_mode = carattere, per far passare il controllo S_ISCHR.
class _FakeStat:
    """stat_result finto con st_mode/st_rdev selezionabili (per i test di
    write_report). Nota: os.stat_result costruito da tuple non è affidabile
    su alcune build Python (st_rdev può valere None), quindi si preferisce
    questa classe esplicita."""

    def __init__(self, mode=stat.S_IFCHR, rdev=0):
        self.st_mode = mode
        self.st_rdev = rdev


# stat_result finto: st_mode per S_ISCHR/S_ISREG, st_rdev=0 per il confronto
# TOCTOU di write_report (il file temporaneo reale ha anch'esso st_rdev=0).
CHAR_STAT = _FakeStat(mode=stat.S_IFCHR, rdev=0)
REG_STAT = _FakeStat(mode=stat.S_IFREG, rdev=0)


class _FakeSysfs(unittest.TestCase):
    """Crea un sysfs hidraw finto con una K780 in hidrawN."""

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
        """Aggiunge un hidraw con contenuto uevent arbitrario (byte)."""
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
        self.assertFalse(k780_fn.is_k780(k780_fn.parse_uevent("HID_NAME=Logitech K780\nHID_ID=ciao\n")))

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
        self.assertEqual(k780_fn.discover_devices(base=os.path.join(self.tmp, "niente")), [])

    def test_invalid_utf8_uevent_is_ignored(self):
        # byte non UTF-8: non deve far crashare la scansione
        self.add_raw_hidraw("hidraw7", b"HID_NAME=\xff\xfe invalid\n")
        self.assertEqual(k780_fn.discover_devices(base=self.base), [])

    def test_validate_device_valid(self):
        self.add_hidraw("hidraw3")
        self.assertTrue(k780_fn.validate_device("/dev/hidraw3", base=self.base))

    def test_validate_device_not_k780(self):
        self.add_hidraw("hidraw3", hid_name="Logitech K830")
        self.assertFalse(k780_fn.validate_device("/dev/hidraw3", base=self.base))

    def test_validate_device_missing_sysfs(self):
        # path con regex valida ma sysfs privo di quella voce
        self.assertFalse(k780_fn.validate_device("/dev/hidraw9", base=self.base))

    def test_validate_device_bad_paths(self):
        for bad in ["/etc/passwd", "hidraw3", "/dev/hidrawX", "/dev/hidraw3/foo"]:
            self.assertFalse(k780_fn.validate_device(bad, base=self.base))

    def test_wait_finds_device(self):
        with patch.object(k780_fn, "discover_devices", return_value=["/dev/hidraw3"]):
            with patch.object(k780_fn.time, "monotonic", side_effect=[0.0, 0.1]):
                with patch.object(k780_fn.time, "sleep") as mock_sleep:
                    self.assertEqual(k780_fn.wait_for_devices(base=self.base), ["/dev/hidraw3"])
            # nessun sleep quando il dispositivo è presente subito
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
        # Il close solleva OSError: deve diventare DeviceWriteError.
        # Il side_effect chiude davvero il fd prima di sollevare, per non
        # perdere il descriptor (write_report non lo chiude più da solo).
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
        # write_report ha invocato os.close una volta sola (chiusura effettiva
        # del fd: nessun leak, nessun close doppio).
        self.assertEqual(len(close_calls), 1)

    def test_close_error_does_not_mask_write_error(self):
        # Scopo del pattern "pending": se write solleva OSError, l'errore
        # originale deve vincere su quello di close. Il mock di close chiude
        # il fd reale prima di sollevare, per non perdere il descriptor.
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
            self.assertIn("errore su", str(ctx.exception))
            self.assertNotIn("errore chiudendo", str(ctx.exception))

    def test_permission_error(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "open", side_effect=PermissionError("no write")):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_file_not_found_on_open_raises_device_error(self):
        # Dispositivo rimosso tra la lettura iniziale del nodo e l'apertura.
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "open", side_effect=FileNotFoundError("no such device")):
            with self.assertRaises(k780_fn.DeviceWriteError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        self.assertIn("dispositivo non trovato", str(ctx.exception))

    def test_not_char_device(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "fstat", return_value=REG_STAT):
            with self.assertRaises(k780_fn.DeviceWriteError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_open_flags_include_nofollow_and_cloexec(self):
        # Registra i flag passato a os.open e verifica O_NOFOLLOW + O_CLOEXEC.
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
        # Ramo diretto di write_report quando validate_device() è False.
        with patch.object(k780_fn, "validate_device", return_value=False):
            with self.assertRaises(k780_fn.DeviceValidationError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))

    def test_stat_oserror_raises_device_validation_error(self):
        # Il nodo non è più accessibile prima dell'apertura: si interrompe
        # qui, senza arrivare a os.open.
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "stat", side_effect=OSError("ENOENT")), \
             patch.object(k780_fn.os, "open") as mock_open:
            with self.assertRaises(k780_fn.DeviceValidationError):
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        mock_open.assert_not_called()

    def test_rdev_mismatch_raises_device_validation_error(self):
        # TOCTOU: il nodo viene riassegnato tra la lettura iniziale del rdev e
        # l'apertura -> st_rdev cambia -> non si deve scrivere sul device sbagliato.
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "stat", return_value=_FakeStat(rdev=7)), \
             patch.object(k780_fn.os, "fstat", return_value=_FakeStat(rdev=8)), \
             patch.object(k780_fn.os, "write") as mock_write:
            with self.assertRaises(k780_fn.DeviceValidationError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        mock_write.assert_not_called()
        self.assertIn("tra la lettura iniziale del nodo e l'apertura", str(ctx.exception))

    def test_rdev_match_writes(self):
        with patch.object(k780_fn, "validate_device", return_value=True), \
             patch.object(k780_fn.os, "stat", return_value=_FakeStat(rdev=9)), \
             patch.object(k780_fn.os, "fstat", return_value=_FakeStat(rdev=9)):
            k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), k780_fn.build_payload("function"))

    def test_revalidation_fails_before_write(self):
        # Il kernel riutilizza il minor più basso libero: un altro dispositivo
        # potrebbe prendere il posto di hidrawN con lo stesso rdev (il confronto
        # rdev non lo rileva). La riverifica sysfs post-apertura blocca la
        # scrittura.
        with patch.object(k780_fn, "validate_device", side_effect=[True, False]), \
             patch.object(k780_fn.os, "stat", return_value=_FakeStat(rdev=9)), \
             patch.object(k780_fn.os, "fstat", return_value=_FakeStat(rdev=9)), \
             patch.object(k780_fn.os, "write") as mock_write:
            with self.assertRaises(k780_fn.DeviceValidationError) as ctx:
                k780_fn.write_report(self.path, k780_fn.build_payload("function"))
        mock_write.assert_not_called()
        self.assertIn("non è più la Logitech K780", str(ctx.exception))


class TestMain(unittest.TestCase):
    def test_help_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--help"]), 0)
        self.assertIn("Uso: k780_fn.py", out.getvalue())

    def test_short_help_flag_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["-h"]), 0)
        self.assertIn("Uso: k780_fn.py", out.getvalue())

    def test_help_after_invalid_argument_returns_zero(self):
        # --help deve vincere anche quando compare dopo un argomento non valido.
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["banana", "--help"]), 0)
        self.assertIn("Uso: k780_fn.py", out.getvalue())

    def test_short_help_after_invalid_argument_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["banana", "-h"]), 0)
        self.assertIn("Uso: k780_fn.py", out.getvalue())

    def test_help_after_invalid_device_returns_zero(self):
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/etc/passwd", "--help"]), 0)
        self.assertIn("Uso: k780_fn.py", out.getvalue())

    def test_invalid_argument_returns_two(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["banana"]), 2)
        self.assertIn("argomento non riconosciuto", err.getvalue())

    def test_invalid_device_format(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/etc/passwd"]), 2)
        self.assertIn("formato /dev/hidrawN", err.getvalue())

    def test_device_missing_value(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device"]), 2)
        self.assertIn("richiede un percorso", err.getvalue())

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
        # Una modalità esplicita su CLI deve essere segnalata: in quel caso
        # main() non deve leggere il file di configurazione.
        parsed = k780_fn.parse_args(["media"])
        self.assertEqual(parsed.mode, "media")
        self.assertTrue(parsed.mode_given)

    def test_duplicate_device_rejected(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(
                k780_fn.main(["--device", "/dev/hidraw3", "--device", "/dev/hidraw4"]), 2
            )
        self.assertIn("più di una volta", err.getvalue())

    def test_duplicate_mode_rejected(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["function", "media"]), 2)
        self.assertIn("più di una volta", err.getvalue())

    def test_function_mode_success(self):
        out = io.StringIO()
        with patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "function"]), 0)
            mock_write.assert_called_once_with("/dev/hidraw3", k780_fn.build_payload("function"))
        self.assertIn("Fatto", out.getvalue())

    def test_media_mode_via_main(self):
        out = io.StringIO()
        with patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "media"]), 0)
            mock_write.assert_called_once_with("/dev/hidraw3", k780_fn.build_payload("media"))
        self.assertIn("Fatto", out.getvalue())

    def test_short_report_via_main(self):
        out = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "--short-report"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function", short=True)
            )
        self.assertIn("Fatto", out.getvalue())

    def test_write_error_returns_one(self):
        err = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "write_report", side_effect=k780_fn.DeviceWriteError("bo")), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 1)
        self.assertIn("ERRORE: bo", err.getvalue())

    def test_defensive_usage_error_returns_two(self):
        # Ramo difensivo: se build_payload sollevasse UsageError, main
        # deve gestirlo (exit 2) invece di propagare il traceback.
        err = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "build_payload",
                           side_effect=k780_fn.UsageError("modalità sconosciuta")), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 2)
        self.assertIn("ERRORE: modalità sconosciuta", err.getvalue())

    def test_no_device_returns_one(self):
        err = io.StringIO()
        with patch.object(k780_fn, "load_config_mode", return_value=None), \
             patch.object(k780_fn, "wait_for_devices", return_value=[]), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main([]), 1)
        self.assertIn("tastiera Logitech K780 non trovata", err.getvalue())

    def test_duplicate_short_report_rejected(self):
        err = io.StringIO()
        with patch.object(sys, "stderr", err):
            self.assertEqual(
                k780_fn.main(["--device", "/dev/hidraw3", "--short-report", "--short-report"]), 2
            )
        self.assertIn("più di una volta", err.getvalue())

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
            self.assertIn("ATTENZIONE", err.getvalue())
            self.assertIn("/dev/hidraw3", err.getvalue())
            self.assertIn("Fatto", out.getvalue())


class TestConfigParsing(unittest.TestCase):
    """Test di load_config_mode()/_parse_config_line() su file finto in tmpdir."""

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
        # File di configurazione assente -> None (main usa il default).
        path = os.path.join(self.tmp, "niente.conf")
        self.assertIsNone(k780_fn.load_config_mode(path))

    def test_valid_mode_line(self):
        self.assertEqual(k780_fn.load_config_mode(self._write("mode = function\n")), "function")
        self.assertEqual(k780_fn.load_config_mode(self._write("mode = media\n")), "media")

    def test_no_spaces_and_case_insensitive(self):
        self.assertEqual(k780_fn.load_config_mode(self._write("mode=function\n")), "function")
        self.assertEqual(k780_fn.load_config_mode(self._write("MODE = Media\n")), "media")

    def test_bare_value_shorthand(self):
        # Una riga senza '=' è trattata come shorthand del valore.
        self.assertEqual(k780_fn.load_config_mode(self._write("media\n")), "media")

    def test_inline_comment_ignored(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("mode = function # consigliato\n")),
            "function",
        )

    def test_comment_only_file_raises(self):
        with self.assertRaises(k780_fn.ConfigError) as ctx:
            k780_fn.load_config_mode(self._write("# solo commenti\n"))
        self.assertIn("nessuna riga 'mode' valida", str(ctx.exception))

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
        # Chiavi sconosciute ignorate: ma se non c'è nessuna riga 'mode'
        # valida il file è comunque da considerare non valido.
        with self.assertRaises(k780_fn.ConfigError):
            k780_fn.load_config_mode(self._write("other = function\n"))

    def test_unknown_key_with_valid_mode_line(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("other = function\nmode = media\n")),
            "media",
        )

    def test_unknown_key_with_invalid_value_ignored(self):
        # Righe con chiave sconosciuta: ignorate anche se il valore non
        # sarebbe valido; la prima riga 'mode' valida vince.
        self.assertEqual(
            k780_fn.load_config_mode(self._write("other = banana\nmode = media\n")),
            "media",
        )

    def test_bare_value_with_inline_comment(self):
        self.assertEqual(
            k780_fn.load_config_mode(self._write("media # commento\n")),
            "media",
        )

    def test_shorthand_with_equals_in_inline_comment(self):
        # Un '=' dentro un commento inline non deve confondere il parsing
        # dello shorthand: la riga va interpretata come valore 'media',
        # non come chiave sconosciuta (né produrre ConfigError).
        self.assertEqual(
            k780_fn.load_config_mode(self._write("media # nota: alt=function\n")),
            "media",
        )
        # Anche la forma completa con '=' nel commento deve funzionare.
        self.assertEqual(
            k780_fn.load_config_mode(self._write("mode = media # nota: alt=function\n")),
            "media",
        )

    def test_directory_path_raises_config_error(self):
        with self.assertRaises(k780_fn.ConfigError):
            k780_fn.load_config_mode(self.tmp)

    def test_bom_and_crlf(self):
        # utf-8-sig gestisce il BOM; splitlines gestisce CRLF.
        content = "\ufeffmode = media\r\nmode = function\r\n"
        self.assertEqual(k780_fn.load_config_mode(self._write(content)), "function")

    def test_default_path_uses_script_dir_realpath(self):
        # load_config_mode() senza path cerca k780_fn.conf accanto al file
        # reale dello script (realpath): con uno script invocato tramite
        # symlink, il config della directory reale vince su quello adiacente
        # al link.
        real_dir = os.path.join(self.tmp, "real")
        os.makedirs(real_dir)
        real_script = os.path.join(real_dir, "k780_fn.py")
        with open(real_script, "w", encoding="utf-8") as fh:
            fh.write("# finto script principale\n")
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
    """Precedenza tra argomenti CLI, k780_fn.conf e default in main()."""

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
        # Con una modalità esplicita su CLI il config non deve essere letto.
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
            side_effect=k780_fn.ConfigError("riga non valida nel config"),
        ), patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 2)
        self.assertIn("riga non valida nel config", err.getvalue())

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
        # Anche se il config fosse non valido, una modalità esplicita su CLI
        # non deve essere bloccata (il config non viene nemmeno letto).
        out = io.StringIO()
        with patch.object(
            k780_fn, "load_config_mode",
            side_effect=k780_fn.ConfigError("config non valida"),
        ), patch.object(k780_fn, "write_report") as mock_write, \
           patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "function"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function")
            )


class TestInstallConfigResolution(unittest.TestCase):
    """Verifica il blocco python di install.sh: la modalità attesa è delegata
    a k780_fn.load_config_mode() (fonte di verità), non duplicata in awk."""

    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _INSTALL_SH = os.path.join(_ROOT, "install.sh")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        # Copia lo script principale per farlo risolvere il config in tmpdir.
        shutil.copy(os.path.join(self._ROOT, "k780_fn.py"), self.tmp)
        self.script = os.path.join(self.tmp, "k780_fn.py")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _extract_python_block(self) -> str:
        """Estrae il corpo del blocco `python3 - ... <<'PY' ... PY` di install.sh."""
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        start = None
        for i, line in enumerate(lines):
            if "<<'PY'" in line:
                start = i
                break
        self.assertIsNotNone(start, "install.sh: atteso un blocco python <<'PY'")
        end = None
        for j in range(start + 1, len(lines)):
            if lines[j] == "PY":
                end = j
                break
        self.assertIsNotNone(end, "install.sh: blocco python non chiuso (PY)")
        return "\n".join(lines[start + 1:end])

    def _resolve(self, config_content: str | None) -> tuple[int, str]:
        """Esegue il blocco python estratto su una copia dello script in
        tmpdir (con k780_fn.conf a scelta). Ritorna (returncode, stdout)."""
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
        rc, out = self._resolve("media # commento\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "media")

    def test_missing_config_uses_default(self):
        rc, out = self._resolve(None)
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "function")

    def test_invalid_config_fails_nonzero(self):
        # In install.sh il fallback è dietro "||": qui verifichiamo il
        # comportamento reale del blocco (config non valida -> uscita con
        # errore; install.sh si ferma prima del blocco di verifica).
        rc, _ = self._resolve("mode = banana\n")
        self.assertNotEqual(rc, 0)
        rc, _ = self._resolve("# solo commenti\n")
        self.assertNotEqual(rc, 0)

    def test_bom_crlf_last_wins(self):
        rc, out = self._resolve("\ufeffmode = function\r\nmode = media\r\n")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "media")



class TestInstallScript(unittest.TestCase):
    """Verifiche difensive di install.sh (HOME, mv -T, restart)."""

    def test_install_sh_uses_restart_not_start(self):
        # Il fix F1 (start -> restart): su Type=oneshot già attivo, "start" è
        # un no-op che non riesegue ExecStart, quindi re-eseguire install.sh
        # non riapplica la config. install.sh deve usare "restart".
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
        # HOME non impostata: nessun messaggio bash grezzo da set -u,
        # nessun side effect (il check è la prima cosa dopo SCRIPT_DIR).
        result = self._run_install({k: v for k, v in os.environ.items() if k != "HOME"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HOME", result.stderr)
        self.assertIn("non impostata o vuota", result.stderr)

    def test_home_empty_fails_with_clear_error(self):
        # HOME vuota: l'installazione non dovrebbe partire sotto /.
        result = self._run_install({**os.environ, "HOME": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("HOME", result.stderr)
        self.assertIn("non impostata o vuota", result.stderr)

    def test_mv_uses_T_and_rechecks_target(self):
        # mv -T + ricontrollo del target subito prima: la race non è
        # riproducibile in modo deterministico, la garanzia è strutturale.
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn('mv -T -f "$tmp_dst" "$SERVICE_DST"', content)
        recheck_pos = content.index('-L "$SERVICE_DST" || ( -e "$SERVICE_DST"')
        mv_pos = content.index('mv -T -f "$tmp_dst" "$SERVICE_DST"')
        self.assertLess(recheck_pos, mv_pos)


class TestUnitGeneration(unittest.TestCase):
    """Verifica la generazione dell'unità systemd come la fa install.sh.

    Le due pipeline di escaping vengono ESTRATTE da install.sh e rieseguite
    in bash su un percorso "spesiale" (spazi, %, &, |): il test quindi esercita
    la logica reale dello script, non una reimplementazione in Python. La
    sostituzione sed è poi applicata al template copiato in tmpdir, e il
    risultato viene validato anche con `systemd-analyze verify`.
    """

    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _TEMPLATE = os.path.join(_ROOT, "systemd", "k780-fn.service")
    _INSTALL_SH = os.path.join(_ROOT, "install.sh")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def _generate(self, script_dir: str) -> str:
        # Estrae le definizioni di escaping da install.sh (logica reale).
        with open(self._INSTALL_SH, encoding="utf-8") as fh:
            content = fh.read()
        escape_lines = [
            line for line in content.splitlines()
            # regex tollerante: sopravvive a riformattazioni del script
            if re.match(r"^\s*escaped_(readme_)?dir=\$\(", line)
        ]
        self.assertEqual(
            len(escape_lines), 2,
            f"install.sh deve definire entrambe le pipeline; trovate: {escape_lines}"
        )
        prog = "\n".join(
            # sostituisce il token "$SCRIPT_DIR" con un valore quotato in bash
            line.replace('"$SCRIPT_DIR"', shlex.quote(script_dir))
            for line in escape_lines
        )
        prog += '\nprintf "%s\\n" "$escaped_dir" "$escaped_readme_dir"'
        out = subprocess.run(
            ["bash", "-c", prog], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        self.assertEqual(len(out), 2)
        escaped_dir, escaped_readme = out

        # Applica la sostituzione sed al template copiato in tmpdir,
        # riproducendo fedelmente la produzione (install.sh:73-74): la
        # sostituzione avviene in bash con le variabili tra doppi apici,
        # così il livello di quoting reale viene esercitato.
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
        # In ExecStart= il % letterale è raddoppiato (specifier systemd);
        # sed consuma i backslash di fuga, quindi & | restano letterali.
        # L'unità non passa più la modalità: la legge k780_fn.conf. L'interprete
        # è /usr/bin/env python3, non hardcodato in /usr/bin.
        expected_exec = script_dir.replace("%", "%%")
        self.assertIn(
            f'ExecStart=/usr/bin/env python3 "{expected_exec}/k780_fn.py"',
            generated,
        )
        self.assertNotIn("/usr/bin/python3", generated)
        # Documentation= è un URI: %%25/%20 preposti all'espansione systemd.
        expected_readme_uri = script_dir.replace("%", "%%25").replace(" ", "%%20")
        self.assertIn(f"Documentation=file:{expected_readme_uri}/README.md", generated)

    def test_single_backslash_preserved(self):
        # Un percorso con un singolo backslash è supportato: la catena
        # escaping (sed -> sostituzioni systemd) lo preserva in ExecStart e
        # systemd (quoting) lo legge correttamente.
        script_dir = r"/home/test\dir"
        generated = self._generate(script_dir)
        expected_exec = f'ExecStart=/usr/bin/env python3 "{script_dir}/k780_fn.py"'
        self.assertIn(expected_exec, generated)
        # Anche il Documentation= (URI file:) preserva il backslash.
        self.assertIn(f"Documentation=file:{script_dir}/README.md", generated)

    def test_dollar_in_path_escaped(self):
        # $ nei percorsi: systemd espande $VAR in ExecStart (verificato
        # empiricamente con $HOME), va raddoppiato in $$ così arrivi come $
        # letterale al momento dell'esecuzione.
        script_dir = "/home/test$dir"
        generated = self._generate(script_dir)
        self.assertIn(
            f'ExecStart=/usr/bin/env python3 "{script_dir.replace("$", "$$")}/k780_fn.py"',
            generated,
        )

    def test_double_quote_in_path_escaped(self):
        # " nei percorsi: è un delimitatore di quoting nel parser di ExecStart
        # di systemd; se non raddoppiata produce quoting sbilanciato e
        # un'unità non caricabile (verificato: "Unbalanced quoting").
        script_dir = '/home/a"b'
        generated = self._generate(script_dir)
        self.assertIn(
            f'ExecStart=/usr/bin/env python3 "{script_dir.replace(chr(34), chr(92) + chr(34))}/k780_fn.py"',
            generated,
        )

    def test_script_shebang(self):
        # Il servizio invoca lo script esplicitamente (/usr/bin/env python3),
        # ma lo shebang mantiene funzionante anche l'esecuzione manuale
        # ./k780_fn.py (install.sh rende lo script eseguibile).
        with open(os.path.join(self._ROOT, "k780_fn.py"), encoding="utf-8") as fh:
            self.assertEqual(fh.readline(), "#!/usr/bin/env python3\n")

    def test_template_execstart_has_no_mode_argument(self):
        # Il template deve restare config-driven: ExecStart senza modalità
        # esplicita, così il servizio al login legge k780_fn.conf.
        with open(self._TEMPLATE, encoding="utf-8") as fh:
            content = fh.read()
        exec_lines = [line for line in content.splitlines() if line.startswith("ExecStart=")]
        self.assertEqual(len(exec_lines), 1)
        line = exec_lines[0]
        self.assertFalse(line.rstrip().endswith(" function"))
        self.assertFalse(line.rstrip().endswith(" media"))
        self.assertIn("k780_fn.py", line)
        # Interprete esplicito non hardcodato: /usr/bin/env python3.
        self.assertIn(
            'ExecStart=/usr/bin/env python3 "@SCRIPT_DIR@/k780_fn.py"', content
        )
        self.assertNotIn("/usr/bin/python3", content)

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze non disponibile"
    )
    def test_dollar_and_quote_paths_pass_verify(self):
        # systemd-analyze verify deve accettare entrambi i casi generati
        # dopo il fix (prima del fix: " falliva con "Unbalanced quoting";
        # $ passava il verify ma il servizio si sarebbe rotto a runtime).
        # Percorsi realistici sotto tmpdir; ExecStart usa /usr/bin/env python3,
        # quindi verify controlla solo la sua esistenza, non il path dello script.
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
                f"percorso {script_dir!r}: {result.stderr}",
            )
            self.assertNotIn("Failed to resolve unit specifiers", result.stderr)

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze non disponibile"
    )
    def test_generated_unit_passes_systemd_analyze_verify(self):
        # Catena completa: escaping -> sed -> interpretazione systemd.
        # %20/%25 grezzi produrrebbero "Slot non valido"; %%20/%%25 no.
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