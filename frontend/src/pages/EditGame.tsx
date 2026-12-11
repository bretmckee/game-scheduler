// Copyright 2025-2026 Bret McKee
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

import { FC, useState, useEffect } from 'react';
import { StatusCodes } from 'http-status-codes';
import { Container, CircularProgress, Alert } from '@mui/material';
import { useNavigate, useParams } from 'react-router';
import { apiClient } from '../api/client';
import { Channel, DiscordRole, GameSession, Participant, SignupMethod } from '../types';
import { GameForm, GameFormData } from '../components/GameForm';
import {
  buildParticipantsPayload,
  confirmedSlotCount,
  isReplacedParticipant,
} from '../utils/participantPayload';

/**
 * Resolve the `where` field for a game-update submission.
 *
 * The Location input is pre-populated from `where_display` (see GameForm.tsx) -- a
 * string with `<#id>` tokens rewritten to the channel's *current* Discord name, computed
 * fresh on every GET. If the host never touches Location, resubmitting that display text
 * makes the backend re-resolve it BY NAME against another, independently-fetched live
 * channel snapshot at PUT time. Any rename of that channel between this page's GET and
 * the submit -- entirely unrelated to whatever the host actually edited -- makes the
 * exact-name match fail and blocks the whole save. The stored `where` token itself
 * never changed, so when Location is untouched, resend that stable token instead of the
 * display text that was only ever meant for showing to the user.
 */
function resolveWherePayload(currentWhere: string, game: GameSession): string {
  const originalDisplay = (game.where_display ?? game.where ?? '').trim();
  if (currentWhere.trim() === originalDisplay) {
    return game.where ?? '';
  }
  return currentWhere;
}

/** Trim each entry and drop blank ones; an empty list tells the API to clear rewards. */
function buildRewardsPayload(rewards: string[]): string[] {
  return rewards.map((entry) => entry.trim()).filter((entry) => entry !== '');
}

interface EditGameState {
  game: GameSession | null;
  channels: Channel[];
  roles: DiscordRole[];
  initialParticipants: Participant[];
}

interface ValidationError {
  input: string;
  reason: string;
  suggestions: Array<{
    discordId: string;
    username: string;
    displayName: string;
  }>;
}

interface ChannelValidationError {
  type: string;
  input: string;
  reason: string;
  suggestions: Array<{
    id: string;
    name: string;
  }>;
}

interface ValidationErrorResponse {
  error: string;
  message: string;
  invalid_mentions: ValidationError[];
  valid_participants: string[];
}

