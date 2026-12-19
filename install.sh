#!/usr/bin/env bash
#
# Installs the k780_fn.py script and the user systemd service that runs it
# automatically at login. The applied mode is the one read from the
# configuration file k780_fn.conf (default: "function"; the unit no longer
# passes any argument explicitly).
#
# Usage: ./install.sh
set -euo pipefail

# readlink -f resolves the real path: if install.sh is invoked through
# a symlink, dirname of BASH_SOURCE[0] alone would give the link's directory.
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# HOME is required for the user service: with set -u an unset value
# produces a raw bash error, an empty one would install under /.
if [[ -z "${HOME:-}" ]]; then
  echo "ERROR: HOME variable is unset or empty." >&2
  exit 1
fi

SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_NAME="k780-fn.service"
SERVICE_SRC="$SCRIPT_DIR/systemd/$SERVICE_NAME"
SERVICE_DST="$SERVICE_DIR/$SERVICE_NAME"

echo "== Logitech K780 - installation =="

# 1. Preflight: main script and template unit must exist and be readable.
[[ -r "$SCRIPT_DIR/k780_fn.py" ]] || {
  echo "ERROR: missing script: $SCRIPT_DIR/k780_fn.py" >&2
  exit 1
}
[[ -r "$SERVICE_SRC" ]] || {
  echo "ERROR: missing template unit: $SERVICE_SRC" >&2
  exit 1
}

# 2. Preflight: a systemd --user bus must be present (session, not SSH only).
[[ -n "${XDG_RUNTIME_DIR:-}" ]] || {
  echo "ERROR: no systemd --user bus (XDG_RUNTIME_DIR empty)." >&2
  echo "  Log in from a desktop session or enable lingering:" >&2
  echo "    loginctl enable-linger \"${USER:-$(id -un)}\"" >&2
  exit 1
}
systemctl --user show-environment >/dev/null 2>&1 || {
  echo "ERROR: systemd --user not responding (session not ready)." >&2
  exit 1
}

# 3. Make the script executable (for manual execution ./k780_fn.py; the
#    service invokes it explicitly with /usr/bin/env python3).
chmod +x "$SCRIPT_DIR/k780_fn.py"

# 4. Generate the unit with the project's real paths (replace @SCRIPT_DIR@).
#    Escape sed metacharacters (& | \) to make the replacement robust.
#    Write to a temporary file then mv -T -f, so as not to follow any
#    pre-existing symlink in ~/.config/systemd/user.
mkdir -p "$SERVICE_DIR"
if [[ -L "$SERVICE_DST" ]]; then
  echo "ERROR: $SERVICE_DST is a symlink; remove it and retry." >&2
  exit 1
fi
if [[ -e "$SERVICE_DST" && ! -f "$SERVICE_DST" ]]; then
  echo "ERROR: $SERVICE_DST is not a regular file (it is a directory); remove it and retry." >&2
  exit 1
fi
# Escaping of sed metacharacters (& | \). Also, in ExecStart= systemd
# expands specifiers (%h, %U, ...) and environment variables ($VAR): a %
# literal must be doubled to %% and a $ to $$ (verified empirically:
# systemd expands $HOME in ExecStart= lines). The " is also a quoting
# delimiter in the ExecStart parser (with unbalanced quoting the unit will not
# load): it must be doubled to \\" so the parser receives \" literally.
# The order is essential: the " must be escaped AFTER s/[\\&|]/\\&/g, otherwise the
# backslashes introduced would be doubled.
escaped_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%/g' -e 's/[\\&|]/\\&/g' -e 's/\$/$$/g' -e 's/"/\\\\"/g')
# Documentation= is a file: URI: systemd expands specifiers here too,
# so a literal % must be written %%25 and spaces %%20 (verified with
# systemd-analyze verify: raw %20/%25 would produce "Invalid slot").
# The %25-before-%20 order avoids re-editing the %.
# Known limitation: paths containing other URI-unsafe characters (# ? or
# control characters) are not supported for the documentation link,
# but the service still starts (ExecStart= now handles $ and " too). Single
# backslashes in the path are supported (systemd preserves them inside
# quotes); two or more consecutive backslashes are not (pathological case).
escaped_readme_dir=$(printf '%s' "$SCRIPT_DIR" | sed -e 's/%/%%25/g' -e 's/[\\&|]/\\&/g' -e 's/ /%%20/g')
tmp_dst="$(mktemp "$SERVICE_DIR/.k780-fn.service.XXXXXX")"
trap 'rm -f "$tmp_dst"' EXIT
sed -e "s|@SCRIPT_DIR@|$escaped_dir|g" \
    -e "s|@README_DIR@|$escaped_readme_dir|g" \
    "$SERVICE_SRC" > "$tmp_dst"
chmod 644 "$tmp_dst"
# Re-check right before the mv (minimal window between preflight and rename):
# the node may have changed in the meantime. mv -T prevents a
# directory that appeared in the meantime from "absorbing" the temporary file.
if [[ -L "$SERVICE_DST" || ( -e "$SERVICE_DST" && ! -f "$SERVICE_DST" ) ]]; then
  echo "ERROR: $SERVICE_DST changed during installation; remove it and retry." >&2
  exit 1
fi
mv -T -f "$tmp_dst" "$SERVICE_DST"
trap - EXIT

# 5. Enable and start the service.
systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
# restart (not start): on an already active Type=oneshot unit, "start" is a no-op
# that does not re-run ExecStart; "restart" forces re-execution, so running
# ./install.sh again applies the k780_fn.conf choice immediately.
# If startup fails (e.g. invalid k780_fn.conf: the script exits 2), show
# where to look instead of failing silently with set -e.
systemctl --user restart "$SERVICE_NAME" || {
  echo "ERROR: failed to start $SERVICE_NAME. Details:" >&2
  echo "  journalctl --user -u $SERVICE_NAME -b --no-pager" >&2
  exit 1
}

echo
echo "== Service status =="
systemctl --user status "$SERVICE_NAME" --no-pager || true

echo
echo "== Key check =="
# Expected mode: delegated to k780_fn.py's parser (load_config_mode), which is
# the source of truth: no logic duplication between installer and script.
# Missing config -> "function" default. An invalid config makes the
# script exit with code 2 and "restart" above fails (this block is not reached);
# the fallback is only a theoretical defense.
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
    echo "Applied mode (from k780_fn.conf): $config_mode."
else
    echo "No k780_fn.conf file: applying the 'function' default."
fi
if [[ "$config_mode" == "media" ]]; then
    echo "Press F1: emits the special function."
    echo "Press Fn+F1: emits normal F1."
else
    echo "Press F1: emits normal F1 (without pressing Fn)."
    echo "Press Fn+F1: emits the special function."
fi
echo
echo "To disable automatic startup at login:"
echo "  systemctl --user disable $SERVICE_NAME"
echo "To remove the service completely:"
echo "  systemctl --user disable --now $SERVICE_NAME"
echo "  rm -f '$SERVICE_DST' && systemctl --user daemon-reload"