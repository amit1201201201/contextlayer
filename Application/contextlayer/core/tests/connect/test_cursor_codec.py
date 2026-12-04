"""Unit tests for postgres.py's cursor codec helpers, `_encode_cursor`/`_decode_cursor`.

Pure functions, no DB needed. These specifically cover the NULL-watermark resumption fix:
a caller must be able to build the next cursor from any row it received -- including one
whose watermark was NULL -- using the exact same call, `_encode_cursor(watermark, key)`,
with no special-casing of its own.
"""
from app.connect.postgres import _NULL_PHASE, _decode_cursor, _encode_cursor


def test_encode_cursor_round_trips_a_normal_watermark():
    cursor = _encode_cursor("2026-01-01T00:00:00Z", "42")
    assert _decode_cursor(cursor) == ("2026-01-01T00:00:00Z", "42")


def test_encode_cursor_does_not_raise_on_a_null_watermark():
    # REGRESSION: this used to raise ValueError, leaving no way for a caller following the
    # documented "build the next cursor from the last row" contract to resume past a
    # NULL-watermark row.
    cursor = _encode_cursor(None, "3")
    assert _decode_cursor(cursor) == (_NULL_PHASE, "3")


def test_encode_cursor_null_watermark_never_serializes_as_the_string_none():
    # The bare string "None" would decode as a real (non-null) watermark and be compared
    # against a timestamp column, not recognized as the NULL phase.
    cursor = _encode_cursor(None, "1")
    wm, _key = _decode_cursor(cursor)
    assert wm != "None"
    assert wm == _NULL_PHASE


def test_decode_cursor_of_none_is_the_start_of_a_read():
    assert _decode_cursor(None) == (None, None)


def test_decode_cursor_tolerates_a_bare_scalar_for_backward_compatibility():
    assert _decode_cursor("2026-01-01T00:00:00Z") == ("2026-01-01T00:00:00Z", None)
