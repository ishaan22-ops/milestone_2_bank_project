"""RAG pipeline: Azure Blob Storage -> text -> chunks -> embeddings -> Qdrant, and retrieval.

Ingestion (POST /ai/ingest)
  1. list every blob in the ``bank-policies`` container (Azure Blob Storage is the only document source)
  2. skip blobs whose ETag and chunking config match what is already indexed
  3. download changed/new blobs, extract text page by page (PDF pages, DOCX page breaks, TXT form feeds)
  4. split into token-sized chunks with overlap (tiktoken cl100k_base, the embedding model's tokenizer)
  5. embed with the Azure OpenAI embedding deployment
  6. replace that blob's points in Qdrant; point IDs are deterministic (uuid5 of blob path + chunk
     index) so re-ingestion can never duplicate chunks
  7. remove points whose blob no longer exists
Retrieval: embed the question, take top-k by cosine similarity, keep hits above the threshold.
"""
from __future__ import annotations

import bisect
import hashlib
import io
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import tiktoken
from azure.storage.blob import BlobServiceClient
from docx import Document as DocxDocument
from docx.table import Table as DocxTable
from pypdf import PdfReader
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

from common import log_event
from llm import LLMClient, Usage
from settings import Settings

ENCODING = tiktoken.get_encoding("cl100k_base")
NAMESPACE = uuid.UUID("6f1c2f43-2b9e-4f55-9a43-1d2b8c6c0a11")
SUPPORTED = (".pdf", ".docx", ".txt", ".md")


def count_tokens(text: str) -> int:
    return len(ENCODING.encode(text))


# ----------------------------------------------------------------------------- extraction
def extract_pages(name: str, data: bytes) -> list[tuple[int, str]]:
    """Return [(page_number, text)] with 1-based page numbers."""
    lower = name.lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for i, page in enumerate(reader.pages):
            # layout mode keeps table rows on one line; runs of spaces between columns become " | "
            # (plain mode flattens tables into alternating lines and the model mis-pairs cells - see E3)
            raw = page.extract_text(extraction_mode="layout") or ""
            lines = [re.sub(r" {3,}", " | ", line.strip()) for line in raw.splitlines() if line.strip()]
            pages.append((i + 1, "\n".join(lines)))
        return pages
    if lower.endswith(".docx"):
        doc = DocxDocument(io.BytesIO(data))
        pages: list[list[str]] = [[]]
        for block in doc.iter_inner_content():  # paragraphs and tables in document order
            if isinstance(block, DocxTable):
                for row in block.rows:
                    pages[-1].append(" | ".join(cell.text.strip() for cell in row.cells))
                continue
            if block.text.strip():
                pages[-1].append(block.text.strip())
            hard_break = 'w:type="page"' in block._p.xml  # noqa: SLF001 - no public API for hard page breaks
            if (hard_break or block.contains_page_break) and pages[-1]:
                pages.append([])
        return [(i + 1, "\n".join(p)) for i, p in enumerate(pages) if p]
    text = data.decode("utf-8", errors="replace")
    return [(i + 1, part.strip()) for i, part in enumerate(text.split("\f")) if part.strip()]


# ----------------------------------------------------------------------------- chunking
@dataclass
class Chunk:
    index: int
    text: str
    page: int
    pages: list[int]
    tokens: int


def chunk_pages(pages: list[tuple[int, str]], size: int, overlap: int) -> list[Chunk]:
    """Page-bounded token-window chunking with overlap, snapped to paragraph boundaries.

    Each page is tokenised (cl100k_base, the embedding model's tokenizer) separately, so a
    chunk never spans two pages and every citation points at the exact page.
    Windows hold at most ``size`` tokens; a window ends at the last paragraph boundary in its
    final 40% when one exists, otherwise at ``size``. The next window starts ``overlap`` tokens
    before the previous end, so consecutive chunks of a page share ``overlap`` tokens.
    """
    if overlap >= size:
        raise ValueError("overlap must be smaller than chunk size")
    chunks: list[Chunk] = []
    for page, text in pages:
        tokens: list[int] = []
        boundaries: list[int] = []  # token index just after each paragraph
        for para in re.split(r"\n\s*\n|\n", text):
            para = re.sub(r"[ \t]+", " ", para).strip()
            if para:
                tokens.extend(ENCODING.encode(para + "\n"))
                boundaries.append(len(tokens))
        start, n = 0, len(tokens)
        while start < n:
            end = min(start + size, n)
            if end < n:
                lo = bisect.bisect_left(boundaries, start + int(size * 0.6))
                hi = bisect.bisect_right(boundaries, end)
                if hi > lo:
                    end = boundaries[hi - 1]
            piece = ENCODING.decode(tokens[start:end]).strip()
            if piece:
                chunks.append(Chunk(len(chunks), piece, page, [page], end - start))
            if end >= n:
                break
            start = max(end - overlap, start + 1)
    return chunks


