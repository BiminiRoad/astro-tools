# Quick Start Guide - Session Organizer

## TL;DR

```bash
# 1. Preview what will happen (ALWAYS DO THIS FIRST!)
python3 organize_astro_sessions.py --dry-run

# 2. If it looks good, run for real
python3 organize_astro_sessions.py

# 3. Open PixInsight WBPP and point to:
#    /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro
```

## What It Does

**Before:** Imaging sessions spanning midnight were split into separate folders
```
Lights/SESSION_2026-02-07/  (frames from 8 PM to 11:59 PM)
Lights/SESSION_2026-02-08/  (frames from 12 AM to 3 AM - SAME SESSION!)
```

**After:** Sessions grouped by 12:00 PM boundary
```
Lights/SESSION_2026-02-07/  (ALL frames from 8 PM Feb 7 to 11:59 AM Feb 8)
Lights/SESSION_2026-02-08/  (frames from 12 PM Feb 8 onward)
```

## Installation

```bash
# Optional but recommended
pip install astropy tqdm

# Make executable
chmod +x organize_astro_sessions.py
```

## Common Commands

```bash
# Different target
python3 organize_astro_sessions.py --target NGC7000 --dry-run

# Different rig
python3 organize_astro_sessions.py --rig ASI294MM_Pro --dry-run

# Custom session boundary (1 PM instead of noon)
python3 organize_astro_sessions.py --boundary-hour 13 --dry-run

# Keep JPEG files (default: delete them)
python3 organize_astro_sessions.py --keep-jpegs --dry-run

# Help
python3 organize_astro_sessions.py --help
```

## What Gets Created

```
/Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro/
├── Lights/
│   ├── SESSION_2026-02-07/
│   │   ├── H/300.0s/
│   │   ├── L/300.0s/
│   │   └── O/300.0s/
│   └── SESSION_2026-02-08/
│       └── H/300.0s/
├── Flats/
│   ├── SESSION_2026-02-07/
│   │   ├── H/
│   │   └── L/
│   └── UNMATCHED/  (flats with no matching light session)
│       └── S/
└── ANNUAL_MASTERS_INTERNAL -> (symlink to internal SSD)
```

## Troubleshooting

**"No FITS files found"**
- Check source path: `/Volumes/Main_4TB/AstroLibrary/Raw_Inbox`
- Verify files have `.fit` or `.fits` extension

**"astropy not available"**
- Script still works using filename parsing
- Install for full functionality: `pip install astropy`

**Many orphaned flats**
- Check that light frames exist for those dates
- Flats are matched to nearest session by time

## Full Documentation

See [`README_organize_sessions.md`](README_organize_sessions.md) for complete documentation.

## Design Documents

- [`plans/session_grouping_design.md`](plans/session_grouping_design.md) - Detailed algorithms and logic
- [`plans/implementation_summary.md`](plans/implementation_summary.md) - Implementation specification
