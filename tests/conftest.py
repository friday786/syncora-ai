from __future__ import annotations

import json
import time
from typing import Any

import pytest

from syncora_ai.config import Settings
from syncora_ai.context import sign
from syncora_ai.llm import LlmReply, ToolCall

SECRET = "test-secret-test-secret-test-secret-0123"


def make_settings(**kw: Any) -> Settings:
    base = dict(
        llm_base_url="http://llm.test",
        llm_api_key="x",
        llm_model="fake",
    )
    base.update(kw)
    return Settings(**base)


def make_token(
    role: str = "Admin",
    domains: tuple[str, ...] = ("*",),
    audience: str = "staff",
    exp_in: int = 300,
    tenant: str | None = None,
    secret: str = SECRET,
) -> str:
    payload = {"sub": "u1", "role": role, "roles": [role], "cid": 1, "aud": audience, "domains": list(domains),
               "exp": int(time.time()) + exp_in, "tid": "t1"}
    if tenant:
        payload["ten"] = tenant
    return sign(payload, secret)


class ScriptedLlm:
    """Returns pre-scripted replies and records every prompt it was sent."""

    model = "fake"

    def __init__(self, replies: list[LlmReply]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []
        self.tools_offered: list[bool] = []

    async def complete(self, messages, tools=None):
        self.seen.append(json.loads(json.dumps(messages, default=str)))
        self.tools_offered.append(bool(tools))
        return self.replies.pop(0)


def call(name: str, args: dict[str, Any], id_: str = "c1") -> ToolCall:
    return ToolCall(id=id_, name=name, arguments=json.dumps(args))


class FakeHmis:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.patient_lookups: list[dict[str, Any]] = []
        self.deny_query = False
        self.query_rows: list[dict[str, Any]] = []
        self.patients: list[dict[str, Any]] = []

    async def schema(self, token):
        return {"ok": True,
                "tables": [{"name": "HMISAppointments", "purpose": "Appointments",
                            "columns": [{"name": "PatientId", "type": "int"}, {"name": "AppointmentDate", "type": "date"}]},
                           {"name": "HMISPatients", "purpose": "Patients",
                            "columns": [{"name": "Id", "type": "int"}, {"name": "MrNumber", "type": "nvarchar"}]}],
                "relationships": ["HMISAppointments.PatientId -> HMISPatients.Id"],
                "today": "2026-12-03"}

    async def query(self, token, sql, purpose):
        self.queries.append(sql)
        if self.deny_query:
            return {"ok": False, "error": "access denied for this user", "denied": True}
        return {"ok": True, "tables": ["HMISAppointments"], "rows": self.query_rows,
                "rowCount": len(self.query_rows), "truncated": False}

    async def find_patient(self, token, **criteria):
        self.patient_lookups.append(criteria)
        return {"ok": True, "patients": self.patients}

    async def find_doctor(self, token, **criteria):
        return {"ok": True, "doctors": [{"DoctorName": "Dr Ali", "Fee": 2000}]}

    async def guide(self, token, question):
        return {"ok": True, "found": True, "title": "Register patient", "answer": "Go to HMIS > Patient > New."}


@pytest.fixture
def hmis() -> FakeHmis:
    return FakeHmis()
