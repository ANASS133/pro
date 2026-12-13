(function (root) {
    "use strict";
    const STORAGE_KEY = "jobscout.sources.v2";
    function normalizeSelection(ids, definitions) {
        return [...new Set(Array.isArray(ids) ? ids : [])].filter(id => Object.hasOwn(definitions, id));
    }
    function resolveInitialSelection(saved, definitions, presets) {
        if (saved && Array.isArray(saved.sources)) {
            return normalizeSelection(saved.sources, definitions);
        }
        const portalCandidates = Array.isArray(presets?.job_portals)
            ? presets.job_portals
            : Object.keys(definitions).filter(id => id !== "google_maps");
        return normalizeSelection(portalCandidates, definitions).filter(id => Boolean(definitions[id]?.ready));
    }
    if (typeof module !== "undefined") module.exports = { normalizeSelection, resolveInitialSelection, STORAGE_KEY };
    root.createSourceSelector = function ({ onChange, onProgress, onResults }) {
        const container = document.getElementById("source-selector");
        let definitions = {}, defaults = {}, presets = {}, selection = [], settings = {}, execution = "parallel";
        let runId = "", runSelection = null, timer = null, renderedVersion = "";
        let saved = {};
        try { saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || localStorage.getItem("jobscout.sources.v1") || "{}"); } catch (_) {}
        const escape = value => String(value).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
        async function api(url, options) {
            const response = await fetch(url, options);
            const data = await response.json();
            if (!response.ok || data.success === false) throw new Error(data.message || "Source request failed");
            return data;
        }
        function remember() {
            try { localStorage.setItem(STORAGE_KEY, JSON.stringify({ sources: selection, settings, execution_mode: execution })); } catch (_) {}
        }
        function notify() {
            remember();
            const hidden = document.getElementById("search_source_1");
            if (hidden) hidden.value = "custom";
            if (onChange) onChange(selection);
            if (!runSelection) monitor(selection);
        }
        function field(id, key, title, value, minimum, maximum, step = 1, placeholder = "") {
            const maxAttr = maximum !== null && maximum !== undefined ? ` max="${maximum}"` : "";
            const valAttr = value !== null && value !== undefined ? ` value="${value}"` : ` value=""`;
            const phAttr = placeholder ? ` placeholder="${escape(placeholder)}"` : "";
            return `<label>${title}<input type="number" data-setting="${key}" data-source="${id}"${valAttr} min="${minimum}"${maxAttr} step="${step}"${phAttr}></label>`;
        }
        function limitControl(id, config) {
            const isUnlimited = config.limit === null || config.limit === undefined || config.limit === "";
            return `<label>Results<select data-limit-mode="${id}">
                    <option value="all" ${isUnlimited ? "selected" : ""}>All Available Results (No Local Limit)</option>
                    <option value="custom" ${!isUnlimited ? "selected" : ""}>Custom limit</option>
                </select></label>
                ${!isUnlimited ? field(id, "limit", "Custom limit", config.limit, 1, null, 1, "e.g. 200") : ""}`;
        }
        function render() {
            if (!container) return;
            container.innerHTML = Object.entries(definitions).map(([id, d]) => {
                const config = settings[id];
                const checked = selection.includes(id);
                const health = d.health || {};
                const rawStatus = !d.ready ? "blocked" : (!health.state || health.state === "cancelled" ? "unchecked" : health.state);
                const status = ({ unchecked: "Not checked", unverified: "Unverified", search_succeeded: "Search succeeded", search_partial: "Partial results", limited: "Rate limited", blocked: "Unavailable" })[rawStatus] || rawStatus;
                const healthClass = !d.ready || ["blocked", "denied", "unreachable", "failed"].includes(rawStatus) ? "is-blocked" : ["unchecked", "unverified"].includes(rawStatus) ? "is-unknown" : "";
                const limitNote = d.source_limit_note || "Only supported controls are shown. Cancellation waits for in-flight requests to stop.";
                return `<article class="source-choice ${checked ? "is-selected" : ""}">
                    <label class="source-choice-heading"><input type="checkbox" data-select-source="${id}" ${checked ? "checked" : ""}>
                        <span><strong>${escape(d.label)}</strong><small>${escape(d.kind)}</small></span>
                        <span class="source-health ${healthClass}" title="${escape(d.readiness + "; " + (health.message || "") + (health.checked_at ? "; checked " + new Date(health.checked_at * 1000).toLocaleString() : ""))}">${escape(status)}</span></label>
                    <small class="source-readiness">${escape(d.readiness)}</small>
                    <details ${checked ? "" : "hidden"}><summary>Source settings</summary><div class="source-settings-grid">
                    ${limitControl(id, config)}
                    ${d.concurrency > 1 ? field(id, "concurrency", "Concurrency", config.concurrency, 1, d.concurrency) : ""}
                    ${d.publication ? `<label>Publication<select data-setting="publication_days" data-source="${id}">${[[null, "All dates"], [1, "24 hours"], [7, "7 days"], [14, "14 days"], [30, "30 days"], [100, "100 days"]].map(([v, label]) => `<option value="${v === null ? "" : v}" ${config.publication_days === v ? "selected" : ""}>${label}</option>`).join("")}</select></label>` : ""}
                    ${d.interval ? field(id, "interval", "Request interval (s)", config.interval, d.interval[0], d.interval[1], .5) : ""}
                    ${!["google_maps", "linkedin"].includes(id) ? field(id, "request_timeout", "Request timeout (s)", config.request_timeout ?? 30, 5, 180) : ""}
                    ${field(id, "inactivity_timeout", "Inactivity timeout (s)", config.inactivity_timeout ?? config.timeout ?? 120, 15, 1800)}
                    </div><small>${escape(limitNote)}</small></details></article>`;
            }).join("");
            const count = document.getElementById("source-selection-count");
            if (count) count.textContent = `${selection.length} selected`;
        }
        function monitor(ids) {
            document.querySelectorAll("[data-portal-card]").forEach(card => {
                const id = card.dataset.portalCard;
                card.style.display = ids.includes(id) ? "" : "none";
                if (!card.querySelector("[data-source-action]")) {
                    const controls = document.createElement("div");
                    controls.className = "source-run-actions";
                    for (const action of ["cancel", "retry"]) {
                        const button = document.createElement("button");
                        button.type = "button"; button.dataset.sourceAction = action; button.dataset.sourceId = id;
                        button.textContent = action === "cancel" ? "Cancel source" : "Retry";
                        button.disabled = true; controls.appendChild(button);
                    }
                    card.appendChild(controls);
                }
            });
            const maps = document.getElementById("mon_gmaps_monitor");
            if (maps && !ids.includes("google_maps")) maps.style.display = "none";
        }
        function updateProgress(data) {
            if (data.search_run_id && data.search_run_id !== runId) return;
            if (!data.selected_sources) return;
            runSelection = data.selected_sources;
            monitor(runSelection);
            Object.entries(data.portals || {}).forEach(([id, p]) => {
                document.querySelectorAll(`[data-source-id="${id}"]`).forEach(button => {
                    button.disabled = button.dataset.sourceAction === "cancel"
                        ? !["pending", "running"].includes(p.state)
                        : p.in_flight || !["failed", "cancelled", "timeout", "blocked"].includes(p.state);
                });
            });
        }
        async function poll() {
            clearTimeout(timer);
            if (!runId) return;
            const requestedRunId = runId;
            try {
                const data = await api(`/api/search/runs/${encodeURIComponent(requestedRunId)}/sources`);
                if (runId !== requestedRunId || data.search_run_id !== requestedRunId) return;
                updateProgress(data);
                onProgress(data);
                const version = JSON.stringify(Object.values(data.portals).map(p => [p.attempt, p.state, p.accepted]));
                if (data.status === "complete" && version !== renderedVersion) {
                    renderedVersion = version;
                    onResults({ ...data, total: data.jobs.length, audit: { dashboard: data } });
                }
                if (data.status !== "complete") timer = setTimeout(poll, 2000);
            } catch (e) {
                const status = document.getElementById("source-selector-status");
                if (status) status.textContent = e.message;
            }
        }
        if (container) container.addEventListener("change", event => {
            const input = event.target;
            if (input.dataset.selectSource) {
                const id = input.dataset.selectSource;
                selection = input.checked ? [...selection, id] : selection.filter(k => k !== id);
                render(); notify();
            } else if (input.dataset.limitMode) {
                const id = input.dataset.limitMode;
                settings[id].limit = input.value === "custom" ? 100 : null;
                render(); notify();
            } else if (input.dataset.setting) {
                if (!input.checkValidity()) { input.reportValidity(); return; }
                const key = input.dataset.setting;
                const val = input.value === "" ? null : Number(input.value);
                settings[input.dataset.source][key] = val;
                if (key === "inactivity_timeout") {
                    settings[input.dataset.source].timeout = val;
                }
                notify();
            }
        });
        document.querySelectorAll("[data-source-preset]").forEach(button => button.addEventListener("click", () => {
            selection = [...(presets[button.dataset.sourcePreset] || [])]; render(); notify();
        }));
        const modeInput = document.getElementById("source-execution-mode");
        if (modeInput) modeInput.addEventListener("change", () => { execution = modeInput.value; notify(); });
        document.addEventListener("click", async event => {
            const button = event.target.closest("[data-source-action]");
            if (!button || !runId || button.disabled) return;
            button.disabled = true;
            try {
                await api(`/api/search/runs/${encodeURIComponent(runId)}/sources/${button.dataset.sourceId}/${button.dataset.sourceAction}`, { method: "POST" });
                poll();
            } catch (e) { document.getElementById("source-selector-status").textContent = e.message; }
        });
        const check = document.getElementById("source-check-availability");
        if (check) check.addEventListener("click", async () => {
            check.disabled = true;
            try {
                const data = await api("/api/search/sources/check", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sources: selection }) });
                definitions = data.sources; render();
            } catch (e) { document.getElementById("source-selector-status").textContent = e.message; }
            finally { check.disabled = false; }
        });
        const ready = api("/api/search/sources").then(data => {
            definitions = data.sources; defaults = data.defaults; presets = data.presets;
            selection = resolveInitialSelection(saved, definitions, presets);
            settings = Object.fromEntries(Object.keys(definitions).map(id => [id, { ...defaults[id], ...(saved.settings?.[id] || {}) }]));
            execution = ["parallel", "sequential"].includes(saved.execution_mode) ? saved.execution_mode : "parallel";
            if (modeInput) modeInput.value = execution;
            const requested = new URL(location.href).searchParams.get("source");
            if (Object.hasOwn(presets, requested)) selection = [...presets[requested]];
            render(); notify();
            document.getElementById("source-selector-status").textContent = "Default: All Available Results (No Local Limit). Source-imposed ceilings or rate limits are reported per run.";
        }).catch(error => { document.getElementById("source-selector-status").textContent = error.message; throw error; });
        return { ready, selected: () => selection.slice(), settings: () => structuredClone(settings), execution: () => execution,
            applyPreset(name) { if (presets[name]) { selection = [...presets[name]]; render(); notify(); } },
            setRun(id, ids) { clearTimeout(timer); runId = id; runSelection = ids; renderedVersion = ""; monitor(ids); },
            updateProgress,
            async recover(id) {
                if (id !== runId) return null;
                let response = await fetch(`/api/search/runs/${encodeURIComponent(id)}/sources`);
                if (id !== runId) return null;
                if (response.status === 404) return null;
                let data = await response.json();
                if (id !== runId || data.search_run_id !== id) return null;
                while (data.status !== "complete") {
                    onProgress(data);
                    await new Promise(resolve => setTimeout(resolve, 2000));
                    if (id !== runId) return null;
                    data = await api(`/api/search/runs/${encodeURIComponent(id)}/sources`);
                    if (id !== runId || data.search_run_id !== id) return null;
                }
                return { ...data, status: "success", total: data.jobs.length, audit: { dashboard: data } };
            }, poll };
    };
})(typeof window === "undefined" ? globalThis : window);
