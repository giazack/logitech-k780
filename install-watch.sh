#!/usr/bin/env bash
#
# Installa k780_watch.py come servizio utente k780-fn-watch.service.
# Lo script oneshot k780-fn.service (installato da install.sh) resta: al boot
# applica subito la modalità, il watcher la mantiene quando la tastiera si
# scollega e torna. La modalità viene sempre letta da k780_fn.conf.
#
# Uso: ./install-watch.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_NAME="k780-fn-watch.service"
SERVICE_SRC="$SCRIPT_DIR/systemd/$SERVICE_NAME"
SERVICE_DST="$SERVICE_DIR/$SERVICE_NAME"

echo "== Logitech K780 - installazione watcher =="

[[ -r "$SCRIPT_DIR/k780_watch.py" ]] || {
  echo "ERRORE: watcher mancante: $SCRIPT_DIR/k780_watch.py" >&2
  exit 1
}
[[ -r "$SERVICE_SRC" ]] || {
  echo "ERRORE: unità template mancante: $SERVICE_SRC" >&2
  exit 1
}
if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
  echo "ERRORE: nessun bus systemd --user (XDG_RUNTIME_DIR vuoto)." >&2
  echo "  Accedi da una sessione desktop o abilita il lingering:" >&2
  echo "    loginctl enable-linger \"${USER:-$(id -un)}\"" >&2
  exit 1
fi
systemctl --user show-environment >/dev/null 2>&1 || {
  echo "ERRORE: systemd --user non risponde (sessione non pronta)." >&2
  exit 1
}

# Stessa escaping di install.sh: systemd espande % e $ in ExecStart= e gli
# specifier anche in Documentation=; le virgolette vanno raddoppiate nel parser.
escaped_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%/g' -e 's/[\\&|]/\\&/g' -e 's/\$/$$/g' -e 's/"/\\\\"/g')
escaped_readme_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%25/g' -e 's/[\\&|]/\\&/g' -e 's/ /%%20/g')

mkdir -p "$SERVICE_DIR"
if [[ -L "$SERVICE_DST" || ( -e "$SERVICE_DST" && ! -f "$SERVICE_DST" ) ]]; then
  echo "ERRORE: $SERVICE_DST esiste ma non è un file regolare; rimuovilo e riprova." >&2
  exit 1
fi
tmp_dst="$(mktemp "$SERVICE_DIR/.k780-fn-watch.service.XXXXXX")"
trap 'rm -f "$tmp_dst"' EXIT
sed -e "s|@SCRIPT_DIR@|$escaped_dir|g" \
    -e "s|@README_DIR@|$escaped_readme_dir|g" \
    "$SERVICE_SRC" > "$tmp_dst"
chmod 644 "$tmp_dst"
mv -T -f "$tmp_dst" "$SERVICE_DST"
trap - EXIT

systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
systemctl --user restart "$SERVICE_NAME"

echo
echo "== Stato del watcher =="
systemctl --user status "$SERVICE_NAME" --no-pager || true
echo
echo "Per fermare il watcher: systemctl --user disable --now $SERVICE_NAME"
