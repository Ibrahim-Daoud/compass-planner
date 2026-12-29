// api.js: fetch wrapper for the Compass server (same origin, prefix /api).
// - JSON in, JSON out.
// - Every non-GET request carries `X-Compass: 1` (the server rejects writes without it).
// - A server error {"error": "..."} becomes a thrown ApiError with that message.
// - A network failure (server not running) shows one calm toast and throws ApiError(status 0).

import { toast, confirmDialog } from './ui.js';
import { store } from './store.js';

/** The server names the field first ("weight: must be at most 100"). Turn that into a sentence; leave other text alone. */
export function friendlyError(message) {
  const found = /^([a-z][a-z_]*): (.+?)\.?$/.exec(message || '');
  if (!found) return message;
  const [, field, rest] = found;
  const name = field.charAt(0).toUpperCase() + field.slice(1).replace(/_/g, ' ');
  return `${name}${/^(must|is) /.test(rest) ? ' ' : ': '}${rest}.`;
}

/** The server's own words, field name first, for a form that shows the message beside that field. */
export const serverText = (err) => err?.data?.error || err?.message || '';

export class ApiError extends Error {
  constructor(message, { status = 0, data = null, path = '' } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
    this.path = path;
  }
}

let lastNetworkToast = 0;

/** Build "?a=1&b=2" from an object, skipping null/undefined/''. */
export function qs(params) {
  if (!params) return '';
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === '') continue;
    sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : '';
}

/**
 * request(method, path, body?, { params, signal, quiet })
 * path is relative to /api ("/tasks" or "tasks"). quiet suppresses the network toast.
 */
export async function request(method, path, body, opts = {}) {
  const { params, signal, quiet = false } = opts;
  const url = `/api/${String(path).replace(/^\/+/, '').replace(/^api\//, '')}${qs(params)}`;
  const headers = { Accept: 'application/json' };
  const init = { method, headers, signal, cache: 'no-store' };
  if (method !== 'GET' && method !== 'HEAD') headers['X-Compass'] = '1';
  if (body !== undefined) {
    if (typeof Blob !== 'undefined' && body instanceof Blob) {      // a file (restore): sent as it is
      headers['Content-Type'] = 'application/octet-stream';
      init.body = body;
    } else {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch (err) {
    if (err && err.name === 'AbortError') throw err;
    if (!quiet && Date.now() - lastNetworkToast > 8000) {
      lastNetworkToast = Date.now();
      toast('Compass server is not reachable. Start it again with Compass.vbs, then retry.', {
        tone: 'warn', title: 'Offline',
      });
    }
    const e = new ApiError('Compass server is not reachable.', { status: 0, path: url });
    e.handled = true; // the toast above already said it
    throw e;
  }
  const text = await res.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = text; }
  }
  if (!res.ok) {
    const msg = (data && typeof data === 'object' && data.error) ? friendlyError(data.error) : `Request failed (${res.status}).`;
    throw new ApiError(msg, { status: res.status, data, path: url });
  }
  return data;
}

export const api = {
  get: (path, params, opts = {}) => request('GET', path, undefined, { ...opts, params }),
  post: (path, body = {}, opts) => request('POST', path, body, opts),
  put: (path, body = {}, opts) => request('PUT', path, body, opts),
  patch: (path, body = {}, opts) => request('PATCH', path, body, opts),
  del: (path, opts) => request('DELETE', path, undefined, opts),

  // Generic collections: courses events tasks assessments decisions people flashcards opportunities resources
  list: (collection, filters, opts) => request('GET', collection, undefined, { ...opts, params: filters }).then(asList),
  one: (collection, id, opts) => request('GET', `${collection}/${id}`, undefined, opts),
  create: (collection, data, opts) => request('POST', collection, data, opts),
  update: (collection, id, data, opts) => request('PATCH', `${collection}/${id}`, data, opts),
  remove: (collection, id, opts) => removeGuarded(collection, id, opts),
};

/**
 * DELETE that respects the server's attendance guard: deleting a class (event)
 * or a course that has attendance records returns 409, because it would also
 * erase absences. Ask once, then retry with ?force=1. Declining throws a calm
 * ApiError so callers keep the item and show the message.
 */
async function removeGuarded(collection, id, opts) {
  try {
    return await request('DELETE', `${collection}/${id}`, undefined, opts);
  } catch (err) {
    const guarded = err instanceof ApiError && err.status === 409
      && (collection === 'events' || collection === 'courses') && /attendance/i.test(err.message);
    if (!guarded) throw err;
    const ok = await confirmDialog({
      title: collection === 'courses' ? 'Delete this course and its attendance?' : 'Delete this class and its attendance?',
      message: 'Its attendance records go too, so your absence count drops and the attendance warning can disappear. '
        + (collection === 'courses' ? 'Archiving keeps the history instead.' : 'If the time changed, edit the class instead.'),
      confirmLabel: 'Delete anyway',
      danger: true,
    });
    if (!ok) throw new ApiError('Kept. Nothing was deleted.', { status: 409, path: `${collection}/${id}` });
    return request('DELETE', `${collection}/${id}`, undefined, { ...opts, params: { ...(opts && opts.params), force: 1 } });
  }
}

/** Accept either a bare array or {items:[...]} from list endpoints. */
export function asList(data) {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data.items)) return data.items;
  if (data && Array.isArray(data.data)) return data.data;
  return [];
}

/** Refetch courses into the store (emits 'courses'). */
export async function refreshCourses() {
  const list = await api.list('courses');
  store.set('courses', list);
  return list;
}

/** Refetch settings into the store (emits 'settings'). */
export async function refreshSettings() {
  const s = await api.get('settings');
  store.set('settings', s);
  return s;
}

/** PATCH settings with a partial object; updates the store. */
export async function saveSettings(partial) {
  const s = await api.patch('settings', partial);
  const merged = s && typeof s === 'object' && !Array.isArray(s) ? { ...(store.get('settings') || {}), ...s } : { ...(store.get('settings') || {}), ...partial };
  store.set('settings', merged);
  return merged;
}
