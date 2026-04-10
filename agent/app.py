import asyncio
import os
import shutil
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from src.agents.preprocess import preprocess, DuplicateDocumentError, update_hash_paperless_id, cleanup_orphaned_hashes
from src.agents.vision import classify_document
from src.agents.filing import PaperlessClient
from src.agents.alerts import save_alert, get_upcoming_alerts, mark_notified
from src.agents.chat import chat as chat_query
from src.agents.review import save_for_review, get_pending_reviews, get_all_reviews, approve_review, correct_review, dismiss_review, REVIEW_THRESHOLD
from src.config import PAPERLESS_URL, PAPERLESS_TOKEN

logger = logging.getLogger("docvault")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

INBOX_DIR = Path(os.environ.get("INBOX_DIR", "/watch/inbox"))
PROCESSED_DIR = Path(os.environ.get("PROCESSED_DIR", "/watch/processed"))
FAILED_DIR = Path(os.environ.get("FAILED_DIR", "/watch/failed"))
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "10"))
NTFY_URL = os.environ.get("NTFY_URL", "http://ntfy:80")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "docvault")

SUPPORTED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".tiff", ".tif", ".pdf", ".webp", ".heic", ".heif",
}


def move_file(src: Path, dest_dir: Path) -> Path:
    """Move a file across filesystems (copy + delete)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists():
        dest = dest_dir / f"{src.stem}_{int(asyncio.get_event_loop().time())}{src.suffix}"
    shutil.copy2(str(src), str(dest))
    src.unlink()
    return dest


async def send_ntfy(title: str, message: str, tags: str = "page_facing_up"):
    """Send a push notification via Ntfy."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"{NTFY_URL}/{NTFY_TOPIC}",
                headers={"Title": title, "Tags": tags},
                content=message,
            )
        logger.info(f"Notification sent: {title}")
    except Exception as e:
        logger.warning(f"Ntfy notification failed: {e}")


async def process_single_file(file_path: Path):
    """Process a single document file through the full pipeline."""
    logger.info(f"Processing: {file_path.name}")

    raw_bytes = file_path.read_bytes()

    # Step 1: Preprocess (orient, deskew, denoise, resize, dedup check)
    image_bytes = await preprocess(raw_bytes, filename=file_path.name)
    logger.info("Preprocessing complete")

    # Step 2: Classify with vision model
    metadata = await classify_document(image_bytes)
    logger.info(
        f"Classified: {metadata.category}/{metadata.subcategory} "
        f"(confidence: {metadata.confidence:.0%})"
    )

    # Step 3: File to Paperless-ngx (send original file, not preprocessed)
    paperless = PaperlessClient()
    result = await paperless.upload_document(raw_bytes, file_path.name, metadata)

    # Step 3b: Link hash to Paperless document ID
    if result.get("document_id"):
        await update_hash_paperless_id(file_path.name, result["document_id"])

    # Step 3c: Queue for review if low confidence
    needs_review = metadata.confidence < REVIEW_THRESHOLD
    if needs_review:
        await save_for_review(
            filename=file_path.name,
            metadata=metadata.model_dump(mode="json"),
            paperless_id=result.get("document_id"),
        )

    # Step 4: Save expiration alert if detected
    if metadata.expiration_date:
        await save_alert(
            document_title=metadata.suggested_filename,
            vendor=metadata.vendor,
            category=metadata.category,
            subcategory=metadata.subcategory,
            expiration_date=metadata.expiration_date,
        )
        logger.info(f"Expiration alert saved: {metadata.expiration_date}")

    # Step 5: Send push notification
    amount_str = f" | ${metadata.total_amount:.2f}" if metadata.total_amount else ""
    ntfy_title = f"{'⚠️ Review needed: ' if needs_review else 'Filed: '}{metadata.suggested_filename}"
    await send_ntfy(
        title=ntfy_title,
        message=(
            f"Category: {metadata.category}/{metadata.subcategory}\n"
            f"Vendor: {metadata.vendor or 'Unknown'}{amount_str}\n"
            f"Confidence: {metadata.confidence:.0%}"
        ),
        tags="warning,eyes" if needs_review else "white_check_mark,page_facing_up",
    )

    # Step 6: Move to processed
    dest = move_file(file_path, PROCESSED_DIR)
    logger.info(f"Moved to processed: {dest.name}")

    return metadata


