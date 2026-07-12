#!/bin/sh
# Install minx: uv venv in the project dir, editable install, launcher in ~/.local/bin.
set -eu

PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VENV="$PROJECT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
LAUNCHER="$BIN_DIR/minx"

command -v uv >/dev/null 2>&1 || { echo "error: uv not found on PATH" >&2; exit 1; }

if [ ! -x "$VENV/bin/python" ]; then
    echo "creating venv at $VENV"
    uv venv "$VENV"
fi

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

echo "installed: $LAUNCHER -> $VENV/bin/minx"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "note: add $BIN_DIR to PATH to run 'minx'" ;;
esac
