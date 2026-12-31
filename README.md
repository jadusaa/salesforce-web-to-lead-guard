# Salesforce Web-to-Lead Picklist Sync & Validation Gateway

A standalone service that keeps a public lead form in lock-step with the org's real
Salesforce picklists, validates every submission, and only lets clean leads into the
sales queue.

```
salesforce-web-to-lead-guard/
├── app/
│   ├── config.py             # env-driven Settings
│   ├── db.py                 # SQLite: idempotency, hold_queue, dead_letters, drift_events, schema_versions
│   ├── validators.py         # picklist membership, Country→State dependency, phone, email/junk filter
│   ├── salesforce_client.py  # OAuth2 (client_credentials default, refresh_token fallback), Describe, Lead create, WebToLead
│   ├── picklist_sync.py      # describe → versioned schema JSON + drift diff + webhook alert
│   ├── delivery.py           # retries on 429/5xx, dead-letter + alert
│   ├── intake.py             # POST /intake pipeline (idempotency → validate → hold/forward)
│   ├── reports.py            # weekly hold-queue summary
│   └── main.py               # FastAPI app
├── static/form.html          # embeddable dynamic form (Country / State / Industry from /schema)
├── scripts/
│   ├── sync_picklists.py     # CLI for cron: pull + drift alert
│   └── weekly_report.py      # CLI: write data/reports/weekly_hold_report_*.json
├── salesforce/               # sfdx project: 3 Lead validation rules, ready for `sf project deploy start`
├── tests/                    # pytest + local mock Salesforce (no network, $0)
├── requirements.txt
└── .env.example
```

## Quick start

```bash
cd ~/builds/salesforce-web-to-lead-guard
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # fill SF_* values (see "Connect a free Developer Edition org")
set -a; source .env; set +a
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8077
```

Then:

| Step | Call |
|---|---|
| Pull picklists, write version 1 | `curl -X POST http://127.0.0.1:8077/sync` |
| See current schema | `curl http://127.0.0.1:8077/schema` |
| Hosted embeddable form | open `http://127.0.0.1:8077/form` (iframe it or copy static/form.html) |
| Submit a lead | `POST /intake` JSON (+ optional `Idempotency-Key` header) |
| Hold queue | `GET /hold-queue?reason=other_industry` |
| Weekly report | `GET /reports/weekly` (JSON) · `POST /reports/weekly/export` (writes file) |

### Doing it yourself (curl)

```bash
curl -s -X POST http://127.0.0.1:8077/intake \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"first_name":"Dana","last_name":"Reyes","company":"Northwind Labs",
       "email":"dana.reyes@northwindlabs.com","phone":"+1 415 555 0199",
       "country":"US","state":"NY","industry":"Software"}'
# -> 201 {"status":"forwarded","salesforce_id":"00Q...","attempts":1,...}
```

## Authentication (OAuth 2.0)

The client talks to Salesforce with **OAuth 2.0 `client_credentials`** by default — no
user password, no security token, no interactive login at runtime. The deprecated
`grant_type=password` flow is **not supported** (there is no `SF_USERNAME` /
`SF_PASSWORD` / `SF_SECURITY_TOKEN`).

| Env var | Meaning |
|---|---|
| `SF_LOGIN_URL` | `https://login.salesforce.com` (or `https://<mydomain>.my.salesforce.com`) |
| `SF_CLIENT_ID` | External Client App / Connected App **Consumer Key** |
| `SF_CLIENT_SECRET` | Consumer Secret |
| `SF_AUTH_MODE` | `client_credentials` (default) or `refresh_token` |
| `SF_REFRESH_TOKEN` | Optional. Used when `SF_AUTH_MODE=refresh_token`, **or** automatically as a fallback if `client_credentials` fails |
| `SF_SCOPE` | Optional OAuth scope string for the token request (usually blank) |
| `SF_INSTANCE_URL` | Optional; only used if a token response omits `instance_url` |

Behaviour:

- `client_credentials` → `POST {SF_LOGIN_URL}/services/oauth2/token` with
  `grant_type=client_credentials`, `client_id`, `client_secret`.
- **Any API call that returns 401** (expired / revoked / rotated secret) drops the cached
  token, mints a fresh one once, and retries the same request. One 401 never reaches the
  delivery retry loop or the dead-letter queue.
