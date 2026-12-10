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


"""Tests for game schema description length constraints."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from shared.schemas.game import (
    ExistingParticipantItem,
    GameCreateRequest,
    GameResponse,
    GameUpdateRequest,
    MentionParticipantItem,
    ParticipantSelection,
)
from shared.schemas.participant import ParticipantResponse
from shared.utils.limits import MAX_DESCRIPTION_LENGTH, MAX_REWARD_ENTRIES, MAX_REWARD_LENGTH

VALID_TEMPLATE_ID = "00000000-0000-0000-0000-000000000001"
VALID_SCHEDULED_AT = datetime.now(UTC).replace(microsecond=0) + timedelta(days=30)
VALID_HOST = ParticipantResponse(
    id="00000000-0000-0000-0000-000000000002",
    game_session_id="00000000-0000-0000-0000-000000000001",
    joined_at="2026-05-30T00:00:00+00:00",
    position_type=8000,
    position=0,
)


class TestGameCreateRequestDescriptionLimit:
    """Tests for GameCreateRequest description max_length=MAX_DESCRIPTION_LENGTH."""

    def test_description_at_limit_accepted(self):
        """Test that a 2,000-character description is accepted."""
        req = GameCreateRequest(
            template_id=VALID_TEMPLATE_ID,
            title="Test Game",
            scheduled_at=VALID_SCHEDULED_AT,
            description="A" * MAX_DESCRIPTION_LENGTH,
        )
        assert len(req.description) == MAX_DESCRIPTION_LENGTH

    def test_description_over_limit_rejected(self):
        """Test that a 2,001-character description is rejected."""
        with pytest.raises(ValidationError):
            GameCreateRequest(
                template_id=VALID_TEMPLATE_ID,
                title="Test Game",
                scheduled_at=VALID_SCHEDULED_AT,
                description="A" * (MAX_DESCRIPTION_LENGTH + 1),
            )

    def test_none_description_accepted(self):
        """Test that None description is accepted."""
        req = GameCreateRequest(
            template_id=VALID_TEMPLATE_ID,
            title="Test Game",
            scheduled_at=VALID_SCHEDULED_AT,
        )
        assert req.description is None


class TestGameUpdateRequestDescriptionLimit:
    """Tests for GameUpdateRequest description max_length=MAX_DESCRIPTION_LENGTH."""

    def test_description_at_limit_accepted(self):
        """Test that a 2,000-character description is accepted."""
        req = GameUpdateRequest(description="A" * MAX_DESCRIPTION_LENGTH)
        assert len(req.description) == MAX_DESCRIPTION_LENGTH

    def test_description_over_limit_rejected(self):
        """Test that a 2,001-character description is rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(description="A" * (MAX_DESCRIPTION_LENGTH + 1))

    def test_none_description_accepted(self):
        """Test that None description is accepted."""
        req = GameUpdateRequest(description=None)
        assert req.description is None


class TestGameUpdateRequestRewards:
    """Tests for GameUpdateRequest rewards list validation."""

    def test_entries_are_stripped_and_blanks_dropped(self):
        """Surrounding whitespace is trimmed and blank entries removed; inner newlines kept."""
        req = GameUpdateRequest(rewards=["  gold  ", "", "   ", "multi\nline\n"])
        assert req.rewards == ["gold", "multi\nline"]

    def test_all_blank_entries_become_empty_list(self):
        """A list of only blank entries normalizes to an empty list (clears rewards)."""
        req = GameUpdateRequest(rewards=["", "  "])
        assert req.rewards == []

    def test_none_rewards_accepted(self):
        """Omitting rewards leaves the field None (no change)."""
        req = GameUpdateRequest()
        assert req.rewards is None

    def test_max_entries_accepted(self):
        """Exactly MAX_REWARD_ENTRIES entries are accepted."""
        req = GameUpdateRequest(rewards=[f"r{i}" for i in range(MAX_REWARD_ENTRIES)])
        assert req.rewards is not None
        assert len(req.rewards) == MAX_REWARD_ENTRIES

    def test_too_many_entries_rejected(self):
        """More than MAX_REWARD_ENTRIES entries are rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(rewards=[f"r{i}" for i in range(MAX_REWARD_ENTRIES + 1)])

    def test_entry_at_max_length_accepted(self):
        """An entry of exactly MAX_REWARD_LENGTH characters is accepted."""
        req = GameUpdateRequest(rewards=["A" * MAX_REWARD_LENGTH])
        assert req.rewards == ["A" * MAX_REWARD_LENGTH]

    def test_entry_over_max_length_rejected(self):
        """An entry longer than MAX_REWARD_LENGTH characters is rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(rewards=["A" * (MAX_REWARD_LENGTH + 1)])


