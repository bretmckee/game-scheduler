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


"""Integration tests for the participant sort_key migration and its backfill.

The migration (alembic/versions/e9c49444a069_add_participant_sort_key.py) runs
the backfill once, against whatever data exists at upgrade time; by the time
these tests run it has already executed against an empty table. These tests
seed legacy-format rows (sort_key NULL) and run the same backfill function the
migration calls (imported, not copy-pasted) against real Postgres.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from shared.models.participant import UNPOSITIONED_SENTINEL, ParticipantType
from shared.models.signup_method import SignupMethod
from shared.utils.participant_ordering import HOST_OFFSET_US, role_offset
from shared.utils.participant_sort_key_backfill import backfill_participant_sort_keys

pytestmark = pytest.mark.integration

BASE = datetime(2026, 1, 1)  # naive UTC, like GameParticipant.joined_at
BASE_US = 1_767_225_600_000_000


def _us(seconds: int) -> int:
    return BASE_US + seconds * 1_000_000


@pytest.fixture
def make_game(admin_db_sync, create_guild, create_channel, create_user, create_game):
    guild = create_guild()
    channel = create_channel(guild_id=guild["id"])
    host = create_user()

    def _make(signup_method: SignupMethod, max_players: int = 4) -> str:
        game = create_game(
            guild_id=guild["id"],
            channel_id=channel["id"],
            host_id=host["id"],
            max_players=max_players,
        )
        admin_db_sync.execute(
            text("UPDATE game_sessions SET signup_method = :method WHERE id = :id"),
            {"method": signup_method.value, "id": game["id"]},
        )
        admin_db_sync.commit()
        return game["id"]

    return _make


def _insert_legacy(
    admin_db_sync, game_id: str, name: str, position_type: int, position: int, seconds: int
) -> None:
    admin_db_sync.execute(
        text(
            "INSERT INTO game_participants "
            "(id, game_session_id, display_name, joined_at, position_type, position) "
            "VALUES (:id, :game_id, :name, :joined_at, :position_type, :position)"
        ),
        {
            "id": str(uuid.uuid4()),
            "game_id": game_id,
            "name": name,
            "joined_at": BASE + timedelta(seconds=seconds),
            "position_type": position_type,
            "position": position,
        },
    )
    admin_db_sync.commit()


def _run_backfill(admin_db_sync) -> None:
    backfill_participant_sort_keys(admin_db_sync.connection())
    admin_db_sync.commit()


def _by_sort_key(admin_db_sync, game_id: str) -> list[tuple[str, int, bool]]:
    rows = admin_db_sync.execute(
        text(
            "SELECT display_name, sort_key, is_selected FROM game_participants "
            "WHERE game_session_id = :game_id ORDER BY sort_key"
        ),
        {"game_id": game_id},
    ).fetchall()
    return [(r.display_name, r.sort_key, r.is_selected) for r in rows]


def _legacy_order(admin_db_sync, game_id: str) -> list[str]:
    rows = admin_db_sync.execute(
        text(
            "SELECT display_name FROM game_participants WHERE game_session_id = :game_id "
            "ORDER BY position_type, position, joined_at, id"
        ),
        {"game_id": game_id},
    ).fetchall()
    return [r.display_name for r in rows]


def test_dragged_self_signup_game_keeps_legacy_order(admin_db_sync, make_game):
    game_id = make_game(SignupMethod.SELF_SIGNUP)
    self_added = ParticipantType.SELF_ADDED
    _insert_legacy(admin_db_sync, game_id, "first-joined", self_added, 3, 0)
    _insert_legacy(admin_db_sync, game_id, "second-joined", self_added, 1, 10)
    _insert_legacy(admin_db_sync, game_id, "third-joined", self_added, 2, 20)
    _insert_legacy(admin_db_sync, game_id, "unpositioned", self_added, UNPOSITIONED_SENTINEL, 5)

    _run_backfill(admin_db_sync)

    result = _by_sort_key(admin_db_sync, game_id)
    assert [name for name, _, _ in result] == _legacy_order(admin_db_sync, game_id)
    assert [name for name, _, _ in result] == [
        "second-joined",
        "third-joined",
        "first-joined",
        "unpositioned",
    ]
    assert [key for _, key, _ in result] == [_us(10), _us(20), _us(20) + 1, _us(20) + 2]


def test_position_ordered_host_rows_land_in_host_tier_above_joiners(admin_db_sync, make_game):
    game_id = make_game(SignupMethod.HOST_SELECTED)
    _insert_legacy(admin_db_sync, game_id, "host-pos-1", ParticipantType.HOST_ADDED, 1, 50)
    _insert_legacy(admin_db_sync, game_id, "host-pos-2", ParticipantType.HOST_ADDED, 2, 0)
    _insert_legacy(
        admin_db_sync, game_id, "joiner", ParticipantType.SELF_ADDED, UNPOSITIONED_SENTINEL, 1
    )

    _run_backfill(admin_db_sync)

    result = _by_sort_key(admin_db_sync, game_id)
    assert [name for name, _, _ in result] == ["host-pos-1", "host-pos-2", "joiner"]
    host_key = _us(50) - HOST_OFFSET_US
    assert [key for _, key, _ in result] == [host_key, host_key + 1, _us(1)]


@pytest.mark.parametrize(
    ("signup_method", "expected_role_key"),
    [
        pytest.param(SignupMethod.ROLE_BASED, _us(0) - role_offset(1), id="role_based"),
        pytest.param(SignupMethod.SELF_SIGNUP, _us(0), id="self_signup"),
    ],
)
def test_role_offsets_apply_only_to_role_based_games(
    admin_db_sync, make_game, signup_method, expected_role_key
):
    game_id = make_game(signup_method)
    _insert_legacy(admin_db_sync, game_id, "role", ParticipantType.ROLE_MATCHED, 1, 0)

    _run_backfill(admin_db_sync)

    assert _by_sort_key(admin_db_sync, game_id) == [("role", expected_role_key, False)]


def test_waitlist_game_selects_first_max_players_host_rows_only(admin_db_sync, make_game):
    waitlist_game = make_game(SignupMethod.HOST_SELECTED_WITH_WAITLIST, max_players=2)
    plain_game = make_game(SignupMethod.HOST_SELECTED, max_players=2)
    for game_id in (waitlist_game, plain_game):
        _insert_legacy(
            admin_db_sync, game_id, "self", ParticipantType.SELF_ADDED, UNPOSITIONED_SENTINEL, 0
        )
        for position in (1, 2, 3):
            _insert_legacy(
                admin_db_sync, game_id, f"h{position}", ParticipantType.HOST_ADDED, position, 10
            )

    _run_backfill(admin_db_sync)

    assert [(n, s) for n, _, s in _by_sort_key(admin_db_sync, waitlist_game)] == [
        ("h1", True),
        ("h2", True),
        ("h3", False),
        ("self", False),
    ]
    assert [s for _, _, s in _by_sort_key(admin_db_sync, plain_game)] == [False] * 4


def test_unique_game_sort_key_is_deferrable_initially_immediate(admin_db_sync):
    row = admin_db_sync.execute(
        text(
            "SELECT condeferrable, condeferred FROM pg_constraint "
            "WHERE conname = 'unique_game_sort_key'"
        )
    ).one()

    assert (row.condeferrable, row.condeferred) == (True, False)


def _keyed_pair(admin_db_sync, make_game) -> str:
    game_id = make_game(SignupMethod.SELF_SIGNUP)
    for name, seconds in (("a", 0), ("b", 1)):
        _insert_legacy(
            admin_db_sync, game_id, name, ParticipantType.SELF_ADDED, UNPOSITIONED_SENTINEL, seconds
        )
    _run_backfill(admin_db_sync)
    return game_id


def test_two_keys_can_be_swapped_inside_one_transaction(admin_db_sync, make_game):
    game_id = _keyed_pair(admin_db_sync, make_game)
    params = {"game_id": game_id, "a": _us(0), "b": _us(1)}

    admin_db_sync.execute(text("SET CONSTRAINTS unique_game_sort_key DEFERRED"))
    admin_db_sync.execute(
        text(
            "UPDATE game_participants SET sort_key = :b "
            "WHERE game_session_id = :game_id AND display_name = 'a'"
        ),
        params,
    )
    admin_db_sync.execute(
        text(
            "UPDATE game_participants SET sort_key = :a "
            "WHERE game_session_id = :game_id AND display_name = 'b'"
        ),
        params,
    )
    admin_db_sync.commit()

    assert [n for n, _, _ in _by_sort_key(admin_db_sync, game_id)] == ["b", "a"]


def test_duplicate_key_fails_at_commit_when_deferred(admin_db_sync, make_game):
    game_id = _keyed_pair(admin_db_sync, make_game)

    admin_db_sync.execute(text("SET CONSTRAINTS unique_game_sort_key DEFERRED"))
    admin_db_sync.execute(
        text(
            "UPDATE game_participants SET sort_key = :a "
            "WHERE game_session_id = :game_id AND display_name = 'b'"
        ),
        {"game_id": game_id, "a": _us(0)},
    )
    with pytest.raises(IntegrityError, match="unique_game_sort_key"):
        admin_db_sync.commit()
    admin_db_sync.rollback()

    assert [k for _, k, _ in _by_sort_key(admin_db_sync, game_id)] == [_us(0), _us(1)]
