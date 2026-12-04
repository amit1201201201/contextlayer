"""give a person a first and last name, not one free-text display_name

Revision ID: 0024_person_first_last_name
Revises: 0023_helix_actions
Create Date: 2026-08-17

RENUMBERED FROM 0023, AND WHY IT MATTERS. This was written as `0023_person_
first_last_name` on `0022_seed_agentcore_actions`, at the same time as
`0023_helix_actions` on the same parent. Two revisions with one parent is a
FORK: `alembic upgrade head` cannot choose and refuses with "Multiple head
revisions are present". Git merges both files perfectly well, so the break does
not appear until somebody migrates -- a fresh install, CI, a deploy.

This side moved because the other was already merged and already run elsewhere;
moving a revision people have applied would strand their version rows. The
`upgrade` below was also made re-runnable, because a database stamped at the old
`0023_person_first_last_name` has to be walked back to 0022 and brought forward
through both migrations -- the columns are already there on such a database, and
a bare `ADD COLUMN` would abort the whole chain before the helix actions land.

WHY THE COLUMNS, RATHER THAN SPLITTING THE STRING AT SIGN-UP. `display_name` is
one field that everything already reads -- the console list, the account menu,
the CSV export -- and sign-up asked for it as a single "Full name". Storing
"Ada Lovelace" and splitting it later is guesswork: it is wrong for
"van der Berg", wrong for a person with two given names, and wrong for every
name that does not put the family name last. Asking for the two parts and
keeping them apart is the only version that stays true.

`display_name` STAYS, AND STAYS THE THING TO READ. It is not replaced, because
a dozen screens and one CSV export select it, and a rename would be a wide
change to fix a narrow problem. It becomes DERIVED: sign-up writes
"first last" into it as well as writing the parts. Anything that only wants
something to print keeps working untouched.

NULLABLE, BECAUSE THE ROWS THAT ALREADY EXIST HAVE NO ANSWER. Thirty-eight
people are already here, some seeded by tests, and there is no honest way to
decide where their names divide. A NOT NULL column would need a backfill that
invents that answer for every one of them. Absent stays absent, `display_name`
still prints, and the new fields fill in as people sign up.

The backfill this migration DOES do is the safe half: where `display_name` has
exactly two whitespace-separated words and both name fields are empty, take
them as first and last. Two words is the case with no ambiguity. Anything else
-- one word, three words, a comma -- is left alone rather than guessed at.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0024_person_first_last_name"
down_revision: Union[str, None] = "0023_helix_actions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # `IF NOT EXISTS` RATHER THAN `op.add_column`, so this is re-runnable. See
    # the renumbering note in the docstring: a database that already ran the old
    # 0023 has these columns, and has to come through here again to pick up
    # `0023_helix_actions`. Aborting on the column it already has would leave
    # that database short of the seed and blame the wrong migration for it.
    op.execute("ALTER TABLE platform_persons "
               "ADD COLUMN IF NOT EXISTS first_name text")
    op.execute("ALTER TABLE platform_persons "
               "ADD COLUMN IF NOT EXISTS last_name text")

    # ONLY THE UNAMBIGUOUS CASE. `split_part` on a two-word name is exact;
    # anything else is left for the person to correct themselves.
    op.execute("""
        UPDATE platform_persons
           SET first_name = split_part(btrim(display_name), ' ', 1),
               last_name  = split_part(btrim(display_name), ' ', 2)
         WHERE first_name IS NULL
           AND last_name IS NULL
           AND display_name IS NOT NULL
           AND array_length(regexp_split_to_array(btrim(display_name), '\\s+'), 1) = 2
    """)


def downgrade() -> None:
    # `display_name` was never emptied, so dropping these loses only the split.
    op.drop_column("platform_persons", "last_name")
    op.drop_column("platform_persons", "first_name")
