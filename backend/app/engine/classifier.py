import re
import time
from pathlib import Path
from typing import Optional
from app.config import (
    INSTALLER_EXTENSIONS,
    ARCHIVE_EXTENSIONS,
    CODE_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    AUDIO_EXTENSIONS,
    PROTECTED_KEYWORDS,
    TEMP_EXPORT_PATTERNS,
    BUILD_ARTIFACT_DIRS,
    SCREENSHOT_AGE_DAYS_THRESHOLD,
    INSTALLER_AGE_DAYS_THRESHOLD,
)

SCREENSHOT_PATTERN = re.compile(
    r"(screenshot|screen[\s_-]?shot|snip|screen[\s_-]?capture|img_\d{4,}|dsc_\d{4,})",
    re.IGNORECASE,
)
VERSION_PATTERN = re.compile(
    r"(\sv?\d+|\(\d+\)|_v\d+|_final\d*|_latest|_copy\d*|\scopy\b|_real\b|_new\d*)",
    re.IGNORECASE,
)
TEMP_TOKEN_PATTERN = re.compile(
    r"(?:^|[_\-\s.])(render|export|untitled|draft|temp|tmp|copy|final_final|test|sample|output|intermediate)(?:[_\-\s.\d]|$)",
    re.IGNORECASE,
)


def _match_protected_keyword(filename: str, full_path_str: str, extracted_text: str) -> Optional[str]:
    lower_name = filename.lower()
    lower_path = full_path_str.lower()
    lower_text = (extracted_text or "").lower()
    for kw in PROTECTED_KEYWORDS:
        if kw in lower_name or kw in lower_path:
            return kw
    if lower_text:
        for kw in PROTECTED_KEYWORDS:
            if re.search(rf"\b{re.escape(kw)}\b", lower_text):
                return f"{kw} (content)"
    return None


def _is_build_artifact_path(path: Path, project_root: Optional[str]) -> bool:
    if not project_root:
        return False
    try:
        rel_parts = [p.lower() for p in path.relative_to(project_root).parts[:-1]]
    except Exception:
        rel_parts = [p.lower() for p in path.parts[:-1]]
    return any(part in BUILD_ARTIFACT_DIRS for part in rel_parts)


