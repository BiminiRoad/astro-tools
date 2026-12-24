#!/usr/bin/env python3
"""
Quick test to verify JPEG cleanup functionality.
This script just scans for JPEGs without processing FITS files.
"""

import os
import sys

source_dir = "/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"

jpeg_files = []
for root, dirs, files in os.walk(source_dir):
    for file in files:
        if file.endswith('.jpg') or file.endswith('.jpeg') or file.endswith('.JPG') or file.endswith('.JPEG'):
            jpeg_files.append(os.path.join(root, file))

print(f"Found {len(jpeg_files)} JPEG files in {source_dir}")

if jpeg_files:
    print("\nSample JPEG files:")
    for jpeg in jpeg_files[:10]:
        print(f"  {os.path.basename(jpeg)}")
    
    if len(jpeg_files) > 10:
        print(f"  ... and {len(jpeg_files) - 10} more")
    
    print(f"\nTo delete these JPEGs, run:")
    print(f"  python3 organize_astro_sessions.py --dry-run")
    print(f"\nOr to keep them:")
    print(f"  python3 organize_astro_sessions.py --keep-jpegs --dry-run")
