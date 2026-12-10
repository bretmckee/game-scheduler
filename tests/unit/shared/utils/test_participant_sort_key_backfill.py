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


"""Unit tests for the legacy-order participant sort_key backfill.

Behaviour against real Postgres is covered by
tests/integration/test_participant_sort_key_migration.py.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.models.participant import ParticipantType
from shared.models.signup_method import SignupMethod
from shared.utils.games import DEFAULT_MAX_PLAYERS
from shared.utils.participant_ordering import HOST_OFFSET_US, role_offset
from shared.utils.participant_sort_key_backfill import (
    BackfilledParticipant,
    LegacyParticipant,
    backfill_participant_sort_keys,
    compute_missing_sort_keys,
    compute_sort_keys,
    fill_missing_sort_keys,
)

BASE = datetime(2026, 1, 1)  # naive UTC, like GameParticipant.joined_at
BASE_US = 1_767_225_600_000_000
# The legacy position default for rows the host never positioned (SmallInteger max).
LEGACY_UNPOSITIONED = 32767


def _at(seconds: int) -> datetime:
    return BASE + timedelta(seconds=seconds)


def _us(seconds: int) -> int:
    return BASE_US + seconds * 1_000_000


def _self(pid: str, seconds: int, position: int = LEGACY_UNPOSITIONED) -> LegacyParticipant:
    return LegacyParticipant(pid, ParticipantType.SELF_ADDED, position, _at(seconds))


def _host(pid: str, seconds: int, position: int) -> LegacyParticipant:
    return LegacyParticipant(pid, ParticipantType.HOST_ADDED, position, _at(seconds))


def _role(pid: str, seconds: int, index: int) -> LegacyParticipant:
    return LegacyParticipant(pid, ParticipantType.ROLE_MATCHED, index, _at(seconds))


def _ids(result: list[BackfilledParticipant]) -> list[str]:
    return [r.id for r in result]


def _keys(result: list[BackfilledParticipant]) -> list[int]:
    return [r.sort_key for r in result]


def test_empty_game_returns_nothing():
    assert compute_sort_keys([], SignupMethod.SELF_SIGNUP, 4) == []


def test_joined_at_is_read_as_utc_epoch_microseconds():
    result = compute_sort_keys([_self("a", 0)], SignupMethod.SELF_SIGNUP, 4)

    assert result == [BackfilledParticipant("a", BASE_US, False)]


def test_dragged_self_signup_rows_keep_their_dragged_order():
    """A drag in a SELF_SIGNUP game set positions out of join order; that order wins."""
    rows = [_self("first-joined", 0, 3), _self("second-joined", 10, 1), _self("third", 20, 2)]

    result = compute_sort_keys(rows, SignupMethod.SELF_SIGNUP, 4)

    assert _ids(result) == ["second-joined", "third", "first-joined"]
    assert _keys(result) == [_us(10), _us(20), _us(20) + 1]


def test_host_added_rows_follow_position_and_sit_in_host_tier():
    rows = [_host("late-pos-1", 50, 1), _host("early-pos-2", 0, 2), _self("joiner", 5)]

    result = compute_sort_keys(rows, SignupMethod.SELF_SIGNUP, 4)

    assert _ids(result) == ["late-pos-1", "early-pos-2", "joiner"]
    first_host = _us(50) - HOST_OFFSET_US
    assert _keys(result) == [first_host, first_host + 1, _us(5)]


@pytest.mark.parametrize(
    ("signup_method", "expected_key"),
    [
        pytest.param(SignupMethod.ROLE_BASED, _us(0) - role_offset(1), id="role_based"),
        pytest.param(SignupMethod.SELF_SIGNUP, _us(0), id="self_signup"),
        pytest.param(SignupMethod.HOST_SELECTED, _us(0), id="host_selected"),
    ],
)
def test_role_offset_applies_only_to_role_based_games(signup_method, expected_key):
    result = compute_sort_keys([_role("r", 0, 1)], signup_method, 4)

    assert _keys(result) == [expected_key]


def test_role_matched_rows_order_by_role_index_before_join_time():
    rows = [_self("plain", 0), _role("low-role", 1, 2), _role("top-role", 9, 0)]

    result = compute_sort_keys(rows, SignupMethod.ROLE_BASED, 4)

    assert _ids(result) == ["top-role", "low-role", "plain"]
    assert _keys(result) == [_us(9) - role_offset(0), _us(1) - role_offset(2), _us(0)]


def test_role_index_outside_priority_range_gets_no_offset():
    result = compute_sort_keys([_role("odd", 0, 99)], SignupMethod.ROLE_BASED, 4)

    assert _keys(result) == [_us(0)]


def test_identical_join_times_tie_break_on_id_with_strictly_increasing_keys():
    rows = [_self("b", 0), _self("a", 0), _self("c", 0)]

    result = compute_sort_keys(rows, SignupMethod.SELF_SIGNUP, 4)

    assert _ids(result) == ["a", "b", "c"]
    assert _keys(result) == [_us(0), _us(0) + 1, _us(0) + 2]


def test_waitlist_mode_selects_first_max_players_host_added_rows():
    rows = [
        _self("self-early", 0),
        _host("h1", 1, 1),
        _host("h2", 2, 2),
        _host("h3", 3, 3),
    ]

    result = compute_sort_keys(rows, SignupMethod.HOST_SELECTED_WITH_WAITLIST, 2)

    assert {r.id: r.is_selected for r in result} == {
        "h1": True,
        "h2": True,
        "h3": False,
        "self-early": False,
    }


def test_waitlist_mode_with_no_max_players_uses_default():
    rows = [_host(f"h{i:02}", i, i + 1) for i in range(DEFAULT_MAX_PLAYERS + 1)]

    result = compute_sort_keys(rows, SignupMethod.HOST_SELECTED_WITH_WAITLIST, None)

    assert [r.is_selected for r in result] == [True] * DEFAULT_MAX_PLAYERS + [False]


@pytest.mark.parametrize(
    "signup_method",
    [SignupMethod.SELF_SIGNUP, SignupMethod.HOST_SELECTED, SignupMethod.ROLE_BASED],
)
def test_other_signup_methods_select_nobody(signup_method):
    rows = [_host("h1", 0, 1), _host("h2", 1, 2)]

    result = compute_sort_keys(rows, signup_method, 4)

    assert [r.is_selected for r in result] == [False, False]


def _row(game_id: str, signup_method: str, max_players: int | None, p: LegacyParticipant):
    return SimpleNamespace(
        game_session_id=game_id,
        signup_method=signup_method,
        max_players=max_players,
        id=p.id,
        position_type=p.position_type,
        position=p.position,
        joined_at=p.joined_at,
    )


def test_backfill_writes_keys_computed_separately_per_game():
    """Keys run per game: the second game's first row is not chained to the first game."""
    connection = MagicMock()
    connection.execute.return_value.all.return_value = [
        _row("g1", SignupMethod.HOST_SELECTED_WITH_WAITLIST, 1, _host("g1-h", 30, 1)),
        _row("g1", SignupMethod.HOST_SELECTED_WITH_WAITLIST, 1, _self("g1-s", 40)),
        _row("g2", SignupMethod.SELF_SIGNUP, 4, _self("g2-s", 0)),
    ]

    backfill_participant_sort_keys(connection)

    assert connection.execute.call_count == 2
    update_params = connection.execute.call_args_list[1].args[1]
    assert update_params == [
        {"id": "g1-h", "sort_key": _us(30) - HOST_OFFSET_US, "is_selected": True},
        {"id": "g1-s", "sort_key": _us(40), "is_selected": False},
        {"id": "g2-s", "sort_key": _us(0), "is_selected": False},
    ]