# ----------------------------------------------------------------------------- vector store
@dataclass
class Hit:
    score: float
    document: str
    page: int
    chunk_id: str
    text: str
    blob_path: str


@dataclass
class IngestReport:
    container: str
    collection: str
    started_at: str
    duration_ms: float = 0
    documents: list[dict] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    chunks_total: int = 0
    usage: dict = field(default_factory=dict)

    def summary(self) -> dict:
        status_counts: dict[str, int] = {}
        for doc in self.documents:
            status_counts[doc["status"]] = status_counts.get(doc["status"], 0) + 1
        return {"blobs_seen": len(self.documents), "by_status": status_counts, "removed_blobs": len(self.removed),
                "points_in_collection": self.chunks_total}


class VectorStore:
    def __init__(self, settings: Settings, client: QdrantClient | None = None):
        self.settings = settings
        self.client = client or QdrantClient(url=settings.qdrant_url, timeout=10)

    def ensure(self, collection: str | None = None) -> None:
        name = collection or self.settings.collection
        if not self.client.collection_exists(name):
            self.client.create_collection(name, vectors_config=VectorParams(size=self.settings.embedding_dimensions, distance=Distance.COSINE))
            self.client.create_payload_index(name, "blob_path", PayloadSchemaType.KEYWORD)
            log_event("vector collection created", collection=name, dimensions=self.settings.embedding_dimensions)

    def count(self, collection: str | None = None, blob_path: str | None = None) -> int:
        name = collection or self.settings.collection
        flt = Filter(must=[FieldCondition(key="blob_path", match=MatchValue(value=blob_path))]) if blob_path else None
        return self.client.count(name, count_filter=flt, exact=True).count

    def indexed_state(self, collection: str, blob_path: str) -> dict | None:
        points, _ = self.client.scroll(collection, scroll_filter=Filter(must=[FieldCondition(key="blob_path", match=MatchValue(value=blob_path))]),
                                       limit=1, with_payload=["etag", "config_signature"], with_vectors=False)
        return points[0].payload if points else None

    def indexed_blob_paths(self, collection: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        offset = None
        while True:
            points, offset = self.client.scroll(collection, limit=512, offset=offset, with_payload=["blob_path"], with_vectors=False)
            for p in points:
                counts[p.payload["blob_path"]] = counts.get(p.payload["blob_path"], 0) + 1
            if offset is None:
                return counts

    def delete_blob(self, collection: str, blob_path: str) -> None:
        self.client.delete(collection, points_selector=FilterSelector(filter=Filter(must=[FieldCondition(key="blob_path", match=MatchValue(value=blob_path))])), wait=True)

    def search(self, vector: list[float], top_k: int, collection: str | None = None) -> list[Hit]:
        result = self.client.query_points(collection or self.settings.collection, query=vector, limit=top_k, with_payload=True)
        return [Hit(round(p.score, 4), p.payload["document_name"], p.payload["page"], p.payload["chunk_id"], p.payload["text"], p.payload["blob_path"])
                for p in result.points]


# ----------------------------------------------------------------------------- ingestion
class Ingestor:
    def __init__(self, settings: Settings, llm: LLMClient, store: VectorStore, blob_service: BlobServiceClient | None = None):
        self.settings = settings
        self.llm = llm
        self.store = store
        self._blob_service = blob_service

    @property
    def blob_service(self) -> BlobServiceClient:
        if self._blob_service is None:
            if not self.settings.blob_connection_string:
                raise RuntimeError("AZURE_STORAGE_CONNECTION_STRING is not configured")
            self._blob_service = BlobServiceClient.from_connection_string(self.settings.blob_connection_string, connection_timeout=10, read_timeout=60)
        return self._blob_service

    def config_signature(self, size: int, overlap: int) -> str:
        return f"cl100k-page-window-v4:{size}:{overlap}:{self.settings.embedding_deployment}:{self.settings.embedding_dimensions}"

    async def run(self, *, blob_name: str | None = None, force: bool = False, collection: str | None = None,
                  chunk_size: int | None = None, chunk_overlap: int | None = None) -> IngestReport:
        name = collection or self.settings.collection
        size = chunk_size or self.settings.chunk_size_tokens
        overlap = self.settings.chunk_overlap_tokens if chunk_overlap is None else chunk_overlap
        signature = self.config_signature(size, overlap)
        self.store.ensure(name)
        container = self.blob_service.get_container_client(self.settings.blob_container)
        report = IngestReport(container=self.settings.blob_container, collection=name, started_at=datetime.now(timezone.utc).isoformat())
        start = time.perf_counter()
        usage = Usage()
        blobs = [b for b in container.list_blobs() if b.name.lower().endswith(SUPPORTED)]
        log_event("ingestion started", container=self.settings.blob_container, collection=name, blobs=len(blobs),
                  chunk_size=size, chunk_overlap=overlap, force=force, only=blob_name)
        current_paths = set()
        for blob in blobs:
            blob_path = f"{self.settings.blob_container}/{blob.name}"
            current_paths.add(blob_path)
            if blob_name and blob.name != blob_name:
                continue
            etag = (blob.etag or "").strip('"')
            state = self.store.indexed_state(name, blob_path)
            if state and not force and state.get("etag") == etag and state.get("config_signature") == signature:
                report.documents.append({"document": blob.name, "status": "unchanged", "chunks": self.store.count(name, blob_path)})
                log_event("blob unchanged, skipped", document=blob.name)
                continue
            data = container.download_blob(blob.name).readall()
            pages = extract_pages(blob.name, data)
            chunks = chunk_pages(pages, size, overlap)
            if not chunks:
                report.documents.append({"document": blob.name, "status": "empty", "chunks": 0})
                log_event("blob has no extractable text", document=blob.name)
                continue
            vectors, emb_usage = await self.llm.embed([c.text for c in chunks], purpose="ingestion")
            usage = usage.add(emb_usage)
            uploaded = blob.last_modified.isoformat() if blob.last_modified else None
            content_hash = hashlib.sha256(data).hexdigest()
            points = [
                PointStruct(
                    id=str(uuid.uuid5(NAMESPACE, f"{blob_path}#{c.index}")),
                    vector=v,
                    payload={
                        "document_name": blob.name,
                        "blob_path": blob_path,
                        "page": c.page,
                        "pages": c.pages,
                        "chunk_id": f"{blob.name}#{c.index}",
                        "chunk_index": c.index,
                        "token_count": c.tokens,
                        "upload_date": uploaded,
                        "etag": etag,
                        "content_sha256": content_hash,
                        "config_signature": signature,
                        "ingested_at": datetime.now(timezone.utc).isoformat(),
                        "text": c.text,
                    },
                )
                for c, v in zip(chunks, vectors)
            ]
            self.store.delete_blob(name, blob_path)  # handles documents that now have fewer chunks
            self.store.client.upsert(name, points=points, wait=True)
            status = "updated" if state else "added"
            report.documents.append({"document": blob.name, "status": status, "pages": len(pages), "chunks": len(points),
                                     "embedding_tokens": emb_usage.embedding_tokens, "blob_path": blob_path, "upload_date": uploaded})
            log_event("blob ingested", document=blob.name, status=status, pages=len(pages), chunks=len(points),
                      embedding_tokens=emb_usage.embedding_tokens)
        if not blob_name:
            for stale in set(self.store.indexed_blob_paths(name)) - current_paths:
                self.store.delete_blob(name, stale)
                report.removed.append(stale)
                log_event("removed chunks of deleted blob", blob_path=stale)
        report.chunks_total = self.store.count(name)
        report.duration_ms = round((time.perf_counter() - start) * 1000, 1)
        report.usage = usage.as_dict(self.settings)
        log_event("ingestion finished", **report.summary(), duration_ms=report.duration_ms, embedding_tokens=usage.embedding_tokens)
        return report


def format_context(hits: list[Hit]) -> str:
    return "\n\n".join(f"[S{i}] document: {h.document} | page: {h.page}\n{h.text}" for i, h in enumerate(hits, start=1))