export const EditGame: FC = () => {
  const navigate = useNavigate();
  const { gameId } = useParams<{ gameId: string }>();
  const [state, setState] = useState<EditGameState>({
    game: null,
    channels: [],
    roles: [],
    initialParticipants: [],
  });
  const [loading, setLoading] = useState(true);
  const [validationErrors, setValidationErrors] = useState<ValidationError[] | null>(null);
  const [validParticipants, setValidParticipants] = useState<string[] | null>(null);
  const [channelValidationErrors, setChannelValidationErrors] = useState<
    ChannelValidationError[] | null
  >(null);

  useEffect(() => {
    const fetchGameAndChannels = async () => {
      if (!gameId) return;

      try {
        setLoading(true);
        const gameResponse = await apiClient.get<GameSession>(`/api/v1/games/${gameId}`);
        const gameData = gameResponse.data;

        const channelsResponse = await apiClient.get<Channel[]>(
          `/api/v1/guilds/${gameData.guild_id}/channels`
        );

        const rolesResponse = await apiClient.get<DiscordRole[]>(
          `/api/v1/guilds/${gameData.guild_id}/roles`
        );

        setState({
          game: gameData,
          channels: channelsResponse.data,
          roles: rolesResponse.data,
          initialParticipants: gameData.participants || [],
        });
      } catch (err: unknown) {
        console.error('Failed to fetch game:', err);
        // GameForm will display the error
      } finally {
        setLoading(false);
      }
    };

    fetchGameAndChannels();
  }, [gameId]);

  const appendParticipantsPayload = (payload: FormData, formData: GameFormData) => {
    const participantsPayload = buildParticipantsPayload(
      formData.participants,
      formData.signupMethod === SignupMethod.HOST_SELECTED_WITH_WAITLIST
        ? confirmedSlotCount(state.game!)
        : undefined
    );
    if (participantsPayload !== null) {
      payload.append('participants', JSON.stringify(participantsPayload));
    }
  };

  const handleSubmit = async (formData: GameFormData) => {
    if (!gameId) {
      throw new Error('Game ID is required');
    }

    const maxPlayers = formData.maxPlayers ? parseInt(formData.maxPlayers) : null;

    // Detect removed participants by comparing initial vs current. A row whose mention
    // was edited in place no longer counts as "current" for its old id -- it's submitted
    // as a new mention instead, so the stale record must be removed too.
    const currentParticipantIds = new Set(
      formData.participants
        .map((p) => {
          return p.id.startsWith('temp-') || isReplacedParticipant(p) ? null : p.id;
        })
        .filter(Boolean)
    );

    const removedParticipantIds = state.initialParticipants
      .filter((initial) => !currentParticipantIds.has(initial.id))
      .map((p) => p.id);

    try {
      setValidationErrors(null);
      setChannelValidationErrors(null);

      const payload = new FormData();

      // Add all required fields
      payload.append('title', formData.title);
      payload.append('description', formData.description);
      payload.append('scheduled_at', formData.scheduledAt!.toISOString());
      payload.append('channel_id', formData.channelId);

      // Add optional text fields (always include to allow clearing defaults)
      payload.append('signup_instructions', formData.signupInstructions || '');
      payload.append('where', resolveWherePayload(formData.where, state.game!));

      if (maxPlayers !== null) {
        payload.append('max_players', maxPlayers.toString());
      }
      // Don't send field at all if null - keeps existing value

      // Add reminder minutes as JSON array
      // Send empty array when field is cleared to signal deletion
      const reminderMinutesArray = formData.reminderMinutes
        ? formData.reminderMinutes
            .split(',')
            .map((m) => parseInt(m.trim()))
            .filter((m) => !isNaN(m))
        : [];
      payload.append('reminder_minutes', JSON.stringify(reminderMinutesArray));

      // Add expected duration only if provided
      if (formData.expectedDurationMinutes !== null) {
        payload.append('expected_duration_minutes', formData.expectedDurationMinutes.toString());
      }
      // Don't send field at all if null - keeps existing value

      // Add signup method
      payload.append('signup_method', formData.signupMethod);

      appendParticipantsPayload(payload, formData);

      // Add removed participant IDs as JSON array
      if (removedParticipantIds.length > 0) {
        payload.append('removed_participant_ids', JSON.stringify(removedParticipantIds));
      }

      // Add image files
      if (formData.thumbnailFile) {
        payload.append('thumbnail', formData.thumbnailFile);
      }
      if (formData.imageFile) {
        payload.append('image', formData.imageFile);
      }

      // Add removal flags
      if (formData.removeThumbnail) {
        payload.append('remove_thumbnail', 'true');
      }
      if (formData.removeImage) {
        payload.append('remove_image', 'true');
      }

      // Add rewards fields
      payload.append('rewards', JSON.stringify(buildRewardsPayload(formData.rewards)));
      payload.append('remind_host_rewards', formData.remindHostRewards ? 'true' : 'false');
      payload.append('reminders_as_dms', formData.remindersAsDms ? 'true' : 'false');

      if (formData.recurRule) {
        payload.append('recur_rule', formData.recurRule);
      } else {
        payload.append('recur_rule', '');
      }

      if (formData.clearPostAt) {
        payload.append('clear_post_at', 'true');
      } else if (formData.postAt) {
        payload.append('post_at', formData.postAt.toISOString());
      }

      await apiClient.put(`/api/v1/games/${gameId}`, payload, {
        headers: {
          'Content-Type': 'multipart/form-data',
        },
      });
      navigate(`/games/${gameId}`);
    } catch (err: unknown) {
      console.error('Failed to update game:', err);

      if (
        (err as any).response?.status === StatusCodes.UNPROCESSABLE_ENTITY &&
        (err as any).response.data?.detail?.error === 'invalid_mentions'
      ) {
        const errorData = (err as any).response.data.detail as ValidationErrorResponse;

        const participantErrors: ValidationError[] = [];
        const channelErrors: ChannelValidationError[] = [];
        const seenParticipant = new Set<string>();
        const seenChannel = new Set<string>();

        errorData.invalid_mentions.forEach((mention: any) => {
          if (mention.type) {
            if (!seenChannel.has(mention.input)) {
              seenChannel.add(mention.input);
              channelErrors.push(mention as ChannelValidationError);
            }
          } else {
            if (!seenParticipant.has(mention.input)) {
              seenParticipant.add(mention.input);
              participantErrors.push(mention as ValidationError);
            }
          }
        });

        setValidationErrors(participantErrors.length > 0 ? participantErrors : null);
        setChannelValidationErrors(channelErrors.length > 0 ? channelErrors : null);
        setValidParticipants(errorData.valid_participants);
        // Don't throw - let form stay open for corrections
        return;
      }

      // For other errors, let GameForm handle display
      throw err;
    }
  };

  const handleSuggestionClick = (originalInput: string, _newUsername: string) => {
    setValidationErrors((prev) => {
      const updated = (prev ?? []).filter((e) => e.input !== originalInput);
      return updated.length > 0 ? updated : null;
    });
    setValidParticipants(null);
  };

  const handleChannelSuggestionClick = (originalInput: string, _newChannelName: string) => {
    setChannelValidationErrors((prev) => {
      const updated = (prev ?? []).filter((e) => e.input !== originalInput);
      return updated.length > 0 ? updated : null;
    });
  };

  const handleSaveAndArchive = async (formData: GameFormData) => {
    if (!gameId) {
      throw new Error('Game ID is required');
    }

    const maxPlayers = formData.maxPlayers ? parseInt(formData.maxPlayers) : null;

    const currentParticipantIds = new Set(
      formData.participants
        .map((p) => (p.id.startsWith('temp-') || isReplacedParticipant(p) ? null : p.id))
        .filter(Boolean)
    );

    const removedParticipantIds = state.initialParticipants
      .filter((initial) => !currentParticipantIds.has(initial.id))
      .map((p) => p.id);

    const payload = new FormData();
    payload.append('title', formData.title);
    payload.append('description', formData.description);
    payload.append('scheduled_at', formData.scheduledAt!.toISOString());
    payload.append('channel_id', formData.channelId);
    payload.append('signup_instructions', formData.signupInstructions || '');
    payload.append('where', resolveWherePayload(formData.where, state.game!));
    if (maxPlayers !== null) {
      payload.append('max_players', maxPlayers.toString());
    }
    const reminderMinutesArray = formData.reminderMinutes
      ? formData.reminderMinutes
          .split(',')
          .map((m) => parseInt(m.trim()))
          .filter((m) => !isNaN(m))
      : [];
    payload.append('reminder_minutes', JSON.stringify(reminderMinutesArray));
    if (state.game!.status === 'IN_PROGRESS') {
      const MS_PER_MINUTE = 60_000;
      const elapsedMinutes = Math.ceil(
        (Date.now() - new Date(state.game!.scheduled_at).getTime()) / MS_PER_MINUTE
      );
      payload.append('expected_duration_minutes', Math.max(elapsedMinutes, 1).toString());
    }
    payload.append('signup_method', formData.signupMethod);
    appendParticipantsPayload(payload, formData);
    if (removedParticipantIds.length > 0) {
      payload.append('removed_participant_ids', JSON.stringify(removedParticipantIds));
    }
    if (formData.thumbnailFile) {
      payload.append('thumbnail', formData.thumbnailFile);
    }
    if (formData.imageFile) {
      payload.append('image', formData.imageFile);
    }
    if (formData.removeThumbnail) {
      payload.append('remove_thumbnail', 'true');
    }
    if (formData.removeImage) {
      payload.append('remove_image', 'true');
    }
    payload.append('rewards', JSON.stringify(buildRewardsPayload(formData.rewards)));
    payload.append('remind_host_rewards', formData.remindHostRewards ? 'true' : 'false');
    payload.append('reminders_as_dms', formData.remindersAsDms ? 'true' : 'false');

    if (formData.clearPostAt) {
      payload.append('clear_post_at', 'true');
    } else if (formData.postAt) {
      payload.append('post_at', formData.postAt.toISOString());
    }

    payload.append('archive_delay_seconds', '1');

    await apiClient.put(`/api/v1/games/${gameId}`, payload, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    navigate(`/games/${gameId}`);
  };

  if (loading) {
    return (
      <Container maxWidth="md" sx={{ mt: 4, display: 'flex', justifyContent: 'center' }}>
        <CircularProgress />
      </Container>
    );
  }

  if (!state.game) {
    return (
      <Container maxWidth="md" sx={{ mt: 4 }}>
        <Alert severity="error">Game not found</Alert>
      </Container>
    );
  }

  return (
    <Container maxWidth="md" sx={{ mt: 4, mb: 4 }}>
      <GameForm
        mode="edit"
        initialData={state.game}
        guildId={state.game.guild_id}
        guildName={state.game.guild_name || undefined}
        channels={state.channels}
        onSubmit={handleSubmit}
        onSaveAndArchive={handleSaveAndArchive}
        onCancel={() => navigate(`/games/${gameId}`)}
        validationErrors={validationErrors}
        validParticipants={validParticipants}
        onValidationErrorClick={handleSuggestionClick}
        channelValidationErrors={channelValidationErrors}
        onChannelValidationErrorClick={handleChannelSuggestionClick}
      />
    </Container>
  );
};
