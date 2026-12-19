#!/usr/bin/env python3
"""
Cambia il comportamento dei tasti F1-F12 della tastiera Logitech K780.

Invia direttamente al dispositivo HID il report che Solaar/Logitech Options
userebbero per invertire la modalità Fn:

  * modalità "function" (default) -> F1-F12 emettono i tasti funzione standard;
    Fn+F1-F12 emettono le funzioni speciali (media, luminosità, ecc.).
  * modalità "media"               -> comportamento di fabbrica (media di default).

Il valore è memorizzato nella memoria della tastiera: sopravvive al riavvio del
sistema, ma può azzerarsi se la tastiera viene spenta o disconnessa.

Senza argomento la modalità viene letta dal file di configurazione
k780_fn.conf (se presente, nella stessa directory dello script); altrimenti
si usa la modalità predefinita "function". Ordine di precedenza:
argomento esplicito su CLI > k780_fn.conf > "function".

Uso:
    k780_fn.py                 applica k780_fn.conf (o "function" se non c'è)
    k780_fn.py media           ripristina la modalità di fabbrica
    k780_fn.py --device /dev/hidraw3   forza il dispositivo (con validazione)
    k780_fn.py --short-report  usa il report corto di riserva (diagnostica)
    k780_fn.py --help          mostra l'help

Codici di ritorno: 0 = successo, 1 = errore dispositivo/operativo, 2 = uso errato.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from typing import NamedTuple

# ---------------------------------------------------------------------------
# Payload HID (report lunghi da 20 byte, confermati empiricamente).
# Formato: [report_id][device][subcomando][registro][valore][padding...]
#   byte 4 = 0x00 -> la fila F1-F12 emette i tasti funzione
#   byte 4 = 0x01 -> la fila F1-F12 emette le funzioni speciali (di fabbrica)
# ---------------------------------------------------------------------------
LONG_PREFIX_FUNCTION = b"\x11\xff\x0c\x1d\x00"
LONG_PREFIX_MEDIA = b"\x11\xff\x0c\x1d\x01"
LONG_LEN = 20

# Report corto di riserva (progetto kbswitch): 7 byte.
SHORT_PREFIX_FUNCTION = b"\x10\x02\x0c\x1c\x00"
SHORT_PREFIX_MEDIA = b"\x10\x02\x0c\x1c\x01"
SHORT_LEN = 7

# Identificatori della tastiera (del dispositivo HID, non del ricevitore).
# La K780 si presenta con due identità diverse a seconda del collegamento:
#   * ricevitore Unifying USB -> nome "Logitech K780", bus 0003, product 405b
#   * Bluetooth diretto      -> nome "Keyboard K780", bus 0005, product b33b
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

# File di configurazione: nella stessa directory dello script. Contiene la
# scelta persistente tra le due modalità (vedi load_config_mode()).
CONFIG_FILENAME = "k780_fn.conf"

# Retry al login: la tastiera potrebbe non essere pronta subito.
DEFAULT_TIMEOUT = 5.0
DEFAULT_INTERVAL = 0.25
MAX_DEVICES = 1  # una sola K780 per ricevitore

DEVICE_PATH_RE = re.compile(r"/dev/hidraw[0-9]+")


class K780Error(Exception):
    """Errore di base dello script."""


class UsageError(K780Error):
    """Argomenti non validi (exit code 2)."""


class ConfigError(UsageError):
    """File di configurazione non valido (exit code 2)."""


class DeviceNotFoundError(K780Error):
    """Nessuna K780 rilevata (exit code 1)."""


class DeviceValidationError(K780Error):
    """Dispositivo non valido o non corrispondente alla K780 (exit code 1)."""


class DeviceWriteError(K780Error):
    """Errore durante la scrittura sul dispositivo (exit code 1)."""


# ---------------------------------------------------------------------------
# Costruzione del payload
# ---------------------------------------------------------------------------
def build_payload(mode: str, *, short: bool = False) -> bytes:
    """Restituisce il report HID per la modalità richiesta."""
    if mode not in ("function", "media"):
        # Sottoclasse di K780Error per coerenza con il resto del modulo.
        raise UsageError(f"modalità sconosciuta: {mode!r}")
    if short:
        prefix = SHORT_PREFIX_FUNCTION if mode == "function" else SHORT_PREFIX_MEDIA
        return prefix + bytes(SHORT_LEN - len(prefix))
    prefix = LONG_PREFIX_FUNCTION if mode == "function" else LONG_PREFIX_MEDIA
    return prefix + bytes(LONG_LEN - len(prefix))


# ---------------------------------------------------------------------------
# File di configurazione (k780_fn.conf)
# ---------------------------------------------------------------------------
def _parse_config_line(line: str, path: str) -> str | None:
    """Interpreta una riga del file di configurazione (vedi load_config_mode).

    Restituisce la modalità ('function' o 'media') o None se la riga è vuota,
    commento o con una chiave sconosciuta. Solleva ConfigError se la riga
    contiene un valore non valido.

    Regole (documentate nel README e nel file stesso):
      * righe vuote o che iniziano con '#': ignorate;
      * un '#' introduce un commento anche a fine riga (rimosso prima di
        distinguere la coppia chiave=valore dallo shorthand);
      * 'mode = <valore>' (chiave e valore case-insensitive);
      * una riga senza '=' è trattata come shorthand del valore;
      * chiavi sconosciute ignorate (il formato è estensibile).
    """
    # Rimozione del commento (riga completa o fine riga) prima di decidere se
    # è una coppia chiave=valore: evita che un '=' dentro un commento (es.
    # "media # nota: alt=function") confonda il parsing.
    raw = line.split("#", 1)[0].strip()
    if not raw:
        return None  # riga vuota o solo commento
    if "=" in raw:
        key, _, value = raw.partition("=")
        if key.strip().lower() != "mode":
            return None  # chiave sconosciuta: ignorata
    else:
        value = raw
    value = value.strip().lower()
    if value not in ("function", "media"):
        raise ConfigError(
            f"{path}: riga non valida {line.strip()!r}: "
            "atteso 'mode = function' o 'mode = media'"
        )
    return value


def load_config_mode(config_path: str | None = None) -> str | None:
    """Legge il file di configurazione e restituisce la modalità scelta.

    Restituisce None se il file non esiste: in quel caso main() usa il default
    "function". Solleva ConfigError se il contenuto non è valido.

    Il percorso predefinito è k780_fn.conf, nella stessa directory dello
    script; il parametro config_path serve per i test.
    """
    if config_path is None:
        # realpath (non abspath): se lo script è invocato tramite symlink,
        # il config va cercato accanto al file reale, non al link.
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
            f"impossibile leggere {config_path}: {exc.strerror or exc}"
        )
    mode: str | None = None
    for line in content.splitlines():
        parsed_line = _parse_config_line(line, config_path)
        if parsed_line is not None:
            mode = parsed_line  # l'ultima riga valida vince
    if mode is None:
        raise ConfigError(
            f"{config_path}: nessuna riga 'mode' valida "
            "(atteso 'mode = function' o 'mode = media')"
        )
    return mode


# ---------------------------------------------------------------------------
# Parsing dell'uevent e identificazione della K780
# ---------------------------------------------------------------------------
def parse_uevent(text: str) -> dict[str, str]:
    """Converte il contenuto di un uevent in un dizionario campo=valore."""
    props: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        props[key.strip()] = value.strip()
    return props


def is_k780(props: dict[str, str]) -> bool:
    """True se l'uevent corrisponde a una Logitech K780 (USB o Bluetooth)."""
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
    """Legge un uevent e ne restituisce il dizionario, o None su errore I/O.

    errors="replace" evita che un contenuto non UTF-8 interrompa la scansione.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return parse_uevent(fh.read())
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Discovery e validazione dei dispositivi
# ---------------------------------------------------------------------------
def discover_devices(base: str = "/sys/class/hidraw") -> list[str]:
    """Ritorna l'elenco dei /dev/hidrawN della K780, in ordine numerico."""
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
    """True se il path è un /dev/hidrawN valido e corrispondente a una K780."""
    if not DEVICE_PATH_RE.fullmatch(device):
        return False
    props = _read_uevent(os.path.join(base, os.path.basename(device), "device", "uevent"))
    return props is not None and is_k780(props)


