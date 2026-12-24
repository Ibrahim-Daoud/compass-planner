// Pure helpers for Settings > Alerts (V3-DESIGN D16, D17). No DOM; node-tested in tests/web/alertskit.test.mjs.
// The server owns the facts (GET /api/alerts); these turn them into calm words and decide what the buttons do.

import { formatDateTime } from './dates.js';

export const WHERE_TO_DISABLE = [
  'Task Manager: press Ctrl+Shift+Esc, open Startup apps, find Compass and choose Disable. Compass only reads that switch and never changes it.',
  'Windows Settings: System, Notifications, then switch Compass off.',
  'Here: Turn off next to Start with Windows removes the shortcut, and Turn off next to Windows notifications stops the pop-ups.',
];

export const NOTIFICATION_NOTE =
  'Compass shows these from the background, even when no browser tab is open: 3 days, 1 day and 2 hours before an exam, '
  + '12 hours before an assignment is due, and when Moodle adds a deadline. Nothing is shown while you sleep; it waits until you wake.';

export const RUNWAY_NOTE =
  'Compass plans study sessions of about 50 minutes before every exam, midterm, final or quiz you add: 5 for a final, 4 for a midterm or exam, '
  + '2 for a quiz, spread over the days before it and only on days with free time. If the exam moves, the sessions that are not done move with it.';

function plural(n, one, many = `${one}s`) {
  return `${n} ${n === 1 ? one : many}`;
}

/** What this computer calls the two switches (GET /api/alerts `host.labels`), with the Windows names to fall back on. */
export function hostLabels(status) {
  return { notifications: 'Windows notifications', startup: 'Start with Windows', ...status?.host?.labels };
}

// `host` below is GET /api/alerts `host` ({os, labels, can}). Without one the computer is taken to run Windows.
const isWindows = (host) => !host?.os || host.os === 'windows';
const osName = (host) => (isWindows(host) ? 'Windows' : { macos: 'macOS', linux: 'Linux' }[host.os] || 'This computer');

/** The lines under "Where to switch this off"; none where this computer has nothing to switch off. */
export function whereToDisable(host) {
  if (isWindows(host)) return WHERE_TO_DISABLE;
  if (!host.can?.notifications) return [];
  const names = hostLabels({ host });
  return [
    `Here: Turn off next to ${names.startup} removes the login item, and Turn off next to ${names.notifications} stops the pop-ups.`,
    'System Settings: Notifications, then switch off the entry the pop-ups come from. It may be listed as Script Editor rather than Compass.',
  ];
}

/** What to say after the test notification: `{tone, text}`. */
export function testResult(test, host) {
  if (!test?.ok) return { tone: 'danger', text: `${osName(host)} did not show it: ${test?.why || 'no reason given'}.` };
  const quiet = isWindows(host) ? 'Windows Focus or Do not disturb' : 'Focus or Do Not Disturb';
  return { tone: 'info', text: `Sent. It should appear in the corner of your screen within a few seconds. If it does not, check that ${quiet} is off.` };
}

/** The toast after the start switch changed. */
export function startupDone(on, host) {
  return `Compass will ${on ? '' : 'not '}start ${isWindows(host) ? 'with Windows' : 'at login'}.`;
}

/** `{state, chip, tone, text, action, actionLabel}` for Start with Windows. state: unavailable | off | on | disabled. */
export function startupView(startup, host) {
  const s = startup || {};
  const win = isWindows(host);
  switch (s.state) {
    case 'on':
      return { state: 'on', chip: 'On', tone: 'success', text: `Compass starts quietly when you ${win ? 'sign in to Windows' : 'log in'}.`, action: 'off', actionLabel: 'Turn off' };
    case 'disabled':
      return {
        state: 'disabled', chip: 'Disabled in Task Manager', tone: 'warn',
        text: 'The shortcut is there, but Task Manager has Compass switched off under Startup apps, so Compass does not start with Windows. Enable it there, or press Turn off to remove the shortcut.',
        action: 'off', actionLabel: 'Turn off',
      };
    case 'off':
      return { state: 'off', chip: 'Off', tone: 'neutral', text: `Compass does not start ${win ? 'with Windows' : 'at login'}. Turn it on to have your reminders even before you open a browser.`, action: 'on', actionLabel: 'Turn on' };
    default:
      return { state: 'unavailable', chip: 'Not available', tone: 'neutral', text: s.message || (win ? 'Start with Windows needs Windows.' : `${hostLabels({ host }).startup} is not available here.`), action: null, actionLabel: '' };
  }
}

