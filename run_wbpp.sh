#!/bin/zsh

# Path to PixInsight executable
PI_PATH="/Applications/PixInsight/PixInsight.app/Contents/MacOS/PixInsight"

# Path to the WBPP script within PixInsight
WBPP_SCRIPT="/Applications/PixInsight/src/scripts/WeightedBatchPreprocessing/WeightedBatchPreprocessing.js"

# Define your project directories
OUTPUT_DIR="/Astro_Data_1TB/Astrophotography/Output"
DATA_DIR="/Main_4TB/Astrophotography/RawData"

# Execute PixInsight in automation mode
# -n: Start a new instance
# --automation-mode: Prevents certain GUI interruptions
# -r: Runs the specified script with arguments
$PI_PATH -n --automation-mode \
-r="$WBPP_SCRIPT,automationMode=true,outputDirectory=$OUTPUT_DIR,dir=$DATA_DIR" \
--force-exit
