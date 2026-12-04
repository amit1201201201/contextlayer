"""A decision keeps its comment AND its proof, on the spine, for every surface.

`helix_approval_request` answers "what was approved, by whom, and why". It had
nowhere to put the PROOF: `justification` held the sentence, and the
screenshot, the signed mail and the PDF had no column at all.

Gate 5 worked around that with `platform_model_registry.review_attachments` —
a MODEL column, storing evidence where nothing else could read it. Checked
against the live database when this was written: every model approval carried a
comment and `review_attachments` was NULL on all of them, because no file had
ever been uploaded. Wired, never exercised.

The release gate had no table to borrow, so its evidence would simply have been
dropped: the endpoint would accept the file and keep nothing.

So the column is on the spine (migration 0066), both gates write it, and both
decisions — approve AND reject — carry it. A rejection's proof is the failing
report; keeping it only for decisions that went well is not an audit trail.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[1] / "app" / "api"

_URL = os.environ.get("HELIX_DATABASE_URL") or os.environ.get("HELIX_MIGRATION_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not _URL, reason="HELIX_DATABASE_URL is not set; this needs PostgreSQL."
)


def _fn(fname: str, name: str) -> str:
    src = (API / fname).read_text(encoding="utf-8")
    start = src.index(f"def {name}(")
    end = src.find("\n@router.", start)
    return src[start : end if end > 0 else len(src)]


def test_one_implementation_of_evidence_not_two():
    """It lived in `model_routes` and served one gate. A second copy of "where
    do attachments go, which types, how big" is how two gates come to disagree
    about what counts as evidence."""
    from app.api.approval_record import EVIDENCE_EXTENSIONS, store_evidence  # noqa: F401

    model_src = (API / "model_routes.py").read_text(encoding="utf-8")
    assert "def store_evidence(" not in model_src, (
        "model_routes has its own copy of store_evidence again"
    )
    assert "def _store_evidence(" not in model_src


@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_both_release_decisions_accept_and_store_evidence(verb):
    body = _fn("release_routes.py", f"{verb}_release_request")
    assert "attachments: list[UploadFile]" in body, f"{verb} takes no attachments"
    assert "store_evidence(" in body, f"{verb} does not store what it was given"

    # Approve writes through `_land_at_uat` (shared with the self-approval
    # carve-out, so the two cannot record different things); reject writes
    # inline. Follow the call rather than assuming the SQL is in the handler.
    src = (API / "release_routes.py").read_text(encoding="utf-8")
    writer = src[src.index("def _land_at_uat("):] if verb == "approve" else body
    if verb == "approve":
        writer = writer[: writer.index(chr(10) + "@router.")]
        # STORED ONCE, USED BY BOTH GATES. This pinned the literal
        # `evidence=store_evidence(` inline in the call. Approve now decides two
        # gates — a `test` candidate into UAT, and a `uat` version's Prod
        # request — so the evidence is stored once into a local and passed to
        # whichever branch runs. Pinning the spelling would have forced the
        # second branch to store it a second time, which is how one upload
        # becomes two files on disk.
        assert "store_evidence(" in body, "approve stores nothing"
        assert "evidence=evidence" in body or "evidence=store_evidence(" in body, (
            "approve does not pass the stored evidence on to the writer"
        )
    assert "attachments = CAST(:evidence AS jsonb)" in writer, (
        f"{verb} accepts evidence and never writes it — the endpoint would take "
        f"the file and keep nothing"
    )


def test_the_model_gate_writes_the_spine_too():
    """Not only its own table, or "every decision with proof" has to know about
    models specifically."""
    body = _fn("model_routes.py", "_decide_model_request")
    assert "UPDATE helix_approval_request" in body
    seg = body[body.index("UPDATE helix_approval_request"):]
    seg = seg[: seg.index("WHERE id = :r")]
    assert "attachments = CAST(:evidence AS jsonb)" in seg, (
        "the model gate still keeps evidence only on the model row"
    )


def test_a_reason_is_mandatory_on_every_decision():
    for fname, name in (("release_routes.py", "approve_release_request"),
                        ("release_routes.py", "reject_release_request")):
        body = _fn(fname, name)
        assert re.search(r"reason: str = Form\(\.\.\.", body), (
            f"{name} does not require a reason"
        )


@needs_db
def test_the_column_exists_and_is_queryable():
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        t = con.execute(
            sa.text("SELECT data_type FROM information_schema.columns "
                    " WHERE table_name = 'helix_approval_request' "
                    "   AND column_name = 'attachments'")
        ).scalar()
    assert t == "jsonb", f"attachments is {t!r}; jsonb is the one that indexes"


@needs_db
def test_stored_evidence_can_still_be_produced():
    """A record that cites a file it cannot produce is a record of a
    conversation nobody can re-read. Every path recorded on a decision must
    still resolve to bytes on disk."""
    import sqlalchemy as sa

    eng = sa.create_engine(_URL, future=True)
    with eng.connect() as con:
        rows = con.execute(
            sa.text("SELECT id, attachments FROM helix_approval_request "
                    " WHERE attachments IS NOT NULL")
        ).mappings().all()
    if not rows:
        pytest.skip("no decision carries evidence yet")

    missing = []
    for r in rows:
        for f in (r["attachments"] or {}).get("files") or []:
            # Only the local backend can be checked from here — an Azure row
            # records a container and a blob key, and reaching the storage
            # account is not this test's job. `path` is absent on those, and
            # `Path("")` is not a file, so the check has to skip them by
            # backend rather than by whether the field happens to be set.
            if f.get("backend") == "azure" or (f.get("backend") is None and not f.get("path")):
                continue
            p = Path(f.get("path", ""))
            if not p.is_file():
                missing.append(f"{r['id']}: {f.get('filename')} -> {p}")
    assert not missing, "evidence recorded but not on disk:\n  " + "\n  ".join(missing)


# --------------------------------------------------------------------------- #
#  Where the bytes go
# --------------------------------------------------------------------------- #

def test_the_default_root_is_not_swept_by_the_operating_system():
    """It defaulted to the system temp directory. `%TEMP%` and `/tmp` are
    cleared by the OS, so a manifest could outlive the file it cites — and a
    record that names evidence nobody can produce reads as proof."""
    import app.api.approval_record as ar

    assert "tempfile" not in ar.__dict__, "the temp directory is back as a default"
    root = str(ar.evidence_root()).lower()
    for swept in (r"\temp", "/tmp", r"\tmp"):
        assert swept not in root, f"evidence defaults into {root} — the OS sweeps it"


def test_the_key_answers_the_question_evidence_is_looked_for_by():
    """Nobody starts a search holding a request id. They hold "the promotion of
    v2 to Prod", so that has to BE the prefix."""
    from app.api.approval_record import evidence_key

    key = evidence_key("ORG", "REQ", ("HR / Payroll (2026)", "prod", "v2"))
    assert key.split("/") == ["ORG", "hr-payroll-2026", "prod", "v2", "REQ"], key
    assert key.startswith("ORG/"), (
        "the org is not the first segment, so a per-tenant SAS or lifecycle "
        "rule cannot be written against a prefix"
    )
    # A surface with nothing useful to say still files under org and request.
    assert evidence_key("ORG", "REQ") == "ORG/REQ"


