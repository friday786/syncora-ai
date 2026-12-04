import json

from syncora_ai.agent import Agent
from syncora_ai.context import verify
from syncora_ai.documents import NoDocuments
from syncora_ai.llm import LlmReply

from .conftest import SECRET, ScriptedLlm, call, make_settings, make_token


def _agent(llm, hmis, **kw):
    return Agent(make_settings(**kw), llm, hmis, NoDocuments())


async def _run(agent, message, token=None):
    token = token or make_token()
    return await agent.run(message, [], verify(token, SECRET), token)


async def test_data_question_uses_tool_and_never_sends_patient_names_to_llm(hmis):
    hmis.query_rows = [{"PatientName": "Ahmed Khan", "MrNumber": "SPH-0002", "AppTime": "10:00"}]
    llm = ScriptedLlm([
        LlmReply("", [call("query_hmis", {"sql": "SELECT TOP 50 * FROM vw_AppointmentDetails", "purpose": "today"})]),
        LlmReply("PATIENT_1 (MR_1) has an appointment at 10:00. Source: Appointments"),
    ])
    res = await _run(_agent(llm, hmis), "aaj ke appointments dikhao")
    assert res.type == "answer" and res.kind == "data"
    assert "Ahmed Khan (SPH-0002)" in res.answer
    assert res.sources == ["HMISAppointments"] and res.llm_calls == 2
    sent = json.dumps(llm.seen)
    assert "Ahmed Khan" not in sent and "SPH-0002" not in sent


async def test_placeholders_in_tool_args_are_restored_before_hmis_call(hmis):
    hmis.patients = [{"PatientId": 7, "FullName": "Sana Iqbal", "MrNumber": "SPH-0077"}]
    llm = ScriptedLlm([
        LlmReply("", [call("find_patient", {"name": "Sana"})]),
        LlmReply("", [call("query_hmis", {"sql": "SELECT TOP 1 * FROM vw_AppointmentDetails WHERE MrNumber = 'MR_1'"}, "c2")]),
        LlmReply("Done"),
    ])
    await _run(_agent(llm, hmis), "Sana ki last appointment")
    assert hmis.queries == ["SELECT TOP 1 * FROM vw_AppointmentDetails WHERE MrNumber = 'SPH-0077'"]


async def test_ask_user_returns_clarify(hmis):
    llm = ScriptedLlm([LlmReply("", [call("ask_user", {"question": "Which Ali? Please give the MR number."})])])
    res = await _run(_agent(llm, hmis), "Ali ki last visit")
    assert res.type == "clarify" and "MR number" in res.answer and res.llm_calls == 1


async def test_denied_data_becomes_refused(hmis):
    hmis.deny_query = True
    llm = ScriptedLlm([
        LlmReply("", [call("query_hmis", {"sql": "SELECT * FROM vw_GlAccountBalances"})]),
        LlmReply("Sorry, your role cannot see account balances."),
    ])
    res = await _run(_agent(llm, hmis), "cash balance?", make_token(role="Reception", domains=("appointments",)))
    assert res.type == "refused"


async def test_last_round_offers_no_tools_so_loop_always_ends(hmis):
    replies = [LlmReply("", [call("find_doctor", {"name": "Ali"}, f"c{i}")]) for i in range(2)]
    replies.append(LlmReply("Dr Ali's fee is 2000."))
    llm = ScriptedLlm(replies)
    res = await _run(_agent(llm, hmis, max_rounds=3), "Dr Ali fee")
    assert llm.tools_offered == [True, True, False]
    assert res.type == "answer" and "2000" in res.answer


async def test_patient_audience_cannot_use_staff_tools(hmis):
    llm = ScriptedLlm([
        LlmReply("", [call("query_hmis", {"sql": "SELECT * FROM vw_PatientSummary"})]),
        LlmReply("I can't see patient records."),
    ])
    res = await _run(_agent(llm, hmis), "show all patients", make_token(audience="patient", domains=()))
    assert hmis.queries == []
    tool_msg = [m for m in llm.seen[1] if m["role"] == "tool"][0]
    assert "not available" in tool_msg["content"]
    assert res.type == "answer"


async def test_state_is_isolated_between_requests(hmis):
    hmis.query_rows = [{"PatientName": "Private Person"}]
    agent = _agent(ScriptedLlm([
        LlmReply("", [call("query_hmis", {"sql": "SELECT TOP 5 * FROM vw_AppointmentDetails"})]),
        LlmReply("ok"),
        LlmReply("Hello! How can I help?"),
    ]), hmis)
    first = await _run(agent, "appointments")
    second = await _run(agent, "hi")
    assert first.citations and second.citations == [] and second.sources == []
    assert "Private Person" not in json.dumps(agent.llm.seen[2])