class TestGameResponseRewards:
    """Tests for GameResponse rewards list type."""

    def test_rewards_list_accepted(self):
        """GameResponse carries rewards as a list of entries."""
        response = GameResponse(
            id="00000000-0000-0000-0000-000000000001",
            title="Test Game",
            scheduled_at="2026-06-01T18:00:00+00:00",
            guild_id="00000000-0000-0000-0000-000000000003",
            channel_id="00000000-0000-0000-0000-000000000004",
            host=VALID_HOST,
            status="COMPLETED",
            signup_method="SELF_SIGNUP",
            participant_count=0,
            created_at="2026-05-30T00:00:00+00:00",
            updated_at="2026-05-30T00:00:00+00:00",
            display_status="COMPLETED",
            rewards=["gold", "silver"],
        )
        assert response.rewards == ["gold", "silver"]


class TestGameUpdateRequestMaxPlayersLimit:
    """Tests for GameUpdateRequest max_players ge=1/le=100 bound.

    GameCreateRequest already enforced this range; GameUpdateRequest didn't,
    so a game's max_players could be pushed arbitrarily high via an update
    even though creation capped it at 100.
    """

    def test_max_players_at_lower_bound_accepted(self):
        """Test that max_players=1 is accepted."""
        req = GameUpdateRequest(max_players=1)
        assert req.max_players == 1

    def test_max_players_at_upper_bound_accepted(self):
        """Test that max_players=100 is accepted."""
        req = GameUpdateRequest(max_players=100)
        assert req.max_players == 100

    def test_max_players_below_lower_bound_rejected(self):
        """Test that max_players=0 is rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(max_players=0)

    def test_max_players_above_upper_bound_rejected(self):
        """Test that max_players=101 is rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(max_players=101)

    def test_none_max_players_accepted(self):
        """Test that None max_players (no change) is accepted."""
        req = GameUpdateRequest(max_players=None)
        assert req.max_players is None


class TestGameCreateRequestScheduledAt:
    """GameCreateRequest.scheduled_at must be strictly in the future."""

    def test_past_aware_scheduled_at_rejected(self):
        """A timezone-aware past scheduled_at raises ValidationError."""
        past = datetime.now(UTC) - timedelta(hours=1)
        with pytest.raises(ValidationError) as exc_info:
            GameCreateRequest(template_id=VALID_TEMPLATE_ID, title="Test Game", scheduled_at=past)
        errors = exc_info.value.errors()
        assert [e["loc"] for e in errors] == [("scheduled_at",)]
        assert "must be in the future" in errors[0]["msg"]

    def test_past_naive_scheduled_at_rejected(self):
        """A naive (implicit UTC) past scheduled_at raises ValidationError."""
        past = (datetime.now(UTC) - timedelta(hours=1)).replace(tzinfo=None)
        with pytest.raises(ValidationError) as exc_info:
            GameCreateRequest(template_id=VALID_TEMPLATE_ID, title="Test Game", scheduled_at=past)
        errors = exc_info.value.errors()
        assert [e["loc"] for e in errors] == [("scheduled_at",)]
        assert "must be in the future" in errors[0]["msg"]

    def test_past_scheduled_at_in_non_utc_zone_rejected(self):
        """A past instant expressed in a non-UTC zone is normalized before comparing."""
        plus_ten = timezone(timedelta(hours=10))
        past = (datetime.now(UTC) - timedelta(hours=1)).astimezone(plus_ten)
        with pytest.raises(ValidationError):
            GameCreateRequest(template_id=VALID_TEMPLATE_ID, title="Test Game", scheduled_at=past)

    def test_future_aware_scheduled_at_accepted(self):
        """A timezone-aware future scheduled_at is accepted unchanged."""
        future = datetime.now(UTC) + timedelta(hours=1)
        req = GameCreateRequest(
            template_id=VALID_TEMPLATE_ID, title="Test Game", scheduled_at=future
        )
        assert req.scheduled_at == future
        assert req.scheduled_at.tzinfo is not None

    def test_future_naive_scheduled_at_accepted(self):
        """A naive (implicit UTC) future scheduled_at is accepted unchanged."""
        future = (datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None)
        req = GameCreateRequest(
            template_id=VALID_TEMPLATE_ID, title="Test Game", scheduled_at=future
        )
        assert req.scheduled_at == future
        assert req.scheduled_at.tzinfo is None


class TestGameCreateRequestPostAt:
    """Tests for GameCreateRequest.post_at field."""

    def test_post_at_none_accepted(self):
        """post_at defaults to None."""
        req = GameCreateRequest(
            template_id=VALID_TEMPLATE_ID,
            title="Test Game",
            scheduled_at=VALID_SCHEDULED_AT,
        )
        assert req.post_at is None

    def test_post_at_datetime_accepted(self):
        """post_at accepts a datetime value."""
        post_at = VALID_SCHEDULED_AT - timedelta(days=1)
        req = GameCreateRequest(
            template_id=VALID_TEMPLATE_ID,
            title="Test Game",
            scheduled_at=VALID_SCHEDULED_AT,
            post_at=post_at,
        )
        assert req.post_at == post_at


