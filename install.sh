#!/bin/sh
# Install minx: one venv on the system python, a launcher, an app entry and the icons.
set -eu

APP_ID="local.minx"
PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VENV="$PROJECT_DIR/.venv"
ICONS="$PROJECT_DIR/src/minx/gtk/icons/hicolor"
SYSTEM_PYTHON="${SYSTEM_PYTHON:-/usr/bin/python3}"
BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/minx"
APPS_DIR="$HOME/.local/share/applications"
DESKTOP="$APPS_DIR/$APP_ID.desktop"
ICON_DIR="$HOME/.local/share/icons/hicolor"
COLOR_ICON="$ICON_DIR/scalable/apps/$APP_ID.svg"
SYMBOLIC_ICON="$ICON_DIR/symbolic/apps/$APP_ID-symbolic.svg"

fail() {
    echo "error: $*" >&2
    exit 1
}

# a stale icon cache hides new icons; without a cache GTK reads the folders directly
refresh_icons() {
    [ -f "$ICON_DIR/icon-theme.cache" ] || return 0
    for tool in gtk4-update-icon-cache gtk-update-icon-cache; do
        if command -v "$tool" >/dev/null 2>&1; then
            "$tool" -q -t -f "$ICON_DIR"
            return 0
        fi
    done
}

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$LAUNCHER" "$DESKTOP" "$COLOR_ICON" "$SYMBOLIC_ICON"
    refresh_icons
    echo "removed the launcher, the app entry and the icons; the venv at $VENV stays until you delete it"
    exit 0
fi
[ $# -eq 0 ] || fail "usage: $0 [--uninstall]"

command -v uv >/dev/null 2>&1 || fail "uv not found on PATH"

# bare minx opens the window, so the GTK stack is required, not optional
"$SYSTEM_PYTHON" - <<'EOF' || fail "$SYSTEM_PYTHON needs PyGObject with GTK 4, libadwaita 1.8 or later and GtkSourceView 5 (Arch: pacman -S python-gobject gtk4 libadwaita gtksourceview5)"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")
from gi.repository import Adw
if not hasattr(Adw, "ShortcutsDialog"):
    raise SystemExit("libadwaita is older than 1.8")
EOF

# --system-site-packages is how the venv reaches PyGObject; one without it is rebuilt
if ! "$VENV/bin/python" -c "import gi" 2>/dev/null; then
    echo "building the venv at $VENV on $SYSTEM_PYTHON"
    uv venv --clear --system-site-packages --python "$SYSTEM_PYTHON" "$VENV"
fi
uv pip install --python "$VENV/bin/python" -e "$PROJECT_DIR"

# Entity-linking model for the mem0 spaCy pipeline; skipped when already present.
if ! "$VENV/bin/python" -c "import en_core_web_sm" >/dev/null 2>&1; then
    "$VENV/bin/python" -m spacy download en_core_web_sm
fi

mkdir -p "$BIN_DIR" "$APPS_DIR" "$(dirname -- "$COLOR_ICON")" "$(dirname -- "$SYMBOLIC_ICON")"
cat > "$LAUNCHER" <<EOF
#!/bin/sh
exec "$VENV/bin/minx" "\$@"
EOF
chmod +x "$LAUNCHER"

cp "$ICONS/scalable/apps/$APP_ID.svg" "$COLOR_ICON"
cp "$ICONS/symbolic/apps/$APP_ID-symbolic.svg" "$SYMBOLIC_ICON"
refresh_icons

# named after the application id, so GNOME ties the window to this entry
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Minx
Comment=OpenAI Responses API chat harness
Exec="$LAUNCHER"
Icon=$APP_ID
Terminal=false
Categories=Utility;
StartupNotify=true
StartupWMClass=$APP_ID
EOF
if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$DESKTOP"
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR"
fi

echo "installed: $LAUNCHER, $DESKTOP and the icons (minx runs from $VENV)"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "note: add $BIN_DIR to PATH to run 'minx' from a shell" ;;
esac
if command -v systemctl >/dev/null 2>&1 \
    && ! systemctl --user show-environment 2>/dev/null | grep -q '^OPENAI_API_KEY='; then
    echo "note: OPENAI_API_KEY is not in your desktop session, so the app entry cannot start minx; see 'API key' in README.md"
fi
