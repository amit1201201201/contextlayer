"""Every management write route asks whether this identity may perform it.

**The defect.** `CapabilitiesClient` existed and seven route handlers used it.
Eighty-seven write routes did not. RLS answers "whose rows may this request
touch?" — it never answers "may this person publish a release, mint a grant,
accept a proposal or delete a source?", and nothing else was asking.

**A second defect found while fixing the first**, which changes how the fix had
to work: `governance.check()` authorises from `PERSONA_MATRIX[acting.role]`, and
in a deployment with a control plane `role` is never the control plane's answer —
`capabilities_for` leaves it at `_dev_role or "consumer"`, and production has no
dev headers. So `check()` resolved the CONSUMER row for every real user while the
control plane's actual verdict sat unread in `acting.capabilities`. The
management plane therefore authorises on the capability SET, which is populated
identically in both environments.

The guard is a FastAPI dependency rather than a call inside each handler: eighty
handlers each remembering to call a checker is eighty chances to forget, which is
precisely the state the audit found.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[2] / "app" / "api"

#: Routers that authorise a MACHINE consumer through the Gateway PEP, or that
#: are the sign-in surface itself (or machine webhook ingress). They must NOT carry a human capability guard.
# `gw_routes.py` joined this set when the standalone gateway's six routes moved
# into core so the surface could be served without a second pod. It is the same
# plane as `gateway_routes.py` and for the same reason: every route resolves a
# grant through `pep.resolve_grant` before touching data, and a machine
# consumer has no persona for the human capability matrix to ask about. The
# exemption is not merely granted below — `gw_routes.py` is also named in
# test_the_consumer_plane_is_not_guarded_by_the_human_check, so being listed
# here obliges it to keep authorising the consumer way rather than not at all.
CONSUMER_PLANE = {"gateway_routes.py", "gw_routes.py", "mcp_routes.py",
                  "auth_routes.py", "pulse_routes.py"}

#: A PERSONAL INBOX, where the row's own recipient IS the authorisation.
#:
#: `notification_routes.py` writes only `helix_notifications`, and every
#: statement carries `recipient_user_id = :me`: there is no argument by which
#: one person reaches another's. A `requires(...)` guard here would gate
#: somebody's own bell behind a role and answer 403 to a Creator dismissing a
#: notice addressed to them.
#:
#: THE EXEMPTION IS NOT FREE. Being named here silences the write-route check
#: below, so `test_the_personal_plane_scopes_every_write_to_its_owner` obliges
#: these routes to keep authorising the other way — the same bargain
#: CONSUMER_PLANE makes with `pep.`.
PERSONAL_PLANE = {"notification_routes.py"}

#: ANOTHER SERVICE, NOT A PERSON. `app_grant_routes.py` issues coded apps' grants to Agent Fabric (SDK plan, Phase 2)
#: and answers only Agent Fabric's own key; the developer it acts for is checked inside, against their own Helix
#: access. A human capability guard would ask a person who is not on the call. The bargain:
#: `test_the_service_plane_answers_only_its_service` obliges every write route here to require that key.
SERVICE_PLANE = {"app_grant_routes.py"}


def _write_routes(path: Path):
    src = path.read_text(encoding="utf-8", errors="replace")
    return re.findall(
        r'@router\.(post|put|patch|delete)\(\s*"([^"]+)"([^)]*)\)', src, re.S
    )


class TestEveryWriteRouteIsGuarded:
    def test_no_management_write_route_is_unguarded(self):
        """The finding, as an assertion. New routes fail this until guarded."""
        unguarded = []
        for f in sorted(API.glob("*routes.py")):
            if f.name in CONSUMER_PLANE or f.name in PERSONAL_PLANE or f.name in SERVICE_PLANE:
                continue
            body = f.read_text(encoding="utf-8", errors="replace")
            for verb, path, rest in _write_routes(f):
                if "requires(" in rest:
                    continue
                # The Autopilot conversation verbs authorise INLINE with
                # `governance.check(acting, "<verb>")`, which is the same
                # decision reached a different way. Accepted, so the test does
                # not force a redundant second guard onto them.
                after = body[body.index(f'"{path}"'):][:2600]
                if "governance.check(" in after:
                    continue
                unguarded.append(f"{f.name} {verb.upper()} {path}")
        assert not unguarded, (
            "these write routes ask no capability question:\n  "
            + "\n  ".join(unguarded)
        )

    def test_the_personal_plane_scopes_every_write_to_its_owner(self):
        """Exempt from the capability guard is not exempt from authorising.

        These routes are a person's own inbox, so the recipient predicate is
        the check — and it has to be in the WHERE of every write, not in an
        `if` above it: a guard that reads the row, compares, then updates is
        three statements where one will do, with a gap between the read and
        the write.
        """
        for name in PERSONAL_PLANE:
            src = (API / name).read_text(encoding="utf-8")
            # DECORATORS, NOT THE FILE TEXT. The module docstring explains why
            # there is no `requires(...)` here, and a grep over the source
            # cannot tell that sentence from a guard — it failed on the prose
            # describing its own absence.
            for _v, _p, rest in _write_routes(API / name):
                assert "requires(" not in rest, (
                    f"{name} is a personal inbox; a capability guard would "
                    f"refuse somebody acting on their own notification"
                )
            for verb, path, _rest in _write_routes(API / name):
                after = src[src.index(f'"{path}"'):][:1800]
                assert "recipient_user_id = :me" in after, (
                    f"{name} {verb.upper()} {path} does not scope to the "
                    f"caller, so one person could act on another's row"
                )

    def test_the_service_plane_answers_only_its_service(self):
        """Exempt from the human guard is not exempt from guarding: every write route takes the service's key."""
        for name in SERVICE_PLANE:
            src = (API / name).read_text(encoding="utf-8")
            writes = re.findall(r"@router\.(?:post|put|patch|delete)\(", src)
            guarded = re.findall(
                r"@router\.(?:post|put|patch|delete)\([^\n]*dependencies=\[Depends\(_agent_fabric\)\]", src)
            assert writes and len(guarded) == len(writes), (
                f"{name}: {len(writes) - len(guarded)} write route(s) do not require Agent Fabric's key"
            )

    def test_the_consumer_plane_is_not_guarded_by_the_human_check(self):
        """A machine consumer has no persona and no capability set. Putting the
        human guard in front of the Gateway would refuse every service account
        — the opposite of the intended fix."""
        for name in ("gateway_routes.py", "gw_routes.py", "mcp_routes.py"):
            src = (API / name).read_text(encoding="utf-8")
            assert "requires(" not in src, (
                f"{name} is the consumer plane; it authorises through "
                f"pep.authorise, not the human capability matrix"
            )
            # Exempt from the HUMAN guard is not exempt from guarding. Naming a
            # file in CONSUMER_PLANE silences the write-route check above, so
            # each one must be shown to still authorise the consumer way --
            # otherwise the exemption is a hole rather than a redirection.
            assert "pep." in src or "authorise" in src, (
                f"{name} is exempt from the capability check but shows no sign "
                f"of resolving a grant either; it is unguarded, not consumer-plane"
            )

    def test_every_capability_used_is_declared(self):
        """A typo'd capability would deny silently and forever."""
        from app.autopilot.governance import MANAGEMENT_CAPABILITIES

        used = set()
        for f in sorted(API.glob("*routes.py")):
            used |= set(re.findall(r'requires\("([^"]+)"\)',
                                   f.read_text(encoding="utf-8", errors="replace")))
        unknown = used - set(MANAGEMENT_CAPABILITIES)
        assert not unknown, f"undeclared capabilities in use: {sorted(unknown)}"


