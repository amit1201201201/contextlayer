"""The Model Catalogue — which models this organisation allows, and under whose key.

**A model endpoint is a vendor and data-exposure decision, not a config edit.**
Registering one says: our context may be sent to this provider, under this
credential, for these jobs. That is why it lives in the Catalogue beside data
sources rather than in a settings panel, and why the key goes to the same vault
seam a database password does.

Two controls are the point of the page rather than decoration:

* **Task slots.** Internal jobs bind to a slot (`autopilot.plan`,
  `atlas.summarise`, `eval.judge`), and a slot resolves to a model. Swapping a
  model is then a catalogue change rather than a code change — and the swap is
  recorded.

* **The judge carve-out.** `eval.judge` is refused to anyone who can also
  request a promotion. A builder who can quietly repoint the judge can weaken
  the grader of their own work, and the check runs on FALLBACKS too — the
  fallback is exactly the path that runs when the primary is down.

Nothing here calls a model. `app.model.client` does that; this module decides
what it is allowed to call.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text as sqltext

from ..db.session import TenantSession
from ..errors import not_found
from .notify import notify, notify_many
from .deps import get_scoped, requires, get_principal

router = APIRouter(prefix="/helix/api/v1", tags=["catalogue"])

#: Providers this deployment can speak to. All are OpenAI-wire-compatible,
#: which is the whole reason one client covers them: the differences that matter
#: are the base URL and the key, not the protocol.
PROVIDERS: dict[str, dict[str, Any]] = {
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "wire": "openai",
        "suggested": ["gpt-4o", "gpt-4o-mini", "o3-mini"],
        "key_hint": "sk-…",
    },
    "azure_openai": {
        "label": "Azure OpenAI",
        "base_url": None,  # per-deployment; the customer supplies it
        "wire": "openai",
        "suggested": [],
        "key_hint": "Azure API key",
        # Helix speaks the plain OpenAI wire (Bearer key, no api-version), which
        # Azure only serves at /openai/v1 -- the /openai/deployments/<name>
        # form answers 404 here. Verified against a live AIServices resource.
        "note": "Base URL is your resource endpoint + /openai/v1 "
                "(e.g. https://<resource>.cognitiveservices.azure.com/openai/v1). "
                "Put the deployment name in Model.",
    },
    "anthropic": {
        "label": "Anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "wire": "openai_compatible",
        "suggested": ["claude-sonnet-4-5", "claude-opus-4-1"],
        "key_hint": "sk-ant-…",
    },
    # GOOGLE, THROUGH GEMINI'S OWN OpenAI-COMPATIBLE SURFACE.
    #
    # Google publishes `/v1beta/openai/` alongside its native API, speaking the
    # same `/chat/completions` wire as everything else here — so this needs no
    # second client and no branch in `model/client.py`, which is the entire
    # reason that module can say "the wire is OpenAI's".
    #
    # `google` and not `gemini`, because the column's CHECK constraint already
    # sanctions `google` (and `vertex` beside it). Inventing a key the database
    # rejects would turn a registration into a constraint violation at INSERT,
    # after the key had already reached the vault — so the provider list is
    # written to match the schema rather than the marketing name.
    #
    # Gemini via this surface is NOT identical to the native API: it does not
    # accept Google's own `safetySettings`, and its token accounting is reported
    # in OpenAI's shape. Both are fine for how this platform uses a model, and
    # both are worth knowing before somebody debugs a difference.
    "google": {
        "label": "Google (AI Studio)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "wire": "openai",
        "suggested": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "key_hint": "AIza…",
        "note": (
            "Uses Gemini's OpenAI-compatible endpoint, so the key is an "
            "AI Studio API key rather than a Google Cloud service account. "
            "For Vertex AI with IAM, register that separately."
        ),
    },
    # VERTEX, over its OpenAI-compatible surface, same reasoning as `google`
    # above: one wire, no second client. The base URL is per-project so the
    # customer supplies it; the key is an express-mode API key — IAM service
    # accounts are not a thing an API-key field can carry honestly.
    "vertex": {
        "label": "Google (Vertex AI)",
        "base_url": None,
        "wire": "openai",
        "suggested": ["google/gemini-2.5-flash", "google/gemini-2.5-pro"],
        "key_hint": "Vertex express-mode API key",
        "note": (
            "Base URL is your project's OpenAI-compatible endpoint: "
            "https://{region}-aiplatform.googleapis.com/v1beta1/projects/"
            "{project}/locations/{region}/endpoints/openapi. "
            "IAM-based auth is not supported here — use an express-mode key."
        ),
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "wire": "openai",
        "suggested": ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"],
        "key_hint": "gsk_…",
    },
    # ONE KEY, MANY VENDORS' MODELS, AND A FREE TIER TO TRY THEM ON.
    #
    # OpenRouter fronts most vendors behind a single OpenAI-wire endpoint, so
    # it needs no second client here for the same reason Groq and Gemini do
    # not. Two things make it worth a first-class entry rather than `custom`:
    # it has ONE real base URL, so this can default it, and it serves
    # `/embeddings` as well as `/chat/completions` -- Groq, the nearest
    # analogue, serves only chat.
    #
    # The suggestions are the FREE models. `:free` is part of the model id
    # rather than a property of the account, so trying this provider costs
    # nothing and a first registration should not need a balance. They are
    # suggestions and not a whitelist -- any id from `/models` works.
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "wire": "openai",
        # SUGGESTED, AND VERIFIED AGAINST THE LIVE API.
        #
        # Both of these were measured working: the chat model answered 6/6
        # requests, the embedding model returned 2048-dimension vectors for a
        # single string and for a batch.
        #
        # An earlier revision of this list replaced them, on the strength of
        # three consecutive 404s from the chat model. That was a real
        # observation and the wrong conclusion: OpenRouter reports ONE endpoint
        # for it, from Nvidia, with `status: 0`, and the vendor comes and goes.
        # The model is fine; the route behind it flaps. `OpenRouterProvider`
        # now rides that out -- see `_is_transient_upstream` -- so the entry a
        # person picks first is the one the vendor documents.
        #
        # The embedding model needs no special handling any more either, but it
        # did: `OpenAIEmbeddings` posts token-id arrays and base64 by default
        # and Nvidia accepts neither, which looked exactly like a broken model.
        #
        # The free tier ROTATES. These are a starting point, not a whitelist:
        # any id from `/models` is accepted, and `list_models` sorts `:free`
        # first so the current ones are easy to find.
        "suggested": [
            "nvidia/nemotron-3-ultra-550b-a55b:free",
            "nvidia/nemotron-3-embed-1b:free",
        ],
        "key_hint": "sk-or-v1-…",
        "note": (
            "One key across many vendors. Model ids are namespaced "
            "(`vendor/model`), and an id ending `:free` uses the free tier — "
            "free models are rate-limited and rotate. Serves embeddings as "
            "well as chat, though embedding models are not returned by the "
            "model listing and must be typed in."
        ),
    },
    # `custom`, NOT `openai_compatible`. The shared table's provider CHECK
    # sanctions `custom` and never sanctioned `openai_compatible` — the old
    # key passed every screen and failed at INSERT, after the API key had
    # already reached the vault. Same option, the schema's own name for it,
    # and the same name Agent Fabric's dialog uses.
    "custom": {
        "label": "Custom Model",
        "base_url": None,
        "wire": "openai",
        "suggested": [],
        "key_hint": "provider key",
        "note": "vLLM, Ollama, Together, LM Studio — anything serving /v1/chat/completions.",
    },
}

#: Where models are used. Each names a job, not a capability, so a slot can be
#: repointed without anyone reasoning about what the job needs.
#: Two vocabularies live on a slot, and conflating them made every slot
#: unbindable through this route:
#:
#:   `workload`       what the model must be ABLE to do -- reasoning, chat,
#:                    embedding. Used to check a registration is suitable.
#:   `workload_class` what the slot degrades AS under load -- authoring,
#:                    evaluation, maintenance, consumption. This is the column's
#:                    CHECK vocabulary, and writing `reasoning` into it raised a
#:                    constraint violation on every bind.
#:
#: They are different questions with different answers, so they are different
#: keys. A slot that authors meaning degrades before one that serves a live
#: consumer, regardless of which of them needs the cleverer model.
TASK_SLOTS: dict[str, dict[str, Any]] = {
    "autopilot.plan": {
        "label": "Autopilot — drafting a composition plan",
        "workload": "reasoning",
        "workload_class": "authoring",
        "degrades_to": "A deterministic plan derived from the discovered schema.",
    },
    "autopilot.chat": {
        "label": "Autopilot — conversation",
        "workload": "chat",
        "workload_class": "authoring",
        "degrades_to": "Scripted replies that state what the Autopilot can do.",
    },
    "graph.induct": {
        "label": "Graph — inducing concepts from documents",
        "workload": "reasoning",
        "workload_class": "authoring",
        "degrades_to": "Schema induction only. Documents contribute passages but "
                       "propose no concepts.",
    },
    "atlas.summarise": {
        "label": "Atlas — drafting descriptions and summaries",
        "workload": "chat",
        "workload_class": "authoring",
        "degrades_to": "The field stays empty rather than being filled with a guess.",
    },
    "retrieval.answer": {
        "label": "Copilot — synthesising an answer",
        "workload": "reasoning",
        "workload_class": "consumption",
        "degrades_to": "The governed context package is returned without prose synthesis.",
    },
    "retrieval.sql": {
        "label": "Copilot â€” planning governed read-only SQL",
        "workload": "reasoning",
        "workload_class": "consumption",
        "degrades_to": (
            "No database query is run. The answer is limited to retrieved "
            "governing material and says that live facts were unavailable."
        ),
    },
    "eval.judge": {
        "label": "Evaluation — grading a release candidate",
        "workload": "reasoning",
        "workload_class": "evaluation",
        "degrades_to": "Evaluation cannot run; the release gate reports ERRORED, never PASS.",
        "carve_out": True,
    },
    # The one model call that was previously ungoverned.
    #
    # Embedding had no slot, so there was no allowlist, no ledger entry, and no
    # way to change the model without a deploy — while it is the model whose
    # output is *stored*, not merely returned. Two properties follow from that
    # and are unlike every other slot:
    #
    #   · **Swapping it invalidates existing vectors.** Two models do not share
    #     a vector space, so a mixed table returns nonsense ranked confidently.
    #     `dimensions` is recorded per registration and per row, and a swap must
    #     re-embed rather than proceed.
    #   · **It degrades to something that works.** Lexical seeding is a genuine
    #     fallback, not a stub, so an unbound slot is a quality loss rather than
    #     an outage — which is why the honest wording matters here.
    "index.embed": {
        "label": "Indexing — embedding concepts and passages",
        "workload": "embedding",
        "workload_class": "maintenance",
        "degrades_to": (
            "Lexical seeding only. Retrieval still works and still cites, but a "
            "question phrased in different words from the concept will not find it."
        ),
    },
}


def _one(scoped: TenantSession, sql: str, **params: Any):
    return scoped.session.execute(sqltext(sql), params).first()


@router.get("/catalogue/providers", dependencies=[Depends(get_principal)])
def list_providers() -> dict[str, Any]:
    # F15 · AUTHENTICATED, THOUGH IT READS NOTHING. This served a static
    # registry with no dependency of any kind, so it answered anyone who
    # could reach the port. Not a data leak -- there is no tenant data here
    # -- but it discloses which model providers a deployment supports, which is
    # free reconnaissance. Only signed-in screens ever ask for it, so
    # requiring a principal costs nothing and closes the disclosure.
    """What can be registered, and what each provider needs."""
    return {
        "providers": [{"id": k, **v} for k, v in PROVIDERS.items()],
        "task_slots": [{"key": k, **v} for k, v in TASK_SLOTS.items()],
        "note": (
            "Every slot has a documented degradation. Nothing in the platform hard-requires a "
            "model — a flow that becomes undemonstrable when a key expires is not a product."
        ),
    }


@router.get("/catalogue/providers/{provider}/models",
            dependencies=[Depends(get_principal)])
def list_provider_models(
    provider: str,
    free_only: bool = False,
    limit: int = 400,
) -> dict[str, Any]:
    """What this provider currently serves, so the model box can suggest.

    A CATALOGUE, NOT A GUARANTEE, and the difference is why this never becomes
    a closed dropdown:

      * an id can be listed and still refuse -- measured on
        `nvidia/nemotron-3-ultra-550b-a55b:free`, which is listed, free, and
        answered 404 three times before answering six;
      * an id can be absent and still work -- OpenRouter's `/models` returns
        388 chat models and NOT ONE embedding model, while `/embeddings`
        happily serves them.

    So the caller shows these as suggestions beside a field somebody can still
    type into. A hard dropdown built from this list would make registering an
    embedding model impossible.

    NO KEY IS SENT AND NONE IS NEEDED. `/models` is public on every provider
    here, which is what lets the box fill in before anyone has pasted a
    credential -- the point at which a person is actually choosing a model.
    Nothing is stored.
    """
    prov = PROVIDERS.get(provider)
    if prov is None:
        raise not_found(
            message=f"{provider!r} is not a supported provider.",
            reason_code="PROVIDER_NOT_FOUND",
            remediation=f"Choose one of: {', '.join(PROVIDERS)}.",
        )
    base = prov.get("base_url")
    if not base:
        # Azure, Vertex and `custom` are per-deployment: there is no endpoint to
        # ask until the operator supplies one. An empty list with a reason beats
        # a 500, and beats pretending the provider has no models.
        return {"provider": provider, "models": [], "free_only": free_only,
                "note": "This provider's endpoint is per-deployment, so its "
                        "catalogue cannot be listed before the base URL is given."}

    import urllib.error  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    url = f"{str(base).rstrip('/')}/models"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as response:  # noqa: S310
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        # BEST EFFORT, ALWAYS. This feeds a convenience on a form; a provider
        # that will not answer must not stop somebody registering a model they
        # already know the name of.
        logging.getLogger(__name__).info(
            "model listing unavailable for %s: %s", provider, exc)
        return {"provider": provider, "models": [], "free_only": free_only,
                "note": f"Could not read this provider's catalogue: {exc}"}

    ids = [str(m.get("id")) for m in (payload.get("data") or []) if m.get("id")]
    free = [m for m in ids if m.endswith(":free")]
    if free_only:
        ids = free
    # `:free` first, then alphabetical -- somebody browsing a provider with a
    # free tier is usually looking for something they can try immediately.
    ids = sorted(set(ids), key=lambda m: (not m.endswith(":free"), m))
    return {
        "provider": provider,
        "models": ids[:max(1, limit)],
        "free_count": len(free),
        "total": len(set(ids)),
        "free_only": free_only,
        "truncated": len(ids) > limit,
    }


@router.get("/catalogue/models")
def list_models(scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Registered models and the slots bound to them.

    The API key is **never returned** — only whether one is present and when it
    was last rotated. There is no reveal endpoint here for the same reason there
    isn't one for a database password.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT m.id, m.key, m.name, m.provider, m.model_name, m.base_url,
                   m.status, m.credential_ref IS NOT NULL AS has_key,
                   m.credential_rotated_at, m.capabilities, m.last_tested_at,
                   m.last_test_ok, m.last_test_detail,
                   -- `products` is SELECTED, and leaving it out was not
                   -- harmless. The catalogue table falls back to "both
                   -- products" when a row carries no targeting, because rows
                   -- written before the column existed are genuinely offered
                   -- to both. A row that HAS targeting and does not send it is
                   -- indistinguishable from one that has none, so every model
                   -- registered for Helix alone was displayed as also being in
                   -- Agent Fabric -- the page contradicting the choice the
                   -- person had just made on the form beside it.
                   m.products, m.model_type,
                   -- THEIRS: newest-first needs the timestamp selected.
                   m.created_at,
                   -- OURS, STRAIGHT FROM THE BASE TABLE, because `helix_models`
                   -- does not expose these and widening a view is a migration
                   -- for fields no table cell renders. The EDIT dialog needs
                   -- them to prefill — a form that opens with empty boxes over
                   -- a configured model invites somebody to save the blanks
                   -- back. The join is on the view's own row, so RLS still
                   -- decides which rows are visible.
                   r.visibility_scope, r.environments, r.is_active,
                   r.rate_limit_rpm, r.rate_limit_tpm, r.default_params
            FROM helix_models m
            JOIN platform_model_registry r ON r.id = m.id
            -- NEWEST FIRST. Alphabetical order put a model somebody had just
            -- registered wherever its name happened to fall, so the one row a
            -- person came to this page to confirm was the one they had to hunt
            -- for. `id` breaks the tie so the order is stable across reloads
            -- when two rows share a timestamp.
            ORDER BY m.created_at DESC NULLS LAST, m.id DESC
            """
        )
    ).all()

    slots = scoped.session.execute(
        sqltext(
            "SELECT slot_key, model_family, workload_class, fallback_order "
            "FROM helix_task_slot_mappings ORDER BY slot_key, fallback_order"
        )
    ).all()

    by_slot: dict[str, list[dict[str, Any]]] = {}
    for s in slots:
        by_slot.setdefault(s.slot_key, []).append(
            {"model": s.model_family, "workload": s.workload_class, "order": s.fallback_order}
        )

    return {
        "models": [
            {
                "id": str(r.id),
                "key": r.key,
                "name": r.name,
                "provider": r.provider,
                "model_name": r.model_name,
                "base_url": r.base_url,
                "status": r.status,
                "has_key": r.has_key,
                "key_rotated_at": r.credential_rotated_at.isoformat() if r.credential_rotated_at else None,
                "capabilities": r.capabilities or {},
                "last_tested_at": r.last_tested_at.isoformat() if r.last_tested_at else None,
                "last_test_ok": r.last_test_ok,
                "last_test_detail": r.last_test_detail,
                # Passed through UNCHANGED, `NULL` included. `NULL` means
                # "every product" -- it is what `helix_models` itself
                # treats as visible-to-Helix -- and coercing it to
                # ["helix"] here would state the opposite of what the
                # row means. The table renders an absent value as both.
                "products": r.products,
                # What the edit dialog prefills from. `default_params` is
                # flattened because the form has a box per value, not a JSON
                # editor.
                "model_type": r.model_type,
                "visibility_scope": r.visibility_scope,
                "environments": r.environments,
                "is_active": r.is_active,
                "rate_limit_rpm": r.rate_limit_rpm,
                "rate_limit_tpm": r.rate_limit_tpm,
                "temperature": (r.default_params or {}).get("temperature"),
                "max_output_tokens": (r.default_params or {}).get("max_output_tokens"),
                # What the Created column and its filter read.
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
        "slots": [
            {"key": k, **TASK_SLOTS.get(k, {}), "bindings": by_slot.get(k, [])}
            for k in TASK_SLOTS
        ],
        "unbound_slots": [k for k in TASK_SLOTS if k not in by_slot],
    }


class ModelIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    provider: str
    #: The provider's own identifier — `gpt-4o`, `claude-sonnet-4-5`.
    model_name: str = Field(min_length=1)
    #: Required for `azure_openai` and `openai_compatible`; defaulted otherwise.
    base_url: str | None = None
    #: Held only long enough to reach the vault. Never stored on the row and
    #: never returned by any endpoint.
    api_key: str | None = None
    #: Which products this model appears in: `helix`, `agentfabric`, or both.
    #:
    #: The registry is shared, so registering a model is no longer the same act
    #: as offering it to a product. Defaulting to Helix alone means a model
    #: onboarded here cannot appear in Agent Fabric's picker until somebody says
    #: so -- the safe direction, because the reverse silently widens who may
    #: send context to a provider.
    products: list[str] = Field(default_factory=lambda: ["helix"])
    #: `llm` or `embedding`. Inferred from the model name when unset, which is
    #: right often enough to be worth doing and wrong rarely enough to override.
    model_type: str | None = None
    # WHAT AN ADMIN DECIDES DIRECTLY, and what a Creator asks for. The two
    # doors take the same fields deliberately: a model onboarded by an admin
    # and one approved from a request are the same row, and a form that
    # collects less produces a row that says less for no reason a reader
    # could name. Every one is optional here and defaulted, so an older
    # caller sending only the original five still registers.
    #: `uat`, `prod`, or both.
    environments: list[str] = Field(default_factory=lambda: ["uat"])
    #: `private` · `workspace`/`department` · `organization`. Applies to BOTH
    #: products — it is one column on the one shared row, which is why a
    #: workspace-scoped model registered here is department-scoped in Agent
    #: Fabric without anything being copied.
    visibility_scope: str = "private"
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int | None = Field(default=None, ge=1)
    rate_limit_rpm: int | None = Field(default=None, ge=1)
    rate_limit_tpm: int | None = Field(default=None, ge=1)


class ModelPatch(BaseModel):
    """What an admin may change after the fact. Every field optional.

    "Optional" here means *absent*, not *null* — `rate_limit_rpm: None` is a
    caller clearing the limit and must be told apart from a caller who did not
    mention it. `model_fields_set` is the only thing that knows the difference,
    so the handler reads that rather than testing for None, and a field nobody
    sent is never written.

    `api_key` is the exception that proves it: an edit form cannot show the
    stored key, so it posts a blank box meaning "unchanged". A blank string is
    therefore ignored on purpose, and only a non-empty one reaches the vault.
    """

    name: str | None = Field(default=None, min_length=2, max_length=120)
    provider: str | None = None
    model_name: str | None = Field(default=None, min_length=1)
    base_url: str | None = None
    api_key: str | None = None
    products: list[str] | None = None
    model_type: str | None = None
    environments: list[str] | None = None
    visibility_scope: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int | None = Field(default=None, ge=1)
    rate_limit_rpm: int | None = Field(default=None, ge=1)
    rate_limit_tpm: int | None = Field(default=None, ge=1)
    is_active: bool | None = None


def _shared_api_key_ref(scoped, key: str, body, credential_ref: str | None) -> str | None:
    """The Azure secret name model-service should read, or `None`.

    Written only when the model is actually offered to Agent Fabric. A model
    registered for Helix alone has no business putting a second copy of its key
    in the vault, and doing it anyway would leave secrets behind for products
    that were never given the model.
    """
    from ..connect import vault  # noqa: PLC0415

    if "agentfabric" not in (body.products or []):
        return None

    material = body.api_key
    if not material:
        # THE KEY IS NOT ALWAYS RE-TYPED, and requiring it to be was a hole.
        #
        # Sharing an already-registered model with Agent Fabric is an edit to
        # an existing row: the person ticks Agent Fabric and saves, and the
        # form does not ask again for a key it already holds. `body.api_key` is
        # then empty and the earlier version returned None here -- so the model
        # appeared in Agent Fabric's picker with no key and failed at the first
        # inference, which is the failure this helper exists to prevent.
        #
        # The material is already in the vault under this model's own
        # credential; read it back rather than demanding it again.
        existing = scoped.session.execute(
            sqltext("SELECT credential_ref FROM helix_models WHERE key = :k"),
            {"k": key},
        ).first()
        ref = (existing.credential_ref if existing else None) or credential_ref
        if ref:
            try:
                material = (vault.get(scoped, ref) or {}).get("api_key")
            except Exception:  # noqa: BLE001
                # A credential that cannot be read is not a registration
                # failure -- the Helix side of this model still works. Return
                # None and let `has_api_key: false` say so on the other side.
                material = None

    if not material:
        return None
    return vault.put_plain(
        scoped, name=f"platform-model-{key}-apikey", value=material
    )


def _register_row(
    scoped: TenantSession,
    body: "ModelIn",
    *,
    environment: str = "uat",
    visibility: str = "private",
    approval_status: str = "approved",
    status: str = "proposed",
    is_active: bool = False,
):
    """The shared write both doors use.

    Direct registration (an admin's act) and a Creator's request differ ONLY
    in the approval columns; everything else — provider validation, the vault
    write, the shared-registry insert — must stay one code path or the two
    doors drift into disagreeing about what a valid registration is.
    """
    from ..connect import vault
    from ..errors import invalid_action

    provider = PROVIDERS.get(body.provider)
    if provider is None:
        raise invalid_action(
            message=f"{body.provider!r} is not a supported provider.",
            details={"given": body.provider, "allowed": list(PROVIDERS)},
        )

    base_url = body.base_url or provider["base_url"]
    if not base_url:
        raise invalid_action(
            message=f"{provider['label']} requires an explicit base URL.",
            details={"provider": body.provider, "hint": provider.get("note")},
        )

    key = "".join(ch if ch.isalnum() else "_" for ch in body.name.lower())[:60]
    credential_ref = None
    if body.api_key:
        credential_ref = vault.put(
            scoped, scope=f"model:{key}", material={"api_key": body.api_key}
        )

    row = _one(
        scoped,
        """
        -- THE SHARED REGISTRY, not a Helix-owned table.
        --
        -- Both products register models into `platform_model_registry` now;
        -- Helix READS through the `helix_models` view, which also applies the
        -- `show_in` product filter. Writing here rather than through the view is
        -- deliberate: a writable view would put a second writer with different
        -- validation on the shared table, which is how the two products come to
        -- disagree about what a valid registration is.
        --
        -- `show_in` is stamped from the caller's choice; a registration made in
        -- Helix that did not say defaults to Helix alone, because putting a
        -- model into Agent Fabric's picker is that product owner's decision.
        INSERT INTO platform_model_registry
            (org_id, helix_key, display_name, provider, model_name, base_url, wire,
             credential_ref, credential_rotated_at, capabilities, status, registered_by,
             model_family, model_id, provider_snapshot_id, region,
             data_retention_class, data_class, is_active, products, model_type,
             -- AGENT FABRIC'S COLUMNS, WRITTEN BY HELIX ON PURPOSE.
             --
             -- Helix has no concept of an environment, a visibility scope or an
             -- approval state, and the shared table does not require them at the
             -- database level -- so leaving them NULL raised nothing here and
             -- blanked Agent Fabric's Model Registry page, whose route re-reads
             -- these rows from the database and validates them against a schema
             -- where all three are `str`. One NULL row failed the whole
             -- response: five models rendered as zero.
             --
             -- A table shared by two products has a contract wider than either
             -- product's own reader, and "the column is nullable" is a fact
             -- about the database rather than about everyone reading it.
             environment, visibility_scope, approval_status, api_key_secret_ref)
        VALUES (helix_current_org(), :key, :name, :prov, :model, :url, :wire,
                -- `:cref` is referenced EXACTLY ONCE. Using it twice — in the
                -- column position and again inside a CASE — made PostgreSQL
                -- deduce two different types for one parameter and refuse the
                -- statement outright, so registering a model failed on every
                -- path. Casting both occurrences would also work; a separate
                -- boolean is clearer and keeps the timestamp on SERVER time,
                -- which matters for a rotation record.
                :cref, CASE WHEN :has_cred THEN now() ELSE NULL END,
                -- 'proposed', NOT Helix's 'registered'.
                --
                -- The shared table constrains status to
                -- proposed/approved/active/deprecated/decommissioned, and
                -- 'registered' -- the word Helix's own table used -- is not in
                -- that set, so every registration failed the check. Carrying a
                -- literal across a table move is the easy half of the move to
                -- get wrong: the column name matched, the vocabulary did not.
                --
                -- 'proposed' is the honest mapping. A model that has been
                -- entered but never reached is not active, and `helix_models`
                -- reports exactly that: the view calls a row active only when
                -- `status = 'active' AND is_active`, so a fresh registration
                -- shows as inactive until the test endpoint proves it answers.
                --
                -- (That sentence originally named the endpoint as `<colon>test`,
                -- which SQLAlchemy parsed as a BIND PARAMETER -- inside a `--`
                -- comment -- and the statement then failed with "A value is
                -- required for bind parameter 'test'". `text()` scans the whole
                -- string; comments are not excluded from it.)
                CAST(:caps AS jsonb), :status, :by,
                -- `:model_id`, NOT a second use of `:model`.
                --
                -- `model_name` and `model_id` are different columns with
                -- different declared types, so binding one parameter into both
                -- makes PostgreSQL deduce two types for it and refuse the whole
                -- statement: "inconsistent types deduced for parameter $4,
                -- text versus character varying". Registering any model failed.
                --
                -- This is the SAME shape as the `:cref` defect above, which is
                -- why the statement already carries a comment about it -- and
                -- the conformance test written for that one did not catch this
                -- one, because it only looks for a parameter that is null-tested
                -- AND bound elsewhere. Here there is no null test at all.
                -- `provider_snapshot_id` CARRIES THE HELIX KEY, and it has to.
                --
                -- The shared table is unique on
                -- (org_id, provider, model_id, provider_snapshot_id, region):
                -- one registration per model per organisation. Helix's own
                -- semantics are looser -- the same provider model may be
                -- registered twice under different keys, which is how you hold
                -- two OpenAI accounts with different quotas -- so a second
                -- `gpt-5.4-mini` collided on that natural key and the
                -- registration failed.
                --
                -- `provider_snapshot_id` is the column that exists to tell two
                -- deployments of one model apart, so the Helix key goes there.
                -- `model_id` stays the provider's own identifier, which is what
                -- it means. Both facts kept, neither overloaded.
                'unspecified', :model_id, :snapshot,
                'unspecified', 'standard', 'operational_metadata', :is_active,
                CAST(:products AS json), :model_type,
                -- Agent Fabric's vocabulary. Direct registration by an
                -- admin keeps the declared defaults ('uat', 'private',
                -- 'approved'); a Creator's REQUEST arrives 'pending' and is
                -- decided at gate 5 (HELIX_MAKER_CHECKER.md §6.5).
                :environment, :visibility, :approval_status,
                -- THE SAME AZURE SECRET, POINTED AT FROM BOTH SIDES.
                --
                -- Helix resolves `credential_ref` through
                -- `helix_connection_credentials`; the platform's model-service
                -- reads an Azure secret name straight out of
                -- `api_key_secret_ref` and knows nothing about that table. Left
                -- NULL, a model offered to Agent Fabric appeared in its picker
                -- with `has_api_key: false` and failed at the first inference.
                --
                -- Both products now read one vault, so this points at the SAME
                -- secret rather than copying the material into a second one:
                -- one key, one place, two references. NULL when the credential
                -- is wrapped locally instead -- the honest answer, because the
                -- material is then in Postgres where Agent Fabric cannot reach
                -- it, and a name that resolves to nothing would move the failure
                -- from registration to the first call.
                :kv_name)
        -- THE PREDICATE IS REQUIRED, because the index is PARTIAL.
        --
        -- Migration 0039 creates `uq_platform_model_registry_helix_key` as
        -- `(org_id, helix_key) WHERE helix_key IS NOT NULL` -- partial, so that
        -- the many Agent Fabric rows with no Helix key do not collide on NULL.
        -- PostgreSQL will only match an ON CONFLICT target to a partial index
        -- when the statement repeats that index's predicate, and without it
        -- refuses outright: "there is no unique or exclusion constraint matching
        -- the ON CONFLICT specification". Every model registration failed.
        ON CONFLICT (org_id, helix_key) WHERE helix_key IS NOT NULL
        DO UPDATE SET display_name = EXCLUDED.display_name,
                      model_name = EXCLUDED.model_name,
                      base_url = EXCLUDED.base_url,
                      products = EXCLUDED.products,
                      model_type = EXCLUDED.model_type,
                      credential_ref = COALESCE(EXCLUDED.credential_ref,
                                                platform_model_registry.credential_ref),
                      credential_rotated_at = CASE
                          WHEN EXCLUDED.credential_ref IS NOT NULL THEN now()
                          ELSE platform_model_registry.credential_rotated_at END,
                      -- WRITTEN ON UPDATE TOO, and it was not.
                      --
                      -- Every column above is refreshed on conflict and this
                      -- one was left out, so a model that already existed
                      -- could never acquire a key reference: ticking Agent
                      -- Fabric on it rewrote `products` and left
                      -- `api_key_secret_ref` NULL forever. The row then said
                      -- it was available in Agent Fabric and had no key there,
                      -- and no amount of re-registering changed it.
                      --
                      -- COALESCE so a registration that legitimately produces
                      -- no reference -- Helix-only, or a locally wrapped
                      -- credential -- does not erase a good one already there.
                      api_key_secret_ref = COALESCE(
                          EXCLUDED.api_key_secret_ref,
                          platform_model_registry.api_key_secret_ref),
                      updated_at = now()
        RETURNING id, helix_key AS key, display_name AS name, provider,
                  model_name, base_url, status
        """,
        key=key,
        name=body.name,
        prov=body.provider,
        model=body.model_name,
        # Bound separately so one parameter is never read in two type contexts.
        # `model_id` and `snapshot` both derive from other fields and both could
        # have reused an existing parameter; each gets its own because two
        # columns deducing two types from one parameter is what broke this
        # statement twice already.
        model_id=body.model_name or "unspecified",
        snapshot=key,
        kv_name=_shared_api_key_ref(scoped, key, body, credential_ref),
        url=base_url,
        wire=provider["wire"],
        cref=credential_ref,
        has_cred=credential_ref is not None,
        caps=json.dumps({"wire": provider["wire"]}),
        by=scoped.principal.user_id,
        environment=environment,
        visibility=visibility,
        approval_status=approval_status,
        status=status,
        is_active=is_active,
        products=json.dumps(
            sorted({s for s in body.products if s in ("helix", "agentfabric")})
            or ["helix"]
        ),
        model_type=(
            body.model_type
            or ("embedding" if "embed" in body.model_name.lower() else "llm")
        ),
    )
    return row, credential_ref, base_url


@router.post("/catalogue/models", status_code=201, dependencies=[Depends(requires("model.manage"))])
def register_model(
    body: ModelIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Register a model endpoint. **A vendor decision, recorded as one.**

    THE ADMIN'S DOOR. It takes the same fields as the Creator's request and
    lands the model live rather than pending — the tier is what differs, not
    the description. Tenancy applies to both products because it is one row:
    a workspace-scoped model registered here is department-scoped in Agent
    Fabric, with nothing copied and nothing to keep in step.
    """
    from .. import ledger
    from ..errors import invalid_action

    visibility = _normalise_visibility(body.visibility_scope)
    if visibility not in ("private", "department", "organization"):
        raise invalid_action(
            message="Visibility must be private, workspace or organization.",
            details={"given": body.visibility_scope},
        )
    envs = sorted({str(e).lower() for e in (body.environments or [])} & {"uat", "prod"}) or ["uat"]

    # An admin registers what they may already govern, so the model is scoped
    # to where they act. `organization` is governed at the org and carries no
    # unit; anything narrower carries the one they are bound to.
    scope_path = _requester_scope(scoped)
    dept_id = None if visibility == "organization" else _unit_id_at(scoped, scope_path)

    # LIVE IF IT ANSWERS. The dialog already requires a passing connection
    # test before Register, and the same probe runs here because a server
    # cannot take the client's word for it. A model that answers is `active`
    # on save -- it used to land `proposed`/inactive and only become usable
    # when somebody pressed Test, which made the mandatory test look like it
    # had done nothing.
    #
    # A FAILING PROBE STILL REGISTERS, and says why. Refusing outright would
    # be the wrong trade: the row is a vendor decision worth keeping, an
    # endpoint can be unreachable for a minute, and `last_test_detail` carries
    # the provider's own words for whoever fixes it.
    check = _probe_connection(
        provider=body.provider, model_name=body.model_name,
        base_url=body.base_url, api_key=body.api_key)
    answered = bool(check.get("ok"))

    row, credential_ref, base_url = _register_row(
        scoped, body,
        environment=envs[0],
        visibility=visibility,
        # Registered by somebody who may decide: approved on arrival, which is
        # what "the admin registers directly" means.
        approval_status="approved",
        status="active" if answered else "proposed",
        is_active=answered,
    )
    _apply_model_details(scoped, row.id, body, dept_id=dept_id)

    # The probe's own verdict on the row, so the catalogue's Status column and
    # the Test button agree without a second call.
    scoped.session.execute(
        sqltext(
            "UPDATE platform_model_registry "
            "   SET last_tested_at = now(), last_test_ok = :ok, "
            "       last_test_detail = :detail "
            " WHERE id = :m"
        ),
        {"m": row.id, "ok": answered, "detail": str(check.get("detail") or "")[:500]},
    )

    ledger.write(
        scoped,
        event_type="model.registered",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="model_registration",
        subject_id=row.id,
        payload={
            "provider": body.provider,
            "model_name": body.model_name,
            "base_url": base_url,
            "key_supplied": bool(body.api_key),
        },
    )
    scoped.session.commit()

    return {
        "id": str(row.id),
        "key": row.key,
        "name": row.name,
        "provider": row.provider,
        "model_name": row.model_name,
        "base_url": row.base_url,
        "status": "active" if answered else "proposed",
        "has_key": credential_ref is not None,
        "reachable": answered,
        "detail": check.get("detail"),
        "next": (
            "Registered and live."
            if answered
            else "Registered, but the endpoint did not answer — it stays inactive "
                 "until it does. Fix the configuration and press Test."
        ),
    }


@router.post("/catalogue/models/{model_id}:test", dependencies=[Depends(requires("model.manage"))])
def test_model(model_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Actually call the endpoint. Registration is a claim; this is the check."""
    from ..connect import vault
    from ..model import client as model_client

    row = _one(
        scoped,
        "SELECT id, key, name, provider, model_name, base_url, wire, credential_ref "
        "FROM helix_models WHERE id = :m",
        m=model_id,
    )
    if row is None:
        raise not_found(message="No such model registration.")

    api_key = vault.model_api_key(scoped, row.credential_ref, row.id)

    # THE PROVIDER'S ENDPOINT WHEN THE ROW CARRIES NONE.
    #
    # Agent Fabric's dialog does not ask for a base URL — the provider implies
    # it there — so every model onboarded in that product reaches this table
    # with `base_url` NULL, and Helix had nothing to call. `PROVIDERS` already
    # holds the same endpoint Agent Fabric would have used, so read it from
    # there rather than making the two products disagree about where Groq is.
    # `custom` and `vertex` legitimately have no default; those fall through to
    # the probe's own "no endpoint" answer.
    base_url = row.base_url or (PROVIDERS.get(row.provider) or {}).get("base_url")

    result = model_client.probe(
        base_url=base_url, api_key=api_key, model_name=row.model_name
    )

    scoped.session.execute(
        sqltext(
            """
            UPDATE platform_model_registry
               SET last_tested_at = now(), last_test_ok = :ok, last_test_detail = :detail,
                   -- 'proposed' ON FAILURE, NOT 'unreachable'.
                   --
                   -- The shared table constrains status to
                   -- proposed/approved/active/deprecated/decommissioned, and
                   -- 'unreachable' is not in that set — so a model whose test
                   -- FAILED violated the check and the whole request came back
                   -- as `internal.unhandled`. Entering a wrong key produced a
                   -- platform defect rather than "the key was rejected", and
                   -- the reason the provider actually gave was thrown away with
                   -- the transaction.
                   --
                   -- This is the same defect the registration statement above
                   -- already documents for 'registered': a status literal
                   -- carried across the table move that the new vocabulary does
                   -- not contain. The column name matched; the vocabulary did
                   -- not. It survived here because nothing exercises the
                   -- FAILURE path until somebody's first test fails.
                   --
                   -- A TEST NEVER DEMOTES. It used to: a failed probe wrote
                   -- `proposed`, so pressing Test on a model a Workspace Admin
                   -- had APPROVED silently un-approved it. That is a hole
                   -- straight through gate 5 — this route is guarded by
                   -- `model.manage`, which a Creator holds, so the maker could
                   -- undo the checker's decision by pressing a button that
                   -- failed. A transient network blip did the same thing.
                   --
                   -- The failure is not lost: `last_test_ok` and
                   -- `last_test_detail` carry it, the row keeps the state its
                   -- approval gave it, and the screen shows both.
                   --
                   -- PROMOTION IS ALLOWED, AND ONLY IN ONE DIRECTION:
                   -- `proposed` -> `active`, and only for a model that is
                   -- already `approved`. That is the repair path — an admin
                   -- registers a model, the key is wrong so it lands
                   -- `proposed`, they fix the key and press Test. A model
                   -- still awaiting a decision carries `approval_status =
                   -- 'pending'` and is left alone, so Test cannot be used to
                   -- skip the queue. `deprecated` and `decommissioned` are
                   -- untouched for the same reason they are everywhere else.
                   status = CASE
                       WHEN :ok AND status = 'proposed'
                            AND approval_status = 'approved' THEN 'active'
                       ELSE status END,
                   -- Kept in step with `status`, because the shared table has
                   -- both and Agent Fabric's readers filter on `is_active`
                   -- while Helix's filter on `status`.
                   is_active = CASE
                       WHEN :ok AND status = 'proposed'
                            AND approval_status = 'approved' THEN true
                       ELSE is_active END,
                   updated_at = now()
             WHERE id = :m
            """
        ),
        {"m": model_id, "ok": result["ok"], "detail": result["detail"][:500]},
    )
    scoped.session.commit()
    return {"model": row.name, **result}


class SlotIn(BaseModel):
    model_key: str
    fallback_order: int = 0


@router.put("/catalogue/slots/{slot_key}", dependencies=[Depends(requires("model.manage"))])
def bind_slot(
    slot_key: str, body: SlotIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Bind a task slot to a model.

    **The judge carve-out applies here.** A caller who may request a promotion
    may not repoint `eval.judge` — otherwise the person shipping a change can
    quietly choose the model that grades it. The check covers fallbacks as well
    as the primary, because the fallback is precisely what runs when the primary
    is unavailable.
    """
    from .. import ledger
    from ..errors import invalid_action
    from ..errors_release import judge_carveout

    if slot_key not in TASK_SLOTS:
        raise invalid_action(
            message=f"{slot_key!r} is not a task slot.",
            details={"allowed": list(TASK_SLOTS)},
        )

    if TASK_SLOTS[slot_key].get("carve_out"):
        role = getattr(scoped.principal, "_dev_role", "creator")
        # `domain_admin` WAS IN THIS TUPLE AND IS GONE -- D2. The control
        # plane has no such role, so the branch could never be taken by a real
        # binding; it read as a second privileged persona that does not exist.
        if role != "super_admin":
            raise judge_carveout(
                details={
                    "slot": slot_key,
                    "acting_role": role,
                    "why": (
                        "Anyone who can request a promotion is refused this slot — including on "
                        "its fallbacks, which are what run when the primary is down."
                    ),
                }
            )

    model = _one(
        scoped,
        "SELECT id, key, name, model_name FROM helix_models WHERE key = :k",
        k=body.model_key,
    )
    if model is None:
        raise not_found(message="No such registered model.")

    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_task_slot_mappings
                (org_id, slot_key, model_endpoint_id, model_family,
                 workload_class, fallback_order)
            VALUES (helix_current_org(), :slot, :endpoint, :family, :workload, :ord)
            ON CONFLICT ON CONSTRAINT uq_helix_task_slot_mappings_slot
            DO UPDATE SET model_endpoint_id = EXCLUDED.model_endpoint_id,
                          model_family = EXCLUDED.model_family,
                          workload_class = EXCLUDED.workload_class,
                          updated_at = now()
            """
        ),
        {
            "slot": slot_key,
            # The ENDPOINT, not only the family. Every resolver joins the slot
            # to a registration through `model_endpoint_id`; writing only
            # `model_family` bound a slot that then resolved to nothing, so the
            # UI reported a successful bind and the feature stayed degraded
            # with no error anywhere to explain why.
            "endpoint": model.id,
            "family": model.key,
            "workload": TASK_SLOTS[slot_key]["workload_class"],
            "ord": body.fallback_order,
        },
    )

    ledger.write(
        scoped,
        event_type="model.slot_bound",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="task_slot",
        payload={"slot": slot_key, "model": model.key, "fallback_order": body.fallback_order},
    )
    scoped.session.commit()

    return {
        "slot": slot_key,
        "model": model.name,
        "fallback_order": body.fallback_order,
        "degrades_to": TASK_SLOTS[slot_key]["degrades_to"],
    }


# --------------------------------------------------------------------------- #
#  Autopilot conversation
# --------------------------------------------------------------------------- #
class ChatIn(BaseModel):
    question: str = Field(min_length=1)
    lake_id: uuid.UUID | None = None
    thread_id: uuid.UUID | None = None


@router.post("/autopilot/chat", dependencies=[Depends(requires("compile.run"))])
def autopilot_chat(body: ChatIn, scoped: TenantSession = Depends(get_scoped)) -> dict[str, Any]:
    """Open-ended conversation, grounded in what the platform actually knows.

    The prompt carries **real state** — the lake's sources, its concept counts,
    its open questions — rather than inviting the model to imagine a platform.
    A grounded assistant that says *"you have two sources and no business rules
    yet"* is useful; one that describes a generic data catalogue is worse than
    silence, because it sounds authoritative.

    Degrades: with no model bound, this returns the deterministic reply and says
    which slot is empty.
    """
    from ..connect import vault
    from ..model import client as model_client

    ctx: list[str] = []
    if body.lake_id:
        lake = _one(
            scoped,
            "SELECT name, description FROM helix_lakes WHERE id = :l", l=body.lake_id
        )
        if lake:
            ctx.append(f"Lake: {lake.name}. {lake.description or ''}")
        counts = _one(
            scoped,
            """
            SELECT (SELECT count(*) FROM helix_concepts
                     WHERE lake_id = :l AND recorded_to IS NULL) AS concepts,
                   (SELECT count(*) FROM helix_graph_proposals
                     WHERE lake_id = :l AND state = 'proposed') AS open_conflicts
            """,
            l=body.lake_id,
        )
        if counts:
            ctx.append(
                f"It holds {counts.concepts} concept(s) and has "
                f"{counts.open_conflicts} unresolved identity question(s)."
            )

    sources = scoped.session.execute(
        sqltext(
            "SELECT name, connector_kind, capture_tier, read_only_verified FROM helix_connections "
            "WHERE status = 'active'"
        )
    ).all()
    if sources:
        ctx.append(
            "Bound sources: "
            + "; ".join(f"{s.name} ({s.connector_kind}, tier {s.capture_tier})" for s in sources)
        )

    from ..model import selection

    slot = selection.override_row(scoped, "autopilot.chat") or _one(
        scoped,
        """
        SELECT m.id, m.base_url, m.model_name, m.credential_ref
        FROM helix_task_slot_mappings t
        JOIN helix_models m ON m.key = t.model_family
        WHERE t.slot_key = 'autopilot.chat' AND m.status IN ('active', 'registered')
        ORDER BY t.fallback_order LIMIT 1
        """,
    )

    api_key = vault.model_api_key(scoped, slot.credential_ref, slot.id) if slot else None

    result = model_client.complete(
        base_url=slot.base_url if slot else None,
        api_key=api_key,
        model_name=slot.model_name if slot else None,
        system=(
            "You are the Helix Autopilot, an assistant inside a context-governance platform. "
            "You PREPARE work; you never approve anything — every gate belongs to a human. "
            "Answer from the state given below and say plainly when you do not know something. "
            "Never invent a source, a concept or a number."
        ),
        prompt=f"Platform state:\n{chr(10).join(ctx) or '(nothing bound yet)'}\n\nQuestion: {body.question}",
        fallback=(
            "No model is bound to the autopilot.chat slot, so I cannot hold an open conversation "
            "yet — but the things I perform directly still work: reading sources, drafting a plan, "
            "running a compile. Register a model in Catalogue → Models and bind it to that slot."
        ),
    )

    return {
        "text": result.text,
        "by_model": result.by_model,
        "model": result.model_name,
        "fallback_reason": result.fallback_reason,
        "tokens": {
            "prompt": result.prompt_tokens,
            "completion": result.completion_tokens,
        },
        "latency_ms": result.latency_ms,
        "grounded_in": ctx,
    }


# --------------------------------------------------------------------------- #
#  The vector index — coverage, and running the job
# --------------------------------------------------------------------------- #
@router.get("/lakes/{lake_id}/index/coverage")
def index_coverage(
    lake_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """How much of this lake can be found by meaning rather than by keyword.

    Surfaced because an empty vector index is otherwise **invisible**. Retrieval
    keeps working, keeps citing, and quietly answers from keyword matching alone
    — so "search cannot find a document that is plainly there" has no visible
    cause. This endpoint is that cause, on screen.
    """
    from ..graph import embedding_job

    cov = embedding_job.coverage(scoped, lake_id)
    # Scoped, or this reports 'not bound' for a lake that HAS bound one —
    # and this is the screen a reader checks when embedding looks broken.
    reg = embedding_job.resolve_model(scoped, lake_id=lake_id)
    total, done = cov["passages_total"], cov["passages_embedded"]

    return {
        "slot": embedding_job.SLOT,
        "bound": reg is not None,
        "model": (reg or {}).get("key"),
        "model_status": (reg or {}).get("status"),
        "passages_total": total,
        "passages_embedded": done,
        "passages_pending": total - done,
        "percent": round(done / total * 100, 1) if total else None,
        # Named plainly rather than left for the reader to infer from two zeros.
        "state": (
            "no_model" if reg is None
            else "model_inactive" if reg["status"] != "active"
            else "empty" if total == 0
            else "complete" if done == total
            else "partial"
        ),
        "consequence": (
            "Retrieval is lexical-only. It still works and still cites, but a question "
            "phrased in different words from the concept will not find it."
            if reg is None or done < total else
            "Every passage in this lake can be found by meaning."
        ),
    }


@router.post("/lakes/{lake_id}/index:embed", dependencies=[Depends(requires("compile.run"))])
def run_index_embed(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    limit: int = 2000,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Embed everything in this lake that has no vector yet.

    Synchronous and bounded by `limit` rather than fire-and-forget: at demo
    scale it returns in seconds, and a caller that can see the result can act on
    a failure. A 600k-passage estate belongs on the worker, and `limit` is what
    lets the same code path be driven in slices until it is.

    Re-running is free — work is selected by `embedding IS NULL`.
    """
    from ..graph import embedding_job

    result = embedding_job.run(
        scoped, lake_id=lake_id, product_id=product_id, limit=limit
    )
    return {
        "ok": result.ok,
        "summary": result.summary,
        "embedded": result.embedded,
        "skipped": result.skipped,
        "failed": result.failed,
        "calls": result.calls,
        "model": result.model,
        "error": result.error,
        "remediation": result.remediation,
        "notes": result.notes,
    }


@router.patch("/catalogue/models/{model_id}",
              dependencies=[Depends(requires("model.gate"))])
def update_model(
    model_id: uuid.UUID, body: ModelPatch, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Change a registration after the fact. **The admin tier's act.**

    `model.gate`, NOT `model.manage`. `model.manage` is the *maker's*
    capability — a Creator holds it, which is what lets them request a model.
    Editing a live registration re-points where the platform sends context and
    which products may reach it, so it sits with the same pair who decide gate
    5: Super Admin and Workspace Admin. Delete is guarded one tier lower for
    historical reasons and the screen already hides it from a Creator; this
    door is closed in the server, where it cannot be un-hidden.

    Only what the caller SENT is written — see `ModelPatch`. A form that posts
    every field would otherwise clear the rate limits of anyone who edited a
    display name.
    """
    from .. import ledger
    from ..connect import vault
    from ..errors import invalid_action

    sent = body.model_fields_set
    row = _one(
        scoped,
        "SELECT id, key, name, provider, model_name, base_url, status, credential_ref "
        "FROM helix_models WHERE id = :m",
        m=model_id,
    )
    if row is None:
        raise not_found(message="No such model registration.")

    sets: list[str] = []
    params: dict[str, Any] = {"m": model_id}

    if "name" in sent and body.name:
        sets.append("display_name = :name")
        params["name"] = body.name
    if "provider" in sent and body.provider:
        if body.provider not in PROVIDERS:
            raise invalid_action(
                message="Unknown provider.",
                details={"given": body.provider, "known": sorted(PROVIDERS)},
            )
        sets.append("provider = :provider")
        params["provider"] = body.provider
    if "model_name" in sent and body.model_name:
        # `model_id` IS the provider's identifier and is half the natural key;
        # leaving it behind while `model_name` moves is how two registrations
        # end up claiming to be the same model.
        # TWO PLACEHOLDERS FOR ONE VALUE, and it has to be two. The columns
        # have different types — `model_name` is `character varying`,
        # `model_id` is `text` — and binding a single parameter to both makes
        # PostgreSQL deduce two types for one placeholder and refuse the whole
        # statement:
        #
        #     AmbiguousParameter: inconsistent types deduced for parameter $3
        #     DETAIL: character varying versus text
        #
        # which surfaces as `internal.unhandled` on the edit dialog. Nothing
        # about the value differs; only the binding does.
        sets.append("model_name = :model_name")
        sets.append("model_id = :model_id")
        params["model_name"] = body.model_name
        params["model_id"] = body.model_name
    if "base_url" in sent:
        # Falls back to the provider's default exactly as registration does, so
        # clearing the box means "use the provider's endpoint", not "none".
        provider_key = body.provider or row.provider
        resolved = body.base_url or (PROVIDERS.get(provider_key) or {}).get("base_url")
        sets.append("base_url = :base_url")
        params["base_url"] = resolved
    if "model_type" in sent and body.model_type:
        sets.append("model_type = :model_type")
        params["model_type"] = body.model_type
    if "products" in sent and body.products is not None:
        chosen = sorted({str(p) for p in body.products} & {"helix", "agentfabric"})
        if not chosen:
            raise invalid_action(
                message="A model must be offered to at least one product.",
                details={"given": body.products},
            )
        sets.append("products = CAST(:products AS json)")
        params["products"] = json.dumps(chosen)

    dept_id_set = False
    if "visibility_scope" in sent and body.visibility_scope:
        visibility = _normalise_visibility(body.visibility_scope)
        if visibility not in ("private", "department", "organization"):
            raise invalid_action(
                message="Visibility must be private, workspace or organization.",
                details={"given": body.visibility_scope},
            )
        sets.append("visibility_scope = :visibility")
        params["visibility"] = visibility
        # The governing unit moves with the scope, or an organisation-wide
        # model keeps pointing at the workspace it was narrowed from.
        dept = None if visibility == "organization" else _unit_id_at(scoped, _requester_scope(scoped))
        sets.append("dept_id = CAST(:dept AS uuid)")
        params["dept"] = str(dept) if dept else None
        dept_id_set = True

    if "environments" in sent and body.environments is not None:
        envs = sorted({str(e).lower() for e in body.environments} & {"uat", "prod"}) or ["uat"]
        sets.append("environments = CAST(:envs AS json)")
        sets.append("environment = :env_first")
        params["envs"] = json.dumps(envs)
        params["env_first"] = envs[0]

    # `default_params` is one JSON column holding both, so a caller who sends
    # either has to be given the other's current value or it disappears.
    if {"temperature", "max_output_tokens"} & sent:
        current = _one(
            scoped,
            "SELECT default_params FROM platform_model_registry WHERE id = :m",
            m=model_id,
        )
        merged = dict((current.default_params if current else None) or {})
        for field in ("temperature", "max_output_tokens"):
            if field in sent:
                value = getattr(body, field)
                if value is None:
                    merged.pop(field, None)
                else:
                    merged[field] = value
        sets.append("default_params = CAST(:params AS json)")
        params["params"] = json.dumps(merged) if merged else None

    for field, column in (("rate_limit_rpm", "rate_limit_rpm"),
                          ("rate_limit_tpm", "rate_limit_tpm")):
        if field in sent:
            sets.append(f"{column} = :{field}")
            params[field] = getattr(body, field)

    if "is_active" in sent and body.is_active is not None:
        # BOTH WORDS, the same rule everywhere else in this file uses: Agent
        # Fabric's readers filter on `is_active`, Helix's on `status`. A
        # retirement state is not something an Active checkbox may undo.
        sets.append("is_active = :active")
        sets.append(
            "status = CASE WHEN status IN ('deprecated','decommissioned') THEN status "
            "              WHEN :active THEN 'active' ELSE 'proposed' END"
        )
        params["active"] = body.is_active

    credential_ref = row.credential_ref
    if "api_key" in sent and (body.api_key or "").strip():
        credential_ref = vault.put(
            scoped, scope=f"model:{row.key}", material={"api_key": body.api_key}
        )
        sets.append("credential_ref = :cred")
        params["cred"] = credential_ref

    if not sets:
        return {"id": str(model_id), "changed": [], "next": "Nothing to change."}

    sets.append("updated_at = now()")
    scoped.session.execute(
        sqltext(f"UPDATE platform_model_registry SET {', '.join(sets)} WHERE id = :m"),
        params,
    )

    ledger.write(
        scoped,
        event_type="model.updated",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="model_registration",
        subject_id=model_id,
        # The KEY is never recorded, only that one was replaced.
        payload={"fields": sorted(sent - {"api_key"}),
                 "key_replaced": "api_key" in sent and bool((body.api_key or "").strip()),
                 "rescoped": dept_id_set},
    )
    scoped.session.commit()

    return {
        "id": str(model_id),
        "changed": sorted(sent),
        "next": "Saved.",
    }


@router.delete("/catalogue/models/{model_id}", dependencies=[Depends(requires("model.manage"))])
def delete_model(
    model_id: uuid.UUID, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Remove a registration, its stored key, and nothing else.

    **A model bound to a task slot is refused, and the refusal names the
    slots.** Deleting it would leave a binding pointing at a registration that
    no longer exists — and a slot in that state still *looks* bound on the
    catalogue screen while resolving to nothing, so the feature it powers
    degrades silently and the screen says it is fine. Unbind first; that is one
    click and it is a decision somebody should make deliberately.

    **The vault entry goes with it.** A credential whose owner has been deleted
    is a secret nobody is managing and nobody will rotate.
    """
    from .. import ledger  # noqa: PLC0415
    from ..errors import invalid_action  # noqa: PLC0415

    row = _one(
        scoped,
        "SELECT id, key, name, provider, model_name, credential_ref "
        "FROM helix_models WHERE id = :m",
        m=model_id,
    )
    if row is None:
        raise not_found(message="No such model registration.")

    bound = [
        r.slot_key
        for r in scoped.session.execute(
            sqltext(
                "SELECT slot_key FROM helix_task_slot_mappings "
                " WHERE model_endpoint_id = :m ORDER BY slot_key"
            ),
            {"m": model_id},
        ).all()
    ]
    if bound:
        raise invalid_action(
            message=(
                f"{row.name} is bound to {len(bound)} task slot"
                f"{'' if len(bound) == 1 else 's'} and cannot be deleted."
            ),
            details={
                "slots": bound,
                "why": (
                    "A binding whose model no longer exists still reads as bound on "
                    "this screen while resolving to nothing, so the job it powers "
                    "degrades with no error to explain it."
                ),
                "remediation": "Point those slots at another model first, then delete this one.",
            },
        )

    # Through the vault seam, never raw SQL. The application role holds no
    # DELETE on the credential table by design, so the key is TOMBSTONED — the
    # material is destroyed and the row survives as the record that a
    # credential existed and when it went.
    key_removed = False
    if row.credential_ref:
        from ..connect import vault  # noqa: PLC0415

        key_removed = vault.forget(
            scoped, row.credential_ref, reason=f"model registration {row.name!r} deleted"
        )
    scoped.session.execute(
        sqltext("DELETE FROM platform_model_registry WHERE id = :m"), {"m": model_id}
    )

    ledger.write(
        scoped,
        event_type="model.deleted",
        actor=ledger.Actor(actor_type="user", actor_id=str(scoped.principal.user_id)),
        subject_kind="model_registration",
        subject_id=model_id,
        # The registration row is gone, so the ledger is the only remaining
        # record of what was removed. It carries enough to reconstruct it.
        payload={
            "key": row.key,
            "name": row.name,
            "provider": row.provider,
            "model_name": row.model_name,
            "key_removed": key_removed,
        },
    )
    scoped.session.commit()

    return {
        "deleted": True,
        "name": row.name,
        "key_removed": key_removed,
        "note": (
            "The registration is gone and its key is destroyed. Two records "
            "survive on purpose: the ledger entry, and a tombstoned credential "
            "row — because \"there was never a key here\" and \"the key was "
            "destroyed\" are different answers, and both get asked."
        ),
    }


# --------------------------------------------------------------------------- #
#  The Model Fabric — a compile scope chooses the models it is built with
# --------------------------------------------------------------------------- #
#
# The Catalogue binds a model per slot for the whole organisation. That is the
# right default and the wrong place to make the decision that matters to a
# builder, which is *this lake is built with this model*. A lake's choice sits
# between the org default and the per-call header, and resolution walks the same
# ladder every other overlay walks — product, then lake, then org, then the
# deterministic fallback each call site declares.

#: Slots that need an embedding model. Mirrored from `model.selection` so the
#: API and the resolver cannot drift into disagreeing about what a slot needs.
EMBEDDING_SLOT_KEYS = {"index.embed"}

#: Slots a scope may bind. `eval.judge` is absent and that is the carve-out:
#: whoever can request a promotion must not choose the model that grades it.
SCOPE_BINDABLE = [k for k, v in TASK_SLOTS.items() if not v.get("carve_out")]

#: The two questions the UI actually asks. Everything reasoning-shaped runs on
#: one model and everything indexed runs on one embedding model, because "which
#: model builds this lake" is one decision, not six — the per-slot detail is
#: available underneath for the reader who wants it.
REASONING_SLOTS = [k for k in SCOPE_BINDABLE if k not in EMBEDDING_SLOT_KEYS]


class ScopeModelsIn(BaseModel):
    """One reasoning model, one embedding model, and any per-slot exceptions."""

    reasoning_model_key: str | None = None
    embedding_model_key: str | None = None
    #: `slot_key -> registration key`. Overrides the two above for that slot.
    per_slot: dict[str, str] | None = None
    reason: str | None = None


def _require_lake(scoped: TenantSession, lake_id: uuid.UUID):
    lake = scoped.session.execute(
        sqltext("SELECT id, name FROM helix_lakes WHERE id = :i"), {"i": lake_id}
    ).first()
    if lake is None:
        raise not_found(message="No such lake.")
    return lake


def _registration(scoped: TenantSession, key: str):
    row = scoped.session.execute(
        sqltext(
            "SELECT id, key, name, provider, model_name, status, capabilities "
            "FROM helix_models WHERE key = :k"
        ),
        {"k": key},
    ).first()
    if row is None:
        raise not_found(message=f"No model registration named {key!r}.")
    return row


def _is_embedding_reg(row) -> bool:
    from ..model.client import is_embedding_model

    caps = row.capabilities or {}
    if isinstance(caps, dict) and caps.get("embedding"):
        return True
    return is_embedding_model(row.model_name)


@router.get("/lakes/{lake_id}/models")
def get_scope_models(
    lake_id: uuid.UUID,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """What this lake is built with, and what each slot would fall back to.

    Returns the whole ladder rather than only the answer. "Which model ran
    this" is the question, and a screen showing only the binding cannot tell a
    reader whether a slot resolves from the lake, from the org default, or from
    nothing at all — which is exactly the distinction that decides whether a
    result is reproducible.
    """
    _require_lake(scoped, lake_id)

    bound = scoped.session.execute(
        sqltext(
            """
            SELECT b.slot_key, b.product_id, b.updated_at,
                   r.id, r.key, r.name, r.provider, r.model_name, r.status,
                   r.capabilities
              FROM helix_model_bindings b
              JOIN helix_models r
                ON r.org_id = b.org_id AND r.id = b.model_endpoint_id
             WHERE b.lake_id = :lake
               AND (b.product_id = :product OR b.product_id IS NULL)
             ORDER BY b.slot_key, b.product_id NULLS LAST
            """
        ),
        {"lake": lake_id, "product": product_id},
    ).all()

    # The product's row wins over the lake's for the same slot.
    chosen: dict[str, Any] = {}
    for r in bound:
        if r.slot_key in chosen:
            continue
        chosen[r.slot_key] = {
            "slot": r.slot_key,
            "scope": "product" if r.product_id else "lake",
            "model": {
                "id": str(r.id),
                "key": r.key,
                "name": r.name,
                "provider": r.provider,
                "model_name": r.model_name,
                "status": r.status,
                "embedding": _is_embedding_reg(r),
            },
            "chosen_at": r.updated_at.isoformat() if r.updated_at else None,
        }

    org_slots = {
        s.slot_key: s.model_family
        for s in scoped.session.execute(
            sqltext(
                "SELECT slot_key, model_family FROM helix_task_slot_mappings "
                "ORDER BY slot_key, fallback_order"
            )
        ).all()
    }

    catalogue = [
        {
            "key": m.key,
            "name": m.name,
            "provider": m.provider,
            "model_name": m.model_name,
            "status": m.status,
            "embedding": _is_embedding_reg(m),
            "has_key": m.has_key,
        }
        for m in scoped.session.execute(
            sqltext(
                "SELECT key, name, provider, model_name, status, capabilities, "
                "       credential_ref IS NOT NULL AS has_key "
                "FROM helix_models ORDER BY name"
            )
        ).all()
    ]

    slots = [
        {
            "key": k,
            **TASK_SLOTS[k],
            "bindable": k in SCOPE_BINDABLE,
            "embedding": k in EMBEDDING_SLOT_KEYS,
            "bound": chosen.get(k),
            "org_default": org_slots.get(k),
            "resolves_from": (
                chosen[k]["scope"]
                if k in chosen
                else "org"
                if org_slots.get(k)
                else "fallback"
            ),
        }
        for k in TASK_SLOTS
    ]

    return {
        "lake_id": str(lake_id),
        "product_id": str(product_id) if product_id else None,
        "slots": slots,
        "catalogue": catalogue,
        "unbound": [s["key"] for s in slots if s["bindable"] and not s["bound"]],
        "note": (
            "A scope's choice resolves before the organisation's default and "
            "after a per-call header. eval.judge is never bindable here — "
            "whoever can request a promotion must not choose its grader."
        ),
    }


@router.put("/lakes/{lake_id}/models", dependencies=[Depends(requires("model.manage"))])
def set_scope_models(
    lake_id: uuid.UUID,
    body: ScopeModelsIn,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Choose the models this lake is built with.

    One reasoning model covers every reasoning slot and one embedding model
    covers the index, because that is the decision people actually make. A
    `per_slot` map overrides either for a named slot.

    **A model's kind must match the slot's.** An embedding registration in a
    chat slot is refused here rather than accepted and then quietly ignored at
    resolution — the second behaviour is how somebody spends a week believing
    their lake runs on a model it has never called.
    """
    from .. import ledger
    from ..errors import invalid_action

    _require_lake(scoped, lake_id)

    wanted: dict[str, str] = {}
    if body.reasoning_model_key:
        for slot in REASONING_SLOTS:
            wanted[slot] = body.reasoning_model_key
    if body.embedding_model_key:
        for slot in EMBEDDING_SLOT_KEYS:
            if slot in SCOPE_BINDABLE:
                wanted[slot] = body.embedding_model_key
    for slot, key in (body.per_slot or {}).items():
        wanted[slot] = key

    for slot in wanted:
        if slot not in TASK_SLOTS:
            raise invalid_action(
                message=f"{slot!r} is not a task slot.",
                details={"allowed": SCOPE_BINDABLE},
            )
        if slot not in SCOPE_BINDABLE:
            raise invalid_action(
                message=(
                    f"{slot!r} cannot be chosen by a lake. The judge that grades "
                    f"a release is bound by an administrator for the whole "
                    f"organisation, so whoever requests a promotion is never the "
                    f"person who picked its grader."
                ),
                details={"slot": slot, "allowed": SCOPE_BINDABLE},
            )

    applied: list[dict[str, Any]] = []
    for slot, key in wanted.items():
        reg = _registration(scoped, key)
        is_embed = _is_embedding_reg(reg)
        if is_embed is not (slot in EMBEDDING_SLOT_KEYS):
            needs = "an embedding" if slot in EMBEDDING_SLOT_KEYS else "a chat"
            has = "an embedding" if is_embed else "a chat"
            raise invalid_action(
                message=(
                    f"{reg.name} is {has} model and {slot!r} needs {needs} model. "
                    f"Two models do not share a vector space, and a chat endpoint "
                    f"asked for embeddings answers 403."
                ),
                details={"slot": slot, "model": reg.key},
            )
        scoped.session.execute(
            sqltext(
                """
                INSERT INTO helix_model_bindings
                    (org_id, lake_id, product_id, slot_key, model_endpoint_id,
                     chosen_by, reason)
                VALUES (helix_current_org(), :lake, :product, :slot, :model, :who, :reason)
                ON CONFLICT (org_id, lake_id,
                             COALESCE(product_id, '00000000-0000-0000-0000-000000000000'::uuid),
                             slot_key)
                DO UPDATE SET model_endpoint_id = EXCLUDED.model_endpoint_id,
                              chosen_by = EXCLUDED.chosen_by,
                              reason = EXCLUDED.reason,
                              updated_at = now()
                """
            ),
            {
                "lake": lake_id,
                "product": product_id,
                "slot": slot,
                "model": reg.id,
                "who": scoped.principal.user_id,
                "reason": body.reason,
            },
        )
        applied.append({"slot": slot, "model": reg.key, "name": reg.name})

    ledger.write(
        scoped,
        event_type="scope.models.chosen",
        actor=ledger.Actor.user(scoped.principal.user_id),
        subject_kind="product" if product_id else "lake",
        subject_id=product_id or lake_id,
        lake_id=lake_id,
        payload={
            "bindings": applied,
            "reasoning_model": body.reasoning_model_key,
            "embedding_model": body.embedding_model_key,
            "reason": body.reason,
        },
    )
    scoped.session.commit()

    return {"applied": applied, "count": len(applied)}


@router.delete("/lakes/{lake_id}/models/{slot_key}", dependencies=[Depends(requires("model.manage"))])
def clear_scope_model(
    lake_id: uuid.UUID,
    slot_key: str,
    product_id: uuid.UUID | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Drop a scope's choice for one slot, so it inherits again."""
    scoped.session.execute(
        sqltext(
            "DELETE FROM helix_model_bindings WHERE lake_id = :lake "
            "AND slot_key = :slot AND product_id IS NOT DISTINCT FROM :product"
        ),
        {"lake": lake_id, "slot": slot_key, "product": product_id},
    )
    scoped.session.commit()
    return {"cleared": slot_key}


# --------------------------------------------------------------------------- #
#  Gate 5 — a Creator requests a model; an admin decides (My Work).
#
#  HELIX_MAKER_CHECKER.md §6.5. The registry row is created `pending` on the
#  SHARED table, so neither product's picker can offer it, and the request is
#  routed through `helix_approval_request` (subject_type `model_registration`,
#  migration 0059) — the first surface that genuinely splits raising from
#  deciding. Deciding carries `model.gate`: the admin tier's own capability,
#  which neither a Creator nor a Reviewer holds.
# --------------------------------------------------------------------------- #

class ModelRequestIn(ModelIn):
    """AgentCore's Request Model form, in Helix vocabulary.

    No Orchestrator Chat / Agent Canvas here — those are Agent Fabric
    surfaces. Products default to BOTH by product decision: one approval, one
    registry row, both pickers.
    """

    products: list[str] = Field(default_factory=lambda: ["helix", "agentfabric"])
    # Everything else is inherited: a request and a registration describe the
    # same model, so they take the same fields. Only the justification is
    # particular to asking.
    project: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)


def _normalise_visibility(value: str) -> str:
    """Helix says `workspace` where Agent Fabric says `department`.

    One org unit, two product vocabularies; the shared column stores one word,
    so the alias is folded here rather than letting each caller pick.
    """
    return "department" if value == "workspace" else value


def _apply_model_details(scoped, model_id, body, *, dept_id=None) -> None:
    """The columns the INSERT does not carry, written once for both doors.

    `_register_row` writes what the registry needs to exist; this writes what
    the operator chose. Sharing it is the point: when only the request path
    set rate limits, an admin's model silently had none and nothing said so.
    """
    envs = sorted({str(e).lower() for e in (body.environments or [])} & {"uat", "prod"}) or ["uat"]
    params: dict[str, Any] = {}
    if body.temperature is not None:
        params["temperature"] = body.temperature
    if body.max_output_tokens is not None:
        params["max_output_tokens"] = body.max_output_tokens

    scoped.session.execute(
        sqltext(
            """
            UPDATE platform_model_registry
               SET environments = CAST(:envs AS json),
                   default_params = CAST(:params AS json),
                   rate_limit_rpm = :rpm,
                   rate_limit_tpm = :tpm,
                   dept_id = CAST(:dept AS uuid),
                   updated_at = now()
             WHERE id = :m
            """
        ),
        {"m": model_id, "envs": json.dumps(envs),
         "params": json.dumps(params) if params else None,
         "rpm": body.rate_limit_rpm, "tpm": body.rate_limit_tpm,
         "dept": str(dept_id) if dept_id else None},
    )


def _unit_id_at(scoped, scope_path: str | None):
    if not scope_path:
        return None
    unit = _one(
        scoped,
        "SELECT id FROM platform_org_units WHERE scope_path = text2ltree(:sp)",
        sp=scope_path,
    )
    return unit.id if unit else None


def _requester_scope(scoped) -> str | None:
    paths = tuple(getattr(scoped.principal, "scope_paths", ()) or ())
    return paths[0] if paths else None


def _org_root(scope_path: str | None) -> str | None:
    """The organisation's own scope, from any scope beneath it.

    `org.pwc.finance` -> `org.pwc`. An ltree path's first two labels ARE the
    organisation; everything after them is a workspace under it.
    """
    if not scope_path:
        return None
    parts = str(scope_path).split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else str(scope_path)


def _governing_scope(visibility: str, requester_scope: str | None) -> str | None:
    """WHERE the decision belongs — which is NOT where the requester sits.

    THE DEFECT THIS FIXES. The requester's own scope was written on every
    request, so an ORGANISATION-visibility model — a model every workspace
    will see — was recorded as workspace-scoped work and appeared in the
    queue of the Workspace Admin who happened to contain the requester. The
    routing (`request_to`) named the Super Admin correctly; the scope did
    not, and the queue and the decide guard both read the scope. So a
    Workspace Admin could see, and decide, a request that was never theirs.

    An organisation-wide model is governed at the organisation.
    """
    if visibility == "organization":
        return _org_root(requester_scope)
    return requester_scope


def _resolve_model_approver(scoped, *, visibility: str, scope_path: str | None):
    """WHO DECIDES, routed by tenancy exactly as AgentCore routes it:
    ORGANISATION visibility -> the Super Admin; anything narrower -> that
    workspace's Workspace Admin, falling back to the Super Admin when the
    workspace has none. Returns a person id, or None when the org has nobody
    to ask — which is a refusal, not a silent self-approval.

    `visibility == "organization"` is the whole test, which is
    `_requires_super_admin_approval` in AgentCore verbatim: a private model
    is its requester's workspace's business, not the organisation's.
    """
    if visibility != "organization" and scope_path:
        row = _one(
            scoped,
            """
            SELECT pr.person_id
              FROM platform_role_bindings b
              JOIN platform_roles r ON r.id = b.role_id
               AND r.app = 'helix' AND r.key = 'workspace_admin'
              JOIN platform_principals pr ON pr.id = b.subject_id
             WHERE b.revoked_at IS NULL
               AND (b.valid_to IS NULL OR b.valid_to > now())
               AND b.scope_path = text2ltree(:sp)
             ORDER BY b.valid_from LIMIT 1
            """,
            sp=scope_path,
        )
        if row and row.person_id:
            return row.person_id
    row = _one(
        scoped,
        """
        SELECT pr.person_id
          FROM platform_role_bindings b
          JOIN platform_roles r ON r.id = b.role_id
           AND r.app = 'helix' AND r.key = 'super_admin'
          JOIN platform_principals pr ON pr.id = b.subject_id
         WHERE b.revoked_at IS NULL
           AND (b.valid_to IS NULL OR b.valid_to > now())
         ORDER BY b.valid_from LIMIT 1
        """,
    )
    return row.person_id if row else None


@router.post("/catalogue/models:request", status_code=201,
             dependencies=[Depends(requires("model.manage"))])
def request_model(
    body: ModelRequestIn, scoped: TenantSession = Depends(get_scoped)
) -> dict[str, Any]:
    """Ask for a model. The maker's half of gate 5.

    One transaction writes the pending registry row, its request routing, and
    the spine record — so there is no state where a model exists with nobody
    asked, or a request points at a model that was never written.
    """
    from .. import ledger
    from ..errors import invalid_action

    envs = sorted({str(e).lower() for e in body.environments} & {"uat", "prod"})
    if not envs:
        raise invalid_action(
            message="Request at least one environment: uat, prod, or both.",
            details={"given": body.environments},
        )
    # Helix says "workspace" where Agent Fabric says "department" — the same
    # org unit under each product's own name. The shared column keeps ONE
    # stored word (`department`), so the alias is normalised here rather than
    # letting the two products write two spellings of one fact.
    visibility = _normalise_visibility(body.visibility_scope)
    if visibility not in ("private", "department", "organization"):
        raise invalid_action(
            message="Visibility must be private, workspace or organization.",
            details={"given": body.visibility_scope},
        )
    scope_path = _requester_scope(scoped)
    if visibility == "department" and not scope_path:
        raise invalid_action(
            message="Workspace visibility needs a workspace-scoped binding.",
            remediation="Ask an administrator to place you in a workspace, or "
                        "request private visibility.",
        )

    governing = _governing_scope(visibility, scope_path)
    approver = _resolve_model_approver(
        scoped, visibility=visibility, scope_path=governing)
    if approver is None:
        raise invalid_action(
            message="Nobody in this organisation can approve a model request.",
            remediation="A Workspace Admin or Super Admin must exist first.",
        )

    # THE SANITY CHECK IS THE FLOOR, the same rule Agent Fabric's dialog
    # enforces: a request whose endpoint does not answer is not a request an
    # approver can evaluate — it is homework passed upstream. Enforced HERE,
    # not only in the UI, so a raw API call cannot queue a dead endpoint.
    check = _probe_connection(
        provider=body.provider, model_name=body.model_name,
        base_url=body.base_url, api_key=body.api_key)
    if not check.get("ok"):
        raise invalid_action(
            message="The connection test failed — fix it before requesting.",
            details={"detail": check.get("detail")},
            remediation=check.get("remediation")
            or "Check the model name, base URL and API key, then test again.",
        )

    row, credential_ref, base_url = _register_row(
        scoped, body,
        environment=envs[0],
        visibility=visibility,
        approval_status="pending",
    )

    dept_id = None if visibility == "organization" else _unit_id_at(scoped, scope_path)
    _apply_model_details(scoped, row.id, body, dept_id=dept_id)

    # WHO ASKED AND WHO WAS ASKED — the half only a request has.
    scoped.session.execute(
        sqltext(
            """
            UPDATE platform_model_registry
               SET requested_by = CAST(:req_by AS uuid),
                   request_to = CAST(:req_to AS uuid),
                   requested_at = now()
             WHERE id = :m
            """
        ),
        {"m": row.id,
         "req_by": str(scoped.principal.user_id),
         "req_to": str(approver)},
    )

    requester = scoped.principal.user_id
    scoped.session.execute(
        sqltext(
            """
            INSERT INTO helix_approval_request
                   (org_id, subject_type, subject_id, scope_path,
                    requested_by, request_to, decision, self_approved,
                    justification)
            VALUES (:org, 'model_registration', :subject, :sp,
                    :req_by, :req_to, 'pending', :self, :why)
            """
        ),
        {"org": str(scoped.principal.org_id), "subject": str(row.id),
         "sp": governing,
         "req_by": str(requester), "req_to": str(approver),
         # Derived, never trusted from the caller — the CHECK refuses the row
         # otherwise, and the flag is what the skipped-review screen reads.
         "self": str(requester) == str(approver),
         "why": "[" + body.project + "] " + body.reason},
    )

    # EVERYONE WHO CAN DECIDE IT, matching the queue rather than the routing
    # column. `list_model_requests` shows a request to anybody whose scope
    # covers it, so notifying only `request_to` left the other approvers with a
    # silent bell above a queue holding the request — the same defect the
    # release gate had.
    from .approver import resolve_approvers  # noqa: PLC0415

    notify_many(scoped,
                resolve_approvers(scoped.principal.org_id, governing,
                                  exclude_principal_id=requester),
                kind="model.requested",
                subject_type="model_registration", subject_id=row.id,
                title=f'Model "{body.model_name}" is awaiting your approval.',
                link="/work")

    ledger.write(
        scoped,
        event_type="model.requested",
        actor=ledger.Actor(actor_type="user", actor_id=str(requester)),
        subject_kind="model_registration",
        subject_id=row.id,
        payload={
            "provider": body.provider,
            "model_name": body.model_name,
            "products": body.products,
            "environments": envs,
            "visibility": visibility,
            "project": body.project,
        },
    )
    scoped.session.commit()

    return {
        "id": str(row.id),
        "key": row.key,
        "name": row.name,
        "status": "pending",
        "environments": envs,
        "visibility": visibility,
        "products": body.products,
        "has_key": credential_ref is not None,
        "routed_to": str(approver),
        "governing_scope": governing,
        "note": "Awaiting approval. It appears in no picker until an admin decides.",
    }


def _scope_covered(scopes, path) -> bool:
    """May THIS approver decide a request at THIS scope?

    AUTHORITY IS BY SCOPE, NOT BY THE NAMED PERSON. `request_to` routes the
    notification and records who was asked; requiring exactly that person to
    decide would strand every open request the day they hand over — which is
    the problem the Handover tab exists for. Covering the governing scope is
    the durable rule, and a Super Admin covers every workspace beneath them.

    A NULL scope is an organisation-level request: only a binding at the org
    ROOT covers it (a root path has exactly two labels — `org.acme`). A
    workspace-scoped request is covered by the same path or any ancestor the
    caller holds.
    """
    if not scopes:
        return False
    if path is None:
        return any(str(s).count(".") <= 1 for s in scopes)
    return any(path == s or path.startswith(str(s) + ".") for s in scopes)


def _pending_model_requests(scoped, status: str = "pending") -> list[dict[str, Any]]:
    """Model registrations awaiting -- or already given -- a decision.

    `status` was implicit and always "pending", so a reviewer could see the
    queue and never their own history.
    """
    rows = scoped.session.execute(
        sqltext(
            """
            SELECT r.id AS request_id, r.subject_id, r.scope_path,
                   r.requested_by, r.requested_at, r.justification,
                   r.decision, r.reviewed_at,
                   p.display_name AS requester_name, p.contact_email AS requester_email,
                   m.display_name AS model_display, m.provider, m.model_name,
                   m.products, m.environments, m.visibility_scope,
                   m.rate_limit_rpm, m.rate_limit_tpm, m.default_params
              FROM helix_approval_request r
              JOIN platform_model_registry m ON m.id = r.subject_id
              LEFT JOIN platform_persons p ON p.id = r.requested_by
             WHERE r.subject_type = 'model_registration'
               AND (:all_ OR r.decision = :decision)
             ORDER BY r.requested_at DESC
            """
        ),
        {"all_": (status or "pending") == "all", "decision": status or "pending"},
    ).mappings().all()
    scopes = tuple(getattr(scoped.principal, "scope_paths", ()) or ())
    out = []
    for r in rows:
        if not _scope_covered(scopes, r["scope_path"]):
            continue
        out.append({
            "request_id": str(r["request_id"]),
            "decision": r["decision"],
            "decided_at": r["reviewed_at"].isoformat() if r["reviewed_at"] else None,
            "model_id": str(r["subject_id"]),
            "name": r["model_display"],
            "provider": r["provider"],
            "model_name": r["model_name"],
            "products": r["products"],
            "environments": r["environments"],
            "visibility": r["visibility_scope"],
            "scope_path": r["scope_path"],
            "requested_by": r["requester_name"] or r["requester_email"],
            "requested_at": r["requested_at"].isoformat() if r["requested_at"] else None,
            "justification": r["justification"],
            "rate_limit_rpm": r["rate_limit_rpm"],
            "rate_limit_tpm": r["rate_limit_tpm"],
            "default_params": r["default_params"],
        })
    return out


@router.get("/catalogue/models/requests",
            dependencies=[Depends(requires("model.gate"))])
def list_model_requests(
    status: str = "pending",
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """The My Work queue: every model request this admin may decide.

    `status` is one of pending / approved / rejected / all.
    """
    from ..errors import invalid_action  # noqa: PLC0415

    wanted = (status or "pending").strip().lower()
    if wanted not in {"pending", "approved", "rejected", "all"}:
        raise invalid_action(message="status must be pending, approved, rejected or all.")
    items = _pending_model_requests(scoped, wanted)
    return {"requests": items, "count": len(items)}


class ModelDecisionIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


def _decide_model_request(scoped, request_id, *, approve: bool, note, files=None):
    from .. import ledger
    from ..errors import invalid_action

    req = _one(
        scoped,
        "SELECT id, subject_id, scope_path, requested_by, decision, justification "
        "  FROM helix_approval_request "
        " WHERE id = :r AND subject_type = 'model_registration'",
        r=request_id,
    )
    if req is None:
        raise not_found(message="No such model request.")
    if req.decision != "pending":
        raise invalid_action(
            message="This request is already " + req.decision + ".",
            remediation="Reload the queue — somebody has decided it.",
        )
    scopes = tuple(getattr(scoped.principal, "scope_paths", ()) or ())
    if not _scope_covered(scopes, req.scope_path):
        raise not_found(message="No such model request.")

    if not (note or "").strip() and not files:
        raise invalid_action(
            message="A reason is required to decide a model request.",
            remediation="Say why, or attach the approval evidence.",
        )

    decider = scoped.principal.user_id
    decision = "approved" if approve else "rejected"
    self_approved = str(decider) == str(req.requested_by)
    from .approval_record import store_evidence  # noqa: PLC0415

    # Not a product, so not the product/stage/version layout — but still filed
    # by what it is about rather than by an id nobody searches for.
    evidence = store_evidence(
        scoped, request_id, files, subject=("model", str(req.subject_id)))

    scoped.session.execute(
        sqltext(
            "UPDATE helix_approval_request "
            "   SET decision = :d, reviewed_by = CAST(:by AS uuid), reviewed_at = now(), "
            "       self_approved = :self, "
            # AND ON THE SPINE, not only on the model row. `review_attachments`
            # is a MODEL column: it kept gate 5's evidence where nothing else
            # could read it, so "show me every decision with proof" had to know
            # about models specifically. The spine is where that question is
            # asked, and every surface writes here.
            "       attachments = CAST(:evidence AS jsonb), "
            "       justification = CASE WHEN CAST(:note AS text) IS NULL THEN justification "
            "           ELSE COALESCE(justification, '') || ' — ' || CAST(:note AS text) END, "
            "       updated_at = now() "
            " WHERE id = :r"
        ),
        {"r": request_id, "d": decision, "by": str(decider),
         "self": self_approved, "note": note,
         "evidence": json.dumps({"files": evidence}) if evidence else None},
    )
    scoped.session.execute(
        sqltext(
            """
            UPDATE platform_model_registry
               SET approval_status = :approval,
                   status = :status,
                   -- Kept in step with `status`: Agent Fabric's readers
                   -- filter on `is_active`, Helix's on `status`. An approved
                   -- model must appear in BOTH pickers, not one.
                   is_active = :active,
                   reviewed_by = CAST(:by AS uuid), reviewed_at = now(),
                   review_comments = :note,
                   review_attachments = CAST(:evidence AS json),
                   updated_at = now()
             WHERE id = :m
            """
        ),
        # APPROVED LANDS ACTIVE, not merely 'approved': the request could not
        # be submitted without a passing connection test, so the endpoint is
        # already proven to answer — approval is the last gate, and a model a
        # person just approved should be usable rather than showing
        # `inactive` until somebody presses Test a second time.
        # Rejected is DECOMMISSIONED, not deleted and not left `proposed`:
        # recorded and unbindable, and out of every queue.
        {"m": req.subject_id,
         "approval": "approved" if approve else "rejected",
         "status": "active" if approve else "decommissioned",
         "active": approve,
         "by": str(decider), "note": note,
         "evidence": json.dumps({"files": evidence}) if evidence else None},
    )
    ledger.write(
        scoped,
        event_type="model.request_" + decision,
        actor=ledger.Actor(actor_type="user", actor_id=str(decider)),
        subject_kind="model_registration",
        subject_id=req.subject_id,
        payload={"request_id": str(request_id), "note": note,
                 "self_approved": self_approved,
                 "attachments": [e["filename"] for e in evidence]},
    )
    # BACK TO WHOEVER ASKED — in the shared decider, so approve and reject
    # carry it once rather than each remembering to. Before the return, which
    # is where the first attempt at this did NOT put it.
    notify(scoped, recipient=req.requested_by,
           kind="model.approved" if approve else "model.rejected",
           subject_type="model_registration", subject_id=req.subject_id,
           title=("Your model request was approved." if approve
                  else "Your model request was not approved."),
           link="/catalogue/models")

    return {"request_id": str(request_id), "model_id": str(req.subject_id),
            "decision": decision,
            "attachments": [{"filename": e["filename"], "size": e["size"]}
                            for e in evidence]}


@router.post("/catalogue/models/requests/{request_id}:approve",
             dependencies=[Depends(requires("model.gate"))])
def approve_model_request(
    request_id: uuid.UUID,
    reason: str = Form(default=""),
    attachments: list[UploadFile] = File(default=[]),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Approve one request — the model serves BOTH products it names.

    MULTIPART, because the decision may carry evidence: the screenshot, the
    approval mail, the signed note. The reason is mandatory; an attachment
    may stand in for it, which is the rule Agent Fabric's own dialog applies.
    """
    out = _decide_model_request(
        scoped, request_id, approve=True, note=reason, files=attachments)
    scoped.session.commit()
    return out


@router.post("/catalogue/models/requests/{request_id}:reject",
             dependencies=[Depends(requires("model.gate"))])
def reject_model_request(
    request_id: uuid.UUID,
    reason: str = Form(default=""),
    attachments: list[UploadFile] = File(default=[]),
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Reject one request. The row is decommissioned — recorded, unbindable.

    A rejection needs its reason MORE than an approval does: it is the only
    thing the requester has to act on.
    """
    out = _decide_model_request(
        scoped, request_id, approve=False, note=reason, files=attachments)
    scoped.session.commit()
    return out


@router.post("/catalogue/models/requests:approve-all",
             dependencies=[Depends(requires("model.gate"))])
def approve_all_model_requests(
    body: ModelDecisionIn | None = None,
    scoped: TenantSession = Depends(get_scoped),
) -> dict[str, Any]:
    """Approve everything in this admin's queue — gate 5's Approve All.

    Same guard, same per-item code path, one call. Failures are named rather
    than aborting the rest.
    """
    note = body.note if body else None
    approved, failed = [], []
    for item in _pending_model_requests(scoped):
        try:
            out = _decide_model_request(
                scoped, uuid.UUID(item["request_id"]), approve=True, note=note,
                files=None)
            approved.append(out["request_id"])
        except Exception as exc:  # noqa: BLE001 — every refusal is one case
            failed.append({"request_id": item["request_id"],
                           "why": str(exc)[:200]})
    scoped.session.commit()
    return {"approved": approved, "failed": failed,
            "count": len(approved)}


def _probe_connection(*, provider: str, model_name: str,
                      base_url: str | None, api_key: str | None) -> dict[str, Any]:
    """One minimal real call, with NOTHING stored — the pre-request check.

    Same validation ladder as registration, so "test passed" and "request
    accepted" can never disagree about what a valid endpoint is.
    """
    from ..model import client as model_client

    prov = PROVIDERS.get(provider)
    if prov is None:
        return {"ok": False,
                "detail": f"{provider!r} is not a supported provider.",
                "remediation": f"Choose one of: {', '.join(PROVIDERS)}."}
    url = base_url or prov["base_url"]
    if not url:
        return {"ok": False,
                "detail": f"{prov['label']} requires an explicit base URL.",
                "remediation": prov.get("note") or "Supply the endpoint URL."}
    if not (model_name or "").strip():
        return {"ok": False, "detail": "A model name is required."}
    return model_client.probe(base_url=url, api_key=api_key, model_name=model_name)


class ModelProbeIn(BaseModel):
    provider: str
    model_name: str
    base_url: str | None = None
    #: Held only for the single probe call. Nothing is written anywhere.
    api_key: str | None = None


@router.post("/catalogue/models:test-connection",
             dependencies=[Depends(requires("model.manage"))])
def test_model_connection(body: ModelProbeIn) -> dict[str, Any]:
    """Test an endpoint BEFORE anything exists — the Request form's gate.

    Stateless on purpose: no registration, no vault write, no row. The same
    check runs again inside `:request`, so passing here is a preview of the
    submission's own floor rather than a separate opinion.
    """
    return _probe_connection(
        provider=body.provider, model_name=body.model_name,
        base_url=body.base_url, api_key=body.api_key)
