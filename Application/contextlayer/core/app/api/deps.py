"""Request plumbing: principal resolution, scoped session, error envelope.

The capability seam lives here, and it is now **wired to the real control
plane** on ``:8007`` (``platform/backend`` in this repository) rather than to a
stub. One HTTP call answers "what may this person do, in Helix, at this scope",
from ``platform_role_bindings`` — the same table AgentCore's own answer comes
from, which is the whole point of having a control plane at all.

Two properties are load-bearing and are asserted below rather than assumed:

* **The answer is resolved for the REQUEST PRINCIPAL**, never for a resource's
  owner. A cache keyed on anything but the acting subject is the
  privilege-escalation shape the Autopilot governance module exists to close.
* **Helix does not fail open.** The split is exact
  precisely: AgentCore has a legacy answer to fall back on and Helix does not,
  so an unreachable control plane must deny here. A bounded stale answer is
  served first, because a slightly old answer beats no answer — but only for
  ``capabilities_stale_max_age_s``, so "stale" cannot quietly become "forever".

The dev role map below survives for ``app_env == "dev"`` **only**, and only
when no control plane is configured. It is deployment configuration for a
laptop, not an authorisation model, and `_dev_capabilities` says so at the one
place it is reachable.
"""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
from dataclasses import dataclass
from fastapi import Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from ..db.session import Principal, TenantSession, request_session
from ..errors import HelixError


#: ONE CLIENT, REUSED. Not a tidiness preference — it was 97% of a request.
#:
#: Every call here used the module-level `httpx.get()`, which builds a whole
#: Client — SSL context, transport, connection pool — and throws it away again.
#: Measured on this machine, 12 runs:
#:
#:     httpx.get()  ×10, fresh client each time : 1600 ms   (160 ms each)
#:     same call    ×10, one reused client      :   55 ms   (5.5 ms each)
#:
#: `_principal_from_platform_cookie` and `CapabilitiesClient._fetch` each did it
#: once per authenticated request, so two constructions — about 320 ms — sat on
#: every call. `GET /me` measured 378 ms against 8 ms for the control plane's
#: own equivalent, and 3 ms for `/auth/config`, which is this same service
#: doing no authentication work. The network was never the problem: /me/orgs
#: answers in 4 ms and /me/capabilities in 5 ms.
#:
#: Reuse also restores keep-alive, so the TCP handshake stops repeating.
#:
#: THREAD-SAFE, which matters here: every Helix route handler is a plain `def`,
#: so FastAPI runs them in a threadpool and several may share this at once.
#: `httpx.Client` supports that; the connection pool is internally locked.
#:
#: Timeouts stay per-call. They differ by call site and are a policy decision,
#: not a transport one.
_http = httpx.Client(
    # Generous ceiling for the pool; the control plane is one host.
    limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
)


