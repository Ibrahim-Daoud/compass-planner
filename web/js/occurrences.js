// One day of a weekly block (V3-IDEAS 9): the "This day only" dialog and the skip / change time / restore actions that
// Calendar and Today share. Everything goes through POST / DELETE events/<id>/occurrences/<date>, which uses the same
// ops and the same log as Tell Compass, so Undo is the shared `assistant/undo/<log_id>`. The pure parts are in
// occurrencekit.js (node-tested).

import { api } from './api.js';
import { store } from './store.js';
import { h, modal, button, formDialog, toast, chip, errorMessage } from './ui.js';
import * as D from './dates.js';
import * as K from './occurrencekit.js';

const UNDO_MS = 12000;

function emitAll() {
  for (const topic of K.TOPICS) store.emit(topic);
}

async function undo(logId) {
  try {
    const res = await api.post(`assistant/undo/${logId}`, {});
    emitAll();
    const kept = (res && res.kept) || [];
    toast(kept.length ? kept.map((k) => k.reason).join(' ') : 'Undone.', { tone: kept.length ? 'warn' : 'success' });
  } catch (err) {
    if (!err || !err.handled) toast(errorMessage(err), { tone: 'warn' });
  }
}

function done(action, occ, res) {
  emitAll();
  toast(K.doneMessage(action, occ, res), {
    tone: 'success',
    timeout: UNDO_MS,
    action: res && res.undo_available ? { label: 'Undo', onClick: () => undo(res.log_id) } : undefined,
  });
}

/** Skip this one day. Resolves with the API answer. */
export async function skipOccurrence(occ) {
  const res = await api.post(K.path(occ), { action: 'skip' });
  done('skip', occ, res);
  return res;
}

/** Put a skipped or moved day back to the usual time. */
export async function restoreOccurrence(occ) {
  const res = await api.del(K.path(occ));
  done('restore', occ, res);
  return res;
}

/** Ask for a new day and time (the length is the form's own), then move this one day. Resolves with the answer or null. */
export async function moveOccurrence(occ) {
  const res = await formDialog({
    title: 'Change time for this day',
    description: `${occ.title}, ${D.formatDate(occ.date)}. Every other week stays as it is.`,
    fields: [
      { name: 'date', label: 'Day', type: 'date', required: true },
      { name: 'start_time', label: 'Starts', type: 'time', required: true },
      { name: 'end_time', label: 'Ends', type: 'time', required: true },
    ],
    values: K.moveDefaults(occ),
    submitLabel: 'Change time',
    onSubmit: async (v) => {
      const problem = K.moveProblem(v);
      if (problem) throw new Error(problem);
      return api.post(K.path(occ), K.moveBody(v));
    },
  });
  if (res) done('move', occ, res);
  return res || null;
}

/**
 * The dialog for clicking a day of a weekly event: "This day only" (skip, change time, restore) next to "Every week"
 * (the normal edit). `editSeries()` opens the series editor; it is passed in so this file does not import Calendar.
 */
export function openOccurrenceDialog(item, { editSeries } = {}) {
  const occ = K.occurrenceOf(item);
  if (!K.canChangeDay(occ)) return editSeries ? editSeries() : null;
  const state = K.stateOf(occ);
  return modal({
    title: occ.title,
    description: K.summaryLine(occ),
    size: 'md',
    body: (ctrl) => {
      const run = (fn) => async () => {
        ctrl.close(undefined);
        await fn(occ);
      };
      const dayOnly = [];
      if (state === 'skipped') {
        dayOnly.push(button('Restore this day', run(restoreOccurrence), { variant: 'primary', icon: 'repeat' }));
      } else {
        dayOnly.push(button('Change time', run(moveOccurrence), { variant: 'secondary', icon: 'clock' }));
        dayOnly.push(button('Skip this day', run(skipOccurrence), { variant: 'secondary', icon: 'x' }));
        if (state === 'moved') dayOnly.push(button('Back to the usual time', run(restoreOccurrence), { variant: 'ghost', icon: 'repeat' }));
      }
      return h('div.stack.occ-dialog',
        h('section.occ-section',
          h('h3.h4', 'This day only'),
          h('p.small.muted', state === 'skipped'
            ? 'It is hidden from your plan and free time. Nothing else changes.'
            : 'Changes just this day. The weekly schedule stays as it is.'),
          h('div.row', dayOnly),
          state !== 'skipped' && K.countsAsAbsence(occ) ? h('p.small.subtle.occ-note', K.ABSENCE_NOTE) : null),
        h('section.occ-section',
          h('h3.h4', 'Every week'),
          h('p.small.muted', 'Change the time, days or room for the whole series.'),
          h('div.row', button('Edit every week', () => { ctrl.close(undefined); if (editSeries) editSeries(); }, { variant: 'ghost', icon: 'edit' }))));
    },
    footer: (ctrl) => [button('Close', () => ctrl.close(undefined), { variant: 'ghost' })],
  }).result;
}

/** A small marker for a moved day (used by Calendar and Today). */
export function movedChip(occ) {
  return chip('Moved', { tone: 'info', title: K.movedTitle(occ) });
}
