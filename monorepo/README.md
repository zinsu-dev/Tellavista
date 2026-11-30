# monorepo — React + FastAPI starter

```
monorepo/
  backend/    FastAPI — sole writer of its DB (port 8000)
  frontend/   React + TS + Vite app (port 5173, proxies /api → :8000)
```

## Quick start

```bash
# Backend :8000
cd monorepo/backend
cp .env.example .env
pip install -e .
uvicorn app.main:app --reload --port 8000
# docs → http://localhost:8000/docs

# Frontend :5173 (second terminal)
cd monorepo/frontend
npm install
npm run dev               # http://localhost:5173
```

Health: `GET http://localhost:8000/v1/health` → `{status:"ok", app_env, api_version}`.
Web calls same-origin `/api/v1/health` (Vite proxy strips `/api`).

Conventions: `APP_ENV ∈ {local,dev,prod}` env-only fail-fast · error envelope `{error:{code,message,request_id}}` · API version in path `/v1` · CORS from settings.
