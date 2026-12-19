# Logitech K780 — tasti funzione F1–F12 senza premere Fn

Questo progetto permette di cambiare il comportamento dei tasti di funzione
della tastiera **Logitech K780**:

- **modalità `function` (consigliata, default)** → premendo **F1–F12** si
  ottengono i normali tasti funzione (es. `F5` per aggiorna, `F11` per
  fullscreen); premendo **Fn+F1–F12** si ottengono le funzioni speciali
  (volume, luminosità, retroilluminazione, ecc.).
- **modalità `media`** → comportamento di fabbrica, cioè le funzioni speciali
  premono per prime e i tasti funzione richiedono Fn.

Il progetto invia direttamente al dispositivo HID il report che Solaar /
Logitech Options userebbero per invertere la modalità Fn. **Non serve
installare Solaar** né alcun software di Logitech: solo Python 3 (libreria
standard) e un ricevitore Unifying USB.

> ⚠️ L'operazione è **idempotente** e non tocca altri dispositivi. Il valore è
> memorizzato nella memoria della tastiera, quindi sopravvive al riavvio del
> sistema; può però azzerarsi se la tastiera viene spenta o disconnessa
> (in quel caso ri-esecuzione manuale o, per il login, il servizio systemd).

---

## Struttura

```
logitechk780/
├── k780_fn.py            # script principale (Python, dipendenze: nessuna)
├── install.sh            # installa script + servizio systemd utente
├── systemd/
│   └── k780-fn.service   # unità systemd --user (oneshot, al login)
├── tests/
│   └── test_k780_fn.py   # test unitari (non toccano l'hardware)
└── README.md             # questo documento
```

## Requisiti