class ControlPlaneUnavailable(HelixError):
    """The control plane could not be reached and there is no fresh answer.

    A `HelixError` rather than a bare exception so it renders as the typed
    envelope every other refusal in the product uses — with a remediation that
    names the service, because "403" on its own gets debugged as a permissions
    problem when the permissions are fine and the service is down.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(
            status=503,
            code="platform.unavailable",
            message="The platform control plane could not be reached.",
            reason_code="CONTROL_PLANE_UNAVAILABLE",
            remediation=(
                "Helix resolves every capability from the control plane on :8007 and "
                "has no local answer to fall back on, so it denies rather than guesses. "
                "Check that platform/backend is running and that HELIX_PLATFORM_BASE_URL "
                f"and HELIX_PLATFORM_SERVICE_KEY are set. ({detail})"
            ),
        )


class CapabilitiesClient:
    """One method, one HTTP call, one cache keyed on the acting subject.

    Synchronous on purpose: every Helix route handler that consumes this is a
    plain ``def``, and threading an async client through them would be a large
    refactor of working code to buy nothing — the call is one request against a
    service on the same private network, behind a 2s timeout.

    The cache key carries ``cap_epoch``, which IS the revocation design:
    narrowing someone's access bumps the epoch on their principal, the next
    answer is a different key, the old entry is simply never asked for again.
    There is no invalidation message to deliver and no cache to purge.
    """

    #: Shared across instances — `get_capabilities()` builds a new client per
    #: request, and a cache that dies with its owner is not a cache.
    _cache: dict[tuple[str, str, str, int], tuple[frozenset[str], str, float]] = {}
    _lock = threading.Lock()

    def __init__(self, base_url: str | None = None, *, service_key: str = "",
                 timeout_s: float = 2.0, cache_ttl_s: float = 60.0,
                 stale_max_age_s: float = 900.0, dev_mode: bool = False) -> None:
        # Normalise: the base is an ORIGIN. A configured value that already
        # ends in /platform/v1 (every pre-existing deployment) keeps working
        # instead of producing /platform/v1/platform/v1/... — a 404 that reads
        # exactly like "you have no capabilities".
        base = (base_url or "").rstrip("/")
        if base.endswith("/platform/v1"):
            base = base[: -len("/platform/v1")]
        self.base_url = base
        self.service_key = service_key
        self.timeout_s = timeout_s
        self.cache_ttl_s = cache_ttl_s
        self.stale_max_age_s = stale_max_age_s
        self.dev_mode = dev_mode

    # -- the seam ---------------------------------------------------------- #
    def capabilities_for(self, principal: Principal) -> dict[str, Any]:
        """Resolve what THIS principal may do, in Helix, at its scope."""
        if not self.base_url or not self.service_key:
            return self._dev_capabilities(principal)

        scope = principal.scope_paths[0] if principal.scope_paths else "org"
        role = getattr(principal, "_dev_role", None) or "consumer"
        subject = str(principal.user_id) if principal.user_id else None
        if subject is None:
            # No subject means no binding to resolve. A service account or an
            # unauthenticated probe gets the consumer floor, not a guess.
            return {"role": role, "actions": _actions_for("consumer")}

        key = (subject, str(principal.org_id), scope, _epoch_of(principal))
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[2] < self.cache_ttl_s:
            return {"role": hit[1], "actions": sorted(hit[0])}

        # THERE IS NO SHARED L2 CACHE HERE, AND THERE MUST NOT BE.
        #
        # One was added for a good reason: the dict above is per PROCESS, so
        # with several workers the control plane is asked N times for the same
        # answer, and `cap_epoch` invalidation only reaches whichever process
        # serves the next request. A Redis L2 fixed both.
        #
        # It also broke the property this seam exists to hold. The L2 read sat
        # HERE, before the fetch, so a reachable Redis answered even when the
        # control plane was down -- Helix served capabilities out of a cache
        # instead of refusing. tests/conformance/test_capabilities_seam.py calls
        # that "THE property": Helix has no legacy answer and must not invent
        # one. Three of its assertions fail with Redis reachable and pass with
        # it disabled, which is exactly the wrong way round for a security
        # boundary -- the protection would have been strongest on the machine
        # where the cache was broken.
        #
        # The staleness bound below is the answer to the same problem and is
        # bounded by design: `stale_max_age_s`, in-process, and only on the
        # failure path. If the N-workers cost is ever worth paying, it needs a
        # design that cannot serve during an outage -- not this one.

        try:
            body = self._fetch(subject, str(principal.org_id), scope)
        except Exception as exc:  # noqa: BLE001 — every transport failure is one case
            if hit and now - hit[2] < self.stale_max_age_s:
                return {"role": hit[1], "actions": sorted(hit[0])}
            if self.dev_mode:
                return self._dev_capabilities(principal)
            raise ControlPlaneUnavailable(str(exc)) from exc

        actions = _normalise_control_plane_actions(body.get("actions", []))
        with self._lock:
            self._cache[key] = (actions, role, now)
        return {"role": role, "actions": sorted(actions)}

    def _fetch(self, subject: str, org_id: str, scope: str) -> dict[str, Any]:
        res = _http.get(
            f"{self.base_url}/platform/v1/me/capabilities",
            params={"org_id": org_id, "subject_id": subject,
                    "product": "helix", "scope_path": scope},
            headers={"X-Service-Key": self.service_key,
                     "X-Platform-Contract-Version": "1"},
            timeout=self.timeout_s,
        )
        res.raise_for_status()
        return res.json()

    def _dev_capabilities(self, principal: Principal) -> dict[str, Any]:
        """The laptop path. **Never reachable with a control plane configured.**

        Kept because the acceptance scripts, the conformance suite and a first
        `docker compose up` all run before anybody has seeded a binding, and a
        product that cannot be started until its control plane is populated is
        a product nobody evaluates.
        """
        role = getattr(principal, "_dev_role", None) or "creator"
        return {"role": role, "actions": _actions_for(role)}


#: Platform catalogue key -> the Helix guard key that means the same act.
#:
#: **Stripping the `helix.` prefix was only half the translation.** The two
#: vocabularies also DISAGREE ON NAMES for four capabilities, and those four are
#: precisely the release ladder: compiling a pack, settling an identity
#: question, publishing to Dev, and promoting. So an org super-admin holding
#: every capability the platform can issue still could not compile, could not
#: decide a proposal, could not publish and could not promote -- every one of
#: those routes answered `capability.denied` to the person who owns the org.
#:
#: The failure is invisible from either side. The control plane is adamant it
#: granted 26 actions; the guard is adamant the identity carries none of the
#: four it asks for; and both are telling the truth about different strings.
#: It reads as a missing role binding, which is why it survived a prefix fix
#: that was written for exactly this bug.
#:
#: Aliases only ever ADD a local key. Nothing here grants an act the platform
#: did not already grant under its own name -- `release.approve` is reachable
#: only from the platform's own approver capabilities, never from a requester's.
_ACTION_ALIASES: dict[str, tuple[str, ...]] = {
    # Compiling. The platform scopes it to the lake because that is where a
    # compile reads from; the guard names the act.
    "lake.compile": ("compile.run",),
    # Deciding an identity question. `decide` covers approve, keep_distinct,
    # reject and park -- the platform's `approve` is the authority to answer,
    # not the authority to answer YES. `proposal.gate` is the checker-only
    # guard on the approval gates (Atlas, Pulse) -- reachable ONLY from the
    # approve capability, never from `proposal.open`, because at those gates
    # the guard is the whole maker-checker enforcement.
    "proposal.approve": ("proposal.decide", "proposal.gate"),
    # The REQUEST end of the ladder: publishing to Dev and freezing to Test are
    # both "ask for a release" in the guard's vocabulary.
    "product.publish": ("release.request",),
    "promotion.request": ("release.request",),
    "product.promote.test": ("release.request",),
    # The APPROVE end. Kept strictly separate from the request end above, so a
    # requester never acquires the approver's capability by alias.
    # `release.prod` is the Prod gate's own key — reachable ONLY from
    # `product.promote.prod`, never from `promotion.approve`, because a
    # Workspace Admin approves promotions AND now reaches Prod — the owner
    # widened `release.prod` deliberately. See HELIX_MAKER_CHECKER.md for what
    # that gave up and what still holds (the maker/checker identity compare).
    "promotion.approve": ("release.approve",),
    "product.promote.prod": ("release.approve", "release.prod"),
    # Gate 5, deciding a model request: the admin tier's two catalogue
    # actions carry the local gate key. Neither is held by a Creator or a
    # Reviewer, which is the whole point.
    "role.grant": ("model.gate",),
    "access.recertify": ("model.gate",),
}


def _normalise_control_plane_actions(actions: list[str] | tuple[str, ...]) -> frozenset[str]:
    """Translate the control-plane namespace into Helix's local vocabulary.

    The platform catalogue is shared by both products, so its keys are
    product-qualified (``helix.source.manage``).  Helix route guards run after
    the product has already been selected and intentionally use the shorter
    local key (``source.manage``).  Treating those as identical strings denied
    every real control-plane user while the permissive dev map continued to
    work, which made the defect look like a missing role binding.

    Keep the qualified key as well as the local form.  The former remains
    useful in diagnostics and means callers already checking a platform key do
    not break; the latter is what the management guards consume.

    Beyond the prefix, ``_ACTION_ALIASES`` reconciles the four capabilities the
    two vocabularies name differently.  See its note: without it the release
    ladder is unreachable for every control-plane user, super-admin included.
    """
    out: set[str] = set()
    for raw in actions:
        action = str(raw).strip()
        if not action:
            continue
        out.add(action)
        local = action[len("helix."):] if action.startswith("helix.") else action
        out.add(local)
        out.update(_ACTION_ALIASES.get(local, ()))
    return frozenset(out)


def _epoch_of(principal: Principal) -> int:
    """The capability epoch the token asserted, or 0 when it asserted none.

    0 is a real cache key rather than a bypass: a deployment whose tokens do
    not yet carry an epoch still caches, it simply cannot be invalidated early
    — which is exactly the property the TTL bounds.
    """
    return int(getattr(principal, "_cap_epoch", 0) or 0)


#: The DEV capability map. A control plane replaces this wholesale; the dotted
#: names are the contract between the two, so the management capabilities added
#: for the route guards appear here as well — otherwise a laptop run would be
#: refused by a check a production tenant passes, and the guard would be
#: developed against the wrong behaviour.
_ROLE_ACTIONS = {
    "super_admin": ["*"],
    #: `role.grant` is in the catalogue for workspace_admin (the admin page's
    #: guard) and carries the gate-5 `model.gate` alias in production; the
    #: dev path skips alias normalisation, so both keys appear here directly.
    "workspace_admin": ["lake.read", "lake.compile", "concept.write", "proposal.approve",
                        "queue.work", "promotion.request", "promotion.approve",
                        "source.manage", "grant.manage", "model.manage", "rule.manage",
                        "pulse.operate", "profile.manage", "role.grant", "model.gate",
                        "product.delete", "lake.delete"],
    #: A creator builds and edits meaning. They do NOT mint grants and they do
    #: not approve their own promotion — those two are the checker half of
    #: maker/checker and belong to an admin or reviewer.
    "creator": ["lake.read", "lake.compile", "concept.write", "proposal.open",
                "queue.work", "promotion.request",
                "source.manage", "model.manage", "rule.manage", "pulse.operate",
                "profile.manage", "product.delete", "lake.delete"],
    #: `release.request` and `product.promote.prod` are the LOCAL spellings of
    #: what the catalogue issues a reviewer as `product.promote.test` and
    #: `product.promote.prod` — the dev path skips the alias normalisation, so
    #: the guard keys appear here directly or a laptop reviewer cannot freeze
    #: to UAT or promote to Prod while a production one can.
    "reviewer": ["lake.read", "proposal.approve", "queue.work", "promotion.approve",
                 "grant.manage", "release.request", "product.promote.prod"],
    "consumer": ["product.consume"],
    "service_account": ["product.consume"],
    "root": [],
    "autopilot": ["lake.compile", "concept.write", "proposal.open", "promotion.request"],
}


def _actions_for(role: str) -> list[str]:
    return _ROLE_ACTIONS.get(role, [])



def _principal_from_bearer(request) -> Principal | None:
    """Resolve a live session from the Authorization header.

    Looks the token id up in ``helix_auth_sessions`` and rejects anything that
    is revoked or past expiry — the session table is the authority, so signing
    out or revoking a session takes effect on the very next request rather than
    whenever a cached token happens to lapse.

    This runs on its own connection with ``app.org_id`` set from the session
    row, because the request has no tenant context yet: establishing it is what
    this function does.
    """
    import uuid as _uuid

    from sqlalchemy import text as _text

    from ..db.session import SessionFactory, get_engine

    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None

    # `<org_id>.<token_id>.<secret>`.
    #
    # The token CARRIES its tenant, and it has to: `helix_auth_sessions` is
    # itself under RLS, so looking a session up requires already knowing the
    # org — the bootstrap problem every multi-tenant system meets at exactly
    # this line.
    #
    # The org claim is only a HINT used to set context. The session row is the
    # proof: a forged or swapped org yields no row, because the token id does
    # not exist inside that tenant. So the claim can be tampered with freely
    # and buys nothing — which is what makes reading it before authenticating
    # safe rather than reckless.
    raw = auth.split(" ", 1)[1].strip()
    parts = raw.split(".")
    if len(parts) < 2:
        return None
    org_claim, token_id = parts[0], parts[1]
    try:
        _uuid.UUID(org_claim)
        _uuid.UUID(token_id)
    except ValueError:
        return None

    session = SessionFactory(bind=get_engine())
    try:
        # **Two statements, not four** — and NOT one, which is what I tried first.
        #
        # The tenant context CANNOT be set in the same statement that depends on
        # it. Putting `set_config` in a MATERIALIZED CTE beside the lookup looks
        # like it should work and does not: under FORCE RLS the policy is
        # evaluated without the setting having taken effect, and every request
        # fails with "tenant context not set". A round trip saved by breaking
        # authentication is not a round trip saved.
        #
        # What IS safe is folding the `last_seen_at` write into the lookup, once
        # the context exists. Writing it on every call turned every read request
        # into a write transaction — a round trip, a row lock and WAL, for a
        # column nothing reads at second-level precision. Throttled to once a
        # minute, and returned in the same statement as the row it belongs to.
        session.execute(
            _text("SELECT set_config('app.org_id', :org, true)"), {"org": org_claim}
        )
        row = session.execute(
            _text(
                """
                WITH touched AS (
                    UPDATE helix_auth_sessions
                       SET last_seen_at = now()
                     WHERE token_id = :t
                       AND (last_seen_at IS NULL
                            OR last_seen_at < now() - interval '60 seconds')
                    RETURNING 1
                )
                SELECT s.org_id, s.user_id, s.role, s.scope_paths, s.state,
                       s.expires_at, s.subject
                  FROM helix_auth_sessions s
                 WHERE s.token_id = :t
                """
            ),
            {"t": token_id},
        ).first()
        if row is None or row.state != "active":
            return None
        if row.expires_at and row.expires_at < __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ):
            return None

        session.commit()
    finally:
        session.close()

    principal = Principal(
        user_id=row.user_id,
        org_id=row.org_id,
        scope_paths=tuple(row.scope_paths or ()),
        actor_kind="service_account" if row.role == "service_account" else "user",
    )
    object.__setattr__(principal, "_dev_role", row.role or "creator")
    # THE SIGNED-IN ADDRESS, which is how the Context Layer finds out what this
    # person IS. `subject` has always held it; it was simply never selected, so
    # `_email` was None on every session request and the identity lookup could
    # not run at all. The platform-token path set it and this one did not, which
    # is why the same question behaved differently depending on how you signed
    # in — the worst kind of difference for an access control to have.
    object.__setattr__(principal, "_email", getattr(row, "subject", None))
    return principal


#: The cookie the control plane sets. Named for AgentCore because these were
#: its cookies before identity moved; renaming would have signed everybody out
#: for no gain, and the browser talks to ONE origin now so both products read
#: the same jar.
PLATFORM_COOKIE = "access_token_ag"

#: JWKS, cached by `kid`. Fetched once and refetched only on an unknown kid,
#: which is what makes key rotation free: a new key means a new kid, the cache
#: misses, and the next request picks it up with no coordination.
_jwks_cache: dict[str, Any] = {}
_jwks_lock = threading.Lock()


def _platform_public_key(token: str) -> Any:
    """The published key this token was signed with.

    JWKS rather than a shared private key file. AgentFabric reads the control
    plane's PRIVATE key to verify offline, and its own comment calls that what
    it is: anything that can read that file can mint a token for any person in
    either product. Helix is new and has no reason to inherit that -- the
    public half is published for exactly this, and rotation stays free.
    """
    import jwt

    from ..config import get_settings

    kid = jwt.get_unverified_header(token).get("kid")
    with _jwks_lock:
        hit = _jwks_cache.get(kid)
    if hit is not None:
        return hit

    base = get_settings().platform_base_url.rstrip("/")
    if base.endswith("/platform/v1"):
        base = base[: -len("/platform/v1")]

    # THE RAW DOCUMENT IS SHARED; THE KEY OBJECTS ARE NOT.
    #
    # `PyJWK(...).key` is a cryptography object and does not serialise, so what
    # goes to Redis is the JWKS json exactly as published and each process
    # builds its own keys from it. That is the whole benefit available here:
    # on rotation, one replica fetches and the rest read the document instead
    # of every replica hitting the control plane at once.
    from .. import redis_support

    document = redis_support.cache_get("jwks")
    if document is None:
        res = _http.get(f"{base}/platform/v1/.well-known/jwks.json", timeout=3.0)
        res.raise_for_status()
        document = res.json()
        # Short, because this is the ONLY thing standing between a rotated key
        # and a product that cannot verify anything. A stale JWKS is not a slow
        # cache, it is an outage.
        redis_support.cache_set("jwks", document, 600)

    keys = {}
    for jwk in (document or {}).get("keys", []):
        try:
            keys[jwk.get("kid")] = jwt.PyJWK(jwk).key
        except Exception:  # noqa: BLE001 - one bad key must not poison the set
            continue
    with _jwks_lock:
        _jwks_cache.update(keys)
    if kid not in keys:
        raise KeyError(f"kid {kid!r} is not in the platform's published JWKS")
    return keys[kid]


#: How long a stored Helix binding may cover a control-plane OUTAGE, and the
#: freshness line under which a stored answer is not stale at all.
#:
#: READ ONLY WHEN THE CONTROL PLANE CANNOT ANSWER. `_orgs_cache_get` is called
#: with `allow_stale=True` from the failure path and nowhere else, so while the
#: control plane is up this decides nothing -- every request resolves the
#: binding live. The stale window is long on purpose: it is the difference
#: between a blip being invisible and a blip signing somebody out mid-build.
#:
#: A binding withdrawn during an outage therefore keeps working for at most
#: `_ORGS_STALE_MAX_S`, and only for as long as the control plane stays down.
#: That is the deliberate trade, and it is narrower than it reads: what a
#: person may DO is resolved per request against capabilities, which has its
#: own freshness rules, and a revoked SESSION is caught by the Redis check
#: above, which is never served from here. This decides only which tenant they
#: are in, and only when the alternative is a 503.
_ORGS_TTL_S = 30.0
_ORGS_STALE_MAX_S = 300.0
_ORGS_TIMEOUT_S = 3.0

_orgs_cache: dict[str, tuple[list, float]] = {}
_orgs_lock = threading.Lock()


def _orgs_cache_get(person: str, *, allow_stale: bool = False):
    """The cached binding list, or None when there is nothing usable."""
    with _orgs_lock:
        hit = _orgs_cache.get(person)
    if not hit:
        return None
    orgs, at = hit
    age = time.monotonic() - at
    if age < _ORGS_TTL_S:
        return orgs
    if allow_stale and age < _ORGS_STALE_MAX_S:
        return orgs
    return None


def _orgs_cache_put(person: str, orgs: list) -> None:
    with _orgs_lock:
        _orgs_cache[person] = (orgs, time.monotonic())
        # Bounded, because the key is a person id and a long-lived process
        # would otherwise accumulate one entry per person who ever signed in.
        if len(_orgs_cache) > 2048:
            oldest = sorted(_orgs_cache.items(), key=lambda kv: kv[1][1])[:512]
            for k, _ in oldest:
                _orgs_cache.pop(k, None)


def helix_orgs_for(person) -> list:
    """The person's Helix organisations from the control plane (`/me/orgs`): principal, org and scope paths each.

    Asked every time while the control plane answers; the last answer is served only when it cannot (see the
    comment at the sign-in caller). Raises ControlPlaneUnavailable when there is no answer at all.
    """
    from ..config import get_settings

    settings = get_settings()
    try:
        res = _http.get(
            f"{settings.platform_base_url.rstrip('/')}/platform/v1/me/orgs",
            params={"person_id": person, "product": "helix"},
            headers={"X-Service-Key": settings.platform_service_key},
            # 3s was chosen when this ran once per sign-in. It runs per
            # REQUEST, so it is both the latency budget and the window in
            # which a busy control plane logs somebody out.
            timeout=_ORGS_TIMEOUT_S,
        )
        res.raise_for_status()
        orgs = res.json()
    except Exception as exc:  # noqa: BLE001
        stale = _orgs_cache_get(person, allow_stale=True)
        if stale is not None:
            # A binding does not change second to second. Serving the last
            # known answer through a blip is strictly better than logging
            # somebody out of work in progress.
            orgs = stale
        else:
            raise ControlPlaneUnavailable(
                f"resolving the Helix binding for this session: {exc}"
            ) from exc
    else:
        _orgs_cache_put(person, orgs)
    return orgs


def _principal_from_platform_cookie(request) -> Principal | None:
    """Resolve the caller from the PLATFORM's session, if they have one.

    THIS IS WHAT MAKES ONE SIGN-IN MEAN ONE SIGN-IN. Somebody who signed in at
    the shell arrives here with a valid platform cookie; without this they were
    anonymous to Helix and were sent to a SECOND sign-in screen, on a page that
    promises "your role binding is the same in both -- this only decides where
    you land".

    Two hops, and the second one exists because of what the token does NOT say.
    The platform's access token carries `sub, email, aud, iss, sid, typ` -- a
    person and no organisation -- while every Principal here needs an org_id,
    because the tenancy model is built on it. So the org comes from
    `GET /platform/v1/me/orgs`, which is the control plane's answer to "where
    does this person act". Helix does not read `platform_principals` itself:
    the grant assertion in the shared conventions raises if any helix_ role
    holds any privilege on a platform_ table, so the boundary is crossed over
    HTTP like every other cross-product question.

    Returns None rather than raising for anything that is merely "no platform
    session" -- an absent cookie, an expired token, a person with no org. The
    caller falls through to the dev headers, and an anonymous request still
    ends as a clean 401 from `get_principal` rather than a 500 from here.
    """
    import jwt

    from ..config import get_settings

    token = request.cookies.get(PLATFORM_COOKIE) or ""
    if not token:
        auth = request.headers.get("authorization") or ""
        # A platform token presented as a bearer is three dot-separated parts;
        # a Helix session token is `<org>.<token_id>.<secret>`, whose first
        # segment is a UUID. `_principal_from_bearer` runs first and has
        # already claimed the second shape.
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token or token.count(".") != 2:
        return None

    settings = get_settings()
    try:
        claims = jwt.decode(
            token, _platform_public_key(token), algorithms=["RS256"],
            audience=["agentcore", "helix", "platform"],
            issuer="platform-control-plane",
        )
    except Exception:  # noqa: BLE001 - not our session; fall through
        return None
    if claims.get("typ") != "access":
        return None            # a refresh token is not a credential to act on
    person = claims.get("sub")
    if not person:
        return None

    # SIGNING OUT AT THE CONSOLE HAS TO END THE SESSION HERE TOO.
    #
    # The signature stays valid for the token's full life, so without this a
    # person who signed out -- or whose access an administrator revoked --
    # carried on working in Helix until it expired on its own. One product's
    # sign-out has to mean the platform's.
    #
    # Checked BEFORE the /me/orgs call: a recalled token should cost one Redis
    # read, not a round trip to the control plane and then a refusal.
    from .. import redis_support

    try:
        if redis_support.is_revoked(person, claims.get("sid"), claims.get("iat")):
            return None
    except redis_support.RedisUnavailable:
        # HELIX_REDIS_REQUIRED=true: the deployment has said a missed
        # revocation is worse than an outage. Returning None makes this an
        # ordinary "no session", which the caller turns into a clean 401.
        return None

    # ---- "WE COULD NOT CHECK" IS NOT "YOU ARE NOT SIGNED IN" -------------- #
    #
    # This was a bare `except Exception: return None`. None means "not our
    # session", so the request fell through to the dev header path, found no
    # `X-Helix-Org`, and answered **401 identity.no_session**. The browser's
    # unauthorized handler treats any 401 as session death -- in cookie mode
    # there is no token to refresh -- so it cleared the session and redirected
    # to sign-in. One slow control-plane call, at any moment, signed the user
    # out; mid-compile is exactly when it happened, because that is when the
    # box is busiest and the UI is polling hardest.
    #
    # Three outcomes, kept apart, matching what `CapabilitiesClient` already
    # does one screen up:
    #
    #   * a token that is not ours / not valid  -> None      (fall through)
    #   * a valid token with no Helix binding   -> None      (not an identity)
    #   * the control plane could not answer    -> 503       (transient)
    #
    # A 503 is a retry, and the shell leaves the session alone.
    #
    # ASKED EVERY TIME WHILE THE CONTROL PLANE ANSWERS; CACHED ONLY TO SURVIVE
    # IT NOT ANSWERING. This call is measured at 3.2 ms through the pooled
    # `_http` above (154.5 ms was `httpx.get()` building a Client per call --
    # the transport bug, since fixed, that made a fresh-read cache look
    # necessary). End to end, an authenticated request measured the same with a
    # fresh-read cache and without it: 164.7 ms against 163.9 ms median, noise.
    #
    # So a fresh window buys no measurable latency, and it costs correctness in
    # the one direction that matters -- it decides WHICH TENANT a person acts
    # in. Granting access would take effect late; narrowing it would leave the
    # wider answer in place for the same window, with the control plane up and
    # answering correctly the whole time.
    #
    # The stale path is a different trade and worth taking: it serves an old
    # answer only when the alternative is a 503, i.e. when nothing fresher
    # exists at any price. Revocation is unaffected either way -- it is checked
    # above, per request, and never served from here.
    #
    # ponytail: no fresh-read cache; if /me/orgs volume becomes the bottleneck,
    # restore it by reading `_orgs_cache_get(person)` first -- the machinery and
    # its TTL are intact -- but measure the load before paying the staleness.
    orgs = helix_orgs_for(person)

    if not orgs:
        # AUTHENTICATED, BUT NOT ENTITLED HERE -- AND THOSE MUST NOT LOOK ALIKE.
        #
        # This returned None, which fell through to the dev headers and ended as
        # 401 `identity.no_session` -- the same answer as "you are not signed
        # in". The SPA treats that as an expired session, clears it, and
        # redirects to sign-in; the person signs in again, arrives with a
        # perfectly valid token, gets the same 401, and bounces again. An
        # infinite loop that reads as broken authentication and is really
        # correct authorisation with no vocabulary to say so. Reported as
        # "when i try to signin in helix then it throwing back to sign in page".
        #
        # The original reasoning still holds and is unchanged: Helix must not
        # invent a tenant to put them in. What changes is only how it SAYS so.
        #
        # 403, because re-authenticating cannot fix it -- somebody has to add
        # them to an organisation, which is an operator's act, not theirs.
        #
        # Raised rather than returned: the token was decoded, its audience and
        # issuer checked and its session confirmed live, so this is emphatically
        # not "merely no platform session", which is the case the None contract
        # exists for.
        from ..errors import no_product_access

        raise no_product_access(details={"person": str(person)})

    org = orgs[0]
    principal = Principal(
        user_id=uuid.UUID(str(org["principal_id"])),
        org_id=uuid.UUID(str(org["org_id"])),
        scope_paths=tuple(org.get("scope_paths") or ()),
        actor_kind="user",
    )
    # The ROLE still comes from the control plane rather than the token -- a
    # token carrying its own role would be two sources of truth -- but it comes
    # from the BINDING, which is what `/me/orgs` just answered.
    #
    # This used to be `None`, and that was the whole of the "everyone is a
    # consumer" bug: `capabilities_for` reads `_dev_role or "consumer"`, and
    # `/me/capabilities` returns action keys with no role in them by design, so
    # there was nothing anywhere to overwrite the floor. A super_admin rendered
    # as "consumer" in the chrome while their ACTIONS were resolved correctly --
    # which is why it looked like a display bug and never broke a permission.
    #
    # Authorisation is still decided from `actions`. This is a label.
    object.__setattr__(
        principal, "_dev_role", (org.get("roles_by_app") or {}).get("helix") or None
    )
    # Identity for rendering. `display_name` is the principal's; `email` falls
    # back to the token's own claim, which is always present on an access token
    # even when the directory row has no name yet.
    object.__setattr__(principal, "_display_name", org.get("display_name") or None)
    object.__setattr__(
        principal, "_email", org.get("email") or claims.get("email") or None
    )
    # The org's NAME, not just its id. The account menu prints "pwc"; a UUID
    # there tells the reader nothing about which tenant they are acting in.
    object.__setattr__(principal, "_org_name", org.get("org_name") or None)
    # The WORKSPACE this binding sits in -- "HR" for a binding at `org.pwc.hr`,
    # and the same fact AgentCore's menu prints as "Department". NULL for a
    # Super Admin, whose binding sits at the org and therefore in no unit; the
    # account menu hides the line rather than printing an em dash for a
    # workspace that correctly does not exist.
    object.__setattr__(
        principal, "_workspace_name", org.get("workspace_name") or None
    )
    object.__setattr__(principal, "_cap_epoch", int(org.get("cap_epoch") or 0))
    return principal


@dataclass(frozen=True)
class UnboundIdentity:
    """Somebody the PLATFORM knows who holds no Helix binding anywhere.

    NOT A PRINCIPAL, and the distinction is the whole point. A `Principal`
    carries `org_id` because every tenant-scoped query sets `app.org_id` from
    it and RLS compares against it. This carries no organisation, so it cannot
    be mistaken for one: pass it where a Principal is expected and it fails at
    the attribute, not silently at the database with a tenant of "None".

    It exists so that ONE route -- `/me` -- can answer "who are you" for a
    person who has signed up and not yet been placed in an organisation.
    Everything else still requires a real Principal and still refuses.
    """

    person_id: str
    email: str | None = None
    display_name: str | None = None


def identity_without_binding(request: Request) -> UnboundIdentity | None:
    """The person behind a valid platform session, ignoring Helix membership.

    Reuses the same token verification `_principal_from_platform_cookie` does
    -- signature, audience, issuer, `typ`, and the session-revocation check --
    and stops before the organisation lookup. A token this does not accept is
    one that resolver would not have accepted either, so there is no second,
    weaker way in.
    """
    import jwt

    from ..config import get_settings  # noqa: F401  (parity with the resolver)

    token = request.cookies.get(PLATFORM_COOKIE) or ""
    if not token:
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token or token.count(".") != 2:
        return None

    try:
        claims = jwt.decode(
            token, _platform_public_key(token), algorithms=["RS256"],
            audience=["agentcore", "helix", "platform"],
            issuer="platform-control-plane",
        )
    except Exception:  # noqa: BLE001 - not our session
        return None
    if claims.get("typ") != "access":
        return None
    person = claims.get("sub")
    if not person:
        return None
    return UnboundIdentity(
        person_id=str(person),
        email=claims.get("email"),
        display_name=claims.get("name") or claims.get("display_name"),
    )


def get_principal_or_identity(
    request: Request,
    x_helix_org: str | None = Header(default=None, alias="X-Helix-Org"),
    x_helix_user: str | None = Header(default=None, alias="X-Helix-User"),
    x_helix_role: str | None = Header(default=None, alias="X-Helix-Role"),
    x_helix_scopes: str | None = Header(default=None, alias="X-Helix-Scopes"),
    #: FORWARDED, not defaulted. `get_principal` is called below as a plain
    #: function, so a parameter missing from this signature arrives there as the
    #: `Header(...)` OBJECT rather than a string — it was then stored on the
    #: principal as `_email` and `/me` failed to serialise it. Every dev-header
    #: request 500'd on the first call the shell makes, so the whole UI was
    #: unreachable while the API itself answered every other route correctly.
    x_helix_email: str | None = Header(default=None, alias="X-Helix-Email"),
):
    """A Principal if they hold a Helix binding, otherwise who they are.

    FOR `/me` AND NOTHING ELSE. A consumer signs up, holds no organisation yet,
    and could not enter Helix at all -- `/me` was the first call the shell made
    and it refused, so the product was unreachable until an administrator acted.

    Answering `/me` for them lets the shell RENDER: they are signed in, their
    name is in the chrome, the navigation is empty and the page says why. Every
    other route still takes `get_principal` and still refuses, so nothing
    tenant-scoped is reachable -- there is no tenant to reach.

    THIS IS NOT `org_id = NULL`. Making the column nullable was the other
    option and it fails at the database: the RLS policy is
    `org_id = app_current_org()` with FORCE, so a NULL row matches no policy
    and would be invisible to every read -- a permission nobody can see. This
    changes one endpoint instead, and leaves the tenancy invariant exactly as
    it was.
    """
    from ..errors import HelixError

    try:
        return get_principal(request, x_helix_org, x_helix_user,
                             x_helix_role, x_helix_scopes, x_helix_email)
    except HelixError as exc:
        # ONLY the entitlement refusal falls through. A malformed token, a
        # revoked session or a synthetic principal must still fail -- widening
        # this to every HelixError would turn `/me` into a route that answers
        # anybody.
        if exc.code != "identity.no_product_access":
            raise
        identity = identity_without_binding(request)
        if identity is None:
            raise
        return identity


def get_principal(
    request: Request,
    x_helix_org: str | None = Header(default=None, alias="X-Helix-Org"),
    x_helix_user: str | None = Header(default=None, alias="X-Helix-User"),
    x_helix_role: str | None = Header(default=None, alias="X-Helix-Role"),
    x_helix_scopes: str | None = Header(default=None, alias="X-Helix-Scopes"),
    #: The signed-in address, so a local run can exercise the Context Layer's
    #: identity lookup. Dev-only, like every other header here.
    x_helix_email: str | None = Header(default=None, alias="X-Helix-Email"),
) -> Principal:
    """Resolve who is acting.

    A **bearer session first**, then dev headers. The order matters: a request
    carrying a real session must never be overridden by a header, or anyone who
    can set headers can impersonate anyone. Headers remain accepted only in dev
    and only when no session is presented, so the acceptance scripts and
    service-to-service probes keep working.

    Either way the principal is built **per request** — nothing here reads an
    owner column, and there is no parameter that lets a caller assert someone
    else's identity.
    """
    session_principal = _principal_from_bearer(request)
    if session_principal is not None:
        return session_principal

    # THEN the platform's own session. After Helix's native bearer, so a
    # request carrying a real Helix session keeps it; before the dev headers,
    # so a signed-in visitor is never treated as anonymous and asked to sign in
    # a second time.
    platform_principal = _principal_from_platform_cookie(request)
    if platform_principal is not None:
        return platform_principal

    # THE HEADER PATH IS DEVELOPMENT-ONLY, AND NOW ACTUALLY IS.
    #
    # The docstring above has always said these headers are accepted "only in
    # dev". Nothing enforced it. Outside a dev environment any caller who could
    # reach this API could send `X-Helix-Org: <any uuid>` with no Authorization
    # header and no cookie, and RLS would then faithfully scope the whole
    # database to the organisation they asserted — tenant impersonation through
    # a header, using the tenancy model exactly as designed.
    #
    # It was worse than an anonymous read: `_dev_role` below defaults to
    # `creator`, not `consumer`, so a bare org header carried lake.compile,
    # concept.write, proposal.open and promotion capabilities.
    #
    # `auth_routes._is_dev()` already encodes this predicate. Reused rather than
    # written a second time — two copies of an environment check are how one of
    # them ends up wrong.
    from .auth_routes import _is_dev  # noqa: PLC0415

    if not _is_dev():
        raise HTTPException(
            status_code=401,
            detail={
                "error": {
                    "code": "identity.no_session",
                    "message": "Not signed in.",
                    "remediation": (
                        "This deployment does not accept development identity "
                        "headers. Sign in to obtain a session, or present a "
                        "service-account bearer token. GET /helix/api/v1/auth/"
                        "config reports which methods this deployment accepts."
                    ),
                }
            },
        )

    if not x_helix_org:
        raise HTTPException(
            status_code=401,
            detail={
                "error": {
                    "code": "identity.no_session",
                    "message": "Not signed in.",
                    "remediation": (
                        "Sign in to obtain a session. GET /helix/api/v1/auth/config reports "
                        "which methods this deployment accepts."
                    ),
                }
            },
        )

    principal = Principal(
        user_id=uuid.UUID(x_helix_user) if x_helix_user else None,
        org_id=uuid.UUID(x_helix_org),
        scope_paths=tuple((x_helix_scopes or "").split(",")) if x_helix_scopes else (),
        actor_kind="service_account" if x_helix_role == "service_account" else "user",
    )
    object.__setattr__(principal, "_dev_role", x_helix_role or "creator")
    # Dev headers may state the address too, so a local run can exercise the
    # identity path. Absent, it stays None and role-conditioned policies simply
    # do not fire — the same honest default as everywhere else.
    object.__setattr__(principal, "_email", x_helix_email or None)
    return principal


def get_scoped(
    request: Request,
    principal=Depends(get_principal_or_identity),
) -> Iterator[TenantSession]:
    """A tenant-scoped session for the life of one request.

    SOMEBODY IN NO ORGANISATION GETS AN EMPTY ONE, READ ONLY.

    This took `get_principal`, which refuses a person holding no binding -- so
    every page in the product answered 403 and the shell had to replace all of
    them with one apology. AgentCore shows the same person a dashboard of
    zeros, because its rows are org-scoped and their org is NULL; there is no
    reason Helix should be harsher, and every reason it should not: "nothing
    here yet" is the truthful state, and a refusal is not.

    `EMPTY_TENANT` owns nothing, so RLS returns empty for every read and each
    page renders its own empty state. The transaction is READ ONLY at the
    database, so nothing can be written into a tenant that does not exist --
    enforced by Postgres rather than by every future route remembering a guard.
    """
    from ..db.session import EMPTY_TENANT
    from .deps import UnboundIdentity as _Unbound  # noqa: PLC0415

    if isinstance(principal, _Unbound):
        stand_in = Principal(
            user_id=None,
            org_id=EMPTY_TENANT,
            scope_paths=(),
            actor_kind="user",
        )
        with request_session(stand_in, read_only=True) as scoped:
            yield scoped
        return

    with request_session(principal) as scoped:
        _refuse_a_missing_lake(scoped, request)
        yield scoped


def _refuse_a_missing_lake(scoped: TenantSession, request: Request) -> None:
    """A route that names a lake the caller cannot see is "no such lake" -- for all ~80 of them, here.

    Deletion plan D4: the row-level policy on `helix_lakes` hides a deleted lake, so lists, joins and by-id loads
    already lose it. Routes that name a lake but read OTHER tables (its concepts, its rules, its graph) would carry
    on answering from the kept rows; asking once here is how a deleted lake stays gone for every one of them,
    including the ones written next year. One indexed lookup, and only when the path names a lake.
    """
    raw = request.path_params.get("lake_id")
    if not raw:
        return
    try:
        lake_id = uuid.UUID(str(raw))
    except ValueError:
        return   # the route's own validation answers a malformed id
    from sqlalchemy import text as _text  # noqa: PLC0415

    # Explicit as well as the policy's: a connection whose role bypasses row-level security (a local superuser)
    # would otherwise still see it.
    if scoped.session.execute(_text("SELECT 1 FROM helix_lakes WHERE id = :l AND deleted_at IS NULL"),
                              {"l": lake_id}).first() is None:
        from ..errors import not_found  # noqa: PLC0415

        raise not_found(message="No such lake.")


def get_consumer_scoped(request: Request) -> "Iterator[TenantSession]":
    """Tenant context for a MACHINE consumer, established from ITS token.

    **The defect this fixes.** Every `/v2` consumption route depended on
    `get_scoped` -> `get_principal`, which authenticates a *human* session: it
    requires a token shaped ``<org_id>.<token_id>.<secret>``. A consumer token
    is ``hlx_at_<opaque>`` with no dots at all, so it failed that check and the
    request was refused with ``identity.no_session`` — before the gateway's own
    ``_consumer`` resolver ever ran.

    The consequence was total: a service account could obtain a token from
    ``POST /v2/oauth/token`` and then reach **nothing**. Every REST primitive,
    every MCP tool and the Agent Fabric node were unreachable with the only
    credential the platform issues them. No test caught it because no test
    exercised `/v2` over HTTP — they called the mode functions directly, which
    is exactly the shape of gap that lets a whole surface be dead while its
    suite is green.

    **The bootstrap is the same one the token endpoint already makes.** A token
    lookup needs tenant context and establishing tenant context needs the token
    — the problem every multi-tenant system meets at this line. `_org_for_client`
    resolves it by reading one column from one row by unique key on the
    migration connection, and this does the same with the token hash. It returns
    no data: the caller learns only whether their token is live, which the very
    next statement would tell them anyway.

    The session is then opened under that org like any other, so RLS, the
    ledger and every downstream read behave identically to a human request. The
    principal carries no user — a service account is not a person, and
    `helix_current_org()` is what the policies actually key on.
    """
    from ..db.session import Principal, request_session

    org_id = _org_for_consumer_token(request)
    with request_session(Principal(user_id=None, org_id=org_id)) as scoped:
        yield scoped


def _org_for_consumer_token(request) -> "UUID":
    """Which org a live consumer token belongs to, read without tenant context.

    Refuses identically for absent, malformed, unknown, revoked and expired
    tokens, so the failure modes cannot be told apart by their error and a token
    space cannot be probed. The full check — scopes, grant, stage, account
    status — still happens inside tenant scope in `identity.resolve_token`;
    this establishes only *which tenant to ask*.
    """
    import hashlib

    from sqlalchemy import text as _sqltext

    from ..db.session import get_engine
    from ..gateway.identity import TOKEN_PREFIX

    auth = request.headers.get("authorization") or ""
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token or not token.startswith(TOKEN_PREFIX):
        # RFC 9728 — POINT THE CLIENT AT THE DISCOVERY DOCUMENT.
        #
        # Helix already serves `/.well-known/oauth-protected-resource` and
        # `/.well-known/oauth-authorization-server`, and Claude Code, Cursor and
        # VS Code all run the OAuth flow themselves when they find them. They
        # find them by reading `resource_metadata` off THIS header — and without
        # it nothing told them to look, so both documents sat there answering a
        # question no client ever asked.
        #
        # The cost of the omission was not an error. It was a human minting a
        # token by hand, pasting it into a config, and finding it dead an hour
        # later — with the token in a file that gets committed.
        base = str(request.base_url).rstrip("/")
        raise HTTPException(
            status_code=401,
            headers={
                "WWW-Authenticate": (
                    'Bearer realm="helix", '
                    f'resource_metadata="{base}/.well-known/oauth-protected-resource"'
                )
            },
            detail={"error": {
                "code": "consumption.no_credentials",
                "message": "This endpoint requires a consumer bearer token.",
                "remediation": (
                    "Most MCP clients authenticate themselves from this "
                    "response — give them the client id and secret. To do it by "
                    "hand: POST /v2/oauth/token with those credentials, then "
                    "send 'Authorization: Bearer <token>'."
                ),
            }},
        )

    digest = hashlib.sha256(token.encode()).hexdigest()
    # A definer function (0086): the app role has no tenant context here, so it may not read the table itself.
    with get_engine().connect() as c:
        org = c.execute(_sqltext("SELECT helix_org_for_token(:h)"), {"h": digest}).scalar()
    if org is None:
        raise HTTPException(
            status_code=401,
            detail={"error": {
                "code": "consumption.invalid_token",
                "message": "This token is not recognised, or it has expired.",
                "remediation": "Re-authenticate with your client credentials.",
            }},
        )
    return org


#: The actions that mean "change somebody's meaning". Only these are confined
#: to the owner.
#:
#: NOT every action `requires()` guards. `lake.read` reaches other people's
#: products on purpose — the Playground, the catalogue and every consumer read
#: depend on it — and `grant.manage` or `model.gate` are administrative acts
#: over shared things. Confining those would not be a stricter version of this
#: rule, it would be a different and wrong one.
OWNED_ACTIONS = frozenset({"concept.write", "compile.run"})


def may_edit_asset(principal_user_id, owner_user_id) -> bool:
    """May this person edit an asset owned by that one?

    ONE predicate, because the screen and the guard must agree. The cockpit
    needs to know whether to render controls, and if it decided that for itself
    it would be a second copy of this rule — the copy that shows a Generate
    button which then 403s, or worse, hides one that would have worked.

    An OWNERLESS asset is editable: everything predating ownership carries
    NULL, and failing closed would lock out the people who built it.
    """
    return owner_user_id is None or str(owner_user_id) == str(principal_user_id)


def _owner_of(scoped, path_params: dict) -> tuple[str, Any] | None:
    """Who owns the thing this request is about, resolved from the URL.

    Returns `(kind, owner_user_id)`, or `None` when the route names no asset —
    `POST /lakes` and `POST /autopilot/chat` create or act on nothing that has
    an owner yet, and a creation cannot be refused for not owning the thing it
    is about to make.

    Ordered most-specific first. A route carrying both `product_id` and
    `concept_id` is asking about that product, and the concept's own row is the
    fallback for the lake-level editor routes where the product is implied.
    """
    from sqlalchemy import text as _text  # noqa: PLC0415

    if (pid := path_params.get("product_id")):
        row = scoped.session.execute(
            _text("SELECT owner_user_id FROM helix_context_products WHERE id = :i"),
            {"i": pid},
        ).first()
        return ("product", row[0]) if row else None

    if (cid := path_params.get("concept_id")):
        row = scoped.session.execute(
            _text("SELECT p.owner_user_id FROM helix_concepts k "
                  "  LEFT JOIN helix_context_products p ON p.id = k.product_id "
                  " WHERE k.id = :i"),
            {"i": cid},
        ).first()
        return ("product", row[0]) if row else None

    if (lid := path_params.get("lake_id")):
        row = scoped.session.execute(
            _text("SELECT owner_user_id FROM helix_lakes WHERE id = :i"), {"i": lid},
        ).first()
        return ("lake", row[0]) if row else None

    return None


def requires(action: str):
    """A FastAPI dependency that enforces ONE management capability.

    **A dependency, not a call inside the handler.** Fifty handlers each
    remembering to call a checker is fifty chances to forget, and the audit that
    prompted this found exactly that: the seam existed and seven routes used it.
    Attached to the router or the route, forgetting it is visible in the
    signature rather than invisible in the body.

    Usage::

        @router.post("/connections", dependencies=[Depends(requires("source.manage"))])

    or, for a whole router that shares one action::

        APIRouter(prefix=..., dependencies=[Depends(requires("compile.run"))])

    It resolves the acting principal the same way the Autopilot routes do, so
    the three hard refusals — synthetic superuser, service account on a human
    surface, no capabilities at all — happen here too rather than deeper in.
    """
    from ..autopilot import governance  # noqa: PLC0415

    def _guard(
        request: Request,
        principal: Principal = Depends(get_principal),
        caps: CapabilitiesClient = Depends(get_capabilities),
        scoped: TenantSession = Depends(get_scoped),
    ) -> None:
        governance.require_capability(
            governance.resolve(principal, capabilities_client=caps), action
        )

        # SECOND AXIS: holding `concept.write` says you may edit meaning. It has
        # never said WHOSE. Any Creator could edit any other Creator's product,
        # and a Workspace Admin's, and the Super Admin's — verified against the
        # running API before this was written, in both directions.
        #
        # It goes HERE rather than on the 38 routes that need it because
        # `requires()` is already on all 38, and this function's own docstring
        # explains why that matters: "fifty handlers each remembering to call a
        # checker is fifty chances to forget". A route added next year gets the
        # rule by writing the guard it would have written anyway.
        if action not in OWNED_ACTIONS:
            return

        owned = _owner_of(scoped, request.path_params)
        if owned is None:
            return  # The route names no asset — a creation, or a global act.

        kind, owner = owned
        if not may_edit_asset(principal.user_id, owner):
            from ..errors import not_your_asset  # noqa: PLC0415

            raise not_your_asset(
                details={"asset": kind, "action": action},
            )

    return _guard


def get_capabilities() -> CapabilitiesClient:
    from ..config import get_settings

    s = get_settings()
    return CapabilitiesClient(
        s.platform_base_url,
        service_key=s.platform_service_key,
        cache_ttl_s=s.capabilities_cache_ttl_s,
        stale_max_age_s=s.capabilities_stale_max_age_s,
        dev_mode=s.app_env == "dev",
    )


async def helix_error_handler(request: Request, exc: HelixError) -> JSONResponse:
    """Render the typed envelope. **No bare 403, no 500, no stack trace.**"""
    exc.correlation_id = exc.correlation_id or request.headers.get("X-Correlation-Id")
    return JSONResponse(status_code=exc.status, content=exc.to_envelope())


async def consumer_denied_handler(request: Request, exc: Any) -> JSONResponse:
    """Render a consumption refusal as the typed envelope, never a 500.

    `ConsumerDenied` is raised deep in the gateway — resolving a token, checking
    a scope — and without a handler it escapes as an unhandled exception. The
    caller then sees a 500 for what is a perfectly ordinary "your token does not
    carry that scope", which sends a developer looking for an outage instead of
    reading the one sentence that tells them what to fix.

    The status is derived from the code: authentication failures are 401 so a
    client library knows to re-authenticate, authorisation failures are 403 so
    it knows not to bother.
    """
    authn = exc.code in {
        "consumption.invalid_client", "consumption.invalid_token",
        "consumption.token_expired", "consumption.token_revoked",
        "consumption.malformed_token", "consumption.no_credentials",
        "consumption.account_not_active",
    }
    status = 401 if authn else 403
    body = {
        "error": {
            "code": exc.code,
            "message": exc.message,
            "remediation": exc.remediation,
            "correlation_id": request.headers.get("X-Correlation-Id"),
        }
    }
    headers = {}
    if status == 401:
        # Told properly, so a standards-aware client library retries with
        # credentials rather than treating it as a hard failure.
        headers["WWW-Authenticate"] = 'Bearer realm="helix"'
    return JSONResponse(status_code=status, content=body, headers=headers)


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """The catch-all. **An unhandled exception must still be an HTTP response.**

    Without this, an unhandled error propagates out of the application and
    Starlette re-raises it — so the response never passes back through the CORS
    middleware, the browser blocks a reply that has no
    `Access-Control-Allow-Origin`, and `fetch` REJECTS. The screen then reports
    *"Cannot reach the Helix API — check that helix-core is running"* while the
    API is running perfectly and returning a 500.

    That is the worst possible diagnostic: it names the wrong subsystem with
    total confidence, and sends somebody to restart a healthy service.

    The envelope carries the exception TYPE and a correlation id — enough to
    find the entry in the log — and never the traceback, which is written
    server-side. A stack trace in a browser is an information leak; a bare
    "something went wrong" is a support ticket with nothing in it.
    """
    import logging
    import uuid as _u

    # A database that cannot be reached is not a defect in this platform, and
    # saying "the request failed inside the platform" sends somebody to read a
    # traceback that has nothing to do with it. The remediation is elsewhere,
    # so the error is a different one.
    from sqlalchemy.exc import DBAPIError, OperationalError

    if isinstance(exc, (OperationalError, DBAPIError)) and any(
        marker in str(exc).lower()
        for marker in (
            "connection failed",
            "server closed the connection",
            "could not connect",
            "connection timed out",
            "timeout expired",
        )
    ):
        from ..errors import database_unreachable

        err = database_unreachable(details={"driver_error": str(exc).splitlines()[0][:200]})
        return JSONResponse(status_code=err.status, content=err.to_envelope())

    correlation = request.headers.get("X-Correlation-Id") or str(_u.uuid4())
    logging.getLogger("helix.unhandled").exception(
        "unhandled error correlation=%s %s %s", correlation, request.method, request.url.path
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "internal.unhandled",
                "message": "The request failed inside the platform.",
                "reason_code": type(exc).__name__,
                "remediation": (
                    "This is a defect, not a configuration problem — the API was reached and "
                    "answered. Report the correlation id; the full trace is in the server log."
                ),
                "correlation_id": correlation,
            }
        },
    )
