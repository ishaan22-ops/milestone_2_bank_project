# Responsible AI and Governance

## Risks and Controls

- PII disclosure: card, Aadhaar-style, phone and email patterns are masked before model calls and audit writes.
- Prompt injection: instruction overrides and system-prompt extraction attempts are blocked and audited.
- Unsupported advice: RAG answers below the retrieval threshold do not call the model and return a not-found response.
- Unauthorized actions and data: action requests are refused; recent-transaction tools validate the JWT and account owner.
- Repetition or abuse: AI calls are rate limited per authenticated user.
- Transparency: every response carries an AI-generated and not-financial-advice disclaimer.
- Auditability: timestamps, user ID, correlation ID, template version, model deployment, usage and guardrail outcome are stored.

## Residual Risks

Masked PII patterns do not cover every name, address or free-text identifier. Models can still produce inaccurate summaries or be exposed to new prompt attacks. Azure content filtering is used when available. Low-confidence escalation should route to a human support workflow. Full anonymization, SIEM integration and a mature identity provider remain future work.
