"""
Passage construction — normalisation, furniture removal, and size correction.

This module is deliberately free of any dependency on the document converter.
The converter's job is to turn a file into structured segments; this module's job
is to turn structured segments into the passages that get stored and embedded.
Keeping them apart means the algorithms below can be tested against text from any
source, and means swapping the converter does not touch the chunking rules.

**The rule the whole module serves.** A passage must never be retrievable in a
form that inverts its meaning. The worked case, measured against a real
corpus, is any list whose heading carries the negation:

    4.2 Exclusions
    The following are NOT covered:
      (a) <first excluded item> ...
      (b) <second excluded item>, unless <narrow exception>.

A fixed 512-token window cuts at token 1024, and the heading sits at 1010 while
item (b) sits at 1120. Retrieved alone, item (b) reads as a *statement of
inclusion* — the exact opposite of what the document says. The reader does not get a vague answer — they get a confident and
exactly wrong one. Every design decision here follows from refusing that:

* splits happen on the author's own boundaries, never at a token count;
* every passage carries its full heading path, and that path is prepended to the
  text that gets embedded, so the vector itself contains the word "Exclusions";
* a small passage may merge with a neighbour, but **never across a heading**.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

# Chunk sizing. Large enough to hold a clause with its context, small enough that
# a retrieved passage is mostly signal. The embedding model's hard limit is far
# higher (8191 for text-embedding-3-small) and is not the constraint that matters
# — retrieval quality is.
TARGET_TOKENS = 650
MAX_TOKENS = 900
MIN_TOKENS = 60

#: Characters per token for English prose. An approximation, and labelled as one.
#: The real tokenizer is applied by the converter when it splits to fit the
#: embedding model; this is for sizing decisions where being within ~15% is
#: sufficient and loading a tokenizer would not be.
CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


@dataclass
class Segment:
    """What a converter hands over: a piece of a document, with its structure."""

    text: str
    kind: str = "prose"
    page_from: int | None = None
    page_to: int | None = None
    heading_path: list[str] = field(default_factory=list)

    @property
    def section(self) -> str | None:
        """The nearest heading — what a citation names."""
        return self.heading_path[-1] if self.heading_path else None


@dataclass
class Passage:
    """A stored passage. Mirrors ``helix_passages`` one column at a time."""

    ordinal: int
    text: str
    kind: str
    page_from: int | None
    page_to: int | None
    section: str | None
    heading_path: list[str]
    token_count: int
    char_count: int
    content_hash: str
    extraction: str

    def embedding_text(self) -> str:
        """The text that actually gets embedded.

        The heading path is prepended, and this is the cheapest large win in the
        whole pipeline: it costs a few tokens and it puts "Exclusions" inside the
        vector for a chunk whose own words never say it. Without this, item (b)
        above embeds as a statement about dental treatment and retrieves for
        questions about coverage.
        """
        if not self.heading_path:
            return self.text
        return " › ".join(self.heading_path) + "\n" + self.text


# ---------------------------------------------------------------------------
#  Normalisation
# ---------------------------------------------------------------------------
_HYPHEN_BREAK = re.compile(r"(\w)[­\-]\s*\n\s*(\w)")
_SINGLE_NEWLINE = re.compile(r"(?<!\n)\n(?!\n)")
_MULTI_SPACE = re.compile(r"[ \t ]+")
_MULTI_BLANK = re.compile(r"\n{3,}")
# Control characters and zero-width marks. Written as escapes, not as the
# literal bytes: a NUL embedded in a source file makes the whole module
# unimportable, and the error names the importing line rather than this one.
_CONTROL = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u200b-\u200f\ufeff]"
)


def normalise(text: str) -> str:
    """Unwrap rendered line breaks and repair words split across them.

    PDF text extraction inserts a newline at every *rendered* line, not every
    sentence. Two consequences, both of which degrade retrieval silently:

    * a phrase that wraps cannot be matched — searching a policy document for
      ``"not covered"`` fails, because the extractor produced ``not\\ncovered``;
    * a word hyphenated across a line arrives as two fragments, so ``treat-``
      and ``ment`` are embedded as tokens that mean nothing.

    A blank line is a real paragraph break and is preserved. A single newline is
    an artefact of rendering and becomes a space.
    """
    text = unicodedata.normalize("NFKC", text)
    text = _CONTROL.sub("", text)
    # De-hyphenate BEFORE unwrapping, or the newline that marks the break is gone.
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    text = _SINGLE_NEWLINE.sub(" ", text)
    text = _MULTI_SPACE.sub(" ", text)
    text = _MULTI_BLANK.sub("\n\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
#  Furniture
# ---------------------------------------------------------------------------
_DIGITS = re.compile(r"\d+")

#: A furniture line is short. A long paragraph repeating across pages is a
#: quoted clause or a boilerplate term, and removing it would destroy meaning.
FURNITURE_MAX_CHARS = 140

#: How much of the document a line must appear on before it counts as furniture.
#: Below this, a line repeated on two pages of a fifty-page document is just a
#: repeated line.
FURNITURE_PAGE_RATIO = 0.6

#: How many lines from the top and bottom of a page may be furniture.
#:
#: Position is the guard that repetition alone cannot provide. Collapsing digits
#: makes ``Page 1 of 12`` and ``Page 2 of 12`` one key — which is necessary, and
#: which also makes ``Clause 1`` and ``Clause 2`` one key. Those are CONTENT, and
#: on a document whose every page opens with a numbered clause heading, counting
#: repetition alone would strip the headings out of the body.
#:
#: A running header or footer is at the edge of every page by definition. Body
#: text is not. Restricting candidates to the edges keeps the digit-collapsing
#: that page numbers need without letting it reach into the middle of a page.
FURNITURE_EDGE_LINES = 3


def _furniture_key(line: str) -> str:
    """Canonical form for repetition counting.

    Digits are collapsed, because ``Page 1 of 12`` and ``Page 2 of 12`` are the
    same piece of furniture wearing different numbers. Counting raw strings finds
    neither.
    """
    return _DIGITS.sub("#", line.strip().lower())


def detect_furniture(pages: list[str]) -> set[str]:
    """Lines that repeat across pages: headers, footers, page numbers.

    **This is the FALLBACK, not the primary mechanism.** Docling classifies
    running headers and footers with a layout model that sees the visual page,
    emits them as ``page_header`` / ``page_footer``, and its chunker excludes
    them — measured on a real policy corpus, zero chunks carry the footer. Where
    the converter has done that work, this function correctly finds nothing.

    It matters for text that arrives with no layout information at all: a plain
    ``.txt`` export, a legacy extraction path, a connector that yields a string.

    Two limits worth stating, because both were learned the hard way:

    * **Extraction order is not visual order.** ``pypdf`` emits this policy's
      footer among the FIRST lines of each page, because extraction follows
      drawing order. So "first or last few lines" is a weaker positional signal
      than it sounds, and it is why the primary mechanism is a layout model
      rather than this.
    * **Digit-collapsing over-matches.** It is required — ``Page 1 of 12`` and
      ``Page 2 of 12`` must count as one — and it also makes ``Clause 1`` and
      ``Clause 2`` one key. The edge restriction is what keeps that from
      reaching into the body.

    Returns canonical keys, not raw lines, so callers match through
    :func:`_furniture_key`.
    """
    if len(pages) < 2:
        return set()

    # Top and bottom are counted SEPARATELY.
    #
    # Pooling them lets a line that appears near the top of one page and near
    # the bottom of another accumulate a repetition count it has not earned —
    # which is how templated body text near a page edge gets mistaken for a
    # running header. Real furniture is in the same place on every page.
    top: Counter[str] = Counter()
    bottom: Counter[str] = Counter()

    for page in pages:
        lines = [ln for ln in page.splitlines() if ln.strip()]
        # A line repeated twice within one edge still counts once — a running
        # header is one piece of furniture, not two.
        top.update({
            _furniture_key(ln) for ln in lines[:FURNITURE_EDGE_LINES]
            if len(ln.strip()) <= FURNITURE_MAX_CHARS
        })
        bottom.update({
            _furniture_key(ln) for ln in lines[-FURNITURE_EDGE_LINES:]
            if len(ln.strip()) <= FURNITURE_MAX_CHARS
        })

    threshold = max(2, int(len(pages) * FURNITURE_PAGE_RATIO))
    return {
        key
        for counter in (top, bottom)
        for key, count in counter.items()
        if count >= threshold
    }


def strip_furniture(text: str, furniture: set[str]) -> str:
    if not furniture:
        return text
    kept = [ln for ln in text.splitlines() if _furniture_key(ln) not in furniture]
    return "\n".join(kept)


# ---------------------------------------------------------------------------
#  Size correction
# ---------------------------------------------------------------------------
_PARAGRAPH = re.compile(r"\n\s*\n")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")


def _split_oversized(seg: Segment) -> list[Segment]:
    """Break a segment that exceeds ``MAX_TOKENS``, at the largest boundary that
    fits.

    Paragraph first, then sentence. There is no third fallback that cuts
    mid-sentence: a passage that begins mid-clause is the failure this module
    exists to prevent, so an unsplittable run of text is left oversized and
    reported rather than mutilated.

    A table is never split. Half a table is not half the information — the header
    row carries the meaning of every cell beneath it, so a table split in two
    produces one chunk of unlabelled numbers.
    """
    if seg.kind == "table" or estimate_tokens(seg.text) <= MAX_TOKENS:
        return [seg]

    for splitter in (_PARAGRAPH, _SENTENCE):
        parts = [p.strip() for p in splitter.split(seg.text) if p.strip()]
        if len(parts) < 2:
            continue
        out: list[Segment] = []
        buf: list[str] = []
        for part in parts:
            candidate = (" ".join(buf + [part])).strip()
            if buf and estimate_tokens(candidate) > TARGET_TOKENS:
                out.append(_clone(seg, " ".join(buf)))
                buf = [part]
            else:
                buf.append(part)
        if buf:
            out.append(_clone(seg, " ".join(buf)))
        # Only accept the split if it actually helped.
        if all(estimate_tokens(s.text) <= MAX_TOKENS for s in out):
            return out
        return [piece for s in out for piece in ([s] if estimate_tokens(s.text) <= MAX_TOKENS
                                                 else _split_at_sentences(s))]
    return [seg]


def _split_at_sentences(seg: Segment) -> list[Segment]:
    parts = [p.strip() for p in _SENTENCE.split(seg.text) if p.strip()]
    if len(parts) < 2:
        return [seg]
    out, buf = [], []
    for part in parts:
        if buf and estimate_tokens(" ".join(buf + [part])) > TARGET_TOKENS:
            out.append(_clone(seg, " ".join(buf)))
            buf = [part]
        else:
            buf.append(part)
    if buf:
        out.append(_clone(seg, " ".join(buf)))
    return out


def _clone(seg: Segment, text: str) -> Segment:
    return Segment(text=text, kind=seg.kind, page_from=seg.page_from,
                   page_to=seg.page_to, heading_path=list(seg.heading_path))


def _merge_undersized(segments: list[Segment]) -> list[Segment]:
    """Fold a too-small segment into its neighbour — **never across a heading**.

    A forty-token section that stands alone under its own heading stays alone.
    Gluing it to the previous section would file it under the wrong heading, and
    the heading is the thing that makes a passage legible. That is the same
    failure as the fixed-window cut, arrived at from the other direction.
    """
    out: list[Segment] = []
    for seg in segments:
        if (
            out
            and seg.kind == out[-1].kind
            and seg.kind not in ("table", "heading")
            and out[-1].heading_path == seg.heading_path
            and estimate_tokens(out[-1].text) < MIN_TOKENS
            and estimate_tokens(out[-1].text + " " + seg.text) <= MAX_TOKENS
        ):
            prev = out.pop()
            merged = _clone(prev, (prev.text + "\n\n" + seg.text).strip())
            merged.page_to = seg.page_to or prev.page_to
            out.append(merged)
        else:
            out.append(seg)
    return out


# ---------------------------------------------------------------------------
#  Assembly
# ---------------------------------------------------------------------------
def build_passages(
    segments: list[Segment],
    *,
    extraction: str,
    furniture: set[str] | None = None,
) -> list[Passage]:
    """Segments in, stored passages out.

    Order of operations matters and is not arbitrary:

    1. **strip furniture** — before anything measures length, or a page footer
       inflates every size decision;
    2. **normalise** — before hashing, so a re-conversion that only changes line
       wrapping produces the same hash and costs zero re-embedding;
    3. **split** oversized, then **merge** undersized — in that order, because
       splitting can produce a small tail that then merges cleanly, whereas
       merging first produces blocks too large to split well.
    """
    furniture = furniture or set()

    cleaned: list[Segment] = []
    for seg in segments:
        text = normalise(strip_furniture(seg.text, furniture))
        if not text:
            continue
        cleaned.append(_clone(seg, text))

    sized = [piece for seg in cleaned for piece in _split_oversized(seg)]
    sized = _merge_undersized(sized)

    passages: list[Passage] = []
    for i, seg in enumerate(sized):
        digest = hashlib.sha256(seg.text.encode("utf-8")).hexdigest()
        passages.append(Passage(
            ordinal=i,
            text=seg.text,
            kind=seg.kind,
            page_from=seg.page_from,
            page_to=seg.page_to or seg.page_from,
            section=seg.section,
            heading_path=list(seg.heading_path),
            token_count=estimate_tokens(seg.text),
            char_count=len(seg.text),
            content_hash=digest,
            extraction=extraction,
        ))
    return passages


def oversized(passages: list[Passage]) -> list[Passage]:
    """Passages that could not be split without cutting mid-sentence.

    Reported rather than hidden: an oversized passage is a real thing that
    happens — a single unbroken table, a wall of text with no punctuation — and
    the honest response is to say so, not to cut it and pretend.
    """
    return [p for p in passages if p.token_count > MAX_TOKENS]
