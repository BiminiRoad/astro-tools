# Astrophotography Session Organizer

A Python script to organize astrophotography FITS files into sessions with custom time boundaries, replacing the bash-based [`import_astro.sh`](import_astro.sh) with more flexible session grouping logic.

## Features

✅ **Custom Session Boundaries**: Group frames using 12:00 PM (noon) to 11:59 AM boundary instead of midnight-to-midnight
✅ **Intelligent Flat Matching**: Match flat frames to nearest imaging session by time difference
✅ **JPEG Cleanup**: Automatically deletes JPEG thumbnail files during import
✅ **Filename Fallback**: Works without FITS headers by parsing timestamps from filenames
✅ **Dry-Run Mode**: Preview operations before executing
✅ **Progress Reporting**: Visual feedback with tqdm progress bars (optional)
✅ **Memory Efficient**: Uses memory-mapped FITS reading when astropy is available
✅ **PixInsight Compatible**: Maintains directory structure for WBPP workflow

## Problem Solved

### Before (import_astro.sh)
- Used simple date-based grouping (midnight to midnight)
- Imaging sessions spanning midnight were split into separate sessions
- Flats were grouped by date, not matched to actual imaging sessions

### After (organize_astro_sessions.py)
- Custom time boundary: 12:00 PM to 11:59 AM next day
- Sessions spanning midnight stay together (e.g., 10 PM Feb 7 to 3 AM Feb 8 = SESSION_2026-02-07)
- Flats matched to nearest session by calculating time difference to session midpoint
- Orphaned flats (no corresponding light session) go to `Flats/UNMATCHED/`

## Installation

### Required Dependencies
```bash
# Basic functionality (filename parsing only)
python3 organize_astro_sessions.py --help

# Full functionality with FITS header reading
pip install astropy

# Optional: Progress bars
pip install tqdm
```

### Quick Start
```bash
# Make script executable
chmod +x organize_astro_sessions.py

# Test with dry-run
./organize_astro_sessions.py --dry-run

# Execute organization
./organize_astro_sessions.py
```

## Usage

### Basic Usage (Interactive)
```bash
python3 organize_astro_sessions.py
```

Uses default configuration:
- Rig: `ASI2600MM_Pro`
- Target: `M31`
- Source: `/Volumes/Main_4TB/AstroLibrary/Raw_Inbox`
- Output: `/Volumes/Main_4TB/Projects`
- Session Boundary: 12:00 PM (noon)

### Dry-Run (Preview Operations)
```bash
python3 organize_astro_sessions.py --dry-run
```

Shows what would be done without actually moving files. **Always run dry-run first!**

### Custom Configuration
```bash
python3 organize_astro_sessions.py \
  --rig "ASI2600MM_Pro" \
  --target "NGC7000" \
  --source "/Volumes/Main_4TB/AstroLibrary/Raw_Inbox" \
  --output "/Volumes/Main_4TB/Projects" \
  --boundary-hour 12
```

### Custom Session Boundary
```bash
# Use 1:00 PM as boundary instead of noon
python3 organize_astro_sessions.py --boundary-hour 13
```

### Keep JPEG Files
```bash
# By default, JPEG files are deleted. To keep them:
python3 organize_astro_sessions.py --keep-jpegs
```

### Skip Symlink Creation
```bash
python3 organize_astro_sessions.py --no-symlink
```

## Command-Line Options

| Option | Description | Default |
|--------|-------------|---------|
| `--rig` | Rig/camera name | `ASI2600MM_Pro` |
| `--target` | Target object name | `M31` |
| `--source` | Source directory with raw FITS files | `/Volumes/Main_4TB/AstroLibrary/Raw_Inbox` |
| `--output` | Output base directory | `/Volumes/Main_4TB/Projects` |
| `--boundary-hour` | Session boundary hour (0-23) | `12` (noon) |
| `--dry-run` | Preview operations without executing | `False` |
| `--keep-jpegs` | Keep JPEG files (default: delete them) | `False` |
| `--no-symlink` | Skip creating symlink to internal masters | `False` |

## Output Structure

```
/Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro/
├── Lights/
│   ├── SESSION_2026-02-07/
│   │   ├── H/
│   │   │   └── 300.0s/
│   │   │       ├── Light_..._20260207-225223_0001.fit
│   │   │       └── Light_..._20260208-023045_0002.fit  # Before noon, same session!
│   │   ├── L/
│   │   │   └── 300.0s/
│   │   └── O/
│   │       └── 300.0s/
│   ├── SESSION_2026-02-08/
│   │   └── H/
│   │       └── 300.0s/
│   │           └── Light_..._20260208-220000_0001.fit  # After noon, new session
│   └── SESSION_2026-02-13/
│       └── S/
│           └── 300.0s/
├── Flats/
│   ├── SESSION_2026-02-07/
│   │   ├── H/
│   │   │   ├── Flat_..._20260207-210000_0001.fit  # Matched to Feb 7 session
│   │   │   └── Flat_..._20260208-050000_0002.fit  # Also matched to Feb 7 session
│   │   └── L/
│   ├── SESSION_2026-02-08/
│   │   └── H/
│   └── UNMATCHED/  # Orphaned flats with no corresponding light session
│       └── S/
└── ANNUAL_MASTERS_INTERNAL -> /Users/anthonyschmitt/AstroLibrary/Masters/ASI2600MM_Pro/2025
```

