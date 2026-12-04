"""The governance ceiling — **the Autopilot is a delegate, never an exception**.

Three rules, and the second is the one that gets missed:

1. **It holds the acting person's permissions exactly, and never more.** Every
   Autopilot-initiated call resolves capability for the **principal of the
   current request**. There is no Autopilot service account, no Autopilot role,
   and no Autopilot row in the bindings table.

2. **``owner_user_id`` is not an authorisation input.** It records who *opened*
   the thread. A resident thread is re-entered months later, possibly by a
   different person — and if capability were derived from the owner, the second
   person would silently act with the first person's authority. That is a
   privilege-escalation defect sitting in the shipped schema, and it is closed
   here with a test rather than a comment.

3. **It prepares; it never approves.** Posting an approval *decision* is
   unreachable from any Autopilot code path, and promotion is **request-only,
   permanently**.

The one apparent exception is not one: **plan approval is the operator's own
approval against an ungated Dev lake**, so ``approved_by = the requesting user``
is legitimate. Routing it through the approval engine would make
``approver ≠ actor`` refuse every plan approval in the product.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from ..db.session import Principal
from ..errors import (
    approval_not_permitted,
    capability_denied,
    not_found,
    not_interactive,
    synthetic_principal,
)

#: The nine identities, and what each may do. Every row is a test.
PERSONA_MATRIX: dict[str, dict[str, Any]] = {
    "super_admin": {
        "open_thread": True, "post_brief": True, "revise_plan": True, "approve_plan": True,
        "decide_mediation": True, "execute": True, "request_promotion": True,
        "approve_promotion": "if_not_requester",
    },
    "workspace_admin": {
        "open_thread": True, "post_brief": True, "revise_plan": True, "approve_plan": True,
        "decide_mediation": True, "execute": True, "request_promotion": True,
        "approve_promotion": "if_not_requester",
    },
    "creator": {
        "open_thread": True, "post_brief": True, "revise_plan": True,
        # Own plan, own lake. Dev is ungated, so this is the operator approving
        # their own working compile -- not a governance bypass.
        "approve_plan": "own", "decide_mediation": True, "execute": True,
        "request_promotion": True, "approve_promotion": False,
    },
    "reviewer": {
        "open_thread": "read", "post_brief": False,
        # A reviewer reads and comments; reshaping the plan is the author's act.
        # A reviewer who could silently strike items would be approving a plan
        # they had edited, which is the one thing this gate exists to prevent.
        "revise_plan": False, "approve_plan": False,
        "decide_mediation": "assigned", "execute": False,
        "request_promotion": False, "approve_promotion": "if_not_requester",
    },
    # 404, NOT 403. Existence does not leak -- the same rule the product picker
    # follows, where an unentitled product is omitted rather than greyed out.
    "consumer": {
        "open_thread": "not_found", "post_brief": "not_found",
        "revise_plan": "not_found", "approve_plan": "not_found", "decide_mediation": "not_found",
        "execute": "not_found", "request_promotion": "not_found",
        "approve_promotion": "not_found",
    },
    # Machines do not brief.
    "service_account": {
        "open_thread": "not_interactive", "post_brief": "not_interactive",
        "revise_plan": "not_interactive", "approve_plan": "not_interactive", "decide_mediation": "not_interactive",
        "execute": "not_interactive", "request_promotion": "not_interactive",
        "approve_promotion": "not_interactive",
    },
    # HARD REFUSE. An identity with no row in the person directory cannot be
    # dual-attributed, so it cannot act through a delegate at all.
    "root": {
        "open_thread": "synthetic", "post_brief": "synthetic",
        "revise_plan": "synthetic", "approve_plan": "synthetic", "decide_mediation": "synthetic",
        "execute": "synthetic", "request_promotion": "synthetic",
        "approve_promotion": "synthetic",
    },
    # The delegate itself.
    "autopilot": {
        "open_thread": None, "post_brief": None,
        # It drafts and it revises on instruction; it approves nothing.
        "revise_plan": True, "approve_plan": False, "decide_mediation": False,
        "execute": True, "request_promotion": True, "approve_promotion": False,
    },
}


@dataclass(frozen=True)
class ActingPrincipal:
    """Who is acting **right now** — resolved per request, never from a row.

    Constructed only by :func:`resolve`, which is why there is no path that
    builds one from a thread's ``owner_user_id``.
    """

    principal: Principal
    role: str
    capabilities: frozenset[str]

    @property
    def user_id(self) -> uuid.UUID | None:
        return self.principal.user_id


def resolve(principal: Principal, *, capabilities_client) -> ActingPrincipal:
    """Resolve capability for **the request principal**, on every request.

    The three hard refusals happen before anything else looks at a thread, a
    lake or a plan: an identity that may not act at all should not produce a
    "not found" for a resource it was never going to be allowed to touch, and
    should certainly not produce a partial side effect first.
    """
    if principal.is_synthetic:
        raise synthetic_principal(
            details={"principal": str(principal.user_id)},
            message=(
                "This is the synthetic all-zeros superuser. It has no row in the "
                "person directory, so nothing it did could be attributed to a "
                "human — which is what dual attribution exists to guarantee."
            ),
        )

    if principal.actor_kind == "service_account":
        raise not_interactive(
            details={"principal": str(principal.user_id)},
        )

    caps = capabilities_client.capabilities_for(principal)
    return ActingPrincipal(
        principal=principal,
        role=caps.get("role", "consumer"),
        capabilities=frozenset(caps.get("actions", [])),
    )


#: Autopilot conversation verb -> the dotted capability that authorises it.
#:
#: `check()` reads `PERSONA_MATRIX[acting.role]`, and with a control plane
#: configured `role` is NOT the control plane's answer — `capabilities_for`
#: leaves it at `_dev_role or "consumer"`, and production has no dev headers.
#: So every real user resolved the CONSUMER row and `check()` answered
#: `not_found` to all of them, while the control plane's actual verdict sat
#: unread in `acting.capabilities`. Seven routes were affected; the symptom
#: would have been "the Autopilot 404s in production and works on a laptop".
#:
#: The persona matrix stays as the DEV expression of the same policy. When it
#: denies, the capability set gets the deciding vote.
_VERB_CAPABILITY: dict[str, tuple[str, ...]] = {
    "open_thread": ("lake.read", "lake.compile"),
    "post_brief": ("lake.compile",),
    "revise_plan": ("lake.compile",),
    "approve_plan": ("lake.compile", "proposal.approve"),
    "decide_mediation": ("proposal.approve", "proposal.open"),
    "execute": ("lake.compile",),
    "request_promotion": ("promotion.request",),
    "approve_promotion": ("promotion.approve",),
}


def check(acting: ActingPrincipal, action: str, *, owns_resource: bool = False) -> None:
    """Enforce the persona matrix. **Never reads a resource's owner column.**

    ``owns_resource`` is passed in by the caller from a comparison it made
    explicitly — it is never derived here, so there is no code path in this
    module that could accidentally treat a stored owner as an authorisation
    input.
    """
    row = PERSONA_MATRIX.get(acting.role)
    if row is None:
        raise capability_denied(details={"role": acting.role, "action": action})

    verdict = row.get(action)

    if verdict == "not_found":
        # 404, deliberately. A 403 confirms the resource is real, which is the
        # fact being protected.
        raise not_found()
    if verdict == "not_interactive":
        raise not_interactive()
    if verdict == "synthetic":
        raise synthetic_principal()
    if verdict is True:
        return
    if verdict == "own" and owns_resource:
        return
    if verdict in ("read", "assigned") and action == "open_thread":
        return

    # THE CAPABILITY SET GETS THE DECIDING VOTE.
    #
    # In production `acting.role` is "consumer" for everybody (see
    # `_VERB_CAPABILITY` above), so reaching here is the NORMAL path there, not
    # the exceptional one. Consulting the capabilities the control plane
    # actually returned is what makes these routes work outside a laptop.
    if "*" in acting.capabilities:
        return
    if any(cap in acting.capabilities for cap in _VERB_CAPABILITY.get(action, ())):
        return

    raise capability_denied(
        details={"role": acting.role, "action": action,
                 "held": sorted(acting.capabilities)},
        message=f"A {acting.role.replace('_', ' ')} may not {action.replace('_', ' ')}.",
    )


#: Management capabilities, in the SAME dotted vocabulary the control plane
#: already speaks (`_ROLE_ACTIONS` in api/deps.py). Deliberately not a second
#: vocabulary: `PERSONA_MATRIX` above governs the Autopilot conversation verbs,
#: and inventing a parallel set for the management plane would leave two things
#: to keep in step.
#:
#: Each entry is an ORDERED list of acceptable capabilities: the precise one
#: first, then the broader one that already exists in every deployment. A
#: control plane that has not yet learned the precise name still authorises on
#: the broad one, so adding a check here cannot lock an existing tenant out of
#: their own product — which is the failure mode that gets a security control
#: reverted rather than fixed.
MANAGEMENT_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "source.manage":    ("source.manage", "helix.connection.create", "lake.compile"),
    "compile.run":      ("lake.compile",),
    "concept.write":    ("concept.write",),
    # DELIBERATELY WIDE — the D1 decision (HELIX-RBAC-PLAN): a Creator must be
    # able to decide a MEDIATION on their own work, so `proposal.open`
    # satisfies this guard. Four-eyes on those rows is the database's job
    # (`approver_id <> author_id` on helix_proposals). Use `proposal.gate`
    # below for the approval GATES, where the guard is the only protection.
    "proposal.decide":  ("proposal.approve", "proposal.open"),
    # THE CHECKER-ONLY GUARD for the five approval gates (Atlas per-item,
    # Atlas Approve All, Pulse approve/reject). Accepts ONLY the real approve
    # capability — never `proposal.open` — because `helix_graph_proposals`
    # carries no author<>approver CHECK, so at these gates the permission IS
    # the maker-checker enforcement. HELIX_MAKER_CHECKER.md §6.1.
    "proposal.gate":    ("proposal.approve",),
    # `release.request` itself first: the aliases in deps.py translate the
    # platform's `product.promote.test` / `product.publish` / a requester's
    # `promotion.request` onto this local key, and an accepted list that never
    # names its own key silently drops everyone who arrives via an alias — a
    # Reviewer holding `product.promote.test` could not freeze to UAT although
    # the catalogue says they may.
    "release.request":  ("release.request", "promotion.request"),
    "release.approve":  ("promotion.approve",),
    # THE PROD GATE (gate 2).
    #
    # `promotion.approve` — the Workspace Admin's capability — is admitted
    # here. It was deliberately NOT, and the comment that stood here said why:
    # `workspace_admin` must not reach Prod (HELIX_MAKER_CHECKER.md §3, §8),
    # because the same person who approved a candidate into UAT would then be
    # able to put it into Prod, covering both gates alone.
    #
    # **That rule was changed by the owner, knowingly.** The consequence is
    # stated in the doc rather than left implicit: four eyes across Dev→UAT→Prod
    # is no longer guaranteed by the capability set, and what still holds is the
    # identity check in `promote_to_prod` — the promoter may never be the person
    # who cut the candidate, compared as user ids, which no configuration can
    # express its way around.
    "release.prod":     ("product.promote.prod", "promotion.approve"),
    #: Deleting a product or some of its released versions (deletion plan D2): the
    #: owner, a workspace admin or a super admin -- the route then checks WHICH one,
    #: and sends an owner's Prod deletion for approval. Catalogue key
    #: `helix.product.delete` (platform migration 0039).
    "product.delete":   ("product.delete",),
    "lake.delete":      ("lake.delete",),
    "grant.manage":     ("grant.manage", "promotion.approve"),
    "model.manage":     ("model.manage", "lake.compile"),
    "rule.manage":      ("rule.manage", "concept.write"),
    "pulse.operate":    ("pulse.operate", "lake.compile"),
    "profile.manage":   ("profile.manage", "concept.write"),
    "queue.work":       ("queue.work", "concept.write"),
    "lake.read":        ("lake.read",),
    # THE ADMIN PAGE'S GUARD. `role.grant` is a real catalogue action held by
    # super_admin and workspace_admin, but it had no entry here because nothing
    # guarded on it until the Helix admin page existed -- and an undeclared
    # capability is caught by tests/conformance/test_management_capabilities.py
    # rather than failing quietly.
    #
    # `access.recertify` is the broader second name, in the ordered
    # precise-first pattern this map is built on: an estate whose control plane
    # has not learned `role.grant` still authorises somebody who may run an
    # access recertification, rather than locking the admin page shut.
    "role.grant":       ("role.grant", "access.recertify"),
    # GATE 5 — deciding a Creator's model request (HELIX_MAKER_CHECKER.md
    # §6.5: Workspace Admin · Super Admin). `model.manage` cannot guard this:
    # a Creator holds it, and the maker deciding their own registration is the
    # §6.1 hole again. `role.grant`/`access.recertify` are the two catalogue
    # actions held by exactly the admin tier and neither product's makers.
    "model.gate":       ("role.grant", "access.recertify"),
}


def holds_capability(acting: ActingPrincipal, action: str) -> bool:
    """Does this principal hold `action`? A QUESTION, not a demand.

    `require_capability` raises, which is right for a guard and wrong for a
    LISTING: "show every lake, or only your own" is a branch, not a refusal,
    and expressing it with try/except would turn an ordinary filter into
    exception control flow.

    It reads the same `MANAGEMENT_CAPABILITIES` aliases and honours the same
    `*` wildcard, so the answer here and the answer at the guard cannot
    disagree about what a capability means.
    """
    if not acting.capabilities:
        return False
    if "*" in acting.capabilities:
        return True
    accepted = MANAGEMENT_CAPABILITIES.get(action, (action,))
    return any(cap in acting.capabilities for cap in accepted)


def require_capability(acting: ActingPrincipal, action: str) -> None:
    """Authorise a MANAGEMENT operation from the capability set, not the role.

    **Why not `check()`.** `check()` reads `PERSONA_MATRIX[acting.role]`, and in
    a deployment with a control plane `role` is not the control plane's answer —
    `capabilities_for` leaves it at `_dev_role or "consumer"`, and there are no
    dev headers in production. So `check()` resolves the CONSUMER row for every
    real user and answers `not_found` to all of them, while the control plane's
    actual verdict sits unread in `acting.capabilities`.

    That is survivable today only because seven routes use it. It is not a
    foundation to add fifty more checks on top of, so the management plane
    authorises on the capability SET, which is populated identically in both
    environments.

    RLS answers "whose rows may this request touch?". This answers "may this
    person publish a release, mint a grant, accept a proposal or delete a
    source?" — a question RLS was never asked.
    """
    if not acting.capabilities:
        # No capabilities at all is a refusal, not a pass. An empty set is what
        # `root` and an unresolvable subject both produce.
        raise capability_denied(
            details={"role": acting.role, "action": action},
            message="This identity carries no capabilities in this workspace.",
        )

    if "*" in acting.capabilities:
        return

    accepted = MANAGEMENT_CAPABILITIES.get(action, (action,))
    if any(cap in acting.capabilities for cap in accepted):
        return

    # A consumer is told 404, not 403 — existence does not leak, the same rule
    # the persona matrix follows for the conversation verbs.
    if acting.capabilities == frozenset({"product.consume"}):
        raise not_found()

    raise capability_denied(
        details={"role": acting.role, "action": action,
                 "accepted": list(accepted), "held": sorted(acting.capabilities)},
        message=(
            f"This identity may not {action.replace('.', ' ').replace('_', ' ')}."
        ),
    )


def refuse_approval_from_autopilot(actor_kind: str) -> None:
    """The wall. **Unreachable, not merely refused.**

    Called at the top of every approval route. The Autopilot may prepare any
    approval request in the product and may decide none of them, and promotion
    is request-only permanently rather than pending a future permission model.
    """
    if actor_kind == "autopilot":
        raise approval_not_permitted()


#: The roles that may approve at all, which is `platform_roles.can_approve`
#: for `app = 'helix'` -- verified against the live catalogue, not asserted.
#: AgentCore's twin is `_can_self_approve` in `api/model_registry.py`, whose
#: set is {root, super_admin, department_admin}: the same tier, its own names.
APPROVER_ROLES = frozenset({"super_admin", "workspace_admin", "reviewer"})


def can_self_approve(role: str | None) -> bool:
    """May this role approve its OWN work?

    HELIX-RBAC-PLAN.md PART 6.5, PHASE C. `self_approved` arrived with
    migrations 0043 and 0045 and was gated by nothing: anybody who could make a
    change could bless it, and the maker/checker rule became advisory.

    THE CASE THAT MOTIVATED THE FLAG SURVIVES. 0045 exists because a
    single-operator deployment could not promote anything -- the freezer is
    also the promoter, and no role grant could satisfy the check. A solo
    operator holds `workspace_admin`, so they still can. What changes is that a
    `creator` cannot: the rule is now enforced for the tier it was written for
    instead of waived for everyone.

    ROLE, NOT CAPABILITY, and that is deliberate. Self-approval is not "may I
    perform this action" -- the maker already holds that, which is why they
    could make the change. It is "may I be the second pair of eyes on myself",
    which is a property of the TIER. Deriving it from an action would make it
    grantable piecemeal, and a `creator` with one extra grant would quietly
    become their own reviewer.

    The three properties the flag must keep, all already true of 0043/0045 and
    none of them this function's job:

      * the row records that review was skipped, so `WHERE self_approved`
        answers an access review without replaying a ledger;
      * an accidental self-approval is still refused, because the flag has to
        be set deliberately in the same statement;
      * the CHECK constraint is relaxed for a row that says it is a
        self-approval, never dropped for every row.
    """
    return (role or "").strip().lower() in APPROVER_ROLES


#: The roles as a LADDER, most senior last. A portfolio is visible DOWN it: you
#: see your own work and the work of everyone below you, never above.
#:
#: A SECOND AXIS, AND NOT `APPROVER_ROLES`. That set answers "may this tier be
#: its own second pair of eyes" and is deliberately unordered, because oversight
#: is not seniority — a `reviewer` oversees a `creator` without outranking
#: anybody. Collapsing the two would mean either a Creator seeing what they
#: approve nothing of, or an approver losing sight of the work they must review.
#:
#: Every role Helix can act as appears, including the ones that own nothing, so
#: that `rank_of` never has to guess. Anything unknown ranks 0 — the FAIL-CLOSED
#: direction: a role nobody has heard of sees its own work and no one else's,
#: rather than inheriting the top of the ladder by accident.
ROLE_RANK: dict[str, int] = {
    "consumer": 0,
    "service_account": 0,
    "autopilot": 0,
    "creator": 1,
    "reviewer": 2,
    "workspace_admin": 3,
    "super_admin": 4,
    "root": 4,
}


def rank_of(role: str | None) -> int:
    return ROLE_RANK.get((role or "").strip().lower(), 0)


def roles_above(role: str | None) -> tuple[str, ...]:
    """The roles whose work this one may not see.

    Returned as NAMES rather than as a set of user ids, so the caller can ask
    the question inside its own statement. Resolving ids here would need a
    session and a second round trip, and would answer as of a moment slightly
    before the read it is meant to filter.
    """
    mine = rank_of(role)
    return tuple(sorted(key for key, value in ROLE_RANK.items() if value > mine))


#: The catalogue's `dual_control` actions, in Helix's LOCAL vocabulary.
#:
#: `platform_action_catalogue.risk_class` is the source of truth; this is a
#: pinned projection of it. Helix never sees `risk_class` -- the capabilities
#: seam returns action NAMES and nothing else -- and adding a second control
#: plane call to decide a question the first call already answered buys a
#: dependency, not a control. `tests/conformance/test_dual_control.py` reads the
#: live catalogue and fails if this set drifts, which is the same bargain
#: `APPROVER_ROLES` above already makes.
DUAL_CONTROL_ACTIONS = frozenset({
    "breakglass.invoke",
    "product.promote.prod",
    "product.publish",
    "product.share.external",
    # NOT `promotion.approve`. THE OWNER CHANGED THE RULE, and this is the
    # second time — `release.prod` was widened to admit `promotion.approve` so
    # a Workspace Admin could reach Prod at all; this widens the remaining half
    # so they can reach it with their OWN work.
    #
    # What it buys: AgentCore's behaviour, which is the deployment's other
    # product and the comparison the decision was made against. There, any
    # admin — `department_admin` included — publishes an agent straight to Prod
    # with no request, no reviewer and no wait, while only a developer's
    # publish becomes a request. A Workspace Admin who builds a product in
    # their own workspace is that same person, and asking them to find a second
    # pair of eyes for their own work while the agent next to it ships alone is
    # a difference nobody could explain.
    #
    # WHAT IS NOT GIVEN UP. The promotion is still RECORDED as self-approved:
    # the flag goes on `helix_product_versions` in the same statement, the
    # CHECK from migration 0045 admits the row only because it is set, and
    # `WHERE self_approved` still answers "which releases skipped review" in
    # one query. That is the thing AgentCore genuinely lacks — four of its five
    # Prod deployments carry no approval row at all, so the same question has
    # no answer there.
    #
    # AND THE TIER STILL DECIDES. Falling out of this set does not mean
    # "anyone": `can_self_approve` refuses every role outside `APPROVER_ROLES`,
    # so a `creator` still cannot bless their own release. Reviewer is inside
    # the tier by the platform's own `platform_roles.can_approve`, but holds
    # neither `concept.write` nor `promotion.request` in the production
    # catalogue (migration 0023) — it can never be the maker, so it can never
    # be its own checker.
    #
    # `platform_action_catalogue.risk_class` moves with it, or the catalogue
    # would advertise a control the code no longer runs — the exact defect this
    # set was created to close, pointed the other way.
    "secret.reveal",
})

#: What overrides a maker/checker gate on one of those.
#:
#: NOT the capability that reaches the route. `workspace_admin` and `reviewer`
#: both hold `promotion.approve`, so keying the override on it would mean the
#: gate is passed by everyone it is meant to stop. `breakglass.invoke` belongs
#: to `super_admin` and to nothing else in the catalogue.
#:
#: `*` is the dev map's wildcard, accepted so a laptop behaves like a real
#: deployment. A control plane returns an enumerated list with no wildcard in
#: it, so checking only `*` would work locally and silently not work in prod.
BREAKGLASS_CAPABILITIES = ("breakglass.invoke", "*")


def override_authority(capabilities) -> str | None:
    """Which break-glass capability this identity holds, or None.

    Returns the NAME rather than a bool because every use of it is recorded,
    and "somebody overrode a gate" is half the audit question -- "under what
    authority" is the other half, and reconstructing that later from role
    history is guesswork.
    """
    return next((c for c in BREAKGLASS_CAPABILITIES if c in capabilities), None)


def refuse_self_approval(acting: ActingPrincipal, action: str) -> None:
    """Raise unless this identity may be its own second pair of eyes. **HERE.**

    Separate from `can_self_approve` so a caller can either ASK (to render a
    form without a doomed button) or ENFORCE (at the write), and neither has to
    remember which error to raise.

    `action` IS REQUIRED, and that is the point of this signature. The tier
    waiver below is correct for an ordinary approval and wrong for a
    `dual_control` one, so a caller that could omit the action would silently
    get the lenient branch for the six actions that least deserve it. Made
    required, forgetting it is an error at the call rather than a waiver at
    runtime.

    HELIX-RBAC-PLAN Part 5, Phase 3 item 9. `risk_class = 'dual_control'` sat in
    the catalogue on six actions -- reveal a secret, promote to prod, publish,
    share outside the org, approve a promotion, invoke break-glass -- and
    NOTHING READ IT. To anyone auditing the catalogue that is indistinguishable
    from a control that works.

    What it now means, and it is the rule `consumer_routes` already enforced on
    grants rather than a new one: a dual_control action cannot be self-approved
    on tier alone. Break-glass authority, recorded, or a second person.

    THE SINGLE-OPERATOR CASE STILL REACHES PROD. That deployment's operator
    holds `super_admin`, which holds `breakglass.invoke`. What changes is that
    `workspace_admin` and `reviewer` -- who both hold `promotion.approve` and
    could therefore freeze a version and promote their own work -- no longer
    can. That was the actual hole.
    """
    if isinstance(acting, str):
        raise TypeError(
            "refuse_self_approval takes an ActingPrincipal, not a role name. "
            "Passing a role skips the capability check that dual_control needs, "
            "which would restore the exact gap this function closed."
        )

    if action in DUAL_CONTROL_ACTIONS:
        if override_authority(acting.capabilities) is None:
            raise approval_not_permitted(
                details={"action": action, "risk_class": "dual_control",
                         "role": acting.role},
                message=(
                    f"{action} requires two people. Your role may approve, but "
                    "not its own work on an action this sensitive."
                ),
                remediation=(
                    "Ask a second person holding this action to approve it. A "
                    "super administrator may override under break-glass, and "
                    "the decision is recorded as having skipped review."
                ),
            )
        return

    if not can_self_approve(acting.role):
        raise approval_not_permitted()


def authorisation_note(thread_owner_id: uuid.UUID | None, acting: ActingPrincipal) -> dict:
    """Surface the distinction the schema cannot enforce on its own.

    Returned on thread reads so a UI can show *"opened by X · you are acting as
    Y"* — which is how a person notices they are in someone else's thread before
    doing something surprising in it.
    """
    return {
        "opened_by": str(thread_owner_id) if thread_owner_id else None,
        "acting_as": str(acting.user_id) if acting.user_id else None,
        "capability_source": "request principal",
        "note": (
            "Capability comes from who is acting now, never from who opened the "
            "thread. Re-entering a months-old thread does not inherit the "
            "opener's authority."
        ),
    }
