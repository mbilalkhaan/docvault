"""RAG Chat agent — natural language document search via Paperless-ngx."""

import json
import logging

import httpx

from ..config import (
    LITELLM_BASE_URL,
    LITELLM_API_KEY,
    MODEL_DEFAULT,
    PAPERLESS_URL,
    PAPERLESS_TOKEN,
)

logger = logging.getLogger("docvault")

SEARCH_PROMPT_TEMPLATE = """You are a document search assistant. Given a user's natural language query, extract structured search parameters.

Return JSON with these fields:
- queries: a list of 3-5 different keyword variations to search for (list of strings, required). Include synonyms, related terms, and broader/narrower versions. For example, for "eye prescription" include: "eye prescription", "optometric", "vision", "eye care", "glasses".
- correspondent: vendor/company name filter (string or null)
- date_from: earliest date to search (YYYY-MM-DD or null). ONLY set if the user explicitly mentions a time period.
- date_to: latest date to search (YYYY-MM-DD or null). ONLY set if the user explicitly mentions a time period.

IMPORTANT:
- Do NOT add date filters unless the user specifically asks for a time period.
- Generate MULTIPLE search keyword variations to maximize recall. Think about what words might appear in the actual document.
- For medical queries, include the type of provider (optometric, dental, clinic, etc.)
- For education queries, include "tuition", "college", "university", the school name, etc.

Examples:
- "Find my eye prescription" produces: queries=["eye prescription", "optometric", "vision", "eye care", "glasses"]
- "Show me RunPod invoices" produces: queries=["RunPod invoice", "RunPod", "GPU compute"], correspondent="RunPod"
- "Middlebury tuition" produces: queries=["Middlebury tuition", "Middlebury", "tuition", "college fee"]
- "vaccination record" produces: queries=["vaccination", "vaccine", "immunization", "CDC", "covid vaccine"]

Today's date is {today}. When the user says "last year" they mean {last_year}.

Respond ONLY with valid JSON. No markdown, no explanation."""

ANSWER_PROMPT_TEMPLATE = """You are a helpful document assistant. The user asked: "{question}"

Here are the documents found in their vault:

{documents}

Instructions:
1. Identify which documents are ACTUALLY relevant to the user's question. Be strict — only include documents that genuinely answer the query.
   - An airline ticket or travel receipt is NOT insurance.
   - A utility bill is NOT insurance.
   - A tuition receipt is NOT a transcript.
   Only pick documents whose type/content directly matches the user's intent.
2. Give a concise, helpful answer in 2-3 sentences.
3. On the LAST line of your response, write ONLY: RELEVANT_IDS: followed by the numbers of the relevant documents as comma-separated numbers. If no documents are relevant, write RELEVANT_IDS: none

Example last line: RELEVANT_IDS: 1, 3"""