## Session Grouping Logic

### Time Boundary Algorithm

```python
if observation_time.hour < 12:
    session_date = observation_time.date() - timedelta(days=1)
else:
    session_date = observation_time.date()
```

### Examples

| Timestamp | Session Assigned | Reason |
|-----------|------------------|--------|
| 2026-02-07 22:00:00 | SESSION_2026-02-07 | After noon → current day |
| 2026-02-08 02:00:00 | SESSION_2026-02-07 | Before noon → previous day |
| 2026-02-08 11:59:00 | SESSION_2026-02-07 | Before noon → previous day |
| 2026-02-08 12:00:00 | SESSION_2026-02-08 | At noon → current day |
| 2026-02-08 13:00:00 | SESSION_2026-02-08 | After noon → current day |

## Flat Matching Logic

### Algorithm

1. Calculate midpoint time for each light session:
   ```python
   midpoint = session_start + (session_end - session_start) / 2
   ```

2. For each flat frame:
   - Calculate time difference to each session's midpoint
   - Assign to session with minimum time difference

3. Flats with no corresponding light session → `Flats/UNMATCHED/`

### Example

**Session Timeline:**
- SESSION_2026-02-07: 8:00 PM to 3:00 AM (midpoint: 11:30 PM)
- SESSION_2026-02-08: 9:00 PM to 2:00 AM (midpoint: 11:30 PM)

**Flat Matching:**
- Flat at 7:00 PM Feb 7 → SESSION_2026-02-07 (1.5 hours before midpoint)
- Flat at 4:00 AM Feb 8 → SESSION_2026-02-07 (4.5 hours after midpoint)
- Flat at 8:00 PM Feb 8 → SESSION_2026-02-08 (1 hour before midpoint)

## Metadata Extraction

The script extracts metadata in this order:

1. **FITS Headers** (if astropy available):
   - `IMAGETYP` → Frame type (Light, Flat, Dark, Bias)
   - `DATE-OBS`, `DATE`, `DATETIME` → Observation timestamp
   - `FILTER` → Filter name (H, L, O, S, etc.)
   - `EXPTIME`, `EXPOSURE` → Exposure time in seconds

2. **Filename Parsing** (fallback):
   - Timestamp: `_YYYYMMDD-HHMMSS_` pattern
   - Frame type: Filename prefix (`Light_`, `Flat_`, etc.)
   - Filter: `_H_`, `_L_`, `_O_`, `_S_` before timestamp
   - Exposure: `_300.0s_` or `_1.0s_` pattern

## Example Output

### Dry-Run Output
```
======================================================================
ASTROPHOTOGRAPHY SESSION ORGANIZER
======================================================================
Rig:              ASI2600MM_Pro
Target:           M31
Source:           /Volumes/Main_4TB/AstroLibrary/Raw_Inbox
Project Dir:      /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro
Session Boundary: 12:00 (noon to 11:59 AM next day)
Mode:             DRY RUN
======================================================================

Scanning 381 FITS files...

Found 199 Light frames, 182 Flat frames

Session Analysis:
  SESSION_2026-02-07: 16 lights (H:9, L:3, O:4)
    Time range: 2026-02-07 20:58:23 to 2026-02-07 23:57:55
  SESSION_2026-02-08: 37 lights (H:10, L:2, O:19, S:6)
    Time range: 2026-02-08 19:35:55 to 2026-02-08 23:55:20
  SESSION_2026-02-13: 49 lights (H:5, O:20, S:24)
    Time range: 2026-02-13 19:39:16 to 2026-02-13 23:57:30

Flat Matching:
  SESSION_2026-02-08: 60 flats (H:20, O:20, S:20)
  SESSION_2026-03-08: 23 flats (H:18, L:1, Unknown:4)
  SESSION_2026-03-09: 99 flats (H:20, L:2, O:55, S:20, Unknown:2)

[DRY RUN] Would perform the following operations:
  Create directory: /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro/Lights/SESSION_2026-02-07/H/300.0s
  Move 381 files:
    light: Light_..._20260207-225223_0001.fit -> Lights/SESSION_2026-02-07/H/300.0s/...
    ...

======================================================================
SUMMARY
======================================================================
Files would be moved:     381
Sessions created:   6
Orphaned flats:     0
======================================================================

Run without --dry-run to execute these operations.
```

