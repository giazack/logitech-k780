#!/usr/bin/env bash
#
# Installa lo script k780_fn.py e il servizio systemd utente che lo esegue
# automaticamente al login. La modalità applicata è quella letta dal file di
# configurazione k780_fn.conf (default: "function", l'unità non passa più
# nessun argomento in modo esplicito).
#
# Uso: ./install.sh
set -euo pipefail

# readlink -f risolve il percorso reale: se install.sh viene invocato tramite
# un symlink, dirname del solo BASH_SOURCE[0] darebbe la directory del link.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# HOME è richiesta per il servizio utente: con set -u un valore non impostato
# produce un errore bash grezzo, uno vuoto aprirebbe l'installazione sotto /.
if [[ -z "${HOME:-}" ]]; then
  echo "ERRORE: variabile HOME non impostata o vuota." >&2
  exit 1
fi

SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_NAME="k780-fn.service"
SERVICE_SRC="$SCRIPT_DIR/systemd/$SERVICE_NAME"
SERVICE_DST="$SERVICE_DIR/$SERVICE_NAME"

echo "== Logitech K780 - installazione =="

# 1. Preflight: script principale e unità template devono esistere e leggibili.
[[ -r "$SCRIPT_DIR/k780_fn.py" ]] || {
  echo "ERRORE: script mancante: $SCRIPT_DIR/k780_fn.py" >&2
  exit 1
}
[[ -r "$SERVICE_SRC" ]] || {
  echo "ERRORE: unità template mancante: $SERVICE_SRC" >&2
  exit 1
}

# 2. Preflight: deve esserci un bus systemd --user (sessione, non solo SSH).
[[ -n "${XDG_RUNTIME_DIR:-}" ]] || {
  echo "ERRORE: nessun bus systemd --user (XDG_RUNTIME_DIR vuoto)." >&2
  echo "  Accedi da una sessione desktop o abilita il lingering:" >&2
  echo "    loginctl enable-linger \"${USER:-$(id -un)}\"" >&2
  exit 1
}
systemctl --user show-environment >/dev/null 2>&1 || {
  echo "ERRORE: systemd --user non risponde (sessione non pronta)." >&2
  exit 1
}

# 3. Rendi lo script eseguibile (per l'esecuzione manuale ./k780_fn.py; il
#    servizio lo invoca esplicitamente con /usr/bin/env python3).
chmod +x "$SCRIPT_DIR/k780_fn.py"

# 4. Genera l'unità con i percorsi reali del progetto (sostituzione di @SCRIPT_DIR@).
#    Si escapano i metacharatteri sed (& | \) per rendere la sostituzione robusta.
#    Si scrive su un file temporaneo e si fa mv -T -f, per non seguire un
#    eventuale symlink preesistente in ~/.config/systemd/user.
mkdir -p "$SERVICE_DIR"
if [[ -L "$SERVICE_DST" ]]; then
  echo "ERRORE: $SERVICE_DST è un symlink; rimuovilo e riprova." >&2
  exit 1
fi
if [[ -e "$SERVICE_DST" && ! -f "$SERVICE_DST" ]]; then
  echo "ERRORE: $SERVICE_DST non è un file regolare (directory); rimuovila e riprova." >&2
  exit 1
