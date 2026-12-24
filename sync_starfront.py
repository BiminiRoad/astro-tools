#!/usr/bin/env python3
"""
sync_starfront.py

Incrementally copies matching LIGHT frames for a target (and corresponding
session FLAT frames) from a remote Starfront Observatory NINA backup SMB share
into the local Raw_Inbox folder for downstream processing by import_astro.sh
or organize_astro_sessions.py.

Remote directory layout expected:
    /Volumes/NINA_Backup/NINA_SESSIONS/
    ├── 2026-12-23/
    │   ├── FLAT/
    │   └── LIGHT/
    └── 2026-12-24/
        ├── FLAT/
        └── LIGHT/
            └── 2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits

Key features:
- Copies files (leaves remote NINA_Backup intact)
- Atomic chunked copy via .part temp file to prevent corrupt FITS on SMB drops
- Repeatable incremental sync: checks Raw_Inbox, local organized project
  directories (AstroProjects / Projects), and a local JSON sync log so
  already-synced or already-organized files are not re-downloaded
- Multi-target safe: tracks synced flats per target so two targets imaged on
  the same night each receive that session's flats
- Supports --dry-run, --list-targets, --since/--until date filtering, and --force
"""

import argparse
import json
import ntpath
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False

try:
    import yaml
    YAML_AVAILABLE = True
    YAML_LOADER = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
except ImportError:
    YAML_AVAILABLE = False
    YAML_LOADER = None


# ============================================================================
# CONFIGURATION
# ============================================================================

DEFAULT_CONFIG = {
    'smb_url': 'smb://100.103.140.29/NINA_Backup',
    'volume_mount': '/Volumes/NINA_Backup',
    'source_dir': '/Volumes/NINA_Backup/NINA_SESSIONS',
    'dest_dir': '/Volumes/Main_4TB/AstroLibrary/Raw_Inbox',
    'dest_subdir': 'Starfront',
    'darks_dest_dir': '/Volumes/Main_4TB/AstroLibrary/CallibrationFramesNew/ASI2600MM_Pro/2026/0C_Starfront/darks',
    'project_dirs': [
        '/Volumes/Main_4TB/AstroProjects',
        '/Volumes/Main_4TB/Projects',
    ],
    'state_file': '/Volumes/Main_4TB/AstroLibrary/.starfront_sync_log.json',
    'index_filename': 'nina_index.yaml',
    'ts_db_filename': 'schedulerdb.sqlite',
}

FITS_EXTENSIONS = {'.fits', '.fit', '.fts'}
SESSION_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
COPY_CHUNK_SIZE = 1024 * 1024  # 1 MB chunks (memory-efficient)

# NINA filename pattern example:
# 2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits
NINA_TARGET_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_[^_]+_(.+?)_-?\d+(?:\.\d+)?_\d+(?:\.\d+)?s_\d+',
    re.IGNORECASE,
)


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def format_bytes(num_bytes: int) -> str:
    """Format byte size into a human-readable string."""
    size = float(num_bytes)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if size < 1024.0 or unit == 'TB':
            return f"{size:.2f} {unit}" if unit != 'B' else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def normalize_target_key(target: str) -> str:
    """Normalize a target name into a canonical key for matching/logging."""
    cleaned = re.sub(r'[\s_\-]+', '_', target.strip().lower())
    return cleaned.strip('_')


def build_target_pattern(target: str, match_mode: str = 'smart') -> re.Pattern:
    """
    Build a compiled regex for matching a target name in a filename.

    - smart (default): Case-insensitive, treats spaces/underscores/hyphens
      interchangeably, and requires alphanumeric boundaries so 'NGC 149'
      does not match 'NGC 1499', while 'NGC 1499' matches 'NGC 1499 Panel 2'.
    - substring: Case-insensitive literal substring match.
    - regex: Case-insensitive user-supplied regular expression.
    """
    if match_mode == 'regex':
        return re.compile(target, re.IGNORECASE)
    if match_mode == 'substring':
        return re.compile(re.escape(target), re.IGNORECASE)

    # Smart boundary-aware match with flexible separators
    tokens = re.split(r'[\s_\-]+', target.strip())
    tokens = [re.escape(t) for t in tokens if t]
    if not tokens:
        raise ValueError("Target name cannot be empty.")
    sep_pattern = r'[\s_\-]+'
    body = sep_pattern.join(tokens)
    return re.compile(rf'(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])', re.IGNORECASE)


def matches_any_target(filename: str, patterns: List[re.Pattern]) -> bool:
    """Return True if filename matches any compiled target pattern."""
    stem = Path(filename).stem
    return any(p.search(stem) is not None for p in patterns)


def extract_nina_target(filename: str) -> Optional[str]:
    """Best-effort extraction of target name from a NINA LIGHT filename."""
    stem = Path(filename).stem
    match = NINA_TARGET_RE.match(stem)
    if match:
        return match.group(1).strip()
    return None


def is_fits_file(filename: str) -> bool:
    """Return True if filename is a FITS file and not a hidden/AppleDouble file."""
    if filename.startswith('.'):
        return False
    return Path(filename).suffix.lower() in FITS_EXTENSIONS


def find_case_insensitive_subdir(parent: Path, candidates: Tuple[str, ...]) -> Optional[Path]:
    """Find a direct child directory matching any candidate name (case-insensitive)."""
    wanted = {c.lower() for c in candidates}
    try:
        with os.scandir(parent) as entries:
            for entry in entries:
                if entry.is_dir() and entry.name.lower() in wanted:
                    return Path(entry.path)
    except OSError:
        return None
    return None


EXCLUDED_SUBDIRS = {'rejected', 'reject', 'rejects'}


def walk_fits_files(directory: Path) -> List[Dict]:
    """
    Recursively collect FITS files under directory (skipping hidden & rejected folders).

    Returns a list of dicts with:
        path: Path
        rel_to_dir: str (POSIX-style relative path under `directory`)
        filename: str
        size: int
        mtime: float
    """
    results: List[Dict] = []
    if not directory or not directory.is_dir():
        return results

    for root, dirs, files in os.walk(directory):
        # Skip hidden and rejected directories
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith('.') and d.lower() not in EXCLUDED_SUBDIRS
        )
        for fname in sorted(files):
            if not is_fits_file(fname):
                continue
            fpath = Path(root) / fname
            try:
                st = fpath.stat()
            except OSError as exc:
                print(f"Warning: Could not stat {fpath}: {exc}")
                continue
            rel = fpath.relative_to(directory).as_posix()
            results.append({
                'path': fpath,
                'rel_to_dir': rel,
                'filename': fname,
                'size': st.st_size,
                'mtime': st.st_mtime,
            })
    return results


def discover_session_dirs(
    source_dir: Path,
    since: Optional[str] = None,
    until: Optional[str] = None,
) -> List[Tuple[str, Path]]:
    """
    Discover dated session folders (YYYY-MM-DD) inside NINA_SESSIONS.
    Optionally filter by inclusive date bounds [since, until].
    """
    sessions: List[Tuple[str, Path]] = []
    with os.scandir(source_dir) as entries:
        for entry in entries:
            if not entry.is_dir():
                continue
            name = entry.name
            if not SESSION_DATE_RE.match(name):
                continue
            if since and name < since:
                continue
            if until and name > until:
                continue
            sessions.append((name, Path(entry.path)))

    sessions.sort(key=lambda item: item[0])
    return sessions


def format_age(iso_timestamp: str) -> Optional[str]:
    """Return a human-readable age string (e.g. '2h 15m ago') for a UTC ISO timestamp."""
    try:
        ts = iso_timestamp.replace('Z', '+00:00')
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta_sec = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except (ValueError, TypeError):
        return None

    if delta_sec < 60:
        return f"{delta_sec}s ago"
    minutes = delta_sec // 60
    if minutes < 60:
        return f"{minutes}m ago"
    hours = minutes // 60
    rem_min = minutes % 60
    if hours < 24:
        return f"{hours}h {rem_min}m ago"
    days = hours // 24
    rem_hours = hours % 24
    return f"{days}d {rem_hours}h ago"


_YAML_FLOW_ENTRY_RE = re.compile(
    r'^\s*-\s*\{\s*rel:\s*("(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\')\s*,\s*size:\s*(\d+)\s*,\s*mtime:\s*(-?\d+(?:\.\d+)?)\s*\}\s*$'
)


def _unquote_yaml_scalar(raw: str) -> Optional[str]:
    """Parse a simple YAML scalar (null, quoted string, or bare string)."""
    val = raw.strip()
    if not val or val in ('null', '~', 'Null', 'NULL'):
        return None
    if val.startswith('"') and val.endswith('"'):
        return json.loads(val)
    if val.startswith("'") and val.endswith("'"):
        return val[1:-1].replace("''", "'")
    return val


def _parse_nina_yaml_fallback(text: str) -> Dict:
    """
    Zero-dependency fallback parser for nina_index.yaml generated by
    build_nina_index.ps1 / build_nina_index.py (used if PyYAML is not installed).
    """
    data: Dict = {'sessions': {}}
    in_sessions = False
    current_session: Optional[Dict] = None
    current_list_key: Optional[str] = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith('#'):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(' '))

        if indent == 0:
            in_sessions = False
            current_session = None
            current_list_key = None
            key, sep, val = stripped.partition(':')
            if not sep:
                continue
            key = key.strip()
            val = val.strip()
            if key == 'sessions':
                in_sessions = True
                if val == '{}':
                    data['sessions'] = {}
            elif key == 'version':
                try:
                    data['version'] = int(val)
                except ValueError:
                    data['version'] = val
            else:
                data[key] = _unquote_yaml_scalar(val)
            continue

        if not in_sessions:
            continue

        # Session date header (2-space indent): e.g. `"2026-12-24":` or `2026-12-24:`
        if indent == 2 and stripped.endswith(':'):
            sess_key = _unquote_yaml_scalar(stripped[:-1])
            if sess_key:
                current_session = {
                    'light_dir': None,
                    'flat_dir': None,
                    'dark_dir': None,
                    'lights': [],
                    'flats': [],
                    'darks': [],
                }
                data['sessions'][sess_key] = current_session
                current_list_key = None
            continue

        if current_session is None:
            continue

        # Session fields (4-space indent): light_dir, flat_dir, dark_dir, lights, flats, darks
        if indent == 4:
            key, sep, val = stripped.partition(':')
            if not sep:
                continue
            key = key.strip()
            val = val.strip()
            if key in ('light_dir', 'flat_dir', 'dark_dir'):
                current_session[key] = _unquote_yaml_scalar(val)
                current_list_key = None
            elif key in ('lights', 'flats', 'darks'):
                current_session[key] = []
                current_list_key = None if val == '[]' else key
            continue

        # Flow-mapping entry (6-space indent): `- {rel: "...", size: 123, mtime: 456}`
        if indent >= 6 and current_list_key is not None:
            match = _YAML_FLOW_ENTRY_RE.match(raw_line)
            if match:
                rel_val = _unquote_yaml_scalar(match.group(1))
                if rel_val is not None:
                    current_session[current_list_key].append({
                        'rel': rel_val,
                        'size': int(match.group(2)),
                        'mtime': int(float(match.group(3))),
                    })

    return data