def test_a_filename_cannot_forge_a_path():
    """The name is the client's; the key is ours. Slugging is what stops
    `../../other-tenant/` being a valid blob name."""
    from app.api.approval_record import _slug, evidence_key

    assert "/" not in _slug("../../etc/passwd")
    assert ".." not in _slug("..")
    assert _slug("...") and "/" not in _slug("...")   # must not slug to empty
    assert "/" not in evidence_key("ORG", "REQ", ("../..",)).split("/")[1]


def test_naming_a_container_is_the_only_switch():
    """Dev must need no storage account, and prod must need no code path that
    only ever runs in prod."""
    src = (API / "approval_record.py").read_text(encoding="utf-8")
    body = src[src.index("def _put("):]
    body = body[: body.index(chr(10) + "def ", 1)]
    assert "if not container:" in body and "azure_container()" in body, (
        "the backend is chosen by something other than whether a container "
        "was named — an app_env or a debug flag branches differently in test"
    )


def test_the_azure_client_is_not_a_second_implementation():
    """`AzureBlobConnector` already knows all four auth methods and is already
    a dependency. A second client here is a second place to add the fifth."""
    src = (API / "approval_record.py").read_text(encoding="utf-8")
    assert "AzureBlobConnector" in src, "evidence builds its own Azure client"
    assert "BlobServiceClient" not in src


