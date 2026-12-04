# RAG and Vector Database Evidence

## Required Live Evidence

Run `/ai/ingest` as an ADMIN after uploading five files to the `bank-policies` Azure Blob container. Then capture:

1. Blob container screenshot showing the five source documents.
2. Ingestion response with blob count and chunk count.
3. Qdrant collection statistics at `http://localhost:6333/dashboard#/collections/bank_documents`.
4. Ten evaluation answers and citations from `eval/evaluation.csv`.
5. One unanswerable question and the safe not-found response.

## Re-Ingestion

Re-ingestion deletes points whose `blob_path` matches the uploaded blob, then recreates chunks for the current blob content. Re-running the same file therefore replaces rather than appends chunks.

## Metadata

Each point stores document name, blob path, page, chunk ID, upload date and text.

## Live Azure values

The Azure endpoint, key, deployment names and Blob connection string are supplied through `.env` and are never written to source files.
