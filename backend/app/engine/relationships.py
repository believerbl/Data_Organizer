import os
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional
from app.config import PROJECT_MARKERS, PERCEPTUAL_HAMMING_THRESHOLD
from app.engine.perceptual import find_perceptual_clusters, compute_hamming_distance

_VERSION_STRIP_RE = re.compile(
    r"(?:[\s._-]*(?:\(\d+\)|v\d+|final\d*|latest|real|copy\d*|new\d*|draft\d*|backup\d*|20\d{2}))+$",
    re.IGNORECASE,
)
_ARTIFACT_TOKEN_SPLIT_RE = re.compile(r"[_\-\s.]+")


def normalize_version_stem(filename: str) -> str:
    stem = Path(filename).stem.lower().strip()
    prev = None
    while prev != stem:
        prev = stem
        stem = _VERSION_STRIP_RE.sub("", stem).strip(" _-.")
    return stem or Path(filename).stem.lower()


def _version_rank_key(row: dict) -> tuple:
    """Higher score = better candidate to retain as the latest/canonical version."""
    name = row["filename"].lower()
    score = 0
    if "final" in name or "latest" in name or "real" in name:
        score += 10
    if "copy" in name or re.search(r"\(\d+\)", name):
        score -= 15
    if "draft" in name or "old" in name:
        score -= 20
    return (score, float(row["modified_at"]), -len(name))


class ProjectDetector:
    """Memoized ancestor scanner for detecting project roots quickly across large trees."""

    def __init__(self, max_up_levels: int = 6) -> None:
        self._dir_cache: Dict[str, Optional[str]] = {}
        self._max_up = max_up_levels

    def detect_for_dir(self, dir_path: str) -> Optional[str]:
        norm = os.path.normpath(dir_path)
        if norm in self._dir_cache:
            return self._dir_cache[norm]

        visited: List[str] = []
        cur = Path(norm)
        found: Optional[str] = None
        for _ in range(self._max_up + 1):
            cur_str = str(cur)
            if cur_str in self._dir_cache:
                found = self._dir_cache[cur_str]
                break
            visited.append(cur_str)
            try:
                if cur.is_dir():
                    names = {entry.name.lower() for entry in os.scandir(cur)}
                    if names & PROJECT_MARKERS:
                        found = cur_str
                        break
            except Exception:
                pass
            if cur.parent == cur:
                break
            cur = cur.parent

        for v in visited:
            self._dir_cache[v] = found
        return found


def score_primary_candidate(row: dict) -> tuple:
    """
    Smart primary selection ranking for exact duplicates (higher = better copy to KEEP).
    Avoids keeping messy `Downloads/file (1).pdf` over organized `Documents/Projects/file.pdf`.
    """
    path_lower = str(row["path"]).lower()
    fname_lower = str(row["filename"]).lower()
    score = 0

    if row.get("deletion_risk") == "protected" or row.get("category") == "sensitive_document":
        score += 60
    if row.get("project_root") or row.get("category") in ("source_code", "project_asset"):
        score += 50
    if any(seg in path_lower for seg in ("\\documents\\", "/documents/", "\\pictures\\", "/pictures/", "\\projects\\", "/projects/")):
        score += 35
    if any(seg in path_lower for seg in ("\\downloads\\", "/downloads/", "\\temp\\", "/temp/", "\\tmp\\", "/tmp/")):
        score -= 40
    if re.search(r"(\(\d+\)|_copy|\scopy|_restored|_v\d+)", fname_lower):
        score -= 25

    # Prefer higher score, then cleaner/shorter path, then oldest created_at
    return (score, -len(path_lower), -float(row.get("created_at") or 0.0))


def pick_primary_and_duplicates(rows: List[dict]) -> tuple[dict, List[dict]]:
    ordered = sorted(rows, key=score_primary_candidate, reverse=True)
    return ordered[0], ordered[1:]


