"""Full pipeline test: classify a document image and file it into Paperless-ngx."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.agents.vision import classify_document
from src.agents.filing import PaperlessClient


async def main():
    if len(sys.argv) < 2:
        print("Usage: python test_full_pipeline.py <path-to-image>")
        sys.exit(1)

    image_path = Path(sys.argv[1])
    if not image_path.exists():
        print(f"File not found: {image_path}")
        sys.exit(1)

    # Step 1: Classify
    print(f"[1/2] Classifying: {image_path}")
    image_bytes = image_path.read_bytes()
    metadata = await classify_document(image_bytes)

    print(f"  Category:  {metadata.category}")
    print(f"  Vendor:    {metadata.vendor}")
    print(f"  Date:      {metadata.document_date}")
    print(f"  Amount:    {metadata.total_amount}")
    print(f"  Filename:  {metadata.suggested_filename}")
    print(f"  Confidence:{metadata.confidence}")
    print()

    # Step 2: File into Paperless-ngx
    print("[2/2] Filing into Paperless-ngx...")
    client = PaperlessClient()
    filename = metadata.suggested_filename or image_path.name
    task_id = await client.upload_document(image_bytes, filename, metadata)
    print(f"  Done! Check Paperless-ngx dashboard.")


if __name__ == "__main__":
    asyncio.run(main())