### Actual Run Output
```
Scanning 381 FITS files...
Organizing 381 files...

✓ Successfully organized 381 files into 6 sessions
✓ Created symlink to internal masters
✓ Project ready for PixInsight WBPP

Project location: /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro
```

## PixInsight WBPP Integration

After running the script:

1. Open PixInsight
2. Launch WBPP (Weighted Batch PreProcessing)
3. Add the project folder: `/Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro`
4. Use `SESSION` as a keyword in WBPP
5. WBPP will automatically detect:
   - Light frames organized by session, filter, and exposure
   - Flat frames matched to each session
   - Master calibration frames via symlink

## Troubleshooting

### "astropy not available" Warning
```bash
pip install astropy
```
Without astropy, the script uses filename parsing only (still works fine).

### "tqdm not available" Warning
```bash
pip install tqdm
```
Without tqdm, progress bars are disabled (script still works).

### No Files Found
Check that:
- Source directory path is correct
- FITS files have `.fit` or `.fits` extension
- You have read permissions on the source directory

### Orphaned Flats
If many flats go to `UNMATCHED`:
- Check that light frames exist for those dates
- Verify flat timestamps are reasonably close to imaging sessions
- Consider adjusting session boundary hour if needed

### Permission Errors
Ensure you have write permissions to the output directory:
```bash
ls -ld /Volumes/Main_4TB/Projects
```

## Comparison with import_astro.sh

| Feature | import_astro.sh | organize_astro_sessions.py |
|---------|-----------------|----------------------------|
| Session Boundary | Midnight to midnight | Configurable (default: noon to 11:59 AM) |
| Flat Matching | Date-based grouping | Time-based matching to nearest session |
| Orphaned Flats | Mixed with regular flats | Separate `UNMATCHED` directory |
| Dry-Run Mode | ❌ No | ✅ Yes |
| Progress Reporting | ❌ No | ✅ Yes (with tqdm) |
| Metadata Source | exiftool only | FITS headers + filename fallback |
| Memory Efficiency | N/A | Memory-mapped FITS reading |
| Error Handling | Basic | Comprehensive with warnings |

## Migration from Bash Script

The Python script is designed as a drop-in replacement:

1. **Same Configuration Variables**: Rig name, target name, paths
2. **Same Output Structure**: Directory layout matches exactly
3. **Same Symlink**: Creates `ANNUAL_MASTERS_INTERNAL` link
4. **Backward Compatible**: Can run alongside bash script for testing

### Migration Steps

1. Test with dry-run:
   ```bash
   python3 organize_astro_sessions.py --dry-run
   ```

2. Compare output structure with bash script results

3. When satisfied, replace bash script usage:
   ```bash
   # Old way
   ./import_astro.sh
   
   # New way
   python3 organize_astro_sessions.py
   ```

## Technical Details

### File Naming Patterns Supported

**Light Frames:**
```
Light_C 49_1deg_300.0s_Bin1_2600MM_H_20260207-225223_0001.fit
Light_C 49_300.0s_Bin1_2600MM_S_20260309-230308_1deg_0012.fit
```

**Flat Frames:**
```
Flat_1.0s_Bin1_2600MM_H_20260309-075802_1deg_0001.fit
Flat_1.0s_Bin1_2600MM_20260309-075816_1deg_0004.fit  (no filter)
```

### Timestamp Extraction Regex
```python
pattern = r'_(\d{8})-(\d{6})_'
# Matches: _YYYYMMDD-HHMMSS_
```

### Memory Usage
- Uses `memmap=True` for FITS reading (per `.clinerules`)
- Processes files one at a time
- Suitable for large datasets (1000+ files)

## Development

### Project Structure
```
astro-tools/
├── organize_astro_sessions.py      # Main script
├── import_astro.sh                 # Original bash script (deprecated)
├── README_organize_sessions.md     # This file
├── plans/
│   ├── session_grouping_design.md  # Detailed design document
│   └── implementation_summary.md   # Implementation spec
└── .clinerules                     # Project rules
```

### Design Documents
- [`plans/session_grouping_design.md`](plans/session_grouping_design.md) - Comprehensive design with algorithms and diagrams
- [`plans/implementation_summary.md`](plans/implementation_summary.md) - Implementation-ready specification

## License

Part of the astro-tools project. See project root for license information.

## Author

Created to replace [`import_astro.sh`](import_astro.sh) with more flexible session grouping logic for astrophotography workflows.

## Support

For issues or questions:
1. Check the troubleshooting section above
2. Review the design documents in `plans/`
3. Run with `--dry-run` to preview operations
4. Check FITS file naming patterns match expected format
