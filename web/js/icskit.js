// What to say after a calendar (.ics) import, from the answer of POST /api/import/ics. Settings and the setup wizard
// both use it, so neither can leave something out. No DOM here so it can be tested with node.

import { formatDate } from './dates.js';

const many = (n, one, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;
const skippedCount = (res) => (Array.isArray(res.skipped) ? res.skipped.length : (res.skipped || 0));

export function importHeadline(res) {
  return `Imported: ${res.created || 0} new, ${res.updated || 0} updated, ${skippedCount(res)} skipped.`;
}

/** What an import did to the timetable: good news, so never a warning. Empty when there is none. */
export function importAdded(res) {
  const lines = [];
  if (res.classes) {
    lines.push(`${many(res.classes, 'class', 'classes')} ${res.classes === 1 ? 'was' : 'were'} added to your timetable.`);
  }
  if (res.classes_kept) {
    const one = res.classes_kept === 1;
    lines.push(`${many(res.classes_kept, 'class', 'classes')} already in your timetable `
      + `${one ? 'was left as it is' : 'were left as they are'}, even if the file has changed.`);
  }
  return lines;
}

/** One sentence for each thing that did not come in the way the file had it. Empty for a plain import. */
export function importNotes(res) {
  const notes = [];
  if (res.repeating) {
    notes.push(`${many(res.repeating, 'repeating event')} came in as a single date only. `
      + `Add ${res.repeating === 1 ? 'its' : 'their'} other dates yourself.`);
  }
  if (res.changed_instances) {
    const n = res.changed_instances;
    notes.push(`${many(n, 'changed date')} of repeating events ${n === 1 ? 'was' : 'were'} not imported.`);
  }
  if (res.past_repeats) {
    const n = res.past_repeats;
    notes.push(`${many(n, 'past date')} of repeating items ${n === 1 ? 'was' : 'were'} not imported.`);
  }
  if (res.cancelled_kept) {
    const one = res.cancelled_kept === 1;
    notes.push(`${many(res.cancelled_kept, 'date')} the calendar has since dropped ${one ? 'is' : 'are'} still in Compass: `
      + `remove ${one ? 'it' : 'them'} yourself if you need to.`);
  }
  if (res.old_single) {
    notes.push(res.old_single === 1
      ? '1 new class was also imported before as a single deadline. It is still there: delete it if you do not need it.'
      : `${res.old_single} new classes were also imported before as single deadlines. `
        + 'They are still there: delete them if you do not need them.');
  }
  if (res.capped) {
    notes.push(`${res.capped} repeating series ${res.capped === 1 ? 'was' : 'were'} too long to import completely.`);
  }
  if (res.open_until) {
    notes.push(`Repeating items with no end date were added up to ${formatDate(res.open_until, 'dmy')}.`);
  }
  if (res.own) notes.push(`${many(res.own, 'item')} came from a Compass export and ${res.own === 1 ? 'was' : 'were'} left out.`);
  if (res.unknown_zone) {
    const one = res.unknown_zone === 1;
    notes.push(`${many(res.unknown_zone, 'item')} ${one ? 'is' : 'are'} in a time zone the file does not describe. `
      + `${one ? 'Its time was' : 'Their times were'} kept as written: check ${one ? 'it' : 'them'}.`);
  }
  if (res.past) notes.push(`${many(res.past, 'imported item')} ${res.past === 1 ? 'is' : 'are'} already past.`);
  if (res.cancelled) notes.push(`${many(res.cancelled, 'cancelled event')} ${res.cancelled === 1 ? 'was' : 'were'} left out.`);
  return notes;
}

/** The setup wizard moves on straight away, so everything goes into one message: { text, tone }. */
export function wizardImportMessage(res) {
  const notes = importNotes(res);
  const lost = (res.unmatched || []).length;
  if (lost) {
    notes.push(`${many(lost, 'item')} matched no course and ${lost === 1 ? 'was' : 'were'} not imported. `
      + 'Import the file again under Settings and pick a course for them.');
  }
  const head = `Calendar imported: ${many((res.created || 0) + (res.updated || 0), 'item')}.`;
  return { text: [head, ...importAdded(res), ...notes].join(' '), tone: notes.length ? 'warn' : 'success' };
}
