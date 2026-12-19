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
CHAR_STAT = os.stat_result((stat.S_IFCHR, 0, 0, 0, 0, 0, 0, 0, 0, 0))
REG_STAT = os.stat_result((stat.S_IFREG, 0, 0, 0, 0, 0, 0, 0, 0, 0))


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
        # Dispositivo rimosso tra validazione e apertura.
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
        mode, device, short = k780_fn.parse_args(["--device=/dev/hidraw3"])
        self.assertEqual(mode, "function")
        self.assertEqual(device, "/dev/hidraw3")
        self.assertFalse(short)

    def test_short_report_flag(self):
        mode, device, short = k780_fn.parse_args(["--short-report"])
        self.assertEqual(mode, "function")
        self.assertIsNone(device)
        self.assertTrue(short)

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
        with patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stdout", out):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3", "--short-report"]), 0)
            mock_write.assert_called_once_with(
                "/dev/hidraw3", k780_fn.build_payload("function", short=True)
            )
        self.assertIn("Fatto", out.getvalue())

    def test_write_error_returns_one(self):
        err = io.StringIO()
        with patch.object(k780_fn, "write_report", side_effect=k780_fn.DeviceWriteError("bo")), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 1)
        self.assertIn("ERRORE: bo", err.getvalue())

    def test_defensive_usage_error_returns_two(self):
        # Ramo difensivo: se build_payload sollevasse UsageError, main
        # deve gestirlo (exit 2) invece di propagare il traceback.
        err = io.StringIO()
        with patch.object(k780_fn, "build_payload",
                          side_effect=k780_fn.UsageError("modalità sconosciuta")), \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main(["--device", "/dev/hidraw3"]), 2)
        self.assertIn("ERRORE: modalità sconosciuta", err.getvalue())

    def test_no_device_returns_one(self):
        err = io.StringIO()
        with patch.object(k780_fn, "wait_for_devices", return_value=[]), \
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
        with patch.object(k780_fn, "wait_for_devices", return_value=["/dev/hidraw3", "/dev/hidraw4"]), \
             patch.object(k780_fn, "write_report") as mock_write, \
             patch.object(sys, "stderr", err):
            self.assertEqual(k780_fn.main([]), 0)
            mock_write.assert_called_once_with("/dev/hidraw3", k780_fn.build_payload("function"))
            self.assertIn("ATTENZIONE", err.getvalue())
            self.assertIn("/dev/hidraw3", err.getvalue())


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
        self.assertIn(
            f'ExecStart=/usr/bin/python3 "{script_dir.replace("%", "%%")}/k780_fn.py" function',
            generated,
        )
        # Documentation= è un URI: %%25/%20 preposti all'espansione systemd.
        expected_readme_uri = script_dir.replace("%", "%%25").replace(" ", "%%20")
        self.assertIn(f"Documentation=file:{expected_readme_uri}/README.md", generated)

    def test_single_backslash_preserved(self):
        # Un percorso con un singolo backslash è supportato: la catena
        # escaping (sed -> sostituzioni systemd) lo preserva in ExecStart e
        # systemd (quoting) lo legge correttamente.
        script_dir = r"/home/test\dir"
        generated = self._generate(script_dir)
        expected_exec = f'ExecStart=/usr/bin/python3 "{script_dir}/k780_fn.py" function'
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
            f'ExecStart=/usr/bin/python3 "{script_dir.replace("$", "$$")}/k780_fn.py" function',
            generated,
        )

    def test_double_quote_in_path_escaped(self):
        # " nei percorsi: è un delimitatore di quoting nel parser di ExecStart
        # di systemd; se non raddoppiata produce quoting sbilanciato e
        # un'unità non caricabile (verificato: "Unbalanced quoting").
        script_dir = '/home/a"b'
        generated = self._generate(script_dir)
        self.assertIn(
            f'ExecStart=/usr/bin/python3 "{script_dir.replace(chr(34), chr(92) + chr(34))}/k780_fn.py" function',
            generated,
        )

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze non disponibile"
    )
    def test_dollar_and_quote_paths_pass_verify(self):
        # systemd-analyze verify deve accettare entrambi i casi generati
        # dopo il fix (prima del fix: " falliva con "Unbalanced quoting";
        # $ passava il verify ma il servizio si sarebbe rotto a runtime).
        for i, script_dir in enumerate(("/home/test$dir", '/home/a"b')):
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
        script_dir = "/home/test dir %50 &|prog"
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