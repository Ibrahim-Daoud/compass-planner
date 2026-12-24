import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as P from '../../web/js/prayerkit.js';

const CITIES = [
  { name: 'Riyadh', country: 'Saudi Arabia', lat: 24.7136, lon: 46.6753, method: 'umm_al_qura' },
  { name: 'London', country: 'United Kingdom', lat: 51.5074, lon: -0.1278, method: 'mwl' },
];

test('cityOptions lists a placeholder, the cities and Custom', () => {
  const opts = P.cityOptions(CITIES);
  assert.deepEqual(opts[0], { value: '', label: 'Choose a city…' });
  assert.deepEqual(opts[1], { value: 'Riyadh', label: 'Riyadh, Saudi Arabia' });
  assert.deepEqual(opts[opts.length - 1], { value: P.CUSTOM, label: 'Custom (enter latitude/longitude)' });
});

test('selectedCity: saved city, custom, or none', () => {
  assert.equal(P.selectedCity({ prayer_city: 'London' }, CITIES), 'London');
  assert.equal(P.selectedCity({ prayer_city: 'Atlantis', prayer_lat: 1, prayer_lon: 2 }, CITIES), P.CUSTOM);
  assert.equal(P.selectedCity({ prayer_city: 'Custom', prayer_lat: 1, prayer_lon: 2 }, CITIES), P.CUSTOM);
  assert.equal(P.selectedCity({ prayer_city: '', prayer_lat: null, prayer_lon: null }, CITIES), '');
});

test('patchForCity sets coordinates and the default method; custom keeps the numbers', () => {
  assert.deepEqual(P.patchForCity('Riyadh', CITIES), { prayer_city: 'Riyadh', prayer_lat: 24.7136, prayer_lon: 46.6753, prayer_method: 'umm_al_qura' });
  assert.deepEqual(P.patchForCity(P.CUSTOM, CITIES, { prayer_lat: 5, prayer_lon: 6 }), { prayer_city: 'Custom', prayer_lat: 5, prayer_lon: 6 });
  assert.deepEqual(P.patchForCity('', CITIES), { prayer_city: '', prayer_lat: null, prayer_lon: null });
});

test('hasLocation needs both numbers', () => {
  assert.equal(P.hasLocation({ prayer_lat: 1, prayer_lon: 2 }), true);
  assert.equal(P.hasLocation({ prayer_lat: 0, prayer_lon: 0 }), true);
  assert.equal(P.hasLocation({ prayer_lat: null, prayer_lon: 2 }), false);
  assert.equal(P.hasLocation({}), false);
});

test('previewQuery builds the query string from the settings', () => {
  assert.equal(P.previewQuery({ prayer_lat: 51.5, prayer_lon: -0.12, prayer_method: 'mwl', prayer_asr: 'hanafi' }, '2026-11-18'),
    'lat=51.5&lon=-0.12&method=mwl&asr=hanafi&date=2026-11-18');
});

test('zoneLine names where the zone comes from', () => {
  assert.equal(P.zoneLine({ label: 'UTC+03:00 (Arab Standard Time)' }), 'Time zone: UTC+03:00 (Arab Standard Time) (from this computer)');
  assert.equal(P.zoneLine(null), 'Time zone: the computer\'s (from this computer)');
});

test('timeRows marks the five prayers and the sunrise', () => {
  const rows = P.timeRows({ times: [{ name: 'Fajr', time: '04:33', prayer: true }, { name: 'Sunrise', time: '05:52', prayer: false }] });
  assert.deepEqual(rows, [{ name: 'Fajr', time: '04:33', muted: false }, { name: 'Sunrise', time: '05:52', muted: true }]);
  assert.deepEqual(P.timeRows(null), []);
});
