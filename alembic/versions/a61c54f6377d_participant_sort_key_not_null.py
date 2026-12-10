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


"""participant_sort_key_not_null

Revision ID: a61c54f6377d
Revises: e9c49444a069
Create Date: 2026-12-10 00:00:00.000000

"""

from collections.abc import Sequence

from alembic import op
from shared.utils.participant_sort_key_backfill import fill_missing_sort_keys

# revision identifiers, used by Alembic.
revision: str = "a61c54f6377d"
down_revision: str | None = "e9c49444a069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Make sort_key NOT NULL now that every writer and reader uses it.

    Rows an older release inserted without a key are keyed first; rows that
    already have one keep it, so host reorders since the first backfill survive.
    """
    fill_missing_sort_keys(op.get_bind())
    op.alter_column("game_participants", "sort_key", nullable=False)


def downgrade() -> None:
    """Allow NULL sort_key again; keys already written are kept."""
    op.alter_column("game_participants", "sort_key", nullable=True)
