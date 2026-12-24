# Directory Structure Restructure & Multi-Run Support

## Implementation Decisions (Confirmed)

1. ✅ **Session Conflicts**: Skip with warning (safest approach)
2. ✅ **Focal Length Fallback**: Use "Unknown_FL" if not detected
3. ✅ **Masters Symlink**: Place in focal length directory
4. ✅ **Migration**: No migration script (manual migration if needed)

## Overview

Redesign the directory structure to support:
1. Multiple imaging runs for the same target
2. Better organization by camera and focal length
3. Appending new sessions without overwriting existing data

## Current vs. New Structure

### Current Structure
```
/Volumes/Main_4TB/Projects/
└── M31_ASI2600MM_Pro/
    ├── Lights/
    │   └── SESSION_2026-02-07/
    │       └── H/
    │           └── 300.0s/
    └── Flats/
        └── SESSION_2026-02-07/
            └── H/
```

**Problems**:
- Target and camera mixed in single directory name
- No focal length organization
- Multiple runs would require separate project directories
- Hard to manage data from different focal lengths

### New Structure
```
/Volumes/Main_4TB/AstroProjects/
└── NGC7000/                    # TARGET
    └── ASI2600MM_Pro/          # CAMERA
        └── 600mm/              # FOCAL_LENGTH
            ├── Lights/
            │   ├── SESSION_2026-02-07/
            │   │   └── H/
            │   │       └── 300s/
            │   ├── SESSION_2026-02-08/
            │   │   └── H/
            │   │       └── 300s/
            │   └── SESSION_2026-03-15/  # NEW RUN (added later)
            │       └── H/
            │           └── 300s/
            └── Flats/
                ├── SESSION_2026-02-07/
                │   └── H/
                └── SESSION_2026-02-08/
                    └── H/
```

**Benefits**:
- Clear hierarchy: Target → Camera → Focal Length → Frame Type → Session
- Multiple runs automatically append new sessions
- Easy to manage different focal lengths for same target
- Better organization for long-term projects

## Multi-Run Support

### Use Case

**Run 1** (February 7-8, 2026):
- Shoot 50 H-alpha frames
- Process and stack
- Decide more data needed

**Run 2** (March 15-16, 2026):
- Shoot 50 more H-alpha frames
- Run script again
- **New sessions added** to existing structure
- All sessions available for stacking together

### Implementation Strategy

1. **Check for existing target directory**
   ```python
   target_dir = f"{base}/NGC7000/ASI2600MM_Pro/600mm"
   if os.path.exists(target_dir):
       print(f"✓ Found existing project: {target_dir}")
       print(f"  Appending new sessions...")
   else:
       print(f"✓ Creating new project: {target_dir}")
   ```

2. **Detect existing sessions**
   ```python
   existing_sessions = []
   lights_dir = os.path.join(target_dir, 'Lights')
   if os.path.exists(lights_dir):
       for item in os.listdir(lights_dir):
           if item.startswith('SESSION_'):
               existing_sessions.append(item)
   
   print(f"  Existing sessions: {len(existing_sessions)}")
   print(f"  New sessions: {len(new_sessions)}")
   ```

3. **Prevent overwriting**
   - Check if session already exists
   - If exists, skip or warn user
   - Only add new sessions

4. **Merge flats intelligently**
   - New flats can be matched to existing sessions
   - Existing flats remain in place
   - Symlinks updated as needed

## Focal Length Detection

### Sources

1. **FITS Headers**: `FOCALLEN`, `FOCAL`, `FOCALLENGTH`
2. **Fallback**: Use "Unknown_FL" if not found
3. **Override**: `--focal-length 600` command-line option

### Formatting

- Round to nearest mm: `600.5mm` → `600mm`
- Handle missing: `Unknown_FL`
- Directory name: `600mm`, `1000mm`, `Unknown_FL`

## Directory Path Construction

### New Path Format

```python
project_dir = os.path.join(
    external_base,           # /Volumes/Main_4TB/AstroProjects
    target_name,             # NGC7000
    rig_name,                # ASI2600MM_Pro
    focal_length             # 600mm
)

lights_dir = os.path.join(project_dir, 'Lights')
flats_dir = os.path.join(project_dir, 'Flats')

# Light frame path
light_path = os.path.join(
    lights_dir,              # .../Lights
    session_id,              # SESSION_2026-02-07
    filter_name,             # H
    f"{exposure}s"           # 300s
)

# Flat frame path
flat_path = os.path.join(
    flats_dir,               # .../Flats
    session_id,              # SESSION_2026-02-07
    filter_name              # H
)
```

### Example Paths

**Light Frame**:
```
/Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/600mm/Lights/SESSION_2026-02-07/H/300s/Light_NGC7000_...fit
```

**Flat Frame**:
```
/Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/600mm/Flats/SESSION_2026-02-07/H/Flat_...fit
```

**Symlinked Flat** (reused in another session):
```
/Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/600mm/Flats/SESSION_2026-02-08/H/Flat_...fit
  -> ../../SESSION_2026-02-07/H/Flat_...fit
```

