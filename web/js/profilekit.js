// profilekit.js: who the user is, for email drafts and messages. Pure functions.
// The server settings (profile_name, student_id, university, programme) are the source of truth. An older
// browser-only copy (localStorage "compass.profile") is the fallback until the settings are filled in.

/** { name, student_id, university, programme } from the server settings, falling back to the browser copy. */
export function readProfile(settings, localProfile) {
  const s = settings || {};
  const l = localProfile && typeof localProfile === 'object' ? localProfile : {};
  const text = (v) => (typeof v === 'string' ? v.trim() : '');
  return {
    name: text(s.profile_name) || text(l.name),
    student_id: text(s.student_id) || text(l.student_id),
    university: text(s.university),
    programme: text(s.programme),
  };
}

/** The settings keys to PATCH for { name, student_id } (only the keys that are given). */
export function profilePatch(profile) {
  const out = {};
  if (profile && 'name' in profile) out.profile_name = String(profile.name || '').trim();
  if (profile && 'student_id' in profile) out.student_id = String(profile.student_id || '').trim();
  return out;
}
