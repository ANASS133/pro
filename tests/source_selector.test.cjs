const assert = require('node:assert/strict');
const { normalizeSelection, STORAGE_KEY } = require('../static/spa/source-selector.js');
const ids = ['google_maps', 'linkedin', 'arbeitsagentur', 'arbeitsagentur_scraper', 'ausbildung_de', 'azubiyo', 'aubi_plus', 'ihk'];
const definitions = Object.fromEntries(ids.map(id => [id, { label: id, kind: 'Published vacancies', ready: true, health: { state: 'unchecked' }, readiness: 'Installed', limit: 100, concurrency: 1, publication: true, interval: [1, 60, 1] }]));
const defaults = Object.fromEntries(ids.map(id => [id, { limit: 20, concurrency: 1, publication_days: null, interval: 1, timeout: 60 }]));
for (let mask = 0; mask < (1 << ids.length); mask++) {
  const selected = ids.filter((_, i) => mask & (1 << i));
  assert.deepEqual(normalizeSelection([...selected, ...selected, 'invalid'], definitions), selected);
}
const nodes = new Map();
function node(id) {
  if (!nodes.has(id)) nodes.set(id, { value: '', innerHTML: '', textContent: '', style: {}, listeners: {}, addEventListener(type, listener) { this.listeners[type] = listener; } });
  return nodes.get(id);
}
global.document = { getElementById: node, querySelectorAll: () => [], addEventListener() {} };
const storage = new Map();
global.localStorage = { getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value) };
global.location = { href: 'http://localhost/' };
const presets = { all: ids, job_portals: ids.filter(id => id !== 'google_maps'), google_maps: ['google_maps'], linkedin: ['linkedin'], none: [] };
global.fetch = async () => ({ ok: true, json: async () => ({ success: true, sources: definitions, defaults, presets }) });
(async () => {
  storage.set(STORAGE_KEY, JSON.stringify({ sources: ['linkedin', 'ihk'], settings: { linkedin: { limit: 7 } }, execution_mode: 'sequential' }));
  const selector = global.createSourceSelector({ onChange() {}, onProgress() {}, onResults() {} });
  await selector.ready;
  assert.deepEqual(selector.selected(), ['linkedin', 'ihk']);
  assert.equal(selector.settings().linkedin.limit, 7);
  assert.equal(selector.execution(), 'sequential');
  for (const [preset, expected] of Object.entries(presets)) {
    selector.applyPreset(preset);
    assert.deepEqual(selector.selected(), expected);
    assert.deepEqual(JSON.parse(storage.get(STORAGE_KEY)).sources, expected);
  }
  assert.equal(selector.selected().length, 0, 'Clear All must remain empty');
  assert.match(node('source-selector').innerHTML, /data-select-source="linkedin"/);
  console.log(`${1 << ids.length} source combinations, all presets and local settings persistence passed`);
})().catch(error => { console.error(error); process.exitCode = 1; });
