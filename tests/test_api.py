from fastapi.testclient import TestClient

from syncora_ai.agent import Agent
from syncora_ai.api import TenantServices, create_app
from syncora_ai.documents import NoDocuments
from syncora_ai.llm import LlmReply
from syncora_ai.tenants import Tenant, TenantRegistry

from .conftest import SECRET, FakeHmis, ScriptedLlm, make_settings, make_token

OTHER_SECRET = "other-hospital-secret-other-hospital-01"


def _tenant(tid: str, secret: str) -> Tenant:
    return Tenant(id=tid, name=tid, shared_secret=secret, hmis_base_url=f"http://{tid}.test",
                  documents_collection=f"{tid}_docs")


def _client(replies, tenants: list[Tenant] | None = None):
    tenants = tenants or [_tenant("default", SECRET)]
    registry = TenantRegistry(tenants)
    hmis_by_tenant = {t.id: FakeHmis() for t in tenants}
    services = {t.id: TenantServices(t, hmis_by_tenant[t.id], NoDocuments()) for t in tenants}
    settings = make_settings()
    agent = Agent(settings, ScriptedLlm(replies))
    client = TestClient(create_app(settings, agent, registry, services))
    client.hmis_by_tenant = hmis_by_tenant  # type: ignore[attr-defined]
    return client


def test_chat_requires_signed_context():
    with _client([LlmReply("hi")]) as c:
        assert c.post("/v1/chat", json={"message": "hi"}).status_code == 401
        assert c.post("/v1/chat", json={"message": "hi"}, headers={"X-Assistant-Context": "x.y"}).status_code == 401


def test_chat_returns_result():
    with _client([LlmReply("Hello")]) as c:
        r = c.post("/v1/chat", json={"message": "hi"}, headers={"X-Assistant-Context": make_token()})
        assert r.status_code == 200 and r.json()["answer"] == "Hello" and r.json()["usage"]["llmCalls"] == 1


def test_stream_emits_answer_event():
    with _client([LlmReply("Hello")]) as c:
        with c.stream("POST", "/v1/chat/stream", json={"message": "hi"}, headers={"X-Assistant-Context": make_token()}) as r:
            body = "".join(r.iter_text())
        assert "event: answer" in body and "Hello" in body


def test_stream_sends_heartbeat_while_the_model_is_slow(monkeypatch):
    import asyncio

    from syncora_ai import api as api_module

    monkeypatch.setattr(api_module, "HEARTBEAT_SECONDS", 0.05)

    class SlowLlm(ScriptedLlm):
        async def complete(self, messages, tools=None):
            await asyncio.sleep(0.3)
            return await super().complete(messages, tools)

    agent = Agent(make_settings(), SlowLlm([LlmReply("Hello")]))
    tenants = [_tenant("default", SECRET)]
    services = {t.id: TenantServices(t, FakeHmis(), NoDocuments()) for t in tenants}
    slow = TestClient(create_app(make_settings(), agent, TenantRegistry(tenants), services))
    with slow:
        with slow.stream("POST", "/v1/chat/stream", json={"message": "hi"},
                         headers={"X-Assistant-Context": make_token()}) as r:
            body = "".join(r.iter_text())
    assert ": ping" in body and body.index(": ping") < body.index("event: answer") and "Hello" in body


def test_multi_tenant_needs_tenant_header_and_matching_secret():
    tenants = [_tenant("alpha", SECRET), _tenant("beta", OTHER_SECRET)]
    with _client([LlmReply("ok"), LlmReply("ok")], tenants) as c:
        alpha_token = make_token(tenant="alpha")
        # No header when several hospitals are configured.
        assert c.post("/v1/chat", json={"message": "hi"}, headers={"X-Assistant-Context": alpha_token}).status_code == 401
        # Hospital alpha's token presented as hospital beta: wrong secret.
        r = c.post("/v1/chat", json={"message": "hi"},
                   headers={"X-Assistant-Context": alpha_token, "X-Tenant-Id": "beta"})
        assert r.status_code == 401
        # Unknown hospital.
        r = c.post("/v1/chat", json={"message": "hi"},
                   headers={"X-Assistant-Context": alpha_token, "X-Tenant-Id": "gamma"})
        assert r.status_code == 401
        # Correct pair works.
        r = c.post("/v1/chat", json={"message": "hi"},
                   headers={"X-Assistant-Context": alpha_token, "X-Tenant-Id": "alpha"})
        assert r.status_code == 200


def test_token_tenant_claim_must_match_header_even_with_shared_secret():
    tenants = [_tenant("alpha", SECRET), _tenant("beta", SECRET)]
    with _client([LlmReply("ok")], tenants) as c:
        r = c.post("/v1/chat", json={"message": "hi"},
                   headers={"X-Assistant-Context": make_token(tenant="alpha"), "X-Tenant-Id": "beta"})
        assert r.status_code == 401 and "tenant mismatch" in r.json()["detail"]


def test_tool_calls_go_to_the_callers_own_hospital():
    from .conftest import call

    tenants = [_tenant("alpha", SECRET), _tenant("beta", OTHER_SECRET)]
    replies = [LlmReply("", [call("query_hmis", {"sql": "SELECT TOP 5 PatientId FROM HMISAppointments"})]),
               LlmReply("done")]
    with _client(replies, tenants) as c:
        r = c.post("/v1/chat", json={"message": "appointments"},
                   headers={"X-Assistant-Context": make_token(tenant="beta", secret=OTHER_SECRET), "X-Tenant-Id": "beta"})
        assert r.status_code == 200
        assert c.hmis_by_tenant["beta"].queries and not c.hmis_by_tenant["alpha"].queries
