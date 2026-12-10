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


"""Sort keys for participant rows that tests insert directly."""

from shared.models.participant import ParticipantType
from shared.utils.participant_ordering import HOST_OFFSET_US


def fixture_key_params(position_type: int) -> dict[str, int | bool]:
    """Return ``tier_offset`` and ``is_selected`` for a row of this origin.

    Matches what the app writes: host-added rows sit in the host tier and are
    selected (only waitlist-mode games read the flag); everyone else is keyed
    at the current time. Insert ``sort_key`` as the database clock in epoch
    microseconds minus ``:tier_offset``, as the app keys new rows.
    """
    host_added = position_type == ParticipantType.HOST_ADDED
    return {"tier_offset": HOST_OFFSET_US if host_added else 0, "is_selected": host_added}
