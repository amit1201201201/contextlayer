"""
Bind an embedding model to the ``index.embed`` slot.

Run:
    python scripts/bind_embed_model.py            # bind + probe (1 tiny call)
    python scripts/bind_embed_model.py --revoke   # unbind and wipe the credential

The key is read from ``HELIX_EMBED_API_KEY`` in the repo-root ``.env`` and goes
straight into the vault. It is never written to a table in clear, never logged,
and never printed — the probe reports the last four characters only, which is
enough to confirm *which* key is bound and useless to anyone who reads it.

**Why a slot rather than a setting.** Swapping the embedding model changes what
every stored vector means: vectors written by one model are not comparable with
vectors written by another, so a silent swap corrupts retrieval in a way that
looks like bad relevance rather than like a configuration change. Going through
the slot makes the swap an act with an approval and a ledger entry, and it was
previously the one model call in the platform that nothing governed.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "helix" / "core"))

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from sqlalchemy import text as T  # noqa: E402

from app.connect import vault  # noqa: E402
from app.db.session import Principal, get_migration_engine, unit_of_work  # noqa: E402
from app.model import client as model_client  # noqa: E402

#: text-embedding-3-small at 1536 dimensions. Chosen over -large deliberately:
#: it is 6.5x cheaper per token, and the platform's dimension contract is 1536,
#: which -large only reaches by truncation anyway.
PROVIDER = "openai"
MODEL_NAME = "text-embedding-3-small"
BASE_URL = "https://api.openai.com/v1"
KEY = "openai-embed-3-small"
SLOT = "index.embed"
DIMENSIONS = 1536

#: The authoring model, bound to the induction slot.
#:
#: `gpt-4o-mini` deliberately: induction is a CLASSIFICATION task against a fixed
#: list of concept paths, not a generation task. A larger model chooses from the
#: same list no better and costs roughly thirty times as much per token, and the
#: guard that actually protects quality is that invented paths are dropped —
#: which no amount of model capability changes.
CHAT_MODEL = "gpt-4o-mini"
CHAT_KEY = "openai-gpt-4o-mini"
CHAT_SLOT = "graph.induct"


def _read_key() -> str | None:
    raw = os.environ.get("HELIX_EMBED_API_KEY")
    if raw:
        return raw.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("HELIX_EMBED_API_KEY=") and not line.startswith("#"):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _principal():
    with get_migration_engine().connect() as c:
        org = c.execute(T("SELECT org_id FROM helix_lakes LIMIT 1")).scalar()
    return Principal(user_id=uuid.UUID("bbbbbbbb-0000-4000-8000-000000000001"),
                     org_id=org, scope_paths=("root",), actor_kind="user")


def revoke() -> int:
    """Unbind and wipe. Run this when the key is rotated.

    Unbinding first: a registration whose credential is gone but whose slot
    still points at it fails at call time with an auth error, which reads as an
    outage rather than as a deliberate revocation.
    """
    pr = _principal()
    with unit_of_work(pr) as s:
        s.session.execute(
            T("DELETE FROM helix_task_slot_mappings WHERE org_id=:o "
              "  AND slot_key = ANY(:slots)"),
            {"o": pr.org_id, "slots": [SLOT, CHAT_SLOT]})
        s.session.execute(
            T("UPDATE helix_model_registrations SET status='revoked', "
              "credential_ref=NULL WHERE org_id=:o AND key = ANY(:keys)"),
            {"o": pr.org_id, "keys": [KEY, CHAT_KEY]})
    print(f"Unbound {SLOT} and cleared the stored credential.")
    print("Revoke the key at the provider too — clearing it here does not.")
    return 0


def _bind_chat(s, pr, ref) -> None:
    """Register the authoring model and bind it to the induction slot."""
    reg_id = s.session.execute(
        T("SELECT id FROM helix_model_registrations WHERE org_id=:o AND key=:k"),
        {"o": pr.org_id, "k": CHAT_KEY}).scalar() or uuid.uuid4()
    s.session.execute(
        T("""
        INSERT INTO helix_model_registrations
          (id, org_id, key, name, provider, model_name, base_url, wire,
           credential_ref, capabilities, status, registered_by)
        VALUES (:id,:o,:k,:n,:p,:m,:u,'openai',:c,CAST(:cap AS jsonb),'active',:by)
        ON CONFLICT (org_id, key) DO UPDATE SET
          model_name=EXCLUDED.model_name, base_url=EXCLUDED.base_url,
          credential_ref=EXCLUDED.credential_ref, status='active',
          credential_rotated_at=now(), updated_at=now()
        """),
        {"id": reg_id, "o": pr.org_id, "k": CHAT_KEY, "n": "OpenAI GPT-4o mini",
         "p": PROVIDER, "m": CHAT_MODEL, "u": BASE_URL, "c": ref,
         "cap": '{"chat": true, "json_mode": true}', "by": pr.user_id})
    reg_id = s.session.execute(
        T("SELECT id FROM helix_model_registrations WHERE org_id=:o AND key=:k"),
        {"o": pr.org_id, "k": CHAT_KEY}).scalar()
    s.session.execute(
        T("DELETE FROM helix_task_slot_mappings WHERE org_id=:o AND slot_key=:s"),
        {"o": pr.org_id, "s": CHAT_SLOT})
    s.session.execute(
        T("""INSERT INTO helix_task_slot_mappings
               (id, org_id, slot_key, fallback_order, model_endpoint_id,
                model_family, workload_class, created_by)
             VALUES (:id,:o,:s,0,:e,:f,'authoring',:by)"""),
        {"id": uuid.uuid4(), "o": pr.org_id, "s": CHAT_SLOT, "e": reg_id,
         "f": PROVIDER, "by": pr.user_id})


def main() -> int:
    if "--revoke" in sys.argv:
        return revoke()

    key = _read_key()
    if not key:
        print("No HELIX_EMBED_API_KEY in the environment or repo-root .env.")
        print("Add it to .env (which is gitignored) and re-run.")
        return 1

    pr = _principal()
    with unit_of_work(pr) as s:
        ref = vault.put(s, scope="model", material={"api_key": key})

        reg_id = s.session.execute(
            T("SELECT id FROM helix_model_registrations WHERE org_id=:o AND key=:k"),
            {"o": pr.org_id, "k": KEY}).scalar() or uuid.uuid4()

        s.session.execute(
            T("""
            INSERT INTO helix_model_registrations
              (id, org_id, key, name, provider, model_name, base_url, wire,
               credential_ref, capabilities, status, registered_by)
            VALUES (:id,:o,:k,:n,:p,:m,:u,'openai',:c,
                    CAST(:cap AS jsonb),'active',:by)
            ON CONFLICT (org_id, key) DO UPDATE SET
              model_name=EXCLUDED.model_name, base_url=EXCLUDED.base_url,
              credential_ref=EXCLUDED.credential_ref, status='active',
              credential_rotated_at=now(), updated_at=now()
            """),
            {"id": reg_id, "o": pr.org_id, "k": KEY, "n": "OpenAI Embedding (small)",
             "p": PROVIDER, "m": MODEL_NAME, "u": BASE_URL, "c": ref,
             "cap": f'{{"embeddings": true, "dimensions": {DIMENSIONS}}}',
             "by": pr.user_id})

        reg_id = s.session.execute(
            T("SELECT id FROM helix_model_registrations WHERE org_id=:o AND key=:k"),
            {"o": pr.org_id, "k": KEY}).scalar()

        # One mapping per slot at fallback_order 0. Deleted then inserted rather
        # than upserted, because the uniqueness constraint uses NULLS NOT
        # DISTINCT over columns that are NULL at org scope.
        s.session.execute(
            T("DELETE FROM helix_task_slot_mappings WHERE org_id=:o AND slot_key=:s"),
            {"o": pr.org_id, "s": SLOT})
        s.session.execute(
            T("""
            INSERT INTO helix_task_slot_mappings
              (id, org_id, slot_key, fallback_order, model_endpoint_id,
               model_family, workload_class, created_by)
            -- `maintenance`, from the registered vocabulary. It is also the
            -- correct answer for the degradation order: index building should
            -- shed load before anything a person is waiting on.
            VALUES (:id,:o,:s,0,:e,:f,'maintenance',:by)
            """),
            {"id": uuid.uuid4(), "o": pr.org_id, "s": SLOT, "e": reg_id,
             "f": PROVIDER, "by": pr.user_id})

        _bind_chat(s, pr, ref)

    print(f"Registered {MODEL_NAME} and bound it to {SLOT}.")
    print(f"Registered {CHAT_MODEL} and bound it to {CHAT_SLOT}.")
    print(f"  key ...{key[-4:]}  (stored in the vault, not in any table)")

    # ---- probe: ONE embedding of one short string ------------------------
    #
    # Deliberately not the whole corpus. A binding that is wrong fails on the
    # first call, and finding that out costs three tokens rather than the run.
    print("\nProbing with a single short input…")
    out = model_client.embed(base_url=BASE_URL, api_key=key, model_name=MODEL_NAME,
                             inputs=["patient"], dimensions=DIMENSIONS, timeout=30)
    if not out.ok:
        print(f"  REFUSED: {out.error}")
        print("  The slot is bound but the key does not work. Check it at the provider.")
        return 1
    v = out.vectors[0]
    norm = sum(x * x for x in v) ** 0.5
    print(f"  ok: {len(v)} dimensions, L2 norm {norm:.4f}")
    if len(v) != DIMENSIONS:
        print(f"  MISMATCH: the platform contract is {DIMENSIONS}. Refusing to proceed.")
        return 1
    print("  Dimension matches the halfvec(1536) column contract.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
