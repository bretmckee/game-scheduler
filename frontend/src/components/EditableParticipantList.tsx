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

import { FC, useState } from 'react';
import { Box, Typography, TextField, IconButton, Button } from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import { UI } from '../constants/ui';
import DeleteIcon from '@mui/icons-material/Delete';
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward';
import ArrowDownwardIcon from '@mui/icons-material/ArrowDownward';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import HelpOutlineIcon from '@mui/icons-material/HelpOutline';
import ErrorIcon from '@mui/icons-material/Error';
import { MemberRef } from '../types/memberRef';
import { MemberChip } from './MemberChip';

export interface ParticipantInput {
  id: string;
  mention: string;
  resolvedMention?: string; // <@discordId> set after disambiguation; used for submission
  isReadOnly?: boolean; // Joined participants can't be edited, only reordered/removed
  isOpenSlot?: boolean; // Placeholder for an unfilled confirmed slot
  validationStatus?: 'valid' | 'unknown' | 'invalid'; // Track validation state
  // Mention this row was pre-populated with, for a persisted (non-"temp-") id. Lets
  // callers detect an in-place text edit, which the update API can't apply to an
  // existing participant_id -- it must be submitted as remove-old + add-new instead.
  originalMention?: string;
  // Live member reference for a persisted Discord participant. A null label means the
  // member has left the server: the row shows the unknown-member chip instead of text.
  member?: MemberRef;
}

interface EditableParticipantListProps {
  participants: ParticipantInput[];
  onChange: (participants: ParticipantInput[]) => void;
  // Host-selected-with-waitlist games: the first `confirmedSlots` entries (players and
  // open slots) are the confirmed seats and everything below is the waitlist.
  confirmedSlots?: number;
}

