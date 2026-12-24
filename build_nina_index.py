#!/usr/bin/env python3
"""
build_nina_index.py

Cross-platform (Linux / macOS / Windows / NAS) companion to build_nina_index.ps1.
Scans dated session folders (YYYY-MM-DD) inside NINA_SESSIONS on the remote host
and writes a human-readable nina_index.yaml manifest so sync_starfront.py can list
and match files in a single SMB read instead of walking the share over Tailscale.

Requires Python 3 standard library only (zero external dependencies).
"""

import argparse
import json
import os
import re
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

FITS_EXTENSIONS = {'.fits', '.fit', '.fts'}
SESSION_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def yaml_str(value: Optional[str]) -> str:
    """Format a string (or None) as a safely escaped YAML double-quoted scalar."""
    if value is None:
        return 'null'
    # json.dumps produces a valid YAML 1.2 double-quoted string with proper escaping
    return json.dumps(value, ensure_ascii=False)


def is_fits_file(filename: str) -> bool:
    if filename.startswith('.'):
        return False
    return Path(filename).suffix.lower() in FITS_EXTENSIONS


def find_case_insensitive_subdir(parent: Path, candidates: Tuple[str, ...]) -> Optional[Path]:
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


def scan_fits_entries(base_dir: Optional[Path]) -> List[Dict]:
    entries: List[Dict] = []
    if not base_dir or not base_dir.is_dir():
        return entries

    for root, dirs, files in os.walk(base_dir):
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
                print(f"Warning: Could not stat {fpath}: {exc}", file=sys.stderr)
                continue
            rel = fpath.relative_to(base_dir).as_posix()
            entries.append({
                'rel': rel,
                'size': int(st.st_size),
                'mtime': int(st.st_mtime),
            })

    entries.sort(key=lambda item: item['rel'])
    return entries


def build_index(sessions_dir: Path, output_file: Path) -> Dict:
    start = time.monotonic()
    sessions_dir = sessions_dir.resolve()

    session_dirs: List[Tuple[str, Path]] = []
    with os.scandir(sessions_dir) as entries:
        for entry in entries:
            if entry.is_dir() and SESSION_DATE_RE.match(entry.name):
                session_dirs.append((entry.name, Path(entry.path)))
    session_dirs.sort(key=lambda item: item[0])

    generated_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    hostname = socket.gethostname()

    lines: List[str] = [
        'version: 1',
        f'generated_at: {yaml_str(generated_at)}',
        f'hostname: {yaml_str(hostname)}',
        f'root: {yaml_str(str(sessions_dir))}',
    ]

    sessions_map: Dict[str, Dict] = {}
    total_lights = 0
    total_flats = 0
    total_darks = 0

    if not session_dirs:
        lines.append('sessions: {}')
    else:
        lines.append('sessions:')
        for sess_name, sess_path in session_dirs:
            light_dir = find_case_insensitive_subdir(sess_path, ('LIGHT', 'LIGHTS'))
            flat_dir = find_case_insensitive_subdir(sess_path, ('FLAT', 'FLATS'))
            dark_dir = find_case_insensitive_subdir(sess_path, ('DARK', 'DARKS'))

            lights = scan_fits_entries(light_dir)
            flats = scan_fits_entries(flat_dir)
            darks = scan_fits_entries(dark_dir)

            total_lights += len(lights)
            total_flats += len(flats)
            total_darks += len(darks)

            light_dir_name = light_dir.name if light_dir else None
            flat_dir_name = flat_dir.name if flat_dir else None
            dark_dir_name = dark_dir.name if dark_dir else None

            sessions_map[sess_name] = {
                'light_dir': light_dir_name,
                'flat_dir': flat_dir_name,
                'dark_dir': dark_dir_name,
                'lights': lights,
                'flats': flats,
                'darks': darks,
            }

            lines.append(f'  {yaml_str(sess_name)}:')
            lines.append(f'    light_dir: {yaml_str(light_dir_name)}')
            lines.append(f'    flat_dir: {yaml_str(flat_dir_name)}')
            lines.append(f'    dark_dir: {yaml_str(dark_dir_name)}')

            if not lights:
                lines.append('    lights: []')
            else:
                lines.append('    lights:')
                for item in lights:
                    lines.append(
                        f"      - {{rel: {yaml_str(item['rel'])}, "
                        f"size: {item['size']}, mtime: {item['mtime']}}}"
                    )

            if not flats:
                lines.append('    flats: []')
            else:
                lines.append('    flats:')
                for item in flats:
                    lines.append(
                        f"      - {{rel: {yaml_str(item['rel'])}, "
                        f"size: {item['size']}, mtime: {item['mtime']}}}"
                    )

            if not darks:
                lines.append('    darks: []')
            else:
                lines.append('    darks:')
                for item in darks:
                    lines.append(
                        f"      - {{rel: {yaml_str(item['rel'])}, "
                        f"size: {item['size']}, mtime: {item['mtime']}}}"
                    )

    output_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = output_file.with_name(output_file.name + '.tmp')
    with open(tmp_file, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')
    os.replace(tmp_file, output_file)

    elapsed = time.monotonic() - start
    size_kb = output_file.stat().st_size / 1024.0
    print(
        f"Indexed {len(session_dirs)} session(s): "
        f"{total_lights} light(s), {total_flats} flat(s), {total_darks} dark(s) in {elapsed:.2f}s"
    )
    print(f"Wrote: {output_file} ({size_kb:.1f} KB)")

    return {
        'version': 1,
        'generated_at': generated_at,
        'hostname': hostname,
        'root': str(sessions_dir),
        'sessions': sessions_map,
    }


def auto_detect_sessions_dir() -> Path:
    cwd = Path.cwd()
    if (cwd / 'NINA_SESSIONS').is_dir():
        return cwd / 'NINA_SESSIONS'
    script_dir = Path(__file__).resolve().parent
    if (script_dir / 'NINA_SESSIONS').is_dir():
        return script_dir / 'NINA_SESSIONS'
    return cwd


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description='Build or update nina_index.yaml inside NINA_SESSIONS for fast remote sync.'
    )
    parser.add_argument(
        'sessions_dir',
        nargs='?',
        default=None,
        help='Path to NINA_SESSIONS directory (auto-detected if omitted).',
    )
    parser.add_argument(
        '--output', '-o',
        default=None,
        help='Output YAML path (default: <sessions_dir>/nina_index.yaml).',
    )
    args = parser.parse_args(argv)

    sessions_dir = Path(args.sessions_dir) if args.sessions_dir else auto_detect_sessions_dir()
    if not sessions_dir.is_dir():
        print(f"Error: NINA_SESSIONS directory not found: {sessions_dir}", file=sys.stderr)
        return 1

    output_file = Path(args.output) if args.output else (sessions_dir / 'nina_index.yaml')
    build_index(sessions_dir, output_file)
    return 0


if __name__ == '__main__':
    sys.exit(main())
