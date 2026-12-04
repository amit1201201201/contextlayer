"""The file picker must offer every format the converter implements.

`connect/files` derives its extension set from `documents.SUPPORTED` rather than
restating it, and says why:

    "Two lists describing one capability is the same defect shape as the two OKF
     renderers and the two derivation vocabularies."

That was right, and the second list had moved up a layer: the Context Studio
dropzone hardcoded `.pdf,.docx,.xlsx,.xls,.txt,.md,.csv` — seven of the
twenty-two the converter reads. A PowerPoint deck, an HTML export, a scanned
image and an `.eml` could each be parsed and none of them could be SELECTED.
Nothing failed; the capability simply had no door.

`GET /connections/uploads/accepted` serves the one list, and this asserts the
endpoint and the converter cannot drift apart.
"""
from __future__ import annotations

from app.api.upload_routes import accepted_uploads
from app.connect import files as file_connector
from app.connect.documents import SUPPORTED as CONVERTIBLE


def test_the_endpoint_offers_exactly_what_the_connector_accepts():
    served = set(accepted_uploads()["extensions"])
    assert served == set(file_connector.SUPPORTED), (
        f"served but not accepted: {sorted(served - set(file_connector.SUPPORTED))}; "
        f"accepted but not served: {sorted(set(file_connector.SUPPORTED) - served)}"
    )


def test_the_formats_a_business_actually_sends_are_all_offered():
    """Named individually because each one was unreachable through the picker."""
    served = set(accepted_uploads()["extensions"])
    for ext in (".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".txt", ".md",
                ".csv", ".html", ".eml", ".png"):
        assert ext in served, f"{ext} is readable and was not offered"


def test_presentations_reach_the_converter():
    """`.pptx` is the one the dropzone caption never mentioned."""
    assert ".pptx" in CONVERTIBLE
    assert ".pptx" in file_connector.SUPPORTED
    assert ".pptx" in set(accepted_uploads()["extensions"])


def test_the_legacy_binary_formats_are_not_claimed():
    """Docling reads OOXML, not the pre-2007 binaries. Offering `.ppt` would
    accept a file that fails at conversion, which is the refusal arriving one
    step too late."""
    served = set(accepted_uploads()["extensions"])
    for ext in (".ppt", ".doc"):
        assert ext not in served, f"{ext} is offered and cannot be converted"


def test_the_cap_the_picker_shows_is_the_cap_the_upload_enforces():
    from app.api.upload_routes import MAX_BYTES_PER_FILE, MAX_BYTES_TOTAL

    served = accepted_uploads()
    assert served["max_bytes"] == MAX_BYTES_PER_FILE
    assert served["max_bytes_total"] == MAX_BYTES_TOTAL