def _load_index_document(index_path: Path) -> Dict:
    """Parse a YAML (or legacy JSON) remote index file."""
    # utf-8-sig handles both BOM-free UTF-8 and Windows PowerShell UTF-8 BOM
    text = index_path.read_text(encoding='utf-8-sig')
    suffix = index_path.suffix.lower()

    if suffix == '.json':
        return json.loads(text)

    if YAML_AVAILABLE:
        return yaml.load(text, Loader=YAML_LOADER)

    return _parse_nina_yaml_fallback(text)


def load_remote_index(index_path: Path) -> Optional[Dict]:
    """
    Load nina_index.yaml (or legacy nina_index.json) generated on the remote
    machine by build_nina_index.ps1 or build_nina_index.py.
    Returns None if absent or invalid.
    """
    if not index_path.is_file():
        return None
    try:
        data = _load_index_document(index_path)
    except Exception as exc:
        print(f"Warning: Could not read remote index {index_path} ({exc}); falling back to live SMB scan.")
        return None

    if not isinstance(data, dict) or not isinstance(data.get('sessions'), dict):
        print(f"Warning: Invalid remote index format in {index_path}; falling back to live SMB scan.")
        return None

    # Normalize session keys to str (PyYAML parses unquoted YYYY-MM-DD as datetime.date)
    data['sessions'] = {str(k): v for k, v in data['sessions'].items()}

    generated_at = data.get('generated_at', 'unknown')
    if not isinstance(generated_at, str) and hasattr(generated_at, 'isoformat'):
        generated_at = generated_at.isoformat()
        data['generated_at'] = generated_at
    age_str = format_age(generated_at) if isinstance(generated_at, str) else None
    age_suffix = f", {age_str}" if age_str else ""
    print(f"Using remote index: {index_path} (generated {generated_at}{age_suffix})")

    # Warn if index is older than 24 hours
    if isinstance(generated_at, str):
        try:
            dt = datetime.fromisoformat(generated_at.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - dt).total_seconds() > 86400:
                print("  Note: Index is >24h old. Re-run build_nina_index on the remote rig or pass --no-index.")
        except ValueError:
            pass

    return data


def _normalize_index_entries(
    raw_entries,
    source_dir: Path,
    session_name: str,
    subdir_name: Optional[str],
) -> List[Dict]:
    """Convert raw index file entries into the same dict format as walk_fits_files()."""
    if not raw_entries or not subdir_name:
        return []
    if isinstance(raw_entries, dict):
        raw_entries = [raw_entries]
    if not isinstance(raw_entries, list):
        return []

    base_dir = source_dir / session_name / subdir_name
    results: List[Dict] = []
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        rel = str(item.get('rel', '')).replace('\\', '/').lstrip('/')
        if not rel:
            continue
        rel_parts = Path(rel).parts
        if any(p.lower() in EXCLUDED_SUBDIRS for p in rel_parts[:-1]):
            continue
        fname = Path(rel).name
        if not is_fits_file(fname):
            continue
        results.append({
            'path': base_dir / Path(rel),
            'rel_to_dir': rel,
            'filename': fname,
            'size': int(item.get('size', 0)),
            'mtime': float(item.get('mtime', 0)),
        })
    return results


def resolve_remote_index(source_dir: Path, index_file_arg: Optional[str], no_index: bool) -> Optional[Dict]:
    """Load remote index if enabled and present, otherwise return None."""
    if no_index:
        return None

    if index_file_arg:
        index_path = Path(index_file_arg)
        data = load_remote_index(index_path)
        if data is None:
            print(f"Warning: Specified --index-file not found ({index_path}); falling back to live SMB scan.")
        return data

    # Auto-detect nina_index.yaml (with fallback to .yml / legacy .json)
    for candidate_name in (DEFAULT_CONFIG['index_filename'], 'nina_index.yml', 'nina_index.json'):
        candidate = source_dir / candidate_name
        if candidate.is_file():
            return load_remote_index(candidate)

    default_path = source_dir / DEFAULT_CONFIG['index_filename']
    print(
        f"Note: Remote index not found ({default_path}); falling back to live SMB scan.\n"
        f"      Run build_nina_index.ps1 (or build_nina_index.py) on the remote host for instant scans."
    )
    return None


# ============================================================================
# TARGET SCHEDULER SQLITE REJECTION LOOKUP
# ============================================================================

def resolve_ts_db_path(source_dir: Path, ts_db_arg: Optional[str]) -> Optional[Path]:
    """
    Locate schedulerdb.sqlite backed up by Sync-AstroData.ps1.
    Checks explicit --ts-db first, then <source_dir>/../schedulerdb.sqlite
    (i.e. /Volumes/NINA_Backup/schedulerdb.sqlite) and <source_dir>/schedulerdb.sqlite.
    """
    if ts_db_arg:
        p = Path(ts_db_arg)
        if p.is_file():
            return p
        print(f"Warning: Specified --ts-db not found: {p}")
        return None

    db_name = DEFAULT_CONFIG['ts_db_filename']
    for candidate in (source_dir.parent / db_name, source_dir / db_name):
        if candidate.is_file():
            return candidate
    return None


def _extract_filename_from_ts_metadata(raw_metadata: Optional[str]) -> Optional[str]:
    """Extract the FITS basename from Target Scheduler's JSON metadata column."""
    if not raw_metadata:
        return None
    try:
        meta = json.loads(raw_metadata)
    except (ValueError, TypeError):
        return None
    if not isinstance(meta, dict):
        return None
    for key in ('FileName', 'fileName', 'filename', 'FilePath', 'filePath'):
        val = meta.get(key)
        if val and isinstance(val, str):
            # Target Scheduler runs on Windows, so handle backslashes cleanly on macOS
            base = ntpath.basename(val.replace('/', '\\')).strip()
            if base:
                return base
    return None


def load_ts_rejected_images(db_path: Path) -> Dict[str, Dict]:
    """
    Read Target Scheduler's schedulerdb.sqlite (read-only via local temp copy
    to avoid SMB locking issues) and return a mapping:
        filename.lower() -> {
            'filename': str,
            'target': str,
            'filter': str,
            'acquired_date': Optional[str] (YYYY-MM-DD),
            'reason': str,
        }
    for all rows with GradingStatus == Rejected (2).
    """
    rejected: Dict[str, Dict] = {}
    if not db_path or not db_path.is_file():
        return rejected

    with tempfile.TemporaryDirectory(prefix='ts_db_') as tmp_dir:
        tmp_db = Path(tmp_dir) / db_path.name
        try:
            shutil.copy2(db_path, tmp_db)
            for suffix in ('-wal', '-shm'):
                sidecar = Path(str(db_path) + suffix)
                if sidecar.is_file():
                    shutil.copy2(sidecar, Path(str(tmp_db) + suffix))
        except OSError as exc:
            print(f"Warning: Could not read Target Scheduler DB {db_path}: {exc}")
            return rejected

        conn = None
        try:
            conn = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True)
            cur = conn.cursor()

            # Discover table names case-insensitively
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {row[0].lower(): row[0] for row in cur.fetchall()}

            acq_table = tables.get('acquiredimage') or tables.get('acquiredimages')
            if not acq_table:
                print(f"Warning: No AcquiredImage table found in {db_path}")
                return rejected

            cur.execute(f'PRAGMA table_info("{acq_table}")')
            cols = {row[1].lower(): row[1] for row in cur.fetchall()}

            status_col = cols.get('gradingstatus')
            meta_col = cols.get('metadata')
            if not status_col or not meta_col:
                print(f"Warning: Expected gradingStatus/metadata columns not found in {db_path}")
                return rejected

            reason_col = cols.get('rejectreason')
            filter_col = cols.get('filtername')
            date_col = cols.get('acquireddate')
            target_id_col = cols.get('targetid')

            # Optional target ID -> name lookup
            target_names: Dict[int, str] = {}
            target_table = tables.get('target') or tables.get('targets')
            if target_table and target_id_col:
                cur.execute(f'PRAGMA table_info("{target_table}")')
                t_cols = {row[1].lower(): row[1] for row in cur.fetchall()}
                tid_c = t_cols.get('id')
                tname_c = t_cols.get('name')
                if tid_c and tname_c:
                    cur.execute(f'SELECT "{tid_c}", "{tname_c}" FROM "{target_table}"')
                    for tid, tname in cur.fetchall():
                        if tid is not None and tname:
                            target_names[int(tid)] = str(tname)

            select_cols = [
                f'"{status_col}"',
                f'"{meta_col}"',
                f'"{reason_col}"' if reason_col else 'NULL',
                f'"{filter_col}"' if filter_col else 'NULL',
                f'"{date_col}"' if date_col else 'NULL',
                f'"{target_id_col}"' if target_id_col else 'NULL',
            ]
            # GradingStatus enum: 0 = Pending, 1 = Accepted, 2 = Rejected
            query = (
                f'SELECT {", ".join(select_cols)} FROM "{acq_table}" '
                f'WHERE "{status_col}" = 2 OR LOWER(CAST("{status_col}" AS TEXT)) = \'rejected\''
            )
            cur.execute(query)

            for _, raw_meta, reason, filt, acq_ts, tid in cur.fetchall():
                fname = _extract_filename_from_ts_metadata(raw_meta)
                if not fname:
                    continue

                acq_date_str: Optional[str] = None
                if acq_ts is not None:
                    try:
                        acq_date_str = datetime.fromtimestamp(int(acq_ts), tz=timezone.utc).strftime('%Y-%m-%d')
                    except (ValueError, TypeError, OSError):
                        pass

                tname = target_names.get(int(tid), '') if tid is not None else ''
                if not tname:
                    tname = extract_nina_target(fname) or 'Unknown'

                rejected[fname.lower()] = {
                    'filename': fname,
                    'target': tname,
                    'filter': str(filt).strip() if filt else '?',
                    'acquired_date': acq_date_str,
                    'reason': str(reason).strip() if reason else 'Rejected',
                }
        except sqlite3.Error as exc:
            print(f"Warning: Could not query Target Scheduler DB {db_path}: {exc}")
            return {}
        finally:
            if conn is not None:
                conn.close()

    return rejected


