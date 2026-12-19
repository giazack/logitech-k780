#!/usr/bin/env python3
"""Test del watcher: loop, riapplicazione, retry e cambio di configurazione.

Nessun dispositivo reale: sysfs, orologio, scrittura e lettura sono iniettati.
"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import k780_fn
import k780_watch as watch


class TestDeviceIdentity(unittest.TestCase):
    def test_identity_is_dev_and_inode(self):
        info = SimpleNamespace(st_mode=stat.S_IFCHR, st_dev=1, st_ino=42)
        with patch.object(watch.os, "stat", return_value=info):
            self.assertEqual(watch.device_identity("/dev/hidraw4"), (1, 42))

    def test_missing_device(self):
        with patch.object(watch.os, "stat", side_effect=OSError):
            self.assertIsNone(watch.device_identity("/dev/hidraw4"))

    def test_not_a_character_device(self):
        info = SimpleNamespace(st_mode=stat.S_IFREG, st_dev=1, st_ino=42)
        with patch.object(watch.os, "stat", return_value=info):
            self.assertIsNone(watch.device_identity("/dev/hidraw4"))


class TestExpectedState(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(watch.expected_state("function"), 0)
        self.assertEqual(watch.expected_state("media"), 1)

    def test_invalid_mode(self):
        with self.assertRaises(k780_fn.UsageError):
            watch.expected_state("altre")


class TestApplyMode(unittest.TestCase):
    def test_stops_when_state_matches(self):
        writes = []
        states = iter((1, 0))
        sleeps = []
        ok = watch.apply_mode(
            "/dev/hidraw4", "function",
            write=lambda p, payload: writes.append((p, payload)),
            read=lambda p: next(states),
            sleep=sleeps.append,
        )
        self.assertTrue(ok)
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0][1], k780_fn.build_payload("function"))
        self.assertEqual(sleeps, [watch.RETRY_DELAY])

    def test_write_error_is_retried(self):
        attempts = []

        def fake_write(path, payload):
            attempts.append(payload)
            if len(attempts) == 1:
                raise k780_fn.DeviceWriteError("device occupato")

        ok = watch.apply_mode(
            "/dev/hidraw4", "media",
            write=fake_write, read=lambda p: 1, sleep=lambda s: None, retries=3,
        )
        self.assertTrue(ok)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], k780_fn.build_payload("media"))

    def test_gives_up_after_retries(self):
        attempts = []

        def fake_write(path, payload):
            attempts.append(payload)
            raise k780_fn.DeviceWriteError("errore")

        with patch.object(watch, "log"):
            ok = watch.apply_mode(
                "/dev/hidraw4", "function",
                write=fake_write, read=lambda p: None, sleep=lambda s: None, retries=3,
            )
        self.assertFalse(ok)
        self.assertEqual(len(attempts), 3)

    def test_unreadable_state_is_not_a_failure(self):
        ok = watch.apply_mode(
            "/dev/hidraw4", "function",
            write=lambda p, payload: None, read=lambda p: None,
            sleep=lambda s: None, retries=2,
        )
        self.assertTrue(ok)


class FakeLoop(unittest.TestCase):
    """Loop iniettato: un solo run() per test, gli eventi sono nel piano temporale."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = os.path.join(self.tmp.name, "k780_fn.conf")
        self.config_text = "mode = function\n"
        self.write_config(self.config_text)
        self.clock = 0.0
        self.present = False
        self.identity = (1, 10)
        self.state = 0
        self.calls = []
        self.logs = []
        self.apply_ok = True
        self.plan = []  # (tempo, azione): azioni eseguite in discover()

    def write_config(self, text):
        self.config_text = text
        with open(self.config, "w", encoding="utf-8") as fh:
            fh.write(text)
        info = os.stat(self.config)
        os.utime(self.config, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))

    def schedule(self, when, action):
        self.plan.append((when, action))

    def sleep(self, seconds):
        self.clock += seconds

    def discover(self):
        for when, action in list(self.plan):
            if self.clock >= when:
                self.plan.remove((when, action))
                action()
        return ["/dev/hidraw4"] if self.present else []

    def identity_of(self, path):
        return self.identity if self.present else None

    def fake_apply(self, path, mode, **kwargs):
        self.calls.append((path, mode, self.clock))
        return self.apply_ok

    def fake_read(self, path):
        return self.state

    def tick(self, cycles=1, recheck=30.0):
        watch.run(
            interval=2.0, recheck=recheck, config_path=self.config,
            discover=self.discover, identity=self.identity_of,
            read=self.fake_read, apply=self.fake_apply,
            sleep=self.sleep, now=lambda: self.clock,
            logger=self.logs.append, max_cycles=cycles,
        )


