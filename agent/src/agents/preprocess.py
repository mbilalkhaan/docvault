import io
import logging
import os

import cv2
import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
import imagehash
import asyncpg

# Register HEIF/HEIC opener so PIL can handle Apple photos
register_heif_opener()

logger = logging.getLogger("docvault")

MAX_IMAGE_DIMENSION = 1536
MAX_IMAGE_BYTES = 500_000
DESKEW_ANGLE_THRESHOLD = 0.5

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://docvault:docvault@postgres:5432/docvault",
)


class DuplicateDocumentError(Exception):
    """Raised when a duplicate document is detected."""
    pass


def pdf_to_image(pdf_bytes: bytes, page_num: int = 0) -> bytes:
    """Convert a PDF page to a JPEG image."""
    import fitz
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    page = doc[min(page_num, len(doc) - 1)]
    pix = page.get_pixmap(dpi=200)
    img_bytes = pix.tobytes("jpeg")
    doc.close()
    return img_bytes


def auto_orient(img: Image.Image) -> Image.Image:
    """Fix orientation based on EXIF data (common with phone photos)."""
    return ImageOps.exif_transpose(img) or img


def deskew(img_array: np.ndarray) -> np.ndarray:
    """Detect and correct skew in a document image."""
    gray = cv2.cvtColor(img_array, cv2.COLOR_RGB2GRAY)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    coords = np.column_stack(np.where(binary > 0))
    if len(coords) < 100:
        return img_array

    angle = cv2.minAreaRect(coords)[-1]
    if angle < -45:
        angle = -(90 + angle)
    else:
        angle = -angle

    if abs(angle) < DESKEW_ANGLE_THRESHOLD or abs(angle) > 15:
        return img_array

    logger.info(f"Deskewing by {angle:.1f} degrees")
    h, w = img_array.shape[:2]
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(
        img_array, matrix, (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )


def denoise(img_array: np.ndarray) -> np.ndarray:
    """Light denoising to clean up camera noise without blurring text."""
    return cv2.fastNlMeansDenoisingColored(img_array, None, 6, 6, 7, 21)


def enhance_contrast(img_array: np.ndarray) -> np.ndarray:
    """Apply CLAHE (adaptive histogram equalization) to improve text contrast."""
    lab = cv2.cvtColor(img_array, cv2.COLOR_RGB2LAB)
    l_channel = lab[:, :, 0]
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    lab[:, :, 0] = clahe.apply(l_channel)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)


def resize_image(img: Image.Image) -> Image.Image:
    """Resize to fit within the model's context window."""
    w, h = img.size
    if max(w, h) <= MAX_IMAGE_DIMENSION:
        return img
    ratio = MAX_IMAGE_DIMENSION / max(w, h)
    new_w, new_h = int(w * ratio), int(h * ratio)
    return img.resize((new_w, new_h), Image.LANCZOS)


def to_jpeg_bytes(img: Image.Image, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    """Convert PIL Image to JPEG bytes, reducing quality if needed."""
    buf = io.BytesIO()
    quality = 85
    img.save(buf, format="JPEG", quality=quality)
    while buf.tell() > max_bytes and quality > 30:
        buf = io.BytesIO()
        quality -= 10
        img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def compute_phash(img: Image.Image) -> str:
    """Compute perceptual hash for duplicate detection."""
    return str(imagehash.phash(img, hash_size=16))


async def check_duplicate(phash: str, filename: str) -> bool:
    """Check if this document has been processed before. Returns True if duplicate."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        existing = await conn.fetchval(
            "SELECT filename FROM docvault_hashes WHERE phash = $1", phash,
        )
        if existing:
            return True
        await conn.execute(
            "INSERT INTO docvault_hashes (phash, filename) VALUES ($1, $2)",
            phash, filename,
        )
        return False
    finally:
        await conn.close()


async def update_hash_paperless_id(filename: str, paperless_id: int):
    """Link a hash entry to its Paperless document ID."""
    pid = int(paperless_id)
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute(
            "UPDATE docvault_hashes SET paperless_id = $1 WHERE filename = $2",
            pid, filename,
        )
    finally:
        await conn.close()


async def cleanup_orphaned_hashes(paperless_url: str, paperless_token: str) -> list:
    """Remove hashes whose Paperless documents no longer exist."""
    import httpx
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        rows = await conn.fetch(
            "SELECT id, filename, paperless_id FROM docvault_hashes WHERE paperless_id IS NOT NULL"
        )
        removed = []
        headers = {"Authorization": f"Token {paperless_token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            for row in rows:
                resp = await client.get(
                    f"{paperless_url}/api/documents/{row['paperless_id']}/",
                    headers=headers,
                )
                if resp.status_code == 404:
                    await conn.execute(
                        "DELETE FROM docvault_hashes WHERE id = $1", row["id"]
                    )
                    removed.append({
                        "filename": row["filename"],
                        "paperless_id": row["paperless_id"],
                    })
        return removed
    finally:
        await conn.close()


async def preprocess(
    raw_bytes: bytes,
    filename: str = "unknown",
    skip_duplicate_check: bool = False,
) -> bytes:
    """Full preprocessing pipeline: orient, deskew, denoise, enhance, resize.

    Returns JPEG bytes ready for the vision model.
    Raises DuplicateDocumentError if the document was already processed.
    """
    # Step 1: Handle PDFs (check magic bytes OR filename extension)
    is_pdf = (
        raw_bytes[:5] == b'%PDF-'
        or b'%PDF-' in raw_bytes[:1024]
        or filename.lower().endswith('.pdf')
    )
    if is_pdf:
        logger.info("Converting PDF to image (page 1)")
        raw_bytes = pdf_to_image(raw_bytes)

    # Step 2: Open and auto-orient
    img = Image.open(io.BytesIO(raw_bytes))
    img = auto_orient(img)
    img = img.convert("RGB")

    # Step 3: Duplicate check (before expensive processing)
    if not skip_duplicate_check:
        phash = compute_phash(img)
        is_dup = await check_duplicate(phash, filename)
        if is_dup:
            raise DuplicateDocumentError(
                f"Duplicate detected: {filename} (hash: {phash})"
            )
        logger.info(f"Perceptual hash: {phash}")

    # Step 4: OpenCV processing
    img_array = np.array(img)
    img_array = deskew(img_array)
    img_array = denoise(img_array)
    img_array = enhance_contrast(img_array)

    # Step 5: Back to PIL, resize, and export
    img = Image.fromarray(img_array)
    img = resize_image(img)

    return to_jpeg_bytes(img)
