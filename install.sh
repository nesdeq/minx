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

# on Linux, the python the venv is built on: the system one, whose PyGObject the GTK window needs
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
case "$APP_DIR" in
    /*) ;;
    *) APP_DIR="$PWD/$APP_DIR" ;;  # the launcher names the app from any folder
esac
APP_DIR="${APP_DIR%/}"
BUNDLE="$APP_DIR/$APP_NAME.app"
if [ "$APP_DIR" = "/Applications" ]; then
    OTHER_BUNDLE="$HOME/Applications/$APP_NAME.app"
else
    OTHER_BUNDLE="/Applications/$APP_NAME.app"
fi
# the one Python series minx runs on: onnxruntime, under memory's fastembed, publishes no wheel for a later one
PYTHON_SERIES="3.14"

fail() {
    echo "error: $*" >&2
    exit 1
}

# a stale icon cache hides new icons; without a cache GTK reads the folders directly
refresh_icons() {
    [ -f "$ICON_DIR/icon-theme.cache" ] || return 0
    for tool in gtk4-update-icon-cache gtk-update-icon-cache; do
        if command -v "$tool" >/dev/null 2>&1; then
            "$tool" -q -t -f "$ICON_DIR" || true
            return 0
        fi
    done
}

of_series() {
    "$1" -c "import sys; raise SystemExit(0 if '%d.%d' % sys.version_info[:2] == '$PYTHON_SERIES' else 1)" 2>/dev/null
}

# a venv's python names the interpreter under it, since the venv in $VENV is set aside before the new one is built
base_python() {
    "$1" -c 'import os, sys; print(os.path.join(sys.base_prefix, "bin", "python%d.%d" % sys.version_info[:2]) if sys.prefix != sys.base_prefix else sys.executable)'
}

# the old venv waits here until the new one has passed the install's checks, and comes back if the run fails or is interrupted
PREVIOUS="$VENV.previous"

set_aside_venv() {
    if [ -f "$PREVIOUS/pyvenv.cfg" ]; then
        # left by a run killed outright before it committed: the last venv known to work
        rm -rf "$VENV"
        mv "$PREVIOUS" "$VENV"
    fi
    rm -rf "$PREVIOUS"
    [ -d "$VENV" ] || return 0
    mv "$VENV" "$PREVIOUS"
    trap 'status=$?; rm -rf "$VENV"; mv "$PREVIOUS" "$VENV"; echo "install stopped; the previous venv is back at $VENV" >&2; exit "$status"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
}

commit_venv() {
    trap - EXIT INT TERM HUP
    rm -f "$PREVIOUS/pyvenv.cfg"  # the commit itself: without it the next run drops the old venv, however much is still there
    rm -rf "$PREVIOUS"
}

if [ "${1:-}" = "--uninstall" ]; then
    # an app put outside both Applications folders is named in the launcher alone, so that is read before the launcher goes
    if [ "$SYSTEM" = "Darwin" ] && [ -z "${MINX_APP_DIR:-}" ] && [ -f "$LAUNCHER" ]; then
        while IFS= read -r line; do
            case "$line" in
                'export MINX_APP="'*"/$APP_NAME.app/Contents/MacOS/$APP_NAME\"")
                    BUNDLE=${line#'export MINX_APP="'}
                    BUNDLE=${BUNDLE%"/Contents/MacOS/$APP_NAME\""}
                    OTHER_BUNDLE="/Applications/$APP_NAME.app"
                    ;;
            esac
        done < "$LAUNCHER"
    fi
    rm -f "$LAUNCHER"
    case "$SYSTEM" in
        Linux)
            rm -f "$DESKTOP" "$COLOR_ICON" "$SYMBOLIC_ICON"
            refresh_icons
            echo "removed the launcher, the app entry and the icons"
            ;;
        Darwin)
            defaults delete "$APP_ID" 2>/dev/null || true
            if [ -d "$BUNDLE" ]; then
                rm -rf "$BUNDLE"
                echo "removed the launcher, $BUNDLE and its settings"
            else
                echo "removed the launcher and the app's settings; no app was at $BUNDLE"
            fi
            if [ -d "$OTHER_BUNDLE" ]; then
                echo "note: a copy of the app is still at $OTHER_BUNDLE"
            fi
            ;;
    esac
    # what minx made and holds is yours: named here, never deleted by this script
    echo "left in place, for you to delete if you want every trace gone:"
    echo "  $VENV (the venv minx ran from)"
    echo "  $HOME/.minx, or each --memory-dir you used (memory, settings.json, input history, user tools, output)"
    echo "  $HOME/Offline/MINX (the link to the output folders)"
    echo "  ${XDG_CACHE_HOME:-$HOME/.cache}/fastembed (memory's keyword-search data, fetched on the first start)"
    case "$SYSTEM" in
        Linux)
            echo "  ${XDG_CONFIG_HOME:-$HOME/.config}/minx/settings.ini (the window's text zoom)"
            ;;
        Darwin)
            echo "  $HOME/Library/Application Support/minx (the window's instance lock)"
            echo "  the API key in the Keychain: security delete-generic-password -s $APP_ID -a OPENAI_API_KEY"
            ;;
    esac
    if [ -d "$HOME/.mem0" ]; then
        echo "  $HOME/.mem0 (mem0's own folder from before minx kept it in the memory dir)"
    fi
    exit 0
fi
[ $# -eq 0 ] || fail "usage: $0 [--uninstall]"

command -v uv >/dev/null 2>&1 || fail "uv not found on PATH"

case "$SYSTEM" in
    Linux)
        # bare minx opens the window, so the GTK stack is required, not optional
        "$SYSTEM_PYTHON" - <<'EOF' || fail "$SYSTEM_PYTHON needs PyGObject with GTK 4, libadwaita 1.8 or later, GtkSourceView 5 and GLib's GioUnix typelib (Arch: pacman -S python-gobject gtk4 libadwaita gtksourceview5 glib2), or set SYSTEM_PYTHON to an interpreter that has them"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")
gi.require_version("GioUnix", "2.0")
from gi.repository import Adw
if not hasattr(Adw, "ShortcutsDialog"):
    raise SystemExit("libadwaita is older than 1.8")
EOF
        # the system's own python, whatever 3.14 patch the distribution ships: its PyGObject is built for it alone
        of_series "$SYSTEM_PYTHON" || fail "$SYSTEM_PYTHON is not Python $PYTHON_SERIES, the series minx runs on; set SYSTEM_PYTHON to a $PYTHON_SERIES interpreter that has PyGObject"
        # the old venv goes on every run, so each dependency resolves anew; --system-site-packages is how the new one reaches PyGObject
        REQUEST=$(base_python "$SYSTEM_PYTHON")
        set_aside_venv
        echo "building a fresh venv at $VENV on $REQUEST"
        uv venv --clear --system-site-packages --python "$REQUEST" "$VENV"
        ;;
    Darwin)
        command -v swift >/dev/null 2>&1 \
            || fail "swift not found: install the Command Line Tools with 'xcode-select --install'"
        # nothing in the window comes from the system here, so the venv runs on uv's own newest $PYTHON_SERIES patch
        uv python install --upgrade "$PYTHON_SERIES"
        # the old venv goes on every run, so each dependency resolves anew
        set_aside_venv
        echo "building a fresh venv at $VENV on Python $PYTHON_SERIES"
        uv venv --clear --managed-python --python "$PYTHON_SERIES" "$VENV"
        ;;
    *)
        fail "minx installs on Linux and macOS; this is $SYSTEM"
        ;;
esac

uv pip install --python "$VENV/bin/python" -e "$PROJECT_DIR"

# Entity-linking model for the mem0 spaCy pipeline; skipped when already present.
if ! "$VENV/bin/python" -c "import en_core_web_sm" >/dev/null 2>&1; then
    # spaCy names the model release that matches it; uv installs it, as everything else here
    MODEL_URL=$("$VENV/bin/python" -m spacy info en_core_web_sm --url)
    uv pip install --python "$VENV/bin/python" "$MODEL_URL"
fi

# Linux builds no window, so the venv is whole here; macOS commits once the window has passed its checks
[ "$SYSTEM" = "Darwin" ] || commit_venv

# minx looks for the app in both Applications folders by itself; one anywhere else is named in the launcher
APP_BINARY=""
if [ "$SYSTEM" = "Darwin" ] && [ "$APP_DIR" != "/Applications" ] && [ "$APP_DIR" != "$HOME/Applications" ]; then
    APP_BINARY="$BUNDLE/Contents/MacOS/$APP_NAME"
fi
mkdir -p "$BIN_DIR"
{
    echo "#!/bin/sh"
    if [ -n "$APP_BINARY" ]; then
        echo "export MINX_APP=\"$APP_BINARY\""
    fi
    echo "exec \"$VENV/bin/minx\" \"\$@\""
} > "$LAUNCHER"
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
            desktop-file-validate "$DESKTOP" || true
        fi
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database "$APPS_DIR" || true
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
        mkdir -p "$APP_DIR" 2>/dev/null \
            || fail "cannot create $APP_DIR; set MINX_APP_DIR to a folder you own, such as $HOME/Applications"
        [ -w "$APP_DIR" ] || fail "$APP_DIR is not writable; set MINX_APP_DIR to a folder you own, such as $HOME/Applications"
        # the new app is assembled beside the old one and swapped in whole, so a failure midway leaves the old app working
        STAGED="$APP_DIR/.$APP_NAME.app.new"
        rm -rf "$STAGED"
        mkdir -p "$STAGED/Contents/MacOS" "$STAGED/Contents/Resources"
        cp "$BUILT/$APP_NAME" "$STAGED/Contents/MacOS/$APP_NAME"
        "$BUILT/minx-icon" "$STAGED/Contents/Resources/AppIcon.icns"
        # the window's own face, so it reads the same on a Mac that never saw it
        mkdir -p "$STAGED/Contents/Resources/Fonts"
        cp "$SWIFT_DIR/Fonts/"*.ttf "$SWIFT_DIR/Fonts/OFL.txt" "$STAGED/Contents/Resources/Fonts/"
        cat > "$STAGED/Contents/Info.plist" <<EOF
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
        commit_venv  # the new app is about to go in, and it needs the new venv
        rm -rf "$BUNDLE" || fail "cannot replace $BUNDLE; remove it by hand and run this again"
        mv "$STAGED" "$BUNDLE"
        # Launch Services caches icons per bundle, so the new one is registered outright
        LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks"
        LSREGISTER="$LSREGISTER/LaunchServices.framework/Support/lsregister"
        if [ -x "$LSREGISTER" ]; then
            "$LSREGISTER" -f "$BUNDLE" || true
        fi
        touch "$BUNDLE"

        # a window opened from the Dock inherits no shell, so record the interpreter
        defaults write "$APP_ID" pythonPath "$VENV/bin/python"
        echo "installed: $LAUNCHER and $BUNDLE (minx runs from $VENV)"
        if [ -d "$OTHER_BUNDLE" ]; then
            if [ -n "$APP_BINARY" ]; then
                echo "note: another copy of the app is at $OTHER_BUNDLE; the minx command opens $BUNDLE, as its launcher names it"
            else
                echo "note: another copy of the app is at $OTHER_BUNDLE; the minx command opens the one in /Applications first"
            fi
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