/** `{state, chip, tone, text, action, actionLabel}` for notifications. state: unavailable | off | on | attention. */
export function windowsView(windows, host) {
  const w = windows || {};
  if (!w.available) {
    return { state: 'unavailable', chip: 'Not available', tone: 'neutral', text: w.message || (isWindows(host) ? 'Windows notifications need Windows.' : 'Notifications are not available here.'), action: null, actionLabel: '' };
  }
  if (!w.enabled) {
    return { state: 'off', chip: 'Off', tone: 'neutral', text: 'Reminders only show inside Compass, while a tab is open.', action: 'on', actionLabel: 'Turn on' };
  }
  if (!w.shortcut) {
    return {
      state: 'attention', chip: 'Needs attention', tone: 'warn',
      text: 'The Compass entry in the Start Menu is missing, so Windows will not show them. Turn it off and on again.',
      action: 'off', actionLabel: 'Turn off',
    };
  }
  if (w.last && w.last.ok === false) {
    const why = w.last.why ? ` (${w.last.why})` : '';
    return {
      state: 'attention', chip: 'Needs attention', tone: 'warn',
      text: `${osName(host)} did not show the last one${why}. Until it works, reminders also show inside Compass.`,
      action: 'off', actionLabel: 'Turn off',
    };
  }
  const click = isWindows(host) ? ' Clicking one opens Today.' : ''; // elsewhere a click does not open Compass
  const text = `Compass shows reminders as ${osName(host)} notifications, even when no tab is open.${click}`;
  return { state: 'on', chip: 'On', tone: 'success', text, action: 'off', actionLabel: 'Turn off' };
}

/** The one line that says where things stand. */
export function statusLine(status) {
  const s = status || {};
  const win = windowsView(s.windows, s.host);
  const start = startupView(s.startup, s.host);
  const name = hostLabels(s).notifications;
  const at = isWindows(s.host) ? 'with Windows' : 'at login';
  const parts = [];
  if (win.state === 'on') parts.push(`${name} are on.`);
  else if (win.state === 'attention') parts.push(`${name} need attention.`);
  else if (win.state === 'off') parts.push(`${name} are off.`);
  if (start.state === 'on') parts.push(`Compass starts ${at}.`);
  else if (start.state === 'disabled') parts.push('Disabled in Task Manager, so Compass does not start with Windows.');
  else if (start.state === 'off') parts.push(`Compass does not start ${at}.`);
  return parts.join(' ') || `${isWindows(s.host) ? 'Windows alerts' : 'Alerts'} are not available here.`;
}

/** Tone for the status line: success only when both are on. */
export function statusTone(status) {
  const s = status || {};
  const win = windowsView(s.windows);
  const start = startupView(s.startup);
  if (win.state === 'attention' || start.state === 'disabled') return 'warn';
  if (win.state === 'on' && start.state === 'on') return 'success';
  return 'neutral';
}

/** One line for the "last notifications" list: what and when/how. */
export function recentLine(item, host) {
  const r = item || {};
  const result = String(r.result || '');
  let state;
  if (result.startsWith('failed')) state = `${osName(host)} did not show it`;
  else if (r.shown_at) state = `Shown ${formatDateTime(r.shown_at)}`;
  else state = 'Waiting to be shown';
  const title = String(r.title || '').trim();
  return title ? `${title}: ${state}` : state;
}

/** The notice for the one-time button, or null when there is nothing to plan. */
export function runwayOffer(offer) {
  const o = offer || {};
  const count = Number(o.count) || 0;
  if (!count) return null;
  const sessions = (o.items || []).reduce((n, i) => n + (Number(i.sessions) || 0), 0);
  return {
    count,
    sessions,
    text: `${plural(count, 'upcoming exam or quiz', 'upcoming exams and quizzes')} ${count === 1 ? 'has' : 'have'} no study sessions yet. Planning adds up to ${plural(sessions, 'session')}, only on days with free time.`,
    label: 'Plan study sessions for upcoming exams',
  };
}

/** What to say after the one-time button ran: `{tone, text}`. */
export function runwayResult(result) {
  const r = result || {};
  if (!r.count) return { tone: 'info', text: 'Nothing needed planning.' };
  const short = (r.items || []).filter((i) => i.planned < i.wanted);
  const base = `Planned ${plural(r.sessions || 0, 'study session')} for ${plural(r.count, 'exam')}.`;
  if (!short.length) return { tone: 'success', text: base };
  const names = short.slice(0, 3).map((i) => `${i.title} (${i.planned} of ${i.wanted})`).join(', ');
  return { tone: 'warn', text: `${base} Not every session fit on a day with free time: ${names}.` };
}

/** True when the server is already showing this reminder as a Windows notification, so the browser must not repeat it.
 * The server alerts for the exam, quiz and assignment lead groups only; "everything else" stays with the browser. */
export function serverCovers(reminder, windows) {
  if (!windows || !windows.active) return false;
  const raw = (reminder && reminder.raw) || reminder || {};
  return raw.source === 'assessment' && ['exam', 'quiz', 'assignment'].includes(raw.type);
}

/** Study sessions are a student's habit; taught exams make none, so others see the row only with an exam to plan for. */
export const showRunwayRow = (role, offer) => role === 'student' || !!offer;
