#!/usr/bin/env python3
"""Riapplica la modalità Fn della Logitech K780 quando la tastiera si ricollega.

`k780_fn.py` è un oneshot: al boot applica la scelta di k780_fn.conf, ma la K780
si resetta al default di fabbrica (funzioni media, tasti funzione con Fn) ogni
volta che viene spenta o si riconnette. Questo watcher resta in memoria, controlla
la comparsa del dispositivo HID e riapplica la modalità configurata.

Costo: una scansione di /sys/class/hidraw ogni 2 secondi (nessun traffico HID se
la tastiera non c'è), una verifica dello stato ogni 30 secondi quando è presente.
Nessuna dipendenza oltre alla libreria standard e al modulo k780_fn.py accanto.

Uso:
    k780_watch.py             loop infinito (da systemd utente)
    k780_watch.py --help       mostra questo messaggio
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

# HID++ 2.0: long report da 20 byte, device index 0xFF (percorso diretto BT),
# Software-ID 0x08 nel byte della funzione (senza di esso lo stato letto è
# inconsistente). Feature ROOT {0000}, funzione 0 -> indice di NEW FN INVERSION
# {40A2}; da quell'indice, funzione 0 -> byte di stato (0 = F1-F12 diretti).
REPORT_ID = 0x11
DEVICE_INDEX = 0xFF
SOFTWARE_ID = 0x08
ROOT_INDEX = 0x00
FEATURE_FN_INVERSION = 0x40A2

INTERVAL = 2.0           # scansione di /sys/class/hidraw
RECHECK = 30.0           # verifica dello stato while la tastiera è presente
RETRIES = 6              # tentativi di scrittura quando il device è appena comparso
RETRY_DELAY = 0.5        # pausa tra i tentativi
RETRY_COOLDOWN = 10.0    # pausa dopo un fallimento, per non martellare il device
REQUEST_TIMEOUT = 0.4    # risposta HID++

HELP_TEXT = """Uso: k780_watch.py [--help]

