// Pure helpers for Settings > Meals and prayer > Prayer times. No DOM; node-tested in tests/web/prayerkit.test.mjs.
// The server owns the cities, methods and the calculation (GET /api/prayer/options, /api/prayer/preview).

export const CUSTOM = 'custom';

export function cityOptions(cities) {
  return [
    { value: '', label: 'Choose a city…' },
    ...cities.map((c) => ({ value: c.name, label: `${c.name}, ${c.country}` })),
    { value: CUSTOM, label: 'Custom (enter latitude/longitude)' },
  ];
}

export function hasLocation(s) {
  return typeof s.prayer_lat === 'number' && typeof s.prayer_lon === 'number';
}

/** Which entry of the city list the saved settings correspond to. */
export function selectedCity(s, cities) {
  const name = s.prayer_city || '';
  if (name && cities.some((c) => c.name === name)) return name;
  if (hasLocation(s)) return CUSTOM;
  return '';
}

/** The settings to save when the city picker changes. */
export function patchForCity(value, cities, current = {}) {
  if (!value) return { prayer_city: '', prayer_lat: null, prayer_lon: null };
  if (value === CUSTOM) {
    return { prayer_city: 'Custom', prayer_lat: current.prayer_lat ?? null, prayer_lon: current.prayer_lon ?? null };
  }
  const c = cities.find((x) => x.name === value);
  if (!c) return {};
  return { prayer_city: c.name, prayer_lat: c.lat, prayer_lon: c.lon, prayer_method: c.method };
}

export function previewQuery(s, date) {
  return `lat=${s.prayer_lat}&lon=${s.prayer_lon}&method=${s.prayer_method}&asr=${s.prayer_asr}&date=${date}`;
}

export function zoneLine(zone) {
  return `Time zone: ${zone && zone.label ? zone.label : "the computer's"} (from this computer)`;
}

export function timeRows(preview) {
  if (!preview || !Array.isArray(preview.times)) return [];
  return preview.times.map((t) => ({ name: t.name, time: t.time, muted: !t.prayer }));
}