def classify_file(
    file_info: dict,
    *,
    project_root: Optional[str] = None,
    extracted_text: Optional[str] = None,
    calibration: Optional[dict] = None,
) -> dict:
    """
    Classifies a file based on content signals, project context, path, extension, semantics, and age.
    Rule priority strictly preserves protected documents & active source/project assets BEFORE
    heuristic temporary/version filename checks.
    """
    path = Path(file_info["path"])
    filename = file_info["filename"].lower()
    ext = file_info["extension"].lower()
    size = file_info["size"]
    modified_at = file_info["modified_at"]

    now = time.time()
    age_days = max(0.0, (now - modified_at) / (24 * 3600))

    cal = calibration or {}
    screenshot_days = max(7, int(cal.get("screenshot_retention_days") or SCREENSHOT_AGE_DAYS_THRESHOLD))
    installer_days = max(7, int(cal.get("installer_retention_days") or INSTALLER_AGE_DAYS_THRESHOLD))

    tags = []
    reasons = []
    category = "general"
    subcategory = "other"
    importance_score = 50
    archival_score = 50
    deletion_risk = "medium"
    confidence = 0.70

    # 1. Protected / Sensitive files ALWAYS checked first (filename, path, or extracted text)
    matched_kw = _match_protected_keyword(filename, str(path), extracted_text or "")
    if matched_kw:
        tags.append("sensitive_keyword")
        if "(content)" in matched_kw:
            tags.append("content_verified")
        reasons.append(f"Protected identifier detected: '{matched_kw}'")
        return {
            "category": "sensitive_document",
            "subcategory": "financial_or_identity",
            "importance_score": 95,
            "archival_score": 95,
            "deletion_risk": "protected",
            "confidence": 0.94 if "(content)" in matched_kw else 0.90,
            "tags": ",".join(tags),
            "reasons": "; ".join(reasons),
            "project_root": project_root,
        }

    # 2. Project Root & Source Code Protection (BEFORE temp/version filename heuristics!)
    in_build_dir = _is_build_artifact_path(path, project_root)
    if in_build_dir and ext not in CODE_EXTENSIONS:
        category = "build_artifact"
        subcategory = "generated_build"
        tags.extend(["build_output", "project_related"])
        importance_score = 15
        archival_score = 10
        deletion_risk = "low"
        confidence = 0.88
        reasons.append(f"Generated build artifact inside project '{Path(project_root).name}' build/dist output.")
    elif ext in CODE_EXTENSIONS:
        category = "source_code"
        subcategory = "development"
        tags.append("code")
        if project_root:
            tags.append("project_member")
        importance_score = 88
        archival_score = 85
        deletion_risk = "high"
        confidence = 0.93
        reasons.append("Source code or engineering configuration file. Preserved by default.")
    elif project_root and ext not in INSTALLER_EXTENSIONS:
        # Non-build assets inside an identified software project (models, datasets, schemas, docs)
        if ext in ARCHIVE_EXTENSIONS:
            category = "archive"
            subcategory = "project_archive"
            tags.extend(["compressed_archive", "project_member"])
            importance_score = 75
            archival_score = 80
            deletion_risk = "high"
            confidence = 0.82
            reasons.append(f"Archive residing inside project '{Path(project_root).name}'.")
        else:
            category = "project_asset"
            subcategory = "project_resource"
            tags.append("project_member")
            importance_score = 82
            archival_score = 80
            deletion_risk = "high"
            confidence = 0.86
            reasons.append(f"Asset belonging to project '{Path(project_root).name}'. Preserved by default.")

    # 3. Installers
    elif ext in INSTALLER_EXTENSIONS:
        category = "installer"
        tags.append("executable_installer")
        if age_days > installer_days or "download" in str(path).lower():
            subcategory = "obsolete_installer"
            importance_score = 15
            archival_score = 10
            deletion_risk = "low"
            confidence = 0.92
            reasons.append(
                f"Downloaded installer unused for {int(age_days)} days (threshold {installer_days}d). "
                "Can be re-downloaded if needed."
            )
        else:
            subcategory = "recent_installer"
            importance_score = 45
            archival_score = 25
            deletion_risk = "medium"
            confidence = 0.80
            reasons.append("Recently downloaded setup/installer.")

    # 4. Screenshots
    elif ext in IMAGE_EXTENSIONS and (SCREENSHOT_PATTERN.search(filename) or "screenshot" in str(path).lower()):
        category = "screenshot"
        tags.append("screenshot")
        if age_days > screenshot_days:
            subcategory = "aged_screenshot"
            importance_score = 25
            archival_score = 20
            deletion_risk = "low"
            confidence = 0.86
            reasons.append(
                f"Screenshot taken {int(age_days)} days ago (threshold {screenshot_days}d). "
                "Often transient reference material."
            )
        else:
            subcategory = "recent_screenshot"
            importance_score = 60
            archival_score = 45
            deletion_risk = "medium"
            confidence = 0.75
            reasons.append("Recent screenshot.")

    # 5. Temporary / Exported files (token-aware check; source code already guarded above)
    elif TEMP_TOKEN_PATTERN.search(filename) or any(
        pat in filename for pat in ("final_final", "untitled", "intermediate") if pat in TEMP_EXPORT_PATTERNS
    ):
        category = "temporary_export"
        subcategory = "draft_or_render"
        tags.append("temporary_export")
        importance_score = 20
        archival_score = 15
        deletion_risk = "low"
        confidence = 0.82
        reasons.append("Filename matches pattern of intermediate export, render, or draft.")

    # 6. Versioned / Cloned files (e.g., 'Document (1).pdf' or 'report_final2.docx')
    elif VERSION_PATTERN.search(filename):
        category = "versioned_duplicate"
        subcategory = "possible_older_version"
        tags.append("versioned_name")
        importance_score = 35
        archival_score = 30
        deletion_risk = "medium"
        confidence = 0.78
        reasons.append("Filename contains duplicate or version suffix (e.g., '(1)', '_v2', 'copy').")

    # 7. Archives outside project folders
    elif ext in ARCHIVE_EXTENSIONS:
        category = "archive"
        tags.append("compressed_archive")
        if age_days > 90 and "download" in str(path).lower():
            subcategory = "old_downloaded_archive"
            importance_score = 30
            archival_score = 45
            deletion_risk = "medium"
            confidence = 0.75
            reasons.append("Old compressed archive in downloads folder.")
        else:
            subcategory = "project_archive"
            importance_score = 65
            archival_score = 75
            deletion_risk = "medium"
            confidence = 0.72
            reasons.append("Compressed archive.")

    # 8. Media: Images, Videos, Audio
    elif ext in IMAGE_EXTENSIONS:
        category = "media"
        subcategory = "photo"
        tags.append("image")
        importance_score = 75
        archival_score = 80
        deletion_risk = "high"
        confidence = 0.82
        reasons.append("Personal or saved photo/image.")

    elif ext in VIDEO_EXTENSIONS:
        category = "media"
        subcategory = "video"
        tags.append("video")
        if size > 500 * 1024 * 1024 and age_days > 90:
            importance_score = 45
            archival_score = 70
            deletion_risk = "medium"
            confidence = 0.75
            reasons.append(f"Large video ({size // (1024*1024)} MB) not modified in {int(age_days)} days.")
        else:
            importance_score = 75
            archival_score = 80
            deletion_risk = "high"
            confidence = 0.80
            reasons.append("Video file.")

    elif ext in AUDIO_EXTENSIONS:
        category = "media"
        subcategory = "audio"
        tags.append("audio")
        importance_score = 65
        archival_score = 70
        deletion_risk = "medium"
        confidence = 0.75
        reasons.append("Audio file.")

    # 9. Documents
    elif ext in DOCUMENT_EXTENSIONS:
        category = "document"
        subcategory = "office_document"
        tags.append("document")
        importance_score = 72
        archival_score = 78
        deletion_risk = "medium"
        confidence = 0.76
        reasons.append("Document file.")

    # 10. Source folder path fallback for uncategorized files inside src/repo
    elif any(p in path.parts[:-1] for p in ("src", "repo", "projects")):
        category = "source_code"
        subcategory = "development"
        tags.append("code")
        importance_score = 85
        archival_score = 80
        deletion_risk = "high"
        confidence = 0.85
        reasons.append("File resides inside a source/project directory.")

    # Large file tag
    if size >= 100 * 1024 * 1024:
        tags.append("large_file")

    # Apply safe adaptive calibration (cannot loosen protected/high-risk source items)
    cat_adj = float(cal.get("category_confidence_adjustments", {}).get(category, 0.0))
    if deletion_risk not in ("protected", "high") and cat_adj:
        confidence = max(0.35, min(0.98, round(confidence + cat_adj, 3)))
        if cat_adj < -0.05:
            reasons.append("Confidence conservatively adjusted from your past Keep/Restore decisions.")

    return {
        "category": category,
        "subcategory": subcategory,
        "importance_score": importance_score,
        "archival_score": archival_score,
        "deletion_risk": deletion_risk,
        "confidence": confidence,
        "tags": ",".join(tags),
        "reasons": "; ".join(reasons),
        "project_root": project_root,
    }
