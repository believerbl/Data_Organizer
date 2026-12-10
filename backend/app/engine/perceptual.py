from collections import defaultdict
from pathlib import Path
from typing import List
from PIL import Image
import imagehash
from app.config import IMAGE_EXTENSIONS, PERCEPTUAL_HAMMING_THRESHOLD
from app.engine.hasher import is_cloud_placeholder


def compute_image_meta(file_path: str) -> dict | None:
    """
    Extracts image dimensions, EXIF date (if available), and perceptual dHash
    for visual similarity detection. Skips offline cloud placeholders.
    """
    path = Path(file_path)
    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        return None

    if is_cloud_placeholder(file_path):
        return None

    try:
        with Image.open(file_path) as img:
            width, height = img.size
            exif_date = None
            try:
                exif = img.getexif()
                if exif:
                    # 36867 = DateTimeOriginal, 306 = DateTime
                    raw_dt = exif.get(36867) or exif.get(306)
                    if raw_dt:
                        exif_date = str(raw_dt)[:32]
            except Exception:
                pass

            rgb_img = img.convert("RGB")
            dhash_val = str(imagehash.dhash(rgb_img))
            return {
                "is_image": 1,
                "width": width,
                "height": height,
                "visual_hash": dhash_val,
                "exif_date": exif_date,
            }
    except Exception:
        return None


def compute_hamming_distance(hash1: str, hash2: str) -> int:
    """
    Computes Hamming distance between two 64-bit perceptual hex hashes.
    Distance 0 = identical visual representation.
    Distance <= 6 = very high visual similarity (crop/re-encode/resize).
    """
    try:
        if len(hash1) == len(hash2) == 16:
            return (int(hash1, 16) ^ int(hash2, 16)).bit_count()
        h1 = imagehash.hex_to_hash(hash1)
        h2 = imagehash.hex_to_hash(hash2)
        return h1 - h2
    except Exception:
        return 999


def find_perceptual_clusters(
    image_rows: List[dict],
    max_distance: int = PERCEPTUAL_HAMMING_THRESHOLD,
) -> List[List[dict]]:
    """
    Fast O(N)-like perceptual near-duplicate clustering using 4 x 16-bit prefix bands
    plus union-find. By the pigeonhole principle, hashes within small Hamming distance
    share at least one 4-hex-char band (guaranteed for <= 3; high recall up to 6 using
    overlapping 4-char slices).
    """
    valid = [r for r in image_rows if r.get("visual_hash") and len(str(r["visual_hash"])) >= 16]
    n = len(valid)
    if n < 2:
        return []

    buckets: dict[tuple[int, str], List[int]] = defaultdict(list)
    for idx, row in enumerate(valid):
        vh = str(row["visual_hash"])[:16]
        # 4 non-overlapping 4-char bands + 2 offset bands for strong recall up to distance=6
        bands = (
            (0, vh[0:4]),
            (1, vh[4:8]),
            (2, vh[8:12]),
            (3, vh[12:16]),
            (4, vh[2:6]),
            (5, vh[10:14]),
        )
        for band in bands:
            buckets[band].append(idx)

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    checked_pairs: set[tuple[int, int]] = set()
    for indices in buckets.values():
        if len(indices) < 2:
            continue
        # Cap degenerate all-black/all-white bucket explosion while preserving normal similarity
        if len(indices) > 250:
            indices = indices[:250]
        for i_pos in range(len(indices)):
            i = indices[i_pos]
            hi = str(valid[i]["visual_hash"])
            for j_pos in range(i_pos + 1, len(indices)):
                j = indices[j_pos]
                pair = (i, j) if i < j else (j, i)
                if pair in checked_pairs:
                    continue
                checked_pairs.add(pair)
                if compute_hamming_distance(hi, str(valid[j]["visual_hash"])) <= max_distance:
                    union(i, j)

    grouped: dict[int, List[dict]] = defaultdict(list)
    for idx, row in enumerate(valid):
        grouped[find(idx)].append(row)

    return [members for members in grouped.values() if len(members) > 1]
