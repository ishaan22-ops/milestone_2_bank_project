# Azure Blob container contents

`GET /documents` as ADMIN on 2026-12-04 10:19 UTC (correlation `smoke-5053d9c41d8c`), HTTP 200.

| Blob | Size (bytes) | Content type | Last modified | Uploaded by (user ID) | SHA-256 (first 12) |
|---|---|---|---|---|---|
| card-dispute-procedure.pdf | 4772 | application/pdf | 2026-12-04T10:16:40+00:00 | 1 | e65d00b6781c |
| fees-and-charges-schedule.pdf | 5169 | application/pdf | 2026-12-04T10:16:41+00:00 | 1 | 1ac61649c8a1 |
| fixed-deposit-policy.pdf | 3673 | application/pdf | 2026-12-04T10:16:45+00:00 | 1 | 71edabb09295 |
| loan-eligibility-policy.docx | 36566 | application/vnd.openxmlformats-officedocument.wordprocessingml.document | 2026-12-04T10:16:42+00:00 | 1 | 3c9a99288f70 |
| privacy-policy.txt | 2422 | text/plain; charset=utf-8 | 2026-12-04T10:16:43+00:00 | 1 | 174c5c47bcca |
| savings-account-terms.pdf | 5430 | application/pdf | 2026-12-04T10:16:44+00:00 | 1 | b3092ece7dab |

Container and storage account as reported by document-service:

```json
{
  "container": "bank-policies",
  "count": 6
}
```

## Listing straight from Azure

Listed with the Azure CLI on 2026-12-04, independently of document-service:
`az storage blob list --account-name ishaanbankstorage -c bank-policies --include m`

```
Name                           Size    Modified                   Sha256
-----------------------------  ------  -------------------------  ----------------------------------------------------------------
card-dispute-procedure.pdf     4772    2026-12-04T10:16:40+00:00  e65d00b6781c18c04a18fc496277a5c8601026a7fbd8270745c2aeb8dd6b5d84
fees-and-charges-schedule.pdf  5169    2026-12-04T10:16:41+00:00  1ac61649c8a127b7e822a7d42743902006d9c26465077af59c4cab52c4ce05f0
fixed-deposit-policy.pdf       3673    2026-12-04T10:33:34+00:00  71edabb092951d8797e8506e332e10bab646e5cf795721a8867dff57447bc392
loan-eligibility-policy.docx   36566   2026-12-04T10:16:42+00:00  3c9a99288f705aa6783d5e9f2cfc61867e1ac887b91596bbb2f916d4558ecb3f
privacy-policy.txt             2422    2026-12-04T10:16:43+00:00  174c5c47bcca160d3dba98ed052c37e04bc5ee415b6529129d5b527a6b7cb2c7
savings-account-terms.pdf      5430    2026-12-04T10:16:44+00:00  b3092ece7dabbb24ecfb9413170d8676edd01ed9e6b78b7743fe8bc01c855176
```

Storage account (`az storage account show`):

```json
{
  "account": "ishaanbankstorage",
  "kind": "StorageV2",
  "location": "eastus",
  "minTls": "TLS1_2",
  "publicBlobAccess": false,
  "sku": "Standard_LRS"
}
```

Screenshots of the vector database are in [`screenshots/`](screenshots/): `qdrant-collections.png`
shows the `bank_policies` collection (24 points, 1,536-dim cosine) and the E3 experiment collections;
`qdrant-bank-policies.png` shows the metadata stored with one chunk.