def list_ts_rejected(
    db_path: Optional[Path],
    targets: Optional[List[str]] = None,
    match_mode: str = 'smart',
    since: Optional[str] = None,
    until: Optional[str] = None,
) -> int:
    """Display rejected images recorded in Target Scheduler's schedulerdb.sqlite."""
    if not db_path or not db_path.is_file():
        print(
            f"Error: Target Scheduler database ({DEFAULT_CONFIG['ts_db_filename']}) not found.\n"
            f"Make sure Sync-AstroData.ps1 has backed it up to S:\\NINA_Backup\\schedulerdb.sqlite,\n"
            f"or pass --ts-db /path/to/schedulerdb.sqlite."
        )
        return 1

    print(f"Reading Target Scheduler DB: {db_path}")
    rejected = load_ts_rejected_images(db_path)

    patterns = [build_target_pattern(t, match_mode=match_mode) for t in targets] if targets else None

    filtered: List[Dict] = []
    for entry in rejected.values():
        if patterns:
            if not (
                matches_any_target(entry['filename'], patterns)
                or any(p.search(entry['target']) is not None for p in patterns)
            ):
                continue
        acq_date = entry.get('acquired_date')
        if since and acq_date and acq_date < since:
            continue
        if until and acq_date and acq_date > until:
            continue
        filtered.append(entry)

    filtered.sort(key=lambda e: (e['target'].lower(), e['acquired_date'] or '', e['filename']))

    print("\n" + "=" * 70)
    print("TARGET SCHEDULER REJECTED IMAGES")
    print("=" * 70)
    if not filtered:
        print("No rejected images found matching filters.")
        print("=" * 70)
        return 0

    by_target: Dict[str, List[Dict]] = defaultdict(list)
    by_reason: Dict[str, int] = defaultdict(int)
    for entry in filtered:
        by_target[entry['target']].append(entry)
        by_reason[entry['reason']] += 1

    for tname in sorted(by_target.keys()):
        items = by_target[tname]
        t_reasons: Dict[str, int] = defaultdict(int)
        for item in items:
            t_reasons[item['reason']] += 1
        reason_str = ', '.join(f"{r}: {c}" for r, c in sorted(t_reasons.items()))
        print(f"\n  {tname}  ({len(items)} rejected — {reason_str})")
        for item in items:
            date_s = item['acquired_date'] or '????-??-??'
            print(f"    [{date_s}] [{item['filter']:<4}] ({item['reason']:<12}) {item['filename']}")

    print("\n" + "-" * 70)
    overall_reasons = ', '.join(f"{r}: {c}" for r, c in sorted(by_reason.items()))
    print(f"  Total rejected: {len(filtered)} ({overall_reasons})")
    print("=" * 70)
    return 0


# ============================================================================
# LOCAL DEDUPLICATION & SYNC STATE
# ============================================================================

def load_sync_state(state_file: Path) -> Dict:
    """Load the local JSON sync log, returning an empty structure if absent."""
    if not state_file.exists():
        return {'version': 1, 'targets': {}}
    try:
        with open(state_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict) or 'targets' not in data:
            return {'version': 1, 'targets': {}}
        return data
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: Could not read sync log {state_file} ({exc}); starting fresh.")
        return {'version': 1, 'targets': {}}


def save_sync_state(state_file: Path, state: Dict) -> None:
    """Atomically write the local JSON sync log."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_file.with_suffix(state_file.suffix + '.tmp')
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp_path, state_file)


def index_local_fits(
    inbox_dir: Path,
    project_dirs: List[Path],
) -> Tuple[Dict[str, Set[int]], Dict[str, List[Tuple[int, str]]]]:
    """
    Index FITS files already present locally.

    Returns:
        inbox_index: mapping filename -> set of sizes found anywhere in Raw_Inbox
        projects_index: mapping filename -> list of (size, relative_path_str)
            found anywhere in AstroProjects / Projects
    """
    inbox_index: Dict[str, Set[int]] = defaultdict(set)
    projects_index: Dict[str, List[Tuple[int, str]]] = defaultdict(list)

    if inbox_dir.is_dir():
        for root, dirs, files in os.walk(inbox_dir):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for fname in files:
                if not is_fits_file(fname):
                    continue
                fpath = Path(root) / fname
                try:
                    inbox_index[fname].add(fpath.stat().st_size)
                except OSError:
                    continue

    for proj_dir in project_dirs:
        if not proj_dir.is_dir():
            continue
        for root, dirs, files in os.walk(proj_dir):
            # Avoid following symlinks (e.g., ANNUAL_MASTERS_INTERNAL)
            dirs[:] = [
                d for d in dirs
                if not d.startswith('.') and not (Path(root) / d).is_symlink()
            ]
            for fname in files:
                if not is_fits_file(fname):
                    continue
                fpath = Path(root) / fname
                try:
                    size = fpath.stat().st_size
                except OSError:
                    continue
                rel = fpath.relative_to(proj_dir).as_posix()
                projects_index[fname].append((size, rel))

    return inbox_index, projects_index


def is_already_local(
    file_info: Dict,
    dest_path: Path,
    target_key: str,
    target_patterns: List[re.Pattern],
    inbox_index: Dict[str, Set[int]],
    projects_index: Dict[str, List[Tuple[int, str]]],
    state: Dict,
    ignore_sync_log: bool = False,
) -> Optional[str]:
    """
    Determine whether a remote file is already present locally.

    Returns a short reason string if the file should be skipped, or None if it
    needs to be copied.
    """
    fname = file_info['filename']
    size = file_info['size']
    rel_key = file_info['remote_rel']
    frame_type = file_info['frame_type']  # 'LIGHT' or 'FLAT'

    # 1. Exact destination already exists in Raw_Inbox with matching size
    if dest_path.exists():
        try:
            if dest_path.stat().st_size == size:
                return 'exists_in_inbox'
        except OSError:
            pass

    # 2. Same filename + size already sitting anywhere in Raw_Inbox
    if size in inbox_index.get(fname, set()):
        return 'exists_in_inbox'

    # 3. Recorded in local sync log for this target with matching size
    if not ignore_sync_log:
        target_log = state.get('targets', {}).get(target_key, {})
        logged = target_log.get(rel_key)
        if logged and logged.get('size') == size:
            return 'in_sync_log'

    # 4. Already organized in AstroProjects / Projects
    proj_matches = projects_index.get(fname, [])
    if proj_matches:
        if frame_type == 'LIGHT':
            # A light sub belongs to one target; matching filename + size is definitive
            for proj_size, _ in proj_matches:
                if proj_size == size:
                    return 'exists_in_projects'
        else:
            # A flat may be shared across multiple targets from the same night.
            # Only treat it as already organized for THIS target if its project
            # directory path matches one of the requested target patterns.
            for proj_size, rel_path in proj_matches:
                if proj_size != size:
                    continue
                top_folder = rel_path.split('/', 1)[0]
                if any(p.search(top_folder) is not None for p in target_patterns):
                    return 'exists_in_projects'

    return None


# ============================================================================
# TRANSFER & MOUNTING
# ============================================================================

def try_mount_smb(smb_url: str, mount_point: Path) -> bool:
    """Attempt to mount the SMB share on macOS using `open`."""
    if mount_point.exists():
        return True
    print(f"Attempting to mount {smb_url} via macOS Finder...")
    try:
        subprocess.run(['open', smb_url], check=False)
    except OSError as exc:
        print(f"Warning: Could not launch mount helper: {exc}")
        return False

    # Wait briefly for macOS to mount the share
    import time
    for _ in range(15):
        if mount_point.exists():
            return True
        time.sleep(1)
    return mount_point.exists()


def copy_file_atomic(src: Path, dest: Path, expected_size: int) -> None:
    """
    Copy `src` to `dest` via a temporary `.part` file using 1 MB chunks.
    Verifies written byte count matches `expected_size` before renaming.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_name(dest.name + '.part')

    bytes_written = 0
    try:
        with open(src, 'rb') as fsrc, open(tmp_dest, 'wb') as fdst:
            while True:
                buf = fsrc.read(COPY_CHUNK_SIZE)
                if not buf:
                    break
                fdst.write(buf)
                bytes_written += len(buf)

        if bytes_written != expected_size:
            raise IOError(
                f"Size mismatch during copy of {src.name}: "
                f"expected {expected_size} bytes, copied {bytes_written} bytes"
            )

        # Preserve source timestamps
        shutil.copystat(src, tmp_dest)
        os.replace(tmp_dest, dest)
    except BaseException:
        # Clean up partial transfer on any error or Ctrl+C
        try:
            if tmp_dest.exists():
                tmp_dest.unlink()
        except OSError:
            pass
        raise


# ============================================================================
# CORE COMMANDS
# ============================================================================

