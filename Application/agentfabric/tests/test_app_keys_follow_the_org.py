"""App keys at run time (G8): a deleted organisation's apps are refused, and `local` keys are per developer."""
from types import SimpleNamespace
from uuid import uuid4

from conftest import requires_agentcore_api, run_async


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class _Session:
    def __init__(self, key=None, app=None):
        self.key, self.app, self.queries, self.added = key, app, [], []

    async def exec(self, query):
        self.queries.append(str(query))
        return _Rows([self.key] if self.key else [])

    async def get(self, _cls, _id):
        return self.app

    def add(self, obj):
        self.added.append(obj)


def _request(raw):
    return SimpleNamespace(headers={"authorization": f"Bearer {raw}"})


@requires_agentcore_api
def test_a_deleted_organisations_app_is_refused(monkeypatch):
    from agentcore.api import coded_app_llm
    from agentcore.services.auth import org_status

    async def gone(_org):
        return False

    monkeypatch.setattr(org_status, "org_is_active", gone)
    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), status="active")
    key = SimpleNamespace(app_id=app.id, environment="prod", last_used_at=None)
    out = run_async(coded_app_llm._caller(_request("hxa_" + "x" * 20), _Session(key, app)))
    assert getattr(out, "status_code", None) == 403 and b"org_deleted" in out.body


@requires_agentcore_api
def test_an_active_organisations_app_is_served(monkeypatch):
    from agentcore.api import coded_app_llm
    from agentcore.services.auth import org_status

    async def active(_org):
        return True

    monkeypatch.setattr(org_status, "org_is_active", active)
    app = SimpleNamespace(id=uuid4(), org_id=uuid4(), status="active")
    key = SimpleNamespace(app_id=app.id, environment="uat", last_used_at=None)
    assert run_async(coded_app_llm._caller(_request("hxa_" + "y" * 20), _Session(key, app))) == (app, "uat")


@requires_agentcore_api
def test_a_local_key_replaces_only_that_developers_own():
    from agentcore.api import coded_app_llm

    session = _Session()
    run_async(coded_app_llm.issue_key(session, uuid4(), "local", uuid4()))
    run_async(coded_app_llm.issue_key(session, uuid4(), "uat", uuid4()))
    local_where, uat_where = (q.split("WHERE", 1)[1] for q in session.queries)
    assert "created_by" in local_where          # one developer's `helix dev` leaves a colleague's key alone
    assert "created_by" not in uat_where        # a deployed environment still has exactly one key
