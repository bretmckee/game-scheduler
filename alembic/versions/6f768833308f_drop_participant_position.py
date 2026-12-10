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


"""drop_participant_position

Revision ID: 6f768833308f
Revises: a61c54f6377d
Create Date: 2026-12-10 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6f768833308f"
down_revision: str | None = "a61c54f6377d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Legacy SmallInteger max, the old default for rows without a host-assigned position.
_LEGACY_UNPOSITIONED = 32767


def upgrade() -> None:
    """Drop the legacy position column; sort_key alone orders participants."""
    op.drop_column("game_participants", "position")


def downgrade() -> None:
    """Restore position, numbered from sort_key order within each game.

    The original values (host drag positions, role indexes) are not recoverable;
    numbering by sort_key keeps each origin type's rows in their current order
    under the legacy (position_type, position) sort.
    """
    op.add_column(
        "game_participants",
        sa.Column(
            "position",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text(str(_LEGACY_UNPOSITIONED)),
        ),
    )
    op.execute(
        """
        UPDATE game_participants p
        SET position = ranked.n
        FROM (
            SELECT id, ROW_NUMBER() OVER (
                PARTITION BY game_session_id ORDER BY sort_key
            ) AS n
            FROM game_participants
        ) ranked
        WHERE p.id = ranked.id
        """
    )
