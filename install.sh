#!/usr/bin/env bash
#
# Installa lo script k780_fn.py e il servizio systemd utente che lo esegue
# automaticamente al login (modalità "function" di default).
#
# Uso: ./install.sh
set -euo pipefail

# readlink -f risolve il percorso reale: se install.sh viene invocato tramite
# un symlink, dirname del solo BASH_SOURCE[0] darebbe la directory del link.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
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

# 3. Rendi lo script eseguibile (il servizio invoca già python3).
chmod +x "$SCRIPT_DIR/k780_fn.py"

# 4. Genera l'unità con i percorsi reali del progetto (sostituzione di @SCRIPT_DIR@).
#    Si escapano i metacharatteri sed (& | \) per rendere la sostituzione robusta.
#    Si scrive su un file temporaneo e si fa mv -f, per non seguire un eventuale
#    symlink preesistente in ~/.config/systemd/user.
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
mv -f "$tmp_dst" "$SERVICE_DST"
trap - EXIT

# 5. Abilita e avvia il servizio.
systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
systemctl --user start "$SERVICE_NAME"

echo
echo "== Stato del servizio =="
systemctl --user status "$SERVICE_NAME" --no-pager || true

echo
echo "== Verifica dei tasti =="
echo "Premi F1: dovrebbe emettere il normale F1 (non la funzione speciale)."
echo "Premi Fn+F1: dovrebbe emettere la funzione speciale."
echo
echo "Per disattivare l'avvio automatico al login:"
echo "  systemctl --user disable $SERVICE_NAME"
echo "Per togliere completamente il servizio:"
echo "  systemctl --user disable --now $SERVICE_NAME"
echo "  rm -f '$SERVICE_DST' && systemctl --user daemon-reload"