"""Section 1.1: the spec accepts the three reference use cases and rejects broken manifests clearly."""
import json
from pathlib import Path

import pytest

from agenthelix.spec import SpecError, json_schema, parse

VOICE = """
name: debt-collect
auth: platform-sso
services:
  dashboard: { path: ./dashboard, route: / }
  api:       { path: ./api, route: /api, port: 8000, public-paths: [/api/call/incoming] }
  voice:     { path: ./voice, port: 8080, websocket: true, min-replicas: 1, concurrency: 20 }
jobs:
  campaign:  { path: ./campaign, command: "python run.py", schedule: "0 10 * * 1-5" }
secrets: [deepgram-key, elevenlabs-key, twilio-token, collections-db-url]
"""

INVOICE = """
name: invoice-flow
services:
  review-ui: { path: ./review-ui, route: /, build: { type: static, command: "npm ci && npm run build", output: dist } }
  api:       { path: ./api, route: /api, env: { DATABASE_URL: "${secret:invoices-db-url}" } }
  extractor: { path: ./extractor, scale-on: "queue:invoices", max-replicas: 10 }
  intake:    { path: ./intake }
secrets: [docintel-key, erp-api-token, invoices-db-url]
"""

CONTRACT = """
name: contract-studio
services:
  web:     { path: ./web, route: / }
  api:     { path: ./api, route: /api, health: /api/health }
  drafter: { path: ./drafter, agent: true }
release:
  migrate: { path: ./api, command: "alembic upgrade head" }
evals: { command: "pytest", required-for: prod }   # runs in ./evals
secrets: [contracts-db-url, contracts-blob]
"""


@pytest.mark.parametrize("text", [VOICE, INVOICE, CONTRACT], ids=["voice", "invoice", "contract"])
def test_reference_use_cases_are_valid(text):
    m = parse(text)
    assert m.services and m.version == 1


def test_defaults_are_applied():
    m = parse(INVOICE)
    assert m.auth == "platform-sso"
    assert m.services["intake"].min_replicas == 0 and m.services["intake"].size == "S"
    assert parse(CONTRACT).evals.required_for == ["prod"]


BROKEN = {
    "trigger without agent": ("name: app\nservices: { api: { path: ., route: / } }\n"
                              "triggers: { inbox: { email: { connector: mail } } }", "mark a service"),
    "trigger of both kinds": ("name: app\nservices: { api: { path: ., route: /, agent: true } }\n"
                              "triggers: { x: { email: { connector: a }, folder: { connector: b } } }",
                              "exactly one of 'email' or 'folder'"),
    "not yaml": ("name: [unclosed", "not valid YAML"),
    "no parts": ("name: empty-app", "at least one service or job"),
    "bad app name": ("name: My_App\nservices: { a: { path: . } }", "String should match pattern"),
    "typo setting": ("name: app\nservices: { api: { path: ., rout: /api } }", "did you mean 'route'"),
    "duplicate route": ("name: app\nservices: { a: { path: a, route: / }, b: { path: b, route: / } }",
                        "used by both"),
    "route without slash": ("name: app\nservices: { a: { path: a, route: api } }", "must start with '/'"),
    "undeclared secret": ("name: app\nservices: { a: { path: a, env: { DB: '${secret:db-url}' } } }",
                          "not listed under 'secrets:'"),
    "bad cron": ("name: app\njobs: { nightly: { path: j, command: run, schedule: 'every day' } }",
                 "5-field cron"),
    "min above max": ("name: app\nservices: { a: { path: a, min-replicas: 5, max-replicas: 2 } }",
                      "min-replicas cannot exceed"),
    "names too long": ("name: a-really-long-app-name\nservices: { a-long-service: { path: a } }",
                       "longer than 26"),
}


@pytest.mark.parametrize("case", BROKEN, ids=list(BROKEN))
def test_broken_manifests_fail_clearly(case):
    text, expected = BROKEN[case]
    with pytest.raises(SpecError) as err:
        parse(text)
    assert expected in str(err.value), f"{case}: got {err.value}"


def test_shipped_json_schema_is_current():
    shipped = Path(__file__).parents[1] / "schema" / "helix.schema.json"
    assert json.loads(shipped.read_text(encoding="utf-8")) == json_schema(), "run: helix schema > schema/helix.schema.json"
