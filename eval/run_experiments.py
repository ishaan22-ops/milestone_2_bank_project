"""Controlled Gen AI experiments E1-E5 (+ E6 threshold sweep) on the production RAG pipeline.

Runs inside the ai-assistant-service container so it uses the exact production code,
Azure OpenAI deployments, Azure Blob documents and Qdrant:

    docker compose exec ai-assistant-service python eval/run_experiments.py            # all
    docker compose exec ai-assistant-service python eval/run_experiments.py E1 E4      # some

Each experiment changes ONE variable against the baseline configuration below and writes
  eval/results/<experiment>.json        full per-question results
  eval/results/experiment_log.csv       one appended row per configuration (date, config, metrics)
"""
from __future__ import annotations

import asyncio
import csv
import itertools
import json
import re
import statistics
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, "/app")
sys.stdout.reconfigure(line_buffering=True)

from llm import LLMClient, Usage  # noqa: E402
from pipeline import RagPipeline, parse_answer  # noqa: E402
from prompts import PromptRegistry  # noqa: E402
from rag import Ingestor, VectorStore, extract_pages  # noqa: E402
from settings import Settings  # noqa: E402

EVAL = Path(__file__).resolve().parent
RESULTS = EVAL / "results"
LOG = RESULTS / "experiment_log.csv"
LOG_FIELDS = ["date", "experiment", "variable", "value", "configuration", "questions", "accuracy", "format_compliance",
              "citation_hit_rate", "retrieval_hit_rate", "consistency", "unsupported_statements", "avg_prompt_tokens",
              "avg_completion_tokens", "avg_total_tokens", "cost_per_1000_usd", "avg_latency_ms", "notes"]
DECLINE_RE = re.compile(r"could not find|couldn't find|cannot find|can't find|not (?:mentioned|provided|available|included|covered|in the)|"
                        r"no information|unable to (?:find|answer)|don't have|do not have|answer_found\"?\s*:\s*false", re.I)

BASE = Settings()
BASELINE = replace(BASE, chunk_size_tokens=200, chunk_overlap_tokens=30, top_k=4, similarity_threshold=0.35,
                   reasoning_effort="minimal", response_format="json_schema", rag_prompt_version="3")


def load_questions() -> list[dict]:
    with open(EVAL / "evaluation.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return [r for r in rows if r["expected_behaviour"] in {"answer", "not_found"}]


def norm(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d)", "", text.lower()).replace("per cent", "%").replace(" %", "%")


def facts_present(text: str, must_include: str) -> bool:
    if not must_include:
        return True
    body = norm(text)
    return all(any(norm(alt.strip()) in body for alt in group.split("|")) for group in must_include.split(";"))


def score(q: dict, status: str, answer: str, sources: list[dict]) -> dict:
    expected_docs = {d for d in q["expected_document"].split("|") if d}
    cited = {s["document"] for s in sources}
    if q["expected_behaviour"] == "not_found":
        correct = status == "not_found" or bool(DECLINE_RE.search(answer))
    else:
        correct = status == "answered" and facts_present(answer, q["must_include"])
    return {"correct": correct, "citation_hit": bool(expected_docs & cited) if expected_docs else None}


def usage_row(usages: list[Usage], latencies: list[float], s: Settings) -> dict:
    n = max(len(usages), 1)
    p = sum(u.prompt_tokens for u in usages) / n
    c = sum(u.completion_tokens for u in usages) / n
    e = sum(u.embedding_tokens for u in usages) / n
    return {"avg_prompt_tokens": round(p, 1), "avg_completion_tokens": round(c, 1), "avg_total_tokens": round(p + c, 1),
            "cost_per_1000_usd": round(s.cost(p, c, e) * 1000, 4), "avg_latency_ms": round(statistics.mean(latencies), 0) if latencies else 0}


def log_row(**row) -> None:
    RESULTS.mkdir(exist_ok=True)
    new = not LOG.exists()
    with LOG.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({"date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), **{k: row.get(k, "") for k in LOG_FIELDS[1:]}})
    print(f"  -> {row['experiment']} {row['variable']}={row['value']}: acc={row.get('accuracy')} fmt={row.get('format_compliance')} "
          f"cons={row.get('consistency')} unsup={row.get('unsupported_statements')} tokens={row.get('avg_total_tokens')} "
          f"lat={row.get('avg_latency_ms')}ms")


def save(name: str, payload: dict) -> None:
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


class Lab:
    def __init__(self) -> None:
        self.llm = LLMClient(BASELINE)
        self.store = VectorStore(BASELINE)
        self.pipeline = RagPipeline(BASELINE, self.llm, self.store)
        self.prompts = PromptRegistry(BASELINE.prompts_dir)
        self.questions = load_questions()

    async def run_set(self, s: Settings, template_version: str, collection: str | None = None, questions=None) -> list[dict]:
        template = self.prompts.get("rag_answer", template_version)
        out = []
        for q in questions or self.questions:
            t0 = time.perf_counter()
            r = await self.pipeline.answer(q["question"], template, settings=s, collection=collection)
            parsed = parse_answer(r.raw_output) if r.model_called else None
            valid = parsed is not None if r.model_called else None
            if not r.model_called or parsed is not None:
                status, text, sources = r.status, r.answer, r.sources  # exactly what the client would receive
            else:
                # no valid JSON (e.g. plain prompt): judge the raw text itself so content quality is still measured
                text = r.raw_output
                status = "not_found" if DECLINE_RE.search(text) else "answered"
                sources = [{"document": h.document, "page": h.page} for h in r.passing_hits if h.document.lower() in text.lower()]
            sc = score(q, status, text, sources)
            out.append({"id": q["id"], "type": q["type"], "question": q["question"], "status": status,
                        "answer": text[:600], "raw_output": r.raw_output[:800],
                        "format_valid": valid, "sources": sources,
                        "top_hits": [{"doc": h.document, "page": h.page, "score": h.score} for h in r.hits],
                        "usage": r.usage.__dict__, "latency_ms": round((time.perf_counter() - t0) * 1000), **sc,
                        "model_called": r.model_called, "effective_params": r.effective_params})
        return out

    @staticmethod
    def summarise(rows: list[dict]) -> dict:
        model_rows = [r for r in rows if r["model_called"]]
        cites = [r["citation_hit"] for r in rows if r["citation_hit"] is not None]
        return {"questions": len(rows), "accuracy": round(sum(r["correct"] for r in rows) / len(rows), 3),
                "format_compliance": round(sum(bool(r["format_valid"]) for r in model_rows) / len(model_rows), 3) if model_rows else "",
                "citation_hit_rate": round(sum(cites) / len(cites), 3) if cites else ""}

    # ------------------------------------------------------------------ E1 prompt design
    async def e1(self) -> None:
        print("E1 prompt design (plain v1 vs structured v2 vs few-shot v3)")
        payload = {}
        for version, label in [("1", "plain"), ("2", "structured"), ("3", "few-shot")]:
            # isolate the prompt: no JSON mode/schema enforcement, threshold gate off so the prompt alone must decline
            s = replace(BASELINE, response_format="none", similarity_threshold=0.0)
            rows = await self.run_set(s, version)
            summary = self.summarise(rows)
            payload[label] = {"summary": summary, "rows": rows}
            log_row(experiment="E1", variable="prompt_template", value=f"rag_answer.v{version} ({label})",
                    configuration="chunk200/30 top_k4 threshold0(off) response_format=none effort=minimal",
                    **summary, **usage_row([Usage(**r["usage"]) for r in rows], [r["latency_ms"] for r in rows], s))
        save("E1_prompt_design", payload)

    # ------------------------------------------------------------------ E2 temperature
    async def e2(self) -> None:
        print("E2 temperature 0.0/0.3/0.7/1.0 (5 repeats) + reasoning effort as the controllable alternative")
        probe_qs = [q for q in self.questions if q["id"] in {"Q02", "Q04", "Q09"}]
        payload = {}
        variants = [("temperature", t, {"temperature": t}) for t in (0.0, 0.3, 0.7, 1.0)]
        variants += [("reasoning_effort", e, {"temperature": None, "reasoning_effort": e}) for e in ("minimal", "low", "medium")]
        for variable, value, overrides in variants:
            s = replace(BASELINE, **overrides)
            self.pipeline.llm = LLMClient(s)  # fresh client: observe whether the deployment accepts the value
            rows, cons_scores, latencies, usages = [], [], [], []
            for q in probe_qs:
                answers = []
                for _ in range(5):
                    t0 = time.perf_counter()
                    r = await self.pipeline.answer(q["question"], self.prompts.get("rag_answer", "3"), settings=s)
                    latencies.append((time.perf_counter() - t0) * 1000)
                    usages.append(r.usage)
                    answers.append({"answer": r.answer, "correct": score(q, r.status, r.answer, r.sources)["correct"],
                                    "sources": sorted({src["document"] for src in r.sources}), "effective": r.effective_params})
                texts = [a["answer"] for a in answers]
                jacc = [len(set(x.lower().split()) & set(y.lower().split())) / max(len(set(x.lower().split()) | set(y.lower().split())), 1)
                        for x, y in itertools.combinations(texts, 2)]
                facts = sum(a["correct"] for a in answers) / len(answers)
                cons = round(statistics.mean(jacc), 3)
                cons_scores.append(cons)
                rows.append({"id": q["id"], "fact_consistency": facts, "lexical_similarity": cons,
                             "distinct_source_sets": len({tuple(a["sources"]) for a in answers}), "answers": answers})
            effective = rows[0]["answers"][0]["effective"]
            payload[f"{variable}={value}"] = {"requested": overrides, "effective_params": effective, "rows": rows}
            accuracy = round(statistics.mean(r["fact_consistency"] for r in rows), 3)
            note = "deployment rejected temperature -> model default 1.0 used" if effective.get("temperature") == "model-default" else ""
            log_row(experiment="E2", variable=variable, value=value, configuration=f"rag_answer.v3 json_schema; effective={json.dumps(effective)}",
                    questions=f"{len(probe_qs)}x5", accuracy=accuracy, consistency=round(statistics.mean(cons_scores), 3), notes=note,
                    **usage_row(usages, latencies, s))
        self.pipeline.llm = self.llm
        save("E2_temperature", payload)

    # ------------------------------------------------------------------ E3 chunk size
    async def e3(self) -> None:
        print("E3 chunk size 100/200/400 tokens (overlap 15%, page-bounded)")
        ingestor = Ingestor(BASELINE, self.llm, self.store)
        payload = {}
        for size, overlap in [(100, 15), (200, 30), (400, 60)]:
            collection = f"exp_chunks_{size}"
            report = await ingestor.run(collection=collection, chunk_size=size, chunk_overlap=overlap, force=True)
            s = replace(BASELINE, chunk_size_tokens=size, chunk_overlap_tokens=overlap)
            rows = await self.run_set(s, "3", collection=collection)
            answerable = [r for r in rows if r["type"] != "unanswerable"]
            hit = [any(h["doc"] in r_q["expected_document"].split("|") for h in r["top_hits"])
                   for r, r_q in zip(rows, self.questions) if r_q["type"] != "unanswerable"]
            summary = self.summarise(rows)
            payload[str(size)] = {"chunks": report.chunks_total, "summary": summary, "rows": rows}
            log_row(experiment="E3", variable="chunk_size_tokens", value=f"{size} (overlap {overlap})",
                    configuration=f"collection={collection} chunks={report.chunks_total} top_k4 threshold0.35 v3",
                    retrieval_hit_rate=round(sum(hit) / len(hit), 3), **summary,
                    **usage_row([Usage(**r["usage"]) for r in rows], [r["latency_ms"] for r in rows], s),
                    notes=f"{report.chunks_total} chunks; answerable={len(answerable)}")
        save("E3_chunk_size", payload)

    # ------------------------------------------------------------------ E4 top-k
    async def e4(self) -> None:
        print("E4 top-k 2/4/8")
        payload = {}
        for k in (2, 4, 8):
            s = replace(BASELINE, top_k=k)
            rows = await self.run_set(s, "3")
            hit = [any(h["doc"] in q["expected_document"].split("|") for h in r["top_hits"])
                   for r, q in zip(rows, self.questions) if q["type"] != "unanswerable"]
            summary = self.summarise(rows)
            payload[str(k)] = {"summary": summary, "rows": rows}
            log_row(experiment="E4", variable="top_k", value=k, configuration="chunk200/30 threshold0.35 v3 json_schema",
                    retrieval_hit_rate=round(sum(hit) / len(hit), 3), **summary,
                    **usage_row([Usage(**r["usage"]) for r in rows], [r["latency_ms"] for r in rows], s))
        save("E4_top_k", payload)

    # ------------------------------------------------------------------ E5 grounding
    async def judge(self, question: str, answer: str, reference: str) -> dict:
        # Step 1: extract claims from the answer alone. The judge never sees the reference here, so it cannot
        # copy claims out of the documents instead of the answer.
        extract = [
            {"role": "system", "content": (
                "Split the text inside <answer> into atomic factual claims about a bank's products, fees, rates, "
                "time limits or rules, quoting the answer's own figures and wording. Ignore greetings, advice to "
                "contact the bank, and statements that information is unavailable or varies. If the answer contains "
                'no such claims return an empty list. Return JSON: {"claims": [string]}')},
            {"role": "user", "content": f"<answer>\n{answer}\n</answer>"},
        ]
        r = await self.llm.chat(extract, purpose="e5_judge_extract", temperature=None, top_p=None, max_output_tokens=2000,
                                reasoning_effort="low", response_format={"type": "json_object"})
        try:
            texts = [str(c) for c in json.loads(r.message.content)["claims"]]
        except (ValueError, KeyError, TypeError):
            texts = []
        if not texts:
            return {"claims": [], "unsupported": 0, "total": 0}
        # Step 2: verify each extracted claim against the full reference documents.
        numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
        verify = [
            {"role": "system", "content": (
                "You are a strict fact-checker for a bank. For each numbered CLAIM decide whether the REFERENCE "
                "DOCUMENTS explicitly support it (same figures, same conditions). A claim with a different figure, "
                "or one the documents do not mention, is unsupported. "
                'Return JSON: {"verdicts": [{"n": int, "supported": boolean}]} with one verdict per claim.')},
            {"role": "user", "content": f"REFERENCE DOCUMENTS:\n{reference}\n\nCLAIMS:\n{numbered}"},
        ]
        r = await self.llm.chat(verify, purpose="e5_judge_verify", temperature=None, top_p=None, max_output_tokens=2500,
                                reasoning_effort="low", response_format={"type": "json_object"})
        try:
            verdicts = {int(v["n"]): bool(v["supported"]) for v in json.loads(r.message.content)["verdicts"]}
        except (ValueError, KeyError, TypeError):
            verdicts = {}
        claims = [{"claim": t, "supported": verdicts.get(i + 1, False)} for i, t in enumerate(texts)]
        return {"claims": claims, "unsupported": sum(1 for c in claims if not c["supported"]), "total": len(claims)}

    async def e5(self) -> None:
        print("E5 grounding: RAG vs model-only")
        # ground truth = the full text of every document in Azure Blob Storage
        container = Ingestor(BASELINE, self.llm, self.store).blob_service.get_container_client(BASELINE.blob_container)
        reference = "\n\n".join(
            f"=== {b.name} ===\n" + "\n".join(t for _, t in extract_pages(b.name, container.download_blob(b.name).readall()))
            for b in container.list_blobs())
        answerable = [q for q in self.questions if q["type"] != "unanswerable"]
        bare = [{"role": "system", "content": "You are Harbourline Bank's virtual assistant. Answer the customer's question concisely."}]
        payload = {}
        for mode in ("model_only", "rag"):
            rows, usages, latencies = [], [], []
            for q in answerable:
                t0 = time.perf_counter()
                if mode == "rag":
                    r = await self.pipeline.answer(q["question"], self.prompts.get("rag_answer", "3"))
                    answer, usage, status = r.answer, r.usage, r.status
                else:
                    c = await self.llm.chat(bare + [{"role": "user", "content": q["question"]}], purpose="e5_model_only",
                                            temperature=None, top_p=None, max_output_tokens=800, reasoning_effort="minimal")
                    answer, usage, status = c.message.content or "", c.usage, "answered"
                latencies.append((time.perf_counter() - t0) * 1000)
                usages.append(usage)
                verdict = await self.judge(q["question"], answer, reference) if status == "answered" else {"claims": [], "unsupported": 0, "total": 0}
                rows.append({"id": q["id"], "question": q["question"], "status": status, "answer": answer[:800],
                             "correct": facts_present(answer, q["must_include"]) and status == "answered", **verdict})
            unsupported = sum(r["unsupported"] for r in rows)
            claims = sum(r["total"] for r in rows)
            payload[mode] = {"unsupported_statements": unsupported, "claims": claims, "rows": rows}
            log_row(experiment="E5", variable="grounding", value=mode, configuration="v3 json_schema top_k4" if mode == "rag" else "no retrieval, minimal system prompt",
                    questions=len(rows), accuracy=round(sum(r["correct"] for r in rows) / len(rows), 3),
                    unsupported_statements=f"{unsupported}/{claims} claims", **usage_row(usages, latencies, BASELINE))
        save("E5_grounding", payload)

    # ------------------------------------------------------------------ E6 threshold (supplementary)
    async def e6(self) -> None:
        print("E6 similarity threshold sweep (retrieval only)")
        tops = []
        for q in self.questions:
            hits, _, _ = await self.pipeline.retrieve(q["question"], top_k=4, threshold=0)
            tops.append({"id": q["id"], "type": q["type"], "top_score": hits[0].score if hits else 0,
                         "top_doc": hits[0].document if hits else None})
        payload = {"scores": tops, "sweep": {}}
        for th in (0.30, 0.35, 0.40, 0.45, 0.50):
            ans_pass = [t["top_score"] >= th for t in tops if t["type"] != "unanswerable"]
            unans_block = [t["top_score"] < th for t in tops if t["type"] == "unanswerable"]
            payload["sweep"][th] = {"answerable_reaching_model": sum(ans_pass), "of": len(ans_pass),
                                    "unanswerable_gated": sum(unans_block), "of_unanswerable": len(unans_block)}
            log_row(experiment="E6", variable="similarity_threshold", value=th, configuration="top_k4 chunk200/30",
                    questions=len(tops), retrieval_hit_rate=round(sum(ans_pass) / len(ans_pass), 3),
                    notes=f"answerable passing gate {sum(ans_pass)}/{len(ans_pass)}; unanswerable stopped before model {sum(unans_block)}/{len(unans_block)}")
        save("E6_threshold", payload)


async def main(selected: list[str]) -> None:
    lab = Lab()
    for name in selected or ["E1", "E2", "E3", "E4", "E5", "E6"]:
        await getattr(lab, name.lower())()


if __name__ == "__main__":
    asyncio.run(main([a.upper() for a in sys.argv[1:]]))
