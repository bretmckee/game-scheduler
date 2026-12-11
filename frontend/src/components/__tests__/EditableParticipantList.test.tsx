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

import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent, screen, within } from '@testing-library/react';
import { EditableParticipantList } from '../EditableParticipantList';
import type { ParticipantInput } from '../EditableParticipantList';

const makeParticipant = (id: string): ParticipantInput => ({
  id,
  mention: `@user${id}`,
  validationStatus: 'unknown',
});

const makeOpenSlot = (index: number): ParticipantInput => ({
  id: `open-slot-${index}`,
  mention: '',
  isOpenSlot: true,
  validationStatus: 'valid',
});

describe('EditableParticipantList - open slot placeholders', () => {
  it('should render normally without open slot entries', () => {
    const participants = [makeParticipant('1')];
    const { queryAllByText } = render(
      <EditableParticipantList participants={participants} onChange={vi.fn()} />
    );
    expect(queryAllByText(/open slot/i)).toHaveLength(0);
  });

  it('should render open slot entries when included in participants', () => {
    const participants = [makeParticipant('1'), makeOpenSlot(1), makeOpenSlot(2)];
    const { getAllByText } = render(
      <EditableParticipantList participants={participants} onChange={vi.fn()} />
    );

    const openSlots = getAllByText(/open slot/i);
    expect(openSlots).toHaveLength(2);
  });

  it('should not render open slot rows when none are included', () => {
    const participants = [makeParticipant('1'), makeParticipant('2')];
    const { queryAllByText } = render(
      <EditableParticipantList participants={participants} onChange={vi.fn()} />
    );
    expect(queryAllByText(/open slot/i)).toHaveLength(0);
  });

  it('should render open slot entries with italic styling', () => {
    const participants = [makeOpenSlot(0), makeOpenSlot(1)];
    const { getAllByText } = render(
      <EditableParticipantList participants={participants} onChange={vi.fn()} />
    );

    const openSlots = getAllByText(/open slot/i);
    openSlots.forEach((el) => {
      const style = window.getComputedStyle(el);
      expect(style.fontStyle).toBe('italic');
    });
  });

  it('should handle drag over and drop events on open slot rows', () => {
    const participants = [makeParticipant('1'), makeOpenSlot(1)];
    const onChange = vi.fn();
    const { getByText, getByDisplayValue } = render(
      <EditableParticipantList participants={participants} onChange={onChange} />
    );

    const openSlotText = getByText(/open slot/i);
    // Walk up: Typography -> styled Box -> inner Box -> outer Box (has onDragOver/onDrop)
    const outerBox = openSlotText.parentElement?.parentElement?.parentElement;
    expect(outerBox).not.toBeNull();

    // Initiate drag from the first participant to set draggedIndex state
    const draggable = getByDisplayValue('@user1').closest('[draggable="true"]');
    expect(draggable).not.toBeNull();
    fireEvent.dragStart(draggable!);

    fireEvent.dragOver(outerBox!);
    fireEvent.drop(outerBox!);

    expect(onChange).toHaveBeenCalled();
  });
});

describe('EditableParticipantList - resolvedMention clearing', () => {
  it('clears resolvedMention when the mention text is manually edited', () => {
    const onChange = vi.fn();
    const participant: ParticipantInput = {
      id: 'p1',
      mention: '@user',
      validationStatus: 'valid',
      resolvedMention: '<@123456>',
    };
    const { getByDisplayValue } = render(
      <EditableParticipantList participants={[participant]} onChange={onChange} />
    );
    fireEvent.change(getByDisplayValue('@user'), { target: { value: '@user edited' } });
    expect(onChange).toHaveBeenCalledWith(
      expect.arrayContaining([
        expect.objectContaining({ id: 'p1', mention: '@user edited', resolvedMention: undefined }),
      ])
    );
  });
});

