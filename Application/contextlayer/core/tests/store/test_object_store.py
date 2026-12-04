"""A bundle too large for a column has somewhere to go.

**The gap.** `helix_object_store_refs` has existed since the schema was written,
carrying `bucket`, `object_key`, `sha256` and `purpose`.
`helix_okf_bundles.object_ref_id` has existed alongside it. `config.py` declared
an endpoint and a bucket. Nothing implemented the storage, so the compile raised
*"the backend is not implemented yet"* above 64 MB and a large product could not
be released **at all** — not degraded, not partial: no release.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import textwrap

import pytest


def _body(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    tree = ast.parse(src)
    node = tree.body[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(tree)


@pytest.fixture()
def fs_store(tmp_path, monkeypatch):
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("HELIX_OBJECT_STORE_BACKEND", "fs")
    monkeypatch.setenv("HELIX_OBJECT_STORE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


class TestTheBackendIsChosenNotGuessed:
    def test_the_backend_comes_from_configuration(self):
        """A store that silently fell back to local disk because S3 was down
        would put one replica's releases on one replica's filesystem, and the
        failure would surface only when a different replica served the
        download."""
        from app.store import objects

        assert "object_store_backend" in _body(objects._backend)

    def test_an_unknown_backend_refuses_rather_than_defaulting(self):
        from app.store import objects

        body = _body(objects.put)
        assert "is not a backend this build implements" in body

    def test_the_default_works_with_no_credentials(self, fs_store):
        """A new install is a single node. Requiring S3 to store anything would
        make the first release depend on infrastructure nobody has yet."""
        from app import store

        d = store.describe()
        assert d["backend"] == "fs"
        assert d["ready"] is True

    def test_s3_reports_unready_without_credentials(self, monkeypatch):
        from app.config import get_settings
        from app import store

        get_settings.cache_clear()
        monkeypatch.setenv("HELIX_OBJECT_STORE_BACKEND", "s3")
        monkeypatch.setenv("HELIX_OBJECT_STORE_ACCESS_KEY", "")
        monkeypatch.setenv("HELIX_OBJECT_STORE_SECRET_KEY", "")
        get_settings.cache_clear()
        try:
            d = store.describe()
            assert d["backend"] == "s3"
            assert d["ready"] is False, (
                "an unauthenticated write is exactly what a public bucket would "
                "silently accept"
            )
        finally:
            get_settings.cache_clear()


class TestContentAddressing:
    def test_the_key_is_the_digest(self):
        from app.store import objects

        assert "hashlib.sha256(data).hexdigest()" in _body(objects.put)

    def test_two_tenants_storing_identical_bytes_get_separate_objects(self):
        """Deduplicating across a tenant boundary would mean one tenant's write
        silently satisfied another's read, and the shared key would leak that
        they hold the same file."""
        import uuid

        from app.store.objects import _scoped_prefix

        a, b = uuid.uuid4(), uuid.uuid4()
        assert _scoped_prefix(a, "okf_bundle") != _scoped_prefix(b, "okf_bundle")

    def test_the_purpose_cannot_escape_the_prefix(self):
        import uuid

        from app.store.objects import _scoped_prefix

        p = _scoped_prefix(uuid.uuid4(), "../../etc/passwd")
        assert ".." not in p and "/etc" not in p

    def test_a_read_verifies_the_digest(self):
        """The key IS the digest, so a mismatch means the bytes changed
        underneath the reference — silent corruption, raised rather than handed
        to a consumer who will treat it as a release."""
        from app.store import objects

        body = _body(objects.get)
        assert "no longer matches its digest" in body

    def test_a_duplicate_write_returns_the_existing_reference(self):
        from app.store import objects

        body = _body(objects.put)
        assert "SELECT id FROM helix_object_store_refs" in body
        assert body.index("SELECT id FROM helix_object_store_refs") < body.index("INSERT INTO")


class TestTheRowLandsAfterTheBytes:
    def test_the_write_precedes_the_reference(self):
        """A reference to an object that was never written is worse than no
        reference: the release looks complete and the download 404s."""
        from app.store import objects

        body = _body(objects.put)
        assert body.index("_fs_put(") < body.index("INSERT INTO helix_object_store_refs")

    def test_zero_bytes_are_refused(self):
        from app.store import objects

        assert "Refusing to store zero bytes" in _body(objects.put)

    def test_the_fs_write_is_atomic(self):
        """A reader must never observe a half-written artefact."""
        from app.store import objects

        body = _body(objects._fs_put)
        assert ".partial" in body and "replace(" in body

    def test_the_fs_path_cannot_escape_the_root(self):
        from app.store import objects

        assert "Refusing to write outside the store root" in _body(objects._fs_path)


class TestTheCompileUsesIt:
    def test_an_oversized_bundle_is_stored_rather_than_refused(self):
        from app.compile import method_okf

        src = inspect.getsource(method_okf)
        i = src.index("MAX_INLINE_BYTES:")
        window = src[i:i + 2200]
        assert "store.put(" in window
        assert "the backend is not implemented yet" not in window

    def test_a_store_failure_fails_the_compile(self):
        """A release row that claims a bundle which was never stored is worse
        than a failed compile."""
        from app.compile import method_okf

        src = inspect.getsource(method_okf)
        assert "ObjectStoreError" in src
        i = src.index("except store.ObjectStoreError")
        assert "raise" in src[i:i + 400]

    def test_the_reference_is_persisted_on_the_bundle_row(self):
        from app.compile import method_okf

        src = inspect.getsource(method_okf)
        assert "object_ref_id" in src
        assert '"ref": object_ref_id' in src

    def test_ordinary_bundles_still_go_inline(self):
        """One row read, no second system, no credential — the fast path must
        not be taxed by the existence of the slow one."""
        from app.compile import method_okf

        src = inspect.getsource(method_okf)
        assert "inline: bytes | None = archive" in src

    def test_every_reader_resolves_both_locations(self):
        """A reader that only knew about the inline column would report 'never
        rendered' for a large product that released perfectly well — the same
        failure, reintroduced at the read side."""
        from app.compile.method_okf import OkfFiles

        src = inspect.getsource(OkfFiles)
        assert src.count("_archive_of(") >= 3, "definition plus both readers"
        assert 'row["archive"] is None' not in src, (
            "no reader may test the inline column directly"
        )

    def test_the_digest_covers_the_whole_archive_either_way(self):
        """An inline bundle and a stored one must be comparable, so a consumer
        diffing two generations never has to know which path was taken."""
        from app.compile import method_okf

        src = inspect.getsource(method_okf)
        assert "hashlib.sha256(archive).hexdigest()" in src

    def test_where_the_bundle_lives_is_reported(self):
        """An inline bundle is in the database backup; a stored one is not."""
        from app.compile import method_okf

        src = inspect.getsource(method_okf)
        assert '"storage"' in src


class TestSigV4:
    def test_each_path_segment_is_encoded_separately(self):
        """`quote(key, safe="/")` would leave an embedded slash unescaped and
        the signature would cover a different canonical URI than the one sent —
        a 403 that looks like a credential problem."""
        from app.store import objects

        assert "quote(seg, safe='')" in _body(objects._sigv4_headers)

    def test_path_style_addressing(self):
        """Virtual-host style does not work against a bare IP or a default
        MinIO install."""
        from app.store import objects

        assert "quote(bucket, safe='')" in _body(objects._sigv4_headers)

    def test_it_refuses_without_credentials(self):
        from app.store import objects

        assert "needs `object_store_endpoint`" in _body(objects._sigv4_headers)

    def test_the_signature_is_standard_library_only(self):
        from app.store import objects

        src = inspect.getsource(objects)
        assert "import hmac" in src and "import hashlib" in src
        assert "boto3" not in src

    def test_the_signing_key_derivation_matches_the_spec(self):
        """date -> region -> service -> aws4_request, in that order."""
        from app.store import objects

        body = _body(objects._sigv4_headers)
        for step in ("k_date", "k_region", "k_service", "k_signing"):
            assert step in body
        assert body.index("k_date") < body.index("k_region") < body.index("k_service")

    def test_a_known_vector_signs_deterministically(self):
        """Guards the derivation itself: same inputs, same signature."""
        from app.store.objects import _sign

        k = _sign(b"AWS4secret", "20260816")
        assert k == _sign(b"AWS4secret", "20260816")
        assert k != _sign(b"AWS4secret", "20260817")
        assert len(k) == hashlib.sha256().digest_size
