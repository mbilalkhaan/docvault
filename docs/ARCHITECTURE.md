# Architecture

DocVault is a multi-container pipeline that processes documents through five stages: **Ingestion → Inference → Storage → Review → Interaction**.

## System Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│                        USER ENTRY POINTS                            │
│  🌐 Web Dashboard (8001)  │  📡 REST API  │  📂 Inbox Directory    │
└───────────┬────────────────┴───────┬───────┴───────┬────────────────┘
            └────────────────────────┴───────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    AGENT WORKER (FastAPI)                            │
│                                                                     │
│  ┌───────────┐  ┌────────────┐  ┌─────────┐  ┌───────┐  ┌───────┐ │
│  │ Preprocess │→│ Classify   │→│ File     │→│ Review │→│ Alert │ │
│  │            │  │ 7B → 72B   │  │ Paperless│  │ Queue  │  │ Ntfy  │ │
│  └───────────┘  └────────────┘  └─────────┘  └───────┘  └───────┘ │
│                       │                                             │
│  ┌───────────┐        ▼                                             │
│  │ RAG Chat  │  ┌──────────┐                                        │
│  │ /chat     │  │ LiteLLM  │ (OpenAI-compatible gateway)           │
│  └───────────┘  └────┬─────┘                                        │
│                       │ HTTPS                                       │
└───────────────────────┼─────────────────────────────────────────────┘
                        ▼
              ┌──────────────────┐
              │  RunPod GPU      │
              │  Qwen2.5-VL-7B   │ ← fast (default)
              │  Qwen2.5-VL-72B  │ ← smart (escalation)
              │  (Serverless)     │
              └──────────────────┘
```

## Service Map

| Service | Image | Port | Purpose |
|---|---|---|---|
| **agent-worker** | Custom (Python 3.12) | 8001 | Core pipeline + web dashboard + RAG chat + review queue |
| **paperless-ngx** | ghcr.io/paperless-ngx | 8000 | Document storage, full-text search, web UI for browsing |
| **litellm** | ghcr.io/berriai/litellm | 4000 | Routes LLM requests to RunPod (or Ollama, vLLM, etc.) |
| **postgres** | postgres:16-alpine | 5432 | Paperless data + agent tables (hashes, alerts, review queue) |
| **redis** | redis:7-alpine | 6379 | Paperless background task queue |
| **minio** | minio/minio | 9000/9001 | S3-compatible blob storage (full deploy only) |
| **n8n** | n8nio/n8n | 5678 | Scheduled workflows — alerts, hash cleanup (full deploy only) |
| **ntfy** | binwiederhier/ntfy | 8080 | Push notifications to phone (full deploy only) |

## Processing Pipeline

### Step 1: Preprocess (`preprocess.py`)

```
Raw Input (JPEG/PNG/HEIC/PDF)
  │
  ├─ PDF? → Render page 1 to image (PyMuPDF, 200 DPI)
  ├─ HEIC? → Convert to JPEG (pillow-heif)
  │
  ├─ Auto-orient via EXIF metadata
  ├─ Deskew (OpenCV minAreaRect angle detection)
  ├─ Denoise (fastNlMeansDenoisingColored)
  ├─ Contrast enhancement (CLAHE)
  ├─ Resize to max 1536px, compress to ≤500KB JPEG
  │
  └─ Duplicate check (perceptual hash → PostgreSQL)
       └─ Duplicate? → Reject with 409
```

- **Perceptual hashing** uses `imagehash.phash` with `hash_size=16`, stored in `docvault_hashes`
- Hashes are linked to Paperless document IDs for orphan cleanup
- An n8n workflow calls `/hashes/cleanup` daily to remove hashes for deleted documents

### Step 2: Classify + Extract (`vision.py`)

The preprocessed JPEG is base64-encoded and sent to the vision-language model via LiteLLM.

**Two-tier model routing:**

```
Document Image
  │
  ▼
┌────────────────┐
│ Qwen2.5-VL-7B  │  ← Fast, ~2s per document
│ (default)       │
└───────┬────────┘
        │
        ├─ confidence ≥ 80% → ✅ Use this result
        │
        └─ confidence < 80%
             │
             ▼
        ┌────────────────┐
        │ Qwen2.5-VL-72B  │  ← Smarter, ~5s per document
        │ (escalation)     │
        └───────┬──────────┘
                │
                └─ Return 72B result (regardless of confidence)
