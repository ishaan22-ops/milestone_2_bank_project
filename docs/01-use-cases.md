# AI Use Cases

## Implemented

1. **Policy and product Q&A:** Value - faster, consistent answers to approved bank-policy questions. Data - bank documents in Azure Blob Storage and Qdrant. Risk - a wrong answer could cause a customer to lose money or misunderstand a policy.
2. **Recent transaction explanation:** Value - plain-language transaction summaries. Data - authenticated customer's recent account transactions. Risk - another customer's or an incorrect transaction could expose PII or cause confusion.

## Candidate but not implemented

3. **Dispute triage:** Value - faster dispute intake. Data - card disputes and customer claims. Risk - incorrect eligibility or legal guidance could create unfair outcomes.

The assistant must not approve transactions, transfer funds, change balances, provide investment advice, or act as the sole authority for regulated decisions. These require human or deterministic banking workflows.
