// updatekit.js: pure rules for the "new version" banner (no DOM, node-tested in tests/web/updatekit.test.mjs).

/** Only an https GitHub page may be opened from the banner. */
export function safeReleaseUrl(url) {
  try {
    const u = new URL(String(url || ''));
    return u.protocol === 'https:' && (u.hostname === 'github.com' || u.hostname.endsWith('.github.com')) ? u.href : null;
  } catch {
    return null;
  }
}

/** The banner shows when the server says an update is out, the link is safe, and this version was not dismissed. */
export function bannerFor(info, dismissedVersion) {
  if (!info || info.available !== true || !info.latest) return null;
  const url = safeReleaseUrl(info.url);
  if (!url) return null;
  if (dismissedVersion && dismissedVersion === info.latest) return null;
  return { version: String(info.latest), url, text: `Compass ${info.latest} is available` };
}
