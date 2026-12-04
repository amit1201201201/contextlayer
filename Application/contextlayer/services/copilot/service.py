"""Helix Copilot — the reference Mode-2 consumer. Port 8104, separate origin.

The platform's own copilot is deliberately built on the **public primitives**
rather than on internal access. Two reasons, and the second is the one that
matters:

* it proves the Mode-2 developer experience is good, because we have to live
  with it;
* it means the primitives cannot quietly rot, because our own product breaks
  first.

A **separate origin**, because a consumer sharing an origin with the platform
inherits its cookies — and the whole point is that a consumer authenticates with
a grant, not with a session it happened to pick up.
"""
from __future__ import annotations

import os

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

# Defaults to CORE's port, not the gateway's. Core mounts the same `/gw/v1/*`
# router the standalone gateway does, so this reaches the identical routes --
# and it reaches them without requiring a second process that is no longer
# deployed. Point HELIX_GATEWAY_URL at :8101 if you are deliberately running
# the standalone gateway and want the traffic to go through it.
#
# Note this changes nothing about how the copilot AUTHENTICATES: it still sends
# a grant and still gets a 401 without one. It is a consumer either way, which
# is the property the unit exists to demonstrate.
GATEWAY = os.environ.get("HELIX_GATEWAY_URL", "http://127.0.0.1:8100")
GRANT = os.environ.get("HELIX_GRANT", "")
ORG = os.environ.get("HELIX_ORG", "")

api = FastAPI(
    title="Context Helix · Copilot",
    version="0.1.0",
    description="The reference Mode-2 consumer, built on the public primitives.",
)


class Ask(BaseModel):
    question: str


def _headers() -> dict:
    return {"X-Helix-Grant": GRANT, "X-Helix-Org": ORG, "X-Helix-Role": "consumer"}


@api.post("/ask")
def ask(body: Ask) -> dict:
    """Progressive disclosure, done here rather than by the Gateway.

    ``search`` → fetch the top concepts → synthesise in *our* prompt with *our*
    model. The primitives pass the same policy door ``ask`` does, so the
    governance is identical and only the thinking moves.
    """
    with httpx.Client(timeout=30.0) as client:
        found = client.get(
            f"{GATEWAY}/gw/v1/search",
            params={"query": body.question, "limit": 5},
            headers=_headers(),
        ).json()

        concepts = []
        for hit in found.get("results", [])[:5]:
            if not hit.get("readable"):
                # A masked concept is LISTED but not readable. We surface that
                # rather than pretending it was never there — the model needs to
                # know governed material exists that it cannot see.
                concepts.append({"path": hit["path"], "redacted": True})
                continue
            concepts.append(
                client.get(
                    f"{GATEWAY}/gw/v1/concept",
                    params={"path": hit["path"]},
                    headers=_headers(),
                ).json()
            )

    return {
        "question": body.question,
        "concepts": concepts,
        "note": (
            "Mode 2: the platform certifies RETRIEVAL quality here, not "
            "synthesis. Synthesis correctness belongs to this consumer, and is "
            "established by real-agent UAT rather than by our certificate."
        ),
        "authority": found.get("authority"),
    }


@api.get("/health")
def health() -> dict:
    return {"status": "ok", "unit": "helix-copilot"}
