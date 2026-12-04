"""
The FHIR R4 connector — a source with **no schema to introspect**.

Every other connector in the catalogue asks a database for its catalogue. There
is no catalogue here. A FHIR server declares what it can do in a
``CapabilityStatement`` at ``/metadata``, and that declaration is the whole of
discovery: which resource types exist, and which search parameters each one
supports.

That difference is why this connector is worth having beyond "one more logo". It
forces three things to be right that a relational-only SPI never exercises:

* **Capability flags must come from what the SERVER declares**, not from what
  FHIR servers usually do. ``incremental`` is reported true only because
  ``_lastUpdated`` appears in the CapabilityStatement for that resource type. A
  connector that assumes it produces a lake that silently stops updating against
  a server that does not support it.
* **Paging is by CURSOR, not offset.** A FHIR Bundle carries a ``link`` array,
  and the walk ends when no ``next`` relation appears. Substituting
  ``offset += count`` looks equivalent and is not: it re-reads and skips records
  whenever the underlying set changes mid-scan, which on a busy clinical system
  is always.
* **Read-only is a property of the token, not of a GRANT.** There is no
  ``ALTER DEFAULT PRIVILEGES`` for an HTTP API. The connector reports what it can
  actually establish — that it did not attempt a write — and says plainly that
  the server's authorisation model is what constrains it, rather than implying a
  guarantee it cannot make.

Deletions are **not** detectable: a resource removed from a FHIR server stops
appearing in searches, and a ``_lastUpdated`` poll can never observe an absence.
The flag says so, because a lake that drifts upward forever is the failure that
follows from claiming otherwise.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Iterable

from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

#: Bounded. A FHIR server with a million Observations must not be walked in one
#: `discover()` — and a connector that pages forever against a misconfigured
#: server is indistinguishable from a hang.
MAX_PAGES = 200
PAGE_SIZE = 100
TIMEOUT = 30


class FhirConnector(Connector):
    kind = "fhir"
    version = "1.0.0"
    display_name = "FHIR R4 (clinical API)"
    package_type = "connector"

    # ------------------------------------------------------------------ #
    def capabilities(self) -> Capabilities:
        return Capabilities(
            # Declared cautiously here and CONFIRMED per resource type in
            # discover(), which reads the server's own CapabilityStatement.
            # This is the static floor; the truth is per-server.
            incremental=True,
            change_feed=False,
            # FHIR search is not arbitrary predicate pushdown. A handful of
            # named parameters is not SQL, and claiming pushdown would let the
            # planner generate filters the server silently ignores — which
            # returns MORE rows than asked for, not fewer.
            pushdown=False,
            schema_evolution=True,
            # A deleted resource simply stops appearing. No poll can observe an
            # absence, so a lake fed this way drifts upward forever unless a
            # periodic full reconciliation runs.
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        return [
            AuthMethod(
                key="bearer",
                label="Bearer token",
                fields=[
                    {"name": "base_url", "type": "string", "required": True,
                     "hint": "The FHIR base, e.g. https://server/fhir/R4 — not the /metadata path."},
                    {"name": "token", "type": "secret", "required": True},
                ],
            ),
            AuthMethod(
                key="basic",
                label="Username and password",
                fields=[
                    {"name": "base_url", "type": "string", "required": True},
                    {"name": "username", "type": "string", "required": True},
                    {"name": "password", "type": "secret", "required": True},
                ],
            ),
            AuthMethod(
                key="none",
                # Said out loud rather than left to be discovered: an open FHIR
                # endpoint carrying real patient data is a reportable incident,
                # and the option exists for public test servers only.
                #
                # Carried in the LABEL rather than a `note` field, which
                # `AuthMethod` does not have — passing one raised a TypeError
                # the moment anything enumerated the connector registry, and
                # nothing had, so a connector in daily use could not be listed.
                label="Open server, no credential — public test servers only; "
                      "an open endpoint holding PHI is a breach",
                secretless=True,
                fields=[{"name": "base_url", "type": "string", "required": True}],
            ),
        ]

    # ------------------------------------------------------------------ #
    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        headers = {"Accept": "application/fhir+json"}
        if token := config.get("token"):
            headers["Authorization"] = f"Bearer {token}"
        elif config.get("username") is not None:
            import base64

            raw = f"{config.get('username')}:{config.get('password', '')}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        return headers

    def _get(self, config: dict[str, Any], url: str) -> dict[str, Any]:
        req = urllib.request.Request(url, headers=self._headers(config), method="GET")
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _url(self, config: dict[str, Any], path: str, params: dict[str, Any] | None = None) -> str:
        base = str(config.get("base_url", "")).rstrip("/")
        url = f"{base}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return url

    # ------------------------------------------------------------------ #
    def test(self, config: dict[str, Any]) -> TestResult:
        try:
            cap = self._get(config, self._url(config, "metadata"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            # A FHIR server refuses with an OperationOutcome carrying a
            # diagnostics string. Surfacing it beats "HTTP 401", which tells an
            # operator nothing about which credential was wrong.
            detail = f"HTTP {exc.code}"
            try:
                outcome = json.loads(body)
                if outcome.get("resourceType") == "OperationOutcome":
                    detail += ": " + "; ".join(
                        i.get("diagnostics", "") for i in outcome.get("issue", [])
                    )
            except json.JSONDecodeError:
                detail += f": {body}"
            return TestResult(ok=False, detail=detail)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return TestResult(ok=False, detail=f"Could not reach the FHIR base URL: {exc}")

        if cap.get("resourceType") != "CapabilityStatement":
            return TestResult(
                ok=False,
                detail=("The /metadata endpoint did not return a CapabilityStatement. "
                        "Check that base_url is the FHIR base and not the server root."),
            )

        version = cap.get("fhirVersion", "unknown")
        software = (cap.get("software") or {}).get("name", "unknown")
        types = sorted(
            r.get("type") for rest in cap.get("rest", []) for r in rest.get("resource", [])
        )

        # `/metadata` is conventionally UNAUTHENTICATED — a CapabilityStatement
        # is meant to be discoverable before you have a token. So reaching it
        # proves the URL and nothing about the credential, and a connection that
        # tests green here would fail every subsequent read.
        #
        # Exercise an actual search, bounded to one record. This is the
        # difference between "the server exists" and "we can read it".
        if types:
            probe = types[0]
            try:
                self._get(config, self._url(config, probe, {"_count": 1}))
            except urllib.error.HTTPError as exc:
                hint = ("No credential was supplied." if not (config.get("token") or config.get("username"))
                        else "The credential was rejected.")
                return TestResult(
                    ok=False,
                    detail=(f"The server is reachable and its CapabilityStatement lists "
                            f"{len(types)} resource types, but reading {probe} returned "
                            f"HTTP {exc.code}. {hint}"),
                )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                return TestResult(ok=False, detail=f"Reading {probe} failed: {exc}")

        return TestResult(
            ok=True,
            detail=(f"{software}, FHIR {version}, {len(types)} resource type(s): "
                    f"{', '.join(types[:8])}{'…' if len(types) > 8 else ''}"),
            # Deliberately False, always.
            #
            # A relational connector VERIFIES read-only by reading the role's
            # grants. There is no equivalent here: an HTTP API's authorisation
            # is the server's business, and this connector can establish only
            # that it does not itself issue writes. Reporting True would put a
            # green tick over a guarantee nobody made.
            read_only_verified=False,
            permitted_operations=["select"],
            grant_script=self.generate_grant_script(config),
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        return (
            "# FHIR has no GRANT statement. Constrain the credential at the server:\n"
            "#\n"
            "#   1. Issue a token whose scopes are READ ONLY. For SMART on FHIR that is\n"
            "#        patient/*.read  or  user/*.read  — never *.write, never *.*\n"
            "#   2. Scope it to the resource types this lake needs, not to all of them.\n"
            "#   3. Set an expiry, and record the rotation date in the catalogue.\n"
            "#\n"
            "# Helix issues only GET requests, and that is a property of this code\n"
            "# rather than of your server. The token is what actually constrains it.\n"
        )

    # ------------------------------------------------------------------ #
    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Read the CapabilityStatement. There is no schema.

        Each resource type becomes one discovered object. Its "columns" are the
        search parameters the server declares it supports — which is the closest
        honest analogue, because those are the only fields a caller can actually
        filter on.
        """
        cap = self._get(config, self._url(config, "metadata"))
        objects: list[DiscoveredObject] = []

        for rest in cap.get("rest", []):
            for resource in rest.get("resource", []):
                rtype = resource.get("type")
                if not rtype:
                    continue
                params = resource.get("searchParam") or []
                columns = [
                    {
                        "name": p.get("name"),
                        "type": p.get("type", "string"),
                        "nullable": True,
                        "note": p.get("documentation"),
                    }
                    for p in params
                    if p.get("name")
                ]
                # Every FHIR resource has an id and a lastUpdated; servers do not
                # list them as search parameters, and a lake needs both.
                columns = [
                    {"name": "id", "type": "id", "nullable": False},
                    {"name": "meta.lastUpdated", "type": "instant", "nullable": True},
                ] + columns

                interactions = {i.get("code") for i in (resource.get("interaction") or [])}
                supports_watermark = any(p.get("name") == "_lastUpdated" for p in params)

                obj = DiscoveredObject(
                    object_kind="fhir_resource",
                    object_name=rtype,
                    schema_name=None,
                    columns=columns,
                    declared_foreign_keys=[],
                    row_count_estimate=None,
                )
                # Sensitivity is NOT decided here.
                #
                # It was, briefly, and the classification was correct and had no
                # effect: discovery persistence calls `classify.classify_object`
                # centrally and never reads an attribute a connector bolted onto
                # the dataclass. The result was a fix that worked in the
                # connector and did nothing in the database.
                #
                # The right home is the rules engine, which is tenant-editable,
                # records its evidence, and applies to every source rather than
                # to this one. The three FHIR rules live in
                # `default_classification_rules.json` and match on
                # `object_name_regex` — which works because a FHIR object's name
                # IS its resource type, and resource types are standardised.
                # Capability is per resource type, not one flag for the whole
                # connection: a server may support _lastUpdated on Observation
                # and not on Patient.
                setattr(obj, "supports_incremental", supports_watermark)
                setattr(obj, "interactions", sorted(interactions))
                objects.append(obj)

        return objects

    # ------------------------------------------------------------------ #
    def profile(
        self, config: dict[str, Any], object_name: str, *, sample: int = 100
    ) -> list[ProfileResult]:
        """Counts and shape — the data plane, and a different elevation.

        A FHIR Bundle reports `total`, which is a real count rather than the
        planner estimate a relational profile returns. Sample values are NOT
        collected: every field on a clinical resource is PHI, and a sample of
        patient names in a profiling table is a disclosure with no upside.
        """
        bundle = self._get(
            config, self._url(config, object_name, {"_count": min(sample, PAGE_SIZE)})
        )
        entries = bundle.get("entry") or []
        total = bundle.get("total")

        # Field presence across the sample, which is the useful shape signal and
        # carries no values.
        present: dict[str, int] = {}
        for entry in entries:
            for key in (entry.get("resource") or {}):
                present[key] = present.get(key, 0) + 1

        n = len(entries) or 1
        return [
            ProfileResult(
                object_name=object_name,
                column_name=field_name,
                row_count=total,
                distinct_count=None,
                null_fraction=round(1 - count / n, 3),
                sample_values=[],
                masked=True,
            )
            for field_name, count in sorted(present.items())
        ]

    # ------------------------------------------------------------------ #
    def _walk(
        self, config: dict[str, Any], resource_type: str, params: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Follow the Bundle's `next` links until there are none.

        The termination condition is the ABSENCE of a `next` relation, never a
        page count reached or an empty page. A server that returns an empty page
        mid-walk (a filtered page, a permissions boundary) is not finished, and a
        connector that stops there silently truncates the source.
        """
        url = self._url(config, resource_type, {**params, "_count": PAGE_SIZE})
        for page in range(MAX_PAGES):
            bundle = self._get(config, url)
            for entry in bundle.get("entry") or []:
                resource = entry.get("resource")
                if resource:
                    yield resource

            nxt = next(
                (l.get("url") for l in (bundle.get("link") or [])
                 if l.get("relation") == "next"),
                None,
            )
            if not nxt:
                return
            url = nxt
        # The cap was hit. Say so rather than returning as though complete —
        # a truncated read reported as a full one is how a lake ends up
        # confidently missing half a source.
        raise RuntimeError(
            f"{resource_type}: stopped after {MAX_PAGES} pages of {PAGE_SIZE}. "
            "The read is INCOMPLETE. Narrow the query or raise MAX_PAGES."
        )

    def read(self, config: dict[str, Any], spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
        resource_type = spec.get("object_name")
        if not resource_type:
            return
        for resource in self._walk(config, resource_type, {}):
            yield {
                "object_name": resource_type,
                "id": resource.get("id"),
                "last_updated": (resource.get("meta") or {}).get("lastUpdated"),
                "resource": resource,
            }

    # ------------------------------------------------------------------ #
    def capture(self, config: dict[str, Any], cursor: str | None) -> Iterable[dict[str, Any]]:
        """Incremental capture by watermark — tier T4.

        The cursor is the highest `meta.lastUpdated` seen. `gt` rather than `ge`,
        because `ge` re-reads the boundary record on every poll forever; the cost
        of `gt` is that two resources updated in the same instant can straddle a
        poll, which the reconciliation sweep exists to catch.
        """
        resource_types = config.get("resource_types") or ["Patient", "Encounter", "Observation"]
        high_water = cursor

        for resource_type in resource_types:
            params = {"_lastUpdated": f"gt{cursor}"} if cursor else {}
            for resource in self._walk(config, resource_type, params):
                updated = (resource.get("meta") or {}).get("lastUpdated")
                if updated and (high_water is None or updated > high_water):
                    high_water = updated
                yield {
                    "object_name": resource_type,
                    "op": "upsert",
                    "id": resource.get("id"),
                    "cursor": updated,
                    "resource": resource,
                }

        if high_water and high_water != cursor:
            yield {"__cursor__": high_water}

    # ------------------------------------------------------------------ #
    def health(self, config: dict[str, Any]) -> HealthResult:
        start = time.monotonic()
        try:
            self._get(config, self._url(config, "metadata"))
        except Exception as exc:  # noqa: BLE001
            return HealthResult(reachable=False, detail=f"{type(exc).__name__}: {exc}")
        return HealthResult(
            reachable=True,
            latency_ms=round((time.monotonic() - start) * 1000, 1),
            detail=f"CapabilityStatement retrieved at {datetime.now(timezone.utc).isoformat()}",
        )
