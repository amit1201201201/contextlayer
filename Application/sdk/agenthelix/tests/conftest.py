"""Three real-world repo layouts (A, B, C from the design discussion), generated per test."""
import json
from pathlib import Path

import pytest

VITE_PKG = json.dumps({"name": "web", "private": True,
                       "scripts": {"dev": "vite", "build": "vite build"},
                       "dependencies": {"react": "^18.3.0"}, "devDependencies": {"vite": "^5.4.0"}})
FASTAPI_MAIN = "from fastapi import FastAPI\n\napp = FastAPI()\n\n@app.get('/health')\ndef health():\n    return {'ok': True}\n"


def pyproject(name, deps, requires=">=3.11,<3.13"):
    req = f'requires-python = "{requires}"\n' if requires else ""
    return f'[project]\nname = "{name}"\nversion = "0.1.0"\n{req}dependencies = {json.dumps(deps)}\n'


LAYOUTS = {
    # (A) enterprise monorepo: apps/, services/, shared packages/, uv workspace lock at the root
    "a": {
        "pyproject.toml": '[tool.uv.workspace]\nmembers = ["apps/*", "services/*", "packages/*"]\n',
        "uv.lock": "version = 1\n",
        "apps/web/package.json": VITE_PKG, "apps/web/package-lock.json": "{}", "apps/web/.nvmrc": "22\n",
        "apps/web/index.html": "<div id=root></div>", "apps/web/src/main.jsx": "console.log('web')\n",
        "apps/api/pyproject.toml": pyproject("api", ["fastapi", "uvicorn", "shared-schemas"]),
        "apps/api/app/main.py": FASTAPI_MAIN,
        "apps/worker/pyproject.toml": pyproject("worker", ["azure-servicebus"]),
        "apps/worker/worker.py": "print('working')\n",
        "services/agent-runtime/pyproject.toml": pyproject("agent-runtime", ["fastapi", "uvicorn", "langgraph"]),
        "services/agent-runtime/app/main.py": FASTAPI_MAIN,
        "services/knowledge-service/Dockerfile": "FROM python:3.12-slim\nUSER 10001\n",
        "services/knowledge-service/pyproject.toml": pyproject("knowledge", ["fastapi"]),
        "packages/shared-schemas/pyproject.toml": pyproject("shared-schemas", ["pydantic"]),
        "packages/shared-schemas/shared_schemas/__init__.py": "",
        "database/pyproject.toml": pyproject("db", ["alembic", "sqlalchemy"]),
        "database/migrations/alembic.ini": "[alembic]\n",
        "infra/terraform/main.tf": "", "docs/README.md": "# docs\n", "evals/test_quality.py": "",
        "helix.yaml": (
            "name: enterprise-ai\n"
            "services:\n"
            "  web: { path: apps/web, route: / }\n"
            "  api: { path: apps/api, route: /api, context: . }\n"
            "  agent-runtime: { path: services/agent-runtime, context: . }\n"
            "  knowledge: { path: services/knowledge-service }\n"
            "jobs:\n"
            "  worker: { path: apps/worker, context: ., command: 'python worker.py', scale-on: 'queue:jobs' }\n"
            "release:\n"
            "  migrate: { path: database, context: ., command: 'alembic -c migrations/alembic.ini upgrade head' }\n"
        ),
    },
    # (B) workflow agent with the usual mistakes: no frontend lockfile, unpinned versions,
    # an API key written into helix.yaml, and a .env file in the backend
    "b": {
        "frontend/package.json": VITE_PKG, "frontend/index.html": "<div id=root></div>",
        "frontend/src/canvas/Canvas.jsx": "", "frontend/src/workflow-editor/Editor.jsx": "",
        "backend/pyproject.toml": pyproject("backend", ["fastapi", "uvicorn"], requires=None),
        "backend/uv.lock": "version = 1\n",
        "backend/src/app/main.py": FASTAPI_MAIN,
        "backend/src/app/execution_engine/run.py": "", "backend/.env": "OPENAI_API_KEY=sk-local\n",
        "shared/workflow-schema/schema.json": "{}", "database/schema.sql": "",
        "helix.yaml": (
            "name: workflow-agent\n"
            "services:\n"
            "  frontend: { path: frontend, route: / }\n"
            "  backend:\n"
            "    path: backend\n"
            "    route: /api\n"
            "    env: { OPENAI_API_KEY: sk-live-123, DATABASE_URL: '${secret:db-url}' }\n"
            "secrets: [db-url]\n"
        ),
    },
    # (C) full-stack monorepo with its own Dockerfile and a docker-compose.yml
    "c": {
        "frontend/package.json": VITE_PKG, "frontend/package-lock.json": "{}", "frontend/.nvmrc": "22\n",
        "frontend/index.html": "<div id=root></div>", "frontend/src/App.jsx": "",
        "backend/Dockerfile": "FROM python:3.12-slim\nWORKDIR /app\nCOPY . .\nUSER 10001\nCMD [\"uvicorn\",\"app.main:app\"]\n",
        "backend/pyproject.toml": pyproject("backend", ["fastapi", "uvicorn", "alembic"]),
        "backend/uv.lock": "version = 1\n", "backend/src/app/main.py": FASTAPI_MAIN,
        "backend/alembic.ini": "[alembic]\n",
        "database/migrations/001_init.sql": "", "database/init.sql": "",
        "infrastructure/kubernetes/deploy.yaml": "", "infrastructure/terraform/main.tf": "",
        ".github/workflows/ci.yml": "", "docs/index.md": "",
        "docker-compose.yml": (
            "services:\n"
            "  frontend:\n    build: ./frontend\n    ports: ['5173:5173']\n"
            "  backend:\n    build: { context: ./backend, dockerfile: Dockerfile }\n    ports: ['8000:8000']\n"
            "    environment:\n      DATABASE_URL: postgresql://app:hunter2@db:5432/app\n"
            "      OPENAI_API_KEY: ${OPENAI_API_KEY}\n      LOG_LEVEL: info\n"
            "    depends_on: [db, cache]\n"
            "  db:\n    image: postgres:16\n  cache:\n    image: redis:7\n"
        ),
        "helix.yaml": (
            "name: agentic-app\n"
            "services:\n"
            "  frontend: { path: frontend, route: / }\n"
            "  backend: { path: backend, route: /api, port: 8000 }\n"
            "release:\n"
            "  migrate: { path: backend, command: 'alembic upgrade head' }\n"
            "secrets: [database-url]\n"
        ),
    },
}


def write_layout(root: Path, name: str, with_manifest: bool = True) -> Path:
    for rel, content in LAYOUTS[name].items():
        if rel == "helix.yaml" and not with_manifest:
            continue
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
    return root


@pytest.fixture
def layout(tmp_path):
    return lambda name, with_manifest=True: write_layout(tmp_path / name, name, with_manifest)
