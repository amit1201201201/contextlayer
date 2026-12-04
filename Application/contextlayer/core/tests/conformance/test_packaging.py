"""The service must be installable and deployable by someone who was not here.

Two defects, both of which only appear on a machine that is not this one:

* **`requirements.txt` was a second, hand-maintained dependency list**, and it
  had drifted from `pyproject.toml`. `openai`, `PyJWT` and `cryptography` are
  declared REQUIRED there and were absent here — so a deployment installed from
  requirements started cleanly, served unauthenticated routes, and answered
  `ModuleNotFoundError: No module named 'jwt'` on the first signed-in request.
  That reads like a broken session, not a missing package.

* **There was no container definition at all.** The service was deployable only
  by someone who already knew it needs a separate migration step, that the
  worker is a second PROCESS rather than a thread, and that the document stack
  is an optional extra whose absence turns every PDF into a catalogued-but-unread
  file.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    p = ROOT / name
    if not p.is_file():
        pytest.fail(f"{name} is missing — see this module's docstring.")
    return p.read_text(encoding="utf-8")


class TestOneDependencyList:
    def test_requirements_does_not_restate_the_dependencies(self):
        """A second copy of a list is a second thing to forget to update, and
        this one had already been forgotten three packages ago."""
        body = [
            ln.strip() for ln in _read("requirements.txt").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        assert body == ["-e ."], (
            f"requirements.txt should install the project, not list its "
            f"dependencies again; found {body}"
        )

    def test_the_previously_missing_required_packages_are_reachable(self):
        """The three that had drifted. Each is imported inside a function, which
        is exactly why their absence never showed at start-up."""
        deps = _read("pyproject.toml").split("[project.optional-dependencies]")[0]
        for pkg in ("openai", "PyJWT", "cryptography"):
            assert pkg in deps, f"{pkg} must stay a REQUIRED dependency"

    def test_every_extra_the_container_installs_exists(self):
        """A typo here is a build that succeeds and a document stack that is
        silently absent."""
        toml = _read("pyproject.toml")
        block = toml.split("[project.optional-dependencies]")[1].split("\n[")[0]
        declared = set(re.findall(r"^(\w[\w-]*) = \[", block, re.M))

        dockerfile = _read("Dockerfile")
        m = re.search(r'ARG EXTRAS="([^"]*)"', dockerfile)
        assert m, "the Dockerfile must declare which extras it installs"
        wanted = {e for e in m.group(1).split(",") if e}
        assert wanted <= declared, f"undeclared extras: {sorted(wanted - declared)}"

    def test_the_document_stack_is_installed_by_default(self):
        """A deployment without it catalogues every PDF and reads none of them —
        a degradation that looks like an empty corpus rather than a missing
        dependency."""
        m = re.search(r'ARG EXTRAS="([^"]*)"', _read("Dockerfile"))
        assert "connectors" in m.group(1)


class TestTheContainerDefinition:
    def test_a_dockerfile_exists(self):
        assert (ROOT / "Dockerfile").is_file()

    def test_the_entrypoint_exists_and_is_posix_sh(self):
        text = _read("docker-entrypoint.sh")
        assert text.startswith("#!/bin/sh")
        # No bashisms that `sh` would reject on a slim image.
        assert "[[" not in text, "`[[` is a bashism; this runs under /bin/sh"

    def test_migration_is_its_own_role(self):
        """Running `alembic upgrade` from every replica means replicas racing
        the same DDL on a rollout."""
        text = _read("docker-entrypoint.sh")
        assert "migrate)" in text
        assert "alembic upgrade head" in text

    def test_the_api_does_not_migrate(self):
        text = _read("docker-entrypoint.sh")
        api = text[text.index("api)"):text.index("worker)")]
        assert "upgrade head" not in api

    def test_the_worker_is_a_separate_role(self):
        """Running the job runtime inside the API would tie a build's lifetime
        to a request worker's, so a rolling restart would abandon leases
        mid-build."""
        text = _read("docker-entrypoint.sh")
        assert "worker)" in text
        assert "app.jobs.worker" in text

    def test_it_waits_for_the_database(self):
        """The database is a separate container and starts on its own schedule;
        without this the first deploy is a restart loop that looks like a broken
        image."""
        assert "wait_for_db" in _read("docker-entrypoint.sh")

    def test_it_refuses_to_start_against_a_stale_schema(self):
        """A worker on an old schema does not fail loudly — it claims jobs and
        writes rows into columns that moved."""
        assert "assert_schema_at_head" in _read("docker-entrypoint.sh")

    def test_the_container_does_not_run_as_root(self):
        """The `fs` object store writes under the working tree; artefacts
        written as root are unreadable by a later non-root run."""
        # DIRECTIVES ONLY. The header comment says "ONE IMAGE, TWO ENTRYPOINTS",
        # and matching the raw text found that sentence instead of the
        # instruction — the same comment-matching trap this suite has hit
        # before.
        directives = [
            ln.strip() for ln in _read("Dockerfile").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        assert any(d.startswith("USER helix") for d in directives)
        user_at = next(i for i, d in enumerate(directives) if d.startswith("USER "))
        entry_at = next(i for i, d in enumerate(directives) if d.startswith("ENTRYPOINT"))
        assert user_at < entry_at, "the image must drop privileges before it runs"


class TestTheSchemaCheckReadsTheRightTable:
    def test_it_uses_helix_own_version_table(self):
        """THREE alembic version tables coexist in this database. Reading the
        default `alembic_version` compares Helix's expected head against another
        component's revision, and every correctly-migrated deployment refuses to
        start, naming a revision Helix has never heard of.

        This is not hypothetical: the first version of that check did exactly
        this and reported `ck1renameck01`.
        """
        text = _read("docker-entrypoint.sh")
        assert "HELIX_VERSION_TABLE" in text
        assert 'FROM alembic_version"' not in text

    def test_the_table_name_is_read_from_env_py_rather_than_restated(self):
        """Restating it is how it would drift from what the migrations write."""
        text = _read("docker-entrypoint.sh")
        assert "alembic/env.py" in text

    def test_env_py_still_defines_it_as_a_plain_literal(self):
        """The entrypoint parses this with `ast` — env.py cannot be imported
        outside an Alembic run. A computed value would silently stop being
        found, and the check would exit 78 on every start."""
        src = (ROOT / "alembic" / "env.py").read_text(encoding="utf-8")
        found = None
        for node in ast.parse(src).body:
            if isinstance(node, ast.Assign) and any(
                getattr(t, "id", None) == "HELIX_VERSION_TABLE" for t in node.targets
            ):
                assert isinstance(node.value, ast.Constant), (
                    "HELIX_VERSION_TABLE must stay a literal for the container "
                    "start-up check to read it"
                )
                found = node.value.value
        assert found == "alembic_version_helix"


class TestTheComposeStackIsComplete:
    def test_it_defines_the_three_processes(self):
        text = _read("docker-compose.yml")
        for svc in ("db:", "migrate:", "api:", "worker:"):
            assert svc in text

    def test_the_worker_is_present_because_nothing_else_drains_jobs(self):
        """Without it a build submitted through the API stays `queued` forever
        and the UI shows a spinner with no error."""
        text = _read("docker-compose.yml")
        assert 'command: ["worker"]' in text

    def test_services_wait_for_the_migration_to_complete(self):
        text = _read("docker-compose.yml")
        assert "service_completed_successfully" in text

    def test_released_bundles_survive_a_redeploy(self):
        """The `fs` object store in a container layer loses every release on
        the next deploy."""
        text = _read("docker-compose.yml")
        assert "objects:" in text
        assert "/app/var/objects" in text

    def test_the_database_image_carries_pgvector(self):
        """Embeddings are a `vector` column; a stock postgres image fails the
        first migration that creates one."""
        assert "pgvector" in _read("docker-compose.yml")