def list_remote_targets(
    source_dir: Path,
    since: Optional[str] = None,
    until: Optional[str] = None,
    index_data: Optional[Dict] = None,
) -> None:
    """List discovered targets and session counts from remote index or live SMB scan."""
    target_sessions: Dict[str, Set[str]] = defaultdict(set)
    target_counts: Dict[str, int] = defaultdict(int)
    unparsed_count = 0

    if index_data is not None:
        raw_sessions = index_data.get('sessions', {})
        session_names = sorted(
            name for name in raw_sessions.keys()
            if SESSION_DATE_RE.match(name)
            and (not since or name >= since)
            and (not until or name <= until)
        )
        if not session_names:
            print(f"No dated sessions (YYYY-MM-DD) found in index matching filters.")
            return

        print(f"Reading {len(session_names)} session(s) from remote index...")
        for session_name in session_names:
            sess_obj = raw_sessions[session_name] or {}
            lights = _normalize_index_entries(
                sess_obj.get('lights'), source_dir, session_name, sess_obj.get('light_dir')
            )
            for f in lights:
                target = extract_nina_target(f['filename'])
                if target:
                    target_sessions[target].add(session_name)
                    target_counts[target] += 1
                else:
                    unparsed_count += 1
    else:
        sessions = discover_session_dirs(source_dir, since=since, until=until)
        if not sessions:
            print(f"No dated session folders (YYYY-MM-DD) found in {source_dir}")
            return

        print(f"Scanning {len(sessions)} session folder(s) in {source_dir}...")
        iterator = tqdm(sessions, desc="Scanning sessions") if TQDM_AVAILABLE else sessions
        for session_name, session_path in iterator:
            light_dir = find_case_insensitive_subdir(session_path, ('LIGHT', 'LIGHTS'))
            if not light_dir:
                continue
            for f in walk_fits_files(light_dir):
                target = extract_nina_target(f['filename'])
                if target:
                    target_sessions[target].add(session_name)
                    target_counts[target] += 1
                else:
                    unparsed_count += 1

    print("\n" + "=" * 70)
    print("DISCOVERED TARGETS IN NINA_SESSIONS")
    print("=" * 70)
    if not target_counts:
        print("No targets could be parsed from LIGHT filenames.")
    else:
        for target in sorted(target_counts.keys()):
            sess_list = sorted(target_sessions[target])
            date_range = (
                sess_list[0]
                if len(sess_list) == 1
                else f"{sess_list[0]} to {sess_list[-1]}"
            )
            print(
                f"  {target:<35} "
                f"{target_counts[target]:>5} lights  "
                f"({len(sess_list)} session(s): {date_range})"
            )
    if unparsed_count:
        print(f"\n  ({unparsed_count} LIGHT file(s) did not match standard NINA filename format)")
    print("=" * 70)


def normalize_exposure_label(raw: str) -> str:
    """
    Normalize an exposure string into a clean subfolder name matching standard
    dark library folders (e.g. '120.00s' -> '120s', '300' -> '300s', '3.63s' -> '3.63s').
    """
    cleaned = raw.strip().lower()
    if cleaned.endswith('s'):
        cleaned = cleaned[:-1]
    try:
        val = float(cleaned)
    except ValueError:
        return raw.strip()
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val))}s"
    return f"{val:g}s"


def extract_exposure_from_filename(filename: str) -> Optional[str]:
    """Extract normalized exposure duration label (e.g. '300s') from a NINA filename."""
    match = re.search(r'_(\d+(?:\.\d+)?)s(?:_|\.)', filename, re.IGNORECASE)
    if match:
        return normalize_exposure_label(match.group(1))
    return None


def _exposure_sort_key(exp_label: str) -> Tuple[int, float, str]:
    """Sort numeric exposure strings (e.g. '30s', '120s', '300s') numerically before 'unknown'."""
    if exp_label.endswith('s'):
        try:
            return (0, float(exp_label[:-1]), exp_label)
        except ValueError:
            pass
    return (1, 0.0, exp_label)


def list_remote_darks(
    source_dir: Path,
    since: Optional[str] = None,
    until: Optional[str] = None,
    index_data: Optional[Dict] = None,
) -> None:
    """List sessions containing DARK frames, counts, sizes, and exposure breakdowns."""
    # session_name -> {'dir_name': str, 'count': int, 'bytes': int, 'exposures': Dict[str, int]}
    dark_sessions: Dict[str, Dict] = {}
    overall_exposures: Dict[str, int] = defaultdict(int)
    total_darks = 0
    total_bytes = 0
    index_missing_darks_key = False

    if index_data is not None:
        raw_sessions = index_data.get('sessions', {})
        session_names = sorted(
            name for name in raw_sessions.keys()
            if SESSION_DATE_RE.match(name)
            and (not since or name >= since)
            and (not until or name <= until)
        )
        if not session_names:
            print("No dated sessions (YYYY-MM-DD) found in index matching filters.")
            return

        # Detect older index generated before DARK support was added
        if session_names and all(
            'darks' not in (raw_sessions[n] or {}) and 'dark_dir' not in (raw_sessions[n] or {})
            for n in session_names
        ):
            index_missing_darks_key = True

        print(f"Reading {len(session_names)} session(s) from remote index...")
        for session_name in session_names:
            sess_obj = raw_sessions[session_name] or {}
            dark_dir_name = sess_obj.get('dark_dir')
            darks = _normalize_index_entries(
                sess_obj.get('darks'), source_dir, session_name, dark_dir_name
            )
            if not darks:
                continue
            exp_counts: Dict[str, int] = defaultdict(int)
            sess_bytes = 0
            for f in darks:
                exp = extract_exposure_from_filename(f['filename']) or 'unknown'
                exp_counts[exp] += 1
                overall_exposures[exp] += 1
                sess_bytes += f['size']
            dark_sessions[session_name] = {
                'dir_name': dark_dir_name or 'DARK',
                'count': len(darks),
                'bytes': sess_bytes,
                'exposures': exp_counts,
            }
            total_darks += len(darks)
            total_bytes += sess_bytes
    else:
        sessions = discover_session_dirs(source_dir, since=since, until=until)
        if not sessions:
            print(f"No dated session folders (YYYY-MM-DD) found in {source_dir}")
            return

        print(f"Scanning {len(sessions)} session folder(s) in {source_dir}...")
        iterator = tqdm(sessions, desc="Scanning darks") if TQDM_AVAILABLE else sessions
        for session_name, session_path in iterator:
            dark_dir = find_case_insensitive_subdir(session_path, ('DARK', 'DARKS'))
            if not dark_dir:
                continue
            darks = walk_fits_files(dark_dir)
            if not darks:
                continue
            exp_counts: Dict[str, int] = defaultdict(int)
            sess_bytes = 0
            for f in darks:
                exp = extract_exposure_from_filename(f['filename']) or 'unknown'
                exp_counts[exp] += 1
                overall_exposures[exp] += 1
                sess_bytes += f['size']
            dark_sessions[session_name] = {
                'dir_name': dark_dir.name,
                'count': len(darks),
                'bytes': sess_bytes,
                'exposures': exp_counts,
            }
            total_darks += len(darks)
            total_bytes += sess_bytes

    print("\n" + "=" * 70)
    print("DISCOVERED DARKS IN NINA_SESSIONS")
    print("=" * 70)
    if index_missing_darks_key:
        print(
            "Warning: Remote nina_index.yaml was generated before DARK indexing was added.\n"
            "         Re-run build_nina_index.ps1 on the remote rig (or pass --no-index)."
        )
    elif not dark_sessions:
        print("No DARK frames found in any session.")
    else:
        for sess_name in sorted(dark_sessions.keys()):
            info = dark_sessions[sess_name]
            exp_summary = ', '.join(
                f"{exp}: {info['exposures'][exp]}"
                for exp in sorted(info['exposures'].keys(), key=_exposure_sort_key)
            )
            print(
                f"  {sess_name}/{info['dir_name']:<6} "
                f"{info['count']:>4} dark(s)  ({format_bytes(info['bytes']):>9})  "
                f"[{exp_summary}]"
            )
        print("-" * 70)
        overall_str = ', '.join(
            f"{exp}: {overall_exposures[exp]}"
            for exp in sorted(overall_exposures.keys(), key=_exposure_sort_key)
        )
        print(f"  Total: {total_darks} dark(s) ({format_bytes(total_bytes)}) across {len(dark_sessions)} session(s)")
        print(f"  Exposures: {overall_str}")
    print("=" * 70)