class TestWatchLoop(FakeLoop):
    def test_no_device_no_writes(self):
        self.tick(4)
        self.assertEqual(self.calls, [])

    def test_applies_once_when_device_appears_and_stays(self):
        self.schedule(2, lambda: setattr(self, "present", True))
        self.schedule(8, lambda: setattr(self, "present", False))
        self.tick(6)
        self.assertEqual([c[1] for c in self.calls], ["function"])
        self.assertTrue(any("tastiera non presente" in line for line in self.logs))

    def test_reapplies_when_node_reappears_with_new_inode(self):
        self.present = True
        self.schedule(2, lambda: setattr(self, "identity", (1, 11)))
        self.tick(3)
        self.assertEqual([c[1] for c in self.calls], ["function", "function"])

    def test_rechecks_state_and_restores_after_reset(self):
        self.present = True
        self.schedule(2, lambda: setattr(self, "state", 1))
        self.tick(18)  # fino a t=34, oltre RECHECK=30
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(any("reset" in line for line in self.logs))

    def test_failure_is_retried_after_cooldown_not_every_cycle(self):
        self.present = True
        self.apply_ok = False
        self.schedule(10, lambda: setattr(self, "apply_ok", True))
        self.tick(9)  # t=0 fallita; riprova a t=10, poi basta
        self.assertEqual([c[1] for c in self.calls], ["function", "function"])
        self.assertEqual([c[2] for c in self.calls], [0.0, 10.0])

    def test_config_change_reapplies_new_mode(self):
        self.present = True
        self.schedule(2, lambda: self.write_config("mode = media\n"))
        self.tick(4)
        self.assertEqual([c[1] for c in self.calls], ["function", "media"])

    def test_invalid_config_keeps_last_mode(self):
        self.present = True
        self.schedule(2, lambda: self.write_config("mode = sbagliato\n"))
        self.tick(4)
        self.assertEqual([c[1] for c in self.calls], ["function"])
        self.assertTrue(any("config non valido" in line for line in self.logs))

    def test_invalid_config_at_startup_uses_default_without_crashing(self):
        self.write_config("mode = sbagliato\n")
        self.present = True
        self.tick(1)
        self.assertEqual([c[1] for c in self.calls], ["function"])
        self.assertTrue(any("config non valido" in line for line in self.logs))


class TestRequest(unittest.TestCase):
    """Test del protocollo HID++ 2.0 usato per leggere lo stato."""

    @staticmethod
    def reply(feature=0x00, func=0x00, device=0xFF, payload=b"\x0c"):
        code = func | watch.SOFTWARE_ID
        data = bytes((watch.REPORT_ID, device, feature, code)) + payload
        return data.ljust(watch.k780_fn.LONG_LEN, b"\x00")[: watch.k780_fn.LONG_LEN]

    def test_partial_write_is_rejected(self):
        with patch.object(watch.time, "monotonic", return_value=0.0), \
             patch.object(watch.os, "write", return_value=19), \
             patch.object(watch.select, "select") as selected:
            self.assertIsNone(watch._request(7, 0x00, 0x00))
        selected.assert_not_called()

    def test_valid_reply(self):
        with patch.object(watch.time, "monotonic", return_value=0.0), \
             patch.object(watch.os, "write", return_value=20), \
             patch.object(watch.select, "select", return_value=([7], [], [])), \
             patch.object(watch.os, "read", return_value=self.reply()):
            reply = watch._request(7, 0x00, 0x00)
            self.assertEqual((reply or b"")[:1], b"\x0c")

    def test_reply_from_another_device_is_rejected(self):
        with patch.object(watch.time, "monotonic", return_value=0.0), \
             patch.object(watch.os, "write", return_value=20), \
             patch.object(watch.select, "select", return_value=([7], [], [])), \
             patch.object(watch.os, "read", return_value=self.reply(device=0x05)):
            self.assertIsNone(watch._request(7, 0x00, 0x00))


class TestConfigSignature(FakeLoop):
    def test_same_length_same_mtime_change_is_detected(self):
        original = watch.config_signature(self.config)
        info = os.stat(self.config)
        with open(self.config, "w", encoding="utf-8") as fh:
            fh.write("mode = MEDIAxx\n")  # stessa lunghezza, contenuto diverso
        os.utime(self.config, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertNotEqual(watch.config_signature(self.config), original)

    def test_missing_config(self):
        os.unlink(self.config)
        self.assertIsNone(watch.config_signature(self.config))


class TestWatchRecovery(FakeLoop):
    def test_failed_recheck_retries_after_cooldown_not_after_recheck(self):
        self.present = True
        self.schedule(2, lambda: setattr(self, "state", 1))
        self.schedule(30, lambda: setattr(self, "apply_ok", False))
        self.schedule(40, lambda: setattr(self, "apply_ok", True))
        self.tick(25)  # fino a t=48
        self.assertEqual([c[2] for c in self.calls], [0.0, 30.0, 40.0])

    def test_unreadable_state_forces_blind_rewrite(self):
        self.present = True
        self.schedule(2, lambda: setattr(self, "state", None))
        self.tick(17)  # t=32, oltre RECHECK
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(any("stato non leggibile" in line for line in self.logs))


if __name__ == "__main__":
    unittest.main()
