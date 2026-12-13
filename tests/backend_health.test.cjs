const assert = require('node:assert/strict');
const { test } = require('node:test');
const { createBackendMonitor } = require('../static/spa/backend-health.js');
const healthy = () => ({ ok: true, json: async () => ({ status: 'ok', service: 'jobscout' }) });

test('heartbeat checks actual backend, without cache', async () => {
    let requested;
    const monitor = createBackendMonitor({ fetchFn: async (...args) => { requested = args; return healthy(); } });
    assert.equal(await monitor.check(), true);
    assert.equal(monitor.getState().status, 'online');
    assert.equal(requested[0], '/api/health/live');
    assert.equal(requested[1].cache, 'no-store');
    monitor.stop();
});

test('outage is offline and subsequent heartbeat restores online automatically', async () => {
    let reachable = false;
    const transitions = [];
    const monitor = createBackendMonitor({ interval: 5, timeout: 20,
        fetchFn: async () => { if (!reachable) throw new Error('ECONNREFUSED'); return healthy(); },
        onChange: state => transitions.push(state.status),
    });
    try {
        await monitor.start();
        assert.equal(monitor.getState().status, 'offline');
        reachable = true;
        await new Promise(resolve => setTimeout(resolve, 25));
        assert.equal(monitor.getState().status, 'online');
        assert.deepEqual(transitions, ['offline', 'online']);
    } finally { monitor.stop(); }
});

test('SSE disconnection with healthy backend stays online', async () => {
    const monitor = createBackendMonitor({ fetchFn: async () => healthy() });
    await monitor.check();
    monitor.streamConnected();
    assert.equal(await monitor.streamDisconnected(), true);
    assert.deepEqual(monitor.getState(), { status: 'online', stream: 'disconnected' });
    monitor.progressConfirmed();
    assert.deepEqual(monitor.getState(), { status: 'online', stream: 'polling' });
    monitor.stop();
});

test('SSE failure and failed independent heartbeat indicate backend offline', async () => {
    const monitor = createBackendMonitor({ fetchFn: async () => { throw new Error('network error'); } });
    assert.equal(await monitor.streamDisconnected(), false);
    assert.equal(monitor.getState().status, 'offline');
    monitor.stop();
});

test('hanging heartbeat is bounded and aborted; late success cannot undo offline', async () => {
    let resolveFetch, signal;
    const monitor = createBackendMonitor({ timeout: 10, fetchFn: (_, options) => {
        signal = options.signal;
        return new Promise(resolve => { resolveFetch = resolve; });
    } });
    assert.equal(await monitor.check(), false);
    assert.equal(signal.aborted, true);
    assert.equal(monitor.getState().status, 'offline');
    resolveFetch(healthy());
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(monitor.getState().status, 'offline');
    monitor.stop();
});

test('bad HTTP, proxy HTML and invalid heartbeat do not show online', async () => {
    for (const response of [
        { ok: false, json: async () => ({ status: 'ok', service: 'jobscout' }) },
        { ok: true, json: async () => { throw new Error('Unexpected HTML'); } },
        { ok: true, json: async () => ({ status: 'ok', service: 'other-server' }) },
    ]) {
        const monitor = createBackendMonitor({ fetchFn: async () => response });
        assert.equal(await monitor.check(), false);
        monitor.stop();
    }
});

test('checks coalesce, and network offline invalidates older in-flight success', async () => {
    let resolveFetch;
    let calls = 0;
    const monitor = createBackendMonitor({ fetchFn: () => {
        calls++;
        return new Promise(resolve => { resolveFetch = resolve; });
    } });
    const pending = monitor.check();
    assert.equal(monitor.check(), pending);
    await new Promise(resolve => setImmediate(resolve));
    monitor.offline();
    resolveFetch(healthy());
    await pending;
    assert.equal(calls, 1);
    assert.equal(monitor.getState().status, 'offline');
    monitor.stop();
});

test('UI warning distinguishes SSE failure, clears on reconnect, and leaves progress unconfirmed', async () => {
    const vm = require('node:vm');
    const fs = require('node:fs');
    const nodes = new Map();
    const getNode = id => {
        if (!nodes.has(id)) nodes.set(id, { textContent: '', hidden: true, dataset: {}, style: {}, querySelector: selector => getNode(id + selector) });
        return nodes.get(id);
    };
    const listeners = new Map();
    const document = { body: { dataset: {} }, getElementById: getNode, addEventListener() {} };
    const window = { document, fetch: async () => healthy(), addEventListener(type, fn) { listeners.set(type, fn); }, dispatchEvent(event) { listeners.get(event.type)?.(event); } };
    const CustomEvent = class { constructor(type, options) { this.type = type; this.detail = options.detail; } };
    vm.runInNewContext(fs.readFileSync(require.resolve('../static/spa/backend-health.js'), 'utf8'),
        { window, document, CustomEvent, AbortController, setTimeout, clearTimeout });
    const monitor = window.JobScoutBackend;
    try {
        await monitor.check();
        assert.equal(getNode('backend-connection-warning').hidden, true);
        await monitor.streamDisconnected();
        assert.equal(getNode('backend-connection-heading').textContent, 'Live updates disconnected');
        assert.equal(document.body.dataset.backendStatus, 'online');
        monitor.offline();
        assert.equal(getNode('backend-connection-warning').hidden, false);
        assert.equal(getNode('backend-connection-heading').textContent, 'Backend Offline');
        assert.equal(document.body.dataset.backendProgress, 'unconfirmed');
        monitor.streamIdle();
        listeners.get('online')();
        await monitor.check();
        assert.equal(getNode('backend-connection-warning').hidden, true);
        assert.equal(getNode('system-status-indicator.status-label').textContent, 'Online');
        assert.equal(document.body.dataset.backendProgress, 'unconfirmed', 'reconnection must not claim old progress is current');
        monitor.progressConfirmed();
        assert.equal(document.body.dataset.backendProgress, 'confirmed');
    } finally { monitor.stop(); }
});