## Multi-Run Workflow

### First Run

```bash
# February 7-8, 2026
python3 organize_astro_sessions.py --target NGC7000

# Output:
# ✓ Creating new project: /Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/600mm
# ✓ Added 2 new sessions: SESSION_2026-02-07, SESSION_2026-02-08
```

**Result**:
```
AstroProjects/NGC7000/ASI2600MM_Pro/600mm/
├── Lights/
│   ├── SESSION_2026-02-07/
│   └── SESSION_2026-02-08/
└── Flats/
    ├── SESSION_2026-02-07/
    └── SESSION_2026-02-08/
```

### Second Run (Same Target)

```bash
# March 15-16, 2026 (more data needed)
python3 organize_astro_sessions.py --target NGC7000

# Output:
# ✓ Found existing project: /Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/600mm
#   Existing sessions: 2 (SESSION_2026-02-07, SESSION_2026-02-08)
# ✓ Appending new sessions...
# ✓ Added 2 new sessions: SESSION_2026-03-15, SESSION_2026-03-16
```

**Result**:
```
AstroProjects/NGC7000/ASI2600MM_Pro/600mm/
├── Lights/
│   ├── SESSION_2026-02-07/  (from first run)
│   ├── SESSION_2026-02-08/  (from first run)
│   ├── SESSION_2026-03-15/  (NEW - second run)
│   └── SESSION_2026-03-16/  (NEW - second run)
└── Flats/
    ├── SESSION_2026-02-07/  (from first run)
    ├── SESSION_2026-02-08/  (from first run)
    ├── SESSION_2026-03-15/  (NEW - second run)
    └── SESSION_2026-03-16/  (NEW - second run)
```

### Third Run (Different Focal Length)

```bash
# April 1-2, 2026 (switched to 1000mm focal length)
python3 organize_astro_sessions.py --target NGC7000 --focal-length 1000

# Output:
# ✓ Creating new project: /Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/1000mm
# ✓ Added 2 new sessions: SESSION_2026-04-01, SESSION_2026-04-02
```

**Result**:
```
AstroProjects/NGC7000/ASI2600MM_Pro/
├── 600mm/                   (first & second runs)
│   ├── Lights/
│   │   ├── SESSION_2026-02-07/
│   │   ├── SESSION_2026-02-08/
│   │   ├── SESSION_2026-03-15/
│   │   └── SESSION_2026-03-16/
│   └── Flats/
└── 1000mm/                  (third run - NEW)
    ├── Lights/
    │   ├── SESSION_2026-04-01/
    │   └── SESSION_2026-04-02/
    └── Flats/
```

## Session Conflict Handling

### Scenario: Same Session Date in Multiple Runs

**Problem**: What if you image NGC7000 on Feb 7, then image M31 on Feb 7, then come back to NGC7000 on Feb 7 (different year)?

**Solution**: Sessions are date-based, so same date = same session

**Example**:
```bash
# Run 1: NGC7000 on 2026-02-07
python3 organize_astro_sessions.py --target NGC7000
# Creates: SESSION_2026-02-07

# Run 2: NGC7000 on 2027-02-07 (next year)
python3 organize_astro_sessions.py --target NGC7000
# Creates: SESSION_2027-02-07 (different date, no conflict)

# Run 3: NGC7000 on 2026-02-07 (same date, different files)
python3 organize_astro_sessions.py --target NGC7000
# Detects: SESSION_2026-02-07 already exists
# Options:
#   A. Skip (default): "Session SESSION_2026-02-07 already exists, skipping"
#   B. Merge: Add new files to existing session (with --merge flag)
#   C. Error: Abort with warning
```

**Recommendation**: Default to skip with warning, add `--merge` flag for advanced users

## PixInsight WBPP Compatibility

### WBPP Workflow

1. **Add Project Directory**:
   ```
   /Volumes/Main_4TB/AstroProjects/NGC7000/ASI2600MM_Pro/600mm
   ```

2. **WBPP Auto-Detects**:
   - Lights in `Lights/SESSION_*/FILTER/EXPOSURE/`
   - Flats in `Flats/SESSION_*/FILTER/`
   - Sessions via `SESSION_*` keyword

3. **Multi-Session Stacking**:
   - WBPP sees all sessions (Feb 7, Feb 8, Mar 15, Mar 16)
   - Can stack all together or individually
   - Flats matched per session automatically

### Benefits for WBPP

- **Clear organization**: Easy to select specific sessions
- **Focal length separation**: Different FL = different projects
- **Incremental processing**: Process new sessions as they're added
- **Flexible stacking**: Stack all sessions or subset

## Implementation Changes

### 1. Update `DEFAULT_CONFIG`

```python
DEFAULT_CONFIG = {
    'rig_name': 'ASI2600MM_Pro',
    'target_name': 'Unknown_Target',
    'focal_length': 'Unknown_FL',  # NEW
    'source_dir': '/Volumes/Main_4TB/AstroLibrary/Raw_Inbox',
    'external_base': '/Volumes/Main_4TB/AstroProjects',  # CHANGED
    'session_boundary_hour': 12,
}
```

