// absences.js: pure colour rule for an absence bar (no DOM; unit-tested).
// The backend risk level is the first choice; the ratio rule below is the fallback and a floor.

/**
 * 'ok' | 'warn' | 'danger' for `abs` of `limit` absences.
 * Ratio rule: amber from 50% of the limit, red from 75%, when only one absence is left, or at the limit.
 * `risk` is an optional /api/risk item: when one of its reasons is about absences, its level counts too
 * (medium = amber, high or critical = red), so the bar agrees with the risk chip. The tone never
 * goes below the ratio rule.
 */
export function absenceTone(abs, limit, risk = null) {
  const a = Number(abs) || 0;
  const L = limit === null || limit === undefined || limit === '' ? NaN : Number(limit);   // 0 is a limit, empty is none
  let tone = 'ok';
  if (Number.isFinite(L) && L >= 0 && a > 0) {
    if (a >= L || a >= 0.75 * L || L - a <= 1) tone = 'danger';
    else if (a >= 0.5 * L) tone = 'warn';
  }
  const aboutAbsences = risk && (risk.reasons || []).some((r) => /absen/i.test(String(r)));
  if (aboutAbsences) {
    const fromLevel = risk.level === 'medium' ? 'warn' : (risk.level === 'high' || risk.level === 'critical') ? 'danger' : 'ok';
    if (fromLevel === 'danger' || (fromLevel === 'warn' && tone === 'ok')) tone = fromLevel;
  }
  return tone;
}

/** An attendance record in the shape the Present / Absent buttons take, so an old mark can be changed or cleared. */
export const markFromRecord = (r) => ({ ref_id: r.event_id, date: r.date, attendance: r.status });

/** CSS class for a tone ('' for ok). */
export const toneClass = (tone) => (tone === 'danger' ? 'is-danger' : tone === 'warn' ? 'is-warn' : '');