describe('EditableParticipantList - departed members', () => {
  const departed: ParticipantInput = {
    id: 'd1',
    mention: '<@222>',
    originalMention: '<@222>',
    member: { id: '222', label: null },
    isReadOnly: true,
    validationStatus: 'valid',
  };

  it('renders a departed row as the unknown-member chip instead of a text field', () => {
    render(<EditableParticipantList participants={[departed]} onChange={vi.fn()} />);

    expect(screen.getByTestId('unknown-member-chip')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('<@222>')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('keeps a departed row removable', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[departed, makeParticipant('2')]}
        onChange={onChange}
      />
    );

    const row = screen.getByTestId('unknown-member-chip').closest('[draggable="true"]')!;
    const buttons = within(row as HTMLElement).getAllByRole('button');
    fireEvent.click(buttons[buttons.length - 1]!);

    expect(onChange).toHaveBeenCalledWith([expect.objectContaining({ id: '2' })]);
  });
});

describe('EditableParticipantList - confirmed slots (waitlist mode)', () => {
  const ids = (list: ParticipantInput[]) => list.map((p) => p.id);
  const lastChange = (onChange: ReturnType<typeof vi.fn>) =>
    onChange.mock.calls[onChange.mock.calls.length - 1]![0] as ParticipantInput[];
  const removeButtonOf = (displayValue: string) => {
    const row = screen.getByDisplayValue(displayValue).closest('[draggable="true"]')!;
    const buttons = within(row as HTMLElement).getAllByRole('button');
    return buttons[buttons.length - 1]!;
  };

  it('replaces a removed confirmed player with an open slot', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[makeParticipant('1'), makeParticipant('2'), makeParticipant('3')]}
        onChange={onChange}
        confirmedSlots={2}
      />
    );

    fireEvent.click(removeButtonOf('@user1'));

    const updated = lastChange(onChange);
    expect(updated.map((p) => p.isOpenSlot ?? false)).toEqual([true, false, false]);
    expect(ids(updated).slice(1)).toEqual(['2', '3']);
  });

  it('removes a waitlisted player without leaving a slot', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[makeParticipant('1'), makeParticipant('2')]}
        onChange={onChange}
        confirmedSlots={1}
      />
    );

    fireEvent.click(removeButtonOf('@user2'));

    expect(ids(lastChange(onChange))).toEqual(['1']);
  });

  it('removes a row outright when there are no confirmed slots', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[makeParticipant('1'), makeParticipant('2')]}
        onChange={onChange}
      />
    );

    fireEvent.click(removeButtonOf('@user1'));

    expect(ids(lastChange(onChange))).toEqual(['2']);
  });

  it('adds a new row in the first open confirmed slot', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[
          makeParticipant('1'),
          makeOpenSlot(0),
          makeOpenSlot(1),
          makeParticipant('w'),
        ]}
        onChange={onChange}
        confirmedSlots={3}
      />
    );

    fireEvent.click(screen.getByText('Add Participant'));

    const updated = lastChange(onChange);
    expect(updated).toHaveLength(4);
    expect(updated[1]!.id).toMatch(/^temp-/);
    expect(ids(updated).filter((id) => !id.startsWith('temp-'))).toEqual(['1', 'open-slot-1', 'w']);
  });

  it('appends a new row when no confirmed slot is open', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[makeParticipant('1'), makeParticipant('w')]}
        onChange={onChange}
        confirmedSlots={1}
      />
    );

    fireEvent.click(screen.getByText('Add Participant'));

    const updated = lastChange(onChange);
    expect(ids(updated).slice(0, 2)).toEqual(['1', 'w']);
    expect(updated[2]!.id).toMatch(/^temp-/);
  });

  it('drops an open slot pushed below the confirmed slots by a drag', () => {
    const onChange = vi.fn();
    render(
      <EditableParticipantList
        participants={[makeParticipant('1'), makeOpenSlot(0), makeParticipant('w')]}
        onChange={onChange}
        confirmedSlots={2}
      />
    );

    fireEvent.dragStart(screen.getByDisplayValue('@userw').closest('[draggable="true"]')!);
    fireEvent.drop(screen.getByTestId('open-slot'));

    expect(ids(lastChange(onChange))).toEqual(['1', 'w']);
  });
});
