(function () {
    const sections = window.SPASections || {};

    sections.createAusbildungenSection = function createAusbildungenSection() {
        const filesRoot = document.getElementById("ausbildungen-files");
        const emptyState = document.getElementById("ausbildungen-empty");
        const statusNode = document.getElementById("ausbildungen-status");

        // Enhanced elements
        const statTotalFiles = document.getElementById("ab-stat-total-files");
        const statScraped = document.getElementById("ab-stat-scraped");
        const statNotScraped = document.getElementById("ab-stat-not-scraped");
        const statTotalRows = document.getElementById("ab-stat-total-rows");
        const statTotalSize = document.getElementById("ab-stat-total-size");
        const catalogProgressFill = document.getElementById("ab-progress-bar-fill");
        const searchInput = document.getElementById("ausbildung-search-input");
        const searchClearBtn = document.getElementById("ausbildung-search-clear");
        const statusPillsRoot = document.getElementById("ab-status-pills");
        const topicChipsRoot = document.getElementById("ab-topic-chips");
        const sortSelect = document.getElementById("ab-sort-select");
        const viewGridBtn = document.getElementById("ab-view-grid");
        const viewTableBtn = document.getElementById("ab-view-table");

        const batchBar = document.getElementById("ab-batch-bar");
        const batchSelectedCount = document.getElementById("ab-batch-selected-count");
        const batchRowsPreview = document.getElementById("ab-batch-rows-preview");
        const deleteSourcesCheckbox = document.getElementById("ab-delete-sources-checkbox");
        const btnBatchMerge = document.getElementById("btn-batch-merge");
        const btnClearSelection = document.getElementById("btn-clear-selection");

        // Preview Modal elements
        const previewModal = document.getElementById("ausbildung-preview-modal");
        const modalDialog = document.getElementById("ab-modal-dialog");
        const previewTitle = document.getElementById("ab-preview-title");
        const previewFilename = document.getElementById("ab-preview-filename");
        const previewStats = document.getElementById("ab-preview-stats");
        const previewColCount = document.getElementById("ab-preview-col-count");
        const previewMaximizeBtn = document.getElementById("ab-preview-maximize-btn");
        const maximizeLabel = document.getElementById("ab-maximize-label");
        const previewDownloadBtn = document.getElementById("ab-preview-download-btn");
        const previewCloseBtn = document.getElementById("ab-preview-close-btn");
        const previewFooterClose = document.getElementById("ab-preview-footer-close");
        const previewSearch = document.getElementById("ab-preview-search");
        const previewCounter = document.getElementById("ab-preview-counter");
        const previewThead = document.getElementById("ab-preview-thead");
        const previewTbody = document.getElementById("ab-preview-tbody");
        const colModeAllBtn = document.getElementById("ab-col-mode-all");
        const colModeCompactBtn = document.getElementById("ab-col-mode-compact");
        const colDropdownBtn = document.getElementById("ab-col-dropdown-btn");
        const colDropdownMenu = document.getElementById("ab-col-dropdown-menu");
        const colCheckboxList = document.getElementById("ab-col-checkbox-list");
        const colSelectAllBtn = document.getElementById("ab-col-select-all");
        const colSelectResetBtn = document.getElementById("ab-col-select-reset");

        if (!filesRoot || !emptyState || !statusNode) {
            return {
                show() {},
                hide() {},
            };
        }

        const escapeHtml = window.SPAUtils.escapeHtml;
        const fetchJson = window.SPAUtils.fetchJson;
        const baForm = document.getElementById("ba-discovery-form");
        let baJobId = localStorage.getItem("jobscout.bundesapi.job") || "";
        let baTimer = null;
        async function baPoll() {
            if (!baJobId) return;
            const requestedJobId = baJobId;
            try {
                const data = await fetchJson(`/api/bundesapi/jobs/${encodeURIComponent(requestedJobId)}`);
                if (baJobId !== requestedJobId) return;
                if (!data.success) throw new Error(data.message);
                const j = data.job;
                const displayState = j.cancellation_requested && j.status === "running" ? "cancelling" : j.status;
                document.getElementById("ba-progress").textContent = `${displayState} · ${j.phase || "discovery"}: ${j.result_count} listings saved, ${j.details_completed || 0} details processed, ${j.scanned} scanned, ${j.duplicates} duplicates. ${j.enrichment_deferred ? "Contact enrichment is a separate step." : ""} ${j.last_error || ""}`;
                let preview = document.getElementById("ba-live-results");
                if (!preview) {
                    preview = document.createElement("div");
                    preview.id = "ba-live-results";
                    document.getElementById("ba-progress").insertAdjacentElement("afterend", preview);
                }
                if (j.result_count) {
                    const page = await fetchJson(`/api/bundesapi/jobs/${encodeURIComponent(requestedJobId)}/results?limit=25`);
                    if (baJobId !== requestedJobId) return;
                    preview.innerHTML = page.results.map(row => `<div><strong>${escapeHtml(row.title || "")}</strong> — ${escapeHtml(row.company || "")} · ${escapeHtml(row.city || "")} <small>${row.detail_status === "pending" ? "Details pending" : "Saved"}</small></div>`).join("");
                } else preview.innerHTML = "";
                document.getElementById("ba-cancel").disabled = j.status !== "running" || j.cancellation_requested;
                document.getElementById("ba-resume").disabled = !["cancelled", "failed", "interrupted"].includes(j.status);
                const enrichButton = document.getElementById("ba-enrich");
                if (enrichButton) enrichButton.disabled = !j.result_count || !["completed", "limited"].includes(j.status) || j.enrichment_deferred === false;
                if (j.metrics?.enrichment_needs_employer_discovery) document.getElementById("ba-progress").textContent += ` ${j.metrics.enrichment_needs_employer_discovery} listings need employer website discovery through Find Emails.`;
                const link = document.getElementById("ba-download");
                link.hidden = !j.result_count;
                link.href = `/api/bundesapi/jobs/${encodeURIComponent(baJobId)}/results?format=xlsx`;
                if (j.status === "running") baTimer = setTimeout(baPoll, 2000);
            } catch (e) {
                document.getElementById("ba-progress").textContent = e.message;
            }
        }
        async function baAction(action) {
            try {
                const data = await fetchJson(`/api/bundesapi/jobs/${encodeURIComponent(baJobId)}/${action}`, { method: "POST" });
                if (!data.success) throw new Error(data.message);
                clearTimeout(baTimer);
                await baPoll();
            } catch (e) {
                document.getElementById("ba-progress").textContent = e.message;
            }
        }
        if (baForm) {
            document.getElementById("ba-cancel").addEventListener("click", () => baAction("cancel"));
            document.getElementById("ba-resume").addEventListener("click", () => baAction("resume"));
            document.getElementById("ba-enrich")?.addEventListener("click", () => baAction("enrich"));
            document.getElementById("ba-limit").addEventListener("input", (e) => { e.target.dataset.touched = "1"; });
            baForm.addEventListener("submit", async (event) => {
                event.preventDefault();
                const button = document.getElementById("ba-start-button");
                button.disabled = true;
                try {
                    const category = document.getElementById("ba-category").value;
                    const limit = document.getElementById("ba-limit").value;
                    const data = await fetchJson("/api/bundesapi/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
                        ...(category ? { category_ids: [category] } : {}),
                        location: document.getElementById("ba-location").value.trim(),
                        start_from: document.getElementById("ba-start").value,
                        max_results: limit ? Number(limit) : null,
                        include_unknown_start: document.getElementById("ba-unknown-start").checked,
                    }) });
                    if (!data.success) throw new Error(data.message);
                    baJobId = data.job.id;
                    localStorage.setItem("jobscout.bundesapi.job", baJobId);
                    clearTimeout(baTimer);
                    await baPoll();
                } catch (e) {
                    document.getElementById("ba-progress").textContent = e.message;
                } finally { button.disabled = false; }
            });
        }
        async function baLoad() {
            if (!baForm) return;
            try {
                const data = await fetchJson("/api/bundesapi/status");
                const access = document.getElementById("ba-access-status");
                access.textContent = data.message + " ";
                if (!data.enabled) {
                    const link = document.createElement("a");
                    link.href = "/ai-settings";
                    link.textContent = "Open Settings";
                    access.appendChild(link);
                }
                document.getElementById("ba-start-button").disabled = !data.enabled;
                const limitInput = document.getElementById("ba-limit");
                if (limitInput && !limitInput.dataset.touched && data.defaults) {
                    limitInput.value = data.defaults.max_results ?? "";
                }
                const select = document.getElementById("ba-category");
                if (select.options.length === 1) for (const c of data.categories) select.add(new Option(c.title, c.id));
                clearTimeout(baTimer);
                await baPoll();
            } catch (e) { document.getElementById("ba-access-status").textContent = e.message; }
        }

        // Dedicated LinkedIn (JobSpy) Discovery Panel
        const liForm = document.getElementById("li-discovery-form");
        const liPanel = document.getElementById("li-discovery-panel");
        let liJobId = localStorage.getItem("jobscout.linkedin.job") || "";
        let liTimer = null;

        async function liPoll() {
            if (!liJobId) return;
            try {
                const data = await fetchJson(`/api/linkedin/jobs/${encodeURIComponent(liJobId)}`);
                if (!data.success) throw new Error(data.message);
                const j = data.job;
                const totalQ = (j.queries || []).length;
                const curQ = Math.min(Number(j.query_index || 0) + 1, Math.max(1, totalQ));
                const progEl = document.getElementById("li-progress");
                if (progEl) {
                    const uniqueCnt = j.unique_count !== undefined ? j.unique_count : (j.result_count || 0);
                    const coverage = Array.isArray(j.coverage_notes) && j.coverage_notes.length ? ` | Note: ${j.coverage_notes.join("; ")}` : "";
                    progEl.textContent = `${j.status}: ${j.scanned || 0} scanned, ${j.accepted || uniqueCnt} accepted, ${j.rejected || 0} rejected, ${uniqueCnt} unique (${j.duplicates || 0} duplicates, ${j.emails_found || 0} emails); query ${curQ}/${totalQ} (${j.current_category || ""}). ${j.last_error || ""}${coverage}`;
                }
                const cancelBtn = document.getElementById("li-cancel");
                const resumeBtn = document.getElementById("li-resume");
                if (cancelBtn) cancelBtn.disabled = j.status !== "running";
                if (resumeBtn) resumeBtn.disabled = !["cancelled", "failed", "interrupted"].includes(j.status);
                const link = document.getElementById("li-download");
                if (link) {
                    link.hidden = !(j.result_count > 0);
                    link.href = `/api/linkedin/jobs/${encodeURIComponent(liJobId)}/results?format=xlsx`;
                }
                const logsEl = document.getElementById("li-logs");
                if (logsEl && Array.isArray(j.logs) && j.logs.length) {
                    logsEl.hidden = false;
                    logsEl.innerHTML = j.logs.slice(-6).map(l =>
                        `<div class="ab-li-log-line"><span>[${escapeHtml(l.timestamp || "")}]</span> ${escapeHtml(l.message || "")}</div>`
                    ).join("");
                }
                if (j.status === "running") {
                    liTimer = setTimeout(liPoll, 2000);
                } else {
                    loadFiles();
                }
            } catch (e) {
                const progEl = document.getElementById("li-progress");
                if (progEl) progEl.textContent = e.message;
            }
        }

        async function liAction(action) {
            try {
                const data = await fetchJson(`/api/linkedin/jobs/${encodeURIComponent(liJobId)}/${action}`, { method: "POST" });
                if (!data.success) throw new Error(data.message);
                clearTimeout(liTimer);
                await liPoll();
            } catch (e) {
                const progEl = document.getElementById("li-progress");
                if (progEl) progEl.textContent = e.message;
            }
        }

        async function liStart(overrideCategoryId) {
            if (!liForm) return;
            const button = document.getElementById("li-start-button");
            if (button) button.disabled = true;
            try {
                const categorySelect = document.getElementById("li-category");
                const categoryId = overrideCategoryId !== undefined ? overrideCategoryId : (categorySelect ? categorySelect.value : "");
                if (overrideCategoryId && categorySelect) {
                    categorySelect.value = overrideCategoryId;
                }
                if (liPanel) liPanel.open = true;
                const hoursVal = document.getElementById("li-hours-old") ? document.getElementById("li-hours-old").value : "";
                const limitVal = document.getElementById("li-limit") ? document.getElementById("li-limit").value.trim() : "";
                const payload = {
                    ...(categoryId ? { category_ids: [categoryId] } : {}),
                    location: document.getElementById("li-location") ? document.getElementById("li-location").value.trim() : "",
                    ...(hoursVal ? { hours_old: Number(hoursVal) } : {}),
                    results_wanted: limitVal ? Number(limitVal) : null,
                    fetch_description: document.getElementById("li-fetch-desc") ? document.getElementById("li-fetch-desc").checked : true,
                    crawl_emails: document.getElementById("li-crawl-emails") ? document.getElementById("li-crawl-emails").checked : true,
                    save_to_ausbildung_cards: document.getElementById("li-save-cards") ? document.getElementById("li-save-cards").checked : true,
                };
                const data = await fetchJson("/api/linkedin/jobs", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload),
                });
                if (!data.success) throw new Error(data.message);
                liJobId = data.job.id;
                localStorage.setItem("jobscout.linkedin.job", liJobId);
                clearTimeout(liTimer);
                await liPoll();
            } catch (e) {
                const progEl = document.getElementById("li-progress");
                if (progEl) progEl.textContent = e.message;
            } finally {
                if (button) button.disabled = false;
            }
        }

        if (liForm) {
            const liCancelBtn = document.getElementById("li-cancel");
            const liResumeBtn = document.getElementById("li-resume");
            if (liCancelBtn) liCancelBtn.addEventListener("click", () => liAction("cancel"));
            if (liResumeBtn) liResumeBtn.addEventListener("click", () => liAction("resume"));
            liForm.addEventListener("submit", async (event) => {
                event.preventDefault();
                await liStart(undefined);
            });
        }

        async function liLoad() {
            if (!liForm) return;
            try {
                const data = await fetchJson("/api/linkedin/status");
                const statusEl = document.getElementById("li-access-status");
                if (statusEl) {
                    statusEl.textContent = data.available
                        ? `JobSpy v${data.version} ready (LinkedIn Only • ${data.catalog_professions_count || 48} categories).`
                        : "python-jobspy unavailable.";
                }
                const startBtn = document.getElementById("li-start-button");
                if (startBtn) startBtn.disabled = !data.available;
                const select = document.getElementById("li-category");
                if (select && select.options.length === 1) {
                    for (const c of (data.categories || [])) select.add(new Option(c.title, c.id));
                }
                clearTimeout(liTimer);
                await liPoll();
            } catch (e) {
                const statusEl = document.getElementById("li-access-status");
                if (statusEl) statusEl.textContent = e.message;
            }
        }
        const activePolls = new Map();
        let isVisible = false;
        let isLoading = false;

        // In-memory file cache & filter state
        let allFiles = [];
        let activeStatus = "all";
        let activeTopic = "all";
        let searchQuery = "";
        let sortBy = "catalog";
        let viewMode = "grid";
        // Merge selection is per profession: only files of exactly the same
        // normalized profession (the server's merge_group) can be merged together.
        const selectedFiles = new Set();
        let selectedProfession = "";

        function getMergeGroup(item) {
            if (!item || !item.scraped || !item.merge_available || !Array.isArray(item.merge_group)) return [];
            return item.merge_group.length >= 2 ? item.merge_group.slice() : [];
        }

        function canMergeItem(item) {
            return getMergeGroup(item).length >= 2;
        }

        function clearMergeSelection() {
            selectedProfession = "";
            selectedFiles.clear();
        }

        function selectProfessionForMerge(item) {
            clearMergeSelection();
            const group = getMergeGroup(item);
            if (group.length < 2) return;
            selectedProfession = String(item.catalog_id || "");
            group.forEach(fn => selectedFiles.add(fn));
        }

        function getSelectedProfessionItem() {
            if (!selectedProfession) return null;
            return allFiles.find(f => String(f.catalog_id || "") === selectedProfession) || null;
        }

        // Preview state
        let currentPreviewRows = [];
        let currentPreviewCols = [];

        function setStatus(message, isError) {
            if (!message) {
                statusNode.hidden = true;
                statusNode.textContent = "";
                statusNode.classList.remove("is-error", "is-success");
                return;
            }

            statusNode.hidden = false;
            statusNode.textContent = message;
            statusNode.classList.toggle("is-error", Boolean(isError));
            statusNode.classList.toggle("is-success", !isError);
        }

        function setIdleState(card) {
            const updateButton = card.querySelector("[data-update-button]");
            const updateSplit = card.querySelector("[data-update-split]");
            const scrapeSearchBtn = card.querySelector("[data-scrape-search-btn]");
            const stopButton = card.querySelector("[data-stop-button]");
            const solverLink = card.querySelector("[data-solver-link]");
            const progressWrap = card.querySelector("[data-update-progress]");
            const isScrapedCard = card.dataset.scraped === "true";

            if (updateSplit) updateSplit.hidden = false;
            if (scrapeSearchBtn) scrapeSearchBtn.hidden = false;
            if (updateButton) {
                updateButton.hidden = false;
                updateButton.disabled = false;
                if (isScrapedCard) {
                    updateButton.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path></svg> <span>Update</span>';
                } else {
                    updateButton.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg> <span>Quick Scrape</span>';
                }
            }
            if (stopButton) {
                stopButton.hidden = true;
                stopButton.disabled = false;
                stopButton.textContent = "Stop updating";
            }
            if (solverLink) {
                solverLink.hidden = true;
            }
            if (progressWrap) {
                progressWrap.hidden = true;
            }
            card.classList.remove("is-updating");
            card.dataset.jobId = "";
        }

        function setRunningState(card) {
            const updateButton = card.querySelector("[data-update-button]");
            const updateSplit = card.querySelector("[data-update-split]");
            const updateMenu = card.querySelector("[data-update-menu]");
            const scrapeSearchBtn = card.querySelector("[data-scrape-search-btn]");
            const stopButton = card.querySelector("[data-stop-button]");

            if (updateMenu) updateMenu.hidden = true;
            if (updateSplit) updateSplit.hidden = true;
            if (scrapeSearchBtn) scrapeSearchBtn.hidden = true;
            if (updateButton) {
                updateButton.hidden = true;
                updateButton.disabled = true;
            }
            if (stopButton) {
                stopButton.hidden = false;
                stopButton.disabled = false;
                stopButton.textContent = "Stop updating";
            }
            card.classList.add("is-updating");
        }

        function buildStatusText(job) {
            const phase = String(job.phase || "");
            const mode = String(job.mode || "incremental");
            if (phase === "cleaning") {
                return "Bereinige & dedupliziere bestehende Zeilen...";
            }
            if (phase === "searching") {
                const page = Number(job.search_page || 0);
                const fetched = Number(job.search_fetched || 0);
                if (fetched > 0) {
                    return `Suche nach neuen Stellen (Seite ${page} • ${fetched} gefunden)...`;
                }
                return "Suche nach neuen Stellen...";
            }
            if (phase === "extracting") {
                const current = Number(job.current_index || 0);
                const total = Number(job.total_jobs || 0);
                const found = Number(job.emails_found || 0);
                const skipped = Number(job.skipped_known || 0);
                const enriched = Number(job.rows_enriched || 0);
                if (mode === "enrich") {
                    return `Anreicherung ${current}/${total} • +${found} E-Mails • ${enriched} ergänzt`;
                }
                const skipPart = skipped > 0 ? ` • ${skipped} bekannt übersprungen` : "";
                return `Extraktion ${current}/${total} • +${found} E-Mails${skipPart}`;
            }
            if (phase === "saving") {
                return "Datei wird aktualisiert...";
            }
            if (phase === "captcha") {
                return "CAPTCHA detected. Please solve in browser window and confirm.";
            }
            if (phase === "stopping") {
                return "Update wird gestoppt...";
            }
            if (phase === "stopped") {
                return "Update gestoppt.";
            }
            return "Update läuft...";
        }

        function computeJobPercent(job) {
            if (!job) return 0;
            if (typeof job.percent === "number" && job.percent > 0) {
                return Math.min(100, Math.max(4, Math.round(job.percent)));
            }
            const phase = String(job.phase || "");
            if (phase === "searching") return 15;
            if (phase === "extracting") {
                const cur = Number(job.current_index || 0);
                const tot = Math.max(Number(job.total_jobs || 0), 1);
                return Math.min(95, 20 + Math.round((cur / tot) * 75));
            }
            if (phase === "saving") return 96;
            if (phase === "completed") return 100;
            return 8;
        }

        function renderUpdateSplitControl(isRunning) {
            return `
                <div class="ab-update-split" data-update-split ${isRunning ? "hidden" : ""}>
                    <button type="button" class="ab-btn-card-action update-btn" data-update-button ${isRunning ? "hidden" : ""} title="Find new leads (skips already-known listings)">
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"></polyline><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path></svg>
                        <span>Update</span>
                    </button>
                    <button type="button" class="ab-btn-update-caret" data-update-menu-toggle title="Choose update mode" aria-label="Update options">
                        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="6 9 12 15 18 9"></polyline></svg>
                    </button>
                    <div class="ab-update-menu" data-update-menu hidden>
                        <button type="button" class="ab-update-menu-item" data-update-mode="incremental">
                            <span class="ab-menu-item-title">Find New Leads</span>
                            <span class="ab-menu-item-sub">Crawl portals &amp; skip known rows</span>
                        </button>
                        <button type="button" class="ab-update-menu-item" data-update-mode="enrich">
                            <span class="ab-menu-item-title">Enrich Missing Contacts</span>
                            <span class="ab-menu-item-sub">Re-crawl incomplete rows in file</span>
                        </button>
                        <button type="button" class="ab-update-menu-item" data-update-mode="clean">
                            <span class="ab-menu-item-title">Clean &amp; Deduplicate</span>
                            <span class="ab-menu-item-sub">Instant repair &amp; deduplication</span>
                        </button>
                    </div>
                </div>
            `;
        }

        // Formatting and catalog filtering
        function formatDomainTitle(rawName, item) {
            if (item && item.domain_name) return String(item.domain_name);
            return String(rawName || "Ausbildung");
        }

        function getTopicKey(item) {
            if (item && item.category) return String(item.category);
            return "";
        }

        function getFilteredFiles() {
            const filtered = allFiles.filter(item => {
                const isScraped = Boolean(item && item.scraped);

                // Status pill filter
                if (activeStatus === "scraped" && !isScraped) return false;
                if (activeStatus === "not_scraped" && isScraped) return false;

                // Search query match
                if (searchQuery) {
                    const q = searchQuery.toLowerCase();
                    const text = `${item.domain_name || ""} ${item.category_label || ""} ${item.filename || ""}`.toLowerCase();
                    if (!text.includes(q)) return false;
                }

                // Category chip filter
                if (activeTopic !== "all") {
                    if (getTopicKey(item) !== activeTopic) return false;
                }

                return true;
            });

            return filtered.slice().sort((a, b) => {
                if (sortBy === "scraped_first") {
                    const diff = Number(Boolean(b.scraped)) - Number(Boolean(a.scraped));
                    if (diff !== 0) return diff;
                    return (Number(a.order) || 0) - (Number(b.order) || 0);
                }
                if (sortBy === "unscraped_first") {
                    const diff = Number(Boolean(a.scraped)) - Number(Boolean(b.scraped));
                    if (diff !== 0) return diff;
                    return (Number(a.order) || 0) - (Number(b.order) || 0);
                }
                if (sortBy === "rows") {
                    return (Number(b.row_count) || 0) - (Number(a.row_count) || 0);
                }
                if (sortBy === "name") {
                    return formatDomainTitle(a.domain_name, a).localeCompare(formatDomainTitle(b.domain_name, b), "de");
                }
                return (Number(a.order) || 0) - (Number(b.order) || 0);
            });
        }

        function updateStatsAndChips() {
            const totalFiles = allFiles.length;
            const scrapedCount = allFiles.filter(f => Boolean(f.scraped)).length;
            const notScrapedCount = Math.max(0, totalFiles - scrapedCount);
            const totalRows = allFiles.reduce((acc, f) => acc + (f.scraped ? (Number(f.row_count) || 0) : 0), 0);
            const totalSize = allFiles.reduce((acc, f) => acc + (f.scraped ? (Number(f.size_kb) || 0) : 0), 0);
            const pct = totalFiles > 0 ? Math.round((scrapedCount / totalFiles) * 100) : 0;

            if (statTotalFiles) statTotalFiles.textContent = String(totalFiles);
            if (statScraped) statScraped.textContent = `${scrapedCount} / ${totalFiles}`;
            if (statNotScraped) statNotScraped.textContent = String(notScrapedCount);
            if (statTotalRows) statTotalRows.textContent = totalRows.toLocaleString();
            if (statTotalSize) statTotalSize.textContent = `${Math.round(totalSize)} KB`;
            if (catalogProgressFill) catalogProgressFill.style.width = `${pct}%`;

            if (statusPillsRoot) {
                statusPillsRoot.innerHTML = `
                    <button type="button" class="ab-status-pill ${activeStatus === "all" ? "is-active" : ""}" data-status-filter="all">All (${totalFiles})</button>
                    <button type="button" class="ab-status-pill ${activeStatus === "scraped" ? "is-active" : ""}" data-status-filter="scraped">Scraped (${scrapedCount})</button>
                    <button type="button" class="ab-status-pill ${activeStatus === "not_scraped" ? "is-active" : ""}" data-status-filter="not_scraped">Not Scraped Yet (${notScrapedCount})</button>
                `;
            }

            // Build clean category chips from catalog entries
            if (topicChipsRoot) {
                const topicMap = new Map();
                allFiles.forEach(f => {
                    const key = getTopicKey(f);
                    if (!key) return;
                    const label = f.category_label || key;
                    const existing = topicMap.get(key) || { label, count: 0 };
                    existing.count += 1;
                    topicMap.set(key, existing);
                });

                let html = `<button type="button" class="ab-chip ${activeTopic === "all" ? "is-active" : ""}" data-topic="all">All Categories (${totalFiles})</button>`;
                topicMap.forEach((meta, key) => {
                    const isActive = activeTopic === key ? "is-active" : "";
                    html += `<button type="button" class="ab-chip ${isActive}" data-topic="${escapeHtml(key)}">${escapeHtml(meta.label)} (${meta.count})</button>`;
                });
                topicChipsRoot.innerHTML = html;
            }
        }

        function updateBatchBar() {
            if (!batchBar) return;
            const item = getSelectedProfessionItem();
            const group = getMergeGroup(item);
            if (!item || group.length < 2) {
                // No duplicate files for the selected profession (or nothing selected): hide the toolbar.
                clearMergeSelection();
                batchBar.hidden = true;
                if (btnBatchMerge) btnBatchMerge.disabled = true;
                return;
            }
            // Re-sync with the server's current group (files may have been added or removed).
            selectedFiles.clear();
            group.forEach(fn => selectedFiles.add(fn));

            batchBar.hidden = false;
            if (batchSelectedCount) {
                batchSelectedCount.textContent = `${formatDomainTitle(item.domain_name, item)}: ${group.length} files of the same profession selected`;
            }
            if (batchRowsPreview) {
                batchRowsPreview.textContent = "";
                batchRowsPreview.title = group.join("\n");
            }
            if (btnBatchMerge) btnBatchMerge.disabled = false;
        }

        function formatRowCount(item) {
            const num = Number(item.row_count);
            if (!Number.isNaN(num) && num >= 0 && item.row_count !== null && item.row_count !== undefined && item.row_count !== "") {
                return num.toLocaleString();
            }
            return item.row_count_display || "N/A";
        }

        function renderFileCard(item) {
            const activeJob = item.active_job || null;
            const isRunning = Boolean(activeJob && activeJob.is_running);
            const isScraped = Boolean(item.scraped);
            const canMerge = canMergeItem(item);
            const isSelected = canMerge && selectedProfession === String(item.catalog_id || "");
            const domainTitle = formatDomainTitle(item.domain_name, item);
            const rowsFormatted = formatRowCount(item);
            const topicLabel = item.category_label || getTopicKey(item) || "Ausbildung";
            const statusBadge = isScraped
                ? `<span class="ab-status-badge ab-status-badge--scraped"><span class="ab-status-dot"></span>Scraped</span>`
                : `<span class="ab-status-badge ab-status-badge--unscraped"><span class="ab-status-dot"></span>Not Scraped Yet</span>`;

            return `
                <article
                    class="ab-file-card file-card ${isScraped ? "is-scraped" : "is-unscraped"} ${isSelected ? "is-selected" : ""} ${isRunning ? "is-updating" : ""}"
                    data-export-card
                    data-scraped="${isScraped ? "true" : "false"}"
                    data-catalog-id="${escapeHtml(item.catalog_id || "")}"
                    data-search-keyword="${escapeHtml(item.search_keyword || domainTitle)}"
                    data-filename="${escapeHtml(item.filename || "")}"
                    data-job-id="${escapeHtml((activeJob && activeJob.job_id) || "")}"
                >
                    <div class="ab-card-top">
                        <div class="ab-card-top-left">
                            ${canMerge ? `
                                <label class="ab-card-checkbox-wrap" title="Select the ${escapeHtml(String(getMergeGroup(item).length))} files of this profession to merge">
                                    <input
                                        type="checkbox"
                                        class="ab-card-checkbox"
                                        data-select-card
                                        ${isSelected ? "checked" : ""}
                                    >
                                </label>
                            ` : `<span class="ab-order-pill">#${escapeHtml(String(item.order || ""))}</span>`}
                            ${statusBadge}
                            <span class="ab-topic-pill">${escapeHtml(topicLabel)}</span>
                        </div>
                        ${isScraped ? `
                            <button type="button" class="ab-btn-card-action ab-btn-clear-data" data-clear-btn title="Clear scraped data (keeps Excel schema and resets to Not Scraped Yet)" aria-label="Clear Data">
                                <span>Clear Data</span>
                            </button>
                        ` : ""}
                    </div>

                    <div class="ab-card-body">
                        <h2 class="ab-card-title" title="${escapeHtml(domainTitle)}">${escapeHtml(domainTitle)}</h2>
                        <div class="ab-card-metric-row ${isScraped ? "" : "is-unscraped-metric"}">
                            <div class="ab-lead-metric">
                                <span class="ab-lead-number" data-line-count>${isScraped ? escapeHtml(rowsFormatted) : "0"}</span>
                                <span class="ab-lead-unit">${isScraped ? "leads scraped" : "leads • not scraped yet"}</span>
                            </div>
                            ${isScraped
                                ? `<span class="ab-size-badge">${escapeHtml(item.size_kb || 0)} KB</span>`
                                : `<span class="ab-size-badge ab-size-badge--pending">Pending</span>`
                            }
                        </div>
                    </div>

                    <div class="ab-card-meta-row">
                        <span class="ab-meta-item" title="${isScraped ? "Last modified" : "Scrape status"}">
                            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line></svg>
                            ${isScraped ? escapeHtml(item.modified_at || "N/A") : "Waiting to be scraped"}
                        </span>
                        <span class="ab-meta-filename" title="${escapeHtml(item.filename || "")}">${escapeHtml(item.filename || "")}</span>
                    </div>

                    <div class="ab-card-actions ${isScraped ? "" : "ab-card-actions--unscraped"}">
                        ${isScraped ? `
                            <button type="button" class="ab-btn-card-action ab-btn-anschreiben" data-anschreiben-btn title="Create Anschreiben PDFs from this Leads List">
                                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>
                                <span>Anschreiben</span>
                            </button>
                            <button type="button" class="ab-btn-card-action ab-btn-preview" data-preview-btn title="Preview dataset in table">
                                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                                <span>Preview</span>
                            </button>
                            <a href="/api/ausbildungen/file/${encodeURIComponent(item.filename || "")}/download" class="ab-btn-card-action ab-btn-download" title="Download dataset file" download>
                                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
                                <span>Export</span>
                            </a>
                            ${renderUpdateSplitControl(isRunning)}
                            <button type="button" class="ab-btn-card-action ab-btn-linkedin" data-linkedin-scrape-btn ${isRunning ? "hidden" : ""} title="Discover published Ausbildung vacancies on LinkedIn (JobSpy)">
                                <span>LinkedIn</span>
                            </button>
                        ` : `
                            <button type="button" class="ab-btn-card-action ab-btn-scrape-primary" data-scrape-search-btn ${isRunning ? "hidden" : ""} title="Open in Find Emails with this Ausbildung pre-filled">
                                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>
                                <span>Scrape in Search</span>
                            </button>
                            <button type="button" class="ab-btn-card-action update-btn" data-update-button ${isRunning ? "hidden" : ""} title="Quick scrape Arbeitsagentur directly for this card">
                                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
                                <span>Quick Scrape</span>
                            </button>
                            <button type="button" class="ab-btn-card-action ab-btn-linkedin" data-linkedin-scrape-btn ${isRunning ? "hidden" : ""} title="Discover published Ausbildung vacancies on LinkedIn (JobSpy)">
                                <span>LinkedIn</span>
                            </button>
                        `}
                        <button type="button" class="stop-btn" data-stop-button ${isRunning ? "" : "hidden"}>Stop updating</button>
                        <a href="/captcha_solve" target="_blank" rel="noopener noreferrer" class="solver-link" data-solver-link hidden>Open CAPTCHA</a>
                    </div>
                    <div class="ab-update-progress" data-update-progress ${isRunning ? "" : "hidden"}>
                        <div class="ab-progress-track">
                            <div class="ab-progress-fill" data-progress-fill style="width: ${isRunning ? computeJobPercent(activeJob) : 0}%"></div>
                        </div>
                    </div>
                    <div class="update-status" data-update-status ${isRunning ? "" : "hidden"}>${isRunning ? escapeHtml(buildStatusText(activeJob)) : ""}</div>
                </article>
            `;
        }

        function renderTableView(items) {
            const rowsHtml = items.map(item => {
                const activeJob = item.active_job || null;
                const isRunning = Boolean(activeJob && activeJob.is_running);
                const isScraped = Boolean(item.scraped);
                const canMerge = canMergeItem(item);
                const isSelected = canMerge && selectedProfession === String(item.catalog_id || "");
                const domainTitle = formatDomainTitle(item.domain_name, item);
                const rowsFormatted = formatRowCount(item);
                const statusBadge = isScraped
                    ? `<span class="ab-status-badge ab-status-badge--scraped"><span class="ab-status-dot"></span>Scraped</span>`
                    : `<span class="ab-status-badge ab-status-badge--unscraped"><span class="ab-status-dot"></span>Not Scraped Yet</span>`;

                return `
                    <tr
                        class="ab-table-row ${isScraped ? "is-scraped" : "is-unscraped"} ${isSelected ? "is-selected" : ""}"
                        data-export-card
                        data-scraped="${isScraped ? "true" : "false"}"
                        data-catalog-id="${escapeHtml(item.catalog_id || "")}"
                        data-search-keyword="${escapeHtml(item.search_keyword || domainTitle)}"
                        data-filename="${escapeHtml(item.filename || "")}"
                        data-job-id="${escapeHtml((activeJob && activeJob.job_id) || "")}"
                    >
                        <td class="ab-td-check">
                            ${canMerge
                                ? `<input type="checkbox" class="ab-card-checkbox" data-select-card ${isSelected ? "checked" : ""} aria-label="Select the ${escapeHtml(String(getMergeGroup(item).length))} ${escapeHtml(domainTitle)} files to merge">`
                                : `<span class="ab-order-pill">#${escapeHtml(String(item.order || ""))}</span>`
                            }
                        </td>
                        <td class="ab-td-name">
                            <div class="ab-table-title-wrap">
                                ${statusBadge}
                                <div>
                                    <div class="ab-table-title">${escapeHtml(domainTitle)}</div>
                                    <div class="ab-table-sub">${escapeHtml(item.category_label || "")}</div>
                                    <div class="ab-update-progress" data-update-progress ${isRunning ? "" : "hidden"}>
                                        <div class="ab-progress-track">
                                            <div class="ab-progress-fill" data-progress-fill style="width: ${isRunning ? computeJobPercent(activeJob) : 0}%"></div>
                                        </div>
                                    </div>
                                    <div class="update-status" data-update-status>${isRunning ? escapeHtml(buildStatusText(activeJob)) : ""}</div>
                                </div>
                            </div>
                        </td>
                        <td class="ab-td-leads">
                            <span class="ab-table-leads-pill" data-line-count>${isScraped ? escapeHtml(rowsFormatted) : "0"}</span>
                        </td>
                        <td class="ab-td-size">${isScraped ? `${escapeHtml(item.size_kb || 0)} KB` : "—"}</td>
                        <td class="ab-td-date">${isScraped ? escapeHtml(item.modified_at || "N/A") : "Not scraped yet"}</td>
                        <td class="ab-td-actions">
                            <div class="ab-table-actions">
                                ${isScraped ? `
                                    <button type="button" class="ab-btn-card-action ab-btn-anschreiben" data-anschreiben-btn title="Create Anschreiben PDFs from this Leads List">
                                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline></svg>
                                        <span>Anschreiben</span>
                                    </button>
                                    <button type="button" class="ab-btn-card-action ab-btn-preview" data-preview-btn title="Preview dataset">
                                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                                        <span>Preview</span>
                                    </button>
                                    <a href="/api/ausbildungen/file/${encodeURIComponent(item.filename || "")}/download" class="ab-btn-card-action ab-btn-download" title="Download" download>
                                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="7 10 12 15 17 10"></polyline><line x1="12" y1="15" x2="12" y2="3"></line></svg>
                                        <span>Export</span>
                                    </a>
                                    ${renderUpdateSplitControl(isRunning)}
                                    <button type="button" class="ab-btn-card-action ab-btn-linkedin" data-linkedin-scrape-btn ${isRunning ? "hidden" : ""} title="Discover LinkedIn vacancies">
                                        <span>LinkedIn</span>
                                    </button>
                                    <button type="button" class="ab-btn-card-action ab-btn-clear-data" data-clear-btn title="Clear Data">
                                        <span>Clear Data</span>
                                    </button>
                                ` : `
                                    <button type="button" class="ab-btn-card-action ab-btn-scrape-primary" data-scrape-search-btn ${isRunning ? "hidden" : ""}>
                                        <span>Scrape in Search</span>
                                    </button>
                                    <button type="button" class="ab-btn-card-action update-btn" data-update-button ${isRunning ? "hidden" : ""}>
                                        <span>Quick Scrape</span>
                                    </button>
                                    <button type="button" class="ab-btn-card-action ab-btn-linkedin" data-linkedin-scrape-btn ${isRunning ? "hidden" : ""} title="Discover LinkedIn vacancies">
                                        <span>LinkedIn</span>
                                    </button>
                                `}
                                <button type="button" class="stop-btn" data-stop-button ${isRunning ? "" : "hidden"}>Stop</button>
                                <a href="/captcha_solve" target="_blank" rel="noopener noreferrer" class="solver-link" data-solver-link hidden>CAPTCHA</a>
                            </div>
                        </td>
                    </tr>
                `;
            }).join("");

            return `
                <div class="ab-table-card">
                    <table class="ab-datasets-table">
                        <thead>
                            <tr>
                                <th class="ab-th-check"></th>
                                <th>Dataset</th>
                                <th>Leads</th>
                                <th>Size</th>
                                <th>Last Updated</th>
                                <th class="ab-th-actions">Actions</th>
                            </tr>
                        </thead>
                        <tbody>${rowsHtml}</tbody>
                    </table>
                </div>
            `;
        }

        function renderGrid() {
            const filtered = getFilteredFiles();
            emptyState.hidden = filtered.length > 0;
            if (filtered.length === 0) {
                if (searchQuery || activeTopic !== "all") {
                    emptyState.textContent = "No apprenticeship datasets match the current filter.";
                } else {
                    emptyState.textContent = "No exported apprenticeship datasets found.";
                }
            }
            if (viewMode === "table") {
                filesRoot.classList.remove("ab-files-grid");
                filesRoot.classList.add("ab-files-table-wrap");
                filesRoot.innerHTML = filtered.length ? renderTableView(filtered) : "";
            } else {
                filesRoot.classList.remove("ab-files-table-wrap");
                filesRoot.classList.add("ab-files-grid");
                filesRoot.innerHTML = filtered.map(renderFileCard).join("");
            }
            updateStatsAndChips();
            updateBatchBar();
        }

        function stopAllPolls() {
            activePolls.forEach((timer) => {
                window.clearInterval(timer);
            });
            activePolls.clear();
        }

        function updateCardFromJob(card, job) {
            const statusNodeLocal = card.querySelector("[data-update-status]");
            const lineCount = card.querySelector("[data-line-count]");
            const stopButton = card.querySelector("[data-stop-button]");
            const solverLink = card.querySelector("[data-solver-link]");
            const progressWrap = card.querySelector("[data-update-progress]");
            const progressFill = card.querySelector("[data-progress-fill]");

            if (!statusNodeLocal) return;
            statusNodeLocal.hidden = false;

            if (lineCount && Number(job.result_rows || 0) > 0) {
                const countFormatted = Number(job.result_rows || 0).toLocaleString();
                lineCount.textContent = countFormatted;
            }

            card.dataset.jobId = String(job.job_id || "");
            const mode = String(job.mode || "incremental");

            if (job.phase === "completed" && !job.is_running) {
                const newRows = Number(job.new_rows_added || 0);
                const enriched = Number(job.rows_enriched || 0);
                const deduped = Number(job.duplicates_removed || 0);
                const skipped = Number(job.skipped_known || 0);
                statusNodeLocal.className = "update-status success";
                if (mode === "clean") {
                    statusNodeLocal.textContent = `Bereinigt: ${deduped} Duplikate entfernt • ${enriched} Zeilen repariert.`;
                } else if (mode === "enrich") {
                    statusNodeLocal.textContent = `Fertig: ${enriched} Zeilen angereichert (+${Number(job.emails_found || 0)} E-Mails).`;
                } else {
                    const skipNote = skipped > 0 ? ` (${skipped} bekannt übersprungen)` : "";
                    statusNodeLocal.textContent = `Fertig. ${newRows} neue Leads hinzugefügt${skipNote}.`;
                }
                setIdleState(card);
                return;
            }

            if (job.phase === "stopped" && !job.is_running) {
                const newRows = Number(job.new_rows_added || 0);
                const enriched = Number(job.rows_enriched || 0);
                statusNodeLocal.className = "update-status";
                if (mode === "enrich" && enriched > 0) {
                    statusNodeLocal.textContent = `Gestoppt. ${enriched} Zeilen angereichert.`;
                } else {
                    statusNodeLocal.textContent = newRows > 0
                        ? `Gestoppt. ${newRows} neue E-Mails gespeichert.`
                        : "Update gestoppt.";
                }
                setIdleState(card);
                return;
            }

            if (job.phase === "failed" && !job.is_running) {
                statusNodeLocal.className = "update-status error";
                statusNodeLocal.textContent = job.last_error || "Update fehlgeschlagen.";
                setIdleState(card);
                return;
            }

            setRunningState(card);
            if (progressWrap) {
                progressWrap.hidden = false;
                if (progressFill) {
                    progressFill.style.width = `${computeJobPercent(job)}%`;
                }
            }
            if (stopButton && job.phase === "stopping") {
                stopButton.disabled = true;
                stopButton.textContent = "Stoppen...";
            }
            if (solverLink) {
                solverLink.hidden = job.phase !== "captcha";
            }
            statusNodeLocal.className = "update-status";
            statusNodeLocal.textContent = buildStatusText(job);
        }

        async function pollJob(jobId, filename) {
            const key = `${filename}:${jobId}`;
            if (activePolls.has(key)) {
                window.clearInterval(activePolls.get(key));
            }

            const poll = async () => {
                const card = filesRoot.querySelector(`[data-export-card][data-filename="${CSS.escape(filename)}"]`);
                if (!card) {
                    if (activePolls.has(key)) {
                        window.clearInterval(activePolls.get(key));
                        activePolls.delete(key);
                    }
                    return;
                }

                try {
                    const payload = await fetchJson(`/api/ausbildungen/update/${encodeURIComponent(jobId)}`);
                    if (!payload.success || !payload.job) {
                        throw new Error(payload.message || "Failed to load update status");
                    }

                    const job = payload.job;
                    updateCardFromJob(card, job);

                    if (!job.is_running) {
                        if (activePolls.has(key)) {
                            window.clearInterval(activePolls.get(key));
                            activePolls.delete(key);
                        }
                        window.setTimeout(() => {
                            if (isVisible) {
                                loadFiles();
                            }
                        }, 800);
                    }
                } catch (error) {
                    const statusNodeLocal = card.querySelector("[data-update-status]");
                    if (statusNodeLocal) {
                        statusNodeLocal.className = "update-status error";
                        statusNodeLocal.textContent = error.message || "Could not load update status.";
                    }
                    setIdleState(card);
                    if (activePolls.has(key)) {
                        window.clearInterval(activePolls.get(key));
                        activePolls.delete(key);
                    }
                }
            };

            await poll();
            activePolls.set(key, window.setInterval(poll, 2500));
        }

        async function loadFiles() {
            if (isLoading) return;

            isLoading = true;
            stopAllPolls();

            try {
                const payload = await fetchJson("/api/ausbildungen/files");
                if (!payload.success || !Array.isArray(payload.files)) {
                    throw new Error(payload.message || "Failed to load exported datasets");
                }

                allFiles = payload.files;
                window.dispatchEvent(new CustomEvent("ausbildungDatasetsChanged", {
                    detail: { files: allFiles, updatedAt: payload.updated_at }
                }));
                renderGrid();
                setStatus("", false);

                allFiles.forEach((item) => {
                    if (item.active_job && item.active_job.job_id && item.active_job.is_running) {
                        pollJob(String(item.active_job.job_id), String(item.filename || "")).catch(() => {});
                    }
                });
            } catch (error) {
                setStatus(error.message || "Failed to load exported datasets.", true);
            } finally {
                isLoading = false;
            }
        }

        // Preview state
        let activeCols = [];
        let colDisplayMode = "all"; // 'all' | 'compact' | 'custom'
        let currentFilteredRows = [];

        const CANONICAL_COL_ORDER = [
            "title",
            "company",
            "location",
            "city",
            "email",
            "phone",
            "contact_person",
            "arbeitsgeber",
            "anrede",
            "application_method",
            "bewerbung_art",
            "direct_application_url",
            "employer_website",
            "employer_website_url",
            "job_listing_url",
            "apply_url",
            "form_link",
            "bewerbung_link",
            "source",
            "start_date",
            "published_date",
            "vacancies",
            "salary",
            "validation_status",
            "validation_reason",
            "application_url_type",
            "has_form",
            "required_documents",
            "extraction_status",
            "postal_code",
        ];

        const COMPACT_PREFERRED_COLS = [
            "title",
            "company",
            "location",
            "email",
            "application_method",
            "direct_application_url",
            "apply_url",
            "job_listing_url",
        ];

        function sortColumnsByCanonical(rawCols) {
            const rawSet = new Set(rawCols || []);
            const ordered = [];
            for (const col of CANONICAL_COL_ORDER) {
                if (rawSet.has(col)) {
                    ordered.push(col);
                    rawSet.delete(col);
                }
            }
            // Append any other columns in the dataset not in canonical list
            for (const col of rawCols || []) {
                if (rawSet.has(col)) {
                    ordered.push(col);
                }
            }
            return ordered;
        }

        function getCompactCols(orderedCols) {
            const compact = [];
            for (const col of COMPACT_PREFERRED_COLS) {
                if (orderedCols.includes(col) && !compact.includes(col)) {
                    compact.push(col);
                    if (compact.length >= 6) break;
                }
            }
            return compact.length > 0 ? compact : orderedCols.slice(0, 6);
        }

        // Preview Modal functionality
        async function openPreview(filename) {
            if (!previewModal) return;
            previewTitle.textContent = "Loading preview...";
            previewFilename.textContent = filename;
            previewStats.textContent = "";
            if (previewColCount) previewColCount.textContent = "";
            previewThead.innerHTML = "";
            previewTbody.innerHTML = '<tr><td colspan="8" class="ab-table-empty">Lade Datensätze...</td></tr>';
            previewModal.hidden = false;
            if (previewDownloadBtn) {
                previewDownloadBtn.href = `/api/ausbildungen/file/${encodeURIComponent(filename)}/download`;
            }

            try {
                const res = await fetchJson(`/api/ausbildungen/file/${encodeURIComponent(filename)}/preview`);
                if (!res.ok && !res.success) {
                    throw new Error(res.message || "Failed to load preview");
                }

                currentPreviewCols = sortColumnsByCanonical(res.columns || []);
                currentPreviewRows = res.rows || [];
                currentFilteredRows = currentPreviewRows;

                // Default to ALL columns so user can see every single column
                colDisplayMode = "all";
                activeCols = [...currentPreviewCols];

                previewTitle.textContent = "Dataset Preview";
                previewStats.textContent = `${res.total_rows} rows • ${res.email_count} with email`;

                syncColumnModeButtons();
                buildColumnDropdownMenu();
                updateCounterText();
                renderPreviewRows(currentPreviewRows);
            } catch (err) {
                previewTbody.innerHTML = `<tr><td colspan="8" class="ab-table-empty is-error">Failed to load preview: ${escapeHtml(err.message)}</td></tr>`;
            }
        }

        function syncColumnModeButtons() {
            if (colModeAllBtn) colModeAllBtn.classList.toggle("active", colDisplayMode === "all");
            if (colModeCompactBtn) colModeCompactBtn.classList.toggle("active", colDisplayMode === "compact");
            if (previewColCount) {
                previewColCount.textContent = `${activeCols.length} of ${currentPreviewCols.length} Columns`;
            }
        }

        function updateCounterText() {
            if (!previewCounter) return;
            const q = previewSearch ? previewSearch.value.trim() : "";
            if (q) {
                previewCounter.textContent = `Filtered: ${currentFilteredRows.length} of ${currentPreviewRows.length} entries (${activeCols.length} cols)`;
            } else {
                previewCounter.textContent = `Showing ${currentPreviewRows.length} entries (${activeCols.length} cols)`;
            }
        }

        function buildColumnDropdownMenu() {
            if (!colCheckboxList) return;
            colCheckboxList.innerHTML = currentPreviewCols.map(col => {
                const checked = activeCols.includes(col) ? "checked" : "";
                const label = formatColHeader(col);
                return `
                    <label class="ab-col-checkbox-item">
                        <input type="checkbox" data-col="${escapeHtml(col)}" ${checked}>
                        <span>${escapeHtml(label)}</span>
                    </label>
                `;
            }).join("");

            // Attach checkbox change handlers
            colCheckboxList.querySelectorAll('input[type="checkbox"]').forEach(input => {
                input.addEventListener("change", (e) => {
                    const col = e.target.dataset.col;
                    if (e.target.checked) {
                        if (!activeCols.includes(col)) {
                            // Maintain canonical ordering
                            const next = new Set([...activeCols, col]);
                            activeCols = currentPreviewCols.filter(c => next.has(c));
                        }
                    } else {
                        if (activeCols.length <= 1) {
                            e.target.checked = true;
                            return; // keep at least 1 column
                        }
                        activeCols = activeCols.filter(c => c !== col);
                    }
                    colDisplayMode = "custom";
                    syncColumnModeButtons();
                    updateCounterText();
                    renderPreviewRows(currentFilteredRows);
                });
            });
        }

        function updateDropdownCheckboxes() {
            if (!colCheckboxList) return;
            colCheckboxList.querySelectorAll('input[type="checkbox"]').forEach(input => {
                input.checked = activeCols.includes(input.dataset.col);
            });
        }

        function formatUrlCell(val, col) {
            if (!val || typeof val !== "string") return "-";
            const trimmed = val.trim();
            if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
                return escapeHtml(trimmed);
            }
            let label = "Open ↗";
            try {
                const u = new URL(trimmed);
                if (col === "direct_application_url") {
                    label = "Apply URL ↗";
                } else if (col === "form_link") {
                    label = "Form ↗";
                } else if (col === "employer_website" || col === "employer_website_url") {
                    label = u.hostname.replace(/^www\./, "");
                } else if (col === "job_listing_url") {
                    label = "Job Ad ↗";
                } else {
                    label = u.hostname.replace(/^www\./, "");
                }
            } catch {
                label = "Open ↗";
            }
            return `<a href="${escapeHtml(trimmed)}" target="_blank" rel="noopener noreferrer" class="ab-cell-link-pill" title="${escapeHtml(trimmed)}"><span>${escapeHtml(label)}</span> ↗</a>`;
        }

        function renderPreviewRows(rows) {
            if (!previewThead || !previewTbody) return;

            const colsToShow = activeCols.length > 0 ? activeCols : currentPreviewCols;

            // Render Header with Sticky Index (#)
            previewThead.innerHTML = `
                <tr>
                    <th class="ab-col-idx">#</th>
                    ${colsToShow.map(c => `<th>${escapeHtml(formatColHeader(c))}</th>`).join("")}
                </tr>
            `;

            if (!rows || rows.length === 0) {
                previewTbody.innerHTML = `<tr><td colspan="${colsToShow.length + 1}" class="ab-table-empty">No matching rows in preview.</td></tr>`;
                return;
            }

            previewTbody.innerHTML = rows.map((r, idx) => {
                const email = String(r.email || "").trim();
                const hasEmail = Boolean(email && email.includes("@") && !email.toLowerCase().includes("failed"));
                const appMethod = String(r.application_method || r.bewerbung_art || "").toLowerCase().trim();

                return `
                    <tr>
                        <td class="ab-row-idx">${idx + 1}</td>
                        ${colsToShow.map(col => {
                            const val = String(r[col] !== undefined && r[col] !== null ? r[col] : "").trim();

                            if (col === "email") {
                                return hasEmail
                                    ? `<td><span class="ab-email-badge" title="${escapeHtml(val)}">✉️ ${escapeHtml(val)}</span></td>`
                                    : `<td><span class="ab-no-email">No email</span></td>`;
                            }

                            if (col === "phone") {
                                return val
                                    ? `<td><a href="tel:${escapeHtml(val)}" class="ab-phone-badge" title="${escapeHtml(val)}">📞 ${escapeHtml(val)}</a></td>`
                                    : `<td><span class="ab-no-email">-</span></td>`;
                            }

                            if (col === "application_method" || col === "bewerbung_art") {
                                const m = val.toLowerCase() || appMethod || "unknown";
                                let pillClass = "method-unknown";
                                if (m.includes("form") || m === "direct_application_form") pillClass = "method-form";
                                else if (m.includes("portal") || m.includes("login")) pillClass = "method-portal";
                                else if (m.includes("both")) pillClass = "method-both";
                                else if (m.includes("email") || m.includes("e-mail")) pillClass = "method-email";
                                else if (m.includes("link") || m.includes("external")) pillClass = "method-external";
                                return `<td><span class="ab-method-pill ${pillClass}">${escapeHtml(val || appMethod || "-")}</span></td>`;
                            }

                            if (col === "validation_status" || col === "extraction_status") {
                                const st = val.toLowerCase();
                                let stClass = "status-no-contact";
                                let stLabel = val || "No Status";
                                if (st.includes("verified_email") || st === "email") {
                                    stClass = "status-verified-email";
                                    stLabel = "✓ Verified Email";
                                } else if (st.includes("verified_form") || st.includes("application_form")) {
                                    stClass = "status-verified-form";
                                    stLabel = "✓ Verified Form";
                                } else if (st.includes("verified_application_link") || st.includes("verified_link")) {
                                    stClass = "status-verified-link";
                                    stLabel = "✓ Verified Link";
                                } else if (st.includes("portal_login") || st.includes("portal")) {
                                    stClass = "status-portal";
                                    stLabel = "Portal Login";
                                } else if (st.includes("region_restricted")) {
                                    stClass = "status-region";
                                    stLabel = "Region Restricted";
                                } else if (st.includes("manual_review") || st.includes("manual_required")) {
                                    stClass = "status-manual-review";
                                    stLabel = "⚠ Manual Review";
                                } else if (st.includes("no_contact")) {
                                    stClass = "status-no-contact";
                                    stLabel = "No Contact";
                                }
                                return `<td><span class="ab-status-badge ${stClass}">${escapeHtml(stLabel)}</span></td>`;
                            }

                            if (col === "source") {
                                return `<td><span class="ab-source-pill" title="${escapeHtml(val)}">${escapeHtml(val || "-")}</span></td>`;
                            }

                            if (col === "has_form") {
                                const isTrue = val === "True" || val === "true" || val === "1" || r[col] === true;
                                return `<td><span class="ab-bool-badge ${isTrue ? 'is-true' : 'is-false'}">${isTrue ? 'Yes' : 'No'}</span></td>`;
                            }

                            if (
                                col === "direct_application_url" ||
                                col === "employer_website" ||
                                col === "employer_website_url" ||
                                col === "job_listing_url" ||
                                col === "apply_url" ||
                                col === "form_link" ||
                                col === "bewerbung_link" ||
                                col === "url"
                            ) {
                                return `<td>${formatUrlCell(val, col)}</td>`;
                            }

                            const cellClass = `ab-cell-text is-${col}`;
                            return `<td class="${cellClass}" title="${escapeHtml(val)}">${escapeHtml(val || "-")}</td>`;
                        }).join("")}
                    </tr>
                `;
            }).join("");
        }

        function formatColHeader(col) {
            const map = {
                title: "Profession / Title",
                company: "Company",
                location: "Location",
                city: "City",
                email: "Email Address",
                phone: "Telephone",
                contact_person: "Contact Person",
                arbeitsgeber: "Contact Person",
                anrede: "Salutation",
                application_method: "Application Method",
                bewerbung_art: "Method",
                direct_application_url: "Direct Application URL",
                employer_website: "Employer Website",
                employer_website_url: "Employer Website",
                job_listing_url: "Job Listing Link",
                apply_url: "Apply Link",
                form_link: "Form Link",
                bewerbung_link: "Application Link",
                source: "Source Portal",
                start_date: "Start Date",
                published_date: "Published Date",
                vacancies: "Vacancies",
                salary: "Salary",
                validation_status: "Validation Status",
                validation_reason: "Validation Reason",
                application_url_type: "URL Type",
                has_form: "Has Online Form",
                required_documents: "Documents",
                extraction_status: "Status",
                postal_code: "PLZ",
            };
            return map[col] || col.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
        }

        function closePreview() {
            if (previewModal) previewModal.hidden = true;
            if (previewSearch) previewSearch.value = "";
            if (modalDialog) modalDialog.classList.remove("is-maximized");
            if (maximizeLabel) maximizeLabel.textContent = "Expand";
            if (colDropdownMenu) colDropdownMenu.hidden = true;
            currentPreviewRows = [];
            currentFilteredRows = [];
        }

        // Search inside preview across all columns
        if (previewSearch) {
            previewSearch.addEventListener("input", (e) => {
                const q = e.target.value.toLowerCase().trim();
                if (!q) {
                    currentFilteredRows = currentPreviewRows;
                    renderPreviewRows(currentPreviewRows);
                    updateCounterText();
                    return;
                }
                currentFilteredRows = currentPreviewRows.filter(row => {
                    return Object.values(row).some(v => String(v || "").toLowerCase().includes(q));
                });
                renderPreviewRows(currentFilteredRows);
                updateCounterText();
            });
        }

        // Maximize / Expand button handler
        if (previewMaximizeBtn) {
            previewMaximizeBtn.addEventListener("click", () => {
                if (!modalDialog) return;
                const isMax = modalDialog.classList.toggle("is-maximized");
                if (maximizeLabel) {
                    maximizeLabel.textContent = isMax ? "Collapse" : "Expand";
                }
            });
        }

        // Column View Mode Toggle: All Columns
        if (colModeAllBtn) {
            colModeAllBtn.addEventListener("click", () => {
                colDisplayMode = "all";
                activeCols = [...currentPreviewCols];
                syncColumnModeButtons();
                updateDropdownCheckboxes();
                updateCounterText();
                renderPreviewRows(currentFilteredRows);
            });
        }

        // Column View Mode Toggle: Compact (6)
        if (colModeCompactBtn) {
            colModeCompactBtn.addEventListener("click", () => {
                colDisplayMode = "compact";
                activeCols = getCompactCols(currentPreviewCols);
                syncColumnModeButtons();
                updateDropdownCheckboxes();
                updateCounterText();
                renderPreviewRows(currentFilteredRows);
            });
        }

        // Column Dropdown Toggle
        if (colDropdownBtn) {
            colDropdownBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                if (colDropdownMenu) {
                    colDropdownMenu.hidden = !colDropdownMenu.hidden;
                }
            });
        }

        // Column Quick Actions: Select All
        if (colSelectAllBtn) {
            colSelectAllBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                colDisplayMode = "all";
                activeCols = [...currentPreviewCols];
                syncColumnModeButtons();
                updateDropdownCheckboxes();
                updateCounterText();
                renderPreviewRows(currentFilteredRows);
            });
        }

        // Column Quick Actions: Reset (Compact)
        if (colSelectResetBtn) {
            colSelectResetBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                colDisplayMode = "compact";
                activeCols = getCompactCols(currentPreviewCols);
                syncColumnModeButtons();
                updateDropdownCheckboxes();
                updateCounterText();
                renderPreviewRows(currentFilteredRows);
            });
        }

        // Close column dropdown on outside click
        document.addEventListener("click", (e) => {
            if (colDropdownMenu && !colDropdownMenu.hidden) {
                if (!colDropdownMenu.contains(e.target) && !colDropdownBtn.contains(e.target)) {
                    colDropdownMenu.hidden = true;
                }
            }
        });

        if (previewCloseBtn) previewCloseBtn.addEventListener("click", closePreview);
        if (previewFooterClose) previewFooterClose.addEventListener("click", closePreview);
        if (previewModal) {
            previewModal.addEventListener("click", (e) => {
                if (e.target === previewModal) closePreview();
            });
        }

        // Clear Data (empties scraped dataset while keeping Excel schema & catalog card)
        async function clearProfessionData(filename, catalogId, domainTitle) {
            const label = domainTitle || filename;
            const confirmed = window.confirm(
                `Clear scraped data for "${label}"?\n\nThis will empty the scraped leads in "${filename}" while preserving its Excel schema and resetting the profession to "Not Scraped Yet". Other professions and historical search runs will not be affected.`
            );
            if (!confirmed) return;

            try {
                if (selectedFiles.has(filename)) clearMergeSelection();
                const res = await fetchJson(`/api/ausbildungen/file/${encodeURIComponent(filename)}/clear`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ confirm: true, catalog_id: catalogId || "" }),
                });
                if (!res.success) {
                    throw new Error(res.message || "Failed to clear dataset");
                }
                allFiles = allFiles.map(f => {
                    if (f.filename === filename || (catalogId && f.catalog_id === catalogId)) {
                        return res.card || {
                            ...f,
                            scraped: false,
                            status: "not_scraped",
                            row_count: 0,
                            row_count_display: "0",
                            size_kb: 0,
                            modified_at: "",
                        };
                    }
                    return f;
                });
                renderGrid();
                window.dispatchEvent(new CustomEvent("ausbildungDatasetsChanged", {
                    detail: { files: allFiles, updatedAt: new Date().toISOString() }
                }));
                setStatus(`✓ Cleared scraped data for "${label}".`, false);
            } catch (err) {
                setStatus(`Error clearing dataset: ${err.message}`, true);
                await loadFiles();
            }
        }

        // Batch Merge Files
        async function runBatchMerge() {
            const item = getSelectedProfessionItem();
            const fileList = getMergeGroup(item);
            if (fileList.length < 2) {
                clearMergeSelection();
                updateBatchBar();
                alert("Merging is only available when at least 2 files exist for the same profession.");
                return;
            }

            const deleteSources = deleteSourcesCheckbox ? deleteSourcesCheckbox.checked : false;
            const professionTitle = formatDomainTitle(item.domain_name, item);

            const confirmMsg = `Merge ${fileList.length} "${professionTitle}" files into a single deduplicated dataset?\n\n${fileList.join("\n")}` +
                (deleteSources ? "\n\nSource files will be permanently deleted after deduplication." : "\n\nSource files will be preserved.");

            if (!window.confirm(confirmMsg)) return;

            btnBatchMerge.disabled = true;
            btnBatchMerge.textContent = "Merging...";

            try {
                const res = await fetchJson("/api/ausbildungen/merge", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        filenames: fileList,
                        delete_sources: deleteSources,
                    }),
                });

                if (!res.success) {
                    throw new Error(res.message || "Merge failed");
                }

                clearMergeSelection();
                if (deleteSourcesCheckbox) deleteSourcesCheckbox.checked = false;
                setStatus(`✓ ${res.message} (New file: ${res.merged_filename})`, false);
                await loadFiles();
            } catch (err) {
                setStatus(`Merge error: ${err.message}`, true);
            } finally {
                btnBatchMerge.disabled = false;
                btnBatchMerge.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 3v3a2 2 0 0 1-2 2H3m18 0h-3a2 2 0 0 1-2-2V3m0 18v-3a2 2 0 0 1 2-2h3M3 16h3a2 2 0 0 1 2 2v3"></path></svg> <span>Merge &amp; Deduplicate</span>';
            }
        }

        // Crawler Update actions
        async function startUpdate(button, mode = "incremental") {
            const card = button.closest("[data-export-card]");
            const filename = String((card && card.dataset.filename) || "").trim();
            const statusNodeLocal = card && card.querySelector("[data-update-status]");
            const progressWrap = card && card.querySelector("[data-update-progress]");
            const progressFill = card && card.querySelector("[data-progress-fill]");

            if (!card || !filename || !statusNodeLocal) return;

            setRunningState(card);
            statusNodeLocal.hidden = false;
            statusNodeLocal.className = "update-status";
            if (mode === "clean") {
                statusNodeLocal.textContent = "Bereinige & dedupliziere...";
            } else if (mode === "enrich") {
                statusNodeLocal.textContent = "Starte Anreicherung unvollständiger Zeilen...";
            } else {
                statusNodeLocal.textContent = "Suche nach neuen Stellen...";
            }
            if (progressWrap) {
                progressWrap.hidden = false;
                if (progressFill) progressFill.style.width = "6%";
            }

            try {
                const payload = await fetchJson("/api/ausbildungen/update", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ filename, mode }),
                });
                if (!payload.success || !payload.job_id) {
                    throw new Error(payload.message || "Failed to start update");
                }

                card.dataset.jobId = String(payload.job_id);
                await pollJob(String(payload.job_id), filename);
            } catch (error) {
                setIdleState(card);
                statusNodeLocal.className = "update-status error";
                statusNodeLocal.textContent = error.message || "Failed to start update.";
            }
        }

        async function stopUpdate(button) {
            const card = button.closest("[data-export-card]");
            const jobId = String((card && card.dataset.jobId) || "").trim();
            const statusNodeLocal = card && card.querySelector("[data-update-status]");

            if (!card || !jobId || !statusNodeLocal) return;

            button.disabled = true;
            button.textContent = "Stopping...";

            try {
                const payload = await fetchJson(`/api/ausbildungen/update/${encodeURIComponent(jobId)}/stop`, {
                    method: "POST",
                });
                if (!payload.success) {
                    throw new Error(payload.message || "Failed to request stop");
                }
                statusNodeLocal.className = "update-status";
                statusNodeLocal.textContent = "Requesting stop...";
            } catch (error) {
                button.disabled = false;
                button.textContent = "Stop updating";
                statusNodeLocal.className = "update-status error";
                statusNodeLocal.textContent = error.message || "Failed to request stop.";
            }
        }

        // Event Listeners
        // 1. Grid Interactions (delegated)
        filesRoot.addEventListener("click", (event) => {
            const card = event.target.closest("[data-export-card]");
            const filename = card ? card.dataset.filename : "";

            // Update mode dropdown toggle
            const menuToggle = event.target.closest("[data-update-menu-toggle]");
            if (menuToggle && card) {
                event.stopPropagation();
                const menu = card.querySelector("[data-update-menu]");
                const wasOpen = menu && !menu.hidden;
                filesRoot.querySelectorAll("[data-update-menu]").forEach(m => { m.hidden = true; });
                if (menu) menu.hidden = Boolean(wasOpen);
                return;
            }

            // Update mode option click
            const modeItem = event.target.closest("[data-update-mode]");
            if (modeItem && card) {
                event.stopPropagation();
                const chosenMode = modeItem.dataset.updateMode || "incremental";
                const menu = card.querySelector("[data-update-menu]");
                if (menu) menu.hidden = true;
                startUpdate(modeItem, chosenMode).catch(() => {});
                return;
            }

            // Checkbox click
            const checkbox = event.target.closest("[data-select-card]");
            if (checkbox && card) {
                const catalogId = card.dataset.catalogId || "";
                const item = allFiles.find(f => String(f.catalog_id || "") === catalogId);
                if (checkbox.checked && canMergeItem(item)) {
                    selectProfessionForMerge(item);
                } else {
                    clearMergeSelection();
                }
                renderGrid();
                return;
            }

            // Anschreiben button (auto-loads Leads List into /create-anschreibens)
            const anschreibenBtn = event.target.closest("[data-anschreiben-btn]");
            if (anschreibenBtn && filename) {
                try {
                    window.sessionStorage.setItem("anschreiben:pending-filename", filename);
                } catch (_e) {}
                window.location.href = `/create-anschreibens?filename=${encodeURIComponent(filename)}`;
                return;
            }

            // Preview button
            const previewBtn = event.target.closest("[data-preview-btn]");
            if (previewBtn && filename) {
                openPreview(filename);
                return;
            }

            // Clear Data button
            const clearBtn = event.target.closest("[data-clear-btn]");
            if (clearBtn && filename) {
                const catalogId = card ? String(card.dataset.catalogId || "") : "";
                const domainTitle = card ? String(card.dataset.searchKeyword || "") : "";
                clearProfessionData(filename, catalogId, domainTitle);
                return;
            }

            // Update button (default incremental mode)
            const updateButton = event.target.closest("[data-update-button]");
            if (updateButton) {
                startUpdate(updateButton, "incremental").catch(() => {});
                return;
            }

            // Scrape in Search button (prefills Find Emails and navigates to search section)
            const scrapeSearchBtn = event.target.closest("[data-scrape-search-btn]");
            if (scrapeSearchBtn && card) {
                const kw = String(card.dataset.searchKeyword || "").trim();
                const kwInput = document.getElementById("keyword");
                const modeAusbildung = document.getElementById("mode_ausbildung");
                if (modeAusbildung) {
                    modeAusbildung.checked = true;
                }
                if (kwInput && kw) {
                    kwInput.value = kw;
                    kwInput.dispatchEvent(new Event("input", { bubbles: true }));
                }
                const searchNavLink = document.querySelector('[data-section-link="search"]');
                if (searchNavLink) {
                    searchNavLink.click();
                } else {
                    window.location.href = "/";
                }
                return;
            }

            // LinkedIn card quick-scrape button
            const liBtn = event.target.closest("[data-linkedin-scrape-btn]");
            if (liBtn && card) {
                const catId = String(card.dataset.catalogId || "").trim();
                liStart(catId || "").catch(() => {});
                return;
            }

            // Stop button
            const stopButton = event.target.closest("[data-stop-button]");
            if (stopButton) {
                stopUpdate(stopButton).catch(() => {});
            }
        });

        document.addEventListener("click", (event) => {
            if (!event.target.closest("[data-update-split]")) {
                filesRoot.querySelectorAll("[data-update-menu]").forEach(m => { m.hidden = true; });
            }
        });

        // 2. Toolbar & Filters
        if (searchInput) {
            searchInput.addEventListener("input", (e) => {
                searchQuery = e.target.value.trim();
                if (searchClearBtn) searchClearBtn.hidden = !searchQuery;
                renderGrid();
            });
        }

        if (searchClearBtn) {
            searchClearBtn.addEventListener("click", () => {
                if (searchInput) searchInput.value = "";
                searchQuery = "";
                searchClearBtn.hidden = true;
                renderGrid();
            });
        }

        if (statusPillsRoot) {
            statusPillsRoot.addEventListener("click", (e) => {
                const pill = e.target.closest(".ab-status-pill");
                if (!pill) return;
                activeStatus = pill.dataset.statusFilter || "all";
                renderGrid();
            });
        }

        if (topicChipsRoot) {
            topicChipsRoot.addEventListener("click", (e) => {
                const chip = e.target.closest(".ab-chip");
                if (!chip) return;
                activeTopic = chip.dataset.topic || "all";
                renderGrid();
            });
        }

        if (sortSelect) {
            sortSelect.addEventListener("change", (e) => {
                sortBy = e.target.value || "catalog";
                renderGrid();
            });
        }

        function setViewMode(mode) {
            viewMode = mode === "table" ? "table" : "grid";
            if (viewGridBtn) viewGridBtn.classList.toggle("is-active", viewMode === "grid");
            if (viewTableBtn) viewTableBtn.classList.toggle("is-active", viewMode === "table");
            renderGrid();
        }

        if (viewGridBtn) {
            viewGridBtn.addEventListener("click", () => setViewMode("grid"));
        }

        if (viewTableBtn) {
            viewTableBtn.addEventListener("click", () => setViewMode("table"));
        }

        // 3. Batch Merge Bar
        // "Select all" is intentionally not supported: it would select files of
        // different professions, which must never be merged together.

        if (btnClearSelection) {
            btnClearSelection.addEventListener("click", () => {
                clearMergeSelection();
                renderGrid();
            });
        }

        if (btnBatchMerge) {
            btnBatchMerge.addEventListener("click", runBatchMerge);
        }


        window.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && previewModal && !previewModal.hidden) {
                closePreview();
            }
        });

        window.addEventListener("beforeunload", stopAllPolls);

        return {
            show() {
                isVisible = true;
                baLoad();
                liLoad();
                loadFiles();
            },
            hide() {
                isVisible = false;
                clearTimeout(baTimer);
                clearTimeout(liTimer);
                stopAllPolls();
                closePreview();
            },
        };
    };

    window.SPASections = sections;
})();