def run_sync_darks(args: argparse.Namespace, index_data: Optional[Dict] = None) -> int:
    """
    Incrementally copy DARK frames from remote NINA_SESSIONS into the local
    darks library organized by exposure subfolder (e.g. 10s, 120s, 300s, 600s).
    """
    source_dir = Path(args.source)
    darks_dest = Path(args.darks_dest)
    state_file = Path(args.state_file)
    exposure_filter: Optional[Set[str]] = (
        {normalize_exposure_label(e) for e in args.exposure}
        if args.exposure
        else None
    )

    print("=" * 70)
    print("STARFRONT REMOTE DARKS SYNC")
    print("=" * 70)
    print(f"Source:        {source_dir}")
    print(f"Destination:   {darks_dest}/<exposure>/")
    print(f"Exposures:     {', '.join(sorted(exposure_filter, key=_exposure_sort_key)) if exposure_filter else 'All'}")
    print(f"Discovery:     {'Remote index (nina_index.yaml)' if index_data is not None else 'Live SMB scan'}")
    if args.since or args.until:
        print(f"Date Filter:   {args.since or '*'} to {args.until or '*'}")
    if args.dry_run:
        print("Mode:          DRY RUN (no files will be copied)")
    elif args.force:
        print("Mode:          FORCE (re-copying even if already local/logged)")
    print("=" * 70)
    print()

    candidates: List[Dict] = []
    matched_sessions: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    empty_files_skipped = 0

    if index_data is not None:
        raw_sessions = index_data.get('sessions', {})
        session_names = sorted(
            name for name in raw_sessions.keys()
            if SESSION_DATE_RE.match(name)
            and (not args.since or name >= args.since)
            and (not args.until or name <= args.until)
        )
        if not session_names:
            print("No dated sessions (YYYY-MM-DD) found in index matching filters.")
            return 0

        if all(
            'darks' not in (raw_sessions[n] or {}) and 'dark_dir' not in (raw_sessions[n] or {})
            for n in session_names
        ):
            print(
                "Warning: Remote nina_index.yaml was generated before DARK indexing was added.\n"
                "         Re-run build_nina_index.ps1 on the remote rig (or pass --no-index)."
            )
            return 0

        print(f"Searching {len(session_names)} indexed session(s) for DARKs...")
        for session_name in session_names:
            sess_obj = raw_sessions[session_name] or {}
            darks = _normalize_index_entries(
                sess_obj.get('darks'), source_dir, session_name, sess_obj.get('dark_dir')
            )
            for f in darks:
                if f['size'] == 0:
                    empty_files_skipped += 1
                    continue
                exp_folder = extract_exposure_from_filename(f['filename']) or 'unknown'
                if exposure_filter and exp_folder not in exposure_filter:
                    continue
                f['session'] = session_name
                f['frame_type'] = 'DARK'
                f['exp_folder'] = exp_folder
                f['remote_rel'] = f"{session_name}/DARK/{f['rel_to_dir']}"
                candidates.append(f)
                matched_sessions[session_name][exp_folder] += 1
    else:
        sessions = discover_session_dirs(source_dir, since=args.since, until=args.until)
        if not sessions:
            print(f"No dated session folders (YYYY-MM-DD) found in {source_dir}")
            return 0

        print(f"Scanning {len(sessions)} remote session folder(s) for DARKs...")
        session_iter = tqdm(sessions, desc="Scanning darks") if TQDM_AVAILABLE else sessions
        for session_name, session_path in session_iter:
            dark_dir = find_case_insensitive_subdir(session_path, ('DARK', 'DARKS'))
            if not dark_dir:
                continue
            for f in walk_fits_files(dark_dir):
                if f['size'] == 0:
                    empty_files_skipped += 1
                    continue
                exp_folder = extract_exposure_from_filename(f['filename']) or 'unknown'
                if exposure_filter and exp_folder not in exposure_filter:
                    continue
                f['session'] = session_name
                f['frame_type'] = 'DARK'
                f['exp_folder'] = exp_folder
                f['remote_rel'] = f"{session_name}/DARK/{f['rel_to_dir']}"
                candidates.append(f)
                matched_sessions[session_name][exp_folder] += 1

    if not candidates:
        print("\nNo matching DARK frames found.")
        return 0

    print(f"\nFound DARKs in {len(matched_sessions)} session(s):")
    for sess_name in sorted(matched_sessions.keys()):
        exp_counts = matched_sessions[sess_name]
        exp_str = ', '.join(
            f"{exp}: {exp_counts[exp]}"
            for exp in sorted(exp_counts.keys(), key=_exposure_sort_key)
        )
        print(f"  - {sess_name}: {sum(exp_counts.values())} dark(s) [{exp_str}]")
    if empty_files_skipped:
        print(f"  (Skipped {empty_files_skipped} empty 0-byte remote file(s))")

    # Deduplicate against local darks library + sync log
    state = load_sync_state(state_file)
    darks_log_key = '__darks__'
    darks_log = state.get('targets', {}).get(darks_log_key, {})

    local_darks_index: Dict[str, Set[int]] = defaultdict(set)
    if not args.force and darks_dest.is_dir():
        print(f"\nChecking local darks library ({darks_dest}) and sync log...")
        local_darks_index, _ = index_local_fits(darks_dest, [])

    to_copy: List[Tuple[Dict, Path]] = []
    skip_reasons: Dict[str, int] = defaultdict(int)

    for f in candidates:
        dest_path = darks_dest / f['exp_folder'] / f['filename']
        if not args.force:
            # 1. Exact destination or same filename + size anywhere in local darks library
            if dest_path.exists():
                try:
                    if dest_path.stat().st_size == f['size']:
                        skip_reasons['exists_locally'] += 1
                        continue
                except OSError:
                    pass
            if f['size'] in local_darks_index.get(f['filename'], set()):
                skip_reasons['exists_locally'] += 1
                continue
            # 2. Recorded in local sync log
            if not args.ignore_sync_log:
                logged = darks_log.get(f['remote_rel'])
                if logged and logged.get('size') == f['size']:
                    skip_reasons['in_sync_log'] += 1
                    continue

        to_copy.append((f, dest_path))

    total_copy_bytes = sum(f['size'] for f, _ in to_copy)
    by_exp: Dict[str, int] = defaultdict(int)
    for f, _ in to_copy:
        by_exp[f['exp_folder']] += 1

    print("\n" + "-" * 70)
    exp_breakdown = ', '.join(
        f"{exp}: {by_exp[exp]}"
        for exp in sorted(by_exp.keys(), key=_exposure_sort_key)
    )
    print(
        f"New darks to copy: {len(to_copy)} ({format_bytes(total_copy_bytes)})"
        + (f" [{exp_breakdown}]" if exp_breakdown else "")
    )
    if skip_reasons:
        total_skipped = sum(skip_reasons.values())
        breakdown = ', '.join(f"{k}: {v}" for k, v in sorted(skip_reasons.items()))
        print(f"Already local:     {total_skipped} ({breakdown})")
    print("-" * 70)

    if not to_copy:
        print("\nAll darks are already up to date locally.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] Dark frames that would be copied:")
        for f, dest_path in to_copy[:30]:
            print(f"  [{f['exp_folder']:<5}] {f['remote_rel']} ({format_bytes(f['size'])})")
            print(f"          -> {dest_path}")
        if len(to_copy) > 30:
            print(f"  ... and {len(to_copy) - 30} more file(s)")
        print("\n[DRY RUN] No files were copied. Remove --dry-run to execute.")
        return 0

    if not darks_dest.exists():
        try:
            darks_dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"Error: Cannot create darks destination directory {darks_dest}: {exc}")
            return 1

    copied_count = 0
    copied_bytes = 0
    errors = 0
    state.setdefault('targets', {}).setdefault(darks_log_key, {})

    pbar = (
        tqdm(total=total_copy_bytes, unit='B', unit_scale=True, unit_divisor=1024, desc="Copying darks")
        if TQDM_AVAILABLE
        else None
    )

    try:
        for idx, (f, dest_path) in enumerate(to_copy, start=1):
            if pbar is not None:
                pbar.set_postfix_str(f"{idx}/{len(to_copy)} {f['exp_folder']} {f['filename'][:24]}")
            else:
                print(f"  [{idx}/{len(to_copy)}] Copying {f['remote_rel']} -> {f['exp_folder']}/ ({format_bytes(f['size'])})...")

            try:
                copy_file_atomic(f['path'], dest_path, expected_size=f['size'])
                copied_count += 1
                copied_bytes += f['size']
                state['targets'][darks_log_key][f['remote_rel']] = {
                    'filename': f['filename'],
                    'size': f['size'],
                    'session': f['session'],
                    'frame_type': 'DARK',
                    'exp_folder': f['exp_folder'],
                    'dest_path': str(dest_path),
                    'synced_at': datetime.now(timezone.utc).isoformat(),
                }
                if pbar is not None:
                    pbar.update(f['size'])
            except Exception as exc:
                errors += 1
                msg = f"Error copying {f['remote_rel']}: {exc}"
                if pbar is not None:
                    pbar.write(msg)
                else:
                    print(f"  {msg}")
    except KeyboardInterrupt:
        print("\n\nInterrupted by user! Saving progress for completed files...")
    finally:
        if pbar is not None:
            pbar.close()
        if copied_count > 0:
            try:
                save_sync_state(state_file, state)
            except OSError as exc:
                print(f"Warning: Could not save sync log {state_file}: {exc}")

    print("\n" + "=" * 70)
    print("DARKS SYNC SUMMARY")
    print("=" * 70)
    print(f"Copied:        {copied_count} file(s) ({format_bytes(copied_bytes)})")
    if skip_reasons:
        print(f"Skipped:       {sum(skip_reasons.values())} file(s) (already local)")
    if errors:
        print(f"Errors:        {errors} file(s)")
    print(f"Destination:   {darks_dest}")
    print(f"Sync Log:      {state_file}")
    print("=" * 70)

    return 1 if errors else 0


def build_dest_path(
    dest_dir: Path,
    dest_subdir: Optional[str],
    session_name: str,
    frame_type: str,
    rel_to_dir: str,
    preserve_structure: bool,
) -> Path:
    """Compute the destination path inside Raw_Inbox."""
    if not preserve_structure:
        return dest_dir / Path(rel_to_dir).name
    base = dest_dir / dest_subdir if dest_subdir else dest_dir
    return base / session_name / frame_type / Path(rel_to_dir)


