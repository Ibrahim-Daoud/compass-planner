// scoring.js: client-side mirror of engine.score_task (SPEC section 5), used where the
// server does not send a score (e.g. the Tasks list). Pure; unit-tested in tests/web.
// When an API object already carries `score` and `reasons`, prefer those.

import { diffDays, diffMinutes, now as nowStr } from './dates.js';

export const CATEGORY_WEIGHT = {
  academic: 1.0, research: 0.8, club: 0.65, personal: 0.6,
  competition: 0.5, career: 0.35, opportunity: 0.2,
};

export const RISK_MULT = { critical: 1.5, high: 1.3, medium: 1.1, low: 1.0, unknown: 1.0 };
export const NUDGE_BOOST = 1.1;

const CONSEQUENCE_REASON = {
  5: 'Threatens passing or eligibility',
  4: 'Graded work',
  3: 'Promised to someone',
  1: 'Nice to have',
};

/** Same wording as engine._when_phrase: from two days on, `days` counts calendar days. */
export function whenPhrase(hours, days = Math.round(hours / 24)) {
  if (hours < 1) return 'within the hour';
  if (hours < 48) return `in ${Math.round(hours)} h`;
  return `in ${days} days`;
}

/** Urgency 0..1 and a reason string (or null) from the task's due time. */
export function urgency(due, now = nowStr()) {
  if (!due) return { value: 0.25, reason: 'No due date' };
  const target = due.length === 10 ? `${due}T23:59` : due;
  const hours = diffMinutes(now, target) / 60;
  if (Number.isNaN(hours)) return { value: 0.25, reason: 'No due date' };
  if (hours <= 0) return { value: 1.0, reason: 'Overdue' };
  const reason = `Due ${whenPhrase(hours, diffDays(now, target))}`;
  if (hours <= 24) return { value: 0.95, reason };
  if (hours <= 72) return { value: 0.8, reason };
  if (hours <= 168) return { value: 0.55, reason };
  if (hours <= 336) return { value: 0.35, reason };
  return { value: 0.2, reason };
}

/**
 * score = 100 * weight * (0.45 * consequence/5 + 0.55 * urgency) * risk_mult, x0.6 if optional,
 * x1.1 when the category is behind its weekly target late in the week (engine.weekly_nudges).
 * ctx: { riskByCourse: {courseId: level}, courseCode: {courseId: "SW 614"}, nudges: {category: reason} }
 * Returns { score, reasons }.
 */
export function scoreTask(task, now = nowStr(), ctx = {}) {
  const reasons = [];
  const weight = CATEGORY_WEIGHT[task.category] ?? 0.5;
  const c = Math.min(5, Math.max(1, Number(task.consequence) || 2));
  const u = urgency(task.due, now);
  reasons.push(u.reason);
  const cons = (c === 4 || (task.assessment_id && c < 4)) ? 'Graded work' : CONSEQUENCE_REASON[c];
  if (cons) reasons.push(cons);
  let mult = 1.0;
  const level = task.course_id != null ? (ctx.riskByCourse || {})[task.course_id] : null;
  if (level && RISK_MULT[level]) {
    mult = RISK_MULT[level];
    const code = (ctx.courseCode || {})[task.course_id] || 'course';
    if (level === 'critical' || level === 'high') reasons.push(`Course at risk: ${code}`);
    else if (level === 'medium') reasons.push(`Course to watch: ${code}`);
  }
  if (task.category === 'research') reasons.push('Research commitment');
  else if (task.category === 'club') reasons.push('Club commitment');
  const nudge = (ctx.nudges || {})[task.category];
  if (nudge && !task.optional) {
    mult *= NUDGE_BOOST;
    reasons.push(nudge);
  }
  let score = 100 * weight * (0.45 * (c / 5) + 0.55 * u.value) * mult;
  if (task.optional) {
    score *= 0.6;
    reasons.push('Optional');
  }
  return { score: Math.round(score * 10) / 10, reasons };
}