```

**Prompt strategy:**
- System prompt includes the full taxonomy (loaded from `taxonomy.yaml`)
- Few-shot intent-mapping examples teach real-world knowledge:
  - "Lenscrafters receipt" → `Medical/Vision & Eye Care`
  - "EZ-Pass statement" → `Automotive/Tolls & Parking`
  - "Emirates flight" → `Personal/Travel Documents`
  - "College tuition bill" → `Education/Tuition & Fees`
- Guard rails prevent common mistakes:
  - "Airlines are NOT automotive"
  - "Only classify as Bank Statements if it's an actual bank account statement"

**Output:** Structured JSON validated against a Pydantic schema (`DocumentMetadata`):

```json
{
  "category": "Household",
  "subcategory": "Utility Bills",
  "document_date": "2024-10-08",
  "vendor": "City of Modesto",
  "total_amount": 167.65,
  "expiration_date": "2024-10-29",
  "summary": "Monthly water and sewer utility bill.",
  "confidence": 0.95,
  "model_used": "docvault-7b",
  "suggested_filename": "2024-10-08_City_of_Modesto_Utility_Bills_167.65.pdf",
  "suggested_path": "Household/Utility Bills/2024/"
}
```

### Step 3: File to Paperless (`filing.py`)

The **original file** (not the preprocessed image) is uploaded to Paperless-ngx via its REST API:

1. **Get or create** correspondent, document type, and tags
2. **Upload** the document with metadata
3. **Poll** the async task to get the Paperless document ID
4. **Fix ownership** — PATCH `owner: null` on the document and all created objects (prevents private-visibility issues)
5. **Link hash** — update the perceptual hash record with the Paperless document ID

### Step 4: Review Queue (`review.py`)

If the final confidence is below `REVIEW_THRESHOLD` (default 80%):

1. Document is saved to `docvault_review_queue` with all metadata
2. Push notification includes a ⚠️ "Review needed" prefix
3. Document appears in the Review tab of the web dashboard
4. Human can **approve**, **correct** (provide right category/subcategory), or **dismiss**

### Step 5: Alert + Notify (`alerts.py`)

If an expiration date was extracted:

1. Save to `docvault_alerts` table
2. n8n daily workflow at 8AM UTC calls `/alerts/check-and-notify`
3. Tiered notifications via Ntfy:
   - **≤7 days**: 🚨 URGENT
   - **≤14 days**: ⚠️ Soon
   - **≤30 days**: 📅 Upcoming
4. Cascade marking prevents duplicate notifications

### RAG Chat (`chat.py`)

The `/chat` endpoint provides natural language document search:

1. **Query extraction** — LLM parses the user's question into search parameters (keywords, date range, document type)
2. **Multi-query search** — Generates 3-5 keyword variations and searches Paperless via title, content, and correspondent
3. **Answer generation** — LLM synthesizes results into a natural language answer with document links

Timeouts are set to 300s to handle RunPod cold starts (scale-to-zero endpoints take 30-90s to spin up).

## Data Model

### PostgreSQL Tables (auto-created on startup)

```
docvault_hashes
├── id (SERIAL PK)
├── phash (VARCHAR UNIQUE) — perceptual hash
├── filename (VARCHAR)
├── paperless_id (INTEGER) — links to Paperless document
└── created_at (TIMESTAMP)

docvault_alerts
├── id (SERIAL PK)
├── document_title, vendor, category, subcategory
├── expiration_date (DATE)
├── notified_7d, notified_14d, notified_30d (BOOLEAN)
└── created_at (TIMESTAMP)

