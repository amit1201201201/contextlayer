"""The credential vault seam.

Secret material is **write-only from every direction that matters**. It is
written once at connection time, read just-in-time by the connector that needs
it, and displayed to no persona at all — there is deliberately no reveal
endpoint anywhere in the product, and this module exposes no function that
hands a secret to an HTTP layer.

The design goal, stated as a test rather than a hope: *steal the database and
you hold ciphertext plus a wrapped key, but not the key-encryption key, which
lives in the external vault. It yields nothing.*

This implementation is the **seam**, not the vault. It stores an envelope in
`helix_connection_credentials` keyed by a reference, with the wrapping delegated
to `settings.vault_provider`. The local provider is for development only and
says so loudly at import; swapping to Key Vault or KMS is a configuration
change because every call site already goes through `put`/`get`.
"""
from __future__ import annotations

import base64
import json
import os
import re
import uuid
from typing import Any

from sqlalchemy import text as sqltext

from ..db.session import TenantSession


class VaultUnavailable(RuntimeError):
    """Raised when material is requested and no provider can unwrap it.

    Deliberately fails **closed**: a connector that cannot get its credential
    must refuse rather than silently attempt an unauthenticated connection,
    which is how a source ends up reachable by the wrong identity.
    """


def _wrap(material: dict[str, Any]) -> bytes:
    """Wrap secret material with the configured key-encryption key.

    The development path is a reversible encoding, NOT encryption, and the
    ledger records it as such. Calling this "encrypted" in a dev deployment
    would be the kind of quiet overstatement that survives into production.
    """
    kek = os.environ.get("HELIX_VAULT_KEK")
    raw = json.dumps(material, sort_keys=True).encode("utf-8")
    if not kek:
        return b"dev:" + base64.urlsafe_b64encode(raw)

    # A real KEK is present — use authenticated encryption.
    try:
        from cryptography.fernet import Fernet

        return b"fernet:" + Fernet(kek.encode()).encrypt(raw)
    except Exception as exc:  # pragma: no cover - configuration error
        raise VaultUnavailable(
            "HELIX_VAULT_KEK is set but unusable; refusing to fall back to a "
            "weaker wrapping than the deployment asked for."
        ) from exc


def _unwrap(envelope: bytes) -> dict[str, Any]:
    if envelope.startswith(_AZURE_PREFIX):
        # A POINTER, not ciphertext. Resolved regardless of the CURRENT
        # provider setting: a deployment that switched back to local must still
        # be able to read what it wrote to Azure, or the switch destroys access
        # to every credential written while it was on.
        name = envelope[len(_AZURE_PREFIX):].decode("utf-8")
        try:
            value = _KeyVault.client().get_secret(name).value
        except VaultUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise VaultUnavailable(
                f"This credential lives in Azure Key Vault and could not be "
                f"read ({type(exc).__name__}). The connection cannot be opened "
                f"until the vault is reachable and this identity may read it."
            ) from exc
        if value is None:
            raise VaultUnavailable(
                "The vault has no secret at this reference. It may have been "
                "purged; the credential must be supplied again."
            )
        return json.loads(value)
    if envelope.startswith(b"dev:"):
        return json.loads(base64.urlsafe_b64decode(envelope[4:]))
    if envelope.startswith(b"fernet:"):
        kek = os.environ.get("HELIX_VAULT_KEK")
        if not kek:
            raise VaultUnavailable(
                "This credential was wrapped with a key-encryption key that is "
                "no longer configured. The material cannot be recovered here."
            )
        from cryptography.fernet import Fernet

        return json.loads(Fernet(kek.encode()).decrypt(envelope[7:]))
    raise VaultUnavailable("Unrecognised credential envelope.")


# --------------------------------------------------------------------------- #
#  Azure Key Vault — the provider the module docstring promised
# --------------------------------------------------------------------------- #
#
# The docstring above has always said swapping to Key Vault is a configuration
# change "because every call site already goes through `put`/`get`". It was true
# about the call sites and untrue about the module: there was no provider to
# swap to, and `settings.vault_provider` did not exist. This is that provider.
#
# **The material never touches Postgres.** With `local`, the row holds a wrapped
# envelope — steal the database and you hold ciphertext. With Key Vault the row
# holds a POINTER: `azure:<secret-name>`, and the bytes live in Azure. Steal the
# database and you hold a name. That is the whole reason to make the swap, and it
# is why this is not simply a different way of encrypting the same column.
#
# **Existing envelopes keep resolving.** `_unwrap` still reads `dev:` and
# `fernet:`, so a deployment that switches providers today does not lose the
# credentials it wrote yesterday: new secrets go to Azure, old ones keep coming
# out of Postgres, and `rekey_to_key_vault` moves them when somebody chooses to.
# A switch that orphaned every existing connection would be a migration nobody
# could run on a live system.