class TestTheCheckReadsTheCapabilitySet:
    def test_require_capability_does_not_use_the_persona_role(self):
        """The production bug. `role` is `_dev_role or 'consumer'` when a control
        plane is configured, so authorising on it answers 'consumer' for
        everyone."""
        import ast
        import inspect
        import textwrap

        from app.autopilot import governance

        # CODE only, via the AST. The docstring explains the persona-role bug
        # this function exists to avoid, so a line-prefix filter fails on its
        # own explanation — a trap two earlier tests in this repo already hit.
        fn = ast.parse(
            textwrap.dedent(inspect.getsource(governance.require_capability))
        ).body[0]
        if (fn.body and isinstance(fn.body[0], ast.Expr)
                and isinstance(fn.body[0].value, ast.Constant)):
            fn.body = fn.body[1:]
        code = ast.unparse(fn)

        assert "PERSONA_MATRIX" not in code
        assert "acting.capabilities" in code

    def test_a_wildcard_capability_passes(self):
        from app.autopilot.governance import ActingPrincipal, require_capability

        acting = ActingPrincipal(principal=None, role="super_admin",
                                 capabilities=frozenset({"*"}))
        require_capability(acting, "release.approve")   # must not raise

    def test_an_empty_capability_set_is_refused_not_allowed(self):
        """`root` and an unresolvable subject both produce an empty set. Empty
        must never mean unrestricted."""
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        acting = ActingPrincipal(principal=None, role="root",
                                 capabilities=frozenset())
        with pytest.raises(HelixError):
            require_capability(acting, "compile.run")

    def test_a_consumer_gets_404_not_403(self):
        """Existence does not leak — the same rule the persona matrix follows."""
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        acting = ActingPrincipal(principal=None, role="consumer",
                                 capabilities=frozenset({"product.consume"}))
        with pytest.raises(HelixError) as exc:
            require_capability(acting, "grant.manage")
        assert exc.value.status == 404

    def test_a_broader_capability_satisfies_a_narrower_one(self):
        """A control plane that has not learned `source.manage` still authorises
        a compiler on `lake.compile`. Without this, adding a guard would lock an
        existing tenant out of their own product — the failure mode that gets a
        security control reverted rather than fixed."""
        from app.autopilot.governance import ActingPrincipal, require_capability

        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset({"lake.compile"}))
        require_capability(acting, "source.manage")   # must not raise


