#!/usr/bin/env python3
"""Summarize N.I.N.A. Target Scheduler preview, per-target statistics, and completion."""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.request
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

BASE_URL = "http://localhost:8188/ts/v0"
DEFAULT_PROFILE_ID = "895050f9-dab7-48d2-867a-0cdfd4727e93"
DEFAULT_SHARE_DIR = Path(r"S:\NINA_Backup") if sys.platform == "win32" else Path("/Volumes/NINA_Backup")
DEFAULT_DB_PATH = DEFAULT_SHARE_DIR / "schedulerdb.sqlite"
DEFAULT_PREVIEW_FILE = DEFAULT_SHARE_DIR / "ts_preview.json"

PROJECT_STATE_NAMES = {
    0: "Draft",
    1: "Active",
    2: "Inactive",
    3: "Closed",
}


def fetch_json(url: str, timeout: float = 15.0) -> tuple[int | None, object, str | None]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw), None
    except urllib.error.HTTPError as exc:
        return exc.code, None, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return None, None, str(exc)


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts)


def fmt_dt(dt: datetime | None) -> str:
    if not dt:
        return "?"
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def fmt_duration(seconds: float) -> str:
    total_mins = int(round(seconds / 60))
    hours, mins = divmod(total_mins, 60)
    return f"{hours}h {mins:02d}m"


def summarize_plan(exposure_plan: list[dict]) -> tuple[str, float, dict[str, float]]:
    runs: list[str] = []
    total_sec = 0.0
    by_filter: dict[str, float] = defaultdict(float)

    for item in exposure_plan or []:
        filt = str(item.get("FilterName") or "?")
        exp = float(item.get("Exposure") or 0)
        count = int(item.get("Count") or 0)
        sec = exp * count
        total_sec += sec
        by_filter[filt] += sec
        runs.append(f"{count}x{int(exp)}s {filt}")

    return ", ".join(runs) if runs else "none", total_sec, by_filter


