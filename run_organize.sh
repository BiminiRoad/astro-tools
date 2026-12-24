#!/bin/zsh
#
# run_organize.sh
#
# Wrapper script to run organize_astro_sessions.py with the correct virtual environment
#

VENV_PATH="/Users/anthonyschmitt/venv/astro-tools/bin/activate"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Check if venv exists
if [ ! -f "$VENV_PATH" ]; then
    echo "❌ Virtual environment not found: $VENV_PATH"
    echo ""
    echo "Please create a virtual environment with astropy:"
    echo "  python3 -m venv /Users/anthonyschmitt/venv/astro-tools"
    echo "  source /Users/anthonyschmitt/venv/astro-tools/bin/activate"
    echo "  pip install astropy tqdm"
    exit 1
fi

# Activate venv and run script
source "$VENV_PATH"
python3 "$SCRIPT_DIR/organize_astro_sessions.py" "$@"