def run_sync(args: argparse.Namespace, index_data: Optional[Dict] = None) -> int:
    """Execute the Starfront sync workflow."""
    source_dir = Path(args.source)
    dest_dir = Path(args.dest)
    project_dirs = [Path(p) for p in args.projects_dir]
    state_file = Path(args.state_file)
    preserve_structure = not args.no_preserve_structure
    dest_subdir = '' if args.no_preserve_structure else args.dest_subdir

    # Compile target matchers
    targets: List[str] = args.target
    patterns = [build_target_pattern(t, match_mode=args.match_mode) for t in targets]
    # Canonical key for sync log (handles single or multiple targets deterministically)
    target_key = '+'.join(sorted(normalize_target_key(t) for t in targets))

    # Load Target Scheduler rejection list from schedulerdb.sqlite (unless --include-rejected)
    ts_db_path = None if args.include_rejected else resolve_ts_db_path(source_dir, args.ts_db)
    ts_rejected: Dict[str, Dict] = load_ts_rejected_images(ts_db_path) if ts_db_path else {}

    print("=" * 70)
    print("STARFRONT REMOTE SESSION SYNC")
    print("=" * 70)
    print(f"Source:        {source_dir}")
    print(f"Destination:   {dest_dir / dest_subdir if dest_subdir else dest_dir}")
    print(f"Target(s):     {', '.join(targets)}  (mode: {args.match_mode})")
    print(f"Include Flats: {'No' if args.no_flats else 'Yes (all flats from matching sessions)'}")
    print(f"Discovery:     {'Remote index (nina_index.yaml)' if index_data is not None else 'Live SMB scan'}")
    if args.include_rejected:
        print("TS Grading:    Including rejected frames (--include-rejected)")
    elif ts_db_path:
        print(f"TS Grading:    Skipping rejected frames via {ts_db_path.name} ({len(ts_rejected)} total rejected in DB)")
    if args.since or args.until:
        print(f"Date Filter:   {args.since or '*'} to {args.until or '*'}")
    if args.dry_run:
        print("Mode:          DRY RUN (no files will be copied)")
    elif args.force:
        print("Mode:          FORCE (re-copying even if already local/logged)")
    print("=" * 70)
    print()

    candidates: List[Dict] = []
    matched_sessions: Dict[str, Dict[str, int]] = {}
    empty_files_skipped = 0
    ts_rejected_skipped: Dict[str, int] = defaultdict(int)

    def _collect_session_candidates(
        session_name: str,
        matching_lights: List[Dict],
        session_flats: List[Dict],
    ) -> None:
        nonlocal empty_files_skipped
        kept_lights: List[Dict] = []
        for f in matching_lights:
            if f['size'] == 0:
                empty_files_skipped += 1
                continue
            rej_info = ts_rejected.get(f['filename'].lower())
            if rej_info is not None:
                ts_rejected_skipped[rej_info['reason']] += 1
                continue
            f['session'] = session_name
            f['frame_type'] = 'LIGHT'
            f['remote_rel'] = f"{session_name}/LIGHT/{f['rel_to_dir']}"
            kept_lights.append(f)

        if not kept_lights:
            return

        matched_sessions[session_name] = {'lights': len(kept_lights), 'flats': 0}
        candidates.extend(kept_lights)

        for f in session_flats:
            if f['size'] == 0:
                empty_files_skipped += 1
                continue
            f['session'] = session_name
            f['frame_type'] = 'FLAT'
            f['remote_rel'] = f"{session_name}/FLAT/{f['rel_to_dir']}"
            candidates.append(f)
            matched_sessions[session_name]['flats'] += 1

    if index_data is not None:
        # Fast path: filter directly from remote nina_index.yaml (zero SMB directory walks)
        raw_sessions = index_data.get('sessions', {})
        session_names = sorted(
            name for name in raw_sessions.keys()
            if SESSION_DATE_RE.match(name)
            and (not args.since or name >= args.since)
            and (not args.until or name <= args.until)
        )
        if not session_names:
            print("No dated sessions (YYYY-MM-DD) found in index matching filters.")
            return 0

        print(f"Searching {len(session_names)} indexed session(s)...")
        for session_name in session_names:
            sess_obj = raw_sessions[session_name] or {}
            session_lights = _normalize_index_entries(
                sess_obj.get('lights'), source_dir, session_name, sess_obj.get('light_dir')
            )
            matching_lights = [
                f for f in session_lights if matches_any_target(f['filename'], patterns)
            ]
            if not matching_lights:
                continue

            session_flats = (
                []
                if args.no_flats
                else _normalize_index_entries(
                    sess_obj.get('flats'), source_dir, session_name, sess_obj.get('flat_dir')
                )
            )
            _collect_session_candidates(session_name, matching_lights, session_flats)
    else:
        # Fallback path: live SMB directory walk
        sessions = discover_session_dirs(source_dir, since=args.since, until=args.until)
        if not sessions:
            print(f"No dated session folders (YYYY-MM-DD) found in {source_dir}")
            return 0

        print(f"Scanning {len(sessions)} remote session folder(s)...")
        session_iter = tqdm(sessions, desc="Scanning remote") if TQDM_AVAILABLE else sessions
        for session_name, session_path in session_iter:
            light_dir = find_case_insensitive_subdir(session_path, ('LIGHT', 'LIGHTS'))
            if not light_dir:
                continue

            session_lights = walk_fits_files(light_dir)
            matching_lights = [
                f for f in session_lights if matches_any_target(f['filename'], patterns)
            ]
            if not matching_lights:
                continue

            session_flats: List[Dict] = []
            if not args.no_flats:
                flat_dir = find_case_insensitive_subdir(session_path, ('FLAT', 'FLATS'))
                if flat_dir:
                    session_flats = walk_fits_files(flat_dir)
            _collect_session_candidates(session_name, matching_lights, session_flats)

    if not candidates:
        if ts_rejected_skipped:
            rej_total = sum(ts_rejected_skipped.values())
            rej_str = ', '.join(f"{r}: {c}" for r, c in sorted(ts_rejected_skipped.items()))
            print(f"\nAll {rej_total} matching LIGHT file(s) were rejected by Target Scheduler ({rej_str}).")
            print("Pass --include-rejected if you want to copy them anyway.")
        else:
            print(f"\nNo matching LIGHT files found for target(s): {', '.join(targets)}")
        return 0

    print(f"\nMatched {len(matched_sessions)} session(s):")
    for sess_name, counts in sorted(matched_sessions.items()):
        print(f"  - {sess_name}: {counts['lights']} light(s), {counts['flats']} flat(s)")
    if ts_rejected_skipped:
        rej_total = sum(ts_rejected_skipped.values())
        rej_str = ', '.join(f"{r}: {c}" for r, c in sorted(ts_rejected_skipped.items()))
        print(f"  (Skipped {rej_total} Target Scheduler rejected light(s): {rej_str})")
    if empty_files_skipped:
        print(f"  (Skipped {empty_files_skipped} empty 0-byte remote file(s))")

    # Step 3: Index local files and load sync log for deduplication
    state = load_sync_state(state_file)
    if args.force:
        inbox_index, projects_index = defaultdict(set), defaultdict(list)
    else:
        print("\nChecking local Raw_Inbox, project folders, and sync log...")
        inbox_index, projects_index = index_local_fits(dest_dir, project_dirs)

    to_copy: List[Tuple[Dict, Path]] = []
    skip_reasons: Dict[str, int] = defaultdict(int)

    for f in candidates:
        dest_path = build_dest_path(
            dest_dir=dest_dir,
            dest_subdir=dest_subdir,
            session_name=f['session'],
            frame_type=f['frame_type'],
            rel_to_dir=f['rel_to_dir'],
            preserve_structure=preserve_structure,
        )
        if not args.force:
            reason = is_already_local(
                file_info=f,
                dest_path=dest_path,
                target_key=target_key,
                target_patterns=patterns,
                inbox_index=inbox_index,
                projects_index=projects_index,
                state=state,
                ignore_sync_log=args.ignore_sync_log,
            )
            if reason:
                skip_reasons[reason] += 1
                continue
        to_copy.append((f, dest_path))

    total_copy_bytes = sum(f['size'] for f, _ in to_copy)
    lights_to_copy = sum(1 for f, _ in to_copy if f['frame_type'] == 'LIGHT')
    flats_to_copy = sum(1 for f, _ in to_copy if f['frame_type'] == 'FLAT')

    print("\n" + "-" * 70)
    print(f"New files to copy: {len(to_copy)} ({lights_to_copy} lights, {flats_to_copy} flats, {format_bytes(total_copy_bytes)})")
    if skip_reasons:
        total_skipped = sum(skip_reasons.values())
        breakdown = ', '.join(f"{k}: {v}" for k, v in sorted(skip_reasons.items()))
        print(f"Already local:     {total_skipped} ({breakdown})")
    print("-" * 70)

    if not to_copy:
        print("\nEverything is already up to date locally.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] Files that would be copied:")
        for f, dest_path in to_copy[:30]:
            print(f"  [{f['frame_type']:<5}] {f['remote_rel']} ({format_bytes(f['size'])})")
            print(f"          -> {dest_path}")
        if len(to_copy) > 30:
            print(f"  ... and {len(to_copy) - 30} more file(s)")
        print("\n[DRY RUN] No files were copied. Remove --dry-run to execute.")
        return 0

    # Verify destination parent exists before transferring
    if not dest_dir.exists():
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"Error: Cannot create destination directory {dest_dir}: {exc}")
            return 1

    # Step 4: Copy files atomically and record progress in sync log
    copied_count = 0
    copied_bytes = 0
    errors = 0
    state.setdefault('targets', {}).setdefault(target_key, {})

    pbar = (
        tqdm(total=total_copy_bytes, unit='B', unit_scale=True, unit_divisor=1024, desc="Copying")
        if TQDM_AVAILABLE
        else None
    )

    try:
        for idx, (f, dest_path) in enumerate(to_copy, start=1):
            if pbar is not None:
                pbar.set_postfix_str(f"{idx}/{len(to_copy)} {f['filename'][:28]}")
            else:
                print(f"  [{idx}/{len(to_copy)}] Copying {f['remote_rel']} ({format_bytes(f['size'])})...")

            try:
                copy_file_atomic(f['path'], dest_path, expected_size=f['size'])
                copied_count += 1
                copied_bytes += f['size']
                state['targets'][target_key][f['remote_rel']] = {
                    'filename': f['filename'],
                    'size': f['size'],
                    'session': f['session'],
                    'frame_type': f['frame_type'],
                    'dest_path': str(dest_path),
                    'synced_at': datetime.now(timezone.utc).isoformat(),
                }
                if pbar is not None:
                    pbar.update(f['size'])
            except Exception as exc:
                errors += 1
                msg = f"Error copying {f['remote_rel']}: {exc}"
                if pbar is not None:
                    pbar.write(msg)
                else:
                    print(f"  {msg}")
    except KeyboardInterrupt:
        print("\n\nInterrupted by user! Saving progress for completed files...")
    finally:
        if pbar is not None:
            pbar.close()
        if copied_count > 0:
            try:
                save_sync_state(state_file, state)
            except OSError as exc:
                print(f"Warning: Could not save sync log {state_file}: {exc}")

    print("\n" + "=" * 70)
    print("SYNC SUMMARY")
    print("=" * 70)
    print(f"Copied:        {copied_count} file(s) ({format_bytes(copied_bytes)})")
    if skip_reasons:
        print(f"Skipped:       {sum(skip_reasons.values())} file(s) (already local)")
    if errors:
        print(f"Errors:        {errors} file(s)")
    print(f"Destination:   {dest_dir / dest_subdir if dest_subdir else dest_dir}")
    print(f"Sync Log:      {state_file}")
    print("=" * 70)
    if copied_count > 0:
        print("\nNext step: Run organize_astro_sessions.py --dry-run (or import_astro.sh)")

    return 1 if errors else 0


def is_verified_on_local_disk(
    file_info: Dict,
    target_patterns: List[re.Pattern],
    inbox_index: Dict[str, Set[int]],
    projects_index: Dict[str, List[Tuple[int, str]]],
) -> Optional[str]:
    """
    Verify that a remote file genuinely exists on local disk (Raw_Inbox or
    AstroProjects/Projects) with matching filename and exact byte size.
    Never relies on the JSON sync log alone before deleting remote data.

    Returns the local location label ('Raw_Inbox' or 'Projects') if verified,
    otherwise None.
    """
    fname = file_info['filename']
    size = file_info['size']
    frame_type = file_info['frame_type']

    if size in inbox_index.get(fname, set()):
        return 'Raw_Inbox'

    proj_matches = projects_index.get(fname, [])
    if proj_matches:
        if frame_type == 'LIGHT':
            for proj_size, _ in proj_matches:
                if proj_size == size:
                    return 'Projects'
        else:
            for proj_size, rel_path in proj_matches:
                if proj_size != size:
                    continue
                top_folder = rel_path.split('/', 1)[0]
                if any(p.search(top_folder) is not None for p in target_patterns):
                    return 'Projects'

    return None


def _prune_empty_remote_dirs(dirs: Set[Path], stop_at: Path) -> int:
    """Remove completely empty subdirectories up to (but never including) `stop_at`."""
    removed = 0
    stop_resolved = stop_at.resolve()
    # Walk deepest paths first
    for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        current = d
        while True:
            try:
                if current.resolve() == stop_resolved or not current.is_dir():
                    break
                if any(current.iterdir()):
                    break
                current.rmdir()
                removed += 1
                current = current.parent
            except OSError:
                break
    return removed


def run_cleanup_remote(args: argparse.Namespace, index_data: Optional[Dict] = None) -> int:
    """
    Safely delete remote files for a target on NINA_Backup ONLY after verifying
    each file exists on local disk (Raw_Inbox or AstroProjects/Projects) with
    an exact filename + size match.

    Protects shared-session flats: if a session folder still contains LIGHT
    frames belonging to other targets, that session's remote FLATs are kept.
    """
    source_dir = Path(args.source)
    dest_dir = Path(args.dest)
    project_dirs = [Path(p) for p in args.projects_dir]
    targets: List[str] = args.target
    patterns = [build_target_pattern(t, match_mode=args.match_mode) for t in targets]

    print("=" * 70)
    print("STARFRONT REMOTE CLEANUP")
    print("=" * 70)
    print(f"Remote Source: {source_dir}")
    print(f"Target(s):     {', '.join(targets)}  (mode: {args.match_mode})")
    print(f"Include Flats: {'No (--no-flats)' if args.no_flats else 'Only from non-shared sessions'}")
    print(f"Discovery:     {'Remote index (nina_index.yaml)' if index_data is not None else 'Live SMB scan'}")
    if args.since or args.until:
        print(f"Date Filter:   {args.since or '*'} to {args.until or '*'}")
    if args.dry_run:
        print("Mode:          DRY RUN (no remote files will be deleted)")
    print("=" * 70)
    print()

    # Step 1: Discover matching lights, non-matching light counts, and flats per session
    session_records: List[Tuple[str, List[Dict], int, List[Dict]]] = []

    if index_data is not None:
        raw_sessions = index_data.get('sessions', {})
        session_names = sorted(
            name for name in raw_sessions.keys()
            if SESSION_DATE_RE.match(name)
            and (not args.since or name >= args.since)
            and (not args.until or name <= args.until)
        )
        print(f"Searching {len(session_names)} indexed session(s)...")
        for session_name in session_names:
            sess_obj = raw_sessions[session_name] or {}
            all_lights = _normalize_index_entries(
                sess_obj.get('lights'), source_dir, session_name, sess_obj.get('light_dir')
            )
            matching_lights = [f for f in all_lights if matches_any_target(f['filename'], patterns)]
            if not matching_lights:
                continue
            other_lights_count = len(all_lights) - len(matching_lights)
            session_flats = (
                []
                if args.no_flats
                else _normalize_index_entries(
                    sess_obj.get('flats'), source_dir, session_name, sess_obj.get('flat_dir')
                )
            )
            session_records.append((session_name, matching_lights, other_lights_count, session_flats))
    else:
        sessions = discover_session_dirs(source_dir, since=args.since, until=args.until)
        print(f"Scanning {len(sessions)} remote session folder(s)...")
        session_iter = tqdm(sessions, desc="Scanning remote") if TQDM_AVAILABLE else sessions
        for session_name, session_path in session_iter:
            light_dir = find_case_insensitive_subdir(session_path, ('LIGHT', 'LIGHTS'))
            if not light_dir:
                continue
            all_lights = walk_fits_files(light_dir)
            matching_lights = [f for f in all_lights if matches_any_target(f['filename'], patterns)]
            if not matching_lights:
                continue
            other_lights_count = len(all_lights) - len(matching_lights)
            session_flats: List[Dict] = []
            if not args.no_flats:
                flat_dir = find_case_insensitive_subdir(session_path, ('FLAT', 'FLATS'))
                if flat_dir:
                    session_flats = walk_fits_files(flat_dir)
            session_records.append((session_name, matching_lights, other_lights_count, session_flats))

    if not session_records:
        print(f"\nNo remote files found for target(s): {', '.join(targets)}")
        return 0

    # Step 2: Index actual local disk (Raw_Inbox + AstroProjects/Projects)
    print("\nVerifying local copies on disk (Raw_Inbox and project folders)...")
    inbox_index, projects_index = index_local_fits(dest_dir, project_dirs)

    to_delete: List[Tuple[Dict, str]] = []
    not_local: List[Dict] = []
    shared_flats_kept: Dict[str, int] = {}

    for session_name, matching_lights, other_lights_count, session_flats in session_records:
        for f in matching_lights:
            f['session'] = session_name
            f['frame_type'] = 'LIGHT'
            f['remote_rel'] = f"{session_name}/LIGHT/{f['rel_to_dir']}"
            loc = is_verified_on_local_disk(f, patterns, inbox_index, projects_index)
            if loc:
                to_delete.append((f, loc))
            else:
                not_local.append(f)

        if session_flats:
            if other_lights_count > 0:
                shared_flats_kept[session_name] = len(session_flats)
            else:
                for f in session_flats:
                    f['session'] = session_name
                    f['frame_type'] = 'FLAT'
                    f['remote_rel'] = f"{session_name}/FLAT/{f['rel_to_dir']}"
                    loc = is_verified_on_local_disk(f, patterns, inbox_index, projects_index)
                    if loc:
                        to_delete.append((f, loc))
                    else:
                        not_local.append(f)

    total_delete_bytes = sum(f['size'] for f, _ in to_delete)
    lights_to_delete = sum(1 for f, _ in to_delete if f['frame_type'] == 'LIGHT')
    flats_to_delete = sum(1 for f, _ in to_delete if f['frame_type'] == 'FLAT')

    print("\n" + "-" * 70)
    print(
        f"Verified local — eligible to delete: {len(to_delete)} file(s) "
        f"({lights_to_delete} lights, {flats_to_delete} flats, {format_bytes(total_delete_bytes)})"
    )
    if not_local:
        print(
            f"NOT found locally — kept safely:     {len(not_local)} file(s) "
            f"(sync first before cleaning up)"
        )
    if shared_flats_kept:
        kept_total = sum(shared_flats_kept.values())
        sess_list = ', '.join(sorted(shared_flats_kept.keys()))
        print(
            f"Shared-session flats — kept safely:  {kept_total} file(s) "
            f"(other targets exist in: {sess_list})"
        )
    print("-" * 70)

    if not_local:
        print("\nFiles NOT verified on local disk (will NOT be deleted):")
        for f in not_local[:10]:
            print(f"  [{f['frame_type']:<5}] {f['remote_rel']} ({format_bytes(f['size'])})")
        if len(not_local) > 10:
            print(f"  ... and {len(not_local) - 10} more unverified file(s)")

    if not to_delete:
        print("\nNo verified remote files eligible for deletion.")
        return 0

    if args.dry_run:
        print("\n[DRY RUN] Verified remote files that WOULD be deleted:")
        for f, loc in to_delete[:30]:
            print(f"  [{f['frame_type']:<5}] {f['remote_rel']} ({format_bytes(f['size'])})  [verified in {loc}]")
        if len(to_delete) > 30:
            print(f"  ... and {len(to_delete) - 30} more file(s)")
        print("\n[DRY RUN] No remote files were deleted. Remove --dry-run to execute.")
        return 0

    if not args.yes:
        print()
        prompt = (
            f"Type 'DELETE' to permanently delete {len(to_delete)} remote file(s) "
            f"({format_bytes(total_delete_bytes)}) from {source_dir}: "
        )
        try:
            reply = input(prompt).strip()
        except EOFError:
            reply = ''
        if reply != 'DELETE':
            print("Cancelled. No remote files were deleted.")
            return 0

    # Step 3: Delete verified remote files
    deleted_count = 0
    deleted_bytes = 0
    already_missing = 0
    size_mismatch = 0
    errors = 0
    touched_dirs: Set[Path] = set()

    iterator = tqdm(to_delete, desc="Deleting remote") if TQDM_AVAILABLE else to_delete
    for f, _ in iterator:
        rpath = f['path']
        try:
            if not rpath.exists():
                already_missing += 1
                continue
            remote_size = rpath.stat().st_size
            if remote_size != f['size']:
                size_mismatch += 1
                print(
                    f"Warning: Skipping {f['remote_rel']} — remote size changed "
                    f"({remote_size} vs indexed {f['size']})"
                )
                continue
            rpath.unlink()
            deleted_count += 1
            deleted_bytes += f['size']
            touched_dirs.add(rpath.parent)
        except OSError as exc:
            errors += 1
            print(f"Error deleting {f['remote_rel']}: {exc}")

    pruned_dirs = _prune_empty_remote_dirs(touched_dirs, stop_at=source_dir)

    print("\n" + "=" * 70)
    print("REMOTE CLEANUP SUMMARY")
    print("=" * 70)
    print(f"Deleted:          {deleted_count} file(s) ({format_bytes(deleted_bytes)} freed)")
    if pruned_dirs:
        print(f"Empty dirs pruned:{pruned_dirs}")
    if already_missing:
        print(f"Already removed:  {already_missing} file(s)")
    if size_mismatch:
        print(f"Size mismatch:    {size_mismatch} file(s) (skipped)")
    if not_local:
        print(f"Kept (not local): {len(not_local)} file(s)")
    if shared_flats_kept:
        print(f"Kept (shared):    {sum(shared_flats_kept.values())} flat(s)")
    if errors:
        print(f"Errors:           {errors} file(s)")
    print("=" * 70)
    if deleted_count > 0:
        print("\nReminder: Re-run build_nina_index.ps1 on the remote rig to refresh nina_index.yaml.")

    return 1 if errors else 0


# ============================================================================
# CLI ENTRY POINT
# ============================================================================

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='Incrementally copy matching Starfront NINA LIGHT and FLAT frames to Raw_Inbox.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # List all targets available on the remote NINA_Backup share
  %(prog)s --list-targets

  # List all sessions containing DARK frames and their exposure breakdowns
  %(prog)s --list-darks

  # List rejected subs recorded in Target Scheduler's schedulerdb.sqlite
  %(prog)s --list-rejected
  %(prog)s --list-rejected --target "NGC 1499"

  # Preview copying all remote DARK frames into exposure subfolders (10s, 120s, 300s, ...)
  %(prog)s --sync-darks --dry-run

  # Copy only 120s and 300s DARK frames
  %(prog)s --sync-darks --exposure 120s --exposure 300s

  # Preview copying all NGC 1499 frames (including panels) + matching session flats
  %(prog)s --target "NGC 1499" --dry-run

  # Copy only NGC 1499 Panel 2
  %(prog)s --target "NGC 1499 Panel 2"

  # Preview deleting remote NGC 1499 files that are already verified locally
  %(prog)s --cleanup-remote --target "NGC 1499" --dry-run

  # Delete verified remote NGC 1499 files (prompts for 'DELETE' confirmation)
  %(prog)s --cleanup-remote --target "NGC 1499"

  # Only inspect sessions from December 2026 onward
  %(prog)s --target "NGC 1499" --since 2026-12-01

  # Auto-mount the SMB share if not mounted yet, then sync
  %(prog)s --mount --target "NGC 1499"
        """,
    )

    parser.add_argument(
        '--target', '-t',
        action='append',
        help='Target name to match in LIGHT filenames (may be passed multiple times). '
             'Example: --target "NGC 1499"',
    )
    parser.add_argument(
        '--list-targets',
        action='store_true',
        help='Scan remote NINA_SESSIONS and list discovered targets and session dates.',
    )
    parser.add_argument(
        '--list-darks',
        action='store_true',
        help='List sessions containing DARK frames, counts, sizes, and exposure times.',
    )
    parser.add_argument(
        '--list-rejected',
        action='store_true',
        help='List images marked Rejected in Target Scheduler schedulerdb.sqlite '
             '(optionally filtered by --target, --since, --until).',
    )
    parser.add_argument(
        '--sync-darks',
        action='store_true',
        help='Incrementally copy DARK frames into exposure subfolders under --darks-dest '
             '(e.g. 10s, 15s, 30s, 60s, 120s, 180s, 300s, 600s).',
    )
    parser.add_argument(
        '--darks-dest',
        default=DEFAULT_CONFIG['darks_dest_dir'],
        help=f"Local darks library base directory for --sync-darks "
             f"(default: {DEFAULT_CONFIG['darks_dest_dir']})",
    )
    parser.add_argument(
        '--exposure', '-e',
        action='append',
        help='Filter DARK exposure duration(s) when using --sync-darks (may be passed '
             'multiple times, e.g. --exposure 120s --exposure 300s).',
    )
    parser.add_argument(
        '--ts-db',
        default=None,
        help=f"Path to Target Scheduler {DEFAULT_CONFIG['ts_db_filename']} "
             f"(default: <source>/../{DEFAULT_CONFIG['ts_db_filename']})",
    )
    parser.add_argument(
        '--include-rejected',
        action='store_true',
        help='Copy LIGHT frames even if marked Rejected in Target Scheduler schedulerdb.sqlite.',
    )
    parser.add_argument(
        '--cleanup-remote',
        action='store_true',
        help='Delete remote files on NINA_Backup for --target ONLY after verifying '
             'matching local copies exist on disk (use --dry-run first!).',
    )
    parser.add_argument(
        '--yes', '-y',
        action='store_true',
        help='Skip interactive confirmation prompt when using --cleanup-remote.',
    )
    parser.add_argument(
        '--source',
        default=DEFAULT_CONFIG['source_dir'],
        help=f"Remote NINA_SESSIONS directory (default: {DEFAULT_CONFIG['source_dir']})",
    )
    parser.add_argument(
        '--dest',
        default=DEFAULT_CONFIG['dest_dir'],
        help=f"Local Raw_Inbox destination directory (default: {DEFAULT_CONFIG['dest_dir']})",
    )
    parser.add_argument(
        '--dest-subdir',
        default=DEFAULT_CONFIG['dest_subdir'],
        help=f"Subfolder inside Raw_Inbox to keep Starfront sessions organized "
             f"(default: {DEFAULT_CONFIG['dest_subdir']})",
    )
    parser.add_argument(
        '--projects-dir',
        action='append',
        default=None,
        help='Local organized project directory to check for already-imported files '
             '(can be passed multiple times; defaults to AstroProjects and Projects on Main_4TB).',
    )
    parser.add_argument(
        '--state-file',
        default=DEFAULT_CONFIG['state_file'],
        help=f"JSON sync log path (default: {DEFAULT_CONFIG['state_file']})",
    )
    parser.add_argument(
        '--index-file',
        default=None,
        help=f"Path to remote nina_index.yaml (default: <source>/{DEFAULT_CONFIG['index_filename']})",
    )
    parser.add_argument(
        '--no-index',
        action='store_true',
        help='Ignore nina_index.yaml and force a live SMB directory walk.',
    )
    parser.add_argument(
        '--since',
        default=None,
        help='Only inspect session folders on or after YYYY-MM-DD.',
    )
    parser.add_argument(
        '--until',
        default=None,
        help='Only inspect session folders on or before YYYY-MM-DD.',
    )
    parser.add_argument(
        '--match-mode',
        choices=['smart', 'substring', 'regex'],
        default='smart',
        help='Target matching mode (default: smart = case-insensitive, flexible '
             'spaces/underscores, alphanumeric word boundaries).',
    )
    parser.add_argument(
        '--no-flats',
        action='store_true',
        help='Copy (or clean up) matching LIGHT frames only, skipping FLAT frames.',
    )
    parser.add_argument(
        '--no-preserve-structure',
        action='store_true',
        help='Copy files flat into Raw_Inbox instead of Raw_Inbox/Starfront/<YYYY-MM-DD>/(LIGHT|FLAT)/.',
    )
    parser.add_argument(
        '--ignore-sync-log',
        action='store_true',
        help='Ignore the JSON sync log (still checks Raw_Inbox and project folders on disk).',
    )
    parser.add_argument(
        '--force',
        action='store_true',
        help='Re-copy all matching files even if they already exist locally or in the sync log.',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Preview matching sessions and files without copying or deleting anything.',
    )
    parser.add_argument(
        '--mount',
        action='store_true',
        help=f"Attempt to mount {DEFAULT_CONFIG['smb_url']} if not already mounted.",
    )

    args = parser.parse_args(argv)

    if args.projects_dir is None:
        args.projects_dir = list(DEFAULT_CONFIG['project_dirs'])

    for label, value in (('--since', args.since), ('--until', args.until)):
        if value and not SESSION_DATE_RE.match(value):
            parser.error(f"{label} must be in YYYY-MM-DD format (got: {value})")

    active_modes = sum(
        bool(x)
        for x in (args.list_targets, args.list_darks, args.list_rejected, args.sync_darks, args.cleanup_remote)
    )
    if active_modes > 1:
        parser.error(
            "Use only one of --list-targets, --list-darks, --list-rejected, --sync-darks, or --cleanup-remote at a time."
        )

    if (
        not args.list_targets
        and not args.list_darks
        and not args.list_rejected
        and not args.sync_darks
        and not args.target
    ):
        parser.error(
            "Provide --target <name> (or use --list-targets / --list-darks / --list-rejected / --sync-darks)."
        )

    return args


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    source_dir = Path(args.source)

    # Allow offline listing with an explicit local --index-file or --ts-db even if SMB isn't mounted
    offline_index_list = (
        (args.list_targets or args.list_darks)
        and not args.no_index
        and args.index_file
        and Path(args.index_file).is_file()
    )
    offline_ts_db_list = (
        args.list_rejected
        and args.ts_db
        and Path(args.ts_db).is_file()
    )

    if not offline_index_list and not offline_ts_db_list and not source_dir.exists():
        if args.mount and args.source == DEFAULT_CONFIG['source_dir']:
            try_mount_smb(DEFAULT_CONFIG['smb_url'], Path(DEFAULT_CONFIG['volume_mount']))

        if not source_dir.exists():
            print(f"Error: Source directory not found: {source_dir}")
            if args.source == DEFAULT_CONFIG['source_dir']:
                print(
                    f"\nMake sure the SMB share is mounted:\n"
                    f"  open {DEFAULT_CONFIG['smb_url']}\n"
                    f"Or re-run with --mount."
                )
            return 1

    if args.list_rejected:
        ts_db_path = resolve_ts_db_path(source_dir, args.ts_db)
        return list_ts_rejected(
            ts_db_path,
            targets=args.target,
            match_mode=args.match_mode,
            since=args.since,
            until=args.until,
        )

    index_data = resolve_remote_index(source_dir, args.index_file, args.no_index)

    if args.list_targets:
        list_remote_targets(
            source_dir,
            since=args.since,
            until=args.until,
            index_data=index_data,
        )
        return 0

    if args.list_darks:
        list_remote_darks(
            source_dir,
            since=args.since,
            until=args.until,
            index_data=index_data,
        )
        return 0

    if args.sync_darks:
        return run_sync_darks(args, index_data=index_data)

    if args.cleanup_remote:
        return run_cleanup_remote(args, index_data=index_data)

    return run_sync(args, index_data=index_data)


if __name__ == '__main__':
    sys.exit(main())
