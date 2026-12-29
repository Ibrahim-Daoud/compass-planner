// What to say after a calendar (.ics) import, from the answer of POST /api/import/ics. Settings and the setup wizard
// both use it, so neither can leave something out. No DOM here so it can be tested with node.

import { formatDate } from './dates.js';
import { courseRowsToPayloads } from './setupcourses.js';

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
  if (res.capped_classes) {
    const one = res.capped_classes === 1;
    notes.push(`${many(res.capped_classes, 'class', 'classes')} ${one ? 'was' : 'were'} over the limit of one import. `
      + `Import the same file again to add ${one ? 'it' : 'them'}.`);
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

// Course codes: letters then a number ("LAW101", "NURS 210", "CS 50", "math101"). The words below keep "Week 10" and
// "Room 214" out, and anything not in capitals must look more like a code.
const CODE = /\b([A-Za-z]{2,6})([ _-]?)(\d{1,5})[A-Za-z]?\b/g;
const NOT_A_PREFIX = new Set(('FALL SPRING SUMMER WINTER TERM YEAR WEEK DAY ROOM HALL BLDG FLOOR PAGE QUIZ EXAM TEST FINAL '
  + 'LAB HW PS SET UNIT PART GROUP CH CHAP SEC NO VOL TOP AT ON BY IN TO OF DUE JAN FEB MAR MARCH APR APRIL MAY JUN '
  + 'JUNE JUL JULY AUG AUGUST SEP SEPT OCT NOV DEC').split(' '));

function findCode(summary) {
  for (const hit of summary.matchAll(CODE)) {
    const [, word, gap, digits] = hit;
    if (NOT_A_PREFIX.has(word.toUpperCase())) continue;
    if (word !== word.toUpperCase()) {
      // Not in capitals: three digits or more. With a space, "cs 101" or "Hist 210", never "meet 1030" or "Gala 2027".
      const capitalised = word === word[0].toUpperCase() + word.slice(1).toLowerCase();
      const spaced = word === word.toLowerCase() ? digits.length === 3 : capitalised && !/^(19|20)\d\d$/.test(digits);
      if (digits.length < 3 || (gap === ' ' && !spaced)) continue;
    }
    return hit;
  }
  return null;
}
// The kind of class at the end of a title: "Contract Law - Lecture", "Jurisprudence seminar", "... (Tutorial)".
const CLASS_WORD = /[\s\-–—:|,(]+(?:lecture|tutorial|seminar|laboratory|lab|practical|workshop|class)\)?[\s\d]*$/i;
const trimmed = (text) => text.replace(/^[\s\-–—:|,]+|[\s\-–—:|,]+$/g, '');

/** Courses named by the items an import could not match, once each: [{ code, title }] for the student to check.
 * Without a course code, only a title that ends in a kind of class is taken, and its name stands as the code. */
export function suggestCourses(unmatched) {
  const found = new Map();
  for (const item of unmatched || []) {
    const summary = String(item.summary || '').trim().slice(0, 200);       // the patterns are slow on a huge title
    const hit = findCode(summary);
    let code; let title = '';
    if (hit) {
      code = hit[0];
      const rest = summary.slice(0, hit.index).replace(CODE, '') + summary.slice(hit.index + hit[0].length);
      title = trimmed(rest.replace(/\([^)]*\)/g, '').replace(CLASS_WORD, ''));
      if (!/\p{L}{2}/u.test(title)) title = '';                             // a section number or letter
    } else {
      if (!CLASS_WORD.test(summary)) continue;
      code = trimmed(summary.replace(CLASS_WORD, ''));
      if (code.length < 3 || code.length > 40) continue;
    }
    const key = code.toLowerCase().replace(/[\s_-]/g, '');
    const known = found.get(key);
    if (!known) found.set(key, { code, title });
    else if (!known.title) known.title = title;
  }
  return [...found.values()].slice(0, 12);
}

/** The courses a Settings import offers to add, as POST /api/courses bodies. An instructor's are ones they teach;
 * the "other" role has projects, which a calendar title does not name. */
export function coursesFromImport(unmatched, role, existingCodes) {
  if (role === 'other') return [];
  const kind = role === 'instructor' ? 'teaching' : undefined;
  return courseRowsToPayloads(suggestCourses(unmatched), existingCodes, { kind }).courses;
}

/** `none` is set when there is no course or project yet, so there is none to pick. */
export function unmatchedText(count, { container, triage, none }) {
  const next = none ? `Add a ${container} first, then import again` : `Pick a default ${container} above and import again`;
  return `${many(count, 'item')} could not be matched to a ${container}. ${next}${triage ? ', or add them in Triage' : ''}.`;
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