async def _extract_search_params(question: str) -> dict:
    """Use the LLM to extract structured search params from a natural language query."""
    from datetime import date

    today = date.today()
    last_year = today.year - 1

    payload = {
        "model": MODEL_DEFAULT,
        "messages": [
            {"role": "system", "content": SEARCH_PROMPT_TEMPLATE.format(today=today.isoformat(), last_year=last_year)},
            {"role": "user", "content": question},
        ],
        "max_tokens": 256,
        "temperature": 0.0,
    }

    async with httpx.AsyncClient(timeout=300.0) as client:
        resp = await client.post(
            f"{LITELLM_BASE_URL}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {LITELLM_API_KEY}"},
        )
        resp.raise_for_status()

    content = resp.json()["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[1].rsplit("```", 1)[0]

    return json.loads(content)


async def _search_paperless(params: dict) -> list:
    """Query Paperless-ngx search API with multiple query variations."""
    headers = {"Authorization": f"Token {PAPERLESS_TOKEN}"}

    # Build list of queries to try
    queries = params.get("queries", [])
    # Backward compat: if old-style single "query" field
    if not queries and params.get("query"):
        queries = [params["query"]]

    date_filters = {}
    if params.get("date_from"):
        date_filters["created__date__gte"] = params["date_from"]
    if params.get("date_to"):
        date_filters["created__date__lte"] = params["date_to"]

    seen_ids = set()
    results = []

    async with httpx.AsyncClient(timeout=30.0) as client:

        async def _enrich_doc(doc):
            """Add correspondent name, doc type, and tags to a document."""
            correspondent = None
            if doc.get("correspondent"):
                try:
                    c_resp = await client.get(
                        f"{PAPERLESS_URL}/api/correspondents/{doc['correspondent']}/",
                        headers=headers,
                    )
                    if c_resp.status_code == 200:
                        correspondent = c_resp.json().get("name")
                except Exception:
                    pass

            doc_type = None
            if doc.get("document_type"):
                try:
                    dt_resp = await client.get(
                        f"{PAPERLESS_URL}/api/document_types/{doc['document_type']}/",
                        headers=headers,
                    )
                    if dt_resp.status_code == 200:
                        doc_type = dt_resp.json().get("name")
                except Exception:
                    pass

            tag_names = []
            for tag_id in doc.get("tags", []):
                try:
                    t_resp = await client.get(
                        f"{PAPERLESS_URL}/api/tags/{tag_id}/",
                        headers=headers,
                    )
                    if t_resp.status_code == 200:
                        tag_names.append(t_resp.json().get("name"))
                except Exception:
                    pass

            return {
                "id": doc["id"],
                "title": doc.get("title", "Untitled"),
                "correspondent": correspondent,
                "document_type": doc_type,
                "tags": tag_names,
                "created": doc.get("created", ""),
                "added": doc.get("added", ""),
                "content_preview": (doc.get("content") or "")[:200],
            }

        # Try each query variation
        for q in queries:
            if len(results) >= 10:
                break
            qp = {"page_size": 10, "ordering": "-created", "query": q, **date_filters}
            try:
                resp = await client.get(
                    f"{PAPERLESS_URL}/api/documents/", params=qp, headers=headers,
                )
                resp.raise_for_status()
                for doc in resp.json().get("results", []):
                    if doc["id"] not in seen_ids:
                        seen_ids.add(doc["id"])
                        results.append(await _enrich_doc(doc))
            except Exception:
                continue

        # Also try title search if content search found nothing
        if not results:
            for q in queries[:3]:
                qp = {"page_size": 10, "title__icontains": q, **date_filters}
                try:
                    resp = await client.get(
                        f"{PAPERLESS_URL}/api/documents/", params=qp, headers=headers,
                    )
                    resp.raise_for_status()
                    for doc in resp.json().get("results", []):
                        if doc["id"] not in seen_ids:
                            seen_ids.add(doc["id"])
                            results.append(await _enrich_doc(doc))
                except Exception:
                    continue

        # Try correspondent filter as last resort
        if not results and params.get("correspondent"):
            try:
                c_search = await client.get(
                    f"{PAPERLESS_URL}/api/correspondents/?name__icontains={params['correspondent']}",
                    headers=headers,
                )
                if c_search.status_code == 200:
                    correspondents = c_search.json().get("results", [])
                    if correspondents:
                        cid = correspondents[0]["id"]
                        resp2 = await client.get(
                            f"{PAPERLESS_URL}/api/documents/?correspondent__id={cid}&page_size=10&ordering=-created",
                            headers=headers,
                        )
                        if resp2.status_code == 200:
                            for doc in resp2.json().get("results", []):
                                if doc["id"] not in seen_ids:
                                    seen_ids.add(doc["id"])
                                    results.append(await _enrich_doc(doc))
            except Exception:
                pass

    return results


async def _generate_answer(question: str, documents: list) -> dict:
    """Use the LLM to generate a conversational answer and filter relevant docs."""
    if not documents:
        return {"answer": "No documents found matching your query.", "relevant_ids": []}

    # Build doc list with sequential numbering; create mapping back to real IDs
    seq_to_real_id = {}
    doc_lines = []
    for i, doc in enumerate(documents, 1):
        seq_to_real_id[i] = doc["id"]
        line = f"#{i}: \"{doc['title']}\""
        if doc.get("correspondent"):
            line += f" from {doc['correspondent']}"
        if doc.get("created"):
            line += f" (dated {doc['created'][:10]})"
        if doc.get("document_type"):
            line += f" [type: {doc['document_type']}]"
        if doc.get("tags"):
            line += f" [tags: {', '.join(doc['tags'])}]"
        if doc.get("content_preview"):
            line += f"\n   Preview: {doc['content_preview']}"
        doc_lines.append(line)
    doc_text = "\n".join(doc_lines)

    payload = {
        "model": MODEL_DEFAULT,
        "messages": [
            {
                "role": "system",
                "content": ANSWER_PROMPT_TEMPLATE.format(question=question, documents=doc_text),
            },
            {"role": "user", "content": question},
        ],
        "max_tokens": 512,
        "temperature": 0.1,
    }

    async with httpx.AsyncClient(timeout=300.0) as client:
        resp = await client.post(
            f"{LITELLM_BASE_URL}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {LITELLM_API_KEY}"},
        )
        resp.raise_for_status()

    content = resp.json()["choices"][0]["message"]["content"].strip()

    # Parse RELEVANT_IDS from the last line
    raw_ids = []
    answer = content
    lines = content.strip().split("\n")
    for i, line in enumerate(lines):
        if line.strip().upper().startswith("RELEVANT_IDS:"):
            ids_part = line.split(":", 1)[1].strip()
            if ids_part.lower() != "none":
                for token in ids_part.replace(",", " ").split():
                    try:
                        raw_ids.append(int(token))
                    except ValueError:
                        pass
            answer = "\n".join(lines[:i]).strip()
            break

    # Map: if LLM returned sequential numbers (#1, #2...), convert to real IDs
    # If it returned actual Paperless IDs, keep them
    real_doc_ids = {doc["id"] for doc in documents}
    if raw_ids and all(rid in seq_to_real_id and rid not in real_doc_ids for rid in raw_ids):
        # LLM used sequential numbering
        relevant_ids = [seq_to_real_id[rid] for rid in raw_ids if rid in seq_to_real_id]
    elif raw_ids and all(rid in real_doc_ids for rid in raw_ids):
        # LLM used actual Paperless IDs
        relevant_ids = raw_ids
    else:
        # Mixed or unknown — try both mappings
        relevant_ids = []
        for rid in raw_ids:
            if rid in seq_to_real_id:
                relevant_ids.append(seq_to_real_id[rid])
            elif rid in real_doc_ids:
                relevant_ids.append(rid)

    logger.info(f"LLM raw IDs: {raw_ids}, mapped relevant_ids: {relevant_ids}")
    return {"answer": answer, "relevant_ids": relevant_ids}


async def chat(question: str) -> dict:
    """Full RAG chat pipeline: parse query → search Paperless → generate answer."""
    logger.info(f"Chat query: {question}")

    # Step 1: Extract search params from natural language
    params = await _extract_search_params(question)
    logger.info(f"Search params: {params}")

    # Step 2: Search Paperless-ngx
    documents = await _search_paperless(params)
    logger.info(f"Found {len(documents)} documents")

    # Step 3: Generate conversational answer + relevance filter
    result = await _generate_answer(question, documents)
    answer = result["answer"]
    relevant_ids = result.get("relevant_ids", [])

    # Filter documents to only the ones the LLM deemed relevant
    if relevant_ids:
        filtered = [d for d in documents if d["id"] in relevant_ids]
        # If LLM returned IDs but none matched, fall back to all (safety net)
        documents = filtered if filtered else documents

    return {
        "answer": answer,
        "documents": documents,
        "search_params": params,
    }