def test_the_auth_method_is_inferred_from_what_was_supplied(monkeypatch):
    """The connector defaults to `account_key`. A deployment that set only a
    connection string would be told "Missing Azure account_key" — an error
    naming the one thing it correctly did not configure."""
    from app import config
    from app.api.approval_record import azure_config

    for k in ("AUTH_METHOD", "CONNECTION_STRING", "ACCOUNT_KEY", "SAS_TOKEN"):
        monkeypatch.delenv(f"HELIX_EVIDENCE_AZURE_{k}", raising=False)
    config.get_settings.cache_clear()
    assert azure_config()["auth_method"] == "managed_identity", (
        "the no-secret option is not the fallback"
    )

    monkeypatch.setenv("HELIX_EVIDENCE_AZURE_CONNECTION_STRING", "x")
    config.get_settings.cache_clear()
    assert azure_config()["auth_method"] == "connection_string"
    config.get_settings.cache_clear()


def test_a_storage_failure_fails_the_decision(monkeypatch, tmp_path):
    """THE LOAD-BEARING ONE. `record_decision` is best-effort because the row
    it duplicates still carries the decision. Evidence is not: it exists
    nowhere else, so a decision recorded without it is one nobody can review.
    Better not to have been made."""
    import app.api.approval_record as ar
    from app.errors import HelixError

    monkeypatch.setattr(ar, "azure_container", lambda: "evidence")
    monkeypatch.setattr(ar, "_azure_client", lambda: (_ for _ in ()).throw(RuntimeError("no route to host")))

    with pytest.raises(HelixError) as ex:
        ar._put("ORG/p/prod/v1/REQ", "proof.pdf", b"x", "application/pdf")
    assert ex.value.status == 503, (
        f"a storage outage answered {ex.value.status} — a 4xx tells the "
        f"approver to change a file that is perfectly good"
    )
    assert "no route to host" not in str(ex.value.to_envelope()), (
        "the storage exception is echoed to the client; those messages carry "
        "account URLs and sometimes credentials"
    )


def test_the_bytes_land_where_the_manifest_says(monkeypatch, tmp_path):
    """Local backend, end to end. The manifest is only useful if `path` is the
    file, so this writes one and reads it back."""
    import io

    import app.api.approval_record as ar

    monkeypatch.setattr(ar, "azure_container", lambda: "")
    monkeypatch.setattr(ar, "evidence_root", lambda: tmp_path)

    class _File:
        filename = "Sign Off Mail.pdf"
        content_type = "application/pdf"
        file = io.BytesIO(b"signed")

    class _Scoped:
        principal = type("P", (), {"org_id": "ORG"})()

    out = ar.store_evidence(_Scoped(), "REQ", [_File()],
                            subject=("creator product v2", "prod", "v1"))
    assert len(out) == 1
    f = out[0]
    assert f["filename"] == "Sign Off Mail.pdf", "the client's name is not kept"
    assert Path(f["path"]).read_bytes() == b"signed"
    assert f["key"] == "ORG/creator-product-v2/prod/v1/REQ/sign-off-mail.pdf", f["key"]
    assert f["backend"] == "local"


