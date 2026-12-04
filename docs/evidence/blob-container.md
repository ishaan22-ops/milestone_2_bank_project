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
