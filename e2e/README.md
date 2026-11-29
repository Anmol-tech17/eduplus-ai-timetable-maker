# Browser end-to-end tests (Playwright)

These tests drive the real UI (`index.html`, `admin.html`, `teacher.html`,
`student.html`) against a **running backend** with the **seeded demo accounts**.

They cover: login for all roles, teacher requests + coordinator review, the
notification flow, teacher/student queries + coordinator answers, and a check
that hostile text (`<img onerror=...>`) is shown as text and never executed.

> ⚠️ **These tests WRITE data** (requests, queries). Run them only against a
> development or test database, never production. They refuse to run unless
> `E2E_ALLOW_WRITES=1` is set.

## Run

1. Start PostgreSQL, run migrations and seed (see `HANDOVER.md`).
2. Start the API with the frontend origin allowed, e.g.:
   `ALLOWED_ORIGINS=http://127.0.0.1:8080 uvicorn backend.app.main:app --port 8000`
3. Serve the frontend from the repo root: `python -m http.server 8080 --bind 127.0.0.1`
4. Install and run:

```bash
pip install -r e2e/requirements.txt
python -m playwright install chromium
E2E_ALLOW_WRITES=1 python -m pytest e2e -v
```

Optional environment variables: `E2E_BASE_URL` (default `http://127.0.0.1:8080`),
`E2E_API_URL` (default `http://127.0.0.1:8000/api/v1`).
