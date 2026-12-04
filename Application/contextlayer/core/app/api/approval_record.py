"""Write a decision to the one approval record. Every surface, one function.

HELIX-RBAC-PLAN.md PART 6.3, PHASE D. `helix_approval_request` exists so that
"what awaits my decision" and "what skipped review" are ONE query across every
surface instead of one per surface. That only holds if every surface writes it
the same way -- and the fastest way to lose it is nine near-identical recorders
that drift.

THIS SESSION HAS ALREADY PAID FOR THAT LESSON TWICE: seven copies of
`_resolve_super_admin_user_id` and ten of `_get_scope_memberships`, each
needing the same fix and each a place to miss it. So the recorder is written
once, here, and the surfaces pass their own `subject_type`.

BEST EFFORT, AND THE ASYMMETRY IS THE POINT. The decision itself is already
written on the surface's own row by the time this is called -- the grant is
active, the version is in prod. Failing the call because the audit row could
not be written would lose a good decision to protect a record of it, and the
record is reconstructible from the surface's own `approved_by`.

That is the OPPOSITE judgement from `grant_department_admin` in AgentCore,
which fails its whole transaction. The difference is what the record is FOR:
there it is the only place a department's admin exists, so losing it loses the
fact; here it is a second copy of something the row still carries.

WHAT THIS DOES NOT DO. It does not decide whether the actor MAY self-approve --
that is `governance.can_self_approve`, called by the surface before it writes
anything, because only the surface knows whose work is being blessed.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import text as sqltext

from ..config import get_settings

log = logging.getLogger("helix.api.approval_record")

#: Must stay in step with `ck_helix_approval_request_subject_type`, which is
#: the authority. Listed here so a caller passing a typo fails at the call with
#: a name, rather than at the database with a constraint number.
SUBJECT_TYPES = frozenset({
    "term",
    "decision_rule",
    "ontology_profile",
    "composition_plan",
    "synthesis_pack",
    "consumption_grant",
    "service_account",
    "pack_import",
    "product_version",
    # The tenth surface. A Pulse refresh awaiting approval is decided by a
    # person (gate 3 in HELIX_MAKER_CHECKER.md); the run row keeps the outcome
    # (`decided_by`), this record keeps the routing and the audit — the same
    # split every other surface makes. A WAIVED approval (policy unattended)
    # is deliberately NOT recorded here: it is a policy choice on the run row,
    # not a decision somebody made. CHECK extended by migration 0058.
    "pulse_run",
    # The eleventh (gate 5, §6.5): a Creator's model request. The FIRST surface
    # that genuinely splits raising from deciding — the row sits `pending`
    # until an admin decides it from My Work. The registry row lives in
    # `platform_model_registry` (shared, not helix_-prefixed), so the
    # ten-surface column heuristic never counts it. CHECK: migration 0059.
    "model_registration",
    # The twelfth (and the eleventh helix_-prefixed table): a domain verb the
    # ontology engine minted. It is the only surface where approval governs the
    # TYPE SYSTEM rather than an instance — an edge type is org-scoped, changes
    # what every future build may assert, and nothing in this application can
    # retire or merge one. A concept can be edited or withdrawn; a verb cannot,
    # which is why the studio may accept a pack of drafts in one click and may
    # not sanction a verb the same way. CHECK: migration 0064.
    "edge_type",
    # The thirteenth: an owner's request to delete what is in Prod -- versions to retire, or the whole product
    # (docs/agent-product-deletion-plan.md, D2). The versions it names travel in `payload`. CHECK: migration 0084.
    "product_deletion",
    "lake_deletion",           # 0085: a lake, with every product in it
})


# --------------------------------------------------------------------------- #
#  Evidence — the proof behind a decision, for every surface
# --------------------------------------------------------------------------- #
#
# THIS LIVED IN `model_routes` AND SERVED ONE GATE. The release gate needed the
# same thing, and a second copy of "where do attachments go, which types are
# allowed, how big may they be" is how two gates come to disagree about what
# counts as evidence. It belongs beside the table it writes to.

#: Where the bytes land when no object store is configured. UNDER THE APP, not
#: under the system temp directory — which was the original default and is
#: correct for exactly one machine, a laptop. `%TEMP%` and `/tmp` are swept by
#: the OS, so the evidence behind a production approval had a lifetime measured
#: in reboots while the row that cites it lives forever. A manifest naming a
#: file the disk no longer holds is worse than no manifest: it reads as proof.
_LOCAL_DEFAULT = Path(__file__).resolve().parents[2] / "var" / "approval-evidence"

#: THROUGH `Settings`, NOT `os.environ`. These were read straight from the
#: environment, and that silently could not work: `.env` is loaded by pydantic
#: into `Settings`, and nothing in this process calls `load_dotenv`, so a
#: variable set only in `.env` is invisible to `os.environ.get`. A deployment
#: could name a container, restart, see no error, and keep writing evidence to
#: local disk. Read as functions rather than module constants so that changing
#: configuration takes effect without re-importing — which is also what lets a
#: test set it.
_AZURE_KEYS = ("auth_method", "account_name", "connection_string",
               "account_key", "sas_token", "client_id", "endpoint_url")


def evidence_root() -> Path:
    """Where the bytes land with no object store configured."""
    return Path(get_settings().evidence_root or _LOCAL_DEFAULT)


def azure_container() -> str:
    """Naming a container is the switch. Empty means the local root above."""
    return (get_settings().evidence_azure_container or "").strip()


def azure_prefix() -> str:
    return (get_settings().evidence_azure_prefix or "").strip("/")

#: What an approver may attach: the screenshot, the mail, the signed note.
#: Anything else is refused by name rather than stored and never opened.
EVIDENCE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".pdf", ".doc", ".docx", ".txt", ".md", ".eml", ".msg",
}
EVIDENCE_MAX_BYTES = 16 * 1024 * 1024

#: Anything outside this is replaced, so a product named `HR / Payroll (2026)`
#: cannot invent a path segment or a query string in a blob name.
_UNSAFE = re.compile(r"[^a-z0-9._-]+")


def _slug(value: str) -> str:
    return _UNSAFE.sub("-", str(value).strip().lower()).strip("-.")[:60] or "unnamed"


def azure_config() -> dict[str, str]:
    settings = get_settings()
    cfg = {k: (getattr(settings, f"evidence_azure_{k}", "") or "").strip()
           for k in _AZURE_KEYS}
    if not cfg["auth_method"]:
        # INFERRED FROM WHAT WAS SUPPLIED. The connector defaults to
        # `account_key`, so a deployment that set only a connection string
        # would be told "Missing Azure account_key" — an error naming the one
        # thing it deliberately did not configure. Managed identity is the
        # fallback because it is the only option with no secret in the .env,
        # and this repository has already leaked one .env.
        cfg["auth_method"] = (
            "connection_string" if cfg["connection_string"]
            else "account_key" if cfg["account_key"]
            else "sas_token" if cfg["sas_token"]
            else "managed_identity"
        )
    return cfg


@lru_cache(maxsize=4)
def _client_for(config: tuple[tuple[str, str], ...]):
    """One client per distinct configuration. Building it per upload is a TLS
    handshake and, under managed identity, a token fetch, per attached file.

    KEYED ON THE CONFIG rather than cached bare, so that changing the
    configuration cannot be served by a client built from the previous one —
    the stale-cache bug that a plain `maxsize=1` would have introduced the
    moment settings became readable at call time.
    """
    from ..connect.azure_blob import AzureBlobConnector  # noqa: PLC0415

    return AzureBlobConnector()._client(dict(config))


def _azure_client():
    return _client_for(tuple(sorted(azure_config().items())))


def evidence_key(org_id, request_id, subject: Sequence[str] = ()) -> str:
    """The layout, and the whole reason the key is not just a UUID.

    ``<org>/<product>/<stage>/<version>/<request>/<file>``

    Evidence is looked for by the question somebody is asking — "show me what
    was signed off before v2 went to Prod" — and never by request id, which
    nobody has when they start looking. Keyed by id alone, answering that means
    querying the database to translate the question into a UUID and then
    listing a flat container; keyed by the question, it is one prefix.

    The org comes first because it is the partition that must never be crossed,
    and putting it anywhere else makes a per-tenant SAS or a per-tenant
    lifecycle rule unexpressible.
    """
    parts = [_slug(p) for p in subject if p]
    return "/".join([str(org_id), *parts, str(request_id)])


def _put(key: str, name: str, body: bytes, content_type: str | None) -> dict[str, Any]:
    """Write one file, and return where it went in a shape a reader can use."""
    container = azure_container()
    if not container:
        path = evidence_root() / key / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return {"backend": "local", "key": f"{key}/{name}", "path": str(path)}

    from ..errors import evidence_not_stored  # noqa: PLC0415

    prefix = azure_prefix()
    blob = f"{prefix}/{key}/{name}" if prefix else f"{key}/{name}"
    try:
        from azure.storage.blob import ContentSettings  # noqa: PLC0415

        client = _azure_client().get_blob_client(container=container, blob=blob)
        client.upload_blob(
            body,
            # OVERWRITE, because the key already contains the request id and a
            # re-upload of the same name under the same decision is a retry of
            # one write, not a second piece of evidence. Versioning at the
            # container level keeps the earlier bytes if the deployment wants
            # them; that is a storage policy, not an application branch.
            overwrite=True,
            content_settings=ContentSettings(
                content_type=content_type or "application/octet-stream"),
        )
    except Exception as exc:  # noqa: BLE001
        # NOT best-effort, unlike `record_decision` below. This runs BEFORE the
        # decision is written, and the asymmetry is deliberate: a decision
        # whose evidence was lost is one nobody can review, so it is better not
        # to have been made. The approver retries; nothing is half-written.
        log.exception("evidence upload failed for %s", blob)
        raise evidence_not_stored(
            details={"container": container, "error": type(exc).__name__},
        ) from exc
    return {"backend": "azure", "container": container,
            "key": blob, "url": client.url}


def store_evidence(
    scoped, request_id, files, *, subject: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Write the attachments, and return what was written.

    THE BYTES ARE KEPT, not just the file name. A decision record that says
    "approval-mail.pdf was attached" and cannot produce it is a record of a
    conversation nobody can re-read — which is the opposite of what evidence
    on a governance decision is for.

    `subject` is what the evidence is ABOUT — for a release decision, the
    product, the stage it is being approved into, and the version. It shapes
    the key and nothing else; a surface with nothing useful to say passes
    nothing and its evidence still lands under the org and the request.
    """
    from ..errors import upload_rejected  # noqa: PLC0415

    stored: list[dict[str, Any]] = []
    if not files:
        return stored

    key = evidence_key(scoped.principal.org_id, request_id, subject)

    for f in files:
        raw = f.filename or ""
        if not raw:
            continue
        # The NAME is the client's; the KEY is ours. `.name` strips any
        # directory the browser sent and `_slug` strips everything else, so
        # `../../etc/passwd` can neither escape the folder this org's evidence
        # lives in nor forge a blob path in another tenant's prefix.
        safe = Path(raw).name
        ext = Path(safe).suffix.lower()
        if ext not in EVIDENCE_EXTENSIONS:
            raise upload_rejected(
                message=f"{safe!r} is not an accepted attachment type.",
                remediation="Attach an image, PDF, document, text or email file.",
            )
        body = f.file.read()
        if len(body) > EVIDENCE_MAX_BYTES:
            raise upload_rejected(
                message=f"{safe!r} is larger than 16 MB.",
                remediation="Attach a smaller file, or link to it in the reason.",
            )
        stored.append({
            "filename": safe,
            "size": len(body),
            "content_type": getattr(f, "content_type", None),
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
            **_put(key, _slug(Path(safe).stem) + ext, body,
                   getattr(f, "content_type", None)),
        })
    return stored



