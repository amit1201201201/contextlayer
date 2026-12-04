"""Section 1.2: `helix validate` gives the right verdict on three real-world layouts."""
from agenthelix.files import upload_files
from agenthelix.validate import check


def levels(findings, level):
    return [(f.where, f.message) for f in findings if f.level == level]


def test_layout_a_enterprise_monorepo_is_ready(layout):
    manifest, findings = check(layout("a"))
    assert manifest is not None
    assert levels(findings, "error") == []
    assert levels(findings, "warning") == []


def test_layout_b_mistakes_are_warnings_in_uat(layout):
    _, findings = check(layout("b"), env="uat")
    warned = "\n".join(f"{w} {m}" for w, m in levels(findings, "warning"))
    assert levels(findings, "error") == []
    assert "services.frontend no lockfile" in warned
    assert "services.frontend Node version not pinned" in warned
    assert "services.backend Python version not pinned" in warned
    assert "services.backend.env.OPENAI_API_KEY looks like a secret" in warned
    assert any(".env files are never uploaded" in m for _, m in levels(findings, "info"))


def test_layout_b_mistakes_block_prod(layout):
    _, findings = check(layout("b"), env="prod")
    assert len(levels(findings, "error")) == 4


def test_layout_c_fullstack_with_dockerfile_is_ready(layout):
    _, findings = check(layout("c"))
    assert levels(findings, "error") == [] and levels(findings, "warning") == []
    assert ("secrets", "'database-url' is declared but no env value uses it") in levels(findings, "info")


def test_unbuildable_and_missing_parts_are_errors(layout, tmp_path):
    root = layout("c")
    (root / "notes").mkdir()
    (root / "helix.yaml").write_text(
        "name: broken\nservices:\n"
        "  ghost: { path: does-not-exist }\n"
        "  notes: { path: notes }\n"
        "  outside: { path: ../elsewhere }\n", encoding="utf-8")
    _, findings = check(root)
    errors = dict(levels(findings, "error"))
    assert "is not a folder inside the repo" in errors["services.ghost"]
    assert "can't tell how to build" in errors["services.notes"]
    assert "is not a folder inside the repo" in errors["services.outside"]


def test_python_service_without_entry_point_needs_start(layout):
    root = layout("a")
    (root / "helix.yaml").write_text("name: lib-only\nservices:\n  shared: { path: packages/shared-schemas }\n",
                                     encoding="utf-8")
    _, findings = check(root)
    assert ("services.shared", "no start command found") in levels(findings, "error")


def test_secrets_and_dependencies_never_uploaded(layout):
    root = layout("b")
    (root / "frontend/node_modules/react").mkdir(parents=True)
    (root / "frontend/node_modules/react/index.js").write_text("x")
    (root / ".env.example").write_text("KEY=")
    files = {rel for rel, _ in upload_files(root)}
    assert "backend/.env" not in files
    assert not any("node_modules" in f for f in files)
    assert ".env.example" in files and "backend/src/app/main.py" in files


def test_missing_manifest_points_to_init(tmp_path):
    _, findings = check(tmp_path)
    assert findings[0].level == "error" and "helix init" in findings[0].message


# ----------------------------------------------------------------------------- plan 4.3 policies
def _repo(tmp_path, dockerfile: str | None = None, services: int = 1, extra: dict | None = None):
    names = [f"s{i}" for i in range(services)]
    body = "name: policy-test\nservices:\n" + "".join(
        f"  {n}:\n    path: {n}\n    port: 8000\n" + ("    route: /\n" if i == 0 else "") for i, n in enumerate(names))
    (tmp_path / "helix.yaml").write_text(body)
    for n in names:
        (tmp_path / n).mkdir()
        if dockerfile is not None:
            (tmp_path / n / "Dockerfile").write_text(dockerfile)
        else:
            (tmp_path / n / "index.html").write_text("<h1>hi</h1>")
    for rel, text in (extra or {}).items():
        (tmp_path / rel).write_text(text)
    return tmp_path


def _errors(root, env="uat"):
    from agenthelix.validate import check

    return [f.message for f in check(root, env=env)[1] if f.level == "error"]


def test_a_dockerfile_must_start_from_an_approved_base(tmp_path):
    root = _repo(tmp_path, "FROM ubuntu:24.04\nUSER 10001\nCMD [\"x\"]\n")
    assert any("'ubuntu:24.04' is not an approved base" in e for e in _errors(root))


def test_approved_bases_and_earlier_stages_pass(tmp_path):
    root = _repo(tmp_path, "FROM python:3.13-slim AS build\nRUN true\nFROM docker.io/library/python:3.13-slim\n"
                           "COPY --from=build /x /x\nUSER 10001\n")
    assert _errors(root) == []


def test_a_dockerfile_must_not_run_as_root(tmp_path):
    for text in ("FROM python:3.13-slim\nCMD [\"x\"]\n", "FROM python:3.13-slim\nUSER app\nUSER root\n",
                 "FROM python:3.13-slim AS b\nUSER 1000\nFROM node:22-slim\n"):   # USER in an earlier stage only
        (tmp_path / str(abs(hash(text)))).mkdir()
        assert "the image runs as root" in _errors(_repo(tmp_path / str(abs(hash(text))), text))


def test_an_app_has_at_most_six_services(tmp_path):
    assert any("7 services; an app has at most 6" in e for e in _errors(_repo(tmp_path, services=7)))


def test_a_secret_in_code_warns_in_uat_and_blocks_prod(tmp_path):
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    root = _repo(tmp_path, extra={"s0/settings.py": f"x = 1\nAWS = '{key}'\n"})
    from agenthelix.validate import check

    uat = [f for f in check(root, env="uat")[1] if "AWS access key" in f.message]
    assert uat and uat[0].level == "warning" and uat[0].where == "s0/settings.py:2"
    assert any("AWS access key written in the code" in e for e in _errors(root, env="prod"))


def test_an_upload_over_the_limit_is_refused(tmp_path, monkeypatch):
    from agenthelix import validate

    root = _repo(tmp_path, extra={"s0/data.bin": "x" * 2048})
    monkeypatch.setattr(validate, "UPLOAD_LIMIT_MB", 0.001)   # about 1 KB
    assert any("limit 0.001 MB" in e for e in _errors(root))
