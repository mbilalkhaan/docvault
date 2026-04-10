# 📄 DocVault

**Agentic Document Management Pipeline** — Snap a photo, drop a PDF, and let AI sort, tag, and archive it automatically.

DocVault takes messy inputs (phone photos of documents, scans, PDFs) and transforms them into a searchable, organized vault using multimodal AI. It understands document *intent* — a Lenscrafters receipt goes to Health/Vision even if "medical" never appears.

![License](https://img.shields.io/badge/license-MIT-green)
![Docker](https://img.shields.io/badge/docker-compose-blue)
![Status](https://img.shields.io/badge/status-proof%20of%20concept-orange)

## ✨ Features

- **🧠 AI Classification** — Multimodal LLM reads document images and classifies by intent, not just keywords
- **📋 Structured Extraction** — Automatically extracts date, vendor, amount, and expiration dates
- **🔍 RAG Chat** — Ask natural language questions: *"Show me all medical bills from 2024"*
- **📝 Review Queue** — Low-confidence documents are flagged for human review
- **🔔 Expiration Alerts** — Proactive notifications before documents expire (insurance, registration, etc.)
- **📱 Zero-Touch UX** — Drag-and-drop web UI or drop files in an inbox folder
- **🏠 Self-Hosted** — Your documents never leave your infrastructure
- **🔀 Flexible AI Backend** — Run locally with Ollama (free) or on cloud GPUs via RunPod

## 🏗️ Architecture

```
┌─────────────┐     ┌──────────────┐     ┌──────────────────┐
│  Web Upload  │────▶│  Agent Worker │────▶│  Paperless-ngx   │
│  Inbox Watch │     │  (FastAPI)   │     │  (Document Vault) │
└─────────────┘     └──────┬───────┘     └──────────────────┘
                           │
                    ┌──────▼───────┐
                    │   LiteLLM    │
                    │  (API Router)│
                    └──────┬───────┘
                           │
              ┌────────────┼────────────┐
              ▼            ▼            ▼
         ┌────────┐  ┌─────────┐  ┌────────┐
         │ Ollama │  │ RunPod  │  │ OpenAI │
         │ (Local)│  │ (Cloud) │  │ (Cloud)│
         └────────┘  └─────────┘  └────────┘
```

**Services:**

| Service | Purpose | Port |
|---------|---------|------|
| agent-worker | AI pipeline + web dashboard | 8001 |
| paperless-ngx | Document storage + search | 8000 |
| litellm | LLM API gateway/router | 4000 |
| postgres | Database | — |
| redis | Queue/cache | — |
| n8n | Alert workflows (full only) | 5678 |
| ntfy | Push notifications (full only) | 8080 |
| minio | Object storage (full only) | 9001 |

## 🚀 Quick Start (5 minutes)

### Prerequisites
- Docker & Docker Compose v2
- One of:
  - **Ollama** installed locally ([download](https://ollama.com)) — *free, no account needed*
  - **RunPod** account with a serverless endpoint — *fast, pay-per-use*

### Setup

```bash
git clone https://github.com/YOUR_USERNAME/docvault.git
cd docvault
chmod +x setup.sh
./setup.sh
```

The setup wizard will:
1. ✅ Check prerequisites
2. ✅ Create data directories
3. ✅ Generate `.env` with random secrets
4. ✅ Configure AI backend (Ollama or RunPod)
5. ✅ Choose deployment size (Lite or Full)

### Start

```bash
# Lite (recommended to start)
docker compose -f docker-compose.lite.yml up -d

# Or full (with alerts, notifications, object storage)
docker compose up -d
```

### Get Your API Token

1. Open **http://localhost:8000** (Paperless-ngx)
2. Log in with the admin password from setup
3. Go to **Settings → Profile (top-right) → API Token**
4. Copy the token into `.env`:
   ```
   PAPERLESS_TOKEN=your_token_here
   ```
5. Restart the agent: `docker compose -f docker-compose.lite.yml up -d --force-recreate agent-worker`

### Use It

- **Dashboard:** http://localhost:8001
- **Upload:** Drag and drop documents on the Upload tab
- **Search:** Ask questions in the Search tab: *"Show me all insurance documents"*
- **Review:** Check the Review tab for low-confidence classifications

## 📁 Document Types Supported

| Category | Examples |
|----------|---------|
| Automotive | Service records, parts receipts, registration, insurance |
| Medical | Vision exams, lab results, prescriptions, insurance claims |
| Household | Warranties, utility bills, appliance manuals |
| Financial | Tax documents, invoices, toll receipts, bank statements |
| Legal | Contracts, court documents, immigration papers |
| Education | Transcripts, tuition receipts, enrollment letters |
| Personal | Travel documents, tickets, identification |

The taxonomy is fully customizable in `agent/src/taxonomy.yaml`.

## 🔧 Common Commands

```bash
make help              # Show all commands
make up                # Start services
make down              # Stop services
make logs              # Tail all logs
make logs-agent        # Tail agent logs only
make status            # Show service status
make backup            # Backup PostgreSQL
make reset-password    # Reset Paperless admin password
make rebuild           # Rebuild agent after code changes
```

## 📖 Documentation

- [Architecture Deep-Dive](docs/ARCHITECTURE.md) — Design decisions, data flow, schemas
- [Quick Start Guide](docs/QUICKSTART.md) — Detailed setup with troubleshooting
- [Taxonomy Reference](agent/src/taxonomy.yaml) — Document categories and types

## 🔀 AI Backend Options

### Local — Ollama (Default)
Free, private, no cloud account needed. Runs on CPU (slower) or local GPU.
```bash
ollama pull minicpm-v
# config is auto-set by setup.sh
```

### Cloud — RunPod
Fast inference on serverless GPUs. Pay only when processing documents.
```bash
# During setup.sh, choose option 2 (RunPod)
# Or manually: cp litellm/config.runpod.yaml litellm/config.yaml
```

### Switching Backends
```bash
# To RunPod
cp litellm/config.runpod.yaml litellm/config.yaml
# Edit config.yaml with your endpoint IDs
docker compose -f docker-compose.lite.yml restart litellm

# To Ollama
cp litellm/config.ollama.yaml litellm/config.yaml
docker compose -f docker-compose.lite.yml restart litellm
```

## ⚠️ Known Limitations

- **Proof of Concept** — Not production-hardened yet
- **Single page** — Currently processes only page 1 of multi-page PDFs
- **Cold starts** — RunPod serverless endpoints take 30-60s on first request
- **No auth on dashboard** — The web UI at :8001 has no authentication (use SSH tunnel or VPN for remote access)

## 🗺️ Roadmap

- [ ] iOS Shortcut / Android Share — *snap and forget* from mobile
- [ ] Email ingestion — forward documents to a monitored mailbox
- [ ] Multi-page document support
- [ ] Feedback loop — review corrections improve future accuracy
- [ ] Bulk import tool for existing document collections
- [ ] OAuth / SSO for the web dashboard
- [ ] Pre-built Docker image on ghcr.io

## 🤝 Contributing

Contributions welcome! This started as a home-lab project and is shared in the spirit of the self-hosted community.

1. Fork the repo
2. Create a feature branch
3. Make your changes
4. Submit a pull request

## 📜 License

MIT — see [LICENSE](LICENSE)
