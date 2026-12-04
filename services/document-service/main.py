"""document-service: upload, list, fetch and delete bank policy documents (ADMIN only).

Its data store is the Azure Blob Storage container ``bank-policies``. Nothing is
kept locally: Blob Storage is the single source of truth that the AI
ingestion pipeline reads from.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import datetime, timezone

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings
from fastapi import Depends, FastAPI, File, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

import common
from common import ApiError, Principal, current_user, log_event, require_admin

CONNECTION = os.getenv("AZURE_STORAGE_CONNECTION_STRING", "")
CONTAINER = os.getenv("AZURE_STORAGE_CONTAINER", "bank-policies")
MAX_BYTES = int(os.getenv("MAX_DOCUMENT_BYTES", str(10 * 1024 * 1024)))
ALLOWED = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")

app = FastAPI(title="document-service", version="1.0.0")
common.install(app)
_service: BlobServiceClient | None = None


def container():
    global _service
    if not CONNECTION:
        raise ApiError(503, "BLOB_NOT_CONFIGURED", "AZURE_STORAGE_CONNECTION_STRING is not configured")
    if _service is None:
        _service = BlobServiceClient.from_connection_string(CONNECTION, connection_timeout=10, read_timeout=30)
        try:
            _service.create_container(CONTAINER)
            log_event("blob container created", container=CONTAINER)
        except ResourceExistsError:
            pass
    return _service.get_container_client(CONTAINER)


def check_name(name: str) -> str:
    if not NAME_RE.match(name) or ".." in name:
        raise ApiError(422, "INVALID_NAME", "Document name may contain letters, digits, '.', '_' and '-' only")
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED:
        raise ApiError(415, "UNSUPPORTED_TYPE", f"Allowed types: {', '.join(sorted(ALLOWED))}")
    return ext


def describe(props) -> dict:
    meta = props.metadata or {}
    return {
        "name": props.name,
        "blob_path": f"{CONTAINER}/{props.name}",
        "size": props.size,
        "content_type": props.content_settings.content_type if props.content_settings else None,
        "etag": props.etag.strip('"') if props.etag else None,
        "last_modified": props.last_modified.isoformat() if props.last_modified else None,
        "uploaded_by": meta.get("uploaded_by"),
        "sha256": meta.get("sha256"),
    }


@app.get("/health")
async def health():
    checks = {"blob_configured": bool(CONNECTION)}
    if CONNECTION:
        try:
            await run_in_threadpool(lambda: container().get_container_properties())
            checks["blob_reachable"] = True
        except Exception:  # noqa: BLE001
            checks["blob_reachable"] = False
    ok = all(checks.values())
    return {"status": "ok" if ok else "degraded", "service": "document-service", "container": CONTAINER, "checks": checks}


@app.post("/documents", status_code=201)
async def upload(file: UploadFile = File(...), principal: Principal = Depends(current_user)):
    require_admin(principal)
    name = os.path.basename(file.filename or "")
    ext = check_name(name)
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ApiError(413, "TOO_LARGE", f"Maximum document size is {MAX_BYTES // (1024 * 1024)} MB")
    if not data:
        raise ApiError(422, "EMPTY_FILE", "Uploaded file is empty")
    digest = hashlib.sha256(data).hexdigest()

    def _upload():
        blob = container().get_blob_client(name)
        existed = blob.exists()
        blob.upload_blob(
            data,
            overwrite=True,
            content_settings=ContentSettings(content_type=ALLOWED[ext]),
            metadata={"uploaded_by": str(principal.user_id), "uploaded_at": datetime.now(timezone.utc).isoformat(), "sha256": digest},
        )
        return existed, blob.get_blob_properties()

    try:
        existed, props = await run_in_threadpool(_upload)
    except AzureError as exc:
        log_event("blob upload failed", logging.ERROR, error=str(exc)[:300])
        raise ApiError(502, "BLOB_ERROR", "Azure Blob Storage upload failed") from None
    log_event("document uploaded", document=name, size=len(data), replaced=existed)
    return {**describe(props), "replaced": existed, "next_step": "POST /ai/ingest to (re)index changed documents"}


@app.get("/documents")
async def list_documents(principal: Principal = Depends(current_user)):
    require_admin(principal)
    try:
        items = await run_in_threadpool(lambda: [describe(b) for b in container().list_blobs(include=["metadata"])])
    except AzureError as exc:
        raise ApiError(502, "BLOB_ERROR", f"Azure Blob Storage list failed: {type(exc).__name__}") from None
    return {"container": CONTAINER, "count": len(items), "documents": items}


@app.get("/documents/{name}")
async def fetch_document(name: str, principal: Principal = Depends(current_user), download: bool = False):
    require_admin(principal)
    check_name(name)
    blob = container().get_blob_client(name)
    try:
        props = await run_in_threadpool(blob.get_blob_properties)
        if not download:
            return describe(props)
        data = await run_in_threadpool(lambda: blob.download_blob().readall())
    except ResourceNotFoundError:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", f"Document '{name}' not found") from None
    except AzureError as exc:
        raise ApiError(502, "BLOB_ERROR", f"Azure Blob Storage read failed: {type(exc).__name__}") from None
    return Response(content=data, media_type=props.content_settings.content_type or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.delete("/documents/{name}")
async def delete_document(name: str, principal: Principal = Depends(current_user)):
    require_admin(principal)
    check_name(name)
    try:
        await run_in_threadpool(lambda: container().delete_blob(name))
    except ResourceNotFoundError:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", f"Document '{name}' not found") from None
    log_event("document deleted", document=name)
    return {"deleted": name, "next_step": "POST /ai/ingest removes its chunks from the vector database"}