class TestMakerIsNotChecker:
    def test_a_creator_cannot_mint_a_grant(self):
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        from app.api.deps import _ROLE_ACTIONS

        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset(_ROLE_ACTIONS["creator"]))
        with pytest.raises(HelixError):
            require_capability(acting, "grant.manage")

    def test_a_creator_cannot_approve_a_promotion(self):
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        from app.api.deps import _ROLE_ACTIONS

        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset(_ROLE_ACTIONS["creator"]))
        with pytest.raises(HelixError):
            require_capability(acting, "release.approve")

    def test_a_creator_can_still_build(self):
        """A guard that stops the normal job getting done is a guard that gets
        removed."""
        from app.autopilot.governance import ActingPrincipal, require_capability

        from app.api.deps import _ROLE_ACTIONS

        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset(_ROLE_ACTIONS["creator"]))
        for action in ("compile.run", "concept.write", "source.manage",
                       "release.request", "profile.manage"):
            require_capability(acting, action)


class TestTheApprovalGatesAreCheckerOnly:
    """HELIX_MAKER_CHECKER.md §6.1 — the gates where the guard IS the
    maker-checker enforcement.

    `helix_graph_proposals` carries no `approver_id <> author_id` CHECK, so at
    the Atlas and Pulse gates the capability guard is the only thing between a
    Creator and approving their own work. Those routes therefore carry
    `proposal.gate`, which accepts ONLY the real approve capability — unlike
    `proposal.decide`, which deliberately admits `proposal.open` so a Creator
    can settle a mediation (the D1 decision; the test above documents it).
    """

    #: The gate routes and nothing else. A new gate belongs in this set.
    #:
    #: `/products/{product_id}/atlas:approve` WAS HERE AND HAS BEEN REMOVED ON
    #: PURPOSE. Review moved to the release gate, over the frozen candidate
    #: somebody actually promotes; that route is now the maker publishing their
    #: own work to Dev and carries `compile.run`. Removing a route from this
    #: set is a governance decision, so `test_the_atlas_publish_is_not_a_gate`
    #: below asserts the new guard by name — an accidental revert to
    #: `proposal.gate`, or a silent slide to something wider, fails there.
    GATE_ROUTES = (
        ("routes.py", "/atlas/proposals/{proposal_id}:approve"),
        ("pulse_routes.py", "/products/{product_id}/pulse/runs/{run_id}:approve"),
        ("pulse_routes.py", "/products/{product_id}/pulse/runs/{run_id}:reject"),
    )

    def test_the_atlas_publish_is_not_a_gate(self):
        """Publishing to Dev is the maker's own act, and stays one.

        Guarded by `compile.run`: a Creator may publish their own work to Dev,
        and nothing leaves Dev without the release gate. The assertion is on
        the exact decorator text so that widening it — to `model.manage`, say,
        or back to a gate — is caught by name rather than by nobody.
        """
        src = (API / "steward_routes.py").read_text(encoding="utf-8", errors="replace")
        seg = src[src.index('"/products/{product_id}/atlas:approve"'):]
        seg = seg[: seg.index("\ndef ")]
        assert 'requires("compile.run")' in seg, (
            "the Atlas publish route no longer carries compile.run"
        )
        assert 'requires("proposal.gate")' not in seg, (
            "the Atlas publish route has been reverted to a gate"
        )

    def test_every_gate_route_carries_the_gate_guard(self):
        """Reverting any gate to its old guard (`release.request`,
        `pulse.operate`, `proposal.decide`) fails here by name."""
        missing = []
        for fname, path in self.GATE_ROUTES:
            src = (API / fname).read_text(encoding="utf-8", errors="replace")
            if f'"{path}"' not in src:
                missing.append(f"{fname}: {path} is gone")
                continue
            # The decorator's argument list: from the path literal to the
            # handler's `def`. Comments naming other guards sit in there too,
            # but the assertion is on the exact call text, which a comment
            # does not contain.
            seg = src[src.index(f'"{path}"'):]
            seg = seg[: seg.index("\ndef ")]
            if 'requires("proposal.gate")' not in seg:
                missing.append(f"{fname}: {path} is not guarded by proposal.gate")
        assert not missing, "\n".join(missing)

    def test_a_creator_does_not_pass_the_gate_guard(self):
        """The §6.1 hole, closed: `proposal.open` must never satisfy a gate.
        The same identity still passes `proposal.decide` — D1 stands."""
        import pytest as _pytest

        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset(_ROLE_ACTIONS["creator"]))
        with _pytest.raises(HelixError):
            require_capability(acting, "proposal.gate")
        require_capability(acting, "proposal.decide")  # mediation stays theirs

    def test_the_checker_tier_passes_the_gate_guard(self):
        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability

        for role in ("reviewer", "workspace_admin"):
            acting = ActingPrincipal(principal=None, role=role,
                                     capabilities=frozenset(_ROLE_ACTIONS[role]))
            require_capability(acting, "proposal.gate")

    def test_the_gate_guard_never_widens(self):
        """Adding a fallback to `proposal.gate` is not a compatibility fix —
        it is the §6.1 hole coming back under a new name."""
        from app.autopilot.governance import MANAGEMENT_CAPABILITIES

        assert MANAGEMENT_CAPABILITIES["proposal.gate"] == ("proposal.approve",)


