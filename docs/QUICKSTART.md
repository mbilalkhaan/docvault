# Quick Start Guide

Get DocVault running in under 15 minutes.

## Prerequisites

- **Server**: Linux VM or bare metal, 4+ cores, 16GB RAM, 100GB+ disk
- **Docker**: Docker Engine 24+ and Docker Compose v2
- **RunPod account**: For GPU inference ([runpod.io](https://www.runpod.io/))

## Step 1: Deploy Qwen2.5-VL Models on RunPod

### 7B Model (Required — fast, default)

1. Go to [RunPod Serverless](https://www.runpod.io/console/serverless)
2. Create a new **Serverless Endpoint**:
   - **Template**: vLLM
   - **Model**: `Qwen/Qwen2.5-VL-7B-Instruct`
   - **GPU**: Any 24GB+ GPU (RTX 4090, A5000, etc.)
   - **Max Workers**: 1 (scale-to-zero enabled)
   - **Environment variables**:
     ```
     MODEL_NAME=Qwen/Qwen2.5-VL-7B-Instruct
     MAX_MODEL_LEN=4096
     ```
3. Note your **Endpoint ID** (e.g., `YOUR_ENDPOINT_ID`)

### 72B Model (Optional — smart, for auto-escalation)

Repeat the above with:
- **Model**: `Qwen/Qwen2.5-VL-72B-Instruct`
- **GPU**: 80GB+ GPU (A100, H100)
- Note this second **Endpoint ID**

4. Copy your **RunPod API Key** from [Settings → API Keys](https://www.runpod.io/console/user/settings)

## Step 2: Clone and Configure

```bash
git clone https://github.com/YOUR_USERNAME/docvault.git
cd docvault
cp .env.example .env
```

Edit `.env`:

```bash
# PostgreSQL
POSTGRES_USER=docvault
POSTGRES_PASSWORD=change_me_to_something_strong    # ⚠️ No $ characters!
POSTGRES_DB=docvault

# MinIO (full deploy only)
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=change_me_to_something_strong

# Paperless-ngx
PAPERLESS_SECRET_KEY=generate_a_random_64_char_string
PAPERLESS_ADMIN_USER=admin
PAPERLESS_ADMIN_PASSWORD=change_me                  # ⚠️ No $ characters!

# LiteLLM + RunPod
LITELLM_MASTER_KEY=sk-docvault-change-me
RUNPOD_API_KEY=your_runpod_api_key_here

# Paperless API Token (leave empty — set in Step 5)
PAPERLESS_TOKEN=
```

> **⚠️ Important:** Never use `$` characters in `.env` passwords. Docker Compose interprets `$` as variable references, silently corrupting your passwords. Use letters, numbers, `@`, `!`, `#`, `%` instead.

Edit `litellm/config.yaml`:

```yaml
model_list:
  - model_name: docvault-7b
    litellm_params:
      model: openai/Qwen2.5-VL-7B-Instruct
      api_base: https://api.runpod.ai/v2/YOUR_7B_ENDPOINT_ID/openai/v1
      api_key: os.environ/RUNPOD_API_KEY

  # Optional: 72B for auto-escalation of low-confidence documents
  - model_name: docvault-72b
    litellm_params:
      model: openai/Qwen2.5-VL-72B-Instruct
      api_base: https://api.runpod.ai/v2/YOUR_72B_ENDPOINT_ID/openai/v1
      api_key: os.environ/RUNPOD_API_KEY
```

## Step 3: Create Data Directories

```bash
sudo mkdir -p /opt/docvault/data/{postgres,redis,minio,n8n,ntfy}
sudo mkdir -p /opt/docvault/data/paperless/{media,data,consume}
sudo mkdir -p /opt/docvault/data/{inbox,processed,failed}
```

## Step 4: Start the Stack

**Full deployment** (8 services — includes alerts, notifications, MinIO):
```bash
docker compose up -d
```

**Lite deployment** (5 services — no n8n, Ntfy, MinIO):
```bash
docker compose -f docker-compose.lite.yml up -d
```

Wait ~30 seconds for all services to initialize. Verify:

```bash
docker compose ps
```

All services should show `Up`. Check the agent health:

```bash
curl http://localhost:8001/health
# → {"status":"ok","inbox_dir":"/watch/inbox","pending_files":0}
```

## Step 5: Generate a Paperless API Token

1. Open Paperless-ngx at `http://your-server:8000`
2. Log in with `PAPERLESS_ADMIN_USER` / `PAPERLESS_ADMIN_PASSWORD`
3. Click your username (top-right) → **My Profile**
4. Under **API Tokens**, click **+ Add Token**
5. Copy the token and add it to `.env`:

```bash
PAPERLESS_TOKEN=your_generated_token_here
```

6. Restart the agent worker:

```bash
docker compose restart agent-worker
```

> **Note:** If you ever recreate the Paperless container (e.g., after changing config), the API token may become invalid. Regenerate it in Paperless and update `.env`.

## Step 6: Upload Your First Document

### Option A: Web Dashboard (Recommended)

Open `http://your-server:8001` in your browser.

- **Upload tab**: Drag and drop files or click "Browse Files"
- **Search tab**: Ask questions like "Find my eye prescription"
- **Review tab**: Approve, correct, or dismiss low-confidence classifications

### Option B: API

```bash
curl -X POST http://localhost:8001/process -F "file=@your-document.pdf"
```

### Option C: Inbox folder

```bash
cp your-document.pdf /opt/docvault/data/inbox/
```

The agent polls the inbox every 10 seconds.

## Step 7: Set Up Expiration Alerts (Full deploy only)

1. Open n8n at `http://your-server:5678`
2. Create an account on first visit
3. Import the workflow from `n8n/workflows/expiration-alerts.json`
4. Activate the workflow

### Subscribe to Ntfy notifications

Install the [Ntfy app](https://ntfy.sh/) on your phone and subscribe to:

```
http://your-server:8080/docvault
```

## Step 8: Set Up Daily Backups (Recommended)

```bash
# Create backup directory
mkdir -p /opt/docvault/backups

# Add to cron (runs daily at 3AM, keeps 7 days)
chmod +x /opt/docvault/backup.sh
echo "0 3 * * * /opt/docvault/backup.sh" | crontab -
```

## Verify Everything Works

Upload a document with known details and check:

- [ ] Document appears in Paperless-ngx (`http://your-server:8000`)
- [ ] Tags, correspondent, and document type are set correctly
- [ ] Metadata shows in the Upload tab (category, vendor, confidence)
- [ ] You received a push notification (full deploy)
- [ ] Uploading the same document again returns "Duplicate"
- [ ] RAG chat can find the document by natural language query
- [ ] Review queue shows items if any are below 80% confidence

## Troubleshooting

### Agent returns 500 Internal Server Error

```bash
docker compose logs agent-worker --tail 50
```

Common causes:
- **RunPod endpoint is cold**: First request after idle takes 30-90s to spin up. Agent timeout is 300s, so wait and retry.
- **`PAPERLESS_TOKEN` not set or invalid**: Regenerate in Paperless if you've recreated containers.
- **PDF detection failure**: Some PDFs have unusual headers. The agent checks both magic bytes and file extension.

### Documents show as "Private" in Paperless

The agent auto-patches ownership to `null`. If old documents are private:

```bash
docker compose exec postgres psql -U docvault -c "
  UPDATE documents_correspondent SET owner_id = NULL;
  UPDATE documents_documenttype SET owner_id = NULL;
  UPDATE documents_tag SET owner_id = NULL;
  UPDATE documents_document SET owner_id = NULL;
"
```

### Chat returns empty results

- Check that the Paperless API token is valid: `curl -H "Authorization: Token YOUR_TOKEN" http://localhost:8000/api/documents/`
- The LLM may be adding overly narrow date filters. The chat prompt instructs it to only filter by date if the user explicitly mentions a timeframe.

### Duplicate detection is too aggressive

```bash
# Clear a specific file's hash
docker compose exec postgres psql -U docvault -c \
  "DELETE FROM docvault_hashes WHERE filename = 'your-file.pdf';"

# Clear all hashes
docker compose exec postgres psql -U docvault -c \
  "TRUNCATE docvault_hashes;"
```

### Database tables missing after container recreation

Tables are auto-created on every agent startup. Just restart:

```bash
docker compose restart agent-worker
```

Check with:
```bash
docker compose exec postgres psql -U docvault -c "\dt docvault_*"
```

### Password issues after Docker Compose changes

If passwords stop working after editing `.env`:
1. Check for `$` characters in passwords — they get silently interpolated
2. Reset Paperless admin password:
   ```bash
   docker compose exec paperless-ngx python3 manage.py changepassword admin
   ```

## Ports Reference

| Port | Service | Access |
|---|---|---|
| 8001 | Agent Worker | **Web dashboard** — Upload, Search, Review |
| 8000 | Paperless-ngx | Document archive UI |
| 4000 | LiteLLM | LLM gateway (internal) |
| 5678 | n8n | Workflow editor (full deploy) |
| 8080 | Ntfy | Push notification server (full deploy) |
| 9000 | MinIO API | S3-compatible API (full deploy) |
| 9001 | MinIO Console | Storage admin UI (full deploy) |

## Remote Access via SSH Tunnel

If your server isn't directly accessible, use SSH tunneling:

```bash
ssh -i ~/.ssh/your-key.pem \
    -L 8000:localhost:8000 \
    -L 8001:localhost:8001 \
    -L 4000:localhost:4000 \
    -L 5678:localhost:5678 \
    -N user@your-server-ip
```

Then open `http://localhost:8001` in your browser.

## Next Steps

- **Customize the taxonomy** — edit `agent/src/taxonomy.yaml`
- **Add classification examples** — improve the prompt in `agent/src/agents/vision.py`
- **Set up remote access** — reverse proxy (Caddy, Nginx) for HTTPS
- **Mobile upload** — iOS Shortcut or Android Share intent that POSTs to `/process`
- **Adjust thresholds** — tweak `CONFIDENCE_THRESHOLD` and `REVIEW_THRESHOLD` in `docker-compose.yml`
