"""The control plane and the route guards must agree on capability NAMES.

Stripping the ``helix.`` prefix was only half the translation, and the missing
half was invisible from both sides. The platform catalogue issues
``helix.lake.compile``, ``helix.proposal.approve``, ``helix.product.publish``
and ``helix.promotion.approve``; the guards ask for ``compile.run``,
``proposal.decide``, ``release.request`` and ``release.approve``. Those four are
exactly the release ladder, so an **org super-admin holding every capability the
platform can issue** was refused at compile, at every proposal decision, at
Dev publish, at the Test freeze and at the Prod promotion.

It reads as a missing role binding. The control plane insists it granted 26
actions, the guard insists the identity carries none of the four it wants, and
both are telling the truth about different strings. That is why it survived a
prefix fix written for this same bug -- and why the assertion below is a diff
between the two vocabularies rather than a spot-check of one alias.

The second test is the one that matters long-term: **a guard added tomorrow
that asks for a name the platform never issues is dead on arrival**, and dead
in a way no unit test of that route would notice, because the dev capability
map is permissive and a laptop always passes.
"""
from __future__ import annotations

import re
from pathlib import Path

from app.api.deps import _normalise_control_plane_actions as normalise

#: Every capability the platform catalogue can issue for Helix, as returned by
#: `GET /platform/v1/me/capabilities?product=helix` for a super-admin.
PLATFORM_SUPER_ADMIN = (
    "helix.access.recertify", "helix.breakglass.invoke", "helix.concept.write",
    "helix.connection.create", "helix.grant.manage", "helix.lake.compile",
    "helix.lake.delete", "helix.lake.read", "helix.ledger.read", "helix.model.manage",
    "helix.product.consume", "helix.product.delete", "helix.product.promote.prod",
    "helix.product.promote.test", "helix.product.publish", "helix.product.share",
    "helix.product.share.external", "helix.profile.manage",
    "helix.promotion.approve", "helix.promotion.request", "helix.proposal.approve",
    "helix.proposal.open", "helix.pulse.operate", "helix.queue.work",
    "helix.role.grant", "helix.rule.manage", "helix.secret.reveal",
    "helix.source.manage",
)

APP = Path(__file__).resolve().parents[2] / "app"


def _guards_in_source() -> set[str]:
    """Every capability any route actually asks for, read from the source.

    Read from source rather than listed here on purpose: a hand-maintained list
    is a list that stops matching the routes, and then this test guards a copy
    of the problem instead of the problem.
    """
    found: set[str] = set()
    for path in APP.rglob("*.py"):
        found.update(re.findall(r'requires\("([a-z_.]+)"\)', path.read_text(encoding="utf-8")))
    return found


def test_super_admin_can_reach_every_guarded_route() -> None:
    """The org owner must not be refused by their own platform."""
    granted = normalise(PLATFORM_SUPER_ADMIN)
    unreachable = sorted(_guards_in_source() - granted)
    assert not unreachable, (
        "An org super-admin holding every platform capability still cannot reach: "
        f"{unreachable}. Either the guard should ask for a name the platform "
        "issues, or _ACTION_ALIASES in app/api/deps.py needs the translation."
    )


def test_every_guard_is_issuable_by_the_platform() -> None:
    """A guard asking for a name nothing issues is a permanently closed door.

    This is the forward-looking half. `test_super_admin_...` would also fail,
    but it reads as "super-admin is missing something"; this one names the
    actual defect, which is a route nobody can ever call.
    """
    issuable = normalise(PLATFORM_SUPER_ADMIN)
    orphans = sorted(g for g in _guards_in_source() if g not in issuable)
    assert not orphans, (
        f"These guards ask for capabilities the platform never issues: {orphans}. "
        "No role binding can satisfy them, so the routes are unreachable in "
        "every deployment that has a control plane."
    )


def test_aliases_never_promote_a_requester_to_an_approver() -> None:
    """The request end and the approve end must stay separate.

    `release.approve` is the four-eyes side of the ladder. If it were reachable
    from a requester's own capabilities, the separation the CHECK constraint
    enforces in the database would already have been given away in the guard.
    """
    requester = normalise(
        ["helix.product.publish", "helix.promotion.request", "helix.product.promote.test"]
    )
    assert "release.request" in requester
    assert "release.approve" not in requester


def test_a_consumer_gains_nothing_from_aliasing() -> None:
    """Aliases translate; they must never widen."""
    consumer = normalise(["helix.product.consume", "helix.lake.read"])
    assert not [a for a in consumer if a.startswith("release.")]
    assert "compile.run" not in consumer
    assert "proposal.decide" not in consumer


def test_unqualified_and_unknown_actions_pass_through_unchanged() -> None:
    """Nothing is invented for a key the catalogue does not define."""
    out = normalise(["something.made.up", "", "   ", "helix.source.manage"])
    assert "something.made.up" in out
    assert "source.manage" in out
    assert "" not in out