class TestTheProdGateIsNotTheApproverTier:
    """Gate 2 — HELIX_MAKER_CHECKER.md §3 and §8.

    **This class asserted the opposite until the owner changed the rule.** The
    Workspace Admin was excluded from Prod so that the person who approved a
    candidate into UAT could not also put it into Prod — four eyes across the
    whole path, guaranteed by the capability set. `release.prod` now admits
    `promotion.approve` as well, and that guarantee is gone: one Workspace
    Admin can carry a candidate from UAT to Prod alone.

    The tests are rewritten rather than deleted, because what REPLACED the
    guarantee still needs guarding. `promote_to_prod` compares user ids, so the
    promoter may never be the person who cut the candidate — a property no
    capability grant can express its way around, and the one that still stops a
    Creator shipping their own work.
    """

    def test_the_promote_route_carries_the_prod_guard(self):
        src = (API / "release_routes.py").read_text(encoding="utf-8", errors="replace")
        seg = src[src.index('"/versions/{version_id}:promote"'):]
        seg = seg[: seg.index("\ndef ")]
        assert 'requires("release.prod")' in seg

    def test_a_workspace_admin_now_reaches_prod(self):
        """Changed deliberately. Pinned so the widening is a decision somebody
        made and can find, not a drift nobody notices."""
        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability

        acting = ActingPrincipal(principal=None, role="workspace_admin",
                                 capabilities=frozenset(_ROLE_ACTIONS["workspace_admin"]))
        require_capability(acting, "release.prod")
        require_capability(acting, "release.approve")

    def test_a_creator_still_does_not_reach_prod(self):
        """The half that did NOT change, and the half that matters most: the
        person who builds it still cannot ship it."""
        import pytest as _pytest

        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset(_ROLE_ACTIONS["creator"]))
        with _pytest.raises(HelixError):
            require_capability(acting, "release.prod")
        # They may ASK. Deciding it is somebody else's.
        require_capability(acting, "release.request")

    def test_a_reviewer_reaches_prod_and_can_freeze(self):
        """Both halves of §3's Reviewer column: `product.promote.prod` opens
        the Prod gate, and `release.request` accepts its own key so the
        catalogue's `product.promote.test` grant is not dead on arrival."""
        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability

        acting = ActingPrincipal(principal=None, role="reviewer",
                                 capabilities=frozenset(_ROLE_ACTIONS["reviewer"]))
        require_capability(acting, "release.prod")
        require_capability(acting, "release.request")

    def test_the_prod_guard_is_exactly_what_was_decided(self):
        """Two capabilities, named. A third appearing here would be a widening
        nobody decided — which is what this test caught when it was written the
        other way round."""
        from app.autopilot.governance import MANAGEMENT_CAPABILITIES

        assert set(MANAGEMENT_CAPABILITIES["release.prod"]) == {
            "product.promote.prod",
            "promotion.approve",
        }

    def test_the_maker_checker_compare_is_still_there(self):
        """What replaced the capability guarantee. If this goes, nothing stops
        one person cutting a candidate and promoting it."""
        src = (API / "release_routes.py").read_text(encoding="utf-8", errors="replace")
        # `_land_at_prod` — the ONE function both doors go through. Pointed at
        # `promote_to_prod` this missed the Prod approval gate entirely, which
        # is the door a Workspace Admin actually uses.
        seg = src[src.index("def _land_at_prod("):]
        seg = seg[: seg.index(chr(10) + "@router.")]
        assert "version.created_by == scoped.principal.user_id" in seg, (
            "the promoter is no longer compared against the freezer"
        )
        assert "refuse_self_approval" in seg


    def test_the_prod_gate_matches_the_console(self, frontend_src: Path):
        """The screen must ask the question the SERVER answers.

        Operations checked `product.promote.prod` — the raw catalogue
        capability — while the endpoint is guarded by `release.prod`, which also
        accepts `promotion.approve`. A Workspace Admin holds the second and not
        the first, so the screen refused somebody the API would have let
        through: the Start/Stop toggle rendered CAPABILITY_NOT_HELD for a person
        who could stop the version by calling the route directly.

        The console names both, and this is what stops the two lists drifting.
        """
        from app.autopilot.governance import MANAGEMENT_CAPABILITIES

        ops = (frontend_src / "pages" / "areas" / "Operations.tsx").read_text(
            encoding="utf-8", errors="replace"
        )
        for cap in MANAGEMENT_CAPABILITIES["release.prod"]:
            assert f"'{cap}'" in ops, (
                f"the release console does not consider {cap}, which the Prod "
                f"guard accepts — somebody the server allows is refused by the "
                f"screen"
            )


