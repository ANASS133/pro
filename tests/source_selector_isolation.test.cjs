const assert = require('node:assert/strict');
require('../static/spa/source-selector.js');
const nodes = new Map();
function node(id) {
  if (!nodes.has(id)) nodes.set(id, { value: '', innerHTML: '', textContent: '', style: {}, addEventListener() {} });
  return nodes.get(id);
}
global.document = { getElementById: node, querySelectorAll: () => [], addEventListener() {} };
global.localStorage = { getItem: () => null, setItem() {} };
global.location = { href: 'http://localhost/' };
const response = data => ({ ok: true, status: 200, json: async () => data });
const definition = { label: 'IHK', ready: true, health: {}, concurrency: 1 };
const progress = [], results = [];
let releaseOldPoll;
global.fetch = async url => {
  if (url === '/api/search/sources') return response({ sources: { ihk: definition }, defaults: { ihk: {} }, presets: {} });
  if (url.includes('/old/')) return new Promise(resolve => { releaseOldPoll = resolve; });
  return response({ success: true, search_run_id: 'new', status: 'complete', portals: {}, selected_sources: ['ihk'], jobs: [{ company: 'New employer' }] });
};
(async () => {
  const selector = global.createSourceSelector({ onChange() {}, onProgress: d => progress.push(d), onResults: d => results.push(d) });
  await selector.ready;
  selector.setRun('old', ['ihk']);
  const oldPoll = selector.poll();
  selector.setRun('new', ['ihk']);
  releaseOldPoll(response({ search_run_id: 'old', status: 'complete', portals: {}, selected_sources: ['ihk'], jobs: [{ company: 'Old employer' }] }));
  await oldPoll;
  assert.equal(progress.length, 0, 'A late response must not update the new run');
  assert.equal(results.length, 0, 'A late response must not replace the new dataset');
  assert.equal(await selector.recover('old'), null, 'Recovery cannot revive a previous run');
  await selector.poll();
  assert.deepEqual(results[0].jobs, [{ company: 'New employer' }]);
  assert.equal(progress[0].search_run_id, 'new');
  console.log('Late source responses and recovery remain isolated to the current run');
})().catch(error => { console.error(error); process.exitCode = 1; });
