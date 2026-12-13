(function (root) {
    "use strict";
    function createBackendMonitor({ fetchFn, onChange = () => {}, interval = 2000, timeout = 2000 } = {}) {
        fetchFn = fetchFn || root.fetch.bind(root);
        let state = { status: "checking", stream: "idle" };
        let active = null, timer = null, generation = 0, stopped = true;
        function update(changes) {
            const next = { ...state, ...changes };
            if (next.status === state.status && next.stream === state.stream) return;
            state = next;
            onChange({ ...state });
        }
        function schedule() {
            clearTimeout(timer);
            if (!stopped) timer = setTimeout(check, interval);
        }
        function check() {
            if (active) return active.promise;
            const version = ++generation;
            const controller = new AbortController();
            let deadline;
            const probe = Promise.resolve().then(async () => {
                const response = await fetchFn("/api/health/live", {
                    cache: "no-store", credentials: "same-origin", signal: controller.signal,
                });
                if (!response.ok) throw new Error("Heartbeat failed");
                const data = await response.json();
                if (data.status !== "ok" || data.service !== "jobscout") throw new Error("Invalid heartbeat");
                return true;
            });
            const limit = new Promise((_, reject) => {
                deadline = setTimeout(() => { controller.abort(); reject(new Error("Heartbeat timed out")); }, timeout);
            });
            const promise = Promise.race([probe, limit]).then(() => {
                if (version === generation) update({ status: "online" });
                return version === generation;
            }).catch(() => {
                if (version === generation) update({ status: "offline" });
                return false;
            }).finally(() => {
                clearTimeout(deadline);
                if (active?.version === version) { active = null; schedule(); }
            });
            active = { promise, controller, version };
            return promise;
        }
        return {
            check,
            getState: () => ({ ...state }),
            start() { stopped = false; return check(); },
            stop() { stopped = true; clearTimeout(timer); generation++; active?.controller.abort(); active = null; },
            offline() {
                generation++; active?.controller.abort(); active = null;
                update({ status: "offline" }); schedule();
            },
            streamConnected() { update({ stream: "connected" }); },
            streamDisconnected() { update({ stream: "disconnected" }); return check(); },
            streamIdle() { update({ stream: "idle" }); },
            progressConfirmed() {
                if (state.status === "online" && state.stream === "disconnected") update({ stream: "polling" });
            },
        };
    }
    if (typeof module !== "undefined") module.exports = { createBackendMonitor };
    if (!root.document) return;

    const banner = document.getElementById("backend-connection-warning");
    const heading = document.getElementById("backend-connection-heading");
    const message = document.getElementById("backend-connection-message");
    const indicator = document.getElementById("system-status-indicator");
    let previous = "checking";
    function render(state) {
        document.body.dataset.backendStatus = state.status;
        if (state.status === "offline") document.body.dataset.backendProgress = "unconfirmed";
        const offline = state.status === "offline";
        const disconnected = state.status === "online" && state.stream === "disconnected";
        if (banner) {
            banner.hidden = !offline && !disconnected;
            banner.dataset.severity = offline ? "offline" : "stream";
        }
        if (heading) heading.textContent = offline ? "Backend Offline" : "Live updates disconnected";
        if (message) message.textContent = offline
            ? "The backend is unreachable. Search progress cannot be confirmed. Reconnecting automatically…"
            : "The backend is online, but the SSE connection was interrupted. Displayed search progress may be stale.";
        if (indicator) {
            const dot = indicator.querySelector(".status-dot");
            const label = indicator.querySelector(".status-label");
            if (dot) dot.style.background = offline ? "#ef4444" : state.status === "online" ? "#10b981" : "#f59e0b";
            if (label) label.textContent = offline ? "Backend Offline" : state.status === "online" ? "Online" : "Checking backend…";
        }
        root.dispatchEvent(new CustomEvent("jobscout:backend-status", { detail: { ...state, previous } }));
        previous = state.status;
    }
    const monitor = createBackendMonitor({ onChange: render });
    const confirm = monitor.progressConfirmed;
    monitor.progressConfirmed = () => {
        if (monitor.getState().status === "online") document.body.dataset.backendProgress = "confirmed";
        confirm();
    };
    root.JobScoutBackend = monitor;
    render(monitor.getState());
    monitor.start();
    root.addEventListener("offline", () => monitor.offline());
    root.addEventListener("online", () => monitor.check());
    root.addEventListener("focus", () => monitor.check());
    document.addEventListener("visibilitychange", () => { if (!document.hidden) monitor.check(); });
    root.addEventListener("pagehide", () => monitor.stop());
    root.addEventListener("pageshow", () => monitor.start());
})(typeof window === "undefined" ? globalThis : window);
