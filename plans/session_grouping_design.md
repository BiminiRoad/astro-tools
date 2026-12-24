# Session-Based FITS File Organization - Design Document

## Overview
Design for a Python script to organize astrophotography FITS files into sessions based on custom time boundaries (12:00 PM to 11:59 AM), replacing the current [`import_astro.sh`](../import_astro.sh) bash script.

## Problem Statement

### Current Behavior
The existing bash script uses exiftool with simple date-based grouping:
```bash
exiftool -d "%Y-%m-%d" \
  "-Directory<${FINAL_PROJECT_DIR}/Lights/SESSION_\$DateTimeOriginal/..."
```

This creates sessions based on calendar dates (midnight to midnight), which doesn't align with typical imaging workflows.

### Desired Behavior
1. **Light Frames**: Group into sessions using a **12:00 PM (noon) to 11:59 AM** boundary
   - Example: Frames captured on Feb 7 at 10:00 PM and Feb 8 at 2:00 AM belong to the **same session** (Feb 7)
   - Frames captured on Feb 8 at 1:00 PM belong to the **next session** (Feb 8)

2. **Flat Frames**: Match to the **nearest chronological imaging session** by time difference
   - Flats are typically ~20 frames shot before or after an imaging session
   - Calculate time difference to each session and assign to the closest one

## Data Analysis

### File Naming Convention
From the sample files in `/Volumes/Main_4TB/AstroLibrary/Raw_Inbox`:
```
Light_C 49_1deg_300.0s_Bin1_2600MM_H_20260207-225223_0001.fit
│     │    │    │      │    │       │ │        │        └─ Sequence number
│     │    │    │      │    │       │ │        └─ Timestamp: YYYYMMDD-HHMMSS
│     │    │    │      │    │       │ └─ Filter (H, L, O, S)
│     │    │    │      │    │       └─ Camera model
│     │    │    │      │    └─ Binning
│     │    │    │      └─ Exposure time
│     │    │    └─ Rotation angle
│     │    └─ Target name
│     └─ Frame type (Light, Flat, Dark, Bias)
```

**Key Insight**: The timestamp `YYYYMMDD-HHMMSS` is embedded in the filename and can be extracted with regex pattern: `_(\d{8})-(\d{6})_`

### FITS Metadata Fields
Based on the existing exiftool script, the following FITS header fields are used:
- `IMAGETYP` or `$IMAGETYP`: Frame type (Light, Flat, Dark, Bias)
- `$DateTimeOriginal`: Observation timestamp (exiftool extracts this)
- `${Filter}`: Filter name (H, L, O, S, etc.)
- `${ExposureTime}`: Exposure duration in seconds

**Note**: We need to verify the exact FITS header keywords by examining actual files. Common alternatives:
- Date/Time: `DATE-OBS`, `DATE`, `DATETIME`
- Exposure: `EXPTIME`, `EXPOSURE`
- Filter: `FILTER`, `FILTNAM`

### Sample Data Distribution
From the file listing, we have frames spanning:
- February 7-8, 13, 2026
- March 8-9-10, 2026
- Multiple filters: H (Hydrogen-alpha), L (Luminance), O (Oxygen), S (Sulfur)
- Rotation angles: 1deg, 181deg, 308deg
- All 300-second exposures

## Algorithm Design

### Session Grouping Algorithm (Lights)

```python
def assign_session_date(observation_datetime):
    """
    Assign a session date based on 12:00 PM boundary.
    
    Logic:
    - If time is >= 12:00 PM (noon): session date = current date
    - If time is < 12:00 PM (noon): session date = previous date
    
    Examples:
    - 2026-02-07 22:00:00 → Session: 2026-02-07
    - 2026-02-08 02:00:00 → Session: 2026-02-07 (before noon, so previous day)
    - 2026-02-08 13:00:00 → Session: 2026-02-08 (after noon)
    """
    if observation_datetime.hour < 12:
        # Before noon: belongs to previous day's session
        session_date = observation_datetime.date() - timedelta(days=1)
    else:
        # Noon or later: belongs to current day's session
        session_date = observation_datetime.date()
    
    return session_date
```

**Mermaid Diagram: Session Assignment Logic**

```mermaid
graph TD
    A[Light Frame with Timestamp] --> B{Time >= 12:00 PM?}
    B -->|Yes| C[Session Date = Current Date]
    B -->|No| D[Session Date = Previous Date]
    C --> E[Assign to Session]
    D --> E
    E --> F[Organize into Directory:<br/>Lights/SESSION_YYYY-MM-DD/FILTER/EXPOSUREs]
```

### Flat Matching Algorithm