def record_decision(
    scoped: Any,
    *,
    subject_type: str,
    subject_id: uuid.UUID | str,
    requested_by: uuid.UUID | str | None,
    reviewed_by: uuid.UUID | str,
    self_approved: bool,
    decision: str = "approved",
    scope_path: str | None = None,
    justification: str | None = None,
) -> None:
    """Record an already-decided approval.

    ALREADY DECIDED, because every Helix surface today raises and decides in
    one call -- there is no queue to sit in yet. `decision` is a parameter so
    a rejection can be recorded the same way, and so a future surface that
    genuinely splits the two can pass `pending` without a second function.

    `requested_by` may be None on rows written before the maker was recorded
    (`helix_product_versions.created_by` is NULL on anything frozen before
    migration 0045). The reviewer stands in, which makes `self_approved`
    correctly read true rather than leaving a row that claims two people were
    involved when nobody knows who the first was.
    """
    if subject_type not in SUBJECT_TYPES:
        raise ValueError(
            f"{subject_type!r} is not one of the approval surfaces "
            f"{sorted(SUBJECT_TYPES)}; the CHECK constraint would refuse it")

    maker = requested_by or reviewed_by
    # THE FOUR-EYES CHECK IS EVALUATED ON THIS ROW TOO. If the maker and the
    # reviewer are the same person the flag has to say so, or the insert is
    # refused -- which is the constraint doing its job, but it would take the
    # surface's already-committed decision down with it were this not
    # best-effort. Deriving it here rather than trusting the caller keeps the
    # two in step.
    same_person = str(maker) == str(reviewed_by)
    flag = bool(self_approved or same_person)

    try:
        scoped.session.execute(
            sqltext(
                "INSERT INTO helix_approval_request "
                "       (org_id, subject_type, subject_id, scope_path, "
                "        requested_by, request_to, reviewed_by, reviewed_at, "
                "        decision, self_approved, justification) "
                "VALUES (:org, :subject_type, :subject, :path, "
                "        :maker, :reviewer, :reviewer, now(), "
                "        :decision, :self, :why)"
            ),
            {
                "org": scoped.principal.org_id,
                "subject_type": subject_type,
                "subject": str(subject_id),
                "path": scope_path or _scope_of(scoped),
                "maker": str(maker),
                "reviewer": str(reviewed_by),
                "decision": decision,
                "self": flag,
                "why": justification,
            },
        )
    except Exception as exc:  # noqa: BLE001 -- see the module docstring
        log.warning(
            "%s %s was decided but not recorded in helix_approval_request: "
            "%s: %s. The surface's own approved_by still carries it.",
            subject_type, subject_id, type(exc).__name__, str(exc)[:160])


def _scope_of(scoped: Any) -> str | None:
    """Where the caller is acting, as an ltree path.

    The shortest bound path: a workspace-scoped binding names exactly one, and
    an org-scoped one names the root -- which is still the right answer for
    routing, because that is the scope the person actually holds.
    """
    paths = getattr(getattr(scoped, "principal", None), "scope_paths", ()) or ()
    return min(paths, key=len) if paths else None