### 2. Add Focal Length Detection

```python
def detect_focal_length_from_files(frames: List[Dict]) -> Optional[str]:
    """Auto-detect focal length from FITS metadata."""
    focal_lengths = {}
    for frame in frames:
        if frame.get('focal_length'):
            fl_rounded = int(round(frame['focal_length']))
            focal_lengths[fl_rounded] = focal_lengths.get(fl_rounded, 0) + 1
    
    if not focal_lengths:
        return None
    
    most_common_fl = max(focal_lengths.items(), key=lambda x: x[1])[0]
    return f"{most_common_fl}mm"
```

### 3. Update Path Construction

```python
# New project directory structure
project_dir = os.path.join(
    config['external_base'],
    config['target_name'],
    config['rig_name'],
    config['focal_length']
)

# Check for existing project
if os.path.exists(project_dir):
    print(f"✓ Found existing project: {project_dir}")
    existing_sessions = detect_existing_sessions(project_dir)
    print(f"  Existing sessions: {len(existing_sessions)}")
else:
    print(f"✓ Creating new project: {project_dir}")
```

### 4. Add Session Conflict Detection

```python
def detect_existing_sessions(project_dir: str) -> List[str]:
    """Detect existing sessions in project directory."""
    existing = []
    lights_dir = os.path.join(project_dir, 'Lights')
    if os.path.exists(lights_dir):
        for item in os.listdir(lights_dir):
            if item.startswith('SESSION_'):
                existing.append(item)
    return sorted(existing)

def check_session_conflicts(new_sessions: List[str], existing_sessions: List[str]) -> List[str]:
    """Check for session conflicts."""
    conflicts = []
    for new_session in new_sessions:
        if new_session in existing_sessions:
            conflicts.append(new_session)
    return conflicts
```

### 5. Update File Organization

```python
# Light frame path
target_dir = os.path.join(
    project_dir,
    'Lights',
    session_id,
    filter_name,
    f"{exposure}s"
)

# Flat frame path
target_dir = os.path.join(
    project_dir,
    'Flats',
    session_id,
    filter_name
)
```

## Command-Line Options

### New Options

```bash
--focal-length FOCAL    Override focal length (e.g., --focal-length 600)
--merge                 Merge new files into existing sessions (default: skip)
```

### Updated Help

```
python3 organize_astro_sessions.py --help

Options:
  --target TARGET         Target name (default: auto-detect)
  --rig RIG              Rig/camera name (default: auto-detect)
  --focal-length FOCAL   Focal length in mm (default: auto-detect)
  --source DIR           Source directory (default: Raw_Inbox)
  --output DIR           Output base directory (default: AstroProjects)
  --merge                Merge into existing sessions (default: skip conflicts)
  --dry-run              Preview operations
  --copy                 Copy instead of move (testing)
```

## Testing Strategy

### Test Case 1: First Run
```bash
python3 organize_astro_sessions.py --target NGC7000 --dry-run
# Expected: Create new project structure
```

### Test Case 2: Second Run (Append)
```bash
# After first run completes
python3 organize_astro_sessions.py --target NGC7000 --dry-run
# Expected: Detect existing project, append new sessions
```

### Test Case 3: Session Conflict
```bash
# Process same date twice
python3 organize_astro_sessions.py --target NGC7000 --dry-run
# Expected: Warn about conflicts, skip by default
```

### Test Case 4: Different Focal Length
```bash
python3 organize_astro_sessions.py --target NGC7000 --focal-length 1000 --dry-run
# Expected: Create new focal length directory
```

## Migration from Old Structure

### Option 1: Manual Migration

Users can manually move existing data:
```bash
# Old: /Volumes/Main_4TB/Projects/M31_ASI2600MM_Pro/
# New: /Volumes/Main_4TB/AstroProjects/M31/ASI2600MM_Pro/600mm/
```

### Option 2: Migration Script

Create `migrate_to_new_structure.py`:
- Detect old project directories
- Extract target, rig from directory name
- Prompt for focal length
- Move to new structure

## Summary

### Key Changes

1. ✅ **New directory structure**: TARGET/CAMERA/FOCALLENGTH/LIGHTS|FLATS/SESSION/FILTER/EXPOSURE
2. ✅ **Multi-run support**: Append new sessions to existing projects
3. ✅ **Focal length organization**: Separate data by focal length
4. ✅ **Destination change**: `/Volumes/Main_4TB/AstroProjects`
5. ✅ **Session conflict detection**: Prevent overwriting existing data
6. ✅ **PixInsight WBPP compatible**: Maintains expected structure

### Benefits

- **Long-term projects**: Easy to add data over multiple nights/months
- **Better organization**: Clear hierarchy by target, camera, focal length
- **Flexible**: Different focal lengths for same target
- **Safe**: Prevents accidental overwrites
- **WBPP-friendly**: Works seamlessly with PixInsight workflow

---

**Status**: Ready for implementation
**Next Step**: Switch to Code mode to implement changes