```python
def match_flats_to_sessions(flat_frames, light_sessions):
    """
    Match each flat frame to the nearest imaging session by time difference.
    
    Algorithm:
    1. For each flat frame:
       a. Extract observation timestamp
       b. Calculate time difference to each session's midpoint or first/last frame
       c. Assign to session with minimum time difference
    
    2. Session time reference options:
       - Option A: Use midpoint of session (avg of first and last frame times)
       - Option B: Use first frame time
       - Option C: Use last frame time
       
    Recommendation: Use session midpoint for balanced matching
    """
    flat_assignments = {}
    
    for flat in flat_frames:
        flat_time = flat['timestamp']
        min_distance = float('inf')
        closest_session = None
        
        for session_id, session_data in light_sessions.items():
            # Calculate session midpoint
            session_start = min(frame['timestamp'] for frame in session_data['frames'])
            session_end = max(frame['timestamp'] for frame in session_data['frames'])
            session_midpoint = session_start + (session_end - session_start) / 2
            
            # Calculate time difference
            time_diff = abs((flat_time - session_midpoint).total_seconds())
            
            if time_diff < min_distance:
                min_distance = time_diff
                closest_session = session_id
        
        flat_assignments[flat['filename']] = closest_session
    
    return flat_assignments
```

**Mermaid Diagram: Flat Matching Logic**

```mermaid
graph TD
    A[Flat Frame with Timestamp] --> B[Calculate Time Difference to Each Session]
    B --> C[Session 1: Feb 7<br/>Midpoint: Feb 7 23:30]
    B --> D[Session 2: Feb 8<br/>Midpoint: Feb 8 22:00]
    B --> E[Session 3: Feb 13<br/>Midpoint: Feb 13 21:45]
    C --> F{Find Minimum<br/>Time Difference}
    D --> F
    E --> F
    F --> G[Assign Flat to<br/>Closest Session]
    G --> H[Organize into Directory:<br/>Flats/SESSION_YYYY-MM-DD/FILTER]
```

## Implementation Plan

### Script Structure

```python
#!/usr/bin/env python3
"""
organize_astro_sessions.py

Organize astrophotography FITS files into sessions with custom time boundaries.
Replaces import_astro.sh with more flexible session grouping logic.
"""

# 1. Configuration Section
#    - Match variables from import_astro.sh
#    - Add session boundary time (default: 12:00 PM)
#    - Add dry-run flag

# 2. FITS Metadata Extraction
#    - Use astropy.io.fits with memmap=True (per .clinerules)
#    - Extract: IMAGETYP, timestamp, filter, exposure time
#    - Fallback to filename parsing if FITS headers incomplete

# 3. Session Grouping
#    - Scan all Light frames
#    - Apply session assignment algorithm
#    - Group by session date, filter, and exposure time

# 4. Flat Matching
#    - Scan all Flat frames
#    - Calculate time difference to each session
#    - Assign to nearest session

# 5. File Organization
#    - Create directory structure
#    - Move/copy files to target locations
#    - Preserve original files in dry-run mode

# 6. Logging & Reporting
#    - Progress bar for large datasets
#    - Summary report: sessions found, files organized
#    - Dry-run preview of operations
```

### Configuration Variables

Map from [`import_astro.sh`](../import_astro.sh:3-16):

| Bash Variable | Python Equivalent | Default Value |
|---------------|-------------------|---------------|
| `RIG_NAME` | `rig_name` | `"ASI2600MM_Pro"` |
| `TARGET_NAME` | `target_name` | `"M31"` |
| `SOURCE_DIR` | `source_dir` | `"/Volumes/Main_4TB/AstroLibrary/Raw_Inbox"` |
| `EXTERNAL_BASE` | `external_base` | `"/Volumes/Main_4TB/Projects"` |
| `FINAL_PROJECT_DIR` | `project_dir` | `"{external_base}/{target_name}_{rig_name}"` |
| N/A | `session_boundary_hour` | `12` (noon) |
| N/A | `dry_run` | `False` |

### Directory Structure

Output structure matches existing script:

```
/Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro/
├── Lights/
│   ├── SESSION_2026-02-07/
│   │   ├── H/
│   │   │   └── 300s/
│   │   │       ├── Light_..._20260207-225223_0001.fit
│   │   │       └── Light_..._20260208-023045_0002.fit  # Before noon, same session
│   │   ├── L/
│   │   │   └── 300s/
│   │   └── O/
│   │       └── 300s/
│   ├── SESSION_2026-02-08/
│   │   └── H/
│   │       └── 300s/
│   │           └── Light_..._20260208-220000_0001.fit  # After noon, new session
│   └── SESSION_2026-02-13/
│       └── S/
│           └── 300s/
├── Flats/
│   ├── SESSION_2026-02-07/
│   │   ├── H/
│   │   │   ├── Flat_..._20260207-210000_0001.fit  # Matched to Feb 7 session
│   │   │   └── Flat_..._20260208-050000_0002.fit  # Matched to Feb 7 session
│   │   └── L/
│   └── SESSION_2026-02-08/
│       └── H/
└── ANNUAL_MASTERS_INTERNAL -> /Users/anthonyschmitt/AstroLibrary/Masters/ASI2600MM_Pro/2025
```

## Edge Cases & Considerations

### 1. Orphaned Flats
**Problem**: What if a flat frame has no corresponding light session?
**Solution**: Create a separate `Flats/UNMATCHED/` directory or assign to nearest session with a warning.