async def watch_inbox():
    """Poll the inbox directory for new files."""
    for d in (INBOX_DIR, PROCESSED_DIR, FAILED_DIR):
        d.mkdir(parents=True, exist_ok=True)

    logger.info(f"Watching inbox: {INBOX_DIR} (poll every {POLL_INTERVAL}s)")

    while True:
        try:
            for file_path in sorted(INBOX_DIR.iterdir()):
                if not file_path.is_file():
                    continue
                if file_path.name.startswith("."):
                    continue
                if file_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    logger.warning(f"Skipping unsupported file: {file_path.name}")
                    continue

                try:
                    await process_single_file(file_path)
                except DuplicateDocumentError as e:
                    logger.warning(str(e))
                    move_file(file_path, PROCESSED_DIR)
                    await send_ntfy(
                        title=f"Duplicate skipped: {file_path.name}",
                        message=str(e),
                        tags="recycle,information_source",
                    )
                except Exception as e:
                    logger.error(f"Failed to process {file_path.name}: {e}")
                    try:
                        move_file(file_path, FAILED_DIR)
                    except Exception:
                        file_path.unlink(missing_ok=True)
                    await send_ntfy(
                        title=f"Processing failed: {file_path.name}",
                        message=f"Error: {str(e)[:200]}",
                        tags="x,warning",
                    )
        except Exception as e:
            logger.error(f"Watcher error: {e}")

        await asyncio.sleep(POLL_INTERVAL)


DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://docvault:docvault@postgres:5432/docvault",
)


