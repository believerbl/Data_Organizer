from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = BASE_DIR.parent
DB_PATH = Path(os.getenv("DO_DB_PATH", str(BASE_DIR / "storage_agent.db")))
QUARANTINE_DIR = Path(os.getenv("DO_QUARANTINE_DIR", str(WORKSPACE_DIR / ".quarantine")))

# AJ (Augmented Jackdaw) Integration Settings
AJ_DIR = Path(os.getenv("AJ_DIR", str(WORKSPACE_DIR.parent / "AJ")))
AJ_CORE_URL = os.getenv("AJ_CORE_URL", "http://127.0.0.1:8765")
USE_AJ_AI = os.getenv("DO_USE_AJ", "1") == "1"

# Default system folders to scan (Windows-friendly)
USER_HOME = Path.home()
DEFAULT_SCAN_TARGETS = [
    str(USER_HOME / "Downloads"),
    str(USER_HOME / "Desktop"),
    str(USER_HOME / "Documents"),
    str(USER_HOME / "Pictures"),
    str(USER_HOME / "Videos"),
]

IGNORE_DIR_NAMES = {
    "$recycle.bin",
    "system volume information",
    "appdata",
    ".git",
    "node_modules",
    ".vscode",
    ".idea",
    "__pycache__",
    ".quarantine",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    ".venv",
    "venv",
    "site-packages",
    "dist-packages",
    "myenv",
    "env",
    ".envs",
    ".cache",
    "temp",
    "tmp",
}

# Project markers & build output folders
PROJECT_MARKERS = {
    ".git",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "cargo.toml",
    "go.mod",
    "pom.xml",
    "requirements.txt",
    "cmakelists.txt",
}
BUILD_ARTIFACT_DIRS = {
    "dist",
    "build",
    "target",
    "out",
    ".next",
    ".nuxt",
    "obj",
}

# Size & age definitions
LARGE_FILE_THRESHOLD_BYTES = 100 * 1024 * 1024        # 100 MB
HUGE_FILE_THRESHOLD_BYTES = 1 * 1024 * 1024 * 1024    # 1 GB
SCREENSHOT_AGE_DAYS_THRESHOLD = 30                    # 30 days
INSTALLER_AGE_DAYS_THRESHOLD = 14                     # 14 days
OLD_FILE_DAYS_THRESHOLD = 180                         # 6 months
PERCEPTUAL_HAMMING_THRESHOLD = 6
EXTRACTED_TEXT_MAX_CHARS = 4000

# Automation & notification cadence defaults
IDLE_AUTOMATION_THRESHOLD_SECONDS = int(os.getenv("DO_IDLE_AUTOMATION_SECONDS", "180"))
WEEKLY_DIGEST_INTERVAL_SECONDS = int(os.getenv("DO_DIGEST_INTERVAL_SECONDS", str(7 * 24 * 3600)))
AUTO_PURGE_EXPIRED_QUARANTINE = os.getenv("DO_AUTO_PURGE_QUARANTINE", "0") == "1"

# Known file classifications
INSTALLER_EXTENSIONS = {".exe", ".msi", ".iso", ".dmg", ".pkg", ".deb", ".rpm", ".apk"}
ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".7z", ".rar", ".bz2", ".xz", ".tgz"}
CODE_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".html", ".css", ".java", ".c", ".cpp",
    ".h", ".hpp", ".rs", ".go", ".php", ".rb", ".swift", ".kt", ".json", ".yaml",
    ".yml", ".sql", ".toml", ".ini", ".cfg", ".sh", ".ps1", ".bat", ".md",
}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".txt", ".md", ".csv", ".rtf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff", ".svg", ".heic"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"}

# Sensitive indicators (never aggressively recommend deletion)
PROTECTED_KEYWORDS = [
    "tax", "invoice", "receipt", "passport", "visa", "resume", "contract",
    "statement", "medical", "certificate", "id_card", "license", "salary",
    "w2", "1099", "confidential", "legal", "bank", "aadhaar", "pan_card",
]

TEMP_EXPORT_PATTERNS = [
    "render", "export", "untitled", "draft", "temp", "copy",
    "final_final", "test_", "sample", "output_", "intermediate",
]