### 2. Multiple Targets in Same Session
**Problem**: User images multiple targets in one night (e.g., M31 then M42).
**Solution**: Current script uses `TARGET_NAME` configuration. User must run script separately for each target, or we could add target detection from filename.

### 3. Timezone Handling
**Problem**: FITS timestamps may be in UTC, local time, or unspecified.
**Solution**: 
- Check FITS header for timezone info (`TIMESYS`, `DATE-OBS` format)
- Default to local timezone if unspecified
- Add configuration option for timezone override

### 4. Missing Metadata
**Problem**: Some FITS files may have incomplete headers.
**Solution**: 
- Primary: Extract from FITS headers
- Fallback: Parse filename for timestamp, filter, exposure
- Error: Skip file with warning if neither method works

### 5. Large Datasets
**Problem**: Processing hundreds of files may be slow.
**Solution**:
- Use memory-mapped FITS reading (per `.clinerules`)
- Add progress bar (tqdm library)
- Consider parallel processing for metadata extraction

### 6. Dry-Run Safety
**Problem**: User wants to preview operations before executing.
**Solution**: 
- Add `--dry-run` flag (per `.clinerules` requirement)
- Print all file operations without executing
- Show summary: "Would move 150 files into 3 sessions"

## Testing Strategy

### Test Cases

1. **Session Boundary Test**
   - Input: Frames at 11:59 AM, 12:00 PM, 12:01 PM on same date
   - Expected: 11:59 AM → previous day's session, 12:00 PM and 12:01 PM → current day's session

2. **Midnight Spanning Test**
   - Input: Frames from 10:00 PM Feb 7 to 3:00 AM Feb 8
   - Expected: All frames → SESSION_2026-02-07

3. **Flat Matching Test**
   - Input: Flats at 9:00 PM (before session) and 5:00 AM (after session)
   - Expected: Both flats → matched to same session (Feb 7)

4. **Multi-Session Test**
   - Input: Frames from Feb 7, 8, and 13
   - Expected: Three separate sessions created

5. **Multi-Filter Test**
   - Input: H, L, O, S filters in same session
   - Expected: Separate subdirectories for each filter

6. **Edge Case: Noon Exactly**
   - Input: Frame at exactly 12:00:00 PM
   - Expected: Assigned to current day's session

### Validation

After running the script:
1. Check directory structure matches expected output
2. Verify no files left in `Raw_Inbox`
3. Confirm session dates align with 12:00 PM boundary
4. Validate flat assignments are chronologically sensible
5. Check symlink to internal masters is created

## Dependencies

### Required Python Packages
```bash
pip install astropy  # FITS file handling
pip install tqdm     # Progress bars (optional but recommended)
```

### System Requirements
- Python 3.8+
- macOS (per system info)
- Access to external drives: `/Volumes/Main_4TB/`

## Migration from Bash Script

### Advantages of Python Implementation
1. **Flexible Time Logic**: Custom session boundaries (12:00 PM) vs. simple date grouping
2. **Intelligent Flat Matching**: Time-based matching vs. date-based grouping
3. **Better Error Handling**: Graceful fallbacks for missing metadata
4. **Progress Reporting**: Visual feedback for large datasets
5. **Dry-Run Mode**: Preview operations before execution
6. **Maintainability**: Easier to extend and modify than bash/exiftool

### Backward Compatibility
- Output directory structure remains identical
- Configuration variables map 1:1 from bash script
- Symlink to internal masters preserved
- Can run alongside existing bash script for testing

## Next Steps

1. ✅ **Analyze FITS metadata** - Document field names and formats
2. ⏳ **Create test script** - Verify metadata extraction from sample files
3. ⏳ **Implement core algorithms** - Session grouping and flat matching
4. ⏳ **Build main script** - Full implementation with all features
5. ⏳ **Test with sample data** - Validate against real files in Raw_Inbox
6. ⏳ **Document usage** - README with examples and configuration options

## Implementation Decisions (Confirmed)

User preferences confirmed for implementation:

1. **Flat Matching Strategy**: ✅ **Use session midpoint** for time difference calculation
   - Provides balanced matching for flats shot before or after imaging
   - Calculate midpoint as: `session_start + (session_end - session_start) / 2`

2. **Orphaned Flats**: ✅ **Create `Flats/UNMATCHED/` directory**
   - Keeps orphaned flats organized and visible for manual review
   - Maintains same filter subdirectory structure: `Flats/UNMATCHED/{Filter}/`

3. **File Operations**: ✅ **Move files** (not copy)
   - Faster execution and saves disk space
   - Matches current bash script behavior
   - Use `shutil.move()` in Python

4. **Progress Reporting**: ✅ **Add tqdm for progress bars**
   - Install with: `pip install tqdm`
   - Provides visual feedback during processing
   - Especially helpful for large datasets (100+ files)

5. **Timezone**: ⏳ **To be determined from FITS headers**
   - Will verify from actual FITS headers during implementation
   - May need timezone configuration option if timestamps are ambiguous

---

**Document Status**: Draft for review  
**Last Updated**: 2026-03-17  
**Author**: Roo (Architect Mode)