async def ensure_tables():
    """Create DocVault tables if they don't exist. Runs on every startup."""
    import asyncpg
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS docvault_hashes (
                id SERIAL PRIMARY KEY,
                phash VARCHAR(255) UNIQUE NOT NULL,
                filename VARCHAR(512),
                paperless_id INTEGER,
                created_at TIMESTAMP DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS docvault_alerts (
                id SERIAL PRIMARY KEY,
                document_title VARCHAR(512),
                vendor VARCHAR(255),
                category VARCHAR(255),
                subcategory VARCHAR(255),
                expiration_date DATE,
                notified_7d BOOLEAN DEFAULT FALSE,
                notified_14d BOOLEAN DEFAULT FALSE,
                notified_30d BOOLEAN DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS docvault_review_queue (
                id SERIAL PRIMARY KEY,
                filename VARCHAR(512),
                paperless_id INTEGER,
                category VARCHAR(255),
                subcategory VARCHAR(255),
                vendor VARCHAR(255),
                confidence REAL,
                model_used VARCHAR(64),
                metadata_json TEXT,
                status VARCHAR(32) DEFAULT 'pending',
                corrected_category VARCHAR(255),
                corrected_subcategory VARCHAR(255),
                created_at TIMESTAMP DEFAULT NOW()
            );
        """)
        logger.info("Database tables verified")
    finally:
        await conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Ensure DB tables exist, then start the file watcher."""
    await ensure_tables()
    task = asyncio.create_task(watch_inbox())
    logger.info("DocVault Agent started")
    yield
    task.cancel()
    logger.info("DocVault Agent stopped")


app = FastAPI(title="DocVault Agent", version="0.4.0", lifespan=lifespan)

STATIC_DIR = Path(__file__).parent / "static"


@app.get("/")
async def index():
    """Serve the web upload UI."""
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/health")
async def health():
    inbox_count = len(list(INBOX_DIR.iterdir())) if INBOX_DIR.exists() else 0
    return {"status": "ok", "inbox_dir": str(INBOX_DIR), "pending_files": inbox_count}


@app.post("/process")
async def process_upload(file: UploadFile = File(...)):
    """Process a document uploaded directly via HTTP."""
    raw_bytes = await file.read()

    try:
        image_bytes = await preprocess(raw_bytes, filename=file.filename)
    except DuplicateDocumentError as e:
        return JSONResponse(status_code=409, content={"status": "duplicate", "message": str(e)})
    metadata = await classify_document(image_bytes)

    paperless = PaperlessClient()
    result = await paperless.upload_document(raw_bytes, file.filename, metadata)

    if result.get("document_id"):
        await update_hash_paperless_id(file.filename, result["document_id"])

    # Queue for review if confidence is below threshold
    needs_review = metadata.confidence < REVIEW_THRESHOLD
    if needs_review:
        await save_for_review(
            filename=file.filename,
            metadata=metadata.model_dump(mode="json"),
            paperless_id=result.get("document_id"),
        )

    if metadata.expiration_date:
        await save_alert(
            document_title=metadata.suggested_filename,
            vendor=metadata.vendor,
            category=metadata.category,
            subcategory=metadata.subcategory,
            expiration_date=metadata.expiration_date,
        )

    ntfy_title = f"{'⚠️ Review needed: ' if needs_review else 'Filed: '}{metadata.suggested_filename}"
    await send_ntfy(
        title=ntfy_title,
        message=f"Category: {metadata.category}/{metadata.subcategory}\nConfidence: {metadata.confidence:.0%}",
    )

    return {
        "status": "needs_review" if needs_review else "filed",
        "metadata": metadata.model_dump(mode="json"),
        "paperless_task": result.get("task_id"),
        "paperless_document_id": result.get("document_id"),
    }




@app.post("/hashes/cleanup")
async def hash_cleanup():
    """Remove hashes for documents deleted from Paperless. Called by n8n daily."""
    removed = await cleanup_orphaned_hashes(PAPERLESS_URL, PAPERLESS_TOKEN)
    return {"removed": len(removed), "details": removed}

@app.get("/alerts/upcoming")
async def upcoming_alerts(days: int = 30):
    """Return documents with expiration dates coming up."""
    alerts = await get_upcoming_alerts(days)
    return {"count": len(alerts), "alerts": alerts}


@app.post("/alerts/check-and-notify")
async def check_and_notify():
    """Query for upcoming expirations and send Ntfy notifications."""
    alerts = await get_upcoming_alerts(30)
    sent = []

    for alert in alerts:
        days_left = alert["days_left"]
        title = alert["document_title"]
        vendor = alert.get("vendor") or "Unknown"

        if days_left <= 7:
            urgency = "URGENT"
            tags = "rotating_light,warning"
        elif days_left <= 14:
            urgency = "Soon"
            tags = "warning,calendar"
        else:
            urgency = "Upcoming"
            tags = "calendar"

        await send_ntfy(
            title=f"{urgency}: {title} expires in {days_left} days",
            message=(
                f"Vendor: {vendor}\n"
                f"Category: {alert['category']}/{alert.get('subcategory', '')}\n"
                f"Expires: {alert['expiration_date']}"
            ),
            tags=tags,
        )

        await mark_notified(alert["id"], alert["tier"])
        sent.append({"id": alert["id"], "title": title, "days_left": days_left})

    return {"notified": len(sent), "alerts": sent}


@app.post("/chat")
async def chat_endpoint(body: dict):
    """Natural language document search."""
    question = body.get("question", "").strip()
    if not question:
        return JSONResponse(status_code=400, content={"error": "question is required"})
    try:
        result = await chat_query(question)
        return result
    except Exception as e:
        logger.error(f"Chat error: {e}")
        return JSONResponse(
            status_code=200,
            content={
                "answer": f"Sorry, I had trouble processing that request. The AI model may be warming up — please try again in a minute. (Error: {str(e)[:100]})",
                "documents": [],
                "search_params": {},
            },
        )


@app.get("/review")
async def list_reviews(all: bool = False):
    """List documents in the review queue."""
    items = await get_all_reviews(include_resolved=all)
    # Convert datetime objects for JSON serialization
    for item in items:
        for k, v in item.items():
            if hasattr(v, 'isoformat'):
                item[k] = v.isoformat()
    return {"count": len(items), "items": items}


@app.post("/review/{review_id}/approve")
async def approve_review_endpoint(review_id: int):
    """Approve the AI's classification as correct."""
    result = await approve_review(review_id)
    if not result:
        return JSONResponse(status_code=404, content={"error": "Review not found"})
    return {"status": "approved", "id": review_id}


@app.post("/review/{review_id}/correct")
async def correct_review_endpoint(review_id: int, body: dict):
    """Correct the classification with the right category/subcategory."""
    category = body.get("category", "").strip()
    subcategory = body.get("subcategory", "").strip()
    if not category or not subcategory:
        return JSONResponse(status_code=400, content={"error": "category and subcategory required"})
    result = await correct_review(review_id, category, subcategory)
    if not result:
        return JSONResponse(status_code=404, content={"error": "Review not found"})
    return {"status": "corrected", "id": review_id, "category": category, "subcategory": subcategory}


@app.post("/review/{review_id}/dismiss")
async def dismiss_review_endpoint(review_id: int):
    """Dismiss a review item (junk/irrelevant document)."""
    result = await dismiss_review(review_id)
    if not result:
        return JSONResponse(status_code=404, content={"error": "Review not found"})
    return {"status": "dismissed", "id": review_id}