- **Linux** (la discovery dipende da `/sys/class/hidraw`, il servizio è
  systemd e l'apertura dei device usa `O_NOFOLLOW`)
- Python 3.7+
- Tastiera K780 accesa e collegata al ricevitore Unifying USB
- Permesso di scrittura su `/dev/hidraw*` della K780 (sul tuo sistema l'utente
  `gianni` lo ha già via ACL; in caso contrario basta una regola udev o `sudo`)

---

## Uso manuale

```bash
cd ~/SCRIPTS/logitechk780

# imposta i tasti funzione come default (modalità consigliata)
python3 k780_fn.py

# ripristina il comportamento di fabbrica (funzioni media di default)
python3 k780_fn.py media

# forza un dispositivo specifico (dopo verifica sysfs)
python3 k780_fn.py --device /dev/hidraw3 function

# report corto di riserva, da usare solo se il report da 20 byte non funziona
python3 k780_fn.py --short-report

# help
python3 k780_fn.py --help
```

L'output è in italiano e il codice di ritorno è:

| Codice | Significato |
|--------|-------------|
| `0`    | successo |
| `1`    | errore dispositivo (non trovata, permessi, scrittura parziale) |
| `2`    | argomenti non validi |

Se la tastiera non è rilevata subito, lo script attende fino a **5 secondi**
prima di dichiararla mancante.

---

## Attivazione automatica al login

Il servizio systemd utente (`k780-fn.service`) esegue lo script in modalità
`function` all'avvio della sessione.

### Installazione (consigliata)

```bash
cd ~/SCRIPTS/logitechk780
./install.sh
```

Lo script di installazione copia l'unità in `~/.config/systemd/user/`, la
ricarica, la abilita e la avvia.

### Verifica

```bash
systemctl --user is-enabled k780-fn.service   # deve dire "enabled"
systemctl --user status k780-fn.service --no-pager
journalctl --user -u k780-fn.service -b --no-pager
```

### Disattivazione

```bash
# disabilita l'avvio automatico (ma lascia il file)
systemctl --user disable k780-fn.service

# rimuove completamente il servizio
systemctl --user disable --now k780-fn.service
rm -f ~/.config/systemd/user/k780-fn.service
systemctl --user daemon-reload
```

Prima di rimuovere il servizio conviene ripristinare la modalità di fabbrica:

```bash
python3 ~/SCRIPTS/logitechk780/k780_fn.py media
```

---

## Test

```bash
cd ~/SCRIPTS/logitechk780
python3 -m unittest tests.test_k780_fn -v
```

I test usano un sysfs finto in una directory temporanea: non toccano `/dev`,
`/sys` reali né la tastiera.

---

## Troubleshooting

### "tastiera Logitech K780 non trovata"

- Assicurati che la K780 sia **accesa** e che il ricevitore Unifying sia
  collegato. La discovery legge `/sys/class/hidraw/hidraw*/device/uevent` e
  cerca `HID_NAME=Logitech K780` + `HID_ID=...0000405B`.
- **Attenzione:** lo script supporta solo il collegamento via **ricevitore
  Unifying USB** (bus `0003`). Se la K780 è accoppiata direttamente via
  Bluetooth (bus `0005`) non viene rilevata.
- Verifica con `ls -l /dev/hidraw*` e `for h in /sys/class/hidraw/hidraw*; do
  grep HID_NAME $h/device/uevent; done`.

### Trovate più di una K780

Con più ricevitori o dispositivi possono esistere più istanze. Lo script ne
scrive solo una (la prima) e stampa un avviso; usa `--device /dev/hidrawN` per
scegliere quella corretta.

### "nessun permesso di scrittura"

Il dispositivo `/dev/hidrawN` è di root. Due soluzioni:

1. **ACL già presente** (caso del tuo utente): funziona senza sudo.
2. **Regola udev** per rendere il dispositivo scrivibile al tuo utente.
   Attenzione: `405b` è il product ID **HID** della tastiera, mentre il
   dispositivo USB padre (il ricevitore Unifying) è `046d:c52b`. La regola
   va quindi agganciata al dispositivo HID figlio, verificando gli attributi
   reali con:

   ```bash
   udevadm info -a -n /dev/hidraw3 | grep -E 'name|idVendor|idProduct'
   ```

   Regola tipica (da adattare all'output trovato):

   ```
   ACTION=="add", SUBSYSTEM=="hidraw", ATTRS{name}=="Logitech K780", MODE="0660", GROUP="input"
   ```

   Poi `sudo udevadm control --reload && sudo udevadm trigger`.

### Il cambio non ha effetto

- Riavvia la tastiera (spegni e accendi) e riprova.
- Prova il report corto di riserva: `python3 k780_fn.py --short-report`.
- Verifica su Windows con Logitech Options che la modalità venga letta come
  attesa.

### Il setting si azzera dopo lo spegnimento della tastiera

È un comportamento noto del firmware. Il servizio al login lo riapplica a ogni
avvio della sessione. Se vuoi che venga riapplicato anche quando la tastiera
viene spenta e riaccesa a sistema già acceso, è possibile aggiungere una regola
udev aggiuntiva (non inclusa in questo progetto per mantenerlo semplice).

---

## Note tecniche sul protocollo

Il report inviato alla K780 è il comando HID++ "Fn inversion" già usato da
Solaar/Logitech Options, nella forma lunga da 20 byte:

```
11 ff 0c 1d 00 00 ... 00   ->  F1-F12 emettono i tasti funzione
11 ff 0c 1d 01 00 ... 00   ->  F1-F12 emettono le funzioni media (di fabbrica)
```

Questa forma è quella confermata empiricamente dalle community (gist di
andrejcremoznik, issue Solaar #437). Il report corto da 7 byte
(`10 02 0c 1c 00/01 ...`) è un'alternativa diagnostica.

> Le informazioni qui raccolte provengono da reverse engineering della
> community; Logitech non supporta ufficialmente questa modifica su Linux.
> Usi a tuo rischio, ma il comando è idempotente e non danneggia la tastiera.