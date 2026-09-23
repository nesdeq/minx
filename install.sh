#!/bin/sh
# Install minx: one venv, a launcher, and this platform's window.
set -eu

APP_ID="local.minx"
APP_NAME="Minx"
PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VENV="$PROJECT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/minx"
SYSTEM=$(uname -s)

# Linux: the GTK window runs inside the venv, so it needs the system python
SYSTEM_PYTHON="${SYSTEM_PYTHON:-/usr/bin/python3}"
ICONS="$PROJECT_DIR/src/minx/gtk/icons/hicolor"
APPS_DIR="$HOME/.local/share/applications"
DESKTOP="$APPS_DIR/$APP_ID.desktop"
ICON_DIR="$HOME/.local/share/icons/hicolor"
COLOR_ICON="$ICON_DIR/scalable/apps/$APP_ID.svg"
SYMBOLIC_ICON="$ICON_DIR/symbolic/apps/$APP_ID-symbolic.svg"

# macOS: the SwiftUI window is its own binary and runs minx from the venv
SWIFT_DIR="$PROJECT_DIR/macos"
APP_DIR="${MINX_APP_DIR:-/Applications}"
BUNDLE="$APP_DIR/$APP_NAME.app"
if [ "$APP_DIR" = "/Applications" ]; then
    OTHER_BUNDLE="$HOME/Applications/$APP_NAME.app"
else
    OTHER_BUNDLE="/Applications/$APP_NAME.app"
fi
# what uv fetches when no python here is new enough for minx
FALLBACK_PYTHON="3.12"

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

new_enough() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null
}

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$LAUNCHER"
    case "$SYSTEM" in
        Linux)
            rm -f "$DESKTOP" "$COLOR_ICON" "$SYMBOLIC_ICON"
            refresh_icons
            echo "removed the launcher, the app entry and the icons; the venv at $VENV stays until you delete it"
            ;;
        Darwin)
            rm -rf "$BUNDLE"
            defaults delete "$APP_ID" 2>/dev/null || true
            echo "removed the launcher and $BUNDLE; the venv at $VENV stays until you delete it"
            if [ -d "$OTHER_BUNDLE" ]; then
                echo "note: a copy of the app is still at $OTHER_BUNDLE"
            fi
            ;;
    esac
    exit 0
fi
[ $# -eq 0 ] || fail "usage: $0 [--uninstall]"

command -v uv >/dev/null 2>&1 || fail "uv not found on PATH"

case "$SYSTEM" in
    Linux)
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
        ;;
    Darwin)
        command -v swift >/dev/null 2>&1 \
            || fail "swift not found: install the Command Line Tools with 'xcode-select --install'"
        # nothing in the window comes from the system here, so any python minx runs on will do
        REQUEST="$FALLBACK_PYTHON"
        for candidate in "${SYSTEM_PYTHON:-}" python3; do
            [ -n "$candidate" ] || continue
            command -v "$candidate" >/dev/null 2>&1 || continue
            if new_enough "$candidate"; then
                REQUEST=$(command -v "$candidate")
                break
            fi
        done
        if ! new_enough "$VENV/bin/python"; then
            echo "building the venv at $VENV on $REQUEST"
            uv venv --clear --python "$REQUEST" "$VENV"
        fi
        ;;
    *)
        fail "minx installs on Linux and macOS; this is $SYSTEM"
        ;;
esac

uv pip install --python "$VENV/bin/python" -e "$PROJECT_DIR"

# Entity-linking model for the mem0 spaCy pipeline; skipped when already present.
if ! "$VENV/bin/python" -c "import en_core_web_sm" >/dev/null 2>&1; then
    "$VENV/bin/python" -m spacy download en_core_web_sm
fi

mkdir -p "$BIN_DIR"
cat > "$LAUNCHER" <<EOF
#!/bin/sh
exec "$VENV/bin/minx" "\$@"
EOF
chmod +x "$LAUNCHER"

case "$SYSTEM" in
    Linux)
        mkdir -p "$APPS_DIR" "$(dirname -- "$COLOR_ICON")" "$(dirname -- "$SYMBOLIC_ICON")"
        cp "$ICONS/scalable/apps/$APP_ID.svg" "$COLOR_ICON"
        cp "$ICONS/symbolic/apps/$APP_ID-symbolic.svg" "$SYMBOLIC_ICON"
        refresh_icons

        # named after the application id, so GNOME ties the window to this entry
        cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=$APP_NAME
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
        ;;
    Darwin)
        echo "building the window"
        swift build --package-path "$SWIFT_DIR" -c release
        BUILT=$(swift build --package-path "$SWIFT_DIR" -c release --show-bin-path)
        if ! CHECKS=$("$BUILT/minx-selftest" "$VENV/bin/python" 2>&1); then
            echo "$CHECKS" >&2
            fail "the window did not pass its own checks"
        fi
        echo "$CHECKS" | tail -n 1

        VERSION=$("$VENV/bin/python" -c "import minx; print(minx.__version__)")
        mkdir -p "$APP_DIR"
        [ -w "$APP_DIR" ] || fail "$APP_DIR is not writable; set MINX_APP_DIR to a folder you own, such as $HOME/Applications"
        # an existing app is replaced whole, never updated in place
        rm -rf "$BUNDLE" || fail "cannot replace $BUNDLE; remove it by hand and run this again"
        mkdir -p "$BUNDLE/Contents/MacOS" "$BUNDLE/Contents/Resources"
        cp "$BUILT/$APP_NAME" "$BUNDLE/Contents/MacOS/$APP_NAME"
        "$BUILT/minx-icon" "$BUNDLE/Contents/Resources/AppIcon.icns"
        # the window's own face, so it reads the same on a Mac that never saw it
        mkdir -p "$BUNDLE/Contents/Resources/Fonts"
        cp "$SWIFT_DIR/Fonts/"*.ttf "$SWIFT_DIR/Fonts/OFL.txt" "$BUNDLE/Contents/Resources/Fonts/"
        cat > "$BUNDLE/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>$APP_NAME</string>
    <key>CFBundleDisplayName</key><string>$APP_NAME</string>
    <key>CFBundleIdentifier</key><string>$APP_ID</string>
    <key>CFBundleExecutable</key><string>$APP_NAME</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>ATSApplicationFontsPath</key><string>Fonts</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>CFBundleVersion</key><string>$VERSION</string>
    <key>LSMinimumSystemVersion</key><string>14.0</string>
    <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
EOF
        # Launch Services caches icons per bundle, so the new one is registered outright
        LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks"
        LSREGISTER="$LSREGISTER/LaunchServices.framework/Support/lsregister"
        [ -x "$LSREGISTER" ] && "$LSREGISTER" -f "$BUNDLE"
        touch "$BUNDLE"

        # a window opened from the Dock inherits no shell, so record the interpreter
        defaults write "$APP_ID" pythonPath "$VENV/bin/python"
        echo "installed: $LAUNCHER and $BUNDLE (minx runs from $VENV)"
        if [ -d "$OTHER_BUNDLE" ]; then
            echo "note: another copy of the app is at $OTHER_BUNDLE; the minx command opens the one in /Applications first"
        fi
        ;;
esac

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "note: add $BIN_DIR to PATH to run 'minx' from a shell" ;;
esac

case "$SYSTEM" in
    Linux)
        if command -v systemctl >/dev/null 2>&1 \
            && ! systemctl --user show-environment 2>/dev/null | grep -q '^OPENAI_API_KEY='; then
            echo "note: OPENAI_API_KEY is not in your desktop session, so the app entry cannot start minx; see 'API key' in README.md"
        fi
        ;;
    Darwin)
        echo "note: the window asks for OPENAI_API_KEY once and keeps it in the Keychain; a shell launch uses the key already in your environment"
        ;;
esac
