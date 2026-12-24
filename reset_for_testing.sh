#!/bin/zsh
#
# reset_for_testing.sh
#
# Helper script to reset FITS files back to Raw_Inbox for testing
# This allows you to test organize_astro_sessions.py multiple times
#

PROJECT_DIR="/Volumes/Main_4TB/AstroProjects/C_49"
RAW_INBOX="/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"

echo "=========================================="
echo "RESET FITS FILES FOR TESTING"
echo "=========================================="
echo ""

# Check if project directory exists
if [ ! -d "$PROJECT_DIR" ]; then
    echo "❌ Project directory not found: $PROJECT_DIR"
    echo "Nothing to reset."
    exit 0
fi

# Count FITS files in project directory (excluding symlinks)
FITS_COUNT=$(find "$PROJECT_DIR" -type f \( -name "*.fit" -o -name "*.fits" \) | wc -l | tr -d ' ')

if [ "$FITS_COUNT" -eq 0 ]; then
    echo "❌ No FITS files found in project directory"
    echo "Nothing to reset."
    exit 0
fi

echo "Found $FITS_COUNT FITS files in project directory"
echo ""
echo "This will:"
echo "  1. Copy all FITS files from $PROJECT_DIR"
echo "  2. Back to $RAW_INBOX"
echo "  3. Remove the project directory"
echo ""
echo -n "Continue? (y/N) "
read REPLY
echo ""

if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo "Cancelled."
    exit 0
fi

echo ""
echo "Copying FITS files back to Raw_Inbox..."

# Copy FITS files back (excluding symlinks)
COPIED=0
find "$PROJECT_DIR" -type f \( -name "*.fit" -o -name "*.fits" \) | while read -r file; do
    cp "$file" "$RAW_INBOX/"
    COPIED=$((COPIED + 1))
    if [ $((COPIED % 50)) -eq 0 ]; then
        echo "  Copied $COPIED files..."
    fi
done

echo "✓ Copied $FITS_COUNT FITS files back to Raw_Inbox"
echo ""

# Remove project directory
echo "Removing project directory..."
rm -rf "$PROJECT_DIR"
echo "✓ Removed $PROJECT_DIR"

echo ""
echo "=========================================="
echo "RESET COMPLETE"
echo "=========================================="
echo ""
echo "You can now run organize_astro_sessions.py again:"
echo "  python3 organize_astro_sessions.py --dry-run"
echo "  python3 organize_astro_sessions.py --copy  # Use --copy to test multiple times"
echo ""