class TestTheModelGateIsTheAdminTier:
    """Gate 5 — HELIX_MAKER_CHECKER.md §6.5: a Creator REQUESTS a model and a
    Workspace Admin or Super Admin decides it. `model.manage` cannot guard the
    decision — a Creator holds it — and a Reviewer is not a gate-5 decider,
    so `proposal.gate` cannot either. `model.gate` accepts only the admin
    tier's own catalogue actions."""

    GATE_ROUTES = (
        ("model_routes.py", "/catalogue/models/requests"),
        ("model_routes.py", "/catalogue/models/requests/{request_id}:approve"),
        ("model_routes.py", "/catalogue/models/requests/{request_id}:reject"),
        ("model_routes.py", "/catalogue/models/requests:approve-all"),
    )

    def test_every_decision_route_carries_the_model_gate(self):
        missing = []
        for fname, path in self.GATE_ROUTES:
            src = (API / fname).read_text(encoding="utf-8", errors="replace")
            if f'"{path}"' not in src:
                missing.append(f"{fname}: {path} is gone")
                continue
            seg = src[src.index(f'"{path}"'):]
            seg = seg[: seg.index("\ndef ")]
            if 'requires("model.gate")' not in seg:
                missing.append(f"{fname}: {path} is not guarded by model.gate")
        assert not missing, "\n".join(missing)

    def test_the_request_route_is_the_makers(self):
        """Requesting stays `model.manage` — a Creator's act."""
        src = (API / "model_routes.py").read_text(encoding="utf-8", errors="replace")
        seg = src[src.index('"/catalogue/models:request"'):]
        seg = seg[: seg.index("\ndef ")]
        assert 'requires("model.manage")' in seg

    def test_a_creator_and_a_reviewer_do_not_pass_the_model_gate(self):
        import pytest as _pytest

        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability
        from app.errors import HelixError

        for role in ("creator", "reviewer"):
            acting = ActingPrincipal(principal=None, role=role,
                                     capabilities=frozenset(_ROLE_ACTIONS[role]))
            with _pytest.raises(HelixError):
                require_capability(acting, "model.gate")
        # The Creator can still REQUEST — that is their half of the gate.
        acting = ActingPrincipal(principal=None, role="creator",
                                 capabilities=frozenset(_ROLE_ACTIONS["creator"]))
        require_capability(acting, "model.manage")

    def test_the_admin_tier_passes_the_model_gate(self):
        from app.api.deps import _ROLE_ACTIONS
        from app.autopilot.governance import ActingPrincipal, require_capability

        acting = ActingPrincipal(principal=None, role="workspace_admin",
                                 capabilities=frozenset(_ROLE_ACTIONS["workspace_admin"]))
        require_capability(acting, "model.gate")

    def test_the_model_gate_never_accepts_a_makers_capability(self):
        from app.autopilot.governance import MANAGEMENT_CAPABILITIES

        accepted = MANAGEMENT_CAPABILITIES["model.gate"]
        assert accepted == ("role.grant", "access.recertify")
        assert "model.manage" not in accepted and "proposal.open" not in accepted

    def test_an_organisation_wide_model_is_governed_at_the_organisation(self):
        """The defect, pinned. A request whose model every workspace will see
        was recorded at the REQUESTER's workspace, so the Workspace Admin who
        happened to contain them saw it in their queue — and `_scope_covered`
        is the same check the decide guard uses, so they could approve it.

        The governing scope is what both read; deriving it from visibility is
        the fix, and this asserts the authority outcome rather than the
        column."""
        from app.api.model_routes import _governing_scope, _scope_covered

        wsa = ("org.pwc.finance",)      # the requester's own workspace admin
        sa = ("org.pwc",)               # the organisation's admin

        org_wide = _governing_scope("organization", "org.pwc.finance")
        assert org_wide == "org.pwc"
        assert not _scope_covered(wsa, org_wide), (
            "a Workspace Admin can decide an organisation-wide model request")
        assert _scope_covered(sa, org_wide)

        # The narrower cases must keep working, or the fix has traded one
        # wrong answer for another.
        for visibility in ("department", "private"):
            scope = _governing_scope(visibility, "org.pwc.finance")
            assert scope == "org.pwc.finance"
            assert _scope_covered(wsa, scope)
            assert _scope_covered(sa, scope), (
                "a Super Admin no longer covers a workspace request")

    def test_only_organisation_visibility_escalates_to_the_super_admin(self):
        """AgentCore's `_requires_super_admin_approval` verbatim: the test is
        the visibility and nothing else. A private model is its workspace's
        business, not the organisation's."""
        import ast
        import inspect
        import textwrap

        from app.api import model_routes

        fn = ast.parse(
            textwrap.dedent(inspect.getsource(model_routes._resolve_model_approver))
        ).body[0]
        if (fn.body and isinstance(fn.body[0], ast.Expr)
                and isinstance(fn.body[0].value, ast.Constant)):
            fn.body = fn.body[1:]
        code = ast.unparse(fn)
        assert "!= 'organization'" in code, (
            "the approver no longer routes on organisation visibility alone")
