import base64
import httpx

import logging

from ..config import (
    LITELLM_BASE_URL,
    LITELLM_API_KEY,
    MODEL_DEFAULT,
    MODEL_ESCALATION,
    CONFIDENCE_THRESHOLD,
    get_taxonomy_prompt,
)
from ..models.document import DocumentMetadata

logger = logging.getLogger("docvault")

SYSTEM_PROMPT = """You are a document classification and extraction agent. Given the image of a document:

1. CLASSIFY into EXACTLY one category/subcategory pair from the list below.
   Use real-world knowledge to determine intent:
   - A "Lenscrafters" receipt → Medical/Vision & Eye Care
   - An "EZ-Pass" statement → Automotive/Tolls & Parking
   - A birth certificate → Legal/Identification Documents
   - A diploma or degree → Education/Diplomas & Degrees
   - A passport or ID card → Legal/Identification Documents
   - A warranty card → Household/Appliance Warranties
   - A college/university tuition bill or statement → Education/Tuition & Fees
   - A transcript or grade report → Education/Transcripts & Records
   - A scholarship or financial aid letter → Education/Financial Aid & Scholarships
   - A bank account statement (checking/savings) → Financial/Bank Statements
   - A cloud/hosting/SaaS invoice (RunPod, AWS, Azure) → Financial/Invoices
   - A utility bill (water, electric, gas, sewer) → Household/Utility Bills
   - A lease or rental agreement → Legal/Contracts
   - An airline ticket or boarding pass (Emirates, Delta, United, Airblue, PIA, etc.) → Personal/Travel Documents
   - A flight itinerary or e-ticket confirmation → Personal/Travel Documents
   - Travel insurance policy → Personal/Travel Documents
   - A hotel booking or receipt → Personal/Travel Documents

   IMPORTANT: A tuition bill or education-related payment from a college or university
   is NOT a bank statement. Only classify as "Bank Statements" if the document is an
   actual statement FROM a bank showing account balances and transactions.

   IMPORTANT: Airlines (Emirates, Delta, United, Airblue, PIA, Southwest, etc.) are NOT
   automotive. Airline tickets, boarding passes, and flight itineraries belong in
   Personal/Travel Documents, NOT Automotive/Service Records.

   The "category" field must be ONLY the top-level name (e.g. "Legal").
   The "subcategory" field must be ONLY the subcategory name (e.g. "Identification Documents").
   Do NOT combine them or invent new categories.

Available categories:
{taxonomy}

2. EXTRACT metadata as JSON with these exact fields:
   - category: top-level category ONLY (e.g. "Legal", "Medical", "Financial")
   - subcategory: subcategory ONLY (e.g. "Identification Documents", "Retail Receipts")
   - document_date: primary date (YYYY-MM-DD or null)
   - vendor: business or organization name
   - total_amount: total cost (number or null)
   - expiration_date: expiration or renewal date (YYYY-MM-DD or null)
   - summary: 1-sentence description
   - confidence: your confidence 0.0-1.0
   - suggested_filename: format as date_vendor_subcategory_amount.pdf
   - suggested_path: format as Category/Subcategory/Year/

Respond ONLY with valid JSON. No markdown, no explanation."""


async def _call_vision_model(
    image_bytes: bytes,
    model: str,
) -> DocumentMetadata:
    """Send a preprocessed document image to a vision model."""

    b64_image = base64.b64encode(image_bytes).decode("utf-8")
    taxonomy = get_taxonomy_prompt()

    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": SYSTEM_PROMPT.format(taxonomy=taxonomy),
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{b64_image}",
                        },
                    },
                    {
                        "type": "text",
                        "text": "Classify this document and extract metadata.",
                    },
                ],
            },
        ],
        "max_tokens": 1024,
        "temperature": 0.1,
    }

    async with httpx.AsyncClient(timeout=300.0) as client:
        response = await client.post(
            f"{LITELLM_BASE_URL}/chat/completions",
            json=payload,
            headers={
                "Authorization": f"Bearer {LITELLM_API_KEY}",
                "Content-Type": "application/json",
            },
        )
        response.raise_for_status()

    result = response.json()
    content = result["choices"][0]["message"]["content"]

    content = content.strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[1]
        content = content.rsplit("```", 1)[0]

    metadata = DocumentMetadata.model_validate_json(content)
    return metadata


async def classify_document(
    image_bytes: bytes,
    model: str = MODEL_DEFAULT,
) -> DocumentMetadata:
    """Classify a document with automatic escalation to the larger model."""

    metadata = await _call_vision_model(image_bytes, model)
    logger.info(
        f"[{model}] confidence={metadata.confidence:.2f} "
        f"category={metadata.category}/{metadata.subcategory}"
    )

    # Escalate to 72B if confidence is below threshold and we're on the default model
    if (
        metadata.confidence < CONFIDENCE_THRESHOLD
        and model == MODEL_DEFAULT
        and MODEL_ESCALATION
    ):
        logger.info(
            f"Confidence {metadata.confidence:.2f} < {CONFIDENCE_THRESHOLD} — "
            f"escalating to {MODEL_ESCALATION}"
        )
        escalated = await _call_vision_model(image_bytes, MODEL_ESCALATION)
        logger.info(
            f"[{MODEL_ESCALATION}] confidence={escalated.confidence:.2f} "
            f"category={escalated.category}/{escalated.subcategory}"
        )
        # Use the escalated result if it's more confident
        if escalated.confidence >= metadata.confidence:
            escalated.model_used = MODEL_ESCALATION
            return escalated
        logger.info("Escalated model not more confident — keeping original result")

    metadata.model_used = model
    return metadata
