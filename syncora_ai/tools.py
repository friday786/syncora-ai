"""Tools the agent may call, and a per-request runtime that executes them.

A new ToolRuntime is created for every request, so evidence and flags can never leak between
users (the shared-runtime bug in the original Greenfield agent).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .context import UserContext
from .documents import DocumentSearch
from .hmis_client import HmisTools
from .privacy import Pseudonymizer


log = logging.getLogger("syncora_ai.tools")


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required or []},
        },
    }


QUERY_HMIS = _fn(
    "query_hmis",
    "Run ONE read-only T-SQL SELECT on the allowed hospital tables (see SCHEMA). Returns rows.",
    {
        "sql": {"type": "string", "description": "Single SELECT (optionally WITH ... SELECT) using only SCHEMA tables"},
        "purpose": {"type": "string", "description": "Short reason, e.g. 'today pending appointments'"},
    },
    ["sql"],
)
FIND_PATIENT = _fn(
    "find_patient",
    "Find patients by MR number, name or phone. Use before patient-specific questions when the patient "
    "is not uniquely identified. Returns up to 10 matches.",
    {
        "mrNumber": {"type": "string"},
        "name": {"type": "string"},
        "phone": {"type": "string"},
    },
)
FIND_DOCTOR = _fn(
    "find_doctor",
    "Find doctors by name or speciality/qualification. Returns name, qualification, fee and status.",
    {"name": {"type": "string"}, "speciality": {"type": "string"}},
)
SEARCH_DOCUMENTS = _fn(
    "search_documents",
    "Search hospital documents: SOPs, department policies, formulary, panel/insurance rules, patient FAQs.",
    {"query": {"type": "string"}, "top_k": {"type": "integer", "description": "1-8, default 5"}},
    ["query"],
)
PRODUCT_GUIDE = _fn(
    "product_guide",
    "How to use the SynCora HMIS software (register patient, book appointment, roster, pharmacy return...).",
    {"question": {"type": "string"}},
    ["question"],
)
ASK_USER = _fn(
    "ask_user",
    "Ask the user ONE clarification question when the request is ambiguous (e.g. several patients match).",
    {"question": {"type": "string"}},
    ["question"],
)

STAFF_TOOLS = [QUERY_HMIS, FIND_PATIENT, FIND_DOCTOR, SEARCH_DOCUMENTS, PRODUCT_GUIDE, ASK_USER]
PATIENT_TOOLS = [FIND_DOCTOR, SEARCH_DOCUMENTS, ASK_USER]


def tools_for(ctx: UserContext) -> list[dict[str, Any]]:
    return PATIENT_TOOLS if ctx.audience == "patient" else STAFF_TOOLS


@dataclass
class ToolRuntime:
    ctx: UserContext
    token: str
    hmis: HmisTools
    documents: DocumentSearch
    pseudo: Pseudonymizer
    max_rows: int = 50
    max_cell_chars: int = 200
    citations: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    data_ok: bool = False
    guide_ok: bool = False
    docs_ok: bool = False
    denied: bool = False
    clarify_question: str | None = None

    def _add_source(self, name: str | None) -> None:
        if name and name not in self.sources:
            self.sources.append(name)

    def _shrink_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for row in rows[: self.max_rows]:
            slim = {}
            for k, v in row.items():
                if v is None:
                    continue
                if isinstance(v, str) and len(v) > self.max_cell_chars:
                    v = v[: self.max_cell_chars - 3] + "..."
                slim[k] = v
            out.append(slim)
        return self.pseudo.mask_rows(out)

    async def dispatch(self, name: str, raw_args: str) -> dict[str, Any]:
        """Run one tool call. Always returns a JSON-serialisable dict (errors included)."""
        allowed = {t["function"]["name"] for t in tools_for(self.ctx)}
        if name not in allowed:
            return {"ok": False, "error": f"tool '{name}' is not available"}
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return {"ok": False, "error": "arguments must be a JSON object"}
        args = self.pseudo.reveal_args(args)  # placeholders -> real values, only on our side
        self.tools_used.append(name)

        if name == "ask_user":
            self.clarify_question = str(args.get("question") or "").strip() or "Could you clarify your question?"
            return {"ok": True, "asked": True}
        if name == "query_hmis":
            return await self._query(str(args.get("sql") or ""), str(args.get("purpose") or ""))
        if name == "find_patient":
            crit = {k: str(args[k]).strip() for k in ("mrNumber", "name", "phone") if args.get(k)}
            if not crit:
                return {"ok": False, "error": "give mrNumber, name or phone"}
            res = await self.hmis.find_patient(self.token, **crit)
            return self._rows_result(res, "patients", "Patients")
        if name == "find_doctor":
            crit = {k: str(args[k]).strip() for k in ("name", "speciality") if args.get(k)}
            res = await self.hmis.find_doctor(self.token, **crit)
            return self._rows_result(res, "doctors", "Doctors")
        if name == "product_guide":
            res = await self.hmis.guide(self.token, str(args.get("question") or ""))
            if res.get("ok") and res.get("found"):
                self.guide_ok = True
                self.citations.append({"kind": "guide", "label": res.get("title") or "SynCora user guide"})
                self._add_source("SynCora user guide")
            return res
        if name == "search_documents":
            top_k = max(1, min(int(args.get("top_k") or 5), 8))
            res = await self.documents.search(str(args.get("query") or ""), top_k, self.ctx.audience)
            for hit in res.get("hits") or []:
                self.docs_ok = True
                self.citations.append({
                    "kind": "document", "label": hit.get("doc"), "page": hit.get("page"), "section": hit.get("section"),
                })
                self._add_source(hit.get("doc"))
            return res
        return {"ok": False, "error": f"unknown tool {name}"}

    def _rows_result(self, res: dict[str, Any], key: str, label: str) -> dict[str, Any]:
        if res.get("denied"):
            self.denied = True
            return res
        if not res.get("ok"):
            return res
        rows = res.get(key) or []
        self._add_source(label)
        return {"ok": True, "count": len(rows), key: self._shrink_rows(rows)}

    async def _query(self, sql: str, purpose: str) -> dict[str, Any]:
        if not sql.strip():
            return {"ok": False, "error": "sql is required"}
        # DEBUG only: SQL can contain patient identifiers once placeholders are revealed.
        log.debug("query_hmis trace=%s purpose=%r sql=%s", self.ctx.trace_id, purpose, sql)
        res = await self.hmis.query(self.token, sql, purpose)
        log.debug("query_hmis trace=%s ok=%s error=%s rows=%s", self.ctx.trace_id, res.get("ok"), res.get("error"), res.get("rowCount"))
        if res.get("denied"):
            self.denied = True
            return res
        if not res.get("ok"):
            # Guard / SQL errors go back to the model so it can correct the query.
            return {"ok": False, "error": res.get("error") or "query failed"}
        rows = res.get("rows") or []
        self.data_ok = True
        views = res.get("tables") or res.get("views") or []
        for v in views:
            self._add_source(v)
        self.citations.append({"kind": "hmis", "label": purpose or "HMIS query", "tables": views, "rows": len(rows)})
        shown = self._shrink_rows(rows)
        total = int(res.get("rowCount") or len(rows))
        return {
            "ok": True,
            "rowCount": total,
            "shown": len(shown),
            "truncated": bool(res.get("truncated")) or total > len(shown),
            "rows": shown,
        }