class TestGameUpdateRequestPostAt:
    """Tests for GameUpdateRequest post_at and clear_post_at fields."""

    def test_post_at_defaults_to_none(self):
        """post_at defaults to None (meaning do not change)."""
        req = GameUpdateRequest()
        assert req.post_at is None

    def test_clear_post_at_defaults_to_false(self):
        """clear_post_at sentinel defaults to False."""
        req = GameUpdateRequest()
        assert req.clear_post_at is False

    def test_clear_post_at_true_accepted(self):
        """clear_post_at=True is accepted."""
        req = GameUpdateRequest(clear_post_at=True)
        assert req.clear_post_at is True


class TestGameResponsePostAt:
    """Tests for GameResponse.post_at field."""

    def test_post_at_none_serializes(self):
        """post_at=None is valid and serializes correctly."""
        response = GameResponse(
            id="00000000-0000-0000-0000-000000000001",
            title="Test Game",
            scheduled_at="2026-06-01T18:00:00+00:00",
            guild_id="g1",
            channel_id="c1",
            host=VALID_HOST,
            status="SCHEDULED",
            signup_method="SELF_SIGNUP",
            participant_count=0,
            created_at="2026-05-30T00:00:00+00:00",
            updated_at="2026-05-30T00:00:00+00:00",
            post_at=None,
            display_status="SCHEDULED",
        )
        assert response.post_at is None

    def test_post_at_iso_string_accepted(self):
        """post_at accepts an ISO 8601 string."""
        response = GameResponse(
            id="00000000-0000-0000-0000-000000000001",
            title="Test Game",
            scheduled_at="2026-06-01T18:00:00+00:00",
            guild_id="g1",
            channel_id="c1",
            host=VALID_HOST,
            status="SCHEDULED",
            signup_method="SELF_SIGNUP",
            participant_count=0,
            created_at="2026-05-30T00:00:00+00:00",
            updated_at="2026-05-30T00:00:00+00:00",
            post_at="2026-05-31T12:00:00+00:00",
            display_status="SCHEDULED",
        )
        assert response.post_at == "2026-05-31T12:00:00+00:00"


class TestGameUpdateRequestParticipantOrder:
    """Tests for the ordered participants payload on GameUpdateRequest."""

    def test_ordered_list_keeps_item_kinds_and_order(self):
        """A plain list parses to existing-id and mention items in submitted order."""
        req = GameUpdateRequest(
            participants=[
                {"participant_id": "p-1"},
                {"mention": "@alpha"},
                {"participant_id": "p-2"},
            ]
        )
        assert req.participants == [
            ExistingParticipantItem(participant_id="p-1"),
            MentionParticipantItem(mention="@alpha"),
            ExistingParticipantItem(participant_id="p-2"),
        ]

    def test_confirmed_and_waitlist_lists_parse_to_selection(self):
        """An object with confirmed and waitlist lists parses to ParticipantSelection."""
        req = GameUpdateRequest(
            participants={
                "confirmed": [{"participant_id": "p-1"}],
                "waitlist": [{"mention": "Placeholder"}, {"participant_id": "p-2"}],
            }
        )
        assert req.participants == ParticipantSelection(
            confirmed=[ExistingParticipantItem(participant_id="p-1")],
            waitlist=[
                MentionParticipantItem(mention="Placeholder"),
                ExistingParticipantItem(participant_id="p-2"),
            ],
        )

    def test_mention_is_trimmed(self):
        """Surrounding whitespace is stripped from a mention."""
        req = GameUpdateRequest(participants=[{"mention": "  @alpha  "}])
        assert req.participants == [MentionParticipantItem(mention="@alpha")]

    @pytest.mark.parametrize(
        "item",
        [
            {"participant_id": "p-1", "mention": "@alpha"},
            {"participant_id": "p-1", "position": 1},
            {"mention": "@alpha", "position": 1},
            {},
            {"mention": ""},
            {"mention": "   "},
            {"participant_id": ""},
        ],
        ids=[
            "mixed",
            "legacy-id-with-position",
            "legacy-mention-with-position",
            "empty",
            "blank-mention",
            "whitespace-mention",
            "blank-id",
        ],
    )
    def test_invalid_item_rejected(self, item):
        """Mixed, legacy positioned, empty, or blank items are validation errors."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(participants=[item])

    def test_selection_requires_both_lists(self):
        """A selection payload missing the waitlist list is rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(participants={"confirmed": [{"participant_id": "p-1"}]})

    def test_selection_rejects_unknown_keys(self):
        """A selection payload with an unexpected key is rejected."""
        with pytest.raises(ValidationError):
            GameUpdateRequest(participants={"confirmed": [], "waitlist": [], "extra": []})

    def test_participants_omitted_is_none(self):
        """Omitting participants leaves the field None (no participant changes)."""
        assert GameUpdateRequest().participants is None
