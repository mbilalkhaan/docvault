import os
import yaml
from pathlib import Path


LITELLM_BASE_URL = os.getenv("LITELLM_BASE_URL", "http://litellm:4000/v1")
LITELLM_API_KEY = os.getenv("LITELLM_API_KEY", "sk-docvault-CHANGE_ME")
MODEL_DEFAULT = os.getenv("MODEL_DEFAULT", "docvault-7b")
MODEL_ESCALATION = os.getenv("MODEL_ESCALATION", "docvault-72b")
CONFIDENCE_THRESHOLD = float(os.getenv("CONFIDENCE_THRESHOLD", "0.80"))

PAPERLESS_URL = os.getenv("PAPERLESS_URL", "http://paperless-ngx:8000")
PAPERLESS_TOKEN = os.getenv("PAPERLESS_TOKEN", "")

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")

NTFY_URL = os.getenv("NTFY_URL", "http://ntfy:80")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "docvault")


def load_taxonomy() -> dict:
    taxonomy_path = Path(__file__).parent / "taxonomy.yaml"
    with open(taxonomy_path) as f:
        return yaml.safe_load(f)


def get_taxonomy_prompt() -> str:
    """Formats the taxonomy into a string the AI can reference."""
    taxonomy = load_taxonomy()
    lines = []
    for category, subcategories in taxonomy["categories"].items():
        for sub in subcategories:
            lines.append(f"  - {category}/{sub}")
    return "\n".join(lines)
