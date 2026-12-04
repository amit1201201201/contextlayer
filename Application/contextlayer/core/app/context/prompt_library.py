"""Agent prompts, as files on disk rather than string literals in code.

**Why they moved out of the module.** These are the specification of what each
reader looks for, and the people best placed to improve them — a policy lead who
knows that "notwithstanding" always introduces a carve-out here — should not
have to open a Python file, escape a brace, and get a diff reviewed to say so. A
`.txt` file per agent is editable, diffable and reviewable on its own terms, and
a change to one cannot break the parse of another.

**Why they are validated at import.** A prompt file that is missing, empty, or
carries a placeholder nothing fills produces an agent that runs, returns
nothing, and reports zero findings — which reads exactly like a document with no
policies in it. That failure is silent at every layer below, so it is caught
here, once, at the loudest possible moment.

The composition is fixed and deliberate:

    <agent brief>          what THIS reader is looking for, and what is not its
                           job — the boundaries are most of the value, because
                           nine agents with no boundaries return one finding
                           nine times
    <output contract>      the JSON shape, the condition vocabulary, the quote
                           rule. Shared, so nine prompts cannot drift into nine
                           slightly different schemas
    <the text>             the passages being read

`_contract.txt` is shared for the same reason the JSON parser is: the contract
is what makes a finding checkable, and a contract restated nine times is nine
chances for one of them to be wrong.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

DIR = Path(__file__).parent / "prompts"

#: The shared half of every reader's prompt.
CONTRACT = "_contract.txt"

#: Prompts that are not per-agent briefs and so are not composed with the
#: contract — they carry their own output shape.
STANDALONE = ("synthesis", "sync")


class PromptMissing(RuntimeError):
    """A prompt file is absent or unusable.

    Raised at import, never at request time. An agent whose prompt failed to
    load would report zero findings, and zero findings from a policy document is
    a conclusion somebody will act on.
    """


@lru_cache(maxsize=None)
def read(name: str) -> str:
    """One prompt file, by stem. Cached — these do not change under a process."""
    path = DIR / f"{name}.txt"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptMissing(f"{path} could not be read: {exc}") from exc
    if len(text.strip()) < 200:
        # A stub is worse than an absence: it produces a reader that runs
        # cheerfully and finds nothing.
        raise PromptMissing(f"{path} is too short to be a real prompt.")
    return text


def compose(agent_key: str, *, text: str) -> str:
    """A reader's full prompt: its brief, the shared contract, the passages.

    `text` is inserted last and never formatted, so a document containing braces
    — an approval matrix with `{amount}` in it, a policy quoting a template —
    cannot be read as a format placeholder and blow up the call. That is not
    hypothetical: `str.format` on untrusted text is how a document takes an
    agent down.
    """
    return (
        f"{read(agent_key)}\n\n"
        f"{read(CONTRACT[:-4]).replace('{{', '{').replace('}}', '}')}\n\n"
        "TEXT TO READ\n"
        "============\n"
        f"{text}\n"
    )


def fill(name: str, **values: object) -> str:
    """A standalone prompt with its placeholders filled.

    Used by the synthesis and sync agents, whose prompts carry their own output
    contract and take structured input rather than raw passages.
    """
    template = read(name)
    try:
        return template.format(**values)
    except KeyError as exc:
        raise PromptMissing(
            f"{name}.txt names placeholder {exc} that the caller did not supply."
        ) from exc


def verify(agent_keys: tuple[str, ...]) -> None:
    """Every prompt loads, at import. See the module docstring."""
    missing: list[str] = []
    for name in (*agent_keys, *STANDALONE, CONTRACT[:-4]):
        try:
            read(name)
        except PromptMissing as exc:
            missing.append(str(exc))
    if missing:
        raise PromptMissing(
            "Context agent prompts are not usable:\n  " + "\n  ".join(missing)
        )
    log.debug("context: %s prompt files loaded from %s",
              len(agent_keys) + len(STANDALONE) + 1, DIR)
