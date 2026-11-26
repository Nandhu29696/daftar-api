# Daftar API

Backend for **Daftar**, a personal AI agent for UAE life admin: it reads residence documents
(Arabic and English), works out what to renew and in which order, and acts only after the user
approves. The Flutter app lives in the separate `daftar` repository.

| Folder | What |
|---|---|
| `app/` | FastAPI service: sign-in (Supabase JWT), consent checks, documents, plans, approvals |
| `app/agents/` | Reader (vision model + checks in code), Planner core (rule-ordered plan), prompts |
| `app/gateway.py` | One way to call any OpenAI-compatible model (Groq now), retry + fallback provider |
| `supabase/` | Database: migrations (tables, row-level security, grants, storage), renewal rules, RLS tests |
| `eval/` | 40 golden cases with fictional SAMPLE documents, and the scorer |
| `deploy/` | Docker + Caddy (HTTPS) deploy to a VPS |
| `tests/` | Unit tests, plus database tests (opt-in) |

Requests run under Postgres row-level security as the signed-in user, so one user can never
read another's data even if the API has a bug. Nothing is sent to a model without the user's
server-processing consent, and no action happens without their approval.

## Run (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e . --group dev
copy .env.example .env          # then fill it in: see below
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

`http://127.0.0.1:8000/health` should answer `{"status":"ok"}`; API docs at `/docs`.

### Settings

`.env` (this PC) and `.env.uat` (the VPS) hold keys and the database URL; both are ignored by
git. `DAFTAR_ENV=uat` makes the API read `.env.uat`. Firebase credentials go in `secrets/`
(also ignored). Never put a real value in `.env.example`: a pre-commit check refuses it.

| Setting | Where from |
|---|---|
| `DATABASE_URL` | Supabase dashboard → Connect → Session pooler (password URL-encoded) |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_JWT_SECRET` | leave empty: the project signs with ES256 keys, fetched automatically |
| `GROQ_API_KEY`, `GROQ_MODEL`, `READER_MODEL` | console.groq.com; reader must accept images |

## Checks

```powershell
ruff check . ; ruff format --check .
pytest -q                                   # unit tests
$env:TEST_DATABASE_URL = "<a test or UAT database URL>"; pytest -q   # + database tests
```

Database tests create and delete test accounts, so they run only when `TEST_DATABASE_URL` is set.

## Database changes

Add a file to `supabase/migrations/`, then apply it (Git Bash):

```sh
npx supabase db push --db-url "<DATABASE_URL>"
```

## Reader accuracy

```powershell
python eval/run_eval.py --agent reader --cases eval/cases --baseline eval/baseline.json --pause 30
```

## Deploy

See [deploy/README.md](deploy/README.md): `bash deploy/deploy.sh <user>@<server-ip> <api-domain> uat`.
