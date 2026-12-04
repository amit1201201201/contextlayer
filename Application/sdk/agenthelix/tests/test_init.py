"""Section 1.3: `helix init` describes real repos, and what it writes passes `helix validate`."""
import pytest

from agenthelix.init import init_repo, init_template
from agenthelix.spec import load
from agenthelix.validate import check


def errors(root):
    return [(f.where, f.message) for f in check(root)[1] if f.level == "error"]


def test_layout_a_monorepo(layout):
    root = layout("a", with_manifest=False)
    plan, written = init_repo(root)
    m = load(root)
    assert set(m.services) == {"web", "api", "agent-runtime", "knowledge-service"}
    assert m.services["web"].route == "/" and m.services["api"].route == "/api"
    assert m.services["api"].context == "."                      # imports packages/shared-schemas
    assert m.services["knowledge-service"].context is None       # has its own Dockerfile
    assert m.jobs["worker"].command == "python worker.py"
    assert m.release["migrate"].command == "alembic -c migrations/alembic.ini upgrade head"
    assert any("packages/shared-schemas" in n for n in plan.notes)
    assert {"helix.yaml", "AGENTS.md", ".helixignore"} <= set(written)
    assert errors(root) == []


def test_layout_b_src_layout(layout):
    root = layout("b", with_manifest=False)
    plan, _ = init_repo(root)
    m = load(root)
    assert m.services["frontend"].route == "/" and m.services["backend"].route == "/api"
    backend = next(p for p in plan.parts if p.name == "backend")
    assert backend.stack.start.endswith("--app-dir src")
    assert errors(root) == []


def test_layout_c_from_compose_never_copies_secret_values(layout):
    root = layout("c", with_manifest=False)
    plan, _ = init_repo(root)
    text = (root / "helix.yaml").read_text(encoding="utf-8")
    m = load(root)
    assert plan.source == "docker-compose.yml"
    assert set(m.services) == {"frontend", "backend"}             # postgres and redis are not deployed
    assert m.services["backend"].port == 8000 and m.services["frontend"].port is None
    assert m.services["backend"].env == {"DATABASE_URL": "${secret:database-url}",
                                         "OPENAI_API_KEY": "${secret:openai-api-key}", "LOG_LEVEL": "info"}
    assert set(m.secrets) == {"database-url", "openai-api-key"}
    assert "hunter2" not in text                                  # the compose password never lands in helix.yaml
    assert m.release["migrate"].path == "backend"
    assert any("Azure Database for PostgreSQL" in n for n in plan.notes)
    assert any("Azure Managed Redis" in n for n in plan.notes)
    assert errors(root) == []


def test_init_never_overwrites(layout):
    root = layout("c")
    (root / "AGENTS.md").write_text("mine", encoding="utf-8")
    with pytest.raises(FileExistsError):
        init_repo(root)
    init_repo(root, force=True)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("template", ["python-api", "web-api"])
def test_templates_are_ready(tmp_path, template):
    root = tmp_path / f"demo-{template}"
    init_template(root, template)
    assert errors(root) == []
    assert (root / "AGENTS.md").is_file() and (root / ".helixignore").is_file()
    assert "__APP__" not in (root / "helix.yaml").read_text(encoding="utf-8")
