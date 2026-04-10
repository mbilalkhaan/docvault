import asyncio
import httpx
from typing import Optional

from ..config import PAPERLESS_URL, PAPERLESS_TOKEN
from ..models.document import DocumentMetadata


class PaperlessClient:
    """Client for pushing classified documents to Paperless-ngx."""

    def __init__(self, base_url: str = PAPERLESS_URL, token: str = PAPERLESS_TOKEN):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Token {token}"}

    async def _get_or_create(self, endpoint: str, name: str) -> int:
        """Get an existing object by name or create it as shared. Returns the ID."""
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{self.base_url}/api/{endpoint}/",
                headers=self.headers,
                params={"name__iexact": name},
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])

            if results:
                obj_id = results[0]["id"]
            else:
                resp = await client.post(
                    f"{self.base_url}/api/{endpoint}/",
                    headers=self.headers,
                    json={"name": name},
                )
                resp.raise_for_status()
                obj_id = resp.json()["id"]

            # Always ensure the object is shared (remove private owner)
            await client.patch(
                f"{self.base_url}/api/{endpoint}/{obj_id}/",
                headers={**self.headers, "Content-Type": "application/json"},
                json={"owner": None},
            )
            return obj_id

    async def get_or_create_correspondent(self, name: str) -> int:
        return await self._get_or_create("correspondents", name)

    async def get_or_create_document_type(self, name: str) -> int:
        return await self._get_or_create("document_types", name)

    async def get_or_create_tag(self, name: str) -> int:
        return await self._get_or_create("tags", name)

    async def _make_document_shared(self, doc_id: int):
        """Remove private owner from a document."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            await client.patch(
                f"{self.base_url}/api/documents/{doc_id}/",
                headers={**self.headers, "Content-Type": "application/json"},
                json={"owner": None},
            )

    async def _poll_task(self, task_id: str, max_wait: int = 30) -> Optional[int]:
        """Poll Paperless task until complete, return document ID."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            for _ in range(max_wait // 2):
                await asyncio.sleep(2)
                resp = await client.get(
                    f"{self.base_url}/api/tasks/?task_id={task_id}",
                    headers=self.headers,
                )
                if resp.status_code != 200:
                    continue
                tasks = resp.json()
                if tasks and tasks[0].get("status") == "SUCCESS":
                    doc_id = tasks[0].get("related_document")
                    return int(doc_id) if doc_id is not None else None
        return None

    async def upload_document(
        self,
        file_bytes: bytes,
        filename: str,
        metadata: DocumentMetadata,
    ) -> dict:
        """Upload a document to Paperless-ngx with metadata."""

        correspondent_id = None
        if metadata.vendor:
            correspondent_id = await self.get_or_create_correspondent(metadata.vendor)

        doc_type_name = metadata.subcategory or metadata.category
        doc_type_id = await self.get_or_create_document_type(doc_type_name)

        tag_id = await self.get_or_create_tag(metadata.category)

        title = metadata.suggested_filename.replace(".pdf", "")

        data = {
            "title": title,
            "document_type": str(doc_type_id),
            "tags": str(tag_id),
        }
        if correspondent_id:
            data["correspondent"] = str(correspondent_id)
        if metadata.document_date:
            data["created"] = metadata.document_date.isoformat()

        files = {"document": (filename, file_bytes, "application/pdf")}

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{self.base_url}/api/documents/post_document/",
                headers=self.headers,
                data=data,
                files=files,
            )
            resp.raise_for_status()

        task_id = resp.json()
        print(f"Document uploaded to Paperless-ngx (task: {task_id})")

        # Poll for the document ID and make it shared
        doc_id = await self._poll_task(task_id)
        if doc_id is not None:
            await self._make_document_shared(doc_id)

        return {"task_id": task_id, "document_id": doc_id}