def test_a_dotenv_value_never_reaches_os_environ():
    """THE TRAP, demonstrated on the repository's own `.env`.

    `Settings` loads `.env` via pydantic, into ITSELF. Nothing in this process
    calls `load_dotenv`, so a variable that appears only in `.env` is invisible
    to `os.environ.get` — which is exactly how the evidence configuration was
    read when it shipped. A deployment could name a container, restart, see no
    error, and go on writing evidence to local disk with the manifest saying
    `backend: local`. Nothing failed; the proof behind every approval simply
    went somewhere else.

    Asserted against a key that is really in `.env` rather than one this test
    plants, because `monkeypatch.setenv` sets a REAL environment variable and
    both implementations pass under it — which is how the first version of
    this test passed against the very bug it was written for.
    """
    from app import config

    env = config.CORE_ROOT / ".env"
    if not env.exists():
        pytest.skip("no .env in this checkout")
    keys = [ln.split("=", 1)[0].strip() for ln in env.read_text(encoding="utf-8").splitlines()
            if ln.strip().startswith("HELIX_") and "=" in ln]
    only_in_dotenv = [k for k in keys if os.environ.get(k) is None]
    if not only_in_dotenv:
        pytest.skip("every .env key is also exported in this shell")

    assert only_in_dotenv, (
        "unreachable: os.environ would have to already carry every .env key"
    )
    # The setting object DOES see it. That asymmetry is the whole hazard.
    settings = config.get_settings()
    field = only_in_dotenv[0].removeprefix("HELIX_").lower()
    if hasattr(settings, field):
        assert getattr(settings, field) not in (None, ""), (
            f"{only_in_dotenv[0]} is in .env and reaches neither os.environ nor "
            f"Settings, so nothing can be configured by file at all"
        )


def test_evidence_configuration_comes_from_settings_not_the_environment():
    """The rule that makes the trap above harmless. Pinned structurally,
    because a behavioural test cannot tell the two apart: `monkeypatch.setenv`
    populates `os.environ` AND is picked up by `Settings`, so both a correct
    and a broken implementation pass."""
    import ast

    from app import config  # noqa: F401

    src = (API / "approval_record.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    envs = [n for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and n.attr == "environ"]
    assert not envs, (
        "approval_record reads os.environ again; a value set only in .env "
        "would be silently ignored and evidence would go to the wrong place"
    )
    for fn in ("evidence_root", "azure_container", "azure_prefix", "azure_config"):
        body = src[src.index(f"def {fn}("):]
        body = body[: body.index(chr(10) + chr(10) + chr(10))]
        assert "get_settings()" in body, f"{fn} does not read Settings"


def test_the_accessors_track_a_change_in_configuration(monkeypatch, tmp_path):
    """Read at call time, not frozen at import — or the first read of the
    process decides where evidence goes for its lifetime."""
    from app import config
    import app.api.approval_record as ar

    monkeypatch.setenv("HELIX_EVIDENCE_AZURE_CONTAINER", "set-by-the-deployment")
    monkeypatch.setenv("HELIX_EVIDENCE_ROOT", str(tmp_path))
    config.get_settings.cache_clear()
    assert ar.azure_container() == "set-by-the-deployment"
    assert ar.evidence_root() == tmp_path

    monkeypatch.delenv("HELIX_EVIDENCE_AZURE_CONTAINER")
    monkeypatch.delenv("HELIX_EVIDENCE_ROOT")
    config.get_settings.cache_clear()
    assert ar.azure_container() == "", "the switch is stuck on"
    assert "var" in str(ar.evidence_root()), "the local default is gone"
    config.get_settings.cache_clear()


def test_the_client_is_not_reused_across_configurations(monkeypatch):
    """Caching one client for the process was right while the config was frozen
    at import. Read at call time, a bare `maxsize=1` would serve a client built
    from the PREVIOUS storage account after the configuration changed."""
    import app.api.approval_record as ar

    built = []
    monkeypatch.setattr(ar, "_client_for", lambda cfg: built.append(dict(cfg)) or object())

    monkeypatch.setenv("HELIX_EVIDENCE_AZURE_ACCOUNT_NAME", "first")
    from app import config
    config.get_settings.cache_clear()
    ar._azure_client()

    monkeypatch.setenv("HELIX_EVIDENCE_AZURE_ACCOUNT_NAME", "second")
    config.get_settings.cache_clear()
    ar._azure_client()
    config.get_settings.cache_clear()

    assert [b["account_name"] for b in built] == ["first", "second"], (
        "the client key does not include the configuration, so a changed "
        "account would keep talking to the old one"
    )