Riapplica k780_fn.conf alla K780 quando si accende o si riconnette.
Si installa come servizio utente k780-fn-watch.service (vedi install-watch.sh).
"""


def log(message: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S") + " " + message, flush=True)


def device_identity(device: str) -> tuple[int, int] | None:
    """Identità del nodo /dev/hidrawN: cambia se il device si scollega e torna.

    path + (st_dev, st_ino) bastano: il kernel riutilizza lo stesso numero
    hidraw, ma l'inode del nodo ricreato è diverso.
    """
    try:
        info = os.stat(device)
    except OSError:
        return None
    if not stat.S_ISCHR(info.st_mode):
        return None
    return (info.st_dev, info.st_ino)


def _request(fd: int, feature: int, func: int, params: bytes = b"") -> bytes | None:
    """Invia una richiesta HID++ 2.0 long e restituisce i byte di risposta."""
    code = func | SOFTWARE_ID
    payload = (bytes((feature, code)) + params).ljust(k780_fn.LONG_LEN - 2, b"\x00")
    report = bytes((REPORT_ID, DEVICE_INDEX)) + payload[: k780_fn.LONG_LEN - 2]
    try:
        written = os.write(fd, report)
    except OSError:
        return None
    if written != len(report):
        return None  # scrittura parziale: non fidarsi della risposta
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
            # Il dispositivo nella risposta è 0xFF (percorso diretto) o 0x00 su
            # qualche firmware: altri indici non sono la nostra risposta.
            if data[1] not in (DEVICE_INDEX, 0x00):
                return None
            return data[4:]
    return None


def read_state(device: str) -> int | None:
    """Legge lo stato fn-swap via HID++ 2.0: 0 = function, 1 = media.

    Best effort: su qualche percorso (es. ricevitore Unifying) la lettura può non
    rispondere; in quel caso restituisce None e la scrittura viene considerata
    riuscita se il report è stato accettato dal kernel.
    """
    if not k780_fn.validate_device(device):
        return None
    # O_RDWR serve: la richiesta HID++ si scrive sullo stesso fd che si legge.
    flags = os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(device, flags)
    except OSError:
        return None
    try:
        opened = os.fstat(fd)
        # Riverifica l'identità sysfs dopo l'apertura: il minor può essere stato
        # riutilizzato da un altro dispositivo tra validate e open (TOCTOU).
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
    """Valore del registro fn-swap corrispondente alla modalità richiesta."""
    if mode not in ("function", "media"):
        raise k780_fn.UsageError(f"modalità sconosciuta: {mode!r}")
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
    """Scrive il report per `mode` e verifica lo stato; ritenta in caso di errore."""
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
            last_error = f"stato {state} invece di {target}"
        if attempt < attempts:
            sleep(retry_delay)
    log(f"ERRORE applicazione di {mode} su {device}: {last_error}")
    return False


def config_signature(config_path: str | None) -> bytes | None:
    """Hash del contenuto del config: rileva modifiche anche con mtime uguale."""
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
    """Loop del watcher. `max_cycles` serve ai test (None = infinito)."""
    discover = discover if discover is not None else (lambda: k780_fn.discover_devices(base=base))
    identity = identity if identity is not None else device_identity
    read = read if read is not None else read_state
    apply = apply if apply is not None else apply_mode

    try:
        mode = k780_fn.load_config_mode(config_path) or "function"
    except k780_fn.ConfigError as exc:
        # Un config rotto non deve uccidere il watcher: si comporta come se non
        # ci fosse (default "function") e riprova quando il file viene corretto.
        logger(f"config non valido, uso il default 'function': {exc}")
        mode = "function"
    signature = config_signature(config_path)
    logger(f"avviato: modalità={mode}, scansione ogni {interval}s")

    tried: tuple[int, int] | None = None       # ultima identità a cui ho provato a scrivere
    applied: tuple[int, int] | None = None     # ultima identità a cui ho scritto con successo
    next_attempt = 0.0
    next_recheck = 0.0
    warned_multiple = False
    cycles = 0

    while max_cycles is None or cycles < max_cycles:
        cycles += 1
        stamp = now()

        # Ricarica il config solo se il contenuto cambia (hash del file).
        new_signature = config_signature(config_path)
        if new_signature != signature:
            signature = new_signature
            try:
                new_mode = k780_fn.load_config_mode(config_path) or "function"
            except k780_fn.ConfigError as exc:
                logger(f"config non valido, mantengo {mode}: {exc}")
            else:
                if new_mode != mode:
                    mode = new_mode
                    logger(f"config aggiornato: modalità={mode}")
                    tried = applied = None
                    next_attempt = next_recheck = 0.0

        devices = discover()
        if not devices:
            if applied is not None or tried is not None:
                logger("tastiera non presente")
            tried = applied = None
            next_attempt = next_recheck = 0.0
            sleep(interval)
            continue

        device = devices[0]
        if len(devices) > 1 and not warned_multiple:
            logger(f"trovate {len(devices)} K780: uso {device} (la prima)")
            warned_multiple = True
        if len(devices) == 1:
            warned_multiple = False

        ident = identity(device)
        if ident is None:
            sleep(interval)
            continue

        if ident != tried:
            next_attempt = 0.0  # device nuovo: riprova subito, anche dopo un fallimento
        if ident != applied and stamp >= next_attempt:
            logger(f"tastiera presente ({device}): applico {mode}")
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
                # Su alcuni percorsi la lettura HID++ non risponde: riscrivo
                # lo stesso valore (idempotente) invece di dare per buono un
                # reset che non potrei vedere.
                logger("stato non leggibile: riscrivo la modalità per sicurezza")
                reason = "lettura non riuscita"
            elif state != target:
                logger(f"stato {state} diverso da {target} (reset): riapplico {mode}")
                reason = f"stato {state}"
            else:
                reason = None
            if reason is not None:
                tried = ident
                if apply(device, mode, write=k780_fn.write_report, read=read, sleep=sleep):
                    applied = ident
                    next_recheck = now() + recheck
                else:
                    # Non attendere un altro ciclo di 30 s: se la scrittura è
                    # fallita, riprova come per una prima applicazione.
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
        print(f"ERRORE: argomento non riconosciuto: {argv[0]!r}", file=sys.stderr)
        return 2
    try:
        run()
    except KeyboardInterrupt:
        log("fermato")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
