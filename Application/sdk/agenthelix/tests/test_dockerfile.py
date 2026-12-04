"""Section 1.4: generated Dockerfiles follow the platform rules for every supported stack."""
import pytest

from agenthelix.dockerfile import NoTemplate, render
from agenthelix.init import init_template
from agenthelix.spec import load, parse


def dockerfile(root, name):
    return render(root, load(root), name)


def assert_hardened(text, port=None):
    assert "USER root" not in text.split("FROM")[-1].replace("USER root\nRUN echo", "")  # final user is never root
    assert any(line.startswith("USER ") and line.split()[1] not in ("root", "0") for line in text.splitlines())
    if port:
        assert f"EXPOSE {port}" in text


def test_python_uv_workspace_member(layout):
    root = layout("a")
    text = dockerfile(root, "api")
    assert "FROM python:3.12-slim" in text                 # requires-python >=3.11,<3.13 -> 3.12
    assert "uv sync --no-dev --frozen" in text            # installs exactly the lockfile
    # the platform's build hands in its private SDK index; the install runs after both are declared
    assert text.index("ARG PIP_INDEX_URL") < text.index("uv sync") and "ARG UV_INDEX_URL" in text
    assert "UV_CONCURRENT_DOWNLOADS=4" in text            # 50 parallel downloads stall in Azure builds
    assert "WORKDIR /app/apps/api" in text                 # context '.', code in apps/api
    assert 'CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]' in text
    assert_hardened(text, 8000)


def test_python_job_uses_command_and_no_port(layout):
    text = dockerfile(layout("a"), "worker")
    assert "exec python worker.py" in text and "EXPOSE" not in text
    assert_hardened(text)


def test_static_vite_site_is_built_then_served_by_nginx(layout):
    text = dockerfile(layout("a"), "web")
    assert "FROM node:22-slim AS build" in text            # .nvmrc says 22
    assert "RUN npm ci && npm run build" in text
    assert "COPY --from=build /app/dist/ /usr/share/nginx/html/" in text
    assert "nginx-unprivileged" in text and "try_files \\$uri \\$uri/ /index.html" in text
    assert text.rstrip().endswith("EXPOSE 8080") and "USER 101" in text


def test_node_server_and_nextjs(tmp_path):
    (tmp_path / "srv").mkdir()
    (tmp_path / "srv/package.json").write_text('{"scripts": {"start": "node index.js"}, "engines": {"node": ">=20"}}')
    (tmp_path / "srv/package-lock.json").write_text("{}")
    (tmp_path / "web").mkdir()
    (tmp_path / "web/package.json").write_text('{"dependencies": {"next": "15"}, "scripts": {"build": "next build", "start": "next start", "dev": "next dev"}}')
    (tmp_path / "web/pnpm-lock.yaml").write_text("")
    (tmp_path / "helix.yaml").write_text("name: nodeapp\nservices:\n  srv: { path: srv }\n  web: { path: web, route: / }\n")
    srv = dockerfile(tmp_path, "srv")
    assert "FROM node:24-slim" in srv and "npm ci --omit=dev" in srv and "USER node" in srv
    assert "exec npm start" in srv and "EXPOSE 3000" in srv
    web = dockerfile(tmp_path, "web")
    assert "AS build" in web and "pnpm install --frozen-lockfile && pnpm run build" in web
    assert "exec pnpm run start" in web and "USER node" in web


def test_system_packages_and_pinned_versions(tmp_path):
    (tmp_path / "voice").mkdir()
    (tmp_path / "voice/requirements.txt").write_text("pipecat-ai==0.0.80\n")
    (tmp_path / "helix.yaml").write_text(
        "name: voicebot\nservices:\n  voice: { path: voice, python: '3.11', start: 'python bot.py', "
        "system-packages: [ffmpeg, libsndfile1] }\n")
    text = dockerfile(tmp_path, "voice")
    assert "FROM python:3.11-slim" in text
    assert "apt-get install -y --no-install-recommends ffmpeg libsndfile1" in text
    assert "pip install --no-cache-dir -r requirements.txt" in text
    assert_hardened(text, 8000)


def test_plain_static_template_site(tmp_path):
    root = tmp_path / "demo"
    init_template(root, "web-api")
    text = dockerfile(root, "web")
    assert "COPY ./ /usr/share/nginx/html/" in text and "AS build" not in text  # context is web/ itself
    # RUN's shell must not expand nginx's $uri (it did, and every page redirected to "/")
    assert "try_files \\$uri \\$uri/ /index.html" in text and " $uri" not in text


def test_folder_without_template_needs_a_dockerfile(tmp_path):
    (tmp_path / "go").mkdir()
    (tmp_path / "go/main.go").write_text("package main")
    (tmp_path / "helix.yaml").write_text("name: goapp\nservices:\n  go: { path: go }\n")
    with pytest.raises(NoTemplate):
        dockerfile(tmp_path, "go")
