# Logitech K780 — tasti funzione F1–F12 senza premere Fn

Questo progetto permette di cambiare il comportamento dei tasti di funzione
della tastiera **Logitech K780**:

- **modalità `function` (consigliata, default)** → premendo **F1–F12** si
  ottengono i normali tasti funzione (es. `F5` per aggiorna, `F11` per
  fullscreen); premendo **Fn+F1–F12** si ottengono le funzioni speciali
  (volume, luminosità, retroilluminazione, ecc.).
- **modalità `media`** → comportamento di fabbrica, cioè le funzioni speciali
  premono per prime e i tasti funzione richiedono Fn.

La modalità da applicare (a ogni esecuzione manuale o al login, tramite il
servizio) si sceglie editando il file di configurazione **`k780_fn.conf`**,
nella stessa directory dello script: vedi la sezione dedicata più avanti.

Il progetto invia direttamente al dispositivo HID il report che Solaar /
Logitech Options userebbero per invertire la modalità Fn. **Non serve
installare Solaar** né alcun software di Logitech: solo Python 3 (libreria
standard) e la tastiera collegata (ricevitore Unifying USB o Bluetooth).

> ⚠️ L'operazione è **idempotente** e non tocca altri dispositivi. Il valore è
> memorizzato nella memoria della tastiera, quindi sopravvive al riavvio del
> sistema; può però azzerarsi se la tastiera viene spenta o disconnessa
> (in quel caso ri-esecuzione manuale o, per il login, il servizio systemd).

### Come funziona in breve

1. lo script legge la modalità scelta da `k780_fn.conf` (o dal comando su CLI,
   o il default `function` se il file non esiste);
2. cerca la K780 in `/sys/class/hidraw/*/device/uevent` (`HID_NAME` + `HID_ID`:
   ricevitore Unifying `Logitech K780` / bus `0003` / product `405b`, oppure
   Bluetooth diretto `Keyboard K780` / bus `0005` / product `b33b`);
3. apre `/dev/hidrawN` con `O_NOFOLLOW` e ci scrive il report HID++ di 20 byte
   (comando "Fn inversion" già usato da Solaar/Logitech Options);
4. la tastiera memorizza la scelta nelle proprie NVRAM: sopravvive al riavvio
   del sistema senza bisogno di alcun software.

---

## Struttura

```
logitechk780/
├── k780_fn.py            # script principale (Python, dipendenze: nessuna)
├── k780_fn.conf          # file di configurazione (scelta persistente Fn/no-Fn)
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
- Tastiera K780 accesa e collegata al ricevitore Unifying USB oppure via
  Bluetooth
- Permesso di scrittura su `/dev/hidraw*` della K780 (su chi esegue lo script
  l'accesso è già dato via ACL; in caso contrario basta una regola udev o `sudo`)

---

## Uso manuale

```bash
cd ~/SCRIPTS/logitechk780

# applica la modalità scelta in k780_fn.conf
# (se il file non esiste, imposta "function")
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
| `2`    | uso errato (argomenti CLI non validi o `k780_fn.conf` non valido) |

Se la tastiera non è rilevata subito, lo script attende fino a **5 secondi**
prima di dichiararla mancante.

---

## File di configurazione `k780_fn.conf`

Il file `k780_fn.conf`, nella stessa directory dello script, contiene la
scelta **persistente** tra i due comportamenti dei tasti F1–F12. Basta
modificarlo e (ri)eseguire lo script senza argomenti: la scelta viene inviata
alla tastiera, che la memorizza nella sua memoria (sopravvive al riavvio del
sistema). Al login se ne occupa il servizio systemd (che invoca lo script
senza argomenti, quindi legge proprio questo file).

Formato (le righe che iniziano con `#` sono commenti):

```
# function -> F1-F12 emettono i tasti funzione (senza premere Fn)
# media    -> comportamento di fabbrica (funzioni media di default)
mode = function
```

- `mode = function` → **senza Fn**: premendo F1–F12 si ottiene il normale
  tasto funzione; le funzioni speciali (volume, luminosità, ecc.) richiedono
  Fn+F1–F12.
- `mode = media` → **con Fn**: comportamento di fabbrica, le funzioni
  speciali premono per prime e i tasti funzione richiedono Fn.

Regole di lettura (implementate da `load_config_mode()`):

- se il file non esiste, il default è `function`;
- righe vuote e commenti (`#`, anche a fine riga) ignorati;
- la chiave è `mode` (case-insensitive); le chiavi sconosciute sono ignorate;
- il valore è `function` o `media` (case-insensitive); una riga senza `=` è
  trattata come shorthand del valore (`media` equivale a `mode = media`);