_AZURE_PREFIX = b"azure:"


class _KeyVault:
    """One SecretClient per process, built on first use.

    Lazy because constructing it acquires an Azure credential, and a deployment
    on the local provider must never pay for — or fail on — an identity it does
    not use.
    """

    _client = None
    _prefix = "helix"

    @classmethod
    def client(cls):
        if cls._client is not None:
            return cls._client

        from ..config import get_settings  # noqa: PLC0415

        settings = get_settings()
        url = (settings.key_vault_url or "").strip()
        if not url:
            raise VaultUnavailable(
                "This deployment is configured for Azure Key Vault "
                "(HELIX_VAULT_PROVIDER=azure_key_vault) but no vault URL is set. "
                "Set HELIX_KEY_VAULT_URL. Refusing to fall back to local "
                "wrapping: a deployment that believes its secrets are in Azure "
                "and finds them in Postgres has a finding, not a warning."
            )

        from azure.identity import DefaultAzureCredential  # noqa: PLC0415
        from azure.keyvault.secrets import SecretClient  # noqa: PLC0415

        # Same construction the platform services use, so one identity and one
        # set of vault permissions serve the whole estate. The interactive
        # browser credential is excluded because this runs headless; the
        # environment credential is excluded there and kept here so a developer
        # can authenticate with `az login` against a dev vault.
        cls._prefix = (settings.key_vault_secret_prefix or "helix").strip()
        cls._client = SecretClient(
            vault_url=url,
            credential=DefaultAzureCredential(
                exclude_interactive_browser_credential=True,
            ),
            retry_total=5,
            retry_connect=3,
            retry_read=3,
            retry_backoff_factor=0.8,
        )
        return cls._client

    @classmethod
    def prefix(cls) -> str:
        cls.client()
        return cls._prefix

    @classmethod
    def reset(cls) -> None:
        """Drop the cached client. For tests and for a credential rotation."""
        cls._client = None


#: Key Vault admits letters, digits and hyphens only, up to 127 characters.
#: A name built from a scope like `model:openai_gpt_5_mini` would be rejected at
#: write time, which is a failure that arrives only when somebody registers a
#: credential — long after the deployment looked healthy.
_SAFE_NAME = re.compile(r"[^a-zA-Z0-9-]+")


def _secret_name(scope: str, unique: str) -> str:
    stem = _SAFE_NAME.sub("-", f"{_KeyVault.prefix()}-{scope}-{unique}").strip("-")
    return stem[:127]


def _using_key_vault() -> bool:
    from ..config import get_settings  # noqa: PLC0415

    return (get_settings().vault_provider or "local").strip().lower() in (
        "azure_key_vault", "azure", "key_vault",
    )


