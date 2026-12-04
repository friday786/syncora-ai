# SynCora AI

SynCora AI is the hospital assistant for the **SynCora HMIS**. Staff ask questions in English,
Urdu or Roman Urdu ("aaj Dr Ahmed ki kitni appointments hain?"). The assistant decides which
hospital tables it needs, writes the SQL, gets the data through the hospital's own HMIS API, and
answers with the source. Later it will also answer from hospital documents such as SOPs,
policies and the formulary.

It runs as a **separate SaaS service**. Hospitals get the HMIS (Angular + .NET API). They never
get this code. One SynCora AI deployment can serve many hospitals (tenants).

---

## Short summary (Roman Urdu)

- **Kya hai:** Hospital ka AI assistant. User sawal poochta hai, AI khud decide karta hai kaun
  si tables chahiye, SQL likhta hai, aur jawab source ke saath deta hai.
- **DB credentials kahan hain:** Sirf hospital ke HMIS API server ki `appsettings.json` mein
  (`ConnectionStrings:SyncoraAiReadOnly`, ek read-only SQL login). SynCora AI ke paas koi DB
  password nahi hota, aur woh SQL Server se kabhi directly connect nahi karta.
- **Query kaun chalata hai:** AI SQL likhta hai, phir HMIS API usay check karta hai (sirf
  SELECT, sirf allowed tables/columns, user ke role ke hisaab se) aur read-only login se chalata
  hai. Har company sirf apna data dekhti hai (row-level security).
- **Patient privacy:** Patient ka naam, MR number, CNIC aur phone LLM ko jane se pehle
  `PATIENT_1`, `MR_1` jaise placeholders se badal diye jaate hain.
- **Chalana:** `.env` banao, `pip install -r requirements-dev.txt`, phir
  `uvicorn syncora_ai.api:app --port 8080`. HMIS API ki appsettings mein `AiService` section on karo.
  Details neeche "Run it locally" mein hain.
- **Naya hospital add karna:** `tenants.json` mein entry, us hospital ki appsettings mein same
  secret aur `TenantId`. Details "Add a hospital (tenant)" mein hain.

---

## Contents

1. [How it works](#1-how-it-works)
2. [Security model](#2-security-model)
3. [Repository layout](#3-repository-layout)
4. [Run it locally](#4-run-it-locally)
5. [Connect the HMIS API](#5-connect-the-hmis-api)
6. [Add a hospital (tenant)](#6-add-a-hospital-tenant)
7. [Use it](#7-use-it)
8. [Tools the agent can use](#8-tools-the-agent-can-use)
9. [Roles and data access](#9-roles-and-data-access)
10. [Hospital documents (Phase 2)](#10-hospital-documents-phase-2)
11. [Tests and evaluation](#11-tests-and-evaluation)
12. [HTTP API reference](#12-http-api-reference)
13. [Configuration reference](#13-configuration-reference)
14. [Deploy to production](#14-deploy-to-production)
15. [Troubleshooting](#15-troubleshooting)
16. [Where this came from, and roadmap](#16-where-this-came-from-and-roadmap)

---

## 1. How it works

```
 Browser (Angular HMIS)
   │  JWT (user logged in to HMIS)
   ▼
 HMIS .NET API   POST /api/Assistant/chat | /chat/stream          ── hospital's server
   │  • checks JWT, company, rate limit
   │  • works out which data domains the user's roles allow
   │  • signs a short-lived context token (HMAC-SHA256, ~3 min)
   │  • blocks write requests ("cancel/delete/update ...")
   │  • writes the audit log
   ▼
 SynCora AI      POST /v1/chat | /v1/chat/stream                  ── SaaS (this repo)
   │  headers: X-Tenant-Id, X-Assistant-Context
   │  • verifies the token with that hospital's secret
   │  • runs the agent loop: the LLM picks tools until it can answer from evidence
   │  • pseudonymizes patient data before it reaches the LLM
   ▼  (same token on every tool call)
 HMIS .NET API   POST /api/internal/assistant/{schema,query,find-patient,find-doctor,guide}
   │  • re-verifies the token, so tools run as the original user
   │  • SQL guard: one SELECT, allowed tables and columns for this role only
   │  • runs it with the READ-ONLY login from appsettings.json
   │  • SQL Server row-level security limits rows to the user's company
   │  • masks CNIC / phone, caps rows
   ▼
 SQL Server (hospital database)
```

**The agent loop** (`syncora_ai/agent.py`):

1. Build the system prompt. For staff it includes the **live schema**: the tables and columns
   this user's role may read, their foreign keys, and today's date. The HMIS API reads this from
   `INFORMATION_SCHEMA` and caches it, so new columns show up without code changes.
2. Send the question and the last 8 turns of history to the LLM, with the tool list.
3. The LLM either answers or calls tools (up to 4 per round). Tool results go back to the LLM.
   SQL errors also go back, so the model can fix its query.
4. Repeat for at most 6 rounds. The last round offers no tools, so the model must answer.
5. Return `{type, kind, answer, citations, sources, toolsUsed, usage, durationMs}`.

Every request gets its own tool runtime, so evidence from one user can never leak into another
user's answer.

---

## 2. Security model

| Layer | Where | What it stops |
| --- | --- | --- |
| JWT + company check | HMIS API gateway | Anonymous use, wrong company |
| Write-request block | HMIS API gateway | "Cancel my appointment" style requests (assistant is read-only) |
| Signed context token (HMAC, ~3 min, tenant-bound) | HMIS API → SynCora AI → HMIS API | SynCora AI widening access; replay against another hospital |
| Per-tenant secret | SynCora AI `tenants.json` | Hospital A's token used for hospital B |
| Role → domains → tables | HMIS API `AssistantAccessPolicy` | Reception reading OPD notes or accounts |
| SQL guard (ScriptDom parser) | HMIS API `AssistantSqlGuard` | Writes, multiple statements, `SELECT *`, other databases or schemas, tables or columns outside the role |
| Read-only SQL login with column GRANTs | SQL Server | Anything the guard misses: no write rights, no salary or CNIC columns |
| Row-level security on `CompanyId` | SQL Server | Seeing another company's rows, even with hand-written SQL |
| PII masking + row cap | HMIS API | CNIC/phone leaving the hospital; huge result sets |
| Pseudonymization | SynCora AI | Patient identities reaching the LLM provider |
| Medical-safety prompt | SynCora AI | Diagnosing or prescribing; it tells users to see a doctor or go to ER |

What SynCora AI **never** has:

- Database credentials or network access to SQL Server.
- The user's JWT. It only gets the signed context token.
- Permission to write anything.

---

## 3. Repository layout

```
syncora_ai/
  api.py            FastAPI app: /health, /v1/chat, /v1/chat/stream; tenant + token check
  agent.py          Agent loop, schema cache, result shape
  tools.py          Tool definitions and the per-request ToolRuntime
  prompts.py        Staff prompt, patient ("Shifa") prompt, schema rendering
  hmis_client.py    HTTP client for one hospital's /api/internal/assistant/* endpoints
  context.py        Sign/verify the HMAC context token (same format as the .NET signer)
  tenants.py        Hospital registry (TENANTS_FILE or single-tenant env)
  privacy.py        Pseudonymizer: PATIENT_1, MR_1, CNIC_1, PHONE_1 ...
  llm.py            Any OpenAI-compatible chat API (DeepSeek, OpenAI, Groq, local vLLM ...)
  documents.py      Document search over the hospital's Qdrant collection
  config.py         Service settings from environment variables
  ingest/           Phase 2 document ingestion (loaders, section-aware chunking, manifest, CLI)
tests/              Unit tests (fake LLM and fake HMIS, no network)
eval/               84 golden questions + run_eval.py (old agent vs new assistant)
Dockerfile, docker-compose.yml, .env.example, tenants.example.json
```

---

## 4. Run it locally

You need Python 3.11 or newer, and the HMIS API running (locally or on a test server).

```bash
git clone https://github.com/friday786/syncora-ai.git
cd syncora-ai
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

cp .env.example .env
```

Edit `.env`:

```ini
ASSISTANT_SHARED_SECRET=<a random string of 32+ chars, same as in the HMIS API>
HMIS_API_BASE_URL=http://localhost:5000       # where the HMIS .NET API runs
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=<your LLM key>
LLM_MODEL=deepseek-chat
```

Generate a secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.

Start it:

```bash
set -a && . ./.env && set +a    # Windows PowerShell: load the variables another way, or use Docker
uvicorn syncora_ai.api:app --port 8080 --reload
curl http://localhost:8080/health
# {"ok":true,"model":"deepseek-chat","documents":false,"tenants":1}
```

With Docker (includes Qdrant for documents):

```bash
docker compose up -d --build
```

---

## 5. Connect the HMIS API

All of this is on the hospital's HMIS API server, in its `appsettings.json`. That file is not
committed to git.

### 5.1 Turn the assistant on

```json
"AiService": {
  "Enabled": true,
  "BaseUrl": "http://localhost:8080",
  "TenantId": "default",
  "SharedSecret": "<same value as ASSISTANT_SHARED_SECRET / the tenant's secret>",
  "ContextTtlSeconds": 180,
  "RequestTimeoutSeconds": 100,
  "RoleDomains": { }
}
```

- `BaseUrl` is where SynCora AI runs. In SaaS it is the SynCora AI address, reachable from the
  hospital's API over a private link or VPN.
- `TenantId` is this hospital's id in SynCora AI's tenant registry (`default` for a single install).
- `RoleDomains` is optional. It overrides the default role rules, for example
  `"Reception": ["patients", "appointments", "doctors"]`.

### 5.2 Give the API a read-only database login

The API runs the assistant's SQL with its **own** read-only connection. It never uses the main
application connection:

```json
"ConnectionStrings": {
  "SyncoraAiReadOnly": "Server=...;Database=...;User Id=syncora_ai_reader;Password=...;TrustServerCertificate=True;ApplicationIntent=ReadOnly"
}
```

If this connection string is missing, the assistant's data tools refuse to run (they fail
closed). Create the login with the scripts in the HMIS API repo, in
`MinimalApi/Scripts/SyncoraAi/`. Run them in this order:

| Script | What it does |
| --- | --- |
| `01-create-reader.sql` | Creates the `syncora_ai_reader` login and user, then grants `SELECT` only on allowed tables. Salary, CNIC, phone and password columns are left out. |
| `02-row-level-security.sql` | Adds the security policy so the reader only sees rows where `CompanyId = SESSION_CONTEXT('CompanyId')` and `IsDeleted = 0`. |
| `03-drop-old-rag-views.sql` | Drops the 25 old `vw_*` views of the previous rule-based agent. **Run it only after the old agent is removed from the API.** |

### 5.3 Network

- Keep `/api/internal/assistant/*` off the public reverse proxy. Only SynCora AI should reach it.
  The calls are also protected by the signed token.
- Expose SynCora AI's port 8080 only on the private network.

---

## 6. Add a hospital (tenant)

1. Pick an id, such as `city-lhr` (lower case letters, digits, `-` or `_`).
2. Generate a secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
3. Add the hospital to `tenants.json` on the SynCora AI server. You can copy
   `tenants.example.json` to start:

   ```json
   {"tenants": [
     {"id": "city-lhr", "name": "City Hospital Lahore",
      "sharedSecretEnv": "TENANT_CITY_LHR_SECRET",
      "hmisApiBaseUrl": "https://hmis-api.city-hospital.internal",
      "enabled": true}
   ]}
   ```

   Put the secret itself in the environment (`TENANT_CITY_LHR_SECRET=...`), not in the file.
   Set `TENANTS_FILE=/app/tenants.json`.
4. In that hospital's HMIS API `appsettings.json`, set `AiService:TenantId` to `city-lhr` and
   `AiService:SharedSecret` to the same secret.
5. Restart SynCora AI. The startup log lists the loaded hospitals.

Each hospital gets:

- Its own secret.
- Its own HMIS API, used for every tool call.
- Its own document collection in Qdrant.
- Its own schema cache.

A token always carries its hospital id (`ten`). If the header and the token disagree, the
request is rejected. To stop serving a hospital, set `"enabled": false` and restart.

---

## 7. Use it

### From the HMIS (normal use)

The Angular app calls only the HMIS API. It never calls SynCora AI directly.

```ts
// one answer
this.http.post('/api/Assistant/chat', { message, history, conversationId });

// streaming (Server-Sent Events): `tool` events while it works, then one `answer` event
fetch('/api/Assistant/chat/stream', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${jwt}` },
  body: JSON.stringify({ message, history })
});
```

`history` is the last few turns: `[{ "role": "user" | "assistant", "content": "..." }]`.

The answer looks like this:

```json
{
  "type": "answer",            // answer | clarify | refused | error
  "kind": "data",              // data | howto | document | general | clarify
  "answer": "Aaj Dr Ahmed ki 12 appointments hain: 9 pending, 3 completed.\nSource: Appointments",
  "citations": [{"kind": "hmis", "label": "today appointments", "tables": ["HMISAppointments"], "rows": 2}],
  "sources": ["HMISAppointments"],
  "toolsUsed": ["find_doctor", "query_hmis"],
  "usage": {"llmCalls": 3, "promptTokens": 4120, "completionTokens": 180},
  "durationMs": 4210,
  "warning": null
}
```

- `clarify` means the assistant asked one question back, for example "Three patients are called
  Ali Khan. Which MR number?" Show it like a normal reply. The user's next message continues.
- `refused` means the user's role cannot see that data, or they asked to change something.

### Example questions

- "Aaj ki pending appointments dikhao"
- "Dr Sara ki roster is hafte ki"
- "MR SPH-0077 ki last OPD visit mein kya medicines likhi thi?" (doctors only)
- "Is mahine ki total billing aur refunds" (accounts/admin)
- "ICU mein kitne beds khali hain?"
- "Patient register kaise karte hain?" (product guide)
- "Visiting hours kya hain?" (documents, after Phase 2)

### Calling SynCora AI directly (testing only)

```bash
TOKEN=$(python - <<'PY'
import time
from syncora_ai.context import sign
print(sign({"sub": "1", "role": "Admin", "roles": ["Admin"], "cid": 1, "aud": "staff",
            "domains": ["*"], "exp": int(time.time()) + 300, "tid": "dev", "ten": "default"},
           "<ASSISTANT_SHARED_SECRET>"))
PY
)
curl -s localhost:8080/v1/chat -H "X-Assistant-Context: $TOKEN" -H "X-Tenant-Id: default" \
     -H 'Content-Type: application/json' -d '{"message":"aaj kitni appointments hain?"}'
```

The tools still go to the HMIS API, so it must be running and must use the same secret.

---

## 8. Tools the agent can use

| Tool | What it does | Who gets it |
| --- | --- | --- |
| `query_hmis` | One read-only `SELECT` (CTE allowed) on the tables in the user's schema | staff |
| `find_patient` | Search by MR number, name or phone. Returns up to 10 matches; phone and CNIC are never returned | staff with `patients` |
| `find_doctor` | Active doctors with name, qualification and fee | staff, patients |
| `product_guide` | How-to answers about the SynCora software | staff |
| `search_documents` | SOPs, policies, formulary, panel rules and FAQs from this hospital's library | staff, patients |
| `ask_user` | Ask one clarification question | all |

The model chooses the tables itself, guided by the live schema. The tables it may use are
limited by the allowlist in the HMIS API (`AssistantTableCatalog`) and by the user's role.

---

## 9. Roles and data access

The HMIS API decides this. SynCora AI only receives the result inside the signed token.

| Domain | Tables (examples) | Who gets it by default |
| --- | --- | --- |
| patients | HMISPatients | all staff except pharmacy |
| doctors, roster | HMISEmployees (no salary/personal columns), HMISDoctorRosters, HMISDoctorRosterDays | all staff (patients get doctors + roster through find_doctor only) |
| appointments | HMISAppointments | all staff except pharmacy |
| opd, er, ipd | HMISOpdVisits, HMISOPDHealthRecords, HMISOPDMedications, HMISErVisits, HMISIpdAdmissions ... | clinical roles (Doctor, Consultant, Nurse, MedicalOfficer, Physician, Surgeon) |
| facilities | HMISRooms, HMISWards | all staff except pharmacy |
| billing | HMISBills, HMISBillItems, HMISReceipts, refunds, packages, panels | finance and default staff (reception, cashier, lab ...) |
| lab | HMISLabTests, HMISLabTestRates, group tests | all staff except pharmacy |
| pharmacy | HMISPharmacySales, sale items, returns | pharmacy, clinical, finance |
| items | InvItems | everyone on staff |
| policies | Policies, HMISDepartmentPolicies, PolicyShiftDetails, HMISDoctorAgreements | finance and default staff |
| config | AppCompanyConfigs (lookup labels) | all staff |
| financial | GLAccounts, GLSubAccounts, GLVouchers, GLVoucherDetails | finance roles |
| `*` (all) | everything above | Admin, SuperAdmin |

The exact list lives in `Services/Assistant/AssistantAccessPolicy.cs` and
`AssistantTableCatalog.cs` in the HMIS API. Change a role with `AiService:RoleDomains`.

---

## 10. Hospital documents (Phase 2)

The search side already works. The agent calls `search_documents`, and until documents are
loaded it answers honestly that the library is empty.

To load documents (PDF, Word, Markdown, text):

```bash
pip install -r requirements-ingest.txt
export QDRANT_URL=http://localhost:6333
python -m syncora_ai.ingest --tenant default --dir ./hospital-docs --audience staff --version 2026-12
python -m syncora_ai.ingest --tenant default --dir ./patient-faqs --audience all
python -m syncora_ai.ingest --tenant default --dir ./hospital-docs --dry-run   # check without writing
```

- `--audience`: `staff` documents are hidden from the patient assistant; `patient` and `all`
  documents can be shown to patients.
- Optional per-file metadata goes in `visitor_policy.pdf.meta.json`:
  `{"title": "Visitor Policy", "audience": "all", "version": "v3", "effective_date": "2026-11-01", "department": "Nursing"}`.
- Re-running is incremental. Only changed files are processed, and removed files are removed
  from the library. State is kept in `INGEST_STATE_DIR`.
- Chunking is section-aware. Text is split at headings such as `3.2 Visiting hours`, so each
  answer can cite the document, section and page.
- Scanned PDFs have no text. The ingester warns about them. Run OCR first (for example
  `ocrmypdf in.pdf out.pdf`).

---

## 11. Tests and evaluation

```bash
pytest -q          # unit tests: agent loop, privacy, tokens, tenants, API, ingestion. No network.
```

Golden-set evaluation against a running HMIS API:

```bash
export EVAL_BASE_URL=https://test-hmis-api.example
export EVAL_COMPANY_ID=1
export EVAL_TOKENS='{"Admin": "<jwt>", "Doctor": "<jwt>", "Reception": "<jwt>"}'
python eval/run_eval.py --target old --out results-old.json   # previous rule-based agent (baseline)
python eval/run_eval.py --target new --out results-new.json   # SynCora AI through /api/Assistant/chat
```

`eval/golden_questions.json` has 84 questions in English, Urdu and Roman Urdu. They include
role-based refusals, write requests, prompt injection and medical-safety cases. When you learn
real hospital facts, add them to `answer_contains_any`. Do not ship a change that lowers the score.

---

## 12. HTTP API reference

### SynCora AI (this service, internal network)

| Method | Path | Headers | Body | Returns |
| --- | --- | --- | --- | --- |
| GET | `/health` | none | none | `{ok, model, documents, tenants}` |
| POST | `/v1/chat` | `X-Tenant-Id`, `X-Assistant-Context` | `{message (1-2000), history[], conversationId?}` | result JSON (section 7) |
| POST | `/v1/chat/stream` | same | same | SSE: `event: tool` `{name, label}` ..., then `event: answer` result, or `event: error` |

The response is `401` for a missing, forged or expired token, an unknown tenant, or a tenant
mismatch.

### Context token

`base64url(json) + "." + base64url(HMAC-SHA256(secret, base64url(json)))`

| Claim | Meaning |
| --- | --- |
| `sub` | user id |
| `role`, `roles` | primary role, all roles |
| `cid` | company id |
| `aud` | `staff` or `patient` |
| `domains` | data domains allowed, `["*"]` for admins |
| `exp` | expiry (unix seconds; 30 s clock skew allowed) |
| `tid` | trace id (also in the HMIS audit log) |
| `ten` | tenant (hospital) id |

### HMIS API bridge (called by SynCora AI with the token)

| Path | Body | Returns |
| --- | --- | --- |
| `POST /api/internal/assistant/schema` | `{}` | `{ok, tables:[{name, domain, purpose, columns:[{name,type}], notes}], relationships:["A.Col -> B.Id"], joinHints, today}` |
| `POST /api/internal/assistant/query` | `{sql, purpose}` | `{ok, error, denied, tables, rows, rowCount, truncated}` |
| `POST /api/internal/assistant/find-patient` | `{mrNumber?, name?, phone?}` | `{ok, patients:[...]}` |
| `POST /api/internal/assistant/find-doctor` | `{name?, speciality?}` | `{ok, doctors:[...]}` |
| `POST /api/internal/assistant/guide` | `{question}` | `{ok, found, title, answer, category}` |

---

## 13. Configuration reference

| Variable | Default | Meaning |
| --- | --- | --- |
| `TENANTS_FILE` | empty | JSON tenant registry. When empty, one `default` tenant is built from the next two variables |
| `ASSISTANT_SHARED_SECRET` | none | Single-tenant HMAC secret (32+ chars) |
| `HMIS_API_BASE_URL` | none | Single-tenant HMIS API URL |
| `TENANT_NAME` | Default hospital | Display name of the single tenant |
| `HMIS_TIMEOUT_SECONDS` | 30 | Timeout per tool call to the HMIS API |
| `LLM_BASE_URL` | https://api.openai.com/v1 | Any OpenAI-compatible endpoint |
| `LLM_API_KEY` | empty | LLM key |
| `LLM_MODEL` | gpt-4o-mini | Model name, e.g. `deepseek-chat` |
| `LLM_TEMPERATURE` | 0.1 | Keep low for factual answers |
| `AGENT_MAX_ROUNDS` | 6 | LLM rounds per question |
| `AGENT_MAX_TOOL_CALLS_PER_ROUND` | 4 | Tool calls per round |
| `AGENT_TIMEOUT_SECONDS` | 90 | Whole-question timeout |
| `AGENT_MAX_ROWS_TO_LLM` | 50 | Rows of a result shown to the LLM |
| `SCHEMA_CACHE_SECONDS` | 600 | How long a role's schema is cached |
| `PSEUDONYMIZE` | true | Replace patient identifiers before the LLM. Keep it on |
| `QDRANT_URL` | empty | Document library. Empty means no documents |
| `DOCUMENTS_COLLECTION` | hospital_documents | Collection name for the single tenant |
| `EMBEDDING_MODEL` | paraphrase-multilingual-MiniLM-L12-v2 | Multilingual (Urdu/English) embeddings |
| `INGEST_STATE_DIR` | .ingest-state | Where ingestion remembers file hashes |

---

## 14. Deploy to production

- [ ] SynCora AI runs in its own container (`docker compose up -d`), on a private network.
- [ ] `tenants.json` is mounted read-only. Secrets come from the environment or a secret store.
- [ ] Each hospital's HMIS API has `AiService` set (Enabled, BaseUrl, TenantId, SharedSecret).
- [ ] Each hospital's HMIS API has `ConnectionStrings:SyncoraAiReadOnly` pointing to `syncora_ai_reader`.
- [ ] SQL scripts 01 and 02 have run. Test by logging in as `syncora_ai_reader`: an UPDATE must
      fail, and another company's rows must not be visible.
- [ ] `/api/internal/assistant/*` is not reachable from the internet.
- [ ] `PSEUDONYMIZE=true`.
- [ ] The golden-set eval score is equal to or better than the old agent.
- [ ] Only after the old agent is removed: run `03-drop-old-rag-views.sql`.

---

## 15. Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| HMIS returns 503 "The hospital assistant is not enabled." | `AiService:Enabled` is false or `BaseUrl` is empty |
| HMIS returns 503 "unavailable right now" | SynCora AI is down or unreachable from the HMIS API (check `/health`) |
| SynCora AI 401 `bad signature` | Secrets differ between `appsettings.json` and the tenant |
| SynCora AI 401 `context expired` | Server clocks are more than 30 s apart, or `ContextTtlSeconds` is too small |
| SynCora AI 401 `invalid tenant` | `AiService:TenantId` is not in `tenants.json`, or the tenant is disabled |
| Answer: "role cannot see that data" | Expected for that role. Change it with `AiService:RoleDomains` if needed |
| Tool error "SyncoraAiReadOnly is not configured" | Add the read-only connection string (section 5.2) |
| SQL error "SELECT permission was denied" | The table or column is not granted to `syncora_ai_reader`. Re-run script 01 after changing the catalog |
| "document library is empty" | Run the ingester for that tenant, and set `QDRANT_URL` |

---

## 16. Where this came from, and roadmap

SynCora AI started from the Greenfield assistant (FastAPI + Qdrant + DeepSeek tool-calling
agent). It was rebuilt for hospitals:

- **Removed:** the FBR/HR prompts, logo and catalog; employee/OCR database code; PF search; the
  bundled FBR PDFs; the React demo frontend.
- **Fixed:** there was no authentication, and raw client SQL was executed. A shared tool runtime
  mixed evidence between users. The regex SQL allowlist could be bypassed. Patient PII went to
  the LLM. Chunking was naive.
- **Added:** signed tenant-bound context, the HMIS bridge (no DB credentials here),
  pseudonymization, role-based domains, live schema, multi-tenant SaaS, section-aware
  incremental ingestion, and the golden-set eval.

Roadmap:

1. Side-by-side eval against the old rule-based agent, then remove the old agent from the HMIS
   API and Angular.
2. Replace the two old Angular assistant widgets with one chat component on `/api/Assistant/chat/stream`.
3. Load hospital documents (SOPs, policies, formulary) and add hybrid BM25 + vector search
   with a reranker.
4. Patient assistant ("Shifa", `aud = patient`), with doctors, timings, fees and public
   documents only.