- se compare più di una riga `mode` valida, vince l'ultima;
- contenuto non valido (valore fuori lista, file senza riga `mode`) →
  `ConfigError` con exit code `2` e un messaggio chiaro su stderr.

**Precedenza:** argomento esplicito su CLI > `k780_fn.conf` > default
`function`. Quindi:

```bash
# usa il config (senza argomenti)
python3 k780_fn.py

# forza media, ignorando il config
python3 k780_fn.py media
```

Dopo aver modificato il file, per applicare subito la nuova scelta senza
attendere il prossimo login: `systemctl --user restart k780-fn.service`
(se il servizio è installato), oppure riesegui lo script senza argomenti.

> ⚠️ **Servizio già installato prima di questa modifica:** l'unità
> `k780-fn.service` precedente forzava `function` al login (ExecStart con
> l'argomento esplicito). Per far applicare al login la scelta del file di
> configurazione, riesegui `./install.sh`: rigenera l'unità senza argomenti.

---

## Attivazione automatica al login

Il servizio systemd utente (`k780-fn.service`) esegue lo script **senza
argomenti**: la modalità è quindi letta da `k780_fn.conf` (o, se il file non
esiste, si applica il default `function`) all'avvio della sessione.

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

- Assicurati che la K780 sia **accesa** e collegata (ricevitore Unifying o
  Bluetooth). La discovery legge `/sys/class/hidraw/hidraw*/device/uevent` e
  cerca `HID_NAME=Logitech K780` + `HID_ID=...0000405B` (Unifying USB) oppure
  `HID_NAME=Keyboard K780` + `HID_ID=...0000B33B` (Bluetooth).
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

### Il servizio fallisce al login (errore di configurazione nel journal)

Il file `k780_fn.conf` esiste ma contiene una riga non valida (valore fuori da
`function`/`media`, o nessuna riga `mode` valida). Il motivo è nel log:

```bash
journalctl --user -u k780-fn.service -b --no-pager
```

Correggi il file, oppure cancellalo per tornare al default `function`
(riesegui `./install.sh` se l'unità non è stata aggiornata di recente).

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

---

## Watcher: riapplica la modalità quando la K780 si riconnette

`k780_fn.service` è un `oneshot`: al boot applica `k780_fn.conf`, ma la K780 si
resetta al default di fabbrica (**media**, tasti funzione con Fn) a ogni
accensione/riconnessione. `k780_watch.py` resta in memoria e ripristina la
modalità configurata appena il dispositivo HID ricompare.

- Scansione di `/sys/class/hidraw/*/device/uevent` ogni **2 s**: nessun traffico
  HID e nessun log quando la tastiera è assente.
- Rileva la "nuova" K780 confrontando `st_dev`/`st_ino` del nodo `/dev/hidrawN`
  (il numero può essere lo stesso, l'inode no): scrive una sola volta per
  connessione, con retry brevi se il device non è ancora pronto.
- Verifica opzionale dello stato via HID++ 2.0 feature `40A2` (0 = function,
  1 = media) e ricontrollo ogni **30 s** mentre la tastiera è presente, per
  intercettare un reset senza che il nodo sparisca. Se la lettura non risponde
  (es. ricevitore Unifying), la scrittura è considerata riuscita se il kernel
  l'ha accettata.
- Rileva modifiche a `k780_fn.conf` (mtime + dimensione) e riapplica senza
  riavviare il servizio; un config non valido viene segnalato e si mantiene
  l'ultima modalità valida, senza interrompere il watcher.
- Riconosce sia la K780 via Unifying USB (`Logitech K780`, bus `0003`,
  product `405b`) sia quella via Bluetooth (`Keyboard K780`, bus `0005`,
  product `b33b`).

Installazione (utente, richiede il bus `systemd --user`):

```bash
./install.sh          # oneshot al boot (se non già installato)
./install-watch.sh    # watcher permanente k780-fn-watch.service
systemctl --user status k780-fn-watch.service --no-pager
journalctl --user -u k780-fn-watch.service -f
```

Disattivazione: `systemctl --user disable --now k780-fn-watch.service`.
Test: `python3 -m unittest discover -s tests -q` (nessun dispositivo reale:
sysfs, orologio, scrittura e lettura sono iniettati nei test).
Vedi anche la documentazione del progetto e le pagine sugli host su cui gira lo script.