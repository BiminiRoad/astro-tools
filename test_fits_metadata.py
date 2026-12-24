#!/usr/bin/env python3
"""
Test script to examine FITS metadata structure from sample files.
This helps understand what fields are available for session grouping.
"""

import os
import sys
from pathlib import Path
from datetime import datetime
import re

try:
    from astropy.io import fits
    print("✓ astropy is available")
except ImportError:
    print("✗ astropy not found. Install with: pip install astropy")
    sys.exit(1)

# Sample file from Raw_Inbox
SAMPLE_DIR = "/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"

def extract_timestamp_from_filename(filename):
    """
    Extract timestamp from filename pattern:
    Light_C 49_1deg_300.0s_Bin1_2600MM_H_20260207-225223_0001.fit
    Returns datetime object or None
    """
    pattern = r'_(\d{8})-(\d{6})_'
    match = re.search(pattern, filename)
    if match:
        date_str = match.group(1)  # YYYYMMDD
        time_str = match.group(2)  # HHMMSS
        dt_str = f"{date_str}{time_str}"
        return datetime.strptime(dt_str, "%Y%m%d%H%M%S")
    return None

def examine_fits_file(filepath):
    """Examine a single FITS file and print relevant metadata."""
    print(f"\n{'='*70}")
    print(f"File: {Path(filepath).name}")
    print(f"{'='*70}")
    
    # Extract timestamp from filename
    filename_dt = extract_timestamp_from_filename(filepath)
    if filename_dt:
        print(f"Filename timestamp: {filename_dt.strftime('%Y-%m-%d %H:%M:%S')}")
    else:
        print("Could not extract timestamp from filename")
    
    # Open FITS file with memory mapping
    try:
        with fits.open(filepath, memmap=True) as hdul:
            header = hdul[0].header
            
            print("\n--- Key Metadata Fields ---")
            
            # Fields used by exiftool in the bash script
            fields_of_interest = [
                'IMAGETYP',  # Light, Flat, Dark, Bias
                'FILTER',    # H, L, O, S, etc.
                'EXPTIME',   # Exposure time in seconds
                'EXPOSURE',  # Alternative exposure field
                'DATE-OBS',  # Observation date/time
                'DATE',      # Alternative date field
                'DATETIME',  # Alternative datetime field
                'CREATOR',   # Software that created the file
                'INSTRUME',  # Instrument/camera name
                'XBINNING',  # Binning
                'YBINNING',
            ]
            
            for field in fields_of_interest:
                if field in header:
                    value = header[field]
                    print(f"  {field:12s} = {value}")
            
            # Check for any date/time related fields
            print("\n--- All Date/Time Related Fields ---")
            datetime_fields = [k for k in header.keys() if any(
                x in k.upper() for x in ['DATE', 'TIME', 'DATETIME', 'OBS']
            )]
            for field in datetime_fields:
                print(f"  {field:12s} = {header[field]}")
            
            # Show all header keys for reference
            print(f"\n--- All Header Keys ({len(header)} total) ---")
            print(f"  {', '.join(sorted(header.keys()))}")
            
    except Exception as e:
        print(f"Error reading FITS file: {e}")

def main():
    """Examine sample FITS files from Raw_Inbox."""
    
    if not os.path.exists(SAMPLE_DIR):
        print(f"Error: Sample directory not found: {SAMPLE_DIR}")
        sys.exit(1)
    
    # Find a few sample files (Light and Flat)
    sample_files = []
    for root, dirs, files in os.walk(SAMPLE_DIR):
        for file in files:
            if file.endswith('.fit') or file.endswith('.fits'):
                filepath = os.path.join(root, file)
                # Get one Light and one Flat
                if 'Light' in file and not any('Light' in f for f in sample_files):
                    sample_files.append(filepath)
                elif 'Flat' in file and not any('Flat' in f for f in sample_files):
                    sample_files.append(filepath)
                
                if len(sample_files) >= 2:
                    break
        if len(sample_files) >= 2:
            break
    
    if not sample_files:
        print(f"No FITS files found in {SAMPLE_DIR}")
        sys.exit(1)
    
    print(f"Found {len(sample_files)} sample file(s) to examine")
    
    for filepath in sample_files:
        examine_fits_file(filepath)
    
    print(f"\n{'='*70}")
    print("Metadata analysis complete!")
    print(f"{'='*70}")

if __name__ == "__main__":
    main()
