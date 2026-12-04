"""The Ontology & Metrics engine — AI proposes, determinism verifies, humans accept.

Replaces the hole where entity and relationship inference should have been. What
the product had was an FK diagram plus a taxonomy copied out of a pack, selected
by token overlap: `drug` matched `drug_dosages` because they share a token, and
never matched `medicine` because they share none. Nothing could ever propose
`Doctor part_of Department`, because no code path existed that would.

The deterministic scoring it replaces was not wrong to be deterministic — a
steward is owed a reason they can check. It was wrong to ask determinism to
infer meaning while the model wrote descriptions. So the model now proposes, and
determinism checks every claim against a profile built independently of it.
"""

from .engine import accept, synthesize
from .profile import EstateProfile, build as build_profile
from .verify import verify

__all__ = ["synthesize", "accept", "build_profile", "EstateProfile", "verify"]
