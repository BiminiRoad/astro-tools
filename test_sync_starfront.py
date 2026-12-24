#!/usr/bin/env python3
"""
Unit tests for sync_starfront.py covering:
- Smart target matching (mosaic panels, case-insensitivity, boundary safety)
- Matching session flat discovery
- Dry-run mode
- Incremental repeat runs (Raw_Inbox, AstroProjects/Projects, and sync log)
- Multi-target shared-session flat handling
- Date filtering (--since / --until), --list-targets, --force, and 0-byte skipping
"""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import build_nina_index as idx
import sync_starfront as sf


class TestSyncStarfront(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="starfront_test_"))
        self.remote = self.tmpdir / "NINA_Backup" / "NINA_SESSIONS"
        self.inbox = self.tmpdir / "Main_4TB" / "AstroLibrary" / "Raw_Inbox"
        self.astro_projects = self.tmpdir / "Main_4TB" / "AstroProjects"
        self.projects = self.tmpdir / "Main_4TB" / "Projects"
        self.state_file = self.tmpdir / "Main_4TB" / "AstroLibrary" / ".starfront_sync_log.json"

        self.remote.mkdir(parents=True)
        self.inbox.mkdir(parents=True)
        self.astro_projects.mkdir(parents=True)
        self.projects.mkdir(parents=True)

        # Session 1: 2026-12-22 — NGC 1499 Panel 1 + M42 + Flats + AppleDouble hidden file
        self._create_file(
            self.remote / "2026-12-22" / "LIGHT" / "2026-12-22_21-10-00_H_NGC 1499 Panel 1_0.00_300.00s_0001.fits",
            b"light-ngc1499-p1-1",
        )
        self._create_file(
            self.remote / "2026-12-22" / "LIGHT" / "._2026-12-22_21-10-00_H_NGC 1499 Panel 1_0.00_300.00s_0001.fits",
            b"appledouble",
        )
        self._create_file(
            self.remote / "2026-12-22" / "LIGHT" / "2026-12-22_23-00-00_L_M42_0.00_60.00s_0001.fits",
            b"light-m42-1",
        )
        self._create_file(
            self.remote / "2026-12-22" / "FLAT" / "2026-12-23_06-15-00_H_Flat_0.00_1.20s_0001.fits",
            b"flat-2026-12-22-h1",
        )
        self._create_file(
            self.remote / "2026-12-22" / "FLAT" / "2026-12-23_06-16-00_L_Flat_0.00_0.50s_0002.fits",
            b"flat-2026-12-22-l2",
        )

        # Session 2: 2026-12-23 — Unrelated target NGC 149 (must NOT match NGC 1499!)
        self._create_file(
            self.remote / "2026-12-23" / "LIGHT" / "2026-12-23_22-00-00_O_NGC 149_0.00_300.00s_0001.fits",
            b"light-ngc149-1",
        )
        self._create_file(
            self.remote / "2026-12-23" / "FLAT" / "2026-12-24_06-00-00_O_Flat_0.00_1.00s_0001.fits",
            b"flat-2026-12-23-o1",
        )

        # Session 3: 2026-12-24 — NGC 1499 Panel 2 + Flats + empty 0-byte file
        self._create_file(
            self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits",
            b"light-ngc1499-p2-24",
        )
        self._create_file(
            self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-35-00_S_NGC 1499 Panel 2_0.00_3.63s_0025.fits",
            b"",  # 0-byte file should be skipped
        )
        self._create_file(
            self.remote / "2026-12-24" / "FLAT" / "2026-12-24_07-00-00_S_Flat_0.00_2.00s_0001.fits",
            b"flat-2026-12-24-s1",
        )

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    @staticmethod
    def _create_file(path: Path, data: bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def _run_cli(self, extra_args):
        base_args = [
            "--source", str(self.remote),
            "--dest", str(self.inbox),
            "--projects-dir", str(self.astro_projects),
            "--projects-dir", str(self.projects),
            "--state-file", str(self.state_file),
        ]
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = sf.main(base_args + extra_args)
        return rc, buf.getvalue()

    def test_target_matching_boundaries(self):
        p_1499 = [sf.build_target_pattern("NGC 1499")]
        p_149 = [sf.build_target_pattern("NGC 149")]

        self.assertTrue(sf.matches_any_target("2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits", p_1499))
        self.assertTrue(sf.matches_any_target("2026-12-24_04-32-58_S_NGC_1499_0.00_3.63s_0024.fits", p_1499))
        self.assertFalse(sf.matches_any_target("2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits", p_149))
        self.assertTrue(sf.matches_any_target("2026-12-23_22-00-00_O_NGC 149_0.00_300.00s_0001.fits", p_149))

    def test_dry_run_makes_no_changes(self):
        rc, output = self._run_cli(["--target", "NGC 1499", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("New files to copy: 5 (2 lights, 3 flats", output)
        self.assertEqual(list(self.inbox.rglob("*.fits")), [])
        self.assertFalse(self.state_file.exists())

    def test_initial_sync_and_incremental_updates(self):
        # 1. Initial sync for NGC 1499
        rc, output = self._run_cli(["--target", "NGC 1499"])
        self.assertEqual(rc, 0)
        self.assertIn("Copied:        5 file(s)", output)

        # Verify remote files are untouched (copied, not moved)
        self.assertTrue(
            (self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits").exists()
        )

        # Verify exact local files in Raw_Inbox/Starfront
        local_files = sorted(p.relative_to(self.inbox).as_posix() for p in self.inbox.rglob("*.fits"))
        self.assertEqual(
            local_files,
            [
                "Starfront/2026-12-22/FLAT/2026-12-23_06-15-00_H_Flat_0.00_1.20s_0001.fits",
                "Starfront/2026-12-22/FLAT/2026-12-23_06-16-00_L_Flat_0.00_0.50s_0002.fits",
                "Starfront/2026-12-22/LIGHT/2026-12-22_21-10-00_H_NGC 1499 Panel 1_0.00_300.00s_0001.fits",
                "Starfront/2026-12-24/FLAT/2026-12-24_07-00-00_S_Flat_0.00_2.00s_0001.fits",
                "Starfront/2026-12-24/LIGHT/2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits",
            ],
        )

        # 2. Repeat run with no changes -> 0 files copied
        rc, output = self._run_cli(["--target", "NGC 1499"])
        self.assertEqual(rc, 0)
        self.assertIn("Everything is already up to date locally.", output)

        # 3. Simulate organize_astro_sessions.py moving all files out of Raw_Inbox into AstroProjects/NGC_1499
        proj_lights = self.astro_projects / "NGC_1499" / "530mm" / "RIG_ASI2600MM_Pro" / "Lights" / "SESSION_2026-12-22"
        proj_flats = self.astro_projects / "NGC_1499" / "530mm" / "RIG_ASI2600MM_Pro" / "Flats" / "SESSION_2026-12-22"
        proj_lights.mkdir(parents=True)
        proj_flats.mkdir(parents=True)
        for f in list(self.inbox.rglob("*.fits")):
            dest_dir = proj_lights if "/LIGHT/" in f.as_posix() else proj_flats
            shutil.move(str(f), str(dest_dir / f.name))

        # 4. Add a newly captured light + newly captured flat on the remote share
        self._create_file(
            self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-40-00_S_NGC 1499 Panel 2_0.00_3.63s_0026.fits",
            b"light-ngc1499-p2-26-new",
        )
        self._create_file(
            self.remote / "2026-12-24" / "FLAT" / "2026-12-24_07-01-00_S_Flat_0.00_2.00s_0002.fits",
            b"flat-2026-12-24-s2-new",
        )

        # 5. Re-run sync -> ONLY the 2 new files should be copied (5 older ones skipped via sync log)
        rc, output = self._run_cli(["--target", "NGC 1499"])
        self.assertEqual(rc, 0)
        self.assertIn("Copied:        2 file(s)", output)
        self.assertIn("in_sync_log: 5", output)

        # 6. Delete sync log AND move those 2 files to AstroProjects too, then re-run:
        #    Filesystem check against AstroProjects should STILL skip all 7 files!
        for f in list(self.inbox.rglob("*.fits")):
            dest_dir = proj_lights if "/LIGHT/" in f.as_posix() else proj_flats
            shutil.move(str(f), str(dest_dir / f.name))
        self.state_file.unlink()

        rc, output = self._run_cli(["--target", "NGC 1499"])
        self.assertEqual(rc, 0)
        self.assertIn("Everything is already up to date locally.", output)
        self.assertIn("exists_in_projects: 7", output)

        # 7. Now sync M42, which ALSO shares session 2026-12-22!
        #    M42 must still receive its 1 light AND the 2 flats from 2026-12-22
        #    (even though those flats are already in AstroProjects/NGC_1499).
        rc, output = self._run_cli(["--target", "M42"])
        self.assertEqual(rc, 0)
        self.assertIn("Copied:        3 file(s)", output)
        m42_files = sorted(p.relative_to(self.inbox).as_posix() for p in self.inbox.rglob("*.fits"))
        self.assertEqual(
            m42_files,
            [
                "Starfront/2026-12-22/FLAT/2026-12-23_06-15-00_H_Flat_0.00_1.20s_0001.fits",
                "Starfront/2026-12-22/FLAT/2026-12-23_06-16-00_L_Flat_0.00_0.50s_0002.fits",
                "Starfront/2026-12-22/LIGHT/2026-12-22_23-00-00_L_M42_0.00_60.00s_0001.fits",
            ],
        )

    def test_since_filter_and_list_targets(self):
        rc, output = self._run_cli(["--list-targets"])
        self.assertEqual(rc, 0)
        self.assertIn("NGC 1499 Panel 1", output)
        self.assertIn("NGC 1499 Panel 2", output)
        self.assertIn("M42", output)

        rc, output = self._run_cli(["--target", "NGC 1499", "--since", "2026-12-24", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("New files to copy: 2 (1 lights, 1 flats", output)

    def test_remote_index_fast_path_and_no_walk(self):
        # Build nina_index.yaml on the simulated remote host
        index_path = self.remote / "nina_index.yaml"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = idx.main([str(self.remote)])
        self.assertEqual(rc, 0)
        self.assertTrue(index_path.is_file())
        yaml_text = index_path.read_text(encoding="utf-8")
        self.assertIn("version: 1\n", yaml_text)
        self.assertIn('  "2026-12-24":\n', yaml_text)

        # Assert neither discover_session_dirs nor walk_fits_files is called when index exists!
        with mock.patch.object(sf, "discover_session_dirs", side_effect=AssertionError("Should not walk remote!")), \
             mock.patch.object(sf, "walk_fits_files", side_effect=AssertionError("Should not walk remote!")):

            rc, output = self._run_cli(["--list-targets"])
            self.assertEqual(rc, 0)
            self.assertIn("Using remote index:", output)
            self.assertIn("NGC 1499 Panel 1", output)
            self.assertIn("NGC 1499 Panel 2", output)
            self.assertIn("M42", output)

            rc, output = self._run_cli(["--target", "NGC 1499"])
            self.assertEqual(rc, 0)
            self.assertIn("Discovery:     Remote index (nina_index.yaml)", output)
            self.assertIn("Copied:        5 file(s)", output)

        # Verify --no-index forces a live scan even when nina_index.yaml is present
        rc, output = self._run_cli(["--target", "NGC 1499", "--no-index", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("Discovery:     Live SMB scan", output)
        self.assertIn("Everything is already up to date locally.", output)

    def test_yaml_bom_unquoted_dates_and_empty_lists(self):
        yaml_content = (
            'version: 1\n'
            'generated_at: "2026-12-24T16:50:00Z"\n'
            'hostname: "STARFRONT-RIG"\n'
            'sessions:\n'
            '  2026-12-23:\n'
            '    light_dir: LIGHT\n'
            '    flat_dir: null\n'
            '    lights: []\n'
            '    flats: []\n'
            '  2026-12-24:\n'
            '    light_dir: "LIGHT"\n'
            '    flat_dir: "FLAT"\n'
            '    lights:\n'
            f'      - {{rel: "2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits", size: {len(b"light-ngc1499-p2-24")}, mtime: 1798086778}}\n'
            '    flats:\n'
            f'      - {{rel: "2026-12-24_07-00-00_S_Flat_0.00_2.00s_0001.fits", size: {len(b"flat-2026-12-24-s1")}, mtime: 1798095600}}\n'
        )
        index_path = self.remote / "nina_index.yaml"
        index_path.write_bytes(b"\xef\xbb\xbf" + yaml_content.encode("utf-8"))

        rc, output = self._run_cli(["--target", "NGC 1499", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("Using remote index:", output)
        self.assertIn("New files to copy: 2 (1 lights, 1 flats", output)

    def test_cleanup_remote_safety_and_shared_flats(self):
        # Remove the 0-byte test file in 2026-12-24 so 2026-12-24 can become cleanly empty after cleanup
        (self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-35-00_S_NGC 1499 Panel 2_0.00_3.63s_0025.fits").unlink()

        # Build YAML index first
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(idx.main([str(self.remote)]), 0)

        # 1. Before copying anything locally, --cleanup-remote MUST refuse to delete anything
        rc, output = self._run_cli(["--cleanup-remote", "--target", "NGC 1499", "--yes"])
        self.assertEqual(rc, 0)
        self.assertIn("Verified local — eligible to delete: 0 file(s)", output)
        self.assertIn("NOT found locally — kept safely:     3 file(s)", output)
        self.assertIn("Shared-session flats — kept safely:  2 file(s)", output)
        self.assertTrue(
            (self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits").exists()
        )

        # 2. Sync NGC 1499 locally, then move 2026-12-24 files into AstroProjects/NGC_1499
        #    while keeping 2026-12-22 files in Raw_Inbox (tests verification in BOTH locations!)
        rc, _ = self._run_cli(["--target", "NGC 1499"])
        self.assertEqual(rc, 0)

        proj_lights = self.astro_projects / "NGC_1499" / "530mm" / "RIG_ASI2600MM_Pro" / "Lights" / "SESSION_2026-12-24"
        proj_flats = self.astro_projects / "NGC_1499" / "530mm" / "RIG_ASI2600MM_Pro" / "Flats" / "SESSION_2026-12-24"
        proj_lights.mkdir(parents=True)
        proj_flats.mkdir(parents=True)
        shutil.move(
            str(self.inbox / "Starfront/2026-12-24/LIGHT/2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits"),
            str(proj_lights / "2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits"),
        )
        shutil.move(
            str(self.inbox / "Starfront/2026-12-24/FLAT/2026-12-24_07-00-00_S_Flat_0.00_2.00s_0001.fits"),
            str(proj_flats / "2026-12-24_07-00-00_S_Flat_0.00_2.00s_0001.fits"),
        )

        # 3. --cleanup-remote --dry-run previews deleting 2 lights + 1 non-shared flat, keeping 2 shared flats
        rc, output = self._run_cli(["--cleanup-remote", "--target", "NGC 1499", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("Verified local — eligible to delete: 3 file(s) (2 lights, 1 flats", output)
        self.assertIn("Shared-session flats — kept safely:  2 file(s)", output)
        self.assertIn("[DRY RUN] No remote files were deleted.", output)

        # 4. Interactive cancellation (typing 'no' instead of 'DELETE') deletes nothing
        with mock.patch("builtins.input", return_value="no"):
            rc, output = self._run_cli(["--cleanup-remote", "--target", "NGC 1499"])
        self.assertEqual(rc, 0)
        self.assertIn("Cancelled. No remote files were deleted.", output)
        self.assertTrue(
            (self.remote / "2026-12-24" / "LIGHT" / "2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits").exists()
        )

        # 5. Confirm with --yes: deletes NGC 1499 lights + 2026-12-24 flat, prunes empty 2026-12-24 dir,
        #    and KEEPS M42 light + 2026-12-22 shared flats + 2026-12-23 NGC 149 session!
        rc, output = self._run_cli(["--cleanup-remote", "--target", "NGC 1499", "--yes"])
        self.assertEqual(rc, 0)
        self.assertIn("Deleted:          3 file(s)", output)

        # 2026-12-24 completely empty -> pruned
        self.assertFalse((self.remote / "2026-12-24").exists())
        # 2026-12-22 NGC 1499 light removed, M42 light & shared flats preserved!
        self.assertFalse(
            (self.remote / "2026-12-22" / "LIGHT" / "2026-12-22_21-10-00_H_NGC 1499 Panel 1_0.00_300.00s_0001.fits").exists()
        )
        self.assertTrue(
            (self.remote / "2026-12-22" / "LIGHT" / "2026-12-22_23-00-00_L_M42_0.00_60.00s_0001.fits").exists()
        )
        self.assertTrue(
            (self.remote / "2026-12-22" / "FLAT" / "2026-12-23_06-15-00_H_Flat_0.00_1.20s_0001.fits").exists()
        )
        # 2026-12-23 unrelated target completely untouched
        self.assertTrue(
            (self.remote / "2026-12-23" / "LIGHT" / "2026-12-23_22-00-00_O_NGC 149_0.00_300.00s_0001.fits").exists()
        )

    def test_organize_prefers_date_loc(self):
        import organize_astro_sessions as oas
        from datetime import datetime

        sample_file = self.tmpdir / "sample_nina.fits"
        sample_file.write_bytes(b"fake-fits-bytes")

        fake_header = {
            "IMAGETYP": "LIGHT",
            "FILTER": "S",
            "EXPTIME": 300.0,
            "INSTRUME": "ZWO ASI2600MM Pro",
            "FOCALLEN": 530.0,
            "OBJECT": "NGC 1499 Panel 2",
            "DATE-OBS": "2026-12-24T12:32:58.123Z",  # UTC (after noon UTC!)
            "DATE-LOC": "2026-12-24T06:32:58.123",   # Local Texas time (before noon!)
        }

        class FakeHDU:
            header = fake_header

        class FakeHDUList:
            def __enter__(self):
                return [FakeHDU()]

            def __exit__(self, *exc):
                return False

        fake_fits = mock.MagicMock()
        fake_fits.open.return_value = FakeHDUList()

        with mock.patch.object(oas, "ASTROPY_AVAILABLE", True), \
             mock.patch.object(oas, "fits", fake_fits, create=True):
            meta = oas.extract_fits_metadata(str(sample_file))

        self.assertIsNotNone(meta)
        # Must pick DATE-LOC (06:32:58 local), NOT DATE-OBS (12:32:58 UTC)
        self.assertEqual(meta["timestamp"], datetime(2026, 12, 24, 6, 32, 58, 123000))
        # And session date with noon boundary should belong to previous night (2026-12-23)
        self.assertEqual(oas.assign_session_date(meta["timestamp"], boundary_hour=12).isoformat(), "2026-12-23")

    def test_organize_nina_filename_fallback_without_astropy(self):
        import organize_astro_sessions as oas
        from datetime import datetime

        nina_light = (
            self.inbox
            / "Starfront"
            / "2026-12-11"
            / "LIGHT"
            / "2026-12-11_22-06-16_L_Horsehead Nebula_0.00_120.00s_0015.fits"
        )
        nina_flat = (
            self.inbox
            / "Starfront"
            / "2026-12-11"
            / "FLAT"
            / "2026-12-12_06-30-00_L_Flat_0.00_1.50s_0001.fits"
        )
        self._create_file(nina_light, b"nina-light-data")
        self._create_file(nina_flat, b"nina-flat-data")

        with mock.patch.object(oas, "ASTROPY_AVAILABLE", False):
            light_meta = oas.extract_fits_metadata(str(nina_light))
            flat_meta = oas.extract_fits_metadata(str(nina_flat))

        self.assertIsNotNone(light_meta)
        self.assertEqual(light_meta["imagetyp"], "Light")
        self.assertEqual(light_meta["timestamp"], datetime(2026, 12, 11, 22, 6, 16))
        self.assertEqual(light_meta["filter"], "L")
        self.assertEqual(light_meta["exposure"], 120.0)
        self.assertEqual(light_meta["target"], "Horsehead Nebula")

        self.assertIsNotNone(flat_meta)
        self.assertEqual(flat_meta["imagetyp"], "Flat")
        self.assertEqual(flat_meta["timestamp"], datetime(2026, 12, 12, 6, 30, 0))
        self.assertEqual(flat_meta["filter"], "L")
        self.assertEqual(flat_meta["exposure"], 1.5)

    def test_index_and_list_darks(self):
        # Add DARK folders to two sessions with different exposure lengths
        self._create_file(
            self.remote / "2026-12-22" / "DARK" / "2026-12-22_20-00-00__-10.00_120.00s_0001.fits",
            b"dark-120-1",
        )
        self._create_file(
            self.remote / "2026-12-22" / "DARK" / "2026-12-22_20-02-00__-10.00_120.00s_0002.fits",
            b"dark-120-2",
        )
        self._create_file(
            self.remote / "2026-12-24" / "DARK" / "2026-12-24_05-00-00__-10.00_300.00s_0001.fits",
            b"dark-300-1",
        )

        # Build nina_index.yaml and confirm dark_dir / darks are indexed
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = idx.main([str(self.remote)])
        self.assertEqual(rc, 0)
        self.assertIn("3 dark(s)", buf.getvalue())

        yaml_text = (self.remote / "nina_index.yaml").read_text(encoding="utf-8")
        self.assertIn('    dark_dir: "DARK"\n', yaml_text)
        self.assertIn("2026-12-24_05-00-00__-10.00_300.00s_0001.fits", yaml_text)

        # --list-darks uses nina_index.yaml with zero remote walks
        with mock.patch.object(sf, "discover_session_dirs", side_effect=AssertionError("Should not walk remote!")), \
             mock.patch.object(sf, "walk_fits_files", side_effect=AssertionError("Should not walk remote!")):
            rc, output = self._run_cli(["--list-darks"])
            self.assertEqual(rc, 0)
            self.assertIn("2026-12-22/DARK", output)
            self.assertIn("120s: 2", output)
            self.assertIn("2026-12-24/DARK", output)
            self.assertIn("300s: 1", output)
            self.assertIn("Total: 3 dark(s)", output)
            self.assertIn("Exposures: 120s: 2, 300s: 1", output)

        # Also works in live SMB mode (--no-index) with --since filter
        rc, output = self._run_cli(["--list-darks", "--no-index", "--since", "2026-12-24"])
        self.assertEqual(rc, 0)
        self.assertNotIn("2026-12-22/DARK", output)
        self.assertIn("2026-12-24/DARK", output)
        self.assertIn("Total: 1 dark(s)", output)

    def test_sync_darks_by_exposure_and_incremental(self):
        darks_dest = self.tmpdir / "Main_4TB" / "AstroLibrary" / "CallibrationFramesNew" / "ASI2600MM_Pro" / "2026" / "0C_Starfront" / "darks"
        darks_dest.mkdir(parents=True)

        self._create_file(
            self.remote / "2026-12-22" / "DARK" / "2026-12-22_20-00-00__0.00_120.00s_0001.fits",
            b"dark-120-1",
        )
        self._create_file(
            self.remote / "2026-12-22" / "DARK" / "2026-12-22_20-02-00__0.00_10.00s_0001.fits",
            b"dark-10-1",
        )
        self._create_file(
            self.remote / "2026-12-24" / "DARK" / "2026-12-24_05-00-00__0.00_300.00s_0001.fits",
            b"dark-300-1",
        )

        # Build YAML index
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(idx.main([str(self.remote)]), 0)

        # 1. Dry-run filtered to 300s only (accepts "300" or "300s")
        rc, output = self._run_cli([
            "--sync-darks", "--darks-dest", str(darks_dest), "--exposure", "300", "--dry-run"
        ])
        self.assertEqual(rc, 0)
        self.assertIn("New darks to copy: 1", output)
        self.assertIn("300s: 1", output)
        self.assertEqual(list(darks_dest.rglob("*.fits")), [])

        # 2. Full sync of all darks (using index, zero remote walk)
        with mock.patch.object(sf, "discover_session_dirs", side_effect=AssertionError("Should not walk remote!")), \
             mock.patch.object(sf, "walk_fits_files", side_effect=AssertionError("Should not walk remote!")):
            rc, output = self._run_cli(["--sync-darks", "--darks-dest", str(darks_dest)])
        self.assertEqual(rc, 0)
        self.assertIn("Copied:        3 file(s)", output)

        # Verify exact exposure subfolders created: 10s, 120s, 300s
        copied_rel = sorted(p.relative_to(darks_dest).as_posix() for p in darks_dest.rglob("*.fits"))
        self.assertEqual(
            copied_rel,
            [
                "10s/2026-12-22_20-02-00__0.00_10.00s_0001.fits",
                "120s/2026-12-22_20-00-00__0.00_120.00s_0001.fits",
                "300s/2026-12-24_05-00-00__0.00_300.00s_0001.fits",
            ],
        )

        # 3. Repeat run skips all 3 already-local darks
        rc, output = self._run_cli(["--sync-darks", "--darks-dest", str(darks_dest)])
        self.assertEqual(rc, 0)
        self.assertIn("All darks are already up to date locally.", output)

    def test_rejected_folders_excluded_from_index_and_sync(self):
        # Add rejected subs inside LIGHT/rejected and LIGHT/Rejected
        self._create_file(
            self.remote / "2026-12-24" / "LIGHT" / "rejected" / "2026-12-24_04-50-00_S_NGC 1499 Panel 2_0.00_3.63s_0099.fits",
            b"bad-rejected-sub",
        )
        self._create_file(
            self.remote / "2026-12-22" / "LIGHT" / "Rejected" / "2026-12-22_21-50-00_H_NGC 1499 Panel 1_0.00_300.00s_0098.fits",
            b"bad-rejected-sub-2",
        )

        # Build YAML index and confirm neither rejected file appears
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(idx.main([str(self.remote)]), 0)

        yaml_text = (self.remote / "nina_index.yaml").read_text(encoding="utf-8")
        self.assertNotIn("0099.fits", yaml_text)
        self.assertNotIn("0098.fits", yaml_text)

        # Both indexed dry-run and live --no-index dry-run should still only see the 2 good lights (+ 3 flats)
        rc, output = self._run_cli(["--target", "NGC 1499", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("New files to copy: 5 (2 lights, 3 flats", output)

        rc, output = self._run_cli(["--target", "NGC 1499", "--no-index", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("New files to copy: 5 (2 lights, 3 flats", output)

    def test_ts_sqlite_rejected_filtering_and_listing(self):
        import sqlite3

        # Create a mock Target Scheduler schedulerdb.sqlite next to NINA_SESSIONS
        db_path = self.remote.parent / "schedulerdb.sqlite"
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute("CREATE TABLE Target (Id INTEGER PRIMARY KEY, name TEXT)")
        cur.execute(
            "CREATE TABLE AcquiredImage ("
            "Id INTEGER PRIMARY KEY, TargetId INTEGER, acquiredDate INTEGER, "
            "FilterName TEXT, gradingStatus INTEGER, rejectreason TEXT, metadata TEXT)"
        )
        cur.execute("INSERT INTO Target (Id, name) VALUES (1, 'NGC 1499 Panel 1')")
        cur.execute("INSERT INTO Target (Id, name) VALUES (2, 'NGC 1499 Panel 2')")

        # Panel 1 light (2026-12-22): Accepted (1)
        cur.execute(
            "INSERT INTO AcquiredImage (TargetId, acquiredDate, FilterName, gradingStatus, rejectreason, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                1,
                1797973800,
                "H",
                1,
                "",
                json.dumps({
                    "FileName": r"C:\Users\AstroAdmin\Documents\N.I.N.A\NINA_SESSIONS\2026-12-22\LIGHT\2026-12-22_21-10-00_H_NGC 1499 Panel 1_0.00_300.00s_0001.fits"
                }),
            ),
        )
        # Panel 2 light (2026-12-24): Rejected (2) with reason 'Guiding RMS' (delayed grading!)
        cur.execute(
            "INSERT INTO AcquiredImage (TargetId, acquiredDate, FilterName, gradingStatus, rejectreason, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                2,
                1798086778,
                "S",
                2,
                "Guiding RMS",
                json.dumps({
                    "FileName": r"C:\Users\AstroAdmin\Documents\N.I.N.A\NINA_SESSIONS\2026-12-24\LIGHT\2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits"
                }),
            ),
        )
        conn.commit()
        conn.close()

        # Build YAML index
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(idx.main([str(self.remote)]), 0)

        # 1. --list-rejected reports the rejected Panel 2 light and reason
        rc, output = self._run_cli(["--list-rejected"])
        self.assertEqual(rc, 0)
        self.assertIn("NGC 1499 Panel 2", output)
        self.assertIn("Guiding RMS", output)
        self.assertIn("2026-12-24_04-32-58_S_NGC 1499 Panel 2_0.00_3.63s_0024.fits", output)
        self.assertNotIn("Panel 1_0.00_300.00s_0001.fits", output)

        # 2. Normal sync auto-skips the TS-rejected Panel 2 light (and skips 2026-12-24 flat since 0 good lights remain)
        #    -> Only 2026-12-22 (1 light + 2 flats = 3 files) should be queued!
        rc, output = self._run_cli(["--target", "NGC 1499", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("Skipping rejected frames via schedulerdb.sqlite", output)
        self.assertIn("Skipped 1 Target Scheduler rejected light(s): Guiding RMS: 1", output)
        self.assertIn("New files to copy: 3 (1 lights, 2 flats", output)

        # 3. --include-rejected copies all 5 files (both lights + 3 flats)
        rc, output = self._run_cli(["--target", "NGC 1499", "--include-rejected", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("New files to copy: 5 (2 lights, 3 flats", output)

    def test_ts_preview_from_db_and_snapshot(self):
        import sqlite3
        import ts_preview as tsp

        db_path = self.remote.parent / "schedulerdb.sqlite"
        preview_file = self.remote.parent / "ts_preview.json"

        # Build a realistic Target Scheduler SQLite DB
        conn = sqlite3.connect(str(db_path))
        cur = conn.cursor()
        cur.execute(
            "CREATE TABLE Project (Id INTEGER PRIMARY KEY, ProfileId TEXT, name TEXT, state INTEGER)"
        )
        cur.execute(
            "CREATE TABLE Target (Id INTEGER PRIMARY KEY, guid TEXT, name TEXT, active INTEGER, ProjectId INTEGER)"
        )
        cur.execute(
            "CREATE TABLE ExposureTemplate (Id INTEGER PRIMARY KEY, name TEXT, filterName TEXT, defaultExposure REAL)"
        )
        cur.execute(
            "CREATE TABLE ExposurePlan ("
            "Id INTEGER PRIMARY KEY, TargetId INTEGER, ExposureTemplateId INTEGER, "
            "exposure REAL, desired INTEGER, acquired INTEGER, accepted INTEGER, enabled INTEGER)"
        )
        cur.execute(
            "CREATE TABLE AcquiredImage ("
            "Id INTEGER PRIMARY KEY, TargetId INTEGER, ExposureId INTEGER, "
            "FilterName TEXT, gradingStatus INTEGER, rejectreason TEXT, metadata TEXT)"
        )

        prof_id = tsp.DEFAULT_PROFILE_ID
        cur.execute("INSERT INTO Project VALUES (1, ?, 'Winter Nebulae', 1)", (prof_id,))
        cur.execute("INSERT INTO Project VALUES (2, ?, 'Old Drafts', 0)", (prof_id,))
        cur.execute("INSERT INTO Target VALUES (10, 'guid-ngc1499', 'NGC 1499 Panel 2', 1, 1)")
        cur.execute("INSERT INTO Target VALUES (20, 'guid-draft', 'Draft Target', 1, 2)")
        cur.execute("INSERT INTO ExposureTemplate VALUES (1, 'Ha 300s', 'H', 300.0)")
        cur.execute("INSERT INTO ExposureTemplate VALUES (2, 'SII 300s', 'S', 300.0)")
        cur.execute("INSERT INTO ExposurePlan VALUES (100, 10, 1, 0.0, 20, 12, 10, 1)")
        cur.execute("INSERT INTO ExposurePlan VALUES (101, 10, 2, 300.0, 20, 5, 4, 1)")
        cur.execute("INSERT INTO ExposurePlan VALUES (200, 20, 1, 300.0, 10, 0, 0, 1)")

        # AcquiredImage records: 1 accepted, 1 rejected, 1 pending for plan 100
        cur.execute(
            "INSERT INTO AcquiredImage VALUES (1, 10, 100, 'H', 1, '', ?)",
            (json.dumps({"HFR": 2.10, "FWHM": 3.20, "Eccentricity": 0.42, "GuidingRMSArcSec": 0.55, "DetectedStars": 420}),),
        )
        cur.execute(
            "INSERT INTO AcquiredImage VALUES (2, 10, 100, 'H', 2, 'HFR', ?)",
            (json.dumps({"HFR": 4.50, "FWHM": 6.00, "Eccentricity": 0.70, "GuidingRMSArcSec": 1.20, "DetectedStars": 180}),),
        )
        cur.execute(
            "INSERT INTO AcquiredImage VALUES (3, 10, 100, 'H', 0, '', ?)",
            (json.dumps({"HFR": 2.30, "FWHM": 3.40, "Eccentricity": 0.45, "GuidingRMSArcSec": 0.60, "DetectedStars": 400}),),
        )
        conn.commit()
        conn.close()

        # Write a ts_preview.json snapshot matching Target Scheduler API format
        preview_payload = [
            {
                "Id": "guid-ngc1499",
                "Name": "NGC 1499 Panel 2",
                "WaitPeriod": False,
                "StartTime": "2026-12-24T19:00:00-06:00",
                "EndTime": "2026-12-24T22:00:00-06:00",
                "ExposurePlan": [
                    {"FilterName": "H", "Exposure": 300, "Count": 10},
                    {"FilterName": "S", "Exposure": 300, "Count": 10},
                ],
            }
        ]
        preview_file.write_text(json.dumps(preview_payload), encoding="utf-8")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = tsp.main([
                "--db", str(db_path),
                "--preview-file", str(preview_file),
                "--completion",
                "--stats",
            ])
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("Preview source:", out)
        self.assertIn("NGC 1499 Panel 2", out)
        self.assertIn("[SCHEDULED]", out)
        self.assertIn("14/40 accepted (35%)", out)
        self.assertIn("1h 10m / 3h 20m", out)
        self.assertIn("Target Statistics (from schedulerdb.sqlite)", out)
        self.assertNotIn("Draft Target", out)  # Draft project hidden unless --all-projects

        # With --all-projects, Draft Target appears too
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = tsp.main([
                "--db", str(db_path),
                "--completion",
                "--all-projects",
            ])
        self.assertEqual(rc2, 0)
        self.assertIn("Draft Target", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