- If `SF_REFRESH_TOKEN` is set while in `client_credentials` mode and the client_credentials
  call fails (e.g. `invalid_grant`), the client falls back to `grant_type=refresh_token`.
  Once a grant works, the client remembers it and uses it first on the next 401.
- `SF_AUTH_MODE=refresh_token` uses the refresh_token grant as the only grant.

### Connect a free Salesforce Developer Edition org (exact steps)

1. **Sign up** at https://developer.salesforce.com/signup (fresh email address, any company
   name). Open the activation email, click the link, set a password. You land logged in to
   your new org (a Developer Edition org is free forever and includes API access).
2. **Create an External Client App** (the current Salesforce way; Connected App below is
   the legacy alternative):
   - Setup (gear icon) → Quick Find → **External Client App Manager** → **New External Client App**.
   - **External Client App Name**: `Web-to-Lead Guard`; **API Name** auto-fills; **Contact Email**: your email.
   - **Distribution State**: `Local` (fine for a dev org).
   - **API OAuth Settings**:
     - tick **Enable OAuth**
     - **Callback URL**: `https://localhost:8077/oauth/callback`
     - **OAuth Scopes**: add **Manage user data via APIs (`api`)**.
       If you also want the refresh_token fallback, add **Perform requests at any time
       (`refresh_token`, `offline_access`)**.
   - **Flow Enablement**: tick **Enable Client Credentials Flow**.
   - Click **Create**. The app detail page opens.
3. **Enable client credentials in Policies and set the Run As user** (Salesforce requires
   this in *two* places — if you skip it the token call returns
   `invalid_grant: client credentials flow not enabled`):
   - App detail → **Policies** tab → **Edit** → under **OAuth Flows and External Client App
     Enhancements** tick **Enable Client Credentials Flow** → **Run As** = your username
     (the org admin) → **Save**.
4. **Copy credentials**: app detail → **Settings** tab → expand **OAuth Settings** →
   **Consumer Key and Secret** → reveal and copy both values into `.env`:
   ```
   SF_LOGIN_URL=https://login.salesforce.com
   SF_CLIENT_ID=...consumer key...
   SF_CLIENT_SECRET=...consumer secret...
   SF_AUTH_MODE=client_credentials
   ```
5. **Verify the token works** (should print `access_token` and `instance_url`):
   ```bash
   curl -s -X POST https://login.salesforce.com/services/oauth2/token \
     -d grant_type=client_credentials \
     -d client_id="$SF_CLIENT_ID" -d client_secret="$SF_CLIENT_SECRET"
   ```
6. **Pull the picklists** and check the output (`"version": 1`, countries/states/industries):
   ```bash
   set -a; source .env; set +a
   .venv/bin/python scripts/sync_picklists.py
   ```

Legacy alternative (if External Client App Manager is not in your org): Setup → **App
Manager** → **New Connected App** → tick **Enable OAuth Settings** → Callback URL as
above → scopes **api** (+ **refresh_token, offline_access** for fallback) → tick **Enable
Client Credentials Flow** → Create → **Manage** → **Edit Policies** → **Client Credentials
Flow** → **Run As** = your user → Save → **Consumer Key and Secret** as above.

### Refresh token fallback (optional)

`client_credentials` cannot issue a refresh token. If you want the fallback, get one once
with an authorization-code flow against the same External Client App:

1. Open in a browser (replace the key and redirect, keep them URL-encoded):
   `https://login.salesforce.com/services/oauth2/authorize?response_type=code&client_id=<KEY>&redirect_uri=https%3A%2F%2Flocalhost%3A8077%2Foauth%2Fcallback&scope=api%20refresh_token`
2. Approve; the browser redirects to `https://localhost:8077/oauth/callback?code=<CODE>...`
   (the page will fail to load — copy the `code` value out of the address bar).
3. Exchange it (single-use, valid ~10 minutes):
   ```bash
   curl -s -X POST https://login.salesforce.com/services/oauth2/token \
     -d grant_type=authorization_code -d client_id="$SF_CLIENT_ID" \
     -d client_secret="$SF_CLIENT_SECRET" -d redirect_uri="https://localhost:8077/oauth/callback" \
     -d code="<CODE>"
   ```
   The JSON includes `refresh_token`. Put it in `.env` as `SF_REFRESH_TOKEN=...` (leave
   `SF_AUTH_MODE=client_credentials` to use it only as a fallback, or set
   `SF_AUTH_MODE=refresh_token` to use it as the only grant).