def test_backfill_with_no_participants_issues_no_update():
    connection = MagicMock()
    connection.execute.return_value.all.return_value = []

    backfill_participant_sort_keys(connection)

    assert connection.execute.call_count == 1


def test_missing_rows_keyed_from_join_time_minus_tier():
    result = compute_missing_sort_keys(
        [_self("s", 40), _host("h", 30, 1)], set(), SignupMethod.SELF_SIGNUP
    )

    assert _ids(result) == ["h", "s"]
    assert _keys(result) == [_us(30) - HOST_OFFSET_US, _us(40)]


def test_missing_row_bumped_past_keys_the_game_already_holds():
    taken = {_us(10), _us(10) + 1}

    result = compute_missing_sort_keys([_self("s", 10)], taken, SignupMethod.SELF_SIGNUP)

    assert _keys(result) == [_us(10) + 2]


def test_missing_rows_with_same_join_time_get_distinct_increasing_keys():
    result = compute_missing_sort_keys(
        [_self("b", 5), _self("a", 5)], {_us(5) + 1}, SignupMethod.SELF_SIGNUP
    )

    assert _ids(result) == ["a", "b"]
    assert _keys(result) == [_us(5), _us(5) + 2]


def test_missing_role_row_offset_only_in_role_based_games():
    role_based = compute_missing_sort_keys([_role("r", 0, 1)], set(), SignupMethod.ROLE_BASED)
    self_signup = compute_missing_sort_keys([_role("r", 0, 1)], set(), SignupMethod.SELF_SIGNUP)

    assert _keys(role_based) == [_us(0) - role_offset(1)]
    assert _keys(self_signup) == [_us(0)]


def test_missing_host_added_row_selected_only_in_waitlist_mode():
    waitlist = compute_missing_sort_keys(
        [_host("h", 0, 1), _self("s", 1)], set(), SignupMethod.HOST_SELECTED_WITH_WAITLIST
    )
    other = compute_missing_sort_keys([_host("h", 0, 1)], set(), SignupMethod.SELF_SIGNUP)

    assert [r.is_selected for r in waitlist] == [True, False]
    assert [r.is_selected for r in other] == [False]


def _keyed_row(game_id: str, signup_method: str, p: LegacyParticipant, sort_key: int | None):
    return SimpleNamespace(
        game_session_id=game_id,
        signup_method=signup_method,
        id=p.id,
        position_type=p.position_type,
        position=p.position,
        joined_at=p.joined_at,
        sort_key=sort_key,
    )


def test_fill_updates_only_null_rows_avoiding_existing_keys():
    connection = MagicMock()
    connection.execute.return_value.all.return_value = [
        _keyed_row("g1", SignupMethod.SELF_SIGNUP, _self("kept", 0), _us(20)),
        _keyed_row("g1", SignupMethod.SELF_SIGNUP, _self("null", 20), None),
        _keyed_row("g2", SignupMethod.SELF_SIGNUP, _self("other", 20), None),
    ]

    fill_missing_sort_keys(connection)

    assert connection.execute.call_count == 2
    assert connection.execute.call_args_list[1].args[1] == [
        {"id": "null", "sort_key": _us(20) + 1, "is_selected": False},
        {"id": "other", "sort_key": _us(20), "is_selected": False},
    ]


def test_fill_with_no_null_rows_issues_no_update():
    connection = MagicMock()
    connection.execute.return_value.all.return_value = []

    fill_missing_sort_keys(connection)

    assert connection.execute.call_count == 1
