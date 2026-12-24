#!/usr/bin/env python3
"""
organize_astro_sessions.py

Organize astrophotography FITS files into sessions with custom time boundaries.
Replaces import_astro.sh with more flexible session grouping logic.

Session Boundary: 12:00 PM (noon) to 11:59 AM next day
- Frames captured before noon belong to the previous day's session
- This handles imaging sessions that span midnight

Flat Matching: Match flats to nearest session by time difference to session midpoint
- Orphaned flats (no corresponding light session) go to Flats/UNMATCHED/
"""

import os
import sys
import re
import shutil
import argparse
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

try:
    from astropy.io import fits
    ASTROPY_AVAILABLE = True
except ImportError:
    ASTROPY_AVAILABLE = False
    print("Warning: astropy not available. Will use filename parsing only.")

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False
    print("Warning: tqdm not available. Progress bars disabled.")


# ============================================================================
# CONFIGURATION
# ============================================================================

DEFAULT_CONFIG = {
    'rig_name': 'RIG_ASI2600MM_Pro',  # Fallback if auto-detection fails
    'target_name': 'Unknown_Target',  # Fallback if auto-detection fails
    'focal_length': 'Unknown_FL',  # Fallback if auto-detection fails
    'source_dir': '/Volumes/Main_4TB/AstroLibrary/Raw_Inbox',
    'external_base': '/Volumes/Main_4TB/AstroProjects',  # Changed from Projects
    'internal_masters_base': None,  # Will be set based on rig_name
    'session_boundary_hour': 12,  # Noon
}


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def extract_timestamp_from_filename(filename: str) -> Optional[datetime]:
    """
    Extract timestamp from filename pattern.
    
    Supports:
    - ASIAir: Light_..._20260207-225223_....fit or Flat_..._20260309-075802_....fit
    - NINA:   2026-12-11_22-06-16_L_Horsehead Nebula_0.00_120.00s_0015.fits
    Returns datetime object or None if pattern not found.
    """
    # ASIAir pattern: _YYYYMMDD-HHMMSS_
    asiair_match = re.search(r'_(\d{8})-(\d{6})_', filename)
    if asiair_match:
        dt_str = f"{asiair_match.group(1)}{asiair_match.group(2)}"
        try:
            return datetime.strptime(dt_str, "%Y%m%d%H%M%S")
        except ValueError:
            pass

    # NINA pattern: YYYY-MM-DD_HH-MM-SS_...
    nina_match = re.match(r'^(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})_', filename)
    if nina_match:
        dt_str = f"{nina_match.group(1)} {nina_match.group(2)}"
        try:
            return datetime.strptime(dt_str, "%Y-%m-%d %H-%M-%S")
        except ValueError:
            pass

    return None


def _clean_header_str(header, key: str) -> Optional[str]:
    """Safely extract a non-empty string value from a FITS header."""
    if key not in header:
        return None
    val = header[key]
    if val is None:
        return None
    text = str(val).strip()
    return text if text else None


def extract_fits_metadata(filepath: str) -> Optional[Dict]:
    """
    Extract metadata from FITS file.
    
    Returns dict with keys: imagetyp, timestamp, filter, exposure, camera, focal_length, target
    Returns None if extraction fails.
    """
    # Skip empty files (0 bytes)
    try:
        file_size = os.path.getsize(filepath)
        if file_size == 0:
            print(f"Warning: Skipping empty file (0 bytes): {os.path.basename(filepath)}")
            return None
    except OSError as e:
        print(f"Warning: Cannot access file {os.path.basename(filepath)}: {e}")
        return None
    
    metadata = {
        'imagetyp': None,
        'timestamp': None,
        'filter': None,
        'exposure': None,
        'camera': None,
        'focal_length': None,
        'target': None,
    }
    
    # Try FITS headers first if astropy is available
    if ASTROPY_AVAILABLE:
        try:
            with fits.open(filepath, memmap=True) as hdul:
                # Prefer primary HDU, fall back to HDU 1 for compressed FITS (CompImageHDU)
                header = hdul[0].header
                if (
                    len(hdul) > 1
                    and 'IMAGETYP' not in header
                    and 'DATE-LOC' not in header
                    and 'DATE-OBS' not in header
                ):
                    header = hdul[1].header

                # Image type
                for type_key in ['IMAGETYP', 'FRAME']:
                    val = _clean_header_str(header, type_key)
                    if val:
                        metadata['imagetyp'] = val
                        break

                # Filter
                val = _clean_header_str(header, 'FILTER')
                if val:
                    metadata['filter'] = val

                # Exposure time
                for exp_key in ['EXPTIME', 'EXPOSURE']:
                    if exp_key in header:
                        try:
                            metadata['exposure'] = float(header[exp_key])
                            break
                        except (ValueError, TypeError):
                            pass

                # Camera/Instrument
                for cam_key in ['INSTRUME', 'CAMERA', 'INSTRUMENT']:
                    val = _clean_header_str(header, cam_key)
                    if val:
                        metadata['camera'] = val
                        break

                # Focal length
                for focal_key in ['FOCALLEN', 'FOCAL', 'FOCALLENGTH']:
                    if focal_key in header:
                        try:
                            metadata['focal_length'] = float(header[focal_key])
                            break
                        except (ValueError, TypeError):
                            pass

                # Target/Object name
                for target_key in ['OBJECT', 'TARGET', 'OBJNAME']:
                    val = _clean_header_str(header, target_key)
                    if val:
                        metadata['target'] = val
                        break

                # Timestamp - prefer DATE-LOC (local observatory time, e.g. NINA)
                # over DATE-OBS (often UTC) so session boundaries align with local night
                for date_key in ['DATE-LOC', 'DATE-OBS', 'DATE', 'DATETIME']:
                    date_str = _clean_header_str(header, date_key)
                    if not date_str:
                        continue
                    try:
                        # Normalize ISO format & truncate >6 fractional digits (.NET ticks)
                        norm = date_str.replace('Z', '').replace('T', ' ')
                        norm = re.sub(r'(\.\d{6})\d+', r'\1', norm)
                        parsed_dt = datetime.fromisoformat(norm)
                        metadata['timestamp'] = parsed_dt.replace(tzinfo=None)
                        break
                    except (ValueError, AttributeError):
                        pass
        except Exception as e:
            print(f"Warning: Could not read FITS headers from {os.path.basename(filepath)}: {e}")
    
    # Fallback to filename & parent directory parsing (supports ASIAir + NINA)
    filename = os.path.basename(filepath)
    parent_parts = [p.upper() for p in Path(filepath).parts[:-1]]
    
    # Extract timestamp from filename if not found in FITS
    if metadata['timestamp'] is None:
        metadata['timestamp'] = extract_timestamp_from_filename(filename)
    
    # Extract image type from filename or parent folder (e.g. LIGHT / FLAT) if not found in FITS
    if metadata['imagetyp'] is None:
        fname_lower = filename.lower()
        if fname_lower.startswith('light'):
            metadata['imagetyp'] = 'Light'
        elif fname_lower.startswith('flat') or '_flat_' in fname_lower:
            metadata['imagetyp'] = 'Flat'
        elif fname_lower.startswith('dark') or '_dark_' in fname_lower:
            metadata['imagetyp'] = 'Dark'
        elif fname_lower.startswith('bias') or '_bias_' in fname_lower:
            metadata['imagetyp'] = 'Bias'
        elif 'LIGHT' in parent_parts or 'LIGHTS' in parent_parts:
            metadata['imagetyp'] = 'Light'
        elif 'FLAT' in parent_parts or 'FLATS' in parent_parts:
            metadata['imagetyp'] = 'Flat'
        elif 'DARK' in parent_parts or 'DARKS' in parent_parts:
            metadata['imagetyp'] = 'Dark'
        elif 'BIAS' in parent_parts:
            metadata['imagetyp'] = 'Bias'
    
    # Extract filter from filename if not found in FITS
    if metadata['filter'] is None:
        # ASIAir pattern: ..._H_20260207-225223_...
        filter_match = re.search(r'_([HLOSRGB]|Ha|OIII|SII)_\d{8}-\d{6}_', filename, re.IGNORECASE)
        if filter_match:
            metadata['filter'] = filter_match.group(1)
        else:
            # NINA pattern: YYYY-MM-DD_HH-MM-SS_<FILTER>_...
            nina_filter = re.match(r'^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_([^_]+)_', filename)
            if nina_filter:
                metadata['filter'] = nina_filter.group(1)
            else:
                metadata['filter'] = 'NOFILTER'
    
    # Extract exposure from filename if not found in FITS
    # Pattern: ...300.0s... or ...120.00s...
    if metadata['exposure'] is None:
        exp_match = re.search(r'_(\d+\.?\d*)s_', filename)
        if exp_match:
            metadata['exposure'] = float(exp_match.group(1))
    
    # Extract camera from filename if not found in FITS
    # Pattern: ...2600MM... or ...294MM... or ...ASI2600MM...
    if metadata['camera'] is None:
        cam_patterns = [
            r'ASI(\d+[A-Z]+)',  # ASI2600MM, ASI294MM, etc.
            r'_(\d+MM)_',        # 2600MM, 294MM, etc.
            r'_(\d+MC)_',        # 2600MC, 294MC, etc.
        ]
        for pattern in cam_patterns:
            cam_match = re.search(pattern, filename)
            if cam_match:
                metadata['camera'] = cam_match.group(1)
                break
    
    # Extract target from filename if not found in FITS
    if metadata['target'] is None:
        # ASIAir pattern: Light_C 49_... or Light_M31_...
        target_match = re.match(r'Light_([^_]+)_', filename)
        if target_match:
            target_candidate = target_match.group(1)
            if not re.match(r'^\d+deg$|^\d+\.?\d*s$', target_candidate):
                metadata['target'] = target_candidate
        elif metadata['imagetyp'] and metadata['imagetyp'].lower() in ('light', 'light frame'):
            # NINA pattern: YYYY-MM-DD_HH-MM-SS_<FILTER>_<TARGET>_<TEMP>_<EXP>s_<NUM>.fits
            nina_target = re.match(
                r'^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_[^_]+_(.+?)_-?\d+(?:\.\d+)?_\d+(?:\.\d+)?s_\d+',
                Path(filename).stem,
                re.IGNORECASE,
            )
            if nina_target:
                metadata['target'] = nina_target.group(1).strip()
    
    # Validate we have minimum required data
    if metadata['timestamp'] is None or metadata['imagetyp'] is None:
        return None
    
    return metadata


def assign_session_date(timestamp: datetime, boundary_hour: int = 12) -> datetime.date:
    """
    Assign session date based on custom time boundary.
    
    Logic:
    - If time is >= boundary_hour (default 12:00 PM): session date = current date
    - If time is < boundary_hour: session date = previous date
    
    Examples (with boundary_hour=12):
    - 2026-02-07 22:00:00 → Session: 2026-02-07
    - 2026-02-08 02:00:00 → Session: 2026-02-07 (before noon, so previous day)
    - 2026-02-08 13:00:00 → Session: 2026-02-08 (after noon)
    """
    if timestamp.hour < boundary_hour:
        # Before boundary: belongs to previous day's session
        return (timestamp.date() - timedelta(days=1))
    else:
        # At or after boundary: belongs to current day's session
        return timestamp.date()


def format_session_id(session_date: datetime.date) -> str:
    """Format session date as SESSION_YYYY-MM-DD."""
    return f"SESSION_{session_date.strftime('%Y-%m-%d')}"


# ============================================================================
# MAIN PROCESSING FUNCTIONS
# ============================================================================

def detect_rig_from_files(frames: List[Dict]) -> Optional[str]:
    """
    Auto-detect rig name from FITS file metadata.
    
    Returns: rig name like "RIG_ASI2600MM_Pro" or None
    """
    if not frames:
        return None
    
    # Collect camera names from all frames
    cameras = {}
    for frame in frames:
        if frame.get('camera'):
            cam = frame['camera']
            cameras[cam] = cameras.get(cam, 0) + 1
    
    if not cameras:
        return None
    
    # Use the most common camera
    camera = max(cameras.items(), key=lambda x: x[1])[0]
    
    # Format as rig name with RIG_ prefix for PixInsight grouping
    # Handle various formats:
    # "ZWO ASI2600MM Pro" -> "RIG_ASI2600MM_Pro"
    # "ASI2600MM Pro" -> "RIG_ASI2600MM_Pro"
    # "2600MM" -> "RIG_ASI2600MM_Pro"
    
    # Remove "ZWO " prefix if present
    if camera.startswith('ZWO '):
        camera = camera[4:]
    
    # If already has "ASI" prefix and "Pro" suffix, just replace space with underscore
    if camera.startswith('ASI') and 'Pro' in camera:
        return f"RIG_{camera.replace(' ', '_')}"
    
    # If has "ASI" prefix but no "Pro", add it
    if camera.startswith('ASI'):
        return f"RIG_{camera}_Pro"
    
    # Otherwise, add both "ASI" prefix and "_Pro" suffix
    return f"RIG_ASI{camera}_Pro"


def detect_target_from_files(frames: List[Dict]) -> Optional[str]:
    """
    Auto-detect target name from FITS file metadata.
    
    Returns: target name like "M31", "NGC7000", "C 49" or None
    """
    if not frames:
        return None
    
    # Collect target names from all frames
    targets = {}
    for frame in frames:
        if frame.get('target'):
            target = frame['target']
            targets[target] = targets.get(target, 0) + 1
    
    if not targets:
        return None
    
    # Use the most common target
    most_common_target = max(targets.items(), key=lambda x: x[1])[0]
    
    # Clean up target name (remove spaces, special chars for directory name)
    # But keep it readable: "C 49" -> "C_49", "NGC 7000" -> "NGC_7000"
    cleaned = most_common_target.replace(' ', '_')
    
    return cleaned


def detect_focal_length_from_files(frames: List[Dict]) -> Optional[str]:
    """
    Auto-detect focal length from FITS file metadata.
    
    Returns: focal length string like "576mm" or None
    """
    if not frames:
        return None
    
    # Collect focal lengths from all frames
    focal_lengths = {}
    for frame in frames:
        if frame.get('focal_length'):
            fl = frame['focal_length']
            # Round to nearest integer for grouping
            fl_int = int(round(fl))
            focal_lengths[fl_int] = focal_lengths.get(fl_int, 0) + 1
    
    if not focal_lengths:
        return None
    
    # Use the most common focal length
    most_common_fl = max(focal_lengths.items(), key=lambda x: x[1])[0]
    
    return f"{most_common_fl}mm"


def scan_fits_files(source_dir: str, delete_jpegs: bool = True) -> Tuple[List[Dict], List[Dict], List[str]]:
    """
    Scan source directory for FITS files and extract metadata.
    Also finds JPEG files for deletion.
    
    Returns: (light_frames, flat_frames, jpeg_files) as lists
    """
    light_frames = []
    flat_frames = []
    jpeg_files = []
    
    # Find all FITS files and JPEGs (skipping hidden macOS AppleDouble files like ._*.fits)
    fits_files = []
    for root, dirs, files in os.walk(source_dir):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for file in files:
            if file.startswith('.'):
                continue
            filepath = os.path.join(root, file)
            lower = file.lower()
            if lower.endswith('.fit') or lower.endswith('.fits') or lower.endswith('.fts'):
                fits_files.append(filepath)
            elif delete_jpegs and (lower.endswith('.jpg') or lower.endswith('.jpeg')):
                jpeg_files.append(filepath)
    
    if not fits_files:
        print(f"No FITS files found in {source_dir}")
        return light_frames, flat_frames, jpeg_files
    
    print(f"Scanning {len(fits_files)} FITS files...")
    
    # Process files with progress bar if available
    iterator = tqdm(fits_files, desc="Scanning files") if TQDM_AVAILABLE else fits_files
    
    for filepath in iterator:
        metadata = extract_fits_metadata(filepath)
        if metadata is None:
            print(f"Warning: Could not extract metadata from {os.path.basename(filepath)}, skipping")
            continue
        
        # Add filepath to metadata
        metadata['filepath'] = filepath
        metadata['filename'] = os.path.basename(filepath)
        
        # Categorize by image type
        if metadata['imagetyp'].lower() in ['light', 'light frame']:
            light_frames.append(metadata)
        elif metadata['imagetyp'].lower() in ['flat', 'flat frame']:
            flat_frames.append(metadata)
    
    return light_frames, flat_frames, jpeg_files


def group_lights_by_session(light_frames: List[Dict], boundary_hour: int = 12) -> Dict[str, Dict]:
    """
    Group light frames by session based on custom time boundary.
    
    Returns: dict mapping session_id -> {
        'session_date': date object,
        'frames': list of frame metadata dicts,
        'filters': set of filters in this session,
        'start_time': earliest timestamp,
        'end_time': latest timestamp,
        'midpoint': calculated midpoint time
    }
    """
    sessions = defaultdict(lambda: {
        'session_date': None,
        'frames': [],
        'filters': set(),
        'start_time': None,
        'end_time': None,
        'midpoint': None,
    })
    
    for frame in light_frames:
        timestamp = frame['timestamp']
        session_date = assign_session_date(timestamp, boundary_hour)
        session_id = format_session_id(session_date)
        
        # Add frame to session
        sessions[session_id]['session_date'] = session_date
        sessions[session_id]['frames'].append(frame)
        sessions[session_id]['filters'].add(frame['filter'])
        
        # Update time range
        if sessions[session_id]['start_time'] is None:
            sessions[session_id]['start_time'] = timestamp
            sessions[session_id]['end_time'] = timestamp
        else:
            if timestamp < sessions[session_id]['start_time']:
                sessions[session_id]['start_time'] = timestamp
            if timestamp > sessions[session_id]['end_time']:
                sessions[session_id]['end_time'] = timestamp
    
    # Calculate midpoints
    for session_id, session_data in sessions.items():
        start = session_data['start_time']
        end = session_data['end_time']
        session_data['midpoint'] = start + (end - start) / 2
    
    return dict(sessions)


def match_flats_to_sessions(flat_frames: List[Dict], sessions: Dict[str, Dict]) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
    """
    Match flat frames to sessions - each flat goes ONLY to its nearest session.
    
    Strategy:
    1. For each flat, find the nearest light session by time
    2. Assign that flat ONLY to its nearest session (no reuse)
    
    Returns:
        - dict mapping session_id -> list of flat filepaths
        - dict mapping flat_filepath -> primary_session_id (same as the only session)
    """
    if not sessions:
        return {}, {}
    
    # Sort sessions chronologically
    sorted_sessions = sorted(sessions.items(), key=lambda x: x[1]['session_date'])
    session_ids = [sid for sid, _ in sorted_sessions]
    
    # Initialize session flat assignments
    session_flats = {sid: [] for sid in session_ids}
    flat_primary_session = {}  # Track which session each flat belongs to
    
    # Process each flat individually to find its nearest session
    for flat in flat_frames:
        flat_time = flat['timestamp']
        
        # Find the nearest session to this specific flat
        min_distance = float('inf')
        nearest_session_idx = 0
        
        for idx, (session_id, session_data) in enumerate(sorted_sessions):
            midpoint = session_data['midpoint']
            time_diff = abs((flat_time - midpoint).total_seconds())
            
            if time_diff < min_distance:
                min_distance = time_diff
                nearest_session_idx = idx
        
        # Assign this flat ONLY to its nearest session
        nearest_session_id = session_ids[nearest_session_idx]
        session_flats[nearest_session_id].append(flat['filepath'])
        flat_primary_session[flat['filepath']] = nearest_session_id
    
    return session_flats, flat_primary_session


def organize_files(
    light_frames: List[Dict],
    flat_frames: List[Dict],
    sessions: Dict[str, Dict],
    session_flats: Dict[str, List[str]],
    flat_primary_session: Dict[str, str],
    project_dir: str,
    dry_run: bool = False,
    copy_mode: bool = False,
    overwrite: bool = False
) -> Dict[str, int]:
    """
    Organize files into target directory structure.
    
    Args:
        session_flats: dict mapping session_id -> list of flat filepaths
        flat_primary_session: dict mapping flat_filepath -> primary session_id
        copy_mode: if True, copy files instead of moving them
        overwrite: if True, overwrite existing files; if False, skip existing files
    
    Returns: dict with statistics (files_moved, sessions_created, etc.)
    """
    stats = {
        'files_moved': 0,
        'files_skipped': 0,
        'sessions_created': 0,
        'sessions_without_flats': 0,
        'errors': 0,
        'unknown_filters': [],  # Track sessions with NOFILTER filter folders
    }
    
    # Prepare file operations
    operations = []
    
    # Track NOFILTER filters by session
    unknown_filter_sessions = set()
    
    # Process light frames
    for frame in light_frames:
        timestamp = frame['timestamp']
        session_date = assign_session_date(timestamp)
        session_id = format_session_id(session_date)
        
        filter_name = frame['filter'] if frame['filter'] else 'NOFILTER'
        exposure = frame['exposure'] if frame['exposure'] else 'Unknown'
        
        # Track NOFILTER filters
        if filter_name == 'NOFILTER':
            unknown_filter_sessions.add(session_id)
        
        # Target directory: Lights/SESSION_YYYY-MM-DD/FILTER/EXPOSUREs/
        target_dir = os.path.join(
            project_dir,
            'Lights',
            session_id,
            filter_name,
            f"{exposure}s" if isinstance(exposure, (int, float)) else str(exposure)
        )
        
        target_path = os.path.join(target_dir, frame['filename'])
        operations.append(('light', frame['filepath'], target_path, target_dir))
    
    # Process flat frames
    # Strategy: Move each flat to its nearest session ONLY (no reuse/symlinks)
    flat_lookup = {f['filepath']: f for f in flat_frames}
    
    for flat in flat_frames:
        flat_path = flat['filepath']
        filter_name = flat['filter'] if flat['filter'] else 'NOFILTER'
        
        # Get the session for this flat (nearest by time)
        session_id = flat_primary_session.get(flat_path)
        if not session_id:
            continue
        
        # Track NOFILTER filters in flats
        if filter_name == 'NOFILTER':
            unknown_filter_sessions.add(session_id)
        
        # Move flat to its nearest session
        target_dir = os.path.join(project_dir, 'Flats', session_id, filter_name)
        target_path = os.path.join(target_dir, flat['filename'])
        operations.append(('flat', flat['filepath'], target_path, target_dir))
    
    # Check for sessions without flats and create empty Flats folders
    sessions_without_flats = []
    for session_id in sessions.keys():
        if session_id not in session_flats or not session_flats[session_id]:
            stats['sessions_without_flats'] += 1
            sessions_without_flats.append(session_id)
            # Add operation to create empty Flats session folder
            empty_flats_dir = os.path.join(project_dir, 'Flats', session_id)
            operations.append(('empty_dir', None, None, empty_flats_dir))
    
    # Execute operations
    if dry_run:
        print("\n[DRY RUN] Would perform the following operations:\n")
        
        # Show unique directories that would be created
        unique_dirs = set(op[3] for op in operations)
        for dir_path in sorted(unique_dirs):
            print(f"  Create directory: {dir_path}")
        
        # Count operation types
        move_ops = sum(1 for op in operations if op[0] in ['light', 'flat'])
        
        print(f"\n  Move {move_ops} files")
        
        # Show first 10 operations
        for op_type, src, dst, _ in operations[:10]:
            if op_type != 'empty_dir':
                print(f"    {op_type}: {os.path.basename(src)} -> {os.path.relpath(dst, project_dir)}")
        
        if len(operations) > 10:
            print(f"    ... and {len(operations) - 10} more operations")
        
        stats['files_moved'] = move_ops
        stats['sessions_created'] = len(sessions)
        
    else:
        print(f"\nOrganizing {len(operations)} files...")
        
        iterator = tqdm(operations, desc="Organizing") if TQDM_AVAILABLE else operations
        
        for op_type, src, dst, target_dir in iterator:
            try:
                # Create target directory
                os.makedirs(target_dir, exist_ok=True)
                
                if op_type == 'empty_dir':
                    # Just create the empty directory (already done above)
                    pass
                else:
                    # Check if destination file already exists
                    if os.path.exists(dst) and not overwrite:
                        stats['files_skipped'] += 1
                        continue
                    
                    # Move or copy file
                    if copy_mode:
                        shutil.copy2(src, dst)
                    else:
                        shutil.move(src, dst)
                    stats['files_moved'] += 1
                
            except Exception as e:
                if dst:
                    print(f"\nError processing {os.path.basename(dst)}: {e}")
                else:
                    print(f"\nError creating directory {target_dir}: {e}")
                stats['errors'] += 1
        
        stats['sessions_created'] = len(sessions)
    
    # Add unknown filter sessions and empty flats sessions to stats
    stats['unknown_filters'] = sorted(list(unknown_filter_sessions))
    stats['empty_flats_sessions'] = sorted(sessions_without_flats)
    
    return stats


def delete_jpeg_files(jpeg_files: List[str], dry_run: bool = False) -> int:
    """
    Delete JPEG files from source directory.
    
    Returns: number of files deleted
    """
    if not jpeg_files:
        return 0
    
    if dry_run:
        print(f"\n[DRY RUN] Would delete {len(jpeg_files)} JPEG files:")
        for jpeg_path in jpeg_files[:5]:  # Show first 5
            print(f"  Delete: {os.path.basename(jpeg_path)}")
        if len(jpeg_files) > 5:
            print(f"  ... and {len(jpeg_files) - 5} more JPEG files")
        return len(jpeg_files)
    else:
        deleted = 0
        print(f"\nDeleting {len(jpeg_files)} JPEG files...")
        
        iterator = tqdm(jpeg_files, desc="Deleting JPEGs") if TQDM_AVAILABLE else jpeg_files
        
        for jpeg_path in iterator:
            try:
                os.remove(jpeg_path)
                deleted += 1
            except Exception as e:
                print(f"\nWarning: Could not delete {os.path.basename(jpeg_path)}: {e}")
        
        return deleted


def create_masters_symlink(project_dir: str, internal_masters_base: str, dry_run: bool = False):
    """Create symlink to internal masters directory."""
    symlink_path = os.path.join(project_dir, 'ANNUAL_MASTERS_INTERNAL')
    
    if dry_run:
        print(f"\n[DRY RUN] Would create symlink:")
        print(f"  {symlink_path} -> {internal_masters_base}")
    else:
        try:
            # Remove existing symlink if present
            if os.path.islink(symlink_path):
                os.unlink(symlink_path)
            
            # Create new symlink
            os.symlink(internal_masters_base, symlink_path)
            print(f"\n✓ Created symlink to internal masters: {internal_masters_base}")
        except Exception as e:
            print(f"\nWarning: Could not create symlink to masters: {e}")


# ============================================================================
# MAIN FUNCTION
# ============================================================================

