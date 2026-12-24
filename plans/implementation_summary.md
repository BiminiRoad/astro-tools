# Implementation Summary - Session-Based FITS Organizer

## Ready for Implementation

The design phase is complete. This document summarizes what needs to be built.

## Script Name
`organize_astro_sessions.py`

## Core Requirements

### 1. Session Grouping Logic
- **Boundary**: 12:00 PM (noon) to 11:59 AM next day
- **Algorithm**: If timestamp hour < 12, assign to previous day's session
- **Output**: `Lights/SESSION_YYYY-MM-DD/{Filter}/{Exposure}s/`

### 2. Flat Matching Logic
- **Strategy**: Match to nearest session by time difference to session midpoint
- **Orphaned Flats**: Create `Flats/UNMATCHED/{Filter}/` directory
- **Output**: `Flats/SESSION_YYYY-MM-DD/{Filter}/`

### 3. Metadata Extraction
- **Primary Source**: FITS headers using `astropy.io.fits` with `memmap=True`
- **Fallback**: Parse filename timestamp pattern `_(\d{8})-(\d{6})_`
- **Required Fields**: IMAGETYP, timestamp, filter, exposure time

### 4. File Operations
- **Action**: Move files (not copy) using `shutil.move()`
- **Safety**: Dry-run mode with `--dry-run` flag
- **Progress**: Use `tqdm` progress bars

## Configuration Variables

Map from [`import_astro.sh`](../import_astro.sh):

```python
# Default configuration
RIG_NAME = "ASI2600MM_Pro"
TARGET_NAME = "M31"
SOURCE_DIR = "/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"
EXTERNAL_BASE = "/Volumes/Main_4TB/Projects"
INTERNAL_MASTERS_BASE = f"{os.path.expanduser('~')}/AstroLibrary/Masters/{RIG_NAME}/2025"
SESSION_BOUNDARY_HOUR = 12  # Noon
```

## Script Structure

```python
#!/usr/bin/env python3
"""
organize_astro_sessions.py

Organize astrophotography FITS files into sessions with custom time boundaries.
"""

# 1. Imports and Configuration
# 2. Helper Functions
#    - extract_timestamp_from_filename()
#    - extract_fits_metadata()
#    - assign_session_date()
# 3. Main Processing Functions
#    - scan_fits_files()
#    - group_lights_by_session()
#    - match_flats_to_sessions()
#    - organize_files()
# 4. CLI Interface (argparse)
# 5. Main execution
```

## Key Functions to Implement

### `extract_fits_metadata(filepath)`
```python
def extract_fits_metadata(filepath):
    """
    Extract metadata from FITS file.
    Returns: dict with keys: imagetyp, timestamp, filter, exposure
    """
    # Try FITS headers first
    # Fallback to filename parsing
    # Return None if both fail
```

### `assign_session_date(timestamp)`
```python
def assign_session_date(timestamp):
    """
    Assign session date based on 12:00 PM boundary.
    Returns: date object
    """
    if timestamp.hour < 12:
        return timestamp.date() - timedelta(days=1)
    else:
        return timestamp.date()
```

### `match_flats_to_sessions(flats, sessions)`
```python
def match_flats_to_sessions(flats, sessions):
    """
    Match each flat to nearest session by time difference to midpoint.
    Returns: dict mapping flat_path -> session_id
    """
    # Calculate session midpoints
    # For each flat, find minimum time difference
    # Return assignments (including UNMATCHED for orphans)
```

### `organize_files(file_operations, dry_run=False)`
```python
def organize_files(file_operations, dry_run=False):
    """
    Execute file moves with progress bar.
    """
    # Create target directories
    # Move files with tqdm progress bar
    # Handle errors gracefully
```

## Command-Line Interface

```bash
# Basic usage (interactive prompts for config)
python organize_astro_sessions.py

# With all options specified
python organize_astro_sessions.py \
  --rig "ASI2600MM_Pro" \
  --target "M31" \
  --source "/Volumes/Main_4TB/AstroLibrary/Raw_Inbox" \
  --output "/Volumes/Main_4TB/Projects" \
  --boundary-hour 12 \
  --dry-run

# Dry-run to preview operations
python organize_astro_sessions.py --dry-run
```

## Expected Output

### Console Output (Dry-Run)
```
Scanning FITS files in /Volumes/Main_4TB/AstroLibrary/Raw_Inbox...
Found 150 Light frames, 40 Flat frames

Session Analysis:
  SESSION_2026-02-07: 45 lights (H:20, L:15, O:10)
  SESSION_2026-02-08: 50 lights (H:25, L:15, O:10)
  SESSION_2026-02-13: 55 lights (S:30, H:25)

Flat Matching:
  SESSION_2026-02-07: 15 flats (H:8, L:7)
  SESSION_2026-02-08: 20 flats (H:10, L:10)
  UNMATCHED: 5 flats (S:5)

[DRY RUN] Would perform the following operations:
  Create directory: /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro/Lights/SESSION_2026-02-07/H/300s
  Move: Light_..._20260207-225223_0001.fit -> Lights/SESSION_2026-02-07/H/300s/
  Move: Light_..._20260208-023045_0002.fit -> Lights/SESSION_2026-02-07/H/300s/
  ...
  Create symlink: ANNUAL_MASTERS_INTERNAL -> /Users/anthonyschmitt/AstroLibrary/Masters/ASI2600MM_Pro/2025

Summary:
  Total files to organize: 190
  Sessions created: 3
  Orphaned flats: 5

Run without --dry-run to execute these operations.
```

### Console Output (Actual Run)
```
Scanning FITS files: 100%|████████████████| 190/190 [00:05<00:00, 38.2 files/s]
Organizing files: 100%|██████████████████| 190/190 [00:12<00:00, 15.8 files/s]

✓ Successfully organized 190 files into 3 sessions
✓ Created symlink to internal masters
✓ Project ready for PixInsight WBPP

Project location: /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro
```

## Testing Checklist

Before marking complete, verify:

- [ ] Session boundary logic works correctly (frames before noon → previous day)
- [ ] Midnight-spanning sessions group correctly
- [ ] Flats match to nearest session by midpoint time difference
- [ ] Orphaned flats go to `UNMATCHED` directory
- [ ] Directory structure matches existing bash script output
- [ ] Dry-run mode shows operations without executing
- [ ] Progress bars display during processing
- [ ] Symlink to internal masters is created
- [ ] Error handling for missing/corrupt FITS files
- [ ] Works with sample data in `/Volumes/Main_4TB/AstroLibrary/Raw_Inbox`

## Dependencies to Install

```bash
pip install astropy tqdm
```

## Files to Create

1. **`organize_astro_sessions.py`** - Main script (primary deliverable)
2. **`test_fits_metadata.py`** - Test script to verify FITS header extraction
3. **`README_organize_sessions.md`** - Usage documentation

## Next Action

Switch to **Code mode** to implement the script based on this design.

---

**Status**: Ready for implementation  
**Design Document**: [`session_grouping_design.md`](session_grouping_design.md)  
**Last Updated**: 2026-03-17
