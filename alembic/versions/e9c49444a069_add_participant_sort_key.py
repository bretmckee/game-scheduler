# Copyright 2026 Bret McKee
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.


"""add_participant_sort_key

Revision ID: e9c49444a069
Revises: 310018d6a131
Create Date: 2026-12-10 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from shared.utils.participant_sort_key_backfill import backfill_participant_sort_keys

# revision identifiers, used by Alembic.
revision: str = "e9c49444a069"
down_revision: str | None = "310018d6a131"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add sort_key and is_selected, backfilled from the legacy ordering.

    sort_key stays nullable until every writer sets it; position and
    position_type are left in place for readers not yet switched over.
    """
    op.add_column("game_participants", sa.Column("sort_key", sa.BigInteger(), nullable=True))
    op.add_column(
        "game_participants",
        sa.Column("is_selected", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    backfill_participant_sort_keys(op.get_bind())
    # DEFERRABLE so a single UPDATE can swap two keys, and so a transaction can
    # defer the check to commit; INITIALLY IMMEDIATE keeps the default strict.
    op.create_unique_constraint(
        "unique_game_sort_key",
        "game_participants",
        ["game_session_id", "sort_key"],
        deferrable=True,
        initially="IMMEDIATE",
    )


def downgrade() -> None:
    """Drop the sort_key columns; the legacy position columns were never changed."""
    op.drop_constraint("unique_game_sort_key", "game_participants", type_="unique")
    op.drop_column("game_participants", "is_selected")
    op.drop_column("game_participants", "sort_key")