def wait_for_devices(
    timeout: float = DEFAULT_TIMEOUT,
    interval: float = DEFAULT_INTERVAL,
    base: str = "/sys/class/hidraw",
) -> list[str]:
    """Attende (fino a timeout) che una K780 compaia in /dev."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        devices = discover_devices(base=base)
        if devices:
            return devices
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
    return []


# ---------------------------------------------------------------------------
# Scrittura del report
# ---------------------------------------------------------------------------
def write_report(device: str, payload: bytes) -> None:
    """Scrive il report al dispositivo. Lancia K780Error con messaggi chiari."""
    if len(payload) not in (LONG_LEN, SHORT_LEN):
        raise DeviceWriteError(f"report di lunghezza errata: {len(payload)} byte")
    # Snapshot dell'identità del nodo (rdev) prima della validazione: se
    # /dev/hidrawN viene riassegnato tra questa lettura e l'apertura
    # (disconnessione/riaccoppiamento del ricevitore), il confronto con fstat
    # sotto lo intercetta. Nota: il kernel riutilizza il minor più basso libero,
    # quindi una periferica che prende il posto di hidrawN potrebbe avere lo
    # stesso rdev; per questo, dopo l'apertura, si riverifica anche l'identità
    # sysfs (HID_NAME/HID_ID) prima di scrivere.
    try:
        expected_rdev = os.stat(device).st_rdev
    except OSError as exc:
        raise DeviceValidationError(
            f"impossibile verificare {device}: {exc.strerror or exc}"
        ) from exc

    if not validate_device(device):
        raise DeviceValidationError(f"{device} non è una Logitech K780 valida")

    # O_NOFOLLOW è direttamente disponibile (la discovery dipende da /sys,
    # quindi Linux è prerequisito): nessun fallback silenzioso.
    flags = os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        fd = os.open(device, flags)
    except PermissionError as exc:
        raise DeviceWriteError(
            f"nessun permesso di scrittura su {device}: esegui con sudo oppure "
            "crea la regola udev opportuna."
        ) from exc
    except FileNotFoundError as exc:
        raise DeviceWriteError(f"dispositivo non trovato: {device}") from exc
    except OSError as exc:
        raise DeviceWriteError(f"errore aprendo {device}: {exc.strerror or exc}") from exc

    # Si raccoglie l'errore in "pending" per non perdere quello originale se
    # os.close(fd) solleva a sua volta un OSError in finally.
    pending: K780Error | None = None
    try:
        opened = os.fstat(fd)
        if opened.st_rdev != expected_rdev:
            pending = DeviceValidationError(
                f"{device} è cambiato tra la lettura iniziale del nodo e l'apertura "
                "(dispositivo diverso da quello atteso)"
            )
        elif not stat.S_ISCHR(opened.st_mode):
            pending = DeviceWriteError(f"{device} non è un dispositivo a caratteri")
        elif not validate_device(device):
            # Riverifica dell'identità sysfs (HID_NAME/HID_ID) subito prima
            # della scrittura: il kernel riutilizza il minor più basso libero,
            # quindi un altro dispositivo potrebbe aver preso il posto di
            # hidrawN con lo stesso rdev (il confronto rdev non lo rileva).
            pending = DeviceValidationError(
                f"{device} non è più la Logitech K780 validata al momento della scrittura"
            )
        else:
            written = os.write(fd, payload)
            if written != len(payload):
                pending = DeviceWriteError(
                    f"scrittura parziale su {device}: {written}/{len(payload)} byte"
                )
    except OSError as exc:
        pending = DeviceWriteError(f"errore su {device}: {exc.strerror or exc}")
    finally:
        try:
            os.close(fd)
        except OSError as exc:
            if pending is None:
                pending = DeviceWriteError(
                    f"errore chiudendo {device}: {exc.strerror or exc}"
                )

    if pending is not None:
        raise pending


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
HELP_TEXT = """Uso: k780_fn.py [function|media] [--device /dev/hidrawN] [--short-report]

