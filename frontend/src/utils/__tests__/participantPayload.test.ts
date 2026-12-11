// Copyright 2026 Bret McKee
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

import { describe, it, expect } from 'vitest';
import type { ParticipantInput } from '../../components/EditableParticipantList';
import { buildParticipantsPayload, confirmedSlotCount } from '../participantPayload';

const row = (id: string, mention = `@${id}`): ParticipantInput => ({ id, mention });
const openSlot = (id: string): ParticipantInput => ({ id, mention: '', isOpenSlot: true });

describe('buildParticipantsPayload', () => {
  it('returns null when there is nothing to send', () => {
    expect(buildParticipantsPayload([])).toBeNull();
    expect(buildParticipantsPayload([openSlot('o1'), row('temp-1', '  ')], 2)).toBeNull();
  });

  it('sends existing ids and new mentions in list order, skipping blank rows', () => {
    const resolved = { ...row('temp-2', '@Name'), resolvedMention: '<@42>' };
    expect(buildParticipantsPayload([row('b'), row('temp-1', '  '), row('a'), resolved])).toEqual([
      { participant_id: 'b' },
      { participant_id: 'a' },
      { mention: '<@42>' },
    ]);
  });

  it('sends an in-place edited row as a new mention', () => {
    const edited = { ...row('p1', '@new'), originalMention: '@old' };
    expect(buildParticipantsPayload([edited])).toEqual([{ mention: '@new' }]);
  });

  it('splits rows at the confirmed slots, counting open slots as seats', () => {
    expect(buildParticipantsPayload([row('c1'), openSlot('o1'), row('w1'), row('w2')], 2)).toEqual({
      confirmed: [{ participant_id: 'c1' }],
      waitlist: [{ participant_id: 'w1' }, { participant_id: 'w2' }],
    });
  });

  it('sends both lists even when one is empty', () => {
    expect(buildParticipantsPayload([openSlot('o1'), row('w1')], 1)).toEqual({
      confirmed: [],
      waitlist: [{ participant_id: 'w1' }],
    });
  });
});

describe('confirmedSlotCount', () => {
  it('is the player cap when the game has room', () => {
    expect(confirmedSlotCount({ max_players: 4, confirmed_participants: [] })).toBe(4);
  });

  it('covers every confirmed player when the game is over-filled', () => {
    const confirmed = Array.from({ length: 3 }, (_, i) => ({
      id: `c${i}`,
      game_session_id: 'g',
      user_id: null,
      discord_id: null,
      display_name: `C${i}`,
      joined_at: '2025-01-01T00:00:00Z',
      position_type: 8000,
    }));
    expect(confirmedSlotCount({ max_players: 2, confirmed_participants: confirmed })).toBe(3);
  });
});