def rebuild_relationships_and_backups(conn) -> dict:
    """
    Rebuilds semantic relationships (`near_duplicate_image`, `version_chain`,
    `archive_mirror`, `project_member`, `backup_copy`) and cross-drive backup flags.
    Designed to scale cleanly to large databases by grouping in SQL before Python refinement.
    """
    now = time.time()
    conn.execute("DELETE FROM relationships")
    conn.execute("UPDATE classifications SET is_backed_up = 0, backup_locations = NULL")

    stats = {
        "backup_files_verified": 0,
        "near_duplicate_groups": 0,
        "version_chain_groups": 0,
        "archive_mirror_groups": 0,
        "project_links": 0,
    }

    rel_batch: List[tuple] = []

    # 1. Cross-drive Backup Verification for exact hashes
    dupe_hashes = conn.execute(
        """
        SELECT hash FROM files
        WHERE hash IS NOT NULL AND is_quarantined = 0 AND is_deleted = 0
        GROUP BY hash HAVING COUNT(*) > 1
        """
    ).fetchall()

    for h_row in dupe_hashes:
        copies = conn.execute(
            """
            SELECT id, path FROM files
            WHERE hash = ? AND is_quarantined = 0 AND is_deleted = 0
            """,
            (h_row["hash"],),
        ).fetchall()
        drives = defaultdict(list)
        for c in copies:
            drv = (os.path.splitdrive(c["path"])[0] or "/").upper()
            drives[drv].append(c)

        if len(drives) > 1:
            for c in copies:
                c_drv = (os.path.splitdrive(c["path"])[0] or "/").upper()
                other_copies = [o for o_drv, lst in drives.items() if o_drv != c_drv for o in lst]
                if other_copies:
                    locs = "; ".join(o["path"] for o in other_copies[:3])
                    conn.execute(
                        "UPDATE classifications SET is_backed_up = 1, backup_locations = ? WHERE file_id = ?",
                        (locs, c["id"]),
                    )
                    rel_batch.append((
                        c["id"],
                        other_copies[0]["id"],
                        "backup_copy",
                        f"backup:{h_row['hash'][:12]}",
                        0.99,
                        f"Verified identical copy on {os.path.splitdrive(other_copies[0]['path'])[0] or 'secondary volume'}",
                        now,
                    ))
                    stats["backup_files_verified"] += 1

    # 2. Perceptual Near-Duplicate Images (excluding exact SHA-256 twins)
    img_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT f.id, f.path, f.filename, f.size, f.created_at, f.modified_at, f.hash,
                   cm.visual_hash, cm.width, cm.height, cm.exif_date,
                   c.category, c.deletion_risk, c.project_root
            FROM files f
            JOIN content_meta cm ON f.id = cm.file_id
            JOIN classifications c ON f.id = c.file_id
            WHERE cm.is_image = 1 AND cm.visual_hash IS NOT NULL
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()
    ]
    clusters = find_perceptual_clusters(img_rows, max_distance=PERCEPTUAL_HAMMING_THRESHOLD)
    for idx, cluster in enumerate(clusters):
        # Skip clusters that are purely identical SHA-256 files already handled as exact duplicates
        unique_hashes = {r["hash"] for r in cluster if r.get("hash")}
        if len(unique_hashes) == 1 and len(cluster) == sum(1 for r in cluster if r.get("hash")):
            continue

        # Keep highest pixel resolution, then smart path score
        ordered = sorted(
            cluster,
            key=lambda r: (
                int((r.get("width") or 0) * (r.get("height") or 0)),
                score_primary_candidate(r),
            ),
            reverse=True,
        )
        keeper = ordered[0]
        group_id = f"pdup:{keeper['id']}"
        stats["near_duplicate_groups"] += 1
        for dup in ordered[1:]:
            if keeper.get("hash") and dup.get("hash") == keeper.get("hash"):
                continue
            dist = compute_hamming_distance(str(keeper["visual_hash"]), str(dup["visual_hash"]))
            rel_batch.append((
                dup["id"],
                keeper["id"],
                "near_duplicate_image",
                group_id,
                round(max(0.65, 1.0 - (dist * 0.04)), 2),
                f"Perceptual dHash distance {dist} vs '{keeper['filename']}' ({keeper.get('width')}x{keeper.get('height')})",
                now,
            ))

    # 3. Semantic Archive Mirrors (identical archive_hash, different file bytes or name)
    arch_groups = conn.execute(
        """
        SELECT cm.archive_hash, COUNT(*) as cnt
        FROM content_meta cm
        JOIN files f ON cm.file_id = f.id
        WHERE cm.is_archive = 1 AND cm.archive_hash IS NOT NULL
          AND f.is_quarantined = 0 AND f.is_deleted = 0
        GROUP BY cm.archive_hash
        HAVING cnt > 1
        """
    ).fetchall()
    for ag in arch_groups:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT f.id, f.path, f.filename, f.size, f.created_at, f.modified_at, f.hash,
                       cm.archive_file_count, c.category, c.deletion_risk, c.project_root
                FROM content_meta cm
                JOIN files f ON cm.file_id = f.id
                JOIN classifications c ON f.id = c.file_id
                WHERE cm.archive_hash = ? AND f.is_quarantined = 0 AND f.is_deleted = 0
                """,
                (ag["archive_hash"],),
            ).fetchall()
        ]
        keeper, others = pick_primary_and_duplicates(rows)
        group_id = f"arch:{ag['archive_hash'][:12]}"
        stats["archive_mirror_groups"] += 1
        for o in others:
            if keeper.get("hash") and o.get("hash") == keeper.get("hash"):
                continue
            rel_batch.append((
                o["id"],
                keeper["id"],
                "archive_mirror",
                group_id,
                0.91,
                f"Contains identical {o.get('archive_file_count') or '?'} archived entries as '{keeper['filename']}'",
                now,
            ))

    # 4. Version Chains in the same folder (`report.pdf`, `report_final.pdf`, `report_final2.pdf`)
    version_cursor = conn.execute(
        """
        SELECT f.id, f.path, f.filename, f.extension, f.modified_at
        FROM files f
        JOIN classifications c ON f.id = c.file_id
        WHERE f.is_quarantined = 0 AND f.is_deleted = 0
          AND c.category NOT IN ('source_code', 'project_asset', 'sensitive_document')
        """
    )
    by_family: dict[tuple[str, str, str], List[dict]] = defaultdict(list)
    for row in version_cursor:
        parent = str(Path(row["path"]).parent).lower()
        norm_stem = normalize_version_stem(row["filename"])
        by_family[(parent, norm_stem, row["extension"].lower())].append({
            "id": row["id"],
            "filename": row["filename"],
            "modified_at": row["modified_at"],
        })

    for (parent, norm_stem, _ext), fam in by_family.items():
        if len(fam) < 2:
            continue
        ordered = sorted(fam, key=_version_rank_key, reverse=True)
        keeper = ordered[0]
        group_id = f"ver:{keeper['id']}"
        stats["version_chain_groups"] += 1
        for older in ordered[1:]:
            rel_batch.append((
                older["id"],
                keeper["id"],
                "version_chain",
                group_id,
                0.80,
                f"Appears to be an earlier/alternate version in family '{norm_stem}' (newest retained: '{keeper['filename']}')",
                now,
            ))

    # 5. Project Member & Cross-Folder Related Artifacts (e.g., Opal/ + opal-build.zip / opal-demo.mp4)
    project_roots = conn.execute(
        """
        SELECT DISTINCT project_root FROM classifications
        WHERE project_root IS NOT NULL AND project_root != ''
        """
    ).fetchall()
    project_map = {Path(r["project_root"]).name.lower(): r["project_root"] for r in project_roots if len(Path(r["project_root"]).name) >= 3}

    if project_map:
        proj_files = conn.execute(
            """
            SELECT f.id, c.project_root
            FROM files f JOIN classifications c ON f.id = c.file_id
            WHERE c.project_root IS NOT NULL AND f.is_quarantined = 0 AND f.is_deleted = 0
            LIMIT 25000
            """
        ).fetchall()
        for pf in proj_files:
            rel_batch.append((
                pf["id"],
                None,
                "project_member",
                f"proj:{pf['project_root']}",
                0.95,
                f"Member of project '{Path(pf['project_root']).name}'",
                now,
            ))
            stats["project_links"] += 1

        # Match external archives/videos whose filename contains a known project folder name
        loose_artifacts = conn.execute(
            """
            SELECT f.id, f.filename, c.category
            FROM files f JOIN classifications c ON f.id = c.file_id
            WHERE c.project_root IS NULL
              AND c.category IN ('archive', 'media', 'temporary_export')
              AND f.is_quarantined = 0 AND f.is_deleted = 0
            """
        ).fetchall()

        single_token_projects = {
            pname: proot
            for pname, proot in project_map.items()
            if not _ARTIFACT_TOKEN_SPLIT_RE.search(pname)
        }
        multi_word_names = sorted(
            (pname for pname in project_map if pname not in single_token_projects),
            key=len,
            reverse=True,
        )
        multi_word_regex = (
            re.compile(
                rf"(?:^|[_\-\s])({'|'.join(re.escape(p) for p in multi_word_names)})(?:[_\-\s.]|$)"
            )
            if multi_word_names
            else None
        )

        for la in loose_artifacts:
            lname = la["filename"].lower()
            matched_proot = None
            for tok in _ARTIFACT_TOKEN_SPLIT_RE.split(lname):
                if tok in single_token_projects:
                    matched_proot = single_token_projects[tok]
                    break
            if matched_proot is None and multi_word_regex is not None:
                m = multi_word_regex.search(lname)
                if m:
                    matched_proot = project_map.get(m.group(1))
            if matched_proot is not None:
                rel_batch.append((
                    la["id"],
                    None,
                    "project_artifact",
                    f"proj:{matched_proot}",
                    0.78,
                    f"External {la['category']} matching project '{Path(matched_proot).name}'",
                    now,
                ))
                stats["project_links"] += 1

    if rel_batch:
        conn.executemany(
            """
            INSERT INTO relationships (
                source_file_id, target_file_id, relationship_type, group_id,
                confidence, details, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rel_batch,
        )

    conn.commit()
    return stats
