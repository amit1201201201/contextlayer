"""Document text extraction.

Moved out of `services/mibuddy/` when MiBuddy was removed, because it is not
MiBuddy's. `schema/file_attachment.py:resolve()` uses it to read files a person
attaches to an AGENT message -- the path `_route_request` describes as "the
agent's own ChatInput -> resolve_attachments path handles file extraction".
Deleting it with the rest would have broken agent attachments, quietly, on a
path nothing in the removal touched.
"""