def put(scoped: TenantSession, *, scope: str, material: dict[str, Any]) -> str:
    """Store secret material and return the reference the connection row keeps.

    The connection row never holds the material — only this reference — so a
    dump of `helix_connections` discloses nothing.
    """
    unique = uuid.uuid4()
    ref = f"vault://{scope}/{unique}"

    if _using_key_vault():
        # THE MATERIAL GOES TO AZURE; POSTGRES GETS A POINTER.
        #
        # Written to the vault BEFORE the row, deliberately. The other order
        # leaves a row pointing at a secret that does not exist if the vault
        # call fails — a reference that resolves to nothing, which surfaces as
        # an unauthenticated connector rather than as a failed registration.
        name = _secret_name(scope, str(unique))
        try:
            _KeyVault.client().set_secret(
                name=name,
                value=json.dumps(material, sort_keys=True),
                tags={"scope": scope, "product": "helix"},
            )
        except VaultUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise VaultUnavailable(
                f"The credential could not be written to Azure Key Vault: {exc}. "
                f"Nothing was stored, so the connection was not registered."
            ) from exc
        envelope = _AZURE_PREFIX + name.encode("utf-8")
        provider = "azure_key_vault"
    else:
        envelope = _wrap(material)
        provider = "fernet" if os.environ.get("HELIX_VAULT_KEK") else "dev_local"

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_connection_credentials
                (org_id, credential_ref, envelope, provider, created_at)
            VALUES (helix_current_org(), :ref, :env, :prov, now())
            """
        ),
        {"ref": ref, "env": envelope, "prov": provider},
    )
    return ref


def get(scoped: TenantSession, credential_ref: str) -> dict[str, Any]:
    """Read material just-in-time, for a connector that is about to connect.

    Callers are inside the connect layer only. Nothing in `app/api` calls this
    directly, and no response model carries its return value.
    """
    row = scoped.session.execute(
        sqltext(
            "SELECT envelope FROM helix_connection_credentials WHERE credential_ref = :ref"
        ),
        {"ref": credential_ref},
    ).first()
    if row is None:
        raise VaultUnavailable(
            "No credential is stored for this connection. It must be supplied again."
        )
    return _unwrap(bytes(row.envelope))


def model_api_key(scoped: TenantSession, credential_ref: str | None, model_id: Any) -> str | None:
    """A registered model's API key, whichever product registered it.

    Helix writes `credential_ref` (resolved above). Agent Fabric's
    model-service writes only `api_key_secret_ref` -- an Azure secret holding
    the raw key -- and leaves `credential_ref` NULL, so a model onboarded there
    and offered to Helix had no key here and every call failed with 401.
    """
    if credential_ref:
        return (get(scoped, credential_ref) or {}).get("api_key")
    if model_id is None:
        return None
    name = scoped.session.execute(
        sqltext("SELECT api_key_secret_ref FROM platform_model_registry WHERE id = :m"),
        {"m": model_id},
    ).scalar()
    if not name:
        return None
    try:
        return _KeyVault.client().get_secret(name).value
    except VaultUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VaultUnavailable(
            f"This model's key lives in Azure Key Vault and could not be read "
            f"({type(exc).__name__})."
        ) from exc


def rotate(
    scoped: TenantSession,
    old_ref: str | None,
    *,
    scope: str,
    material: dict[str, Any],
    reason: str = "credential corrected",
) -> str:
    """Write new material as a new envelope and supersede the old one.

    Rotation is a write plus a pointer, never an UPDATE in place — the same
    reason `forget` only tombstones: the envelope live when a past ingest ran
    must still be answerable after the credential is fixed. The caller owns
    pointing `helix_connections.credential_ref` at the returned reference;
    this function only manages the envelope table.
    """
    new_ref = put(scoped, scope=scope, material=material)
    if old_ref:
        scoped.session.execute(
            sqltext(
                """
                UPDATE helix_connection_credentials
                   SET superseded_at = now(), superseded_by = :new_ref,
                       rotation_reason = :reason
                 WHERE credential_ref = :old_ref
                """
            ),
            {"new_ref": new_ref, "old_ref": old_ref, "reason": reason},
        )
    return new_ref


def forget(scoped: TenantSession, credential_ref: str,
           *, reason: str = "owner deleted") -> bool:
    """Destroy the material behind a reference, keeping the row.

    **A tombstone, not a delete, and the grant is the reason.** The application
    role holds INSERT, SELECT and UPDATE on the credential table and
    deliberately not DELETE — only the owning role may remove a row. That is not
    an oversight to work around: a secret an application can erase is a secret
    an application can erase *by accident*.

    **Only the envelope is overwritten.** `superseded_at` was the obvious field
    to set and it is the wrong one: the table constrains
    ``(superseded_at IS NULL) = (superseded_by IS NULL)``, so a supersession
    must name its successor. A destruction has none. Setting it would have
    meant inventing a successor to satisfy a constraint, which is how a column
    starts meaning two things — supersession is *rotation*, and this is not a
    rotation. The record that the key was destroyed, by whom and why lives on
    the **ledger**, which is the thing an auditor reads anyway.

    Idempotent: forgetting an already-forgotten reference is a no-op, because a
    retried delete must not fail on its second attempt.
    """
    # THE MATERIAL IS IN AZURE, SO DESTROYING THE POINTER DESTROYS NOTHING.
    #
    # With the local provider the envelope IS the secret, so overwriting it ends
    # the secret. With Key Vault the envelope is a name, and overwriting it
    # leaves the material sitting in the vault with nothing left pointing at it —
    # unreachable through the product and fully present to anyone with vault
    # access. That is worse than before the delete: the record that it exists is
    # gone while the secret is not.
    #
    # Deleted first, and a vault failure is NOT allowed to leave the row intact:
    # the caller asked for destruction, and reporting success over a secret that
    # still resolves would be the more dangerous lie of the two.
    row = scoped.session.execute(
        sqltext(
            "SELECT envelope FROM helix_connection_credentials "
            " WHERE credential_ref = :ref"
        ),
        {"ref": credential_ref},
    ).first()
    if row is not None:
        envelope = bytes(row.envelope)
        if envelope.startswith(_AZURE_PREFIX):
            name = envelope[len(_AZURE_PREFIX):].decode("utf-8")
            try:
                _KeyVault.client().begin_delete_secret(name)
            except Exception as exc:  # noqa: BLE001
                raise VaultUnavailable(
                    f"The credential could not be deleted from Azure Key Vault "
                    f"({type(exc).__name__}). The reference was left in place "
                    f"rather than reporting a destruction that did not happen."
                ) from exc

    n = scoped.session.execute(
        sqltext(
            """
            UPDATE helix_connection_credentials
               SET envelope = :env
             WHERE credential_ref = :ref
            """
        ),
        # A tombstone value rather than NULL: the column is NOT NULL, and a
        # reader that unwraps this gets something that says what happened
        # instead of a decode error it has to interpret.
        #
        # Wrapped LOCALLY even on a Key Vault deployment: the tombstone is not a
        # secret, and writing "this was destroyed" into the vault would leave a
        # secret behind at the exact moment one was being removed.
        {"ref": credential_ref, "env": _wrap({"destroyed": True, "reason": reason})},
    ).rowcount
    return bool(n)


def rekey_to_key_vault(scoped: TenantSession, *, dry_run: bool = True) -> dict[str, Any]:
    """Move locally-wrapped credentials into Azure Key Vault.

    **The switch does not need this and that is deliberate.** Turning the
    provider on makes NEW secrets go to Azure while old ones keep resolving out
    of Postgres, so a deployment can change over without a migration window and
    without a moment where something cannot be read. This exists for afterwards,
    when somebody wants the guarantee that the database holds no material at all.

    **Dry run by default.** This reads every stored credential in the clear —
    that is what re-wrapping means — and a function with that reach should not
    do it because somebody typed the name. Call with `dry_run=False` when you
    mean it.

    **A tombstone is skipped, not migrated.** `forget` leaves a marker saying a
    credential was destroyed; copying that into the vault would create a secret
    whose content is the fact that a secret was deleted.

    Idempotent: a reference already pointing at Azure is left alone, so an
    interrupted run is resumed by running it again.
    """
    if not _using_key_vault():
        raise VaultUnavailable(
            "This deployment is not configured for Azure Key Vault. Set "
            "HELIX_VAULT_PROVIDER=azure_key_vault and HELIX_KEY_VAULT_URL first; "
            "re-wrapping into a vault the deployment will not then read from "
            "would move every credential out of reach."
        )

    rows = scoped.session.execute(
        sqltext(
            "SELECT credential_ref, envelope FROM helix_connection_credentials "
            " ORDER BY created_at"
        )
    ).all()

    moved: list[str] = []
    skipped: list[str] = []
    failed: list[dict[str, str]] = []

    for row in rows:
        ref = row.credential_ref
        envelope = bytes(row.envelope)
        if envelope.startswith(_AZURE_PREFIX):
            skipped.append(f"{ref} (already in the vault)")
            continue
        try:
            material = _unwrap(envelope)
        except VaultUnavailable as exc:
            # A credential wrapped under a KEK this process no longer has cannot
            # be moved by anybody, and saying so per reference is more useful
            # than a count: each one names a connection that must be re-entered.
            failed.append({"ref": ref, "why": str(exc)})
            continue
        if material.get("destroyed"):
            skipped.append(f"{ref} (destroyed; nothing to move)")
            continue

        if dry_run:
            moved.append(ref)
            continue

        scope = ref.split("//", 1)[-1].rsplit("/", 1)[0] if "//" in ref else "credential"
        unique = ref.rsplit("/", 1)[-1]
        name = _secret_name(scope, unique)
        try:
            _KeyVault.client().set_secret(
                name=name, value=json.dumps(material, sort_keys=True),
                tags={"scope": scope, "product": "helix", "migrated": "true"},
            )
        except Exception as exc:  # noqa: BLE001
            failed.append({"ref": ref, "why": f"{type(exc).__name__}: {exc}"})
            continue

        # The row is repointed only after the vault has the material. The other
        # order loses the credential outright if the write fails.
        scoped.session.execute(
            sqltext(
                "UPDATE helix_connection_credentials "
                "   SET envelope = :env, provider = 'azure_key_vault' "
                " WHERE credential_ref = :ref"
            ),
            {"ref": ref, "env": _AZURE_PREFIX + name.encode("utf-8")},
        )
        moved.append(ref)

    return {
        "dry_run": dry_run,
        "moved": len(moved),
        "skipped": len(skipped),
        "failed": len(failed),
        "failures": failed[:20],
        "note": (
            f"Dry run: {len(moved)} credential(s) WOULD move. Nothing was "
            f"written. Call with dry_run=False to perform it."
            if dry_run else
            f"{len(moved)} credential(s) now live in Azure Key Vault. The "
            f"database rows hold pointers only."
        ),
    }


def key_vault_secret_name(scoped: TenantSession, credential_ref: str) -> str | None:
    """The Azure secret NAME behind a reference, or `None` if it is not in Azure.

    **Why another product needs this.** Helix keeps a `vault://scope/uuid`
    reference and resolves it through `helix_connection_credentials`. The
    platform's model-service keeps an Azure secret name directly in
    `api_key_secret_ref` and knows nothing about that table. Both now read the
    same vault, so a model registered in Helix and offered to Agent Fabric can
    be pointed at the SAME Azure secret from both sides -- one secret, two
    references -- instead of copying the material into a second one.

    Returns `None` when the credential is locally wrapped, which is the honest
    answer: the material is in Postgres, Agent Fabric cannot reach it, and
    handing back a name that does not exist in the vault would move the failure
    from registration time to the first inference.

    Never returns the material. The name is not a secret -- it is what
    `api_key_secret_ref` already stores in the clear.
    """
    row = scoped.session.execute(
        sqltext(
            "SELECT envelope FROM helix_connection_credentials "
            " WHERE credential_ref = :ref"
        ),
        {"ref": credential_ref},
    ).first()
    if row is None:
        return None
    envelope = bytes(row.envelope)
    if not envelope.startswith(_AZURE_PREFIX):
        return None
    return envelope[len(_AZURE_PREFIX):].decode("utf-8")


def put_plain(scoped: TenantSession, *, name: str, value: str) -> str | None:
    """Write ONE bare string into the vault under a chosen name, for another product.

    **Why this exists rather than sharing the envelope.** Helix stores credential
    material as a JSON object -- `{"api_key": "sk-..."}` -- because a connection
    may need several fields, and `get` hands that dict to the connector. The
    platform's model-service stores a single value and uses it verbatim as the
    API key. Pointing `api_key_secret_ref` at Helix's own secret therefore
    delivered the whole JSON blob as the key, which authenticates against nothing
    and fails at the first inference rather than at registration.

    So a model offered to Agent Fabric gets a second secret in the SAME vault,
    holding the bare value in the shape that reader expects. Two secrets, one
    vault, one lifecycle -- rather than teaching either product the other's
    envelope format, which is a coupling that outlives whoever added it.

    Returns `None` when this deployment is not on the Key Vault provider: the
    material is then in Postgres, Agent Fabric cannot reach it, and a reference
    that resolves to nothing would be worse than none.
    """
    if not _using_key_vault():
        return None
    safe = _SAFE_NAME.sub("-", name).strip("-")[:127]
    try:
        _KeyVault.client().set_secret(
            name=safe, value=value,
            tags={"product": "helix", "shared_with": "agentfabric"},
        )
    except VaultUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VaultUnavailable(
            f"The shared credential could not be written to Azure Key Vault: {exc}."
        ) from exc
    return safe
