"""Review queue for low-confidence document classifications."""

import logging
import os

import asyncpg

logger = logging.getLogger("docvault")

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://docvault:docvault@postgres:5432/docvault",
)

REVIEW_THRESHOLD = float(os.environ.get("REVIEW_THRESHOLD", "0.80"))


async def save_for_review(
    filename: str,
    metadata: dict,
    paperless_id: int | None = None,
):
    """Save a low-confidence classification for human review."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute(
            """INSERT INTO docvault_review_queue
               (filename, paperless_id, category, subcategory, vendor, confidence, model_used, metadata_json, status)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'pending')""",
            filename,
            paperless_id,
            metadata.get("category"),
            metadata.get("subcategory"),
            metadata.get("vendor"),
            metadata.get("confidence", 0),
            metadata.get("model_used"),
            __import__("json").dumps(metadata),
        )
        logger.info(f"Queued for review: {filename} (confidence: {metadata.get('confidence')})")
    finally:
        await conn.close()


async def get_pending_reviews() -> list:
    """Get all documents pending human review."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        rows = await conn.fetch(
            """SELECT id, filename, paperless_id, category, subcategory, vendor,
                      confidence, model_used, metadata_json, status, created_at
               FROM docvault_review_queue
               WHERE status = 'pending'
               ORDER BY created_at DESC"""
        )
        return [dict(r) for r in rows]
    finally:
        await conn.close()


async def get_all_reviews(include_resolved: bool = False) -> list:
    """Get review queue items."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        if include_resolved:
            rows = await conn.fetch(
                """SELECT id, filename, paperless_id, category, subcategory, vendor,
                          confidence, model_used, status, corrected_category, corrected_subcategory, created_at
                   FROM docvault_review_queue
                   ORDER BY created_at DESC
                   LIMIT 50"""
            )
        else:
            rows = await conn.fetch(
                """SELECT id, filename, paperless_id, category, subcategory, vendor,
                          confidence, model_used, status, created_at
                   FROM docvault_review_queue
                   WHERE status = 'pending'
                   ORDER BY created_at DESC"""
            )
        return [dict(r) for r in rows]
    finally:
        await conn.close()


async def approve_review(review_id: int) -> dict:
    """Approve the AI's classification as-is."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        row = await conn.fetchrow(
            "UPDATE docvault_review_queue SET status = 'approved' WHERE id = $1 RETURNING *",
            review_id,
        )
        if row:
            logger.info(f"Review {review_id} approved")
            return dict(row)
        return {}
    finally:
        await conn.close()


async def correct_review(
    review_id: int,
    corrected_category: str,
    corrected_subcategory: str,
) -> dict:
    """Correct the AI's classification. Updates Paperless if possible."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        row = await conn.fetchrow(
            """UPDATE docvault_review_queue
               SET status = 'corrected',
                   corrected_category = $2,
                   corrected_subcategory = $3
               WHERE id = $1
               RETURNING *""",
            review_id,
            corrected_category,
            corrected_subcategory,
        )
        if row:
            logger.info(
                f"Review {review_id} corrected: {corrected_category}/{corrected_subcategory}"
            )
            return dict(row)
        return {}
    finally:
        await conn.close()


async def dismiss_review(review_id: int) -> dict:
    """Dismiss a review item (e.g., junk document)."""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        row = await conn.fetchrow(
            "UPDATE docvault_review_queue SET status = 'dismissed' WHERE id = $1 RETURNING *",
            review_id,
        )
        if row:
            logger.info(f"Review {review_id} dismissed")
            return dict(row)
        return {}
    finally:
        await conn.close()