Senza argomento la modalità viene letta dal file k780_fn.conf (se presente,
nella stessa directory dello script); altrimenti si imposta la modalità
"function" (predefinita). Precedenza: argomento CLI > k780_fn.conf > default.

"function" -> F1-F12 emettono i tasti funzione (senza premere Fn).
"media"    -> comportamento di fabbrica (funzioni media di default).

Opzioni:
  --device PATH   forza il dispositivo /dev/hidrawN (con validazione)
  --short-report  usa il report corto di riserva (diagnostica)
  --help, -h      mostra questo help
"""


class ParsedArgs(NamedTuple):
    """Argomenti interpretati. mode_given indica se la modalità è stata
    passata esplicitamente su CLI (e quindi non va letta dal config)."""

    mode: str
    device: str | None
    short: bool
    mode_given: bool


def parse_args(argv: list[str]) -> ParsedArgs | None:
    """Interpreta gli argomenti.

    Ritorna ParsedArgs(mode, device, short, mode_given). Lancia UsageError su
    uso errato. Ritorna None se è stato richiesto l'help (già stampato).
    """
    mode = "function"
    device: str | None = None
    short = False
    mode_seen = False
    device_seen = False
    short_seen = False

    # --help ha sempre priorità, anche se compare dopo un argomento non
    # valido (comportamento atteso, conforme ad argparse).
    if any(arg in ("--help", "-h") for arg in argv):
        print(HELP_TEXT)
        return None

    i = 0
    while i < len(argv):
        arg = argv[i]

        if arg == "--device" or arg.startswith("--device="):
            if device_seen:
                raise UsageError("--device specificato più di una volta")
            device_seen = True
            if arg == "--device":
                if i + 1 >= len(argv):
                    raise UsageError("--device richiede un percorso")
                value = argv[i + 1]
                i += 1
            else:
                value = arg.split("=", 1)[1]
            if not DEVICE_PATH_RE.fullmatch(value):
                raise UsageError(
                    f"--device deve essere nel formato /dev/hidrawN (ricevuto {value!r})"
                )
            device = value

        elif arg == "--short-report":
            if short_seen:
                raise UsageError("--short-report specificato più di una volta")
            short_seen = True
            short = True

        elif arg in ("function", "media"):
            if mode_seen:
                raise UsageError("modalità specificata più di una volta")
            mode_seen = True
            mode = arg

        else:
            raise UsageError(f"argomento non riconosciuto: {arg!r}")

        i += 1

    return ParsedArgs(mode=mode, device=device, short=short, mode_given=mode_seen)


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    try:
        parsed = parse_args(argv)
    except UsageError as exc:
        print(f"ERRORE: {exc}", file=sys.stderr)
        return 2

    if parsed is None:  # help richiesto
        return 0

    mode, device, short = parsed.mode, parsed.device, parsed.short
    # Suffisso del messaggio di successo: indica da dove viene la modalità.
    source = ""
    try:
        if not parsed.mode_given:
            # Nessuna modalità su CLI: la scelta viene dal file di configurazione
            # (se presente), altrimenti resta il default "function".
            config_mode = load_config_mode()
            if config_mode is not None:
                mode = config_mode
                source = f" (modalità letta da {CONFIG_FILENAME})"
        # Difensivo: se in futuro una modalità non valida arrivasse qui,
        # build_payload solleva UsageError (exit 2) invece di un traceback.
        payload = build_payload(mode, short=short)
    except UsageError as exc:
        print(f"ERRORE: {exc}", file=sys.stderr)
        return 2
    label = "tasti funzione (F1-F12)" if mode == "function" else "funzioni media (di fabbrica)"

    # Risoluzione del dispositivo. La validazione finale è in write_report.
    try:
        if device is not None:
            devices = [device]
        else:
            devices = wait_for_devices()
            if not devices:
                raise DeviceNotFoundError(
                    "tastiera Logitech K780 non trovata. Assicurati che sia "
                    "accesa e collegata al ricevitore Unifying oppure via Bluetooth."
                )
    except DeviceNotFoundError as exc:
        print(f"ERRORE: {exc}", file=sys.stderr)
        return 1

    if len(devices) > MAX_DEVICES:
        print(
            f"ATTENZIONE: trovate {len(devices)} K780; ne scrivo su {MAX_DEVICES} "
            f"(la prima: {devices[0]}). Usa --device per scegliere quella corretta.",
            file=sys.stderr,
        )

    # Scrittura sul dispositivo trovato.
    ok = True
    for target in devices[:MAX_DEVICES]:
        try:
            write_report(target, payload)
        except K780Error as exc:
            print(f"ERRORE: {exc}", file=sys.stderr)
            ok = False

    if not ok:
        return 1

    print(f"Fatto: la K780 ora usa {label} come valore di default{source}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())