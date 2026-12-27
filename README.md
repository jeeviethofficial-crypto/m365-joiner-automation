# JoinerLeaver

Idempotent Microsoft 365 user onboarding automation built as a clean, security-first Automation Engineer portfolio project.

**Scope**: Onboarding only (no offboarding and no MCP server in this version). Runs safely with `MOCK_MODE=true` by default—no Microsoft 365 account or tenant required.

---

## Architecture & Data Flow

```text
n8n Form Trigger ─▶ Manager Approval ─▶ HTTP Request (POST $env.N8N_API_BASE_URL/joiners)
(local npm, Node 24)                              │
                                                  ▼
                                           FastAPI Service
                                       ┌──────────┼──────────┐
                                       ▼          ▼          ▼
                               SQLite Audit   Jinja2     PowerShell 7
                               (who/what/    Welcome     (arg-list exec,
                                when/result)  Email      no shell string)
                                                             │
                                                             ▼
                                                    IGraphClient Interface
                                                  ┌──────────┴──────────┐
                                                  ▼                     ▼
                                           MockGraphClient       MsGraphClient
                                        (MOCK_MODE=true)      (Microsoft.Graph SDK)
```

---

## Original Workflow

```text
n8n form -> manager approval -> FastAPI -> PowerShell script -> Microsoft Graph
```

FastAPI also renders the department-specific welcome email (`templates/welcome.html.j2`) and records the audit trail (`who`, `what`, `when`, `result`) in SQLite.

### Process Map

```mermaid
flowchart LR
    A[n8n Form Trigger<br/>New Hire Details] --> B[Manager Approval<br/>Wait Webhook Gate]
    B -->|Rejected| R[Record Manager Rejection]
    B -->|Approved| C[n8n HTTP Request<br/>POST /joiners + X-API-Key]
    C -->|4xx / 5xx / Network Error| F[Send Failure Alert<br/>Service Desk Notification]
    C -->|200 / 201| G[Onboarding Succeeded]

    subgraph FastAPI Service
        C --> D1[API Key Auth &<br/>Pydantic Validation]
        D1 --> D2[(SQLite Audit Log<br/>who / what / when / result)]
        D1 --> D3[PowerShell Runner<br/>arg-list exec + 429 retry]
        D3 --> D4[Jinja2 Renderer<br/>templates/welcome.html.j2]
    end

    subgraph PowerShell 7 + Microsoft Graph
        D3 --> E1[scripts/New-Joiner.ps1<br/>idempotent + -WhatIf + JSON]
        E1 --> E2[scripts/GraphClient.psm1]
        E2 -->|MOCK_MODE=true| M[Local JSON Mock State]
        E2 -->|MOCK_MODE=false| MS[Microsoft Graph PowerShell SDK]
    end
```

---

## Tech Stack (Free Tools Only)

| Layer | Tool | Purpose |
| --- | --- | --- |
| Orchestration & Form UI | **Self-hosted n8n in Docker** *(or local npm via Node 24)* | Intake form, manager approval gate, HTTP Request to FastAPI, failure alert (no Execute Command node) |
| API & Retry Engine | **Python + FastAPI** | `POST /joiners` & `GET /joiners/{id}`, `X-API-Key` auth, Pydantic validation, structured JSON logs, transient-only retries respecting Graph `Retry-After` |
| Welcome Email | **Jinja2** | Renders `templates/welcome.html.j2` with department-specific onboarding guidance and zero passwords |
| Audit Log & State | **SQLite** | Records who requested onboarding, what ran, UTC timestamp, and result |
| Provisioning Script | **PowerShell 7 (`pwsh`)** | `scripts/New-Joiner.ps1` with `-WhatIf`, JSON output, and idempotent re-runs |
| Identity Provider | **Microsoft Graph PowerShell SDK** | `Microsoft.Graph.*` cmdlets abstracted behind `scripts/GraphClient.psm1` (`MOCK_MODE=true` by default) |
| Testing | **pytest + Pester** | Automated unit & integration tests for FastAPI, Jinja2, n8n workflow JSON, and PowerShell |

---

## Project Structure

```text
joiner-leaver/
├── .env.example                 # Template env vars (never commit .env)
├── .gitignore                   # Excludes .env, SQLite DBs, .venv, mock state, node_modules
├── .nvmrc                       # Pins Node 24 LTS when running n8n locally via npm
├── package.json                 # Local npm launcher config for n8n
├── pyproject.toml               # pytest configuration
├── requirements.txt             # Python dependencies
├── scripts/
│   ├── GraphClient.psm1         # Shared mock/real Microsoft Graph interface
│   ├── New-Joiner.ps1           # Idempotent onboarding script (-WhatIf, JSON)
│   └── start-n8n.sh             # Local npm n8n launcher (Node 24, Execute Command disabled)
├── api/
│   ├── auth.py                  # Constant-time X-API-Key verification
│   ├── config.py                # Env settings (MOCK_MODE=true by default)
│   ├── db.py                    # SQLite persistence & audit log repository
│   ├── logging_config.py        # Structured JSON logs w/ secret redaction
│   ├── mailer.py                # Auto-escaped Jinja2 welcome email renderer
│   ├── main.py                  # FastAPI app (POST /joiners, GET /joiners/{id})
│   ├── models.py                # Strict Pydantic request/response schemas
│   └── ps_runner.py             # Safe subprocess arg-list runner & retry logic
├── templates/
│   └── welcome.html.j2          # Department-specific email (no passwords)
├── n8n/
│   └── joiner-workflow.json     # Form -> Approval -> HTTP Request -> Failure Alert
└── tests/
    ├── New-Joiner.Tests.ps1     # Pester tests for PowerShell & Graph interface
    ├── test_api.py              # pytest suite for API, retries, audit, email
    └── test_n8n_workflow.py     # pytest structural & security checks for n8n
```

---

## Setup & Running Locally (`MOCK_MODE=true`)

### Prerequisites
- **Python** 3.11+
- **PowerShell 7** (`pwsh`) with **Pester** 5+
- **Self-hosted n8n** via **Docker** (original target setup) or **Node.js 24 LTS + npm** (local non-Docker option)

### 1. Configure Environment Variables
```bash
cp .env.example .env
# Generate a local API key and set JOINER_API_KEY in .env:
openssl rand -hex 32
```
Keep `MOCK_MODE=true` in `.env` so all provisioning runs against local mock JSON state (`data/mock_graph_state.json`) without touching any real Microsoft tenant.

`N8N_API_BASE_URL` controls the FastAPI URL in a single setting:
- Local npm n8n: `N8N_API_BASE_URL=http://localhost:8000`
- Self-hosted n8n in Docker: `N8N_API_BASE_URL=http://host.docker.internal:8000`

### 2. Start the FastAPI Service
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

set -a && source .env && set +a
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

Test dry-run (`what_if: true`) and mock provisioning (`what_if: false`):
```bash
curl -s -X POST http://localhost:8000/joiners \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $JOINER_API_KEY" \
  -d '{
    "first_name": "Ada",
    "last_name": "Lovelace",
    "user_principal_name": "ada.lovelace@contoso.example",
    "department": "Engineering",
    "license_sku": "M365_E3_MOCK",
    "requested_by": "manager.jane@contoso.example",
    "what_if": true
  }' | python3 -m json.tool
```

Query the audit record in SQLite:
```bash
curl -s http://localhost:8000/joiners/<JOINER_ID> \
  -H "X-API-Key: $JOINER_API_KEY" | python3 -m json.tool
```

### 3. Run the PowerShell Script Directly
```bash
# Dry-run (-WhatIf)
pwsh -NoProfile -File ./scripts/New-Joiner.ps1 \
  -FirstName Ada -LastName Lovelace \
  -UserPrincipalName ada.lovelace@contoso.example \
  -Department Engineering -LicenseSku M365_E3_MOCK -WhatIf

# Run twice to verify idempotency (1st: created/added/assigned, 2nd: already_*)
pwsh -NoProfile -File ./scripts/New-Joiner.ps1 \
  -FirstName Ada -LastName Lovelace \
  -UserPrincipalName ada.lovelace@contoso.example \
  -Department Engineering -LicenseSku M365_E3_MOCK
```

### 4. Run Self-Hosted n8n

**Option A — Self-hosted n8n in Docker (original stack):**
```bash
docker run -d --name joiner-leaver-n8n \
  -p 5678:5678 \
  --add-host=host.docker.internal:host-gateway \
  -e N8N_API_BASE_URL=http://host.docker.internal:8000 \
  -e N8N_BLOCK_ENV_ACCESS_IN_NODE=false \
  -e 'N8N_NODES_EXCLUDE=["n8n-nodes-base.executeCommand"]' \
  -v n8n_data:/home/node/.n8n \
  n8nio/n8n:latest
```

**Option B — Local n8n via npm (Node 24 LTS, no Docker):**
```bash
nvm use 24
npm install
./scripts/start-n8n.sh
```

Then in the n8n UI (`http://localhost:5678`):
1. Import `n8n/joiner-workflow.json`.
2. Create an **HTTP Header Auth** credential named `JoinerLeaver API Key (X-API-Key)` with header name `X-API-Key` and value matching `JOINER_API_KEY` from `.env`.
3. Submit the **New Hire Onboarding Form**, then approve or reject via the **Manager Approval Wait** resume URL (`?decision=approved` or `?decision=rejected`).

### 5. Run Automated Tests
```bash
# PowerShell Pester suite
pwsh -NoProfile -Command 'Import-Module Pester -MinimumVersion 5.0.0; Invoke-Pester ./tests/New-Joiner.Tests.ps1'

# Python pytest suite (API, retries, SQLite audit log, Jinja2 template, n8n JSON)
.venv/bin/pytest -v
```

---

## Least-Privilege Microsoft Graph Permissions

When switching to a live Microsoft 365 tenant (`MOCK_MODE=false`), `scripts/GraphClient.psm1` requires only the minimum Graph permissions below instead of broad admin scopes like `Directory.ReadWrite.All` or `Group.ReadWrite.All`:

| Graph Permission | Cmdlets Used | Reason (Least Privilege) |
| --- | --- | --- |
| `User.ReadWrite.All` | `Get-MgUser`, `New-MgUser`, `Get-MgUserLicenseDetail`, `Set-MgUserLicense` | Query existing users for idempotency, create new joiner accounts, read assigned licenses, and assign license SKUs. More narrowly scoped `User.ManageIdentities.All` cannot assign licenses. |
| `GroupMember.ReadWrite.All` | `Get-MgGroup`, `Get-MgGroupMember`, `New-MgGroupMemberByRef` | Look up `Dept-<Department>` groups, check membership, and add the joiner without granting permission to create/delete groups or alter group settings (which `Group.ReadWrite.All` would allow). |
| `Organization.Read.All` | `Get-MgSubscribedSku` | Read tenant subscribed license SKUs to map part numbers (e.g. `ENTERPRISEPACK`) to `SkuId` GUIDs without broad `Directory.Read.All`. |

---

## Security Controls
- **No secrets in code, logs, or Git**: `.env`, SQLite DBs, and `.n8n/` are gitignored; `api/logging_config.py` masks `api_key`, `password`, `client_secret`, and `token` fields in structured JSON logs.
- **No shell injection**: `api/ps_runner.py` invokes `pwsh` with an explicit `list[str]` and `shell=False`, backed by strict Pydantic allowlist validation in `api/models.py`.
- **Constant-time API auth**: `api/auth.py` fails closed (`503`) if `JOINER_API_KEY` is empty and validates `X-API-Key` with `hmac.compare_digest`.
- **No passwords in welcome emails**: `templates/welcome.html.j2` uses Jinja2 HTML autoescaping and never includes passwords; in real Graph mode `New-GraphUserRecord` generates a throwaway one-time `PasswordProfile` with `ForceChangePasswordNextSignIn = $true` and discards it immediately.
- **Transient-only retries**: Only `429`, `5xx`, and timeouts retry, honoring Graph `Retry-After`; permanent `400`/`401`/`403`/`404` errors fail fast.
- **No `Execute Command` node**: `n8n/joiner-workflow.json` contains no `executeCommand` node and both n8n launch modes set `N8N_NODES_EXCLUDE=["n8n-nodes-base.executeCommand"]`.

---

## Rollback Steps

Because every run records exact per-step actions (`created` vs `already_exists`, `added` vs `already_member`, `assigned` vs `already_assigned`), roll back **only** what that run actually changed:

1. **Check the audit record**:
   ```bash
   curl -s http://localhost:8000/joiners/<JOINER_ID> -H "X-API-Key: $JOINER_API_KEY" | python3 -m json.tool
   ```
2. **In `MOCK_MODE=true`**:
   - Delete or edit `data/mock_graph_state.json` to reset simulated users/memberships.
   - Keep `data/joiner_leaver.db` intact so the audit trail stays complete.
3. **In `MOCK_MODE=false` (live Microsoft 365 tenant)**:
   - **License (`actions.license == "assigned"`)**: Remove only the assigned SKU (`Set-MgUserLicense -UserId <userId> -RemoveLicenses @(<skuId>) -AddLicenses @()`).
   - **Group (`actions.group == "added"`)**: Remove only the added group membership (`Remove-MgGroupMemberByRef -GroupId <groupId> -DirectoryObjectId <userId>`).
   - **User (`actions.user == "created"`)**: Disable sign-in first (`Update-MgUser -UserId <userId> -AccountEnabled:$false`), then soft-delete if confirmed (`Remove-MgUser -UserId <userId>`). **Never** delete a user when `actions.user == "already_exists"`.

---

## Mock-Mode Testing Disclosure

| Component | Verified Locally | Only Tested in Mock Mode / Not Tested Live |
| --- | --- | --- |
| `scripts/New-Joiner.ps1` | Pester tests for `-WhatIf`, creation, group add, optional license, idempotent re-run, invalid SKU error, parameter validation | Real Microsoft Graph SDK execution (`MOCK_MODE=false`), live Entra ID `PasswordProfile` policies, live Graph `429` headers |
| `scripts/GraphClient.psm1` | Mock JSON state CRUD and unit tests for `Convert-GraphException` (`429` + `Retry-After`, `403`) | Live `Connect-MgGraph` session and `Microsoft.Graph.*` cmdlet calls against a real tenant |
| `api/` + SQLite + `templates/welcome.html.j2` | `pytest` end-to-end against real `pwsh` in mock mode, auth (`401`/`403`/`503`), validation (`422`), arg-list safety (`shell=False`), injected `429`/permanent retry behavior, department HTML rendering, secret redaction | High-concurrency SQLite load and real SMTP delivery |
| `n8n/joiner-workflow.json` | `pytest` validation for required nodes, `$env.N8N_API_BASE_URL` wiring, error routing, and absence of `executeCommand` / secrets | Interactive execution inside a live Docker or npm `n8n` instance |
# m365-joiner-automation
# m365-joiner-automation
# m365-joiner-automation
