#!/bin/zsh

# --- CONFIGURATION ---
RIG_NAME="ASI2600MM_Pro"
TARGET_NAME="M31"

# INTERNAL SSD (Fast access for Masters)
INTERNAL_MASTERS_BASE="$HOME/AstroLibrary/Masters/${RIG_NAME}/2025"

# EXTERNAL 4TB (High capacity for raw data and projects)
EXTERNAL_BASE="/Volumes/Main_4TB/Projects"
SOURCE_DIR="/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"

# Define the specific project folder on the external drive
FINAL_PROJECT_DIR="${EXTERNAL_BASE}/${TARGET_NAME}_${RIG_NAME}"
mkdir -p "$FINAL_PROJECT_DIR"

# --- 1. ORGANIZE LIGHTS & FLATS ON EXTERNAL DRIVE ---
# Groups by Session (Date) and Filter
exiftool -ext fits -recurse \
  -if '$IMAGETYP =~ /Light/i' \
  -d "%Y-%m-%d" \
  "-Directory<${FINAL_PROJECT_DIR}/Lights/SESSION_\$DateTimeOriginal/\${Filter;s/\?|none/OSC/}/\${ExposureTime}s" \
  "$SOURCE_DIR"

exiftool -ext fits -recurse \
  -if '$IMAGETYP =~ /Flat/i' \
  -d "%Y-%m-%d" \
  "-Directory<${FINAL_PROJECT_DIR}/Flats/SESSION_\$DateTimeOriginal/\${Filter;s/\?|none/Manual/}" \
  "$SOURCE_DIR"

# --- 2. LINK INTERNAL MASTERS TO EXTERNAL PROJECT ---
# This tells WBPP to look at your Internal SSD for the heavy lifting
ln -sfn "$INTERNAL_MASTERS_BASE" "${FINAL_PROJECT_DIR}/ANNUAL_MASTERS_INTERNAL"

echo "----------------------------------------------------------"
echo "Project Organized: ${FINAL_PROJECT_DIR}"
echo "Masters Linked from Internal SSD: ${INTERNAL_MASTERS_BASE}"
echo "In WBPP, add the Project folder and use 'SESSION' as a keyword."
echo "----------------------------------------------------------"
