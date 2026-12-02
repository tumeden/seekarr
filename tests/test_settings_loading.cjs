const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

async function run(status) {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      id, hidden: false, value: '', checked: false, style: { setProperty() {} },
      setAttribute() {}, addEventListener() {}, append() {}, before() {},
    });
    return elements.get(id);
  }
  const document = {
    getElementById: element,
    createElement: () => ({ setAttribute() {}, addEventListener() {}, append() {} }),
  };
  let rendered = false;
  let requests = 0;
  const context = vm.createContext({
    document, window: {}, console, setTimeout, clearTimeout,
    settingsLoaded: false, settingsBaseline: '',
    populateTimezoneOptions() {}, loadAuthSettings: () => new Promise(() => {}),
    apiFetch: async () => { requests++; return { ok: status === 200, status, json: async () => ({ app: {}, instances: [] }) }; },
    normalizeDateFormat: x => x, normalizeTimeFormat: x => x,
    syncHistoryLimitLabel() {}, fmtBytes: () => '', applySettingsNavigationTarget() {},
    renderSettingsCards: () => { rendered = true; },
    buildSettingsPayload: () => ({}), settingsPayloadFingerprint: () => '', setSettingsDirtyState() {},
  });
  const source = fs.readFileSync('seekarr/ui/js/settings.js', 'utf8');
  const loader = source.slice(source.indexOf('    async function loadSettings()'), source.indexOf('    async function clearMediaCache()'));
  vm.runInContext(loader, context);
  await context.loadSettings();
  return { rendered, requests, loaded: context.settingsLoaded, error: element('settings-load-error').hidden };
}
(async () => {
  assert.deepEqual(await run(200), { rendered: true, requests: 1, loaded: true, error: true });
  assert.deepEqual(await run(503), { rendered: false, requests: 1, loaded: false, error: false });
  console.log('Settings load with stalled password request and failed settings request: passed');
})().catch(err => { console.error(err); process.exitCode = 1; });