### Deploy the Salesforce metadata (3 validation rules)

Prerequisite: Salesforce CLI v2 (`sf`). Install e.g. `npm install -g @salesforce/cli`
(or the installer from https://developer.salesforce.com/tools/salesforcecli), then:

```bash
sf org login web --alias guard-dev --set-default     # browser opens; log in to the dev org; Allow
cd salesforce
sf project deploy start -o guard-dev
```

Expected output: `Deploy Succeeded` for the `Lead` object with the three ValidationRule
components. Confirm in Setup → Object Manager → **Lead** → **Validation Rules**:

- `Lead_Phone_Must_Be_Dialable` — Phone must have ≥ 7 dialable digits
- `Lead_State_Requires_Country` — State cannot be set without Country
- `Lead_Reject_Placeholder_Company` — blocks n/a / test / single-character Company

(`ls salesforce/force-app/main/default/objects/Lead/validationRules/` lists the metadata;
`sf project retrieve start -m "ValidationRule:Lead" -o guard-dev` retrieves it back if you
want to verify.)

### What counts as junk (held in `/hold-queue`, never sent to Salesforce)

- country / state / industry not in the synced active picklist
- state that does not belong to the chosen country (Country→State validFor bitmap)
- phone with fewer than 7 or more than 15 digits, or a single repeated digit
- email syntax errors, single-character local parts, placeholder locals (`test`, `n/a`, `x`, `asdf`…),
  placeholder domains (`example.com`, `test.com`…)
- placeholder first/last name or company (`n/a`, `test`, `none`, one character)

`industry = "Other"` is a valid submission but always lands in the hold queue (`other_industry`)
for a human to classify.

### Drift detection

`POST /sync` (or `scripts/sync_picklists.py`) pulls `/services/data/v61.0/sobjects/Lead/describe`
and compares the active + inactive values for Country, State and Industry with `data/schema/latest.json`.
If anything was **added, renamed, deactivated, reactivated, removed**, or a State's Country
dependency changed, it:

1. writes `data/schema/versions/picklist_schema_vNNNN.json` and updates `latest.json`
2. records a row in `drift_events`
3. POSTs a `picklist_drift` payload (version, summary, changes[]) to `DRIFT_WEBHOOK_URL`

No changes → no new version, no webhook. The form reads `/schema`, so a drift + page reload
is all it takes for the dropdowns to match Salesforce again.

Schedule it (e.g. hourly):

```
0 * * * * cd ~/builds/salesforce-web-to-lead-guard && .venv/bin/python scripts/sync_picklists.py >> logs/sync.log 2>&1
```

### Tests

```bash
.venv/bin/pytest -q
```

The suite starts a real local mock Salesforce (uvicorn) on a free port — OAuth token
endpoint (records each `grant_type`, supports a fail plan and token expiry), Describe,
REST Lead create, Web-to-Lead servlet, webhook sink, and a fail-plan queue to simulate
429/500 responses. Auth coverage: client_credentials is the default grant, 401 triggers a
fresh token and one retry, refresh_token mode passes the refresh token, refresh_token
fallback when client_credentials fails, and 401 after a fallback reuses the working grant.
No network, no credentials, $0.

### Production notes

- OAuth: create the External Client App in the target org and set `SF_LOGIN_URL` to your
  My Domain (`https://<mydomain>.my.salesforce.com`) where possible. Keep `.env` out of git.
- Run behind HTTPS (Caddy/nginx) and restrict `/sync` + `/hold-queue` + `/reports` with an
  auth proxy; `/form`, `/schema` and `/intake` are the public surface.
- SQLite file: `data/guard.sqlite3` (hold queue, dead letters, idempotency, drift log).
- Dead letters: `delivery.forward_lead()` retries 429/5xx up to `MAX_DELIVERY_ATTEMPTS`,
  then writes `dead_letters` + POSTs `lead_dead_letter` to `DEAD_LETTER_WEBHOOK_URL`.
  A dead-lettered `Idempotency-Key` is intentionally not stored, so the client can retry.
