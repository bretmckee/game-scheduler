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

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { StatusCodes } from 'http-status-codes';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BrowserRouter } from 'react-router';
import { EditGame } from '../EditGame';
import { apiClient } from '../../api/client';
import { GameSession, Channel, Participant, ParticipantType } from '../../types';
import { AuthContext } from '../../contexts/AuthContext';

const mockNavigate = vi.fn();
const mockParams = { gameId: 'game123' };

const mockAuthContextValue = {
  user: { id: '1', user_uuid: 'uuid1', username: 'testuser' },
  loading: false,
  login: vi.fn(),
  logout: vi.fn(),
  refreshUser: vi.fn(),
};

vi.mock('react-router', async () => {
  const actual = await vi.importActual('react-router');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
    useParams: () => mockParams,
  };
});

vi.mock('../../api/client');

describe('EditGame', () => {
  const mockGame: GameSession = {
    id: 'game123',
    title: 'Test Game',
    description: 'Test Description',
    signup_instructions: 'Test signup instructions',
    scheduled_at: '2025-12-01T18:00:00Z',
    where: null,
    max_players: 8,
    guild_id: 'guild123',
    guild_name: 'Test Server',
    channel_id: 'channel123',
    channel_name: 'Test Channel',
    message_id: null,
    host: {
      id: 'host-participant-id',
      game_session_id: 'game123',
      user_id: 'user123',
      discord_id: '123456789',
      display_name: 'Test Host',
      joined_at: '2025-01-01T00:00:00Z',
      position_type: ParticipantType.SELF_ADDED,
    },
    reminder_minutes: [60, 15],
    notify_role_ids: [],
    expected_duration_minutes: null,
    status: 'SCHEDULED',
    signup_method: 'SELF_SIGNUP',
    participant_count: 3,
    participants: [],
    created_at: '2025-01-01T00:00:00Z',
    updated_at: '2025-01-01T00:00:00Z',
  };

  const mockChannels: Channel[] = [
    {
      id: 'channel123',
      guild_id: 'guild123',
      channel_id: '987654321',
      channel_name: 'Test Channel',
      is_active: true,
      created_at: '2025-01-01T00:00:00Z',
      updated_at: '2025-01-01T00:00:00Z',
    },
  ];

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads and displays game data', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) {
        return Promise.resolve({ data: mockGame });
      }
      if (url.includes('/channels')) {
        return Promise.resolve({ data: mockChannels });
      }
      if (url.includes('/roles')) {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error('Unknown URL'));
    });

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
      expect(screen.getByDisplayValue('Test Description')).toBeInTheDocument();
      expect(screen.getByDisplayValue('Test signup instructions')).toBeInTheDocument();
      expect(screen.getByDisplayValue('8')).toBeInTheDocument();
    });

    // Check reminder selector is present (chips may take longer to render)
    await waitFor(() => {
      expect(screen.getByLabelText('Add Reminder Time')).toBeInTheDocument();
    });
  });

  // Regression test: DurationSelector used to enter an infinite render loop
  // (hanging the page) whenever it mounted with a non-preset duration, since
  // EditGame/GameForm's onChange handler is not memoized. See
  // DurationSelector.test.tsx for the isolated root-cause regression test.
  it('renders without hanging when the game has a non-preset expected duration', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) {
        return Promise.resolve({ data: { ...mockGame, expected_duration_minutes: 90 } });
      }
      if (url.includes('/channels')) {
        return Promise.resolve({ data: mockChannels });
      }
      if (url.includes('/roles')) {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error('Unknown URL'));
    });

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    // GameForm's own DateTimePicker also exposes MUI section spinbuttons
    // named "Hours"/"Minutes", so scope to the actual <input type="number">
    // elements rendered by DurationSelector's custom-duration fields.
    await waitFor(() => {
      const hoursInput = screen.getAllByLabelText('Hours').find((el) => el.tagName === 'INPUT');
      const minutesInput = screen.getAllByLabelText('Minutes').find((el) => el.tagName === 'INPUT');
      expect(hoursInput).toHaveValue(1);
      expect(minutesInput).toHaveValue(30);
    });
  });

  it('displays loading state initially', () => {
    vi.mocked(apiClient.get).mockImplementation(() => new Promise(() => {}));

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    expect(screen.getByRole('progressbar')).toBeInTheDocument();
  });

  it('displays error when game not found', async () => {
    vi.mocked(apiClient.get).mockRejectedValueOnce(new Error('Game not found'));

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByText('Game not found')).toBeInTheDocument();
    });
  });

  it('handles save successfully', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) {
        return Promise.resolve({ data: mockGame });
      }
      if (url.includes('/channels')) {
        return Promise.resolve({ data: mockChannels });
      }
      if (url.includes('/roles')) {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error('Unknown URL'));
    });

    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: mockGame });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    const saveButton = screen.getByText('Save Changes');
    await user.click(saveButton);

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalledWith(
        '/api/v1/games/game123',
        expect.any(FormData),
        expect.objectContaining({
          headers: {
            'Content-Type': 'multipart/form-data',
          },
        })
      );
      expect(mockNavigate).toHaveBeenCalledWith('/games/game123');
    });
  });

  it('handles cancel button', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) {
        return Promise.resolve({ data: mockGame });
      }
      if (url.includes('/channels')) {
        return Promise.resolve({ data: mockChannels });
      }
      if (url.includes('/roles')) {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error('Unknown URL'));
    });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    const cancelButton = screen.getByText('Cancel');
    await user.click(cancelButton);

    expect(mockNavigate).toHaveBeenCalledWith('/games/game123');
  });

  it('has required field validation', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) {
        return Promise.resolve({ data: mockGame });
      }
      if (url.includes('/channels')) {
        return Promise.resolve({ data: mockChannels });
      }
      if (url.includes('/roles')) {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error('Unknown URL'));
    });

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    const titleInput = screen.getByLabelText(/Game Title/i);
    const descriptionInput = screen.getByLabelText(/Description/i);

    expect(titleInput).toHaveAttribute('required');
    expect(descriptionInput).toHaveAttribute('required');
  });

  it('handles update error', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) {
        return Promise.resolve({ data: mockGame });
      }
      if (url.includes('/channels')) {
        return Promise.resolve({ data: mockChannels });
      }
      if (url.includes('/roles')) {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error('Unknown URL'));
    });

    vi.mocked(apiClient.put).mockRejectedValueOnce({
      response: { data: { detail: 'Update failed' } },
    });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    const saveButton = screen.getByText('Save Changes');
    await user.click(saveButton);

    await waitFor(() => {
      expect(screen.getByText('Update failed')).toBeInTheDocument();
    });
  });

  it('shows Save and Archive button when rewards, archive_channel_id, and IN_PROGRESS', async () => {
    const gameWithRewards: GameSession = {
      ...mockGame,
      status: 'IN_PROGRESS',
      rewards: ['A treasure chest'],
      archive_channel_id: 'archive-ch-1',
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithRewards });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByText('Save and Archive')).toBeInTheDocument();
    });
  });

  it('shows channel validation errors when PUT returns 422 with channel invalid_mentions', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: mockGame });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });

    vi.mocked(apiClient.put).mockRejectedValueOnce({
      response: {
        status: StatusCodes.UNPROCESSABLE_ENTITY,
        data: {
          detail: {
            error: 'invalid_mentions',
            message: 'Some channel mentions could not be resolved',
            invalid_mentions: [
              {
                type: 'not_found',
                input: '#nonexistent',
                reason: "Channel '#nonexistent' not found",
                suggestions: [
                  { id: '789', name: 'general' },
                  { id: '012', name: 'announcements' },
                ],
              },
            ],
            valid_participants: [],
          },
        },
      },
    });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(screen.getByText('Invalid channel reference')).toBeInTheDocument();
    });

    expect(screen.getByText('#nonexistent')).toBeInTheDocument();
    expect(screen.getByText(/Channel '#nonexistent' not found/)).toBeInTheDocument();
    expect(screen.getByText('#general')).toBeInTheDocument();
  });

  it('channel suggestion click clears channel validation errors in EditGame', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: mockGame });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });

    vi.mocked(apiClient.put).mockRejectedValueOnce({
      response: {
        status: StatusCodes.UNPROCESSABLE_ENTITY,
        data: {
          detail: {
            error: 'invalid_mentions',
            message: 'Some channel mentions could not be resolved',
            invalid_mentions: [
              {
                type: 'not_found',
                input: '#nonexistent',
                reason: "Channel '#nonexistent' not found",
                suggestions: [{ id: '789', name: 'general' }],
              },
            ],
            valid_participants: [],
          },
        },
      },
    });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(screen.getByText('Invalid channel reference')).toBeInTheDocument();
    });

    await user.click(screen.getByText('#general'));

    await waitFor(() => {
      expect(screen.queryByText('Invalid channel reference')).not.toBeInTheDocument();
    });
  });

  it('participant suggestion click removes only that error in EditGame', async () => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: mockGame });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });

    vi.mocked(apiClient.put).mockRejectedValueOnce({
      response: {
        status: StatusCodes.UNPROCESSABLE_ENTITY,
        data: {
          detail: {
            error: 'invalid_mentions',
            message: 'Some mentions could not be resolved',
            invalid_mentions: [
              {
                input: '@user1',
                reason: 'User not found',
                suggestions: [{ discordId: '1', username: 'alice', displayName: 'Alice' }],
              },
              {
                input: '@user2',
                reason: 'User not found',
                suggestions: [{ discordId: '2', username: 'bob', displayName: 'Bob' }],
              },
            ],
            valid_participants: [],
          },
        },
      },
    });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Test Game')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(screen.getByText('@user1')).toBeInTheDocument();
      expect(screen.getByText('@user2')).toBeInTheDocument();
    });

    await user.click(screen.getByText('@alice (Alice)'));

    await waitFor(() => {
      expect(screen.queryByText('@user1')).not.toBeInTheDocument();
    });
    expect(screen.getByText('@user2')).toBeInTheDocument();
  });

  it('calls PUT with archive_delay_seconds: 1 when Save and Archive is clicked', async () => {
    const gameWithRewards: GameSession = {
      ...mockGame,
      status: 'IN_PROGRESS',
      rewards: ['A treasure chest'],
      archive_channel_id: 'archive-ch-1',
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithRewards });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });

    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: gameWithRewards });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByText('Save and Archive')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save and Archive'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalledWith(
        '/api/v1/games/game123',
        expect.any(FormData),
        expect.objectContaining({ headers: { 'Content-Type': 'multipart/form-data' } })
      );
      const calls = vi.mocked(apiClient.put).mock.calls;
      expect(calls.length).toBeGreaterThan(0);
      const formData = calls[0]?.[1] as FormData;
      expect(formData.get('archive_delay_seconds')).toBe('1');
      expect(mockNavigate).toHaveBeenCalledWith('/games/game123');
    });
  });

  it('sends each reward entry in a JSON list when Save Changes is clicked', async () => {
    const gameWithRewards: GameSession = {
      ...mockGame,
      status: 'IN_PROGRESS',
      rewards: ['A treasure chest', 'Line 1\nLine 2'],
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithRewards });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: gameWithRewards });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByLabelText('Reward 2')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(JSON.parse(formData.get('rewards') as string)).toEqual([
      'A treasure chest',
      'Line 1\nLine 2',
    ]);
  });

  it('sends an empty JSON list to clear rewards when every entry is removed or blank', async () => {
    const gameWithRewards: GameSession = {
      ...mockGame,
      status: 'IN_PROGRESS',
      rewards: ['A treasure chest', 'Runner-up ribbon'],
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithRewards });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: { ...gameWithRewards, rewards: null } });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByLabelText('Reward 2')).toBeInTheDocument();
    });

    await user.click(screen.getByRole('button', { name: 'Remove reward 2' }));
    await user.clear(screen.getByLabelText('Reward 1'));
    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('rewards')).toBe('[]');
  });

  it('resubmits the stored channel token when Location is untouched, not the rendered display text', async () => {
    // where_display is reconstructed from the channel's *current* Discord name at GET
    // time; it can drift from the name at game-creation time (e.g. the channel was
    // renamed after this page loaded). Saving an untouched Location must not re-resolve
    // that stale display string by name -- it must resend the stable <#id> token.
    const gameWithChannelLocation: GameSession = {
      ...mockGame,
      where: '<#999888777>',
      where_display: '#old-name',
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithChannelLocation });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: gameWithChannelLocation });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('#old-name')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('where')).toBe('<#999888777>');
  });

  it('resubmits the edited Location text verbatim when the user changes it', async () => {
    const gameWithChannelLocation: GameSession = {
      ...mockGame,
      where: '<#999888777>',
      where_display: '#old-name',
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithChannelLocation });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: gameWithChannelLocation });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    const locationInput = await screen.findByDisplayValue('#old-name');
    await user.clear(locationInput);
    await user.type(locationInput, '#new-name');

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('where')).toBe('#new-name');
  });

  it('resubmits untouched description and signup mentions as bare tokens, not labels', async () => {
    // The API returns labeled tokens; an unedited save must send back exactly the stored
    // bare-token text so the description never drifts across saves.
    const gameWithMentions: GameSession = {
      ...mockGame,
      description: 'Ask <@111222333|Kallisti> in <#444555666|lfg-chat>',
      signup_instructions: 'DM <@777888999|Xanthias (GM)>',
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithMentions });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: gameWithMentions });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('Ask @Kallisti in #lfg-chat')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('description')).toBe('Ask <@111222333> in <#444555666>');
    expect(formData.get('signup_instructions')).toBe('DM <@777888999>');
  });

  it('resubmits an unchanged plain-text Location as-is when there is no where_display', async () => {
    const gameWithPlainLocation: GameSession = {
      ...mockGame,
      where: 'The Rusty Flagon, table 3',
      where_display: null,
    };

    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: gameWithPlainLocation });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: gameWithPlainLocation });

    const user = userEvent.setup();

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );

    await waitFor(() => {
      expect(screen.getByDisplayValue('The Rusty Flagon, table 3')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('where')).toBe('The Rusty Flagon, table 3');
  });

  const selfAddedParticipant = (id: string, name: string, joinedAt: string): Participant => ({
    id,
    game_session_id: 'game123',
    user_id: `user-${id}`,
    discord_id: id,
    display_name: name,
    joined_at: joinedAt,
    position_type: ParticipantType.SELF_ADDED,
  });

  const hostAddedPlaceholder = (id: string, name: string): Participant => ({
    id,
    game_session_id: 'game123',
    user_id: null,
    discord_id: null,
    display_name: name,
    joined_at: '2025-01-01T00:00:00Z',
    position_type: ParticipantType.HOST_ADDED,
  });

  const renderEditGameWith = (game: GameSession) => {
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.includes('/games/')) return Promise.resolve({ data: game });
      if (url.includes('/channels')) return Promise.resolve({ data: mockChannels });
      if (url.includes('/roles')) return Promise.resolve({ data: [] });
      return Promise.reject(new Error('Unknown URL'));
    });
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: game });

    render(
      <AuthContext.Provider value={mockAuthContextValue}>
        <BrowserRouter>
          <EditGame />
        </BrowserRouter>
      </AuthContext.Provider>
    );
  };

  const saveAndGetFormData = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.click(screen.getByText('Save Changes'));
    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });
    return vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
  };

  const rowOf = (displayValue: string) =>
    screen.getByDisplayValue(displayValue).closest('[draggable="true"]')!;

  const dragOnto = (dragged: Element, target: Element) => {
    fireEvent.dragStart(dragged);
    fireEvent.dragOver(target);
    fireEvent.drop(target);
  };

  it('replaces an edited placeholder with a new participant instead of silently keeping the old name', async () => {
    renderEditGameWith({
      ...mockGame,
      participants: [hostAddedPlaceholder('placeholder1', 'Guest Player')],
    });
    const user = userEvent.setup();

    const placeholderInput = await screen.findByDisplayValue('Guest Player');
    await user.clear(placeholderInput);
    await user.type(placeholderInput, '@realuser');

    const formData = await saveAndGetFormData(user);

    // The edited row is sent as a new mention in its place, and the stale record removed.
    expect(JSON.parse(formData.get('participants') as string)).toEqual([{ mention: '@realuser' }]);
    expect(JSON.parse(formData.get('removed_participant_ids') as string)).toEqual(['placeholder1']);
  });

  it('sends every participant as an ordered item in API order when nothing moved', async () => {
    // API order puts the self-signup first; the form must not re-sort host-added rows up.
    renderEditGameWith({
      ...mockGame,
      participants: [
        selfAddedParticipant('s1', 'S1', '2025-01-01T00:00:00Z'),
        hostAddedPlaceholder('h1', 'Guest Player'),
      ],
    });
    const user = userEvent.setup();
    await screen.findByDisplayValue('@S1');

    const formData = await saveAndGetFormData(user);

    expect(JSON.parse(formData.get('participants') as string)).toEqual([
      { participant_id: 's1' },
      { participant_id: 'h1' },
    ]);
  });

  it('sends the full screen order after a drag, including rows below the moved one', async () => {
    renderEditGameWith({
      ...mockGame,
      participants: [
        selfAddedParticipant('p1', 'P1', '2025-01-01T00:00:00Z'),
        selfAddedParticipant('p2', 'P2', '2025-01-01T00:01:00Z'),
        selfAddedParticipant('p3', 'P3', '2025-01-01T00:02:00Z'),
        selfAddedParticipant('p4', 'P4', '2025-01-01T00:03:00Z'),
      ],
    });
    const user = userEvent.setup();
    await screen.findByDisplayValue('@P1');

    // Drag P1 onto P3: [P2, P3, P1, P4]
    dragOnto(rowOf('@P1'), rowOf('@P3'));

    const formData = await saveAndGetFormData(user);

    expect(JSON.parse(formData.get('participants') as string)).toEqual([
      { participant_id: 'p2' },
      { participant_id: 'p3' },
      { participant_id: 'p1' },
      { participant_id: 'p4' },
    ]);
  });

  it('keeps a departed participant by participant_id', async () => {
    renderEditGameWith({
      ...mockGame,
      participants: [
        { ...selfAddedParticipant('d1', 'unused', '2025-01-01T00:00:00Z'), display_name: null },
        selfAddedParticipant('p2', 'P2', '2025-01-01T00:01:00Z'),
      ],
    });
    const user = userEvent.setup();

    const departedChip = await screen.findByTestId('unknown-member-chip');
    dragOnto(departedChip.closest('[draggable="true"]')!, rowOf('@P2'));

    const formData = await saveAndGetFormData(user);

    expect(JSON.parse(formData.get('participants') as string)).toEqual([
      { participant_id: 'p2' },
      { participant_id: 'd1' },
    ]);
    expect(formData.get('removed_participant_ids')).toBeNull();
  });

  it('removes a departed participant when the host deletes its row', async () => {
    renderEditGameWith({
      ...mockGame,
      participants: [
        { ...selfAddedParticipant('d1', 'unused', '2025-01-01T00:00:00Z'), display_name: null },
        selfAddedParticipant('p2', 'P2', '2025-01-01T00:01:00Z'),
      ],
    });
    const user = userEvent.setup();

    const departedRow = (await screen.findByTestId('unknown-member-chip')).closest(
      '[draggable="true"]'
    ) as HTMLElement;
    const rowButtons = within(departedRow).getAllByRole('button');
    await user.click(rowButtons[rowButtons.length - 1]!);

    const formData = await saveAndGetFormData(user);

    expect(JSON.parse(formData.get('removed_participant_ids') as string)).toEqual(['d1']);
    expect(JSON.parse(formData.get('participants') as string)).toEqual([{ participant_id: 'p2' }]);
  });

  it('sends a newly added participant as a mention item at the bottom', async () => {
    renderEditGameWith({
      ...mockGame,
      participants: [
        selfAddedParticipant('p1', 'P1', '2025-01-01T00:00:00Z'),
        selfAddedParticipant('p2', 'P2', '2025-01-01T00:01:00Z'),
      ],
    });
    const user = userEvent.setup();
    await screen.findByDisplayValue('@P1');

    await user.click(screen.getByText('Add Participant'));
    const mentionInputs = screen.getAllByPlaceholderText('@username or Discord user');
    fireEvent.change(mentionInputs[mentionInputs.length - 1]!, { target: { value: '@NewGuy' } });

    const formData = await saveAndGetFormData(user);

    expect(JSON.parse(formData.get('participants') as string)).toEqual([
      { participant_id: 'p1' },
      { participant_id: 'p2' },
      { mention: '@NewGuy' },
    ]);
  });

  it('sends a dragged ROLE_MATCHED participant like any other row', async () => {
    const roleMatchedParticipant = (id: string, name: string): Participant => ({
      id,
      game_session_id: 'game123',
      user_id: `user-${id}`,
      discord_id: id,
      display_name: name,
      joined_at: '2025-01-01T00:00:00Z',
      position_type: ParticipantType.ROLE_MATCHED,
    });
    renderEditGameWith({
      ...mockGame,
      signup_method: 'ROLE_BASED',
      participants: [roleMatchedParticipant('r1', 'R1'), roleMatchedParticipant('r2', 'R2')],
    });
    const user = userEvent.setup();
    await screen.findByDisplayValue('@R1');

    dragOnto(rowOf('@R1'), rowOf('@R2'));

    const formData = await saveAndGetFormData(user);

    expect(JSON.parse(formData.get('participants') as string)).toEqual([
      { participant_id: 'r2' },
      { participant_id: 'r1' },
    ]);
  });

  describe('host-selected-with-waitlist games', () => {
    const waitlistGame = (
      maxPlayers: number,
      confirmed: Participant[],
      waitlist: Participant[]
    ): GameSession => ({
      ...mockGame,
      signup_method: 'HOST_SELECTED_WITH_WAITLIST',
      max_players: maxPlayers,
      participants: [...confirmed, ...waitlist],
      confirmed_participants: confirmed,
      waitlist_participants: waitlist,
    });

    it('sends confirmed and waitlist lists split at the confirmed slots', async () => {
      renderEditGameWith(
        waitlistGame(
          2,
          [selfAddedParticipant('c1', 'C1', '2025-01-01T00:00:00Z')],
          [
            selfAddedParticipant('w1', 'W1', '2025-01-01T00:01:00Z'),
            selfAddedParticipant('w2', 'W2', '2025-01-01T00:02:00Z'),
          ]
        )
      );
      const user = userEvent.setup();
      await screen.findByDisplayValue('@C1');

      // Drop W2 on the open slot: it takes that confirmed seat.
      dragOnto(rowOf('@W2'), screen.getByTestId('open-slot'));

      const formData = await saveAndGetFormData(user);

      expect(JSON.parse(formData.get('participants') as string)).toEqual({
        confirmed: [{ participant_id: 'c1' }, { participant_id: 'w2' }],
        waitlist: [{ participant_id: 'w1' }],
      });
    });

    it('never changes the confirmed set when the host reorders the waitlist', async () => {
      renderEditGameWith(
        waitlistGame(
          1,
          [selfAddedParticipant('c1', 'C1', '2025-01-01T00:00:00Z')],
          [
            selfAddedParticipant('w1', 'W1', '2025-01-01T00:01:00Z'),
            selfAddedParticipant('w2', 'W2', '2025-01-01T00:02:00Z'),
          ]
        )
      );
      const user = userEvent.setup();
      await screen.findByDisplayValue('@C1');

      dragOnto(rowOf('@W2'), rowOf('@W1'));

      const formData = await saveAndGetFormData(user);

      expect(JSON.parse(formData.get('participants') as string)).toEqual({
        confirmed: [{ participant_id: 'c1' }],
        waitlist: [{ participant_id: 'w2' }, { participant_id: 'w1' }],
      });
    });

    it('leaves an open slot when a confirmed player is removed, so nobody is promoted', async () => {
      renderEditGameWith(
        waitlistGame(
          2,
          [
            selfAddedParticipant('c1', 'C1', '2025-01-01T00:00:00Z'),
            selfAddedParticipant('c2', 'C2', '2025-01-01T00:01:00Z'),
          ],
          [selfAddedParticipant('w1', 'W1', '2025-01-01T00:02:00Z')]
        )
      );
      const user = userEvent.setup();
      await screen.findByDisplayValue('@C1');

      const rowButtons = within(rowOf('@C1') as HTMLElement).getAllByRole('button');
      await user.click(rowButtons[rowButtons.length - 1]!);
      expect(screen.getByTestId('open-slot')).toBeInTheDocument();

      const formData = await saveAndGetFormData(user);

      expect(JSON.parse(formData.get('participants') as string)).toEqual({
        confirmed: [{ participant_id: 'c2' }],
        waitlist: [{ participant_id: 'w1' }],
      });
      expect(JSON.parse(formData.get('removed_participant_ids') as string)).toEqual(['c1']);
    });

    it('puts a newly added participant in the first open confirmed slot', async () => {
      renderEditGameWith(
        waitlistGame(
          2,
          [selfAddedParticipant('c1', 'C1', '2025-01-01T00:00:00Z')],
          [selfAddedParticipant('w1', 'W1', '2025-01-01T00:01:00Z')]
        )
      );
      const user = userEvent.setup();
      await screen.findByDisplayValue('@C1');

      await user.click(screen.getByText('Add Participant'));
      const blankInput = screen
        .getAllByPlaceholderText('@username or Discord user')
        .find((el) => (el as HTMLInputElement).value === '')!;
      fireEvent.change(blankInput, { target: { value: '@NewGuy' } });

      const formData = await saveAndGetFormData(user);

      expect(JSON.parse(formData.get('participants') as string)).toEqual({
        confirmed: [{ participant_id: 'c1' }, { mention: '@NewGuy' }],
        waitlist: [{ participant_id: 'w1' }],
      });
    });
  });
});

describe('EditGame - post_at scheduling field', () => {
  const mockGameWithPostAt: GameSession = {
    id: 'game456',
    title: 'Scheduled Game',
    description: 'A game with a pending announcement',
    signup_instructions: null,
    scheduled_at: '2099-12-01T18:00:00Z',
    post_at: '2099-11-20T09:00:00Z',
    where: null,
    max_players: 4,
    guild_id: 'guild123',
    guild_name: 'Test Server',
    channel_id: 'channel123',
    channel_name: 'Test Channel',
    message_id: null,
    host: {
      id: 'host-participant-id',
      game_session_id: 'game456',
      user_id: 'user123',
      discord_id: '123456789',
      display_name: 'Test Host',
      joined_at: '2025-01-01T00:00:00Z',
      position_type: ParticipantType.SELF_ADDED,
    },
    reminder_minutes: [60],
    notify_role_ids: [],
    expected_duration_minutes: null,
    status: 'SCHEDULED',
    signup_method: 'SELF_SIGNUP',
    participant_count: 0,
    participants: [],
    created_at: '2025-01-01T00:00:00Z',
    updated_at: '2025-01-01T00:00:00Z',
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockParams.gameId = 'game456';
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url === '/api/v1/games/game456') {
        return Promise.resolve({ data: mockGameWithPostAt });
      }
      if (url === '/api/v1/guilds/guild123/channels') {
        return Promise.resolve({ data: [] });
      }
      if (url === '/api/v1/guilds/guild123/roles') {
        return Promise.resolve({ data: [] });
      }
      return Promise.resolve({ data: [] });
    });
  });

  afterEach(() => {
    mockParams.gameId = 'game123';
  });

  const renderWithAuth = () => {
    return render(
      <BrowserRouter>
        <AuthContext.Provider value={mockAuthContextValue}>
          <EditGame />
        </AuthContext.Provider>
      </BrowserRouter>
    );
  };

  it('pre-populates the "Schedule Posting (optional)" field from game.post_at', async () => {
    renderWithAuth();

    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: /game title/i })).toBeInTheDocument();
    });

    expect(screen.getByText(/Leave empty to post immediately/)).toBeInTheDocument();
  });

  it('sends post_at in FormData when form is submitted with pre-populated post_at', async () => {
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: mockGameWithPostAt });
    const user = userEvent.setup();
    renderWithAuth();

    await waitFor(() => {
      expect(screen.getByDisplayValue('Scheduled Game')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('post_at')).toBe('2099-11-20T09:00:00.000Z');
  });

  it('sends clear_post_at when "Post immediately" checkbox is checked before submit', async () => {
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: mockGameWithPostAt });
    const user = userEvent.setup();
    renderWithAuth();

    await waitFor(() => {
      expect(screen.getByRole('checkbox', { name: /Post immediately/i })).toBeInTheDocument();
    });

    await user.click(screen.getByRole('checkbox', { name: /Post immediately/i }));
    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('clear_post_at')).toBe('true');
    expect(formData.get('post_at')).toBeNull();
  });
});

describe('EditGame - recur_rule field', () => {
  const mockGameWithRecurrence: GameSession = {
    id: 'game789',
    title: 'Recurring Game',
    description: 'A game that repeats weekly',
    signup_instructions: null,
    scheduled_at: '2099-12-01T18:00:00Z',
    where: null,
    max_players: 4,
    guild_id: 'guild123',
    guild_name: 'Test Server',
    channel_id: 'channel123',
    channel_name: 'Test Channel',
    message_id: null,
    host: {
      id: 'host-participant-id',
      game_session_id: 'game789',
      user_id: 'user123',
      discord_id: '123456789',
      display_name: 'Test Host',
      joined_at: '2025-01-01T00:00:00Z',
      position_type: ParticipantType.SELF_ADDED,
    },
    reminder_minutes: [],
    notify_role_ids: [],
    expected_duration_minutes: null,
    status: 'SCHEDULED',
    signup_method: 'SELF_SIGNUP',
    participant_count: 0,
    participants: [],
    created_at: '2025-01-01T00:00:00Z',
    updated_at: '2025-01-01T00:00:00Z',
    recur_rule: 'FREQ=WEEKLY;INTERVAL=2;BYDAY=MO',
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockParams.gameId = 'game789';
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url === '/api/v1/games/game789') {
        return Promise.resolve({ data: mockGameWithRecurrence });
      }
      if (url === '/api/v1/guilds/guild123/channels') {
        return Promise.resolve({ data: [] });
      }
      if (url === '/api/v1/guilds/guild123/roles') {
        return Promise.resolve({ data: [] });
      }
      return Promise.resolve({ data: [] });
    });
  });

  afterEach(() => {
    mockParams.gameId = 'game123';
  });

  const renderWithAuth = () => {
    return render(
      <BrowserRouter>
        <AuthContext.Provider value={mockAuthContextValue}>
          <EditGame />
        </AuthContext.Provider>
      </BrowserRouter>
    );
  };

  it('sends recur_rule in FormData when game has recurrence', async () => {
    vi.mocked(apiClient.put).mockResolvedValueOnce({ data: mockGameWithRecurrence });
    const user = userEvent.setup();
    renderWithAuth();

    await waitFor(() => {
      expect(screen.getByDisplayValue('Recurring Game')).toBeInTheDocument();
    });

    await user.click(screen.getByText('Save Changes'));

    await waitFor(() => {
      expect(apiClient.put).toHaveBeenCalled();
    });

    const formData = vi.mocked(apiClient.put).mock.calls[0]![1] as FormData;
    expect(formData.get('recur_rule')).toBe('FREQ=WEEKLY;INTERVAL=2;BYDAY=MO');
  });
});