def _extract_filter_rows(payload: object) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Split /targets/{id}/statistics into (meta_fields, per_filter_rows)."""
    meta: dict[str, str] = {}
    by_filter: dict[str, dict[str, str]] = {}

    def _fmt(v: object) -> str:
        if isinstance(v, float):
            return f"{v:.2f}"
        return str(v)

    def _record_filter(filt: str, kv: dict[str, object]) -> None:
        row = by_filter.setdefault(filt, {"Filter": filt})
        for k, v in kv.items():
            if k.lower() in {"filter", "filtername", "filter_name"} or v is None:
                continue
            if isinstance(v, (dict, list)):
                continue
            col = str(k)
            val = _fmt(v)
            row[col] = val if col not in row else f"{row[col]}/{val}"

    def _walk(node: object, current_filter: str | None = None, prefix: str = "") -> None:
        if isinstance(node, dict):
            filt = node.get("FilterName") or node.get("Filter") or node.get("filter")
            next_filter = str(filt) if filt else current_filter

            scalars: dict[str, object] = {}
            for k, v in node.items():
                if isinstance(v, (dict, list)):
                    child_prefix = f"{prefix}.{k}" if prefix else str(k)
                    _walk(v, next_filter, child_prefix)
                elif v is not None:
                    scalars[str(k)] = v

            if next_filter:
                _record_filter(next_filter, scalars)
            else:
                for k, v in scalars.items():
                    if k.lower() in {"targetid", "id", "name", "targetname", "projectname"}:
                        continue
                    key = f"{prefix}.{k}" if prefix else k
                    meta[key] = _fmt(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item, current_filter, prefix)

    _walk(payload)

    preferred = [
        "Filter",
        "Desired",
        "Acquired",
        "Accepted",
        "Rejected",
        "Ungraded",
        "HFR",
        "FWHM",
        "RMS",
        "Stars",
    ]
    all_cols: set[str] = {"Filter"}
    for r in by_filter.values():
        all_cols.update(r.keys())

    cols = [c for c in preferred if c in all_cols] + sorted(c for c in all_cols if c not in preferred)
    rows = [{c: r.get(c, "-") for c in cols} for _, r in sorted(by_filter.items())]
    return meta, rows


def print_target_statistics(base_url: str, target_entries: list[tuple[str, str]]) -> None:
    print("\n=== Target Statistics ===")
    for target_id, label in target_entries:
        url = f"{base_url}/targets/{target_id}/statistics"
        status, data, err = fetch_json(url)
        title = f"{label} ({target_id})" if label else target_id
        print(f"\n{title}")

        if status != 200 or data is None:
            print(f"  Error: {err or status}")
            continue

        meta, rows = _extract_filter_rows(data)
        if meta:
            meta_str = " | ".join(f"{k}={v}" for k, v in sorted(meta.items()))
            print(f"  {meta_str}")

        if not rows:
            print("  No per-filter statistics returned.")
            continue

        cols = list(rows[0].keys())
        widths = {c: max(len(c), *(len(r[c]) for r in rows)) for c in cols}
        sep = "+" + "+".join("-" * (widths[c] + 2) for c in cols) + "+"
        header = "|" + "|".join(f" {c:<{widths[c]}} " for c in cols) + "|"
        print(sep)
        print(header)
        print(sep)
        for r in rows:
            print("|" + "|".join(f" {r[c]:<{widths[c]}} " for c in cols) + "|")
        print(sep)


def _pct_complete(accepted: float, desired: float) -> str:
    if desired <= 0:
        return "-"
    pct = max(0.0, min(100.0, (accepted / desired) * 100.0))
    return f"{pct:.0f}%"


def fetch_all_project_targets(base_url: str, profile_id: str) -> list[tuple[str, dict]]:
    """Fetch projects for profile, then fetch targets for each project ID."""
    proj_url = f"{base_url}/profiles/{profile_id}/projects"
    status, data, err = fetch_json(proj_url)
    if status != 200 or data is None:
        print(f"\n[Completion] Failed to fetch projects ({err or status}): {proj_url}")
        return []

    projects = (
        data
        if isinstance(data, list)
        else (data.get("Projects") or data.get("projects") or [] if isinstance(data, dict) else [])
    )

    collected: list[tuple[str, dict]] = []
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        pid = str(proj.get("Id") or proj.get("id") or "")
        pname = str(proj.get("Name") or proj.get("name") or "<project>")

        embedded = proj.get("Targets") or proj.get("targets")
        if isinstance(embedded, list) and embedded:
            for t in embedded:
                if isinstance(t, dict):
                    collected.append((pname, t))
            continue

        if not pid:
            continue

        target_urls = [
            f"{base_url}/projects/{pid}/targets",
            f"{base_url}/profiles/{profile_id}/projects/{pid}/targets",
        ]
        loaded = False
        for t_url in target_urls:
            t_status, t_data, _ = fetch_json(t_url)
            if t_status == 200 and isinstance(t_data, list):
                for t in t_data:
                    if isinstance(t, dict):
                        collected.append((pname, t))
                loaded = True
                break
        if not loaded:
            print(f"[Completion] Could not fetch targets for project '{pname}' ({pid})")

    return collected


def _fmt_age(mtime_epoch: float) -> str:
    delta_sec = max(0, int(datetime.now(timezone.utc).timestamp() - mtime_epoch))
    if delta_sec < 60:
        return f"{delta_sec}s ago"
    mins = delta_sec // 60
    if mins < 60:
        return f"{mins}m ago"
    hours, rem_m = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {rem_m}m ago"
    days, rem_h = divmod(hours, 24)
    return f"{days}d {rem_h}h ago"


def load_preview_from_file(preview_file: Path) -> tuple[list[dict] | None, str | None]:
    """Load preview blocks from a ts_preview.json snapshot saved by Sync-AstroData.ps1."""
    if not preview_file.is_file():
        return None, f"Preview file not found: {preview_file}"
    try:
        raw = preview_file.read_text(encoding="utf-8-sig")
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("blocks"), list):
            parsed = parsed["blocks"]
        if not isinstance(parsed, list):
            return None, f"Unexpected preview JSON structure in {preview_file}"
        st = preview_file.stat()
        updated_str = datetime.fromtimestamp(st.st_mtime).astimezone().strftime("%Y-%m-%d %H:%M")
        print(f"Preview source: {preview_file} (updated {updated_str}, {_fmt_age(st.st_mtime)})")
        return parsed, None
    except (OSError, json.JSONDecodeError) as exc:
        return None, str(exc)


@contextmanager
def _open_db_readonly(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Copy schedulerdb.sqlite (+ WAL/SHM if present) locally and open read-only."""
    with tempfile.TemporaryDirectory(prefix="ts_preview_db_") as tmp_dir:
        tmp_db = Path(tmp_dir) / db_path.name
        shutil.copy2(db_path, tmp_db)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(db_path) + suffix)
            if sidecar.is_file():
                shutil.copy2(sidecar, Path(str(tmp_db) + suffix))
        conn = sqlite3.connect(f"{tmp_db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            yield conn
        finally:
            conn.close()


def _db_table_and_cols(cur: sqlite3.Cursor) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Return case-insensitive table lookup and per-table column lookup."""
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0].lower(): row[0] for row in cur.fetchall()}
    cols_by_table: dict[str, dict[str, str]] = {}
    for low_name, real_name in tables.items():
        cur.execute(f'PRAGMA table_info("{real_name}")')
        cols_by_table[low_name] = {row[1].lower(): row[1] for row in cur.fetchall()}
    return tables, cols_by_table


def load_db_project_targets(
    db_path: Path,
    profile_id: str | None = None,
    include_all_projects: bool = False,
) -> list[tuple[str, dict]]:
    """
    Read projects, targets, exposure plans, and pending/rejected counts directly
    from Target Scheduler's schedulerdb.sqlite into the same shape used by
    print_target_completion().
    """
    if not db_path.is_file():
        print(f"\n[Completion] SQLite database not found: {db_path}")
        return []

    try:
        with _open_db_readonly(db_path) as conn:
            cur = conn.cursor()
            tables, cols = _db_table_and_cols(cur)

            proj_tbl = tables.get("project") or tables.get("projects")
            tgt_tbl = tables.get("target") or tables.get("targets")
            plan_tbl = tables.get("exposureplan") or tables.get("exposureplans")
            tmpl_tbl = tables.get("exposuretemplate") or tables.get("exposuretemplates")
            acq_tbl = tables.get("acquiredimage") or tables.get("acquiredimages")

            if not (proj_tbl and tgt_tbl and plan_tbl and tmpl_tbl):
                print(f"\n[Completion] Missing expected Target Scheduler tables in {db_path}")
                return []

            def _qcol(col: str | None, fallback: str = "NULL") -> str:
                return f'"{col}"' if col else fallback

            p_cols = cols[proj_tbl.lower()]
            t_cols = cols[tgt_tbl.lower()]
            ep_cols = cols[plan_tbl.lower()]
            et_cols = cols[tmpl_tbl.lower()]

            p_state_col = p_cols.get("state") or p_cols.get("state_col")
            p_prof_col = p_cols.get("profileid")

            # Fetch projects
            cur.execute(
                f'SELECT "{p_cols["id"]}", "{p_cols["name"]}", '
                f'{_qcol(p_prof_col, "NULL")}, {_qcol(p_state_col, "1")} '
                f'FROM "{proj_tbl}" ORDER BY "{p_cols["name"]}" COLLATE NOCASE'
            )
            all_projects = cur.fetchall()

            # Filter by profile if matching projects exist for that profile_id
            if profile_id and p_prof_col:
                prof_matches = [r for r in all_projects if str(r[2] or "").lower() == profile_id.lower()]
                if prof_matches:
                    all_projects = prof_matches

            if not include_all_projects and p_state_col:
                active_projects = [r for r in all_projects if int(r[3] or 0) == 1]
                if active_projects:
                    all_projects = active_projects

            proj_by_id: dict[int, tuple[str, str]] = {}
            for pid, pname, _, pstate in all_projects:
                state_label = PROJECT_STATE_NAMES.get(int(pstate or 0), str(pstate))
                display_proj = pname if state_label == "Active" else f"{pname} ({state_label})"
                proj_by_id[int(pid)] = (display_proj, state_label)

            if not proj_by_id:
                return []

            # Map ExposureTemplateId -> (name, filterName, defaultExposure)
            cur.execute(
                f'SELECT "{et_cols["id"]}", "{et_cols["name"]}", "{et_cols["filtername"]}", '
                f'{_qcol(et_cols.get("defaultexposure"), "0")} '
                f'FROM "{tmpl_tbl}"'
            )
            templates: dict[int, tuple[str, str, float]] = {
                int(r[0]): (str(r[1] or ""), str(r[2] or "?"), float(r[3] or 0.0))
                for r in cur.fetchall()
            }

            # Count Pending (0) and Rejected (2) per (TargetId, ExposureId) and fallback (TargetId, FilterName)
            pending_by_ep: dict[int, int] = defaultdict(int)
            rejected_by_ep: dict[int, int] = defaultdict(int)
            pending_by_tf: dict[tuple[int, str], int] = defaultdict(int)
            rejected_by_tf: dict[tuple[int, str], int] = defaultdict(int)

            if acq_tbl:
                a_cols = cols[acq_tbl.lower()]
                if "gradingstatus" in a_cols and "targetid" in a_cols:
                    exp_id_col = a_cols.get("exposureid")
                    filt_col = a_cols.get("filtername")
                    cur.execute(
                        f'SELECT "{a_cols["targetid"]}", '
                        f'{_qcol(exp_id_col, "NULL")}, {_qcol(filt_col, "NULL")}, '
                        f'"{a_cols["gradingstatus"]}" '
                        f'FROM "{acq_tbl}"'
                    )
                    for tid, eid, fname, status in cur.fetchall():
                        st_int = int(status) if str(status).isdigit() else (
                            0 if str(status).lower() == "pending" else
                            2 if str(status).lower() == "rejected" else 1
                        )
                        if st_int == 0:
                            if eid is not None and int(eid) > 0:
                                pending_by_ep[int(eid)] += 1
                            if tid is not None and fname:
                                pending_by_tf[(int(tid), str(fname))] += 1
                        elif st_int == 2:
                            if eid is not None and int(eid) > 0:
                                rejected_by_ep[int(eid)] += 1
                            if tid is not None and fname:
                                rejected_by_tf[(int(tid), str(fname))] += 1

            # Fetch ExposurePlans grouped by TargetId
            ep_enabled_col = ep_cols.get("enabled")
            cur.execute(
                f'SELECT "{ep_cols["id"]}", "{ep_cols["targetid"]}", "{ep_cols["exposuretemplateid"]}", '
                f'"{ep_cols["exposure"]}", "{ep_cols["desired"]}", "{ep_cols["acquired"]}", '
                f'"{ep_cols["accepted"]}", {_qcol(ep_enabled_col, "1")} '
                f'FROM "{plan_tbl}" ORDER BY "{ep_cols["id"]}"'
            )
            plans_by_target: dict[int, list[dict]] = defaultdict(list)
            for ep_id, tid, tmpl_id, exp, desired, acquired, accepted, enabled in cur.fetchall():
                if enabled is not None and not bool(enabled):
                    continue
                tmpl_name, filt_name, default_exp = templates.get(int(tmpl_id), ("", "?", 0.0))
                eff_exp = float(exp or 0.0)
                if eff_exp <= 0:
                    eff_exp = default_exp
                ep_int = int(ep_id)
                t_int = int(tid)
                ungraded = pending_by_ep.get(ep_int, 0)
                rejected = rejected_by_ep.get(ep_int, 0)
                # Fallback if older AcquiredImage rows didn't store ExposureId
                if ungraded == 0 and rejected == 0 and int(acquired or 0) > int(accepted or 0):
                    ungraded = pending_by_tf.get((t_int, filt_name), 0)
                    rejected = rejected_by_tf.get((t_int, filt_name), 0)
                plans_by_target[t_int].append({
                    "TemplateName": tmpl_name,
                    "FilterName": filt_name,
                    "Exposure": eff_exp,
                    "Desired": int(desired or 0),
                    "Acquired": int(acquired or 0),
                    "Accepted": int(accepted or 0),
                    "Rejected": rejected,
                    "Ungraded": ungraded,
                })

            # Fetch Targets belonging to selected projects
            t_guid_col = t_cols.get("guid")
            t_active_col = t_cols.get("active")
            cur.execute(
                f'SELECT "{t_cols["id"]}", {_qcol(t_guid_col, "NULL")}, '
                f'"{t_cols["name"]}", {_qcol(t_active_col, "1")}, '
                f'"{t_cols["projectid"]}" '
                f'FROM "{tgt_tbl}" ORDER BY "{t_cols["projectid"]}", "{t_cols["name"]}" COLLATE NOCASE'
            )
            collected: list[tuple[str, dict]] = []
            for tid, tguid, tname, tactive, pid in cur.fetchall():
                p_int = int(pid)
                if p_int not in proj_by_id:
                    continue
                proj_label, _ = proj_by_id[p_int]
                collected.append((
                    proj_label,
                    {
                        "Id": str(tguid or tid),
                        "DbId": int(tid),
                        "Name": str(tname or "<unnamed>"),
                        "Active": bool(tactive),
                        "ExposurePlan": plans_by_target.get(int(tid), []),
                    },
                ))
            return collected
    except (OSError, sqlite3.Error) as exc:
        print(f"\n[Completion] Error reading SQLite database {db_path}: {exc}")
        return []


def print_db_target_statistics(
    db_path: Path,
    target_entries: list[tuple[str, str]] | None = None,
    target_filter: str | None = None,
) -> None:
    """Compute and display per-target / per-filter image statistics from schedulerdb.sqlite."""
    print("\n=== Target Statistics (from schedulerdb.sqlite) ===")
    if not db_path.is_file():
        print(f"  SQLite database not found: {db_path}")
        return

    wanted_ids = {tid.strip().lower() for tid, _ in (target_entries or []) if tid}
    wanted_names = {label.strip().lower() for _, label in (target_entries or []) if label}
    filter_sub = target_filter.strip().lower() if target_filter else None

    try:
        with _open_db_readonly(db_path) as conn:
            cur = conn.cursor()
            tables, cols = _db_table_and_cols(cur)
            acq_tbl = tables.get("acquiredimage") or tables.get("acquiredimages")
            tgt_tbl = tables.get("target") or tables.get("targets")
            if not acq_tbl or not tgt_tbl:
                print(f"  Missing AcquiredImage/Target tables in {db_path}")
                return

            a_cols = cols[acq_tbl.lower()]
            t_cols = cols[tgt_tbl.lower()]
            t_guid_col = t_cols.get("guid")
            guid_expr = f'"{t_guid_col}"' if t_guid_col else "NULL"

            cur.execute(
                f'SELECT "{t_cols["id"]}", {guid_expr}, "{t_cols["name"]}" FROM "{tgt_tbl}"'
            )
            target_info: dict[int, tuple[str, str]] = {}
            for tid, tguid, tname in cur.fetchall():
                target_info[int(tid)] = (str(tguid or tid), str(tname or f"Target {tid}"))

            cur.execute(
                f'SELECT "{a_cols["targetid"]}", "{a_cols["filtername"]}", '
                f'"{a_cols["gradingstatus"]}", "{a_cols["metadata"]}" '
                f'FROM "{acq_tbl}"'
            )

            # target_id -> filter -> metric accumulators
            stats: dict[int, dict[str, dict[str, object]]] = defaultdict(dict)
            for tid, filt, status, raw_meta in cur.fetchall():
                if tid is None:
                    continue
                t_int = int(tid)
                tguid, tname = target_info.get(t_int, (str(t_int), f"Target {t_int}"))

                if filter_sub and filter_sub not in tname.lower():
                    continue
                if (wanted_ids or wanted_names) and not filter_sub:
                    if tguid.lower() not in wanted_ids and str(t_int) not in wanted_ids and tname.lower() not in wanted_names:
                        continue

                filt_key = str(filt or "?")
                bucket = stats[t_int].setdefault(
                    filt_key,
                    {
                        "acquired": 0,
                        "accepted": 0,
                        "rejected": 0,
                        "ungraded": 0,
                        "hfr": [],
                        "fwhm": [],
                        "ecc": [],
                        "rms": [],
                        "stars": [],
                    },
                )
                bucket["acquired"] = int(bucket["acquired"]) + 1
                st_int = int(status) if str(status).isdigit() else (
                    0 if str(status).lower() == "pending" else
                    2 if str(status).lower() == "rejected" else 1
                )
                if st_int == 1:
                    bucket["accepted"] = int(bucket["accepted"]) + 1
                elif st_int == 2:
                    bucket["rejected"] = int(bucket["rejected"]) + 1
                else:
                    bucket["ungraded"] = int(bucket["ungraded"]) + 1

                if raw_meta:
                    try:
                        meta = json.loads(raw_meta)
                    except (ValueError, TypeError):
                        meta = None
                    if isinstance(meta, dict):
                        def _push_pos(key_names: tuple[str, ...], dest_key: str) -> None:
                            for kn in key_names:
                                v = meta.get(kn)
                                if isinstance(v, (int, float)) and v > 0:
                                    bucket[dest_key].append(float(v))  # type: ignore[union-attr]
                                    return

                        _push_pos(("HFR", "hfr"), "hfr")
                        _push_pos(("FWHM", "fwhm"), "fwhm")
                        _push_pos(("Eccentricity", "eccentricity"), "ecc")
                        _push_pos(("GuidingRMSArcSec", "GuidingRMS", "guidingRMSArcSec"), "rms")
                        _push_pos(("DetectedStars", "Stars", "detectedStars"), "stars")

            if not stats:
                print("  No acquired image records found matching filters.")
                return

            def _mean_str(vals: list[float], fmt: str = "{:.2f}") -> str:
                return fmt.format(sum(vals) / len(vals)) if vals else "-"

            headers = ["Filter", "Acq", "Acc", "Rej", "Pend", "HFR", "FWHM", "Ecc", "RMS", "Stars"]
            for t_int in sorted(stats.keys(), key=lambda i: target_info.get(i, ("", ""))[1].lower()):
                tguid, tname = target_info.get(t_int, (str(t_int), f"Target {t_int}"))
                print(f"\n{tname}")
                rows: list[list[str]] = []
                for filt in sorted(stats[t_int].keys()):
                    b = stats[t_int][filt]
                    rows.append([
                        filt,
                        str(b["acquired"]),
                        str(b["accepted"]),
                        str(b["rejected"]),
                        str(b["ungraded"]),
                        _mean_str(b["hfr"]),    # type: ignore[arg-type]
                        _mean_str(b["fwhm"]),   # type: ignore[arg-type]
                        _mean_str(b["ecc"]),    # type: ignore[arg-type]
                        _mean_str(b["rms"]),    # type: ignore[arg-type]
                        _mean_str(b["stars"], "{:.0f}"),  # type: ignore[arg-type]
                    ])
                widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
                sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
                fmt_row = lambda r: "|" + "|".join(f" {r[i]:<{widths[i]}} " for i in range(len(headers))) + "|"
                print(sep)
                print(fmt_row(headers))
                print(sep)
                for r in rows:
                    print(fmt_row(r))
                print(sep)
    except (OSError, sqlite3.Error) as exc:
        print(f"  Error reading SQLite database {db_path}: {exc}")


def print_target_completion(
    project_targets: list[tuple[str, dict]],
    scheduled_ids: set[str] | None = None,
    scheduled_names: set[str] | None = None,
    target_filter: str | None = None,
) -> None:
    scheduled_ids = scheduled_ids or set()
    scheduled_names = {n.strip().lower() for n in (scheduled_names or set())}
    filter_sub = target_filter.strip().lower() if target_filter else None

    print("\n=== Target Completion ===")
    if filter_sub:
        project_targets = [
            (p, t) for p, t in project_targets
            if filter_sub in str(t.get("Name") or "").lower() or filter_sub in p.lower()
        ]
    if not project_targets:
        print("  No targets returned from projects.")
        return

    for proj_name, t in project_targets:
        tid = str(t.get("Id") or "")
        name = str(t.get("Name") or "<unnamed>")
        active = bool(t.get("Active", True))
        is_sched = (tid and tid in scheduled_ids) or (name.strip().lower() in scheduled_names)

        plan = t.get("ExposurePlan") or []
        by_filter: dict[str, dict[str, float]] = {}
        has_rejected = any("Rejected" in item for item in plan if isinstance(item, dict))
        total_desired = 0
        total_acquired = 0
        total_accepted = 0
        total_rejected = 0
        total_ungraded = 0
        total_desired_sec = 0.0
        total_accepted_sec = 0.0

        for item in plan:
            if not isinstance(item, dict):
                continue
            filt = str(item.get("FilterName") or "?")
            exp = float(item.get("Exposure") or 0)
            desired = int(item.get("Desired") or 0)
            acquired = int(item.get("Acquired") or 0)
            accepted = int(item.get("Accepted") or 0)
            rejected = int(item.get("Rejected") or 0)
            ungraded = int(item.get("Ungraded") or 0)

            bucket = by_filter.setdefault(
                filt,
                {"exp": exp, "desired": 0, "acquired": 0, "accepted": 0, "rejected": 0, "ungraded": 0},
            )
            bucket["desired"] += desired
            bucket["acquired"] += acquired
            bucket["accepted"] += accepted
            bucket["rejected"] += rejected
            bucket["ungraded"] += ungraded

            total_desired += desired
            total_acquired += acquired
            total_accepted += accepted
            total_rejected += rejected
            total_ungraded += ungraded
            total_desired_sec += desired * exp
            total_accepted_sec += accepted * exp

        overall_pct = _pct_complete(total_accepted, total_desired)
        flags = []
        if not active:
            flags.append("INACTIVE")
        if is_sched:
            flags.append("SCHEDULED")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        integ_str = (
            f" | {fmt_duration(total_accepted_sec)} / {fmt_duration(total_desired_sec)}"
            if total_desired_sec > 0
            else ""
        )

        print(
            f"\n{proj_name} / {name}{flag_str}  --  "
            f"{total_accepted}/{total_desired} accepted ({overall_pct}){integ_str}"
        )

        if not by_filter:
            print("  No exposure plan entries.")
            continue

        rows: list[list[str]] = []
        for filt in sorted(by_filter):
            b = by_filter[filt]
            exp_val = b["exp"]
            exp_str = f"{int(round(exp_val))}s" if abs(exp_val - round(exp_val)) < 1e-6 else f"{exp_val:g}s"
            row = [
                filt,
                exp_str,
                str(int(b["desired"])),
                str(int(b["acquired"])),
                str(int(b["accepted"])),
            ]
            if has_rejected:
                row.append(str(int(b["rejected"])))
            row.extend([
                str(int(b["ungraded"])),
                _pct_complete(b["accepted"], b["desired"]),
            ])
            rows.append(row)

        total_row = [
            "TOTAL",
            "-",
            str(total_desired),
            str(total_acquired),
            str(total_accepted),
        ]
        if has_rejected:
            total_row.append(str(total_rejected))
        total_row.extend([str(total_ungraded), overall_pct])
        rows.append(total_row)

        headers = ["Filter", "Exp", "Desired", "Acquired", "Accepted"]
        if has_rejected:
            headers.append("Rejected")
        headers.extend(["Ungraded", "Done"])

        widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
        sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
        fmt_row = lambda r: "|" + "|".join(f" {r[i]:<{widths[i]}} " for i in range(len(headers))) + "|"

        print(sep)
        print(fmt_row(headers))
        print(sep)
        for r in rows[:-1]:
            print(fmt_row(r))
        print(sep)
        print(fmt_row(rows[-1]))
        print(sep)


def _render_preview_blocks(
    data: list[dict],
) -> tuple[list[tuple[str, str]], set[str], set[str]]:
    preview_targets: list[tuple[str, str]] = []
    scheduled_ids: set[str] = set()
    scheduled_names: set[str] = set()
    total_wait_sec = 0.0
    total_img_sec = 0.0
    grand_by_filter: dict[str, float] = defaultdict(float)
    target_totals: dict[str, float] = defaultdict(float)

    if not data:
        print("Preview returned no blocks.")
        return preview_targets, scheduled_ids, scheduled_names

    first_start = parse_iso(data[0].get("StartTime"))
    last_end = parse_iso(data[-1].get("EndTime"))
    print(f"Window: {fmt_dt(first_start)} -> {fmt_dt(last_end)} ({len(data)} blocks)\n")

    seen_ids: set[str] = set()
    for idx, block in enumerate(data, start=1):
        start = parse_iso(block.get("StartTime"))
        end = parse_iso(block.get("EndTime"))
        span_sec = max(0.0, (end - start).total_seconds()) if (start and end) else 0.0
        is_wait = bool(block.get("WaitPeriod"))
        name = block.get("Name") or ("Wait Period" if is_wait else f"Block {idx}")

        tid = block.get("Id")
        if tid:
            tid_str = str(tid)
            scheduled_ids.add(tid_str)
            if tid_str not in seen_ids:
                seen_ids.add(tid_str)
                preview_targets.append((tid_str, str(name)))
        if block.get("Name"):
            scheduled_names.add(str(block["Name"]).strip().lower())

        start_str = start.astimezone().strftime("%H:%M") if start else "??:??"
        end_str = end.astimezone().strftime("%H:%M") if end else "??:??"

        if is_wait:
            total_wait_sec += span_sec
            print(f"  {start_str}-{end_str}  ({fmt_duration(span_sec):>7})  WAIT")
            continue

        plan_str, plan_sec, by_filter = summarize_plan(block.get("ExposurePlan", []))
        total_img_sec += plan_sec
        target_totals[name] += plan_sec
        for filt, sec in by_filter.items():
            grand_by_filter[filt] += sec

        print(f"  {start_str}-{end_str}  ({fmt_duration(span_sec):>7})  {name}")
        print(f"               Plan: {plan_str}  [{fmt_duration(plan_sec)} scheduled]")

    print("\nTotals by Target:")
    for name, sec in target_totals.items():
        print(f"  - {name}: {fmt_duration(sec)}")

    print("\nTotals by Filter:")
    for filt in sorted(grand_by_filter):
        print(f"  - {filt}: {fmt_duration(grand_by_filter[filt])}")

    print(f"\nImaging time: {fmt_duration(total_img_sec)} | Wait time: {fmt_duration(total_wait_sec)}")
    return preview_targets, scheduled_ids, scheduled_names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Summarize Target Scheduler preview, target statistics, and completion "
                    "(via live HTTP API or backed-up files on /Volumes/NINA_Backup)."
    )
    parser.add_argument("--base-url", default=BASE_URL, help="Target Scheduler API base URL")
    parser.add_argument("--profile-id", default=DEFAULT_PROFILE_ID, help="Target Scheduler profile ID")
    parser.add_argument("--url", help="Explicit preview URL (overrides --base-url/--profile-id)")
    parser.add_argument(
        "--from-share",
        action="store_true",
        help=f"Read preview and DB from {DEFAULT_SHARE_DIR} (ts_preview.json + schedulerdb.sqlite)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help=f"Path to Target Scheduler schedulerdb.sqlite (default with --from-share: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--preview-file",
        type=Path,
        default=None,
        help=f"Path to saved ts_preview.json snapshot (default with --from-share: {DEFAULT_PREVIEW_FILE})",
    )
    parser.add_argument("--json-out", type=Path, help="Optional path to save raw preview JSON")
    parser.add_argument(
        "--stats",
        nargs="*",
        metavar="TARGET_ID",
        help="Show per-filter statistics (no IDs = use targets from preview, or all if no preview)",
    )
    parser.add_argument(
        "--completion",
        action="store_true",
        help="Print per-target exposure plan tables with percent completion",
    )
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="Include Draft/Inactive/Closed projects when reading completion from SQLite DB",
    )
    parser.add_argument(
        "--target", "-t",
        default=None,
        help="Filter --completion and --stats output by target/project name substring",
    )
    args = parser.parse_args(argv)

    base_url = args.base_url.rstrip("/")
    use_share = args.from_share or args.db is not None or args.preview_file is not None
    db_path: Path | None = args.db or (DEFAULT_DB_PATH if args.from_share else None)
    preview_file: Path | None = args.preview_file or (DEFAULT_PREVIEW_FILE if args.from_share else None)

    preview_data: list[dict] | None = None

    if use_share:
        if preview_file and preview_file.is_file():
            preview_data, err = load_preview_from_file(preview_file)
            if err:
                print(f"Warning: {err}", file=sys.stderr)
        elif preview_file and not (args.completion or args.stats is not None):
            print(f"Error: Preview snapshot not found: {preview_file}", file=sys.stderr)
            print("Run Sync-AstroData.ps1 on the Starfront rig to generate ts_preview.json.", file=sys.stderr)
            return 1
        elif preview_file:
            print(f"Note: Preview snapshot not found ({preview_file}); showing DB report only.")
    else:
        preview_url = args.url or f"{base_url}/profiles/{args.profile_id}/preview"
        status, fetched, err = fetch_json(preview_url)
        if status == 200 and isinstance(fetched, list):
            preview_data = fetched
        else:
            # Auto-fallback to mounted SMB share when default localhost API isn't running (e.g. on Mac)
            can_fallback = (
                not args.url
                and args.base_url == BASE_URL
                and (DEFAULT_DB_PATH.is_file() or DEFAULT_PREVIEW_FILE.is_file())
            )
            if can_fallback:
                print(f"Local API unreachable ({err or status}); falling back to {DEFAULT_SHARE_DIR}...\n")
                use_share = True
                db_path = DEFAULT_DB_PATH if DEFAULT_DB_PATH.is_file() else None
                preview_file = DEFAULT_PREVIEW_FILE if DEFAULT_PREVIEW_FILE.is_file() else None
                if preview_file:
                    preview_data, file_err = load_preview_from_file(preview_file)
                    if file_err:
                        print(f"Warning: {file_err}", file=sys.stderr)
            else:
                print(f"Error fetching preview ({err or status}): {preview_url}", file=sys.stderr)
                return 1

    if args.json_out and preview_data is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(preview_data, indent=2), encoding="utf-8")

    preview_targets: list[tuple[str, str]] = []
    scheduled_ids: set[str] = set()
    scheduled_names: set[str] = set()

    if preview_data is not None:
        preview_targets, scheduled_ids, scheduled_names = _render_preview_blocks(preview_data)

    if args.stats is not None:
        entries = [(tid, "") for tid in args.stats] if args.stats else preview_targets
        if db_path and db_path.is_file():
            print_db_target_statistics(db_path, entries, target_filter=args.target)
        elif not use_share:
            print_target_statistics(base_url, entries)
        else:
            print(f"\n[Statistics] SQLite database not found: {db_path or DEFAULT_DB_PATH}")

    if args.completion:
        if db_path and db_path.is_file():
            project_targets = load_db_project_targets(
                db_path,
                profile_id=args.profile_id,
                include_all_projects=args.all_projects,
            )
            print_target_completion(
                project_targets,
                scheduled_ids,
                scheduled_names,
                target_filter=args.target,
            )
        elif not use_share:
            project_targets = fetch_all_project_targets(base_url, args.profile_id)
            print_target_completion(
                project_targets,
                scheduled_ids,
                scheduled_names,
                target_filter=args.target,
            )
        else:
            print(f"\n[Completion] SQLite database not found: {db_path or DEFAULT_DB_PATH}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
