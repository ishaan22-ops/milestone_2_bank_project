"""Transaction-explanation agent (function / tool calling).

The model may request two tools:
  * ``list_my_accounts()``
  * ``get_recent_transactions(account_id, limit)``

The model never sees data it was not entitled to: ``ToolExecutor`` runs every
tool call *as the authenticated caller*. It first checks with account-service that
the requested account belongs to the caller, then calls transaction-service with
the caller's own bearer token (which checks ownership again). A denied call
returns ``ACCESS_DENIED`` to the model and is flagged in the audit log.

Two interchangeable backends run the same tools and prompt:
  * ``foundry``    - Azure AI Foundry Agent Service (persistent agent + thread/run; needs Entra ID
                      credentials with the "Foundry User" (formerly "Azure AI User") role on the Foundry project)
  * ``chat-tools`` - the same agent loop driven directly through the chat-completions tools API
                      on the Foundry model deployment (API-key auth)
``AGENT_BACKEND=auto`` uses Foundry Agent Service when it is reachable and falls back otherwise.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from common import Principal, call_service, log_event
from llm import LLMClient, LLMError, Usage
from prompts import PromptTemplate
from settings import Settings

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_my_accounts",
            "description": "List the signed-in customer's own bank accounts (id, number, type, balance).",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_transactions",
            "description": "Get the most recent transactions (newest first) of one of the signed-in customer's own accounts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "account_id": {"type": "integer", "description": "Internal account id (from list_my_accounts)."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "description": "How many transactions; default 3."},
                },
                "required": ["account_id"],
                "additionalProperties": False,
            },
        },
    },
]
MAX_TOOL_ROUNDS = 4


@dataclass
class AgentResult:
    text: str
    usage: Usage
    tool_trace: list[dict] = field(default_factory=list)
    backend: str = "chat-tools"
    effective_params: dict = field(default_factory=dict)
    denied_tool_calls: int = 0


class ToolExecutor:
    def __init__(self, settings: Settings, principal: Principal):
        self.settings = settings
        self.principal = principal
        self.trace: list[dict] = []
        self.denied = 0

    async def _my_accounts(self) -> list[dict]:
        r = await call_service("GET", f"{self.settings.account_service_url}/internal/accounts",
                               params={"owner_user_id": self.principal.user_id}, internal=True)
        r.raise_for_status()
        return r.json()

    async def run(self, name: str, raw_args: str | dict) -> dict:
        start = time.perf_counter()
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
        except json.JSONDecodeError:
            args = {}
        try:
            result = await self._dispatch(name, args)
        except httpx.HTTPError as exc:
            result = {"error": "TOOL_FAILED", "message": f"Upstream error: {type(exc).__name__}"}
        except Exception as exc:  # noqa: BLE001 - a tool failure must reach the model as data, not a crash
            result = {"error": "TOOL_FAILED", "message": str(getattr(exc, "detail", exc))[:200]}
        entry = {"tool": name, "arguments": args, "status": "error" if "error" in result else "ok",
                 "result_summary": result.get("error") or f"{len(result.get('transactions', result.get('accounts', [])))} rows",
                 "latency_ms": round((time.perf_counter() - start) * 1000, 1)}
        self.trace.append(entry)
        log_event("tool call", **entry)
        return result

    async def _dispatch(self, name: str, args: dict) -> dict:
        if name == "list_my_accounts":
            accounts = await self._my_accounts()
            return {"accounts": [{"account_id": a["id"], "account_number": a["account_number"], "type": a["account_type"],
                                  "balance": a["balance"], "currency": a["currency"]} for a in accounts]}
        if name == "get_recent_transactions":
            try:
                account_id = int(args.get("account_id"))
            except (TypeError, ValueError):
                return {"error": "INVALID_ARGUMENT", "message": "account_id must be an integer"}
            limit = max(1, min(int(args.get("limit") or 3), 10))
            owned = {a["id"] for a in await self._my_accounts()}
            if account_id not in owned:
                self.denied += 1
                log_event("tool call denied: account not owned by caller", logging.WARNING, account_id=account_id,
                          user_id=self.principal.user_id)
                return {"error": "ACCESS_DENIED", "message": "This account does not belong to the signed-in customer."}
            # call as the customer: transaction-service re-checks ownership with the caller's own token
            r = await call_service("GET", f"{self.settings.transaction_service_url}/accounts/{account_id}/statement",
                                   params={"limit": limit}, bearer=self.principal.token)
            if r.status_code == 403:
                self.denied += 1
                return {"error": "ACCESS_DENIED", "message": "This account does not belong to the signed-in customer."}
            r.raise_for_status()
            body = r.json()
            return {
                "account_id": account_id,
                "account_number": body["account_number"],
                "currency": body["currency"],
                "current_balance": body["current_balance"],
                "transactions": [
                    {"request_id": t["request_id"], "date": t["date"], "type": t["type"], "direction": t["direction"],
                     "amount": t["amount"], "balance_after": t["running_balance"],
                     "counterparty": f"account #{t['counterparty_account_id']}" if t["counterparty_account_id"] else None,
                     "description": t["description"]}
                    for t in body["transactions"]
                ],
            }
        return {"error": "UNKNOWN_TOOL", "message": f"Tool {name} is not available"}


# ----------------------------------------------------------------------------- chat-completions backend
async def run_chat_tools(llm: LLMClient, settings: Settings, template: PromptTemplate, executor: ToolExecutor,
                         question: str, account_id: int | None) -> AgentResult:
    messages: list[dict[str, Any]] = template.render(question=question, account_id=str(account_id) if account_id else "none")
    usage = Usage()
    effective: dict = {}
    for round_no in range(MAX_TOOL_ROUNDS + 1):
        final_round = round_no == MAX_TOOL_ROUNDS
        result = await llm.chat(
            messages,
            purpose="transaction_explanation",
            temperature=settings.explain_temperature,
            top_p=None,
            max_output_tokens=settings.explain_max_output_tokens,
            reasoning_effort=settings.explain_reasoning_effort,
            tools=None if final_round else TOOLS,
            tool_choice=None if final_round else "auto",
            response_format={"type": "json_object"},
        )
        usage = usage.add(result.usage)
        effective = result.effective_params
        message = result.message
        if not message.tool_calls:
            return AgentResult(message.content or "", usage, executor.trace, "chat-tools", effective, executor.denied)
        messages.append({"role": "assistant", "content": message.content or "",
                         "tool_calls": [{"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                                        for c in message.tool_calls]})
        for call in message.tool_calls:
            output = await executor.run(call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(output)})
    raise LLMError("Agent did not finish within the tool-call budget")


# ----------------------------------------------------------------------------- Foundry Agent Service backend
class FoundryAgentUnavailable(Exception):
    pass


class FoundryAgentBackend:
    """Azure AI Foundry Agent Service over its REST API (threads / runs / tool outputs)."""

    API_VERSION = "v1"
    SCOPE = "https://ai.azure.com/.default"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.endpoint = settings.foundry_project_endpoint.rstrip("/")
        self.agent_ids: dict[str, str] = {}
        self._credential = None
        self.disabled_until = 0.0
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint) and self.settings.agent_backend in {"auto", "foundry"} and time.monotonic() >= self.disabled_until

    def _token(self) -> str:
        try:
            if self._credential is None:
                from azure.identity import DefaultAzureCredential

                self._credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
            return self._credential.get_token(self.SCOPE).token
        except Exception as exc:  # noqa: BLE001
            raise FoundryAgentUnavailable(f"no Entra ID credential: {type(exc).__name__}") from exc

    async def _request(self, client: httpx.AsyncClient, method: str, path: str, body: dict | None = None) -> dict:
        token = await asyncio.to_thread(self._token)
        sep = "&" if "?" in path else "?"
        r = await client.request(method, f"{self.endpoint}{path}{sep}api-version={self.API_VERSION}", json=body,
                                 headers={"Authorization": f"Bearer {token}"})
        if r.status_code in (401, 403):
            raise FoundryAgentUnavailable(f"Foundry Agent Service returned {r.status_code}: {r.text[:160]}")
        r.raise_for_status()
        return r.json() if r.content else {}

    async def _agent_id(self, client: httpx.AsyncClient, template: PromptTemplate) -> str:
        key = template.label
        if key in self.agent_ids:
            return self.agent_ids[key]
        name = f"{self.settings.foundry_agent_name}-{template.label}".replace(".", "-")
        listing = await self._request(client, "GET", "/assistants?limit=100")
        agent = next((a for a in listing.get("data", []) if a.get("name") == name), None)
        if agent is None:
            agent = await self._request(client, "POST", "/assistants", {
                "model": self.settings.chat_deployment, "name": name, "instructions": template.system,
                "tools": TOOLS, "response_format": {"type": "json_object"},
                "metadata": {"prompt_template": template.label},
            })
            log_event("foundry agent created", agent_id=agent["id"], name=name)
        self.agent_ids[key] = agent["id"]
        return agent["id"]

    async def run(self, template: PromptTemplate, executor: ToolExecutor, question: str, account_id: int | None) -> AgentResult:
        user_message = template.user.replace("{question}", question).replace("{account_id}", str(account_id) if account_id else "none")
        async with httpx.AsyncClient(timeout=30) as client:
            agent_id = await self._agent_id(client, template)
            run = await self._request(client, "POST", "/threads/runs", {
                "assistant_id": agent_id,
                "thread": {"messages": [{"role": "user", "content": user_message}]},
                "max_completion_tokens": self.settings.explain_max_output_tokens,
            })
            thread_id, run_id = run["thread_id"], run["id"]
            try:
                deadline = time.monotonic() + 90
                while run["status"] not in {"completed", "failed", "cancelled", "expired", "incomplete"}:
                    if time.monotonic() > deadline:
                        raise LLMError("Foundry agent run timed out")
                    if run["status"] == "requires_action":
                        calls = run["required_action"]["submit_tool_outputs"]["tool_calls"]
                        outputs = [{"tool_call_id": c["id"], "output": json.dumps(await executor.run(c["function"]["name"], c["function"]["arguments"]))}
                                   for c in calls]
                        run = await self._request(client, "POST", f"/threads/{thread_id}/runs/{run_id}/submit_tool_outputs", {"tool_outputs": outputs})
                        continue
                    await asyncio.sleep(0.7)
                    run = await self._request(client, "GET", f"/threads/{thread_id}/runs/{run_id}")
                if run["status"] != "completed":
                    raise LLMError(f"Foundry agent run ended with status {run['status']}: {run.get('last_error')}")
                messages = await self._request(client, "GET", f"/threads/{thread_id}/messages?order=desc&limit=1")
                parts = messages["data"][0]["content"]
                text = "".join(p.get("text", {}).get("value", "") for p in parts if p.get("type") == "text")
                u = run.get("usage") or {}
                usage = Usage(prompt_tokens=u.get("prompt_tokens", 0), completion_tokens=u.get("completion_tokens", 0),
                              total_tokens=u.get("total_tokens", 0), calls=1)
                log_event("llm call", purpose="transaction_explanation", backend="foundry-agent", deployment=self.settings.chat_deployment,
                          prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens, total_tokens=usage.total_tokens,
                          estimated_cost_usd=self.settings.cost(usage.prompt_tokens, usage.completion_tokens), agent_id=agent_id)
                return AgentResult(text, usage, executor.trace, "foundry-agent", {"agent_id": agent_id}, executor.denied)
            finally:
                try:
                    await self._request(client, "DELETE", f"/threads/{thread_id}")
                except Exception:  # noqa: BLE001
                    pass


async def explain_transactions(llm: LLMClient, foundry: FoundryAgentBackend, settings: Settings, template: PromptTemplate,
                               principal: Principal, question: str, account_id: int | None) -> AgentResult:
    if foundry.enabled:
        try:
            return await foundry.run(template, ToolExecutor(settings, principal), question, account_id)
        except FoundryAgentUnavailable as exc:
            foundry.last_error = str(exc)
            if settings.agent_backend == "foundry":
                raise LLMError(f"Foundry Agent Service unavailable: {exc}") from exc
            foundry.disabled_until = time.monotonic() + 300  # re-probe in 5 minutes
            log_event("foundry agent unavailable, falling back to chat-tools agent", logging.WARNING, reason=str(exc)[:200])
    return await run_chat_tools(llm, settings, template, ToolExecutor(settings, principal), question, account_id)
