"""Creating a user from the Admin page works for every role again (migration usr0001).

A membership is a role binding, and a binding needs the user's platform person. POST /users/ only made the person
after its transaction (and only behind a flag), so every create failed -- mislabelled "An organization with this
name already exists", then hidden behind the page's fallback lookup asking for 200 rows of an endpoint capped at 100.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "backend" / "base" / "agentcore"


def _src(rel):
    return (ROOT.parent / rel if rel.startswith("frontend") else CORE / rel).read_text(encoding="utf-8")


def test_the_membership_function_finds_or_creates_the_person_instead_of_raising():
    m = _src("alembic/versions/usr0001_a_new_user_has_a_person.py")
    upgrade = m[m.index("_PRINCIPAL = "):m.index("_PRINCIPAL_BEFORE = ")]
    assert "v_person := agentcore_user_person(p_user_id)" in upgrade
    assert "has no platform_person_id" not in upgrade
    person = m[m.index("_PERSON = "):m.index("_PRINCIPAL = ")]
    # the control plane's own matching rule, so the person made here is the one they sign in as
    assert "contact_email = v_email::citext OR primary_idp_subject = v_email" in person


def test_add_user_makes_the_person_before_any_grant():
    src = _src("api/users.py")
    body = src[src.index("async def add_user("):]
    made = body.index("SELECT agentcore_user_person(:u)")
    assert made < body.index("await grant_department_admin(") and made < body.index("await _ensure_org_membership(")


def test_only_a_duplicate_is_reported_as_already_existing():
    src = _src("api/users.py")
    mapping = src[src.index("except IntegrityError as e:", src.index("async def add_user(")):][:2500]
    assert 'duplicate = getattr(orig, "sqlstate", None) == "23505"' in mapping
    assert 'elif duplicate and "organization" in key:' in mapping


def test_the_admin_page_asks_for_no_more_than_the_endpoint_returns():
    page = _src("frontend/src/agentfabric/pages/AdminPage/index.tsx")
    assert "limit: 200" not in page and "limit: 100," in page
