"""Immutable artefact storage — the backend `helix_object_store_refs` was waiting for.

`helix_object_store_refs` has existed since the schema was written, carrying
`bucket`, `object_key`, `sha256` and `purpose`; `helix_okf_bundles.object_ref_id`
has existed alongside it; and `config.py` has declared an endpoint and a bucket.
Nothing implemented the storage itself, so a rendered bundle over the 64 MB
inline limit raised *"the backend is not implemented yet"* and a large product
could not be released at all.

**Content-addressed, always.** The object key is derived from the sha256 of the
bytes, so storing the same bundle twice costs one object and a re-render that
changed nothing cannot produce a second copy. It also makes retrieval
self-verifying: a read whose digest does not match its key is corruption, and it
is detected rather than served.

**Two backends, one contract.** `fs` writes under a directory and is the honest
default for a single-node deployment — it needs no credentials, no network and
no dependency. `s3` speaks the S3 HTTP API directly over `httpx` with SigV4
signed from the standard library, because adding an SDK to move some bytes is a
dependency this codebase does not need.

Neither backend is chosen implicitly by availability: `object_store_backend`
says which one, and a misconfigured store fails loudly at write time rather than
silently degrading to the other.
"""

from .objects import (  # noqa: F401
    ObjectStoreError,
    available,
    describe,
    get,
    put,
)