fi
# Escaping per i metacharatteri sed (& | \). Inoltre, in ExecStart= systemd
# espande gli specifier (%h, %U, ...) e le variabili d'ambiente ($VAR): un %
# letterale va raddoppiato in %% e un $ in $$ (verificato empiricamente:
# systemd espande $HOME nelle righe ExecStart=). La " è anche un delimitatore
# di quoting nel parser di ExecStart (con quoting sbilanciato l'unità non si
# carica): va raddoppiata in \\" così arrivi come \" letterale al parser.
# L'ordine è essenziale: la " va escapata DOPO s/[\\&|]/\\&/g, altrimenti i
# backslash introdotti verrebbero raddoppiati.
escaped_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%/g' -e 's/[\\&|]/\\&/g' -e 's/\$/$$/g' -e 's/"/\\\\"/g')
# Documentation= è un URI file:: systemd espande gli specifier anche qui,
# quindi % letterale va scritto %%25 e gli spazi %%20 (verificato con
# systemd-analyze verify: %20/%25 grezzi produrrebbero "Slot non valido").
# L'ordine %25 prima di %20 evita riedizione dei %.
# Limite noto: percorsi contenenti altri caratteri URI-unsafe (# ? o
# caratteri di controllo) non sono supportati per il link di documentazione,
# ma il servizio avvia comunque (ExecStart= ora gestisce anche $ e "). I
# backslash singoli nel percorso sono supportati (systemd li preserva dentro
# le virgolette); due o più backslash consecutivi no (caso patologico).
escaped_readme_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%25/g' -e 's/[\\&|]/\\&/g' -e 's/ /%%20/g')
tmp_dst="$(mktemp "$SERVICE_DIR/.k780-fn.service.XXXXXX")"
trap 'rm -f "$tmp_dst"' EXIT
sed -e "s|@SCRIPT_DIR@|$escaped_dir|g" \
    -e "s|@README_DIR@|$escaped_readme_dir|g" \
    "$SERVICE_SRC" > "$tmp_dst"
chmod 644 "$tmp_dst"
# Ricontrollo subito prima della mv (finestra minima tra preflight e rename):
# il nodo potrebbe essere cambiato nel frattempo. mv -T impedisce che una
# directory comparsa nel frattempo "assorba" il temporaneo al suo interno.
if [[ -L "$SERVICE_DST" || ( -e "$SERVICE_DST" && ! -f "$SERVICE_DST" ) ]]; then
  echo "ERRORE: $SERVICE_DST è cambiato durante l'installazione; rimuovilo e riprova." >&2
  exit 1
fi
mv -T -f "$tmp_dst" "$SERVICE_DST"
trap - EXIT

# 5. Abilita e avvia il servizio.
systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
# restart (non start): su un'unità Type=oneshot già attiva, "start" è un no-op
# che non riesegue ExecStart; "restart" forza la riesecuzione, così re-eseguire
# ./install.sh applica subito la scelta di k780_fn.conf.
# Se l'avvio fallisce (es. k780_fn.conf non valido: lo script esce 2), mostra
# dove guardare invece di interrompere in silenzio con set -e.
systemctl --user restart "$SERVICE_NAME" || {
  echo "ERRORE: avvio di $SERVICE_NAME fallito. Dettagli:" >&2
  echo "  journalctl --user -u $SERVICE_NAME -b --no-pager" >&2
  exit 1
}

echo
echo "== Stato del servizio =="
systemctl --user status "$SERVICE_NAME" --no-pager || true

echo
echo "== Verifica dei tasti =="
# Modalità attesa: delegata al parser di k780_fn.py (load_config_mode), che è
# la fonte di verità: nessuna duplicazione di logica tra installer e script.
# Config assente -> default "function". Una config non valida fa uscire lo
# script con exit 2 e "restart" qui sopra fallisce (il blocco non è raggiunto);
# il fallback è una difesa teorica.
config_mode="$(python3 - "$SCRIPT_DIR/k780_fn.py" <<'PY'
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("k780_fn", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
print(m.load_config_mode() or "function")
PY
)" || config_mode="function"
if [[ -f "$SCRIPT_DIR/k780_fn.conf" ]]; then
    echo "Modalità applicata (da k780_fn.conf): $config_mode."
else
    echo "Nessun file k780_fn.conf: si applica il default 'function'."
fi
if [[ "$config_mode" == "media" ]]; then
    echo "Premi F1: emette la funzione speciale."
    echo "Premi Fn+F1: emette il normale F1."
else
    echo "Premi F1: emette il normale F1 (senza premere Fn)."
    echo "Premi Fn+F1: emette la funzione speciale."
fi
echo
echo "Per disattivare l'avvio automatico al login:"
echo "  systemctl --user disable $SERVICE_NAME"
echo "Per togliere completamente il servizio:"
echo "  systemctl --user disable --now $SERVICE_NAME"
echo "  rm -f '$SERVICE_DST' && systemctl --user daemon-reload"