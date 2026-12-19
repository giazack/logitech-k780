#!/usr/bin/env bash
#
# Installs k780_watch.py as the user service k780-fn-watch.service.
# The oneshot script k780-fn.service (installed by install.sh) remains: at boot
# it immediately applies the mode, the watcher maintains it when the keyboard
# disconnects and returns. The mode is always read from k780_fn.conf.
#
# Usage: ./install-watch.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_NAME="k780-fn-watch.service"
SERVICE_SRC="$SCRIPT_DIR/systemd/$SERVICE_NAME"
SERVICE_DST="$SERVICE_DIR/$SERVICE_NAME"

echo "== Logitech K780 - watcher installation =="

[[ -r "$SCRIPT_DIR/k780_watch.py" ]] || {
  echo "ERROR: missing watcher: $SCRIPT_DIR/k780_watch.py" >&2
  exit 1
}
[[ -r "$SERVICE_SRC" ]] || {
  echo "ERROR: missing template unit: $SERVICE_SRC" >&2
  exit 1
}
if [[ -z "${XDG_RUNTIME_DIR:-}" ]]; then
  echo "ERROR: no systemd --user bus (XDG_RUNTIME_DIR empty)." >&2
  echo "  Log in from a desktop session or enable lingering:" >&2
  echo "    loginctl enable-linger \"${USER:-$(id -un)}\"" >&2
  exit 1
fi
systemctl --user show-environment >/dev/null 2>&1 || {
  echo "ERROR: systemd --user not responding (session not ready)." >&2
  exit 1
}

# Same escaping as install.sh: systemd expands % and $ in ExecStart= and
# specifiers also in Documentation=; quotes must be doubled in the parser.
escaped_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%/g' -e 's/[\\&|]/\\&/g' -e 's/\$/$$/g' -e 's/"/\\\\"/g')
escaped_readme_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%25/g' -e 's/[\\&|]/\\&/g' -e 's/ /%%20/g')

mkdir -p "$SERVICE_DIR"
if [[ -L "$SERVICE_DST" || ( -e "$SERVICE_DST" && ! -f "$SERVICE_DST" ) ]]; then
  echo "ERROR: $SERVICE_DST exists but is not a regular file; remove it and retry." >&2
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
echo "== Watcher status =="
systemctl --user status "$SERVICE_NAME" --no-pager || true
echo
echo "To stop the watcher: systemctl --user disable --now $SERVICE_NAME"
