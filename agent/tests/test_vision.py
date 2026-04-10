import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.agents.vision import classify_document


async def main():
    if len(sys.argv) < 2:
        print("Usage: python test_vision.py <path-to-image>")
        sys.exit(1)

    image_path = Path(sys.argv[1])
    if not image_path.exists():
        print(f"File not found: {image_path}")
        sys.exit(1)

    print(f"Processing: {image_path}")
    image_bytes = image_path.read_bytes()

    result = await classify_document(image_bytes)
    print("--- Classification Result ---")
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
