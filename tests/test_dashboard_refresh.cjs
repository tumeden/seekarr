const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const cards = { innerHTML: '', setAttribute() {}, querySelectorAll(selector) { return selector.includes('[open]') ? [{ dataset: { instanceKey: 'radarr:1' } }] : []; } };
const actions = { innerHTML: '' };
const response = { config: { app: {}, instances: [{ app: 'radarr', instance_id: 1, instance_name: 'Movies', enabled: true, arr_url: 'http://example.test', api_key_set: true, rate_cap: 10, rate_window_minutes: 60, interval_minutes: 30, item_retry_hours: 24 }] }, recent_actions: [] };
const context = { document: { activeElement: null, getElementById(id) { return id === 'instance-cards' ? cards : id === 'recent-actions' ? actions : null; } }, apiFetch: async () => ({ status: 200, json: async () => response }), statusData: null, activeTimeZone: '', activeDateFormat: '', activeClockFormat: '', normalizeDateFormat: x => x, normalizeTimeFormat: x => x, updateRunStatusPill() {}, fmtCountdown: () => '', safe: value => String(value ?? ''), normalizeExternalUrl: value => value, getTimeZoneLabel: () => 'local', fmtTime: () => '', renderHistorySection() {}, lastRecentActionsRenderKey: '', settleActionCoverPaint() {}, hydrateActionMediaRows() {}, tickCountdowns() {} };
vm.createContext(context);
vm.runInContext(fs.readFileSync('seekarr/ui/js/refresh.js', 'utf8'), context);
context.refresh().then(() => {
  assert.match(cards.innerHTML, /<details class="ic-details" data-instance-key="radarr:1" open>/);
  assert.match(cards.innerHTML, /<summary>Details<\/summary>/);
  assert.match(cards.innerHTML, /data-force-app="radarr"/);
  assert.match(cards.innerHTML, /<dt>Last Sync<\/dt>/);
  console.log('Dashboard details remain open after refresh.');
}).catch(error => { console.error(error); process.exitCode = 1; });
