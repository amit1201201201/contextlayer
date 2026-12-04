"""The capability seam calls the real control plane, and does not fail open.

Four properties, each of which has a plausible-looking wrong version:

1. A base URL that already ends in ``/platform/v1`` must not be doubled. The
   wrong version answers 404, and a 404 from ``/me/capabilities`` is
   indistinguishable at the call site from "this person holds nothing".
2. With a control plane configured, an unreachable one **denies**. The wrong
   version quietly returns the permissive dev role map, which is the exact
   shape of a production authorisation bypass.
3. A bounded stale answer is preferred to a denial — but only inside the
   window. "Stale beats nothing" without a bound is "forever beats correct".
4. The cache is keyed on the ACTING SUBJECT. The wrong version keys on the
   org or the scope, and hands one person another person's actions.

No database and no network: `_fetch` is the only I/O and it is replaced.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

CORE = Path(__file__).resolve().parents[2]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from app.api.deps import CapabilitiesClient, ControlPlaneUnavailable  # noqa: E402
from app.db.session import Principal  # noqa: E402

ORG = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
ALICE = uuid.UUID("aaaaaaaa-3333-4000-8000-00000000000a")
BOB = uuid.UUID("aaaaaaaa-3333-4000-8000-00000000000b")


def _principal(user_id: uuid.UUID, role: str = "reviewer") -> Principal:
    p = Principal(user_id=user_id, org_id=ORG, scope_paths=("org_a",))
    object.__setattr__(p, "_dev_role", role)
    return p


def _client(**kw) -> CapabilitiesClient:
    CapabilitiesClient._cache.clear()
    kw.setdefault("service_key", "s3cret")
    return CapabilitiesClient("http://127.0.0.1:8007", **kw)


def test_base_url_is_not_doubled():
    """`/platform/v1` in the configured value is normalised away, not appended."""
    assert CapabilitiesClient("http://cp:8007/platform/v1").base_url == "http://cp:8007"
    assert CapabilitiesClient("http://cp:8007/").base_url == "http://cp:8007"
    assert CapabilitiesClient("http://cp:8007").base_url == "http://cp:8007"


def test_the_call_is_made_for_the_acting_subject():
    seen: list[dict] = []
    c = _client()
    c._fetch = lambda subject, org_id, scope: (  # type: ignore[method-assign]
        seen.append({"subject": subject, "org": org_id, "scope": scope}),
        {"actions": ["lake.read", "proposal.approve"]},
    )[1]
    out = c.capabilities_for(_principal(ALICE))
    assert seen == [{"subject": str(ALICE), "org": str(ORG), "scope": "org_a"}]
    # Containment, not equality: `_normalise_control_plane_actions` also emits
    # the local alias for a platform key (`proposal.approve` -> also
    # `proposal.decide`), and this test is about WHICH SUBJECT was asked for,
    # not about the size of the answer.
    assert {"lake.read", "proposal.approve"} <= set(out["actions"])


def test_platform_qualified_helix_actions_are_available_to_local_guards():
    """The shared catalogue is namespaced; Helix route guards are not."""
    c = _client()
    c._fetch = lambda *args: {  # type: ignore[method-assign]
        "actions": ["helix.source.manage", "helix.model.manage"]
    }
    actions = c.capabilities_for(_principal(ALICE))["actions"]
    assert "helix.source.manage" in actions
    assert "source.manage" in actions
    assert "model.manage" in actions


def test_two_people_do_not_share_a_cache_entry():
    """Keyed on the subject. Keyed on the org, Bob would inherit Alice's grant."""
    c = _client()
    answers = {str(ALICE): ["lake.read", "proposal.approve"], str(BOB): ["lake.read"]}
    c._fetch = lambda subject, org_id, scope: {"actions": answers[subject]}  # type: ignore[method-assign]
    # The property is ISOLATION: Alice's extra grant must not reach Bob. Stated
    # as a difference rather than as two exact lists, so that translating a
    # platform key into its local alias cannot make this test fail for a reason
    # that has nothing to do with caching.
    alice = set(c.capabilities_for(_principal(ALICE))["actions"])
    bob = set(c.capabilities_for(_principal(BOB))["actions"])
    assert "proposal.approve" in alice and "proposal.approve" not in bob
    assert "proposal.decide" in alice and "proposal.decide" not in bob
    assert "lake.read" in alice and "lake.read" in bob
    # ...and Alice still reads her own answer back out of the cache.
    assert set(c.capabilities_for(_principal(ALICE))["actions"]) == alice


def test_an_unreachable_control_plane_denies_rather_than_falling_back():
    """THE property. Helix has no legacy answer, so it must not invent one."""
    c = _client(dev_mode=False)

    def boom(*a, **k):
        raise ConnectionError("connection refused")

    c._fetch = boom  # type: ignore[method-assign]
    try:
        c.capabilities_for(_principal(ALICE))
    except ControlPlaneUnavailable as exc:
        assert exc.status == 503
        assert "8007" in (exc.remediation or "")
    else:  # pragma: no cover - the failure this test exists for
        raise AssertionError(
            "an unreachable control plane returned capabilities instead of denying"
        )


def test_a_stale_answer_is_served_but_only_inside_the_window():
    c = _client(dev_mode=False, cache_ttl_s=0, stale_max_age_s=900)
    c._fetch = lambda *a, **k: {"actions": ["lake.read"]}  # type: ignore[method-assign]
    assert c.capabilities_for(_principal(ALICE))["actions"] == ["lake.read"]

    def boom(*a, **k):
        raise ConnectionError("down")

    c._fetch = boom  # type: ignore[method-assign]
    # Inside the window: the cached answer, not a denial.
    assert c.capabilities_for(_principal(ALICE))["actions"] == ["lake.read"]

    # Outside it: a denial, not a permanently stale grant.
    c.stale_max_age_s = 0
    try:
        c.capabilities_for(_principal(ALICE))
    except ControlPlaneUnavailable:
        pass
    else:  # pragma: no cover
        raise AssertionError("a stale answer outlived stale_max_age_s")


def test_no_control_plane_configured_is_the_only_route_to_the_dev_map():
    """An unconfigured laptop still boots; a configured deployment never uses it."""
    c = CapabilitiesClient("", service_key="")
    assert "proposal.approve" in c.capabilities_for(_principal(ALICE, "reviewer"))["actions"]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok  {name}")
    print("all capability-seam checks passed")
