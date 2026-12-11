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

import type { ParticipantInput } from '../components/EditableParticipantList';
import { UI } from '../constants/ui';
import type { GameSession } from '../types';

export type ParticipantOrderItem = { participant_id: string } | { mention: string };

export interface ParticipantSelectionPayload {
  confirmed: ParticipantOrderItem[];
  waitlist: ParticipantOrderItem[];
}

export type ParticipantsPayload = ParticipantOrderItem[] | ParticipantSelectionPayload;

/**
 * Number of rows at the top of a host-selected-with-waitlist editor that are confirmed
 * seats: the game's player cap, or more if the game is already over-filled. The editor
 * shows that many entries (players plus open slots) above the waitlist.
 */
export function confirmedSlotCount(
  data: Pick<Partial<GameSession>, 'max_players' | 'confirmed_participants'>
): number {
  return Math.max(
    data.max_players ?? UI.DEFAULT_MAX_PLAYERS,
    data.confirmed_participants?.length ?? 0
  );
}

/**
 * True if a persisted participant's mention was edited in place (text changed but the
 * row kept its original, non-"temp-" id). The update API cannot change who occupies an
 * existing participant_id, so an edited row is submitted as a new mention and its old id
 * goes in the removed list.
 */
export function isReplacedParticipant(p: ParticipantInput): boolean {
  return (
    !p.id.startsWith('temp-') &&
    p.originalMention !== undefined &&
    p.mention.trim() !== p.originalMention
  );
}

function toOrderItem(p: ParticipantInput): ParticipantOrderItem {
  if (!p.id.startsWith('temp-') && !isReplacedParticipant(p)) {
    return { participant_id: p.id };
  }
  return { mention: p.resolvedMention ?? p.mention.trim() };
}

/**
 * Build the participants payload for a game-update submission: every filled row in the
 * order shown, so the saved order is exactly the screen order.
 *
 * With `confirmedSlots` (host-selected-with-waitlist games), rows in the first
 * `confirmedSlots` entries go in `confirmed` and the rest in `waitlist`. Open slots and
 * blank rows are never sent. Returns null when there is nothing to send.
 */
export function buildParticipantsPayload(
  participants: ParticipantInput[],
  confirmedSlots?: number
): ParticipantsPayload | null {
  const confirmed: ParticipantOrderItem[] = [];
  const waitlist: ParticipantOrderItem[] = [];
  participants.forEach((p, index) => {
    if (p.isOpenSlot || !p.mention.trim()) return;
    const inConfirmedSlots = confirmedSlots === undefined || index < confirmedSlots;
    (inConfirmedSlots ? confirmed : waitlist).push(toOrderItem(p));
  });

  if (confirmed.length === 0 && waitlist.length === 0) return null;
  return confirmedSlots === undefined ? confirmed : { confirmed, waitlist };
}
