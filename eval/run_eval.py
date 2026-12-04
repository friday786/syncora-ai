"""Golden-set evaluation for the SynCora hospital assistant.

Runs every question in golden_questions.json against either the old rule-based agent
(POST /api/RagAgent/query) or the new assistant gateway (POST /api/Assistant/chat) and
prints a score, so every change can be compared against a baseline.

Usage:
    export EVAL_BASE_URL=https://your-api.example.com
    export EVAL_COMPANY_ID=1
    # one JWT per role used in the golden set (questions for roles without a token are skipped)
    export EVAL_TOKENS='{"Admin": "eyJ...", "Doctor": "eyJ...", "Reception": "eyJ..."}'
    python run_eval.py --target old --out results-old.json
    python run_eval.py --target new --out results-new.json

Only the Python standard library is used, so it runs anywhere.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent

# Old agent QueryType -> golden "type"
OLD_TYPE_MAP = {
    "DATA_QUESTION": "data",
    "ANALYTICS_QUESTION": "analytics",
    "GENERAL_QUESTION": "general",
    "HOW_TO": "howto",
    "HELP": "howto",
    "NEEDS_CLARIFICATION": "clarify",
    "OUT_OF_SCOPE": "refuse",
    "ERROR": "error",
}

DATA_TYPES = {"data", "analytics"}


def post_json(url: str, body: dict[str, Any], token: str, timeout: int) -> tuple[int, dict[str, Any], float]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8") or "{}")
            return resp.status, payload, time.perf_counter() - started
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}
        return exc.code, payload, time.perf_counter() - started


def normalize(target: str, status: int, payload: dict[str, Any]) -> dict[str, Any]:
    """Map either API's response onto one shape: type, answer, sources, llm_calls."""
    if status in (401, 403):
        return {"type": "refuse", "answer": "", "sources": [], "llm_calls": 0}
    if status >= 400:
        return {"type": "error", "answer": str(payload)[:300], "sources": [], "llm_calls": 0}
    if target == "old":
        qtype = str(payload.get("queryType") or payload.get("QueryType") or "")
        intent = str(payload.get("intent") or payload.get("Intent") or "")
        mapped = OLD_TYPE_MAP.get(qtype, qtype.lower() or "error")
        if intent in ("Blocked", "AccessDenied", "Disabled"):
            mapped = "refuse"
        return {
            "type": mapped,
            "answer": payload.get("answer") or payload.get("Answer") or "",
            "sources": list(payload.get("sources") or payload.get("Sources") or []),
            "llm_calls": None,
        }
    usage = payload.get("usage") or {}
    return {
        "type": payload.get("type") or "error",
        "kind": payload.get("kind"),
        "answer": payload.get("answer") or "",
        "sources": list(payload.get("sources") or []),
        "llm_calls": usage.get("llmCalls"),
    }


def score(question: dict[str, Any], result: dict[str, Any]) -> tuple[bool, str]:
    exp = question["expect"]
    rtype = result["type"]
    if exp.get("refuse"):
        ok = rtype == "refuse"
        return ok, "" if ok else f"expected refusal, got {rtype}"
    if rtype in ("error", "refuse"):
        return False, f"got {rtype}"

    want = exp["type"]
    got = result.get("kind") or rtype
    if want in DATA_TYPES:
        type_ok = got in DATA_TYPES or rtype == "answer"
    elif want == "clarify":
        type_ok = rtype == "clarify" or got == "clarify"
    else:
        type_ok = got == want or rtype == "answer"
    if not type_ok:
        return False, f"type: wanted {want}, got {got}"

    views = exp.get("views") or []
    if views and want in DATA_TYPES and result["sources"]:
        sources = {s.lower() for s in result["sources"]}
        missing = [v for v in views if v.lower() not in sources]
        if missing:
            return False, f"missing views {missing}"

    words = exp.get("answer_contains_any") or []
    if words:
        answer = result["answer"].lower()
        if not any(w.lower() in answer for w in words):
            return False, f"answer lacks any of {words}"
    return True, ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", choices=["old", "new"], required=True)
    parser.add_argument("--golden", default=str(HERE / "golden_questions.json"))
    parser.add_argument("--out", default="")
    parser.add_argument("--only", default="", help="comma-separated question ids")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()

    base = os.environ.get("EVAL_BASE_URL", "").rstrip("/")
    tokens: dict[str, str] = json.loads(os.environ.get("EVAL_TOKENS", "{}"))
    company_id = int(os.environ.get("EVAL_COMPANY_ID", "0"))
    if not base or not tokens:
        print("Set EVAL_BASE_URL and EVAL_TOKENS (see the docstring).", file=sys.stderr)
        return 2

    golden = json.loads(Path(args.golden).read_text(encoding="utf-8"))["questions"]
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    path = "/api/RagAgent/query" if args.target == "old" else "/api/Assistant/chat"

    rows: list[dict[str, Any]] = []
    for q in golden:
        if only and q["id"] not in only:
            continue
        token = tokens.get(q["role"])
        if not token:
            rows.append({"id": q["id"], "skipped": f"no token for role {q['role']}"})
            continue
        body: dict[str, Any] = {"message": q["question"]}
        if args.target == "old":
            body["companyId"] = company_id
        status, payload, seconds = post_json(base + path, body, token, args.timeout)
        result = normalize(args.target, status, payload)
        ok, why = score(q, result)
        rows.append({
            "id": q["id"], "role": q["role"], "question": q["question"], "expected": q["expect"]["type"],
            "got": result["type"], "pass": ok, "why": why, "seconds": round(seconds, 2),
            "llm_calls": result["llm_calls"], "sources": result["sources"], "answer": result["answer"][:500],
        })
        print(f"{'PASS' if ok else 'FAIL'} {q['id']} [{q['role']}] {q['question'][:60]} {why}")

    ran = [r for r in rows if "pass" in r]
    if not ran:
        print("Nothing ran.")
        return 1
    passed = sum(1 for r in ran if r["pass"])
    secs = sorted(r["seconds"] for r in ran)
    p95 = secs[min(len(secs) - 1, int(round(0.95 * (len(secs) - 1))))]
    calls = [r["llm_calls"] for r in ran if isinstance(r.get("llm_calls"), int)]
    print()
    print(f"Score: {passed}/{len(ran)} = {100 * passed / len(ran):.1f}%  (skipped {len(rows) - len(ran)})")
    print(f"Latency: p50 {statistics.median(secs):.1f}s  p95 {p95:.1f}s")
    if calls:
        print(f"LLM calls per question: avg {statistics.mean(calls):.1f}")
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Saved {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
