import asyncpg
import os
from datetime import date
from typing import Optional

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://docvault:docvault@postgres:5432/docvault",
)


async def _connect():
    return await asyncpg.connect(DATABASE_URL)


async def save_alert(
    document_title: str,
    vendor: Optional[str],
    category: str,
    subcategory: Optional[str],
    expiration_date: date,
):
    """Save an expiration alert when the agent detects one."""
    conn = await _connect()
    try:
        await conn.execute(
            """INSERT INTO docvault_alerts
               (document_title, vendor, category, subcategory, expiration_date)
               VALUES ($1, $2, $3, $4, $5)""",
            document_title, vendor, category, subcategory, expiration_date,
        )
    finally:
        await conn.close()


async def get_upcoming_alerts(days: int = 30):
    """Return alerts expiring within the next N days that need notification."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            """SELECT id, document_title, vendor, category, subcategory,
                      expiration_date,
                      (expiration_date - CURRENT_DATE) AS days_left,
                      notified_30d, notified_14d, notified_7d
               FROM docvault_alerts
               WHERE expiration_date >= CURRENT_DATE
                 AND expiration_date <= CURRENT_DATE + $1 * INTERVAL '1 day'
               ORDER BY expiration_date ASC""",
            days,
        )
        results = []
        for r in rows:
            d = dict(r)
            raw = d["days_left"]
            dl = raw.days if hasattr(raw, "days") else int(raw) if raw else 0
            if dl <= 7 and not d["notified_7d"]:
                d["tier"] = "7d"
            elif dl <= 14 and not d["notified_14d"]:
                d["tier"] = "14d"
            elif dl <= 30 and not d["notified_30d"]:
                d["tier"] = "30d"
            else:
                continue
            d["days_left"] = dl
            d["expiration_date"] = d["expiration_date"].isoformat()
            del d["notified_30d"]
            del d["notified_14d"]
            del d["notified_7d"]
            results.append(d)
        return results
    finally:
        await conn.close()


async def mark_notified(alert_id: int, tier: str):
    """Mark an alert as notified for a given tier and all less-urgent tiers."""
    cascade = {
        "7d": ["notified_7d", "notified_14d", "notified_30d"],
        "14d": ["notified_14d", "notified_30d"],
        "30d": ["notified_30d"],
    }
    cols = cascade.get(tier)
    if not cols:
        raise ValueError(f"Invalid tier: {tier}")
    sets = ", ".join(f"{c} = TRUE" for c in cols)
    conn = await _connect()
    try:
        await conn.execute(
            f"UPDATE docvault_alerts SET {sets} WHERE id = $1",
            alert_id,
        )
    finally:
        await conn.close()