def main():
    parser = argparse.ArgumentParser(
        description='Organize astrophotography FITS files into sessions with custom time boundaries.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Dry-run to preview operations
  %(prog)s --dry-run
  
  # Organize with custom configuration
  %(prog)s --rig ASI2600MM_Pro --target M31 --boundary-hour 12
  
  # Specify custom paths
  %(prog)s --source /path/to/raw --output /path/to/projects
        """
    )
    
    parser.add_argument('--rig', default=None,
                        help=f"Rig name (default: auto-detect from FITS metadata)")
    parser.add_argument('--target', default=DEFAULT_CONFIG['target_name'],
                        help=f"Target name (default: {DEFAULT_CONFIG['target_name']})")
    parser.add_argument('--source', default=DEFAULT_CONFIG['source_dir'],
                        help=f"Source directory with raw FITS files (default: {DEFAULT_CONFIG['source_dir']})")
    parser.add_argument('--output', default=DEFAULT_CONFIG['external_base'],
                        help=f"Output base directory (default: {DEFAULT_CONFIG['external_base']})")
    parser.add_argument('--boundary-hour', type=int, default=DEFAULT_CONFIG['session_boundary_hour'],
                        help=f"Session boundary hour (default: {DEFAULT_CONFIG['session_boundary_hour']} = noon)")
    parser.add_argument('--dry-run', action='store_true',
                        help='Preview operations without executing')
    parser.add_argument('--overwrite', action='store_true',
                        help='Overwrite existing files (default: skip existing files)')
    parser.add_argument('--no-symlink', action='store_true',
                        help='Skip creating symlink to internal masters')
    parser.add_argument('--keep-jpegs', action='store_true',
                        help='Keep JPEG files (default: delete them)')
    parser.add_argument('--copy', action='store_true',
                        help='Copy files instead of moving (for testing multiple runs)')
    
    args = parser.parse_args()
    
    # Validate inputs
    if not os.path.exists(args.source):
        print(f"Error: Source directory not found: {args.source}")
        sys.exit(1)
    
    # Set up initial configuration
    config = {
        'rig_name': args.rig,  # May be None, will auto-detect later
        'target_name': args.target,
        'source_dir': args.source,
        'external_base': args.output,
        'session_boundary_hour': args.boundary_hour,
    }
    
    # Print initial header
    print("=" * 70)
    print("ASTROPHOTOGRAPHY SESSION ORGANIZER")
    print("=" * 70)
    print(f"Source:           {config['source_dir']}")
    print(f"Target:           {config['target_name']}")
    if config['rig_name']:
        print(f"Rig:              {config['rig_name']} (specified)")
    else:
        print(f"Rig:              Auto-detecting from FITS metadata...")
    print("=" * 70)
    print()
    
    # Step 1: Scan files
    light_frames, flat_frames, jpeg_files = scan_fits_files(
        config['source_dir'],
        delete_jpegs=not args.keep_jpegs
    )
    
    if not light_frames and not flat_frames:
        print("No FITS files found to process.")
        sys.exit(0)
    
    # Auto-detect target name if not specified (or if using default)
    all_frames = light_frames + flat_frames
    
    if not config['target_name'] or config['target_name'] == DEFAULT_CONFIG['target_name']:
        detected_target = detect_target_from_files(all_frames)
        if detected_target:
            config['target_name'] = detected_target
            print(f"✓ Auto-detected target: {config['target_name']}")
        else:
            # Fallback to default
            config['target_name'] = DEFAULT_CONFIG['target_name']
            print(f"⚠️  Could not auto-detect target, using default: {config['target_name']}")
    
    # Auto-detect rig name if not specified
    if not config['rig_name']:
        detected_rig = detect_rig_from_files(all_frames)
        if detected_rig:
            config['rig_name'] = detected_rig
            print(f"✓ Auto-detected rig: {config['rig_name']}")
        else:
            # Fallback to default
            config['rig_name'] = DEFAULT_CONFIG['rig_name']
            print(f"⚠️  Could not auto-detect rig, using default: {config['rig_name']}")
    
    # Auto-detect focal length
    detected_focal_length = detect_focal_length_from_files(all_frames)
    if detected_focal_length:
        config['focal_length'] = detected_focal_length
        print(f"✓ Auto-detected focal length: {config['focal_length']}")
    else:
        config['focal_length'] = 'Unknown_FL'
        print(f"⚠️  Could not auto-detect focal length, using: {config['focal_length']}")
    
    # Set internal masters path (now that we have rig_name)
    # Strip "RIG_" prefix for masters directory path
    home_dir = os.path.expanduser('~')
    rig_name_for_masters = config['rig_name'].replace('RIG_', '') if config['rig_name'].startswith('RIG_') else config['rig_name']
    config['internal_masters_base'] = f"{home_dir}/AstroLibrary/Masters/{rig_name_for_masters}/2025"
    
    # Project directory: TARGET/FOCALLENGTH/CAMERA
    project_dir = os.path.join(
        config['external_base'],
        config['target_name'],
        config['focal_length'],
        config['rig_name']
    )
    
    print(f"\nFound {len(light_frames)} Light frames, {len(flat_frames)} Flat frames")
    if jpeg_files and not args.keep_jpegs:
        print(f"Found {len(jpeg_files)} JPEG files to delete")
    print(f"Project Dir:      {project_dir}")
    print(f"Session Boundary: {config['session_boundary_hour']}:00 (noon to 11:59 AM next day)")
    
    # Build mode string
    mode_parts = []
    if args.dry_run:
        mode_parts.append('DRY RUN')
    else:
        mode_parts.append('COPY' if args.copy else 'MOVE')
    if not args.overwrite:
        mode_parts.append('skip existing')
    else:
        mode_parts.append('overwrite')
    print(f"Mode:             {' - '.join(mode_parts)}")
    
    # Step 2: Group lights by session
    sessions = group_lights_by_session(light_frames, config['session_boundary_hour'])
    
    print(f"\nSession Analysis:")
    for session_id in sorted(sessions.keys()):
        session_data = sessions[session_id]
        filter_counts = {}
        for frame in session_data['frames']:
            f = frame['filter']
            filter_counts[f] = filter_counts.get(f, 0) + 1
        
        filter_str = ', '.join(f"{f}:{count}" for f, count in sorted(filter_counts.items()))
        print(f"  {session_id}: {len(session_data['frames'])} lights ({filter_str})")
        print(f"    Time range: {session_data['start_time'].strftime('%Y-%m-%d %H:%M:%S')} to "
              f"{session_data['end_time'].strftime('%Y-%m-%d %H:%M:%S')}")
    
    # Step 3: Match flats to sessions (with reuse logic)
    session_flats, flat_primary_session = match_flats_to_sessions(flat_frames, sessions)
    
    print(f"\nFlat Matching (each flat assigned to nearest session only):")
    
    # Create flat lookup for reporting
    flat_lookup = {f['filepath']: f for f in flat_frames}
    
    for session_id in sorted(session_flats.keys()):
        flat_paths = session_flats[session_id]
        if not flat_paths:
            print(f"  {session_id}: ⚠️  NO FLATS ASSIGNED")
            continue
        
        # Count by filter
        filter_counts = {}
        for flat_path in flat_paths:
            if flat_path in flat_lookup:
                f = flat_lookup[flat_path]['filter']
                filter_counts[f] = filter_counts.get(f, 0) + 1
        
        filter_str = ', '.join(f"{f}:{count}" for f, count in sorted(filter_counts.items()))
        
        print(f"  {session_id}: {len(flat_paths)} flats ({filter_str})")
    
    # Step 4: Organize files
    if not args.dry_run:
        os.makedirs(project_dir, exist_ok=True)
    
    stats = organize_files(
        light_frames,
        flat_frames,
        sessions,
        session_flats,
        flat_primary_session,
        project_dir,
        dry_run=args.dry_run,
        copy_mode=args.copy,
        overwrite=args.overwrite
    )
    
    # Step 5: Delete JPEG files
    jpegs_deleted = 0
    if jpeg_files and not args.keep_jpegs:
        jpegs_deleted = delete_jpeg_files(jpeg_files, dry_run=args.dry_run)
    
    # Step 6: Create symlink to masters
    if not args.no_symlink and os.path.exists(config['internal_masters_base']):
        create_masters_symlink(project_dir, config['internal_masters_base'], dry_run=args.dry_run)
    
    # Print summary
    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    action = 'would be copied' if args.copy else 'would be moved' if args.dry_run else 'copied' if args.copy else 'moved'
    print(f"Files {action}:     {stats['files_moved']}")
    if stats.get('files_skipped', 0) > 0:
        print(f"Files skipped:      {stats['files_skipped']} (already exist, use --overwrite to replace)")
    print(f"Sessions created:   {stats['sessions_created']}")
    if stats.get('empty_flats_sessions'):
        print(f"⚠️  Empty Flats folders created: {', '.join(stats['empty_flats_sessions'])}")
        print(f"    Location: {config['target_name']}/{config['focal_length']}/{config['rig_name']}/Flats/")
        print(f"    Note: These sessions have no matching flat frames")
    if stats.get('unknown_filters'):
        print(f"⚠️  Sessions with NOFILTER filter folders: {', '.join(stats['unknown_filters'])}")
        print(f"    Location: {config['target_name']}/{config['focal_length']}/{config['rig_name']}")
        print(f"    Note: These frames are missing filter metadata")
    if jpegs_deleted > 0:
        print(f"JPEGs {'would be deleted' if args.dry_run else 'deleted'}:      {jpegs_deleted}")
    if stats['errors'] > 0:
        print(f"Errors:             {stats['errors']}")
    print("=" * 70)
    
    if args.dry_run:
        print("\nRun without --dry-run to execute these operations.")
    else:
        print(f"\n✓ Project organized: {project_dir}")
        print("✓ Ready for PixInsight WBPP")
        print("  In WBPP, add the Project folder and use 'SESSION' as a keyword.")


if __name__ == '__main__':
    main()
