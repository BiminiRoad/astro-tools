#!/usr/bin/env python3
"""Test which FITS files can be opened successfully."""

import os
import sys
from pathlib import Path

try:
    from astropy.io import fits
    print("✓ Astropy imported successfully")
except ImportError:
    print("✗ Astropy not available")
    sys.exit(1)

source_dir = "/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"

# Get all FITS files
fits_files = sorted([f for f in os.listdir(source_dir) if f.endswith('.fit')])
print(f"\nFound {len(fits_files)} FITS files\n")

success_count = 0
fail_count = 0
failed_files = []

for filename in fits_files:
    filepath = os.path.join(source_dir, filename)
    try:
        with fits.open(filepath, memmap=True) as hdul:
            header = hdul[0].header
            # Try to read a key field
            obj = header.get('OBJECT', 'N/A')
        success_count += 1
        print(f"✓ {filename}")
    except Exception as e:
        fail_count += 1
        failed_files.append((filename, str(e)))
        print(f"✗ {filename}: {e}")

print(f"\n{'='*80}")
print(f"Summary: {success_count} succeeded, {fail_count} failed")
print(f"{'='*80}\n")

if failed_files:
    print("Failed files:")
    for filename, error in failed_files:
        print(f"  - {filename}")
        print(f"    Error: {error}")
