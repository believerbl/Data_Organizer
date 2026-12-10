import hashlib
import json
import os
import re
import tarfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Optional
from app.config import (
    ARCHIVE_EXTENSIONS,
    CODE_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    EXTRACTED_TEXT_MAX_CHARS,
)
from app.engine.hasher import is_cloud_placeholder

_MAX_EXTRACT_FILE_BYTES = 15 * 1024 * 1024  # Cap heavy text extraction at 15 MB


def _clean_text(raw: str, limit: int = EXTRACTED_TEXT_MAX_CHARS) -> str:
    collapsed = re.sub(r"\s+", " ", raw).strip()
    return collapsed[:limit]


def _extract_office_xml(file_path: str, ext: str) -> Optional[str]:
    target_prefixes = {
        ".docx": ("word/document.xml",),
        ".pptx": ("ppt/slides/slide",),
        ".xlsx": ("xl/sharedStrings.xml",),
    }.get(ext, ())
    if not target_prefixes:
        return None
    try:
        chunks = []
        with zipfile.ZipFile(file_path, "r") as zf:
            for name in zf.namelist():
                if any(name.startswith(pref) and name.endswith(".xml") for pref in target_prefixes):
                    raw_xml = zf.read(name)
                    root = ET.fromstring(raw_xml)
                    texts = [elem.text for elem in root.iter() if elem.text and elem.text.strip()]
                    if texts:
                        chunks.append(" ".join(texts))
                    if sum(len(c) for c in chunks) >= EXTRACTED_TEXT_MAX_CHARS:
                        break
        return _clean_text(" ".join(chunks)) if chunks else None
    except Exception:
        return None


def _extract_pdf_text(file_path: str) -> Optional[str]:
    # Optional fast pypdf / fitz if installed; otherwise lightweight printable literal scan
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(file_path)
        parts = []
        for page in reader.pages[:4]:
            txt = page.extract_text() or ""
            if txt:
                parts.append(txt)
            if sum(len(p) for p in parts) >= EXTRACTED_TEXT_MAX_CHARS:
                break
        if parts:
            return _clean_text(" ".join(parts))
    except Exception:
        pass

    try:
        with open(file_path, "rb") as f:
            head = f.read(256 * 1024)
        # Extract parenthesized PDF text tokens and readable ASCII runs
        tokens = re.findall(rb"\(([^\(\)\\]{3,120})\)", head)
        if tokens:
            decoded = " ".join(t.decode("latin-1", errors="ignore") for t in tokens[:250])
            cleaned = _clean_text(decoded)
            if len(cleaned) >= 12:
                return cleaned
    except Exception:
        pass
    return None


def extract_text_snippet(file_path: str, ext: str, size: int) -> Optional[str]:
    """Extracts a bounded text snippet for semantic search & sensitive-content detection."""
    if size <= 0 or size > _MAX_EXTRACT_FILE_BYTES or is_cloud_placeholder(file_path):
        return None

    ext = ext.lower()
    if ext in (".docx", ".pptx", ".xlsx"):
        return _extract_office_xml(file_path, ext)
    if ext == ".pdf":
        return _extract_pdf_text(file_path)

    plain_text_exts = {".txt", ".md", ".csv", ".rtf", ".log", ".json", ".toml", ".yaml", ".yml"} | CODE_EXTENSIONS
    if ext in plain_text_exts and size <= 2 * 1024 * 1024:
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                return _clean_text(f.read(EXTRACTED_TEXT_MAX_CHARS * 2))
        except Exception:
            return None
    return None


def extract_archive_meta(file_path: str, ext: str) -> Optional[dict]:
    """
    Safely inspects `.zip` / `.tar*` archives without extracting to disk.
    Computes a deterministic `archive_hash` from sorted `(normalized_name, size)` pairs
    so semantically identical archives (`project-final.zip` vs `project-final-2.zip`) match.
    """
    ext = ext.lower()
    if ext not in ARCHIVE_EXTENSIONS or is_cloud_placeholder(file_path):
        return None

    entries = []
    try:
        if ext == ".zip":
            with zipfile.ZipFile(file_path, "r") as zf:
                for info in zf.infolist():
                    if not info.is_dir():
                        entries.append((info.filename.replace("\\", "/").strip("/"), int(info.file_size)))
        elif ext in (".tar", ".gz", ".tgz", ".bz2", ".xz") and tarfile.is_tarfile(file_path):
            with tarfile.open(file_path, "r:*") as tf:
                for member in tf.getmembers():
                    if member.isfile():
                        entries.append((member.name.replace("\\", "/").strip("/"), int(member.size)))
        else:
            return {"is_archive": 1, "archive_file_count": None, "archive_manifest": None, "archive_hash": None}
    except Exception:
        return {"is_archive": 1, "archive_file_count": None, "archive_manifest": None, "archive_hash": None}

    entries.sort(key=lambda item: (item[0], item[1]))
    hasher = hashlib.sha256()
    for name, sz in entries:
        hasher.update(f"{name}:{sz}\n".encode("utf-8", errors="ignore"))

    manifest = {
        "total_entries": len(entries),
        "total_uncompressed_bytes": sum(sz for _, sz in entries),
        "sample_entries": [{"name": n, "size": sz} for n, sz in entries[:25]],
    }
    return {
        "is_archive": 1,
        "archive_file_count": len(entries),
        "archive_manifest": json.dumps(manifest, ensure_ascii=False),
        "archive_hash": hasher.hexdigest() if entries else None,
    }


def extract_file_content(file_path: str, ext: str, size: int) -> dict:
    """Extracts text and/or archive manifest safely."""
    out: dict = {}
    ext = ext.lower()
    if ext in ARCHIVE_EXTENSIONS:
        arch = extract_archive_meta(file_path, ext)
        if arch:
            out.update(arch)
    elif ext in DOCUMENT_EXTENSIONS or ext in CODE_EXTENSIONS:
        txt = extract_text_snippet(file_path, ext, size)
        if txt:
            out["extracted_text"] = txt
    return out