docvault_review_queue
├── id (SERIAL PK)
├── filename (VARCHAR)
├── paperless_id (INTEGER)
├── category, subcategory, vendor
├── confidence (REAL)
├── model_used (VARCHAR)
├── metadata_json (TEXT)
├── status (VARCHAR) — pending | approved | corrected | dismissed
├── corrected_category, corrected_subcategory (VARCHAR)
└── created_at (TIMESTAMP)
```

All three tables are created automatically via `ensure_tables()` on every agent startup, so they survive container recreations.

## File Structure

```
docvault/
├── docker-compose.yml          # Full 8-service stack
├── docker-compose.lite.yml     # Minimal 5-service stack
├── .env                        # Credentials (not committed)
├── .env.example                # Template for .env
├── backup.sh                   # Daily PostgreSQL backup script
├── README.md                   # Project overview
├── agent/
│   ├── Dockerfile              # Python 3.12-slim
│   ├── requirements.txt
│   ├── app.py                  # FastAPI app, endpoints, inbox watcher, ensure_tables
│   ├── static/
│   │   └── index.html          # Web dashboard (upload, chat, review tabs)
│   └── src/
│       ├── config.py           # Environment config + taxonomy loader
│       ├── taxonomy.yaml       # Document categories (user-editable)
│       ├── models/
│       │   └── document.py     # Pydantic DocumentMetadata schema
│       └── agents/
│           ├── preprocess.py   # Image pipeline + duplicate detection
│           ├── vision.py       # LLM classification with 7B→72B routing
│           ├── filing.py       # Paperless-ngx API client
│           ├── alerts.py       # Expiration alert management
│           ├── chat.py         # RAG chat with multi-query search
│           └── review.py       # Review queue CRUD operations
├── litellm/
│   └── config.yaml             # LLM model routing (7B + 72B endpoints)
├── n8n/
│   └── workflows/
│       └── expiration-alerts.json
├── docs/
│   ├── ARCHITECTURE.md         # This file
│   └── QUICKSTART.md           # Step-by-step setup guide
└── data/                       # Docker volumes (not committed)
    ├── inbox/                  # Drop files here for auto-processing
    ├── processed/              # Successfully filed documents
    ├── failed/                 # Documents that failed processing
    ├── postgres/
    ├── redis/
    ├── minio/
    ├── n8n/
    └── paperless/
```

## Infrastructure Split

```
┌──────────────────────────────────────────┐
│  YOUR SERVER (CPU only)                  │
│                                          │
│  All Docker containers                   │
│  All data stored locally                 │
│  Documents never leave this server       │
│  Minimum: 4 cores, 16GB RAM             │
└──────────────────┬───────────────────────┘
                   │ HTTPS (document images only)
                   ▼
┌──────────────────────────────────────────┐
│  RUNPOD SERVERLESS                       │
│                                          │
│  Qwen2.5-VL-7B   — fast, $0.003/doc     │
│  Qwen2.5-VL-72B  — smart, $0.01/doc     │
│  Scale-to-zero when idle = $0            │
└──────────────────────────────────────────┘
```

**No local GPU required.** Swap to a local Ollama/vLLM endpoint by editing `litellm/config.yaml`.

## Key Design Decisions

| Decision | Choice | Why |
|---|---|---|
| Vision LLM over OCR+LLM | Qwen2.5-VL | Single model handles vision and language — eliminates lossy OCR→interpret pattern |
| Two-tier model routing | 7B default → 72B escalation | Fast for easy documents, smart for ambiguous ones |
| LiteLLM as gateway | OpenAI-compatible API | Swap models (RunPod, Ollama, vLLM) without code changes |
| RunPod over local GPU | Serverless GPUs | Scale-to-zero, no $10K GPU investment |
| Paperless-ngx as vault | Proven document manager | 20K+ GitHub stars, full-text search, web UI, REST API |
| Original file to Paperless | Not preprocessed | Preserves archival quality; preprocessing only for the AI model |
| Perceptual hash for dedup | imagehash.phash | Catches near-duplicates (re-scans, slight crops) |
| Tables auto-created on startup | ensure_tables() | Survives container recreation without manual migration |
| Review queue for low confidence | Human-in-the-loop | Prevents silent misclassification without blocking the pipeline |
| RAG chat with multi-query | 3-5 keyword variations | Single keywords miss too many documents; variations improve recall |
| 300s LLM timeout | RunPod cold starts | Scale-to-zero endpoints take 30-90s to spin up |
| No `$` in .env passwords | Docker Compose interpolation | `$` in passwords gets interpreted as variable references |

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `MODEL_DEFAULT` | `docvault-7b` | Primary model name (must match litellm config) |
| `MODEL_ESCALATION` | `docvault-72b` | Escalation model name |
| `CONFIDENCE_THRESHOLD` | `0.80` | Below this → escalate to 72B |
| `REVIEW_THRESHOLD` | `0.80` | Below this (after escalation) → add to review queue |
| `PAPERLESS_TOKEN` | — | API token for Paperless-ngx |
| `PAPERLESS_URL` | `http://paperless-ngx:8000` | Internal Paperless URL |
| `LITELLM_API_BASE` | `http://litellm:4000/v1` | Internal LiteLLM URL |
| `LITELLM_API_KEY` | — | LiteLLM master key |
| `DATABASE_URL` | `postgresql://...` | PostgreSQL connection string |
| `NTFY_URL` | — | Ntfy push notification URL |
| `NTFY_TOPIC` | `docvault` | Ntfy topic name |