export const EditableParticipantList: FC<EditableParticipantListProps> = ({
  participants,
  onChange,
  confirmedSlots,
}) => {
  const [draggedIndex, setDraggedIndex] = useState<number | null>(null);

  const isConfirmedSlot = (index: number) => confirmedSlots !== undefined && index < confirmedSlots;

  // An open slot pushed below the confirmed seats no longer stands for a seat.
  const emitChange = (updated: ParticipantInput[]) => {
    onChange(updated.filter((p, index) => !p.isOpenSlot || isConfirmedSlot(index)));
  };

  const handleMentionChange = (id: string, newMention: string) => {
    onChange(
      participants.map((p) =>
        p.id === id
          ? {
              ...p,
              mention: newMention,
              resolvedMention: undefined,
              validationStatus: 'unknown' as const,
            }
          : p
      )
    );
  };

  // A new row takes the first open confirmed slot, if any, so adding a player to a
  // game with room confirms them; otherwise it goes to the bottom.
  const addParticipant = () => {
    const newParticipant: ParticipantInput = {
      id: `temp-${Date.now()}-${Math.random()}`,
      mention: '',
      validationStatus: 'unknown',
    };
    const openSlotIndex = participants.findIndex(
      (p, index) => p.isOpenSlot && isConfirmedSlot(index)
    );
    if (openSlotIndex === -1) {
      emitChange([...participants, newParticipant]);
      return;
    }
    emitChange(participants.map((p, index) => (index === openSlotIndex ? newParticipant : p)));
  };

  // Removing a confirmed player leaves an open slot, so nobody below moves up into the
  // confirmed seats without the host putting them there.
  const removeParticipant = (id: string) => {
    emitChange(
      participants.flatMap((p, index) => {
        if (p.id !== id) return [p];
        if (!isConfirmedSlot(index)) return [];
        return [
          {
            id: `open-slot-removed-${id}`,
            mention: '',
            isOpenSlot: true,
            validationStatus: 'valid' as const,
          },
        ];
      })
    );
  };

  const moveUp = (index: number) => {
    if (index === 0) return;
    const newParticipants = [...participants];
    [newParticipants[index - 1], newParticipants[index]] = [
      newParticipants[index]!,
      newParticipants[index - 1]!,
    ];
    emitChange(newParticipants);
  };

  const moveDown = (index: number) => {
    if (index === participants.length - 1) return;
    const newParticipants = [...participants];
    [newParticipants[index], newParticipants[index + 1]] = [
      newParticipants[index + 1]!,
      newParticipants[index]!,
    ];
    emitChange(newParticipants);
  };

  const handleDragStart = (index: number) => {
    setDraggedIndex(index);
  };

  const handleDragOver = (e: React.DragEvent, _index: number) => {
    e.preventDefault(); // Allow drop
  };

  const handleDrop = (e: React.DragEvent, dropIndex: number) => {
    e.preventDefault();

    if (draggedIndex === null || draggedIndex === dropIndex) {
      setDraggedIndex(null);
      return;
    }

    const newParticipants = [...participants];
    const [draggedItem] = newParticipants.splice(draggedIndex, 1);
    newParticipants.splice(dropIndex, 0, draggedItem!);

    emitChange(newParticipants);
    setDraggedIndex(null);
  };

  const handleDragEnd = () => {
    setDraggedIndex(null);
  };

  return (
    <Box sx={{ mb: 3 }}>
      <Typography variant="h6" gutterBottom>
        Pre-populate Participants (Optional)
      </Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Specify users to add to the player list automatically. Use @mentions to tag a user, or plain
        text for a generic placeholder. Other users can still self-sign-up with the Discord button.
      </Typography>

      {participants.length === 0 ? (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2, fontStyle: 'italic' }}>
          No participants added by host (users can join via Discord button)
        </Typography>
      ) : (
        participants.map((p, index) =>
          p.isOpenSlot ? (
            <Box
              key={p.id}
              data-testid="open-slot"
              onDragOver={(e) => handleDragOver(e, index)}
              onDrop={(e) => handleDrop(e, index)}
              sx={{ display: 'flex', gap: 1, mb: 1, alignItems: 'flex-start' }}
            >
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexGrow: 1 }}>
                <HelpOutlineIcon color="disabled" fontSize="small" />
                <Box
                  sx={{
                    flexGrow: 1,
                    border: '1px solid',
                    borderColor: 'action.disabled',
                    borderRadius: 1,
                    px: '14px',
                    py: '8.5px',
                  }}
                >
                  <Typography variant="body2" sx={{ fontStyle: 'italic', color: 'text.disabled' }}>
                    open slot
                  </Typography>
                </Box>
              </Box>
            </Box>
          ) : (
            <Box
              key={p.id}
              draggable
              onDragStart={() => handleDragStart(index)}
              onDragOver={(e) => handleDragOver(e, index)}
              onDrop={(e) => handleDrop(e, index)}
              onDragEnd={handleDragEnd}
              sx={{
                display: 'flex',
                gap: 1,
                mb: 1,
                alignItems: 'flex-start',
                cursor: 'move',
                opacity: draggedIndex === index ? UI.HOVER_OPACITY : 1,
                transition: 'opacity 0.2s',
                '&:hover': {
                  backgroundColor: 'action.hover',
                },
              }}
            >
              <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 1, flexGrow: 1 }}>
                <Box sx={{ display: 'flex', alignItems: 'center', height: 40 }}>
                  {p.validationStatus === 'valid' && (
                    <CheckCircleIcon color="success" fontSize="small" titleAccess="Validated" />
                  )}
                  {p.validationStatus === 'invalid' && (
                    <ErrorIcon color="error" fontSize="small" titleAccess="Validation failed" />
                  )}
                  {(!p.validationStatus || p.validationStatus === 'unknown') && (
                    <HelpOutlineIcon color="action" fontSize="small" titleAccess="Not validated" />
                  )}
                </Box>
                {p.member?.label === null ? (
                  <Box sx={{ flexGrow: 1 }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', height: 40 }}>
                      <MemberChip member={p.member} />
                    </Box>
                    <Typography variant="caption" color="text.secondary" sx={{ mx: '14px' }}>
                      Left the server (can reorder or remove)
                    </Typography>
                  </Box>
                ) : (
                  <TextField
                    value={p.mention}
                    onChange={(e) => handleMentionChange(p.id, e.target.value)}
                    placeholder="@username or Discord user"
                    helperText={p.isReadOnly ? 'Joined player (can reorder or remove)' : undefined}
                    fullWidth
                    size="small"
                    disabled={p.isReadOnly}
                  />
                )}
              </Box>
              <IconButton onClick={() => moveUp(index)} disabled={index === 0} size="small">
                <ArrowUpwardIcon />
              </IconButton>
              <IconButton
                onClick={() => moveDown(index)}
                disabled={index === participants.length - 1}
                size="small"
              >
                <ArrowDownwardIcon />
              </IconButton>
              <IconButton onClick={() => removeParticipant(p.id)} size="small" color="error">
                <DeleteIcon />
              </IconButton>
            </Box>
          )
        )
      )}

      <Button onClick={addParticipant} startIcon={<AddIcon />} variant="outlined" sx={{ mt: 1 }}>
        Add Participant
      </Button>
    </Box>
  );
};
