/**
 * Supabase Online-Bewerbungen SPA Section Controller
 * Complete Modern SaaS Redesign with 3 Views (Cards, Compact, Table),
 * Density & Column Controls, Advanced Filtering, Pagination,
 * Clean Document Management, and Application Details Drawer.
 */
(function () {
    const sections = window.SPASections || {};

    sections.createSupabaseSection = function createSupabaseSection() {
        const root = document.getElementById("supabase-section");
        if (!root) {
            return { show() {}, hide() {} };
        }

        // Core DOM Elements
        const statusNode = document.getElementById("supabase-status");
        const emptyState = document.getElementById("supabase-empty");
        const skeletonWrap = document.getElementById("supabase-skeleton");
        const refreshBtn = document.getElementById("supabase-refresh");
        const searchInput = document.getElementById("supabase-search");
        const searchClearBtn = document.getElementById("sp-search-clear");

        // Metrics Elements
        const metricTotal = document.getElementById("sp-metric-total");
        const metricPaid = document.getElementById("sp-metric-paid");
        const metricPaidSum = document.getElementById("sp-metric-paid-sum");
        const metricOpen = document.getElementById("sp-metric-open");
        const metricOpenSum = document.getElementById("sp-metric-open-sum");
        const metricDocs = document.getElementById("sp-metric-docs");

        // View Mode Switcher
        const viewCardsBtn = document.getElementById("sp-view-cards-btn");
        const viewCompactBtn = document.getElementById("sp-view-compact-btn");
        const viewTableBtn = document.getElementById("sp-view-table-btn");
        const cardsView = document.getElementById("supabase-cards");
        const compactView = document.getElementById("sp-compact-view");
        const tableView = document.getElementById("sp-table-view");
        const tableBody = document.getElementById("sp-table-body");
        const tableSelectAll = document.getElementById("sp-table-select-all");

        // Customization Controls
        const sortSelect = document.getElementById("sp-sort-select");
        const columnsSelect = document.getElementById("sp-columns-select");
        const colsControlWrap = document.getElementById("sp-cols-control-wrap");
        const densitySelect = document.getElementById("sp-density-select");
        const colVisibilityBtn = document.getElementById("sp-col-visibility-btn");
        const colVisibilityMenu = document.getElementById("sp-col-visibility-menu");
        const resetPrefsBtn = document.getElementById("sp-reset-prefs-btn");

        // Filter Elements
        const filterToggleBtn = document.getElementById("sp-filter-toggle-btn");
        const filterDrawer = document.getElementById("sp-filter-drawer");
        const activeFilterCountBadge = document.getElementById("sp-active-filter-count");
        const activeFilterChips = document.getElementById("sp-active-filter-chips");
        const filterPack = document.getElementById("supabase-filter-pack");
        const filterLanguage = document.getElementById("supabase-filter-language");
        const filterPayment = document.getElementById("sp-filter-payment");
        const filterField = document.getElementById("sp-filter-field");
        const filterBank = document.getElementById("sp-filter-bank");
        const filterDateFrom = document.getElementById("sp-filter-date-from");
        const filterDateTo = document.getElementById("sp-filter-date-to");
        const filterClearAllBtn = document.getElementById("sp-filter-clear-all");
        const emptyResetBtn = document.getElementById("sp-empty-reset-btn");

        // Export Dropdown
        const exportBtn = document.getElementById("sp-export-btn");
        const exportMenu = document.getElementById("sp-export-menu");

        // Pagination Elements
        const paginationBar = document.getElementById("sp-pagination");
        const pageSizeSelect = document.getElementById("sp-page-size-select");
        const pageInfo = document.getElementById("sp-page-info");
        const pageFirstBtn = document.getElementById("sp-page-first");
        const pagePrevBtn = document.getElementById("sp-page-prev");
        const pageNextBtn = document.getElementById("sp-page-next");
        const pageLastBtn = document.getElementById("sp-page-last");
        const pageNumbers = document.getElementById("sp-page-numbers");

        // Details Drawer Elements
        const drawerBackdrop = document.getElementById("sp-drawer-backdrop");
        const detailsDrawer = document.getElementById("sp-details-drawer");
        const drawerCloseBtn = document.getElementById("sp-drawer-close");
        const dAvatar = document.getElementById("sp-drawer-avatar");
        const dName = document.getElementById("sp-drawer-name");
        const dStatusPill = document.getElementById("sp-drawer-status-pill");
        const dPackTag = document.getElementById("sp-drawer-pack-tag");
        const dLangTag = document.getElementById("sp-drawer-lang-tag");
        const dDossierPill = document.getElementById("sp-drawer-dossier-pill");
        const dTabDocBadge = document.getElementById("sp-tab-doc-badge");
        const dTabPayDot = document.getElementById("sp-tab-pay-dot");
        const dFullName = document.getElementById("sp-d-fullname");
        const dId = document.getElementById("sp-d-id");
        const dEmail = document.getElementById("sp-d-email");
        const dWhatsapp = document.getElementById("sp-d-whatsapp");
        const dField = document.getElementById("sp-d-field");
        const dLanguage = document.getElementById("sp-d-language");
        const dPack = document.getElementById("sp-d-pack");
        const dPrice = document.getElementById("sp-d-price");
        const dBank = document.getElementById("sp-d-bank");
        const dPayBanner = document.getElementById("sp-d-pay-banner");
        const dPayStatusBadge = document.getElementById("sp-d-pay-status-badge");
        const dPayActionTitle = document.getElementById("sp-d-pay-action-title");
        const dPayHelper = document.getElementById("sp-d-pay-helper");
        const dPayToggleBtn = document.getElementById("sp-d-pay-toggle-btn");
        const dDocCount = document.getElementById("sp-d-doc-count");
        const dDocsContainer = document.getElementById("sp-d-docs-container");
        const dCreated = document.getElementById("sp-d-created");
        const dActivityImported = document.getElementById("sp-d-activity-imported");
        const dActivitySource = document.getElementById("sp-d-activity-source");
        const dActivityId = document.getElementById("sp-d-activity-id");
        const dActivityTimeline = document.getElementById("sp-d-activity-timeline");
        const dNextStepBtn = document.getElementById("sp-d-next-step-btn");
        const dEditBtn = document.getElementById("sp-d-edit-btn");
        const dDeleteBtn = document.getElementById("sp-d-delete-btn");
        const copyEmailBtn = document.getElementById("sp-copy-email");
        const copyWhatsappBtn = document.getElementById("sp-copy-whatsapp");
        const copyIdBtn = document.getElementById("sp-copy-id");
        const dOnboardContainer = document.getElementById("sp-d-onboard-container");
        const dOnboardBtn = document.getElementById("sp-d-onboard-btn");
        const drawerBody = detailsDrawer ? detailsDrawer.querySelector(".sp-drawer-body") : null;
        const drawerTabButtons = detailsDrawer ? Array.from(detailsDrawer.querySelectorAll("[data-drawer-tab]")) : [];
        const drawerTabPanels = detailsDrawer ? Array.from(detailsDrawer.querySelectorAll("[data-drawer-panel]")) : [];

        const APPLICATION_STORAGE_PREFIX = "create-anschreibens:application:";
        const LAST_APPLICATION_KEY = "create-anschreibens:last-application";
        const STORAGE_BUCKET = "applications";
        const SIGNED_URL_TTL_SECONDS = 60 * 60;
        const PREFS_STORAGE_KEY = "jobscout_supabase_view_prefs";

        // Application State
        let allApplications = [];
        let hasLoaded = false;
        let isLoading = false;
        const pendingDeletes = new Set();
        const signedDocumentCache = new Map();
        const selectedIds = new Set();
        let activeApplicant = null;
        let activeDrawerTab = "overview";
        let onboardingRecords = {};
        const importingIds = new Set();

        // User Preferences with Defaults
        const defaultPreferences = {
            viewMode: "cards",        // 'cards' | 'compact' | 'table'
            density: "comfortable",   // 'compact' | 'comfortable' | 'detailed'
            columns: "auto",          // 'auto' | '2' | '3' | '4' | '5'
            sortBy: "date-desc",      // 'date-desc' | 'date-asc' | 'name-asc' | 'name-desc' | 'paid-first' | 'open-first'
            pageSize: 25,             // 10, 25, 50, 100, 'all'
            currentPage: 1,
            visibleColumns: {
                field: true,
                language: true,
                pack: true,
                bank: true,
                documents: true,
                date: true,
                status: true
            }
        };

        let preferences = loadPreferences();

        function loadPreferences() {
            try {
                const saved = localStorage.getItem(PREFS_STORAGE_KEY);
                if (saved) {
                    const parsed = JSON.parse(saved);
                    return {
                        ...defaultPreferences,
                        ...parsed,
                        visibleColumns: { ...defaultPreferences.visibleColumns, ...(parsed.visibleColumns || {}) }
                    };
                }
            } catch (_) {}
            return { ...defaultPreferences };
        }

        function savePreferences() {
            try {
                localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(preferences));
            } catch (_) {}
        }

        function getSupabaseClient() {
            if (!window.AppSupabase || typeof window.AppSupabase.getClient !== "function") {
                throw new Error("Supabase client helper is not available.");
            }
            return window.AppSupabase.getClient();
        }

        function escapeHtml(str) {
            return String(str ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
        }

        function isMissingVal(val) {
            const s = String(val || "").trim();
            return !s || s === "N/A" || s === "k. A." || s === "—";
        }

        function getInitials(name) {
            const parts = String(name || "").trim().split(/\s+/);
            if (!parts.length || !parts[0]) return "??";
            if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
            return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
        }

        function formatCreatedAt(value) {
            if (!value) return "N/A";
            const date = new Date(value);
            if (Number.isNaN(date.getTime())) return "N/A";
            return new Intl.DateTimeFormat("en-GB", {
                day: "2-digit",
                month: "short",
                year: "numeric",
                hour: "2-digit",
                minute: "2-digit"
            }).format(date);
        }

        function getPriceForPack(pack) {
            const normalized = String(pack || "").toLowerCase();
            if (normalized.includes("1000")) return "400 DH";
            if (normalized.includes("500")) return "200 DH";
            return "N/A";
        }

        function getNumericPrice(pack) {
            const normalized = String(pack || "").toLowerCase();
            if (normalized.includes("1000")) return 400;
            if (normalized.includes("500")) return 200;
            return 0;
        }

        function formatFileSize(bytes) {
            const num = Number(bytes);
            if (!Number.isFinite(num) || num <= 0) return "";
            if (num < 1024) return `${num} B`;
            if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
            return `${(num / (1024 * 1024)).toFixed(2)} MB`;
        }

        function getFileTypeInfo(filenameOrPath, mimeType = "") {
            const clean = String(filenameOrPath || "").split("?")[0].trim();
            const extMatch = clean.match(/\.([a-zA-Z0-9]{1,8})$/);
            const ext = extMatch ? extMatch[1].toUpperCase() : (mimeType ? mimeType.split("/").pop().toUpperCase() : "FILE");
            const typeMap = {
                PDF: "PDF Document",
                DOC: "Word Document",
                DOCX: "Word Document",
                JPG: "JPEG Image",
                JPEG: "JPEG Image",
                PNG: "PNG Image",
                WEBP: "WebP Image",
                TXT: "Text File",
                ZIP: "ZIP Archive"
            };
            return {
                ext: ext.slice(0, 6),
                typeLabel: typeMap[ext] || `${ext} File`
            };
        }

        /**
         * Clean Document Filename Mapper:
         * Maps raw storage paths or UUID-prefixed filenames to readable English document names
         * while preserving the original filename for display and tooltips.
         */
        function getHumanDocumentName(path) {
            const clean = String(path || "").split("?")[0].trim();
            const rawFilename = clean.split("/").pop() || clean || "Document.pdf";
            const extMatch = rawFilename.match(/\.[a-zA-Z0-9]{1,8}$/);
            const ext = extMatch ? extMatch[0].toLowerCase() : ".pdf";
            const lower = rawFilename.toLowerCase();

            if (lower.includes("cv") || lower.includes("lebenslauf") || lower.includes("resume")) {
                return `Resume / CV${ext}`;
            }
            if (lower.includes("sprache") || lower.includes("zertifikat") || lower.includes("goethe") || lower.includes("telc") || lower.includes("osd") || lower.includes("language")) {
                if (lower.includes("b2")) return `Language Certificate (B2)${ext}`;
                if (lower.includes("b1")) return `Language Certificate (B1)${ext}`;
                if (lower.includes("c1")) return `Language Certificate (C1)${ext}`;
                if (lower.includes("a2")) return `Language Certificate (A2)${ext}`;
                return `Language Certificate${ext}`;
            }
            if (lower.includes("motivation") || lower.includes("anschreiben") || lower.includes("cover")) {
                return `Cover Letter${ext}`;
            }
            if (lower.includes("zeugnis") || lower.includes("diplom") || lower.includes("abitur") || lower.includes("bachelor") || lower.includes("master") || lower.includes("certificate") || lower.includes("degree")) {
                return `Degree / Certificate${ext}`;
            }
            if (lower.includes("pass") || lower.includes("ausweis") || lower.includes("id")) {
                return `Identity Document${ext}`;
            }

            // Fallback: strip leading UUIDs/hashes (36 chars) or timestamps
            const stripped = rawFilename
                .replace(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}[_-]?/i, "")
                .replace(/^\d{10,14}[_-]?/, "");

            return stripped || `Document${ext}`;
        }

        function renderOnboardingAction(app, isCompact = false) {
            if (importingIds.has(app.id)) {
                return `
                    <button type="button" class="sp-btn-action-onboard is-loading" disabled>
                        <span class="sp-spin-inline">&#9696;</span> <span>Importing...</span>
                    </button>
                `;
            }
            if (!app.is_payed) {
                return `<button type="button" class="sp-onboard-pill is-pending" data-action="details" data-app-id="${escapeHtml(app.id)}" title="Payment must be verified before importing (Click for details)" style="cursor: pointer; background: #f1f5f9; border: 1px dashed #cbd5e1;">Payment Pending</button>`;
            }

            const rec = onboardingRecords[app.id];
            if (rec && (rec.status === "READY" || rec.status === "PROFILE_REVIEW_REQUIRED" || rec.jobscout_client_id)) {
                const clientId = escapeHtml(rec.jobscout_client_id || "");
                return `
                    <span class="sp-onboard-badge is-imported" title="Candidate profile exists in JobScout">&#10003; Imported</span>
                    <button type="button" class="sp-btn-link-profile" data-action="open-candidate" data-client-id="${clientId}" title="Open in Autofill Hub">Open Profile &rarr;</button>
                `;
            }

            const label = (rec && rec.status === "IMPORT_FAILED") ? "Retry Import" : "Import Candidate";
            return `
                <button type="button" class="sp-btn-action-onboard" data-action="onboard" data-app-id="${escapeHtml(app.id)}" title="Start automated onboarding in JobScout">
                    <span>${label}</span>
                </button>
            `;
        }

        function normalizeDocumentPaths(value) {
            if (!Array.isArray(value)) return [];
            return value.map(entry => {
                if (typeof entry === "string") return entry.trim();
                if (entry && typeof entry === "object") return String(entry.path || entry.storagePath || entry.name || "").trim();
                return "";
            }).filter(Boolean);
        }

        function extractDocumentMetadataMap(value) {
            const metaMap = {};
            if (!Array.isArray(value)) return metaMap;
            value.forEach(entry => {
                if (entry && typeof entry === "object") {
                    const p = String(entry.path || entry.storagePath || entry.name || "").trim();
                    if (p) {
                        metaMap[p] = {
                            size: entry.size ?? entry.fileSize ?? entry.file_size ?? null,
                            mimeType: entry.mimeType || entry.mime_type || entry.type || "",
                            originalName: entry.originalName || entry.original_name || entry.fileName || entry.name || ""
                        };
                    }
                }
            });
            return metaMap;
        }

        function normalizeApplication(row) {
            const documents = normalizeDocumentPaths(row.documents);
            const documentMeta = extractDocumentMetadataMap(row.documents);
            const createdAt = row.created_at || "";
            const fullName = String(row.full_name || "").trim() || "Unnamed Candidate";
            const field = String(row.field || "").trim() || "N/A";
            const pack = String(row.pack || "").trim() || "N/A";
            const languageLevel = String(row.language_level || "").trim() || "N/A";

            return {
                id: String(row.id || "").trim(),
                source_label: "Supabase",
                full_name: fullName,
                fullName: fullName,
                email: String(row.email || "").trim() || "N/A",
                whatsapp: String(row.whatsapp || "").trim() || "N/A",
                bank: String(row.bank || "").trim() || "N/A",
                language_level: languageLevel,
                languageLevel: !isMissingVal(languageLevel) ? languageLevel : "",
                field: field,
                bereich: !isMissingVal(field) ? field : "",
                pack: pack,
                bewerbungen: !isMissingVal(pack) ? pack : "",
                price: getPriceForPack(pack),
                numeric_price: getNumericPrice(pack),
                documents: documents,
                document_meta: documentMeta,
                document_count: documents.length,
                created_at: createdAt,
                created_at_display: formatCreatedAt(createdAt),
                sort_time: createdAt ? new Date(createdAt).getTime() || 0 : 0,
                is_payed: Boolean(row.is_payed),
                raw: row,
            };
        }

        function setStatus(message, isError) {
            if (!statusNode) return;
            const value = String(message || "").trim();
            statusNode.hidden = !value;
            statusNode.textContent = value;
            statusNode.classList.toggle("is-error", Boolean(isError));
            if (!isError && value) {
                setTimeout(() => {
                    if (statusNode.textContent === value) statusNode.hidden = true;
                }, 3500);
            }
        }

        function setLoading(loading) {
            isLoading = Boolean(loading);
            if (skeletonWrap) skeletonWrap.hidden = !isLoading;
            if (emptyState) emptyState.hidden = true;
            if (refreshBtn) {
                refreshBtn.disabled = isLoading;
                refreshBtn.innerHTML = isLoading
                    ? '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" class="sp-spin"><path d="M23 4v6h-6"></path><path d="M1 20v-6h6"></path><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg> <span>Loading...</span>'
                    : '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M23 4v6h-6"></path><path d="M1 20v-6h6"></path><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path></svg> <span>Refresh</span>';
            }
        }

        // --- Lazy Signed Document Generator ---
        async function getSignedDocument(path, metaHint = null) {
            const normalized = String(path || "").trim();
            if (!normalized) return null;

            if (signedDocumentCache.has(normalized)) {
                return signedDocumentCache.get(normalized);
            }

            const client = await getSupabaseClient();
            const response = await client.storage
                .from(STORAGE_BUCKET)
                .createSignedUrl(normalized, SIGNED_URL_TTL_SECONDS);

            if (response.error) throw response.error;

            const rawName = (metaHint && metaHint.originalName) || normalized.split("/").pop() || normalized;
            const fileInfo = getFileTypeInfo(rawName, metaHint ? metaHint.mimeType : "");
            const sizeBytes = metaHint ? metaHint.size : null;

            const signedDoc = {
                path: normalized,
                name: getHumanDocumentName(normalized),
                rawName: rawName,
                ext: fileInfo.ext,
                typeLabel: fileInfo.typeLabel,
                sizeLabel: formatFileSize(sizeBytes),
                url: response.data.signedUrl,
                downloadURL: response.data.signedUrl
            };

            signedDocumentCache.set(normalized, signedDoc);
            return signedDoc;
        }

        // --- Filter & Sort Logic ---
        function getFilteredAndSortedApplications() {
            const searchTerm = String(searchInput?.value || "").toLowerCase().trim();
            const packVal = String(filterPack?.value || "").trim();
            const langVal = String(filterLanguage?.value || "").trim();
            const payVal = String(filterPayment?.value || "").trim();
            const fieldVal = String(filterField?.value || "").trim();
            const bankVal = String(filterBank?.value || "").trim();
            const dateFrom = filterDateFrom?.value ? new Date(filterDateFrom.value).getTime() : 0;
            const dateTo = filterDateTo?.value ? new Date(filterDateTo.value + "T23:59:59").getTime() : 0;

            const filtered = allApplications.filter(app => {
                if (searchTerm) {
                    const matches = [
                        app.full_name,
                        app.email,
                        app.whatsapp,
                        app.field,
                        app.bank
                    ].some(val => String(val || "").toLowerCase().includes(searchTerm));
                    if (!matches) return false;
                }

                if (packVal && app.pack !== packVal) return false;
                if (langVal && app.language_level !== langVal) return false;
                if (payVal === "paid" && !app.is_payed) return false;
                if (payVal === "unpaid" && app.is_payed) return false;
                if (fieldVal && app.field !== fieldVal) return false;
                if (bankVal && app.bank !== bankVal) return false;
                if (dateFrom && app.sort_time < dateFrom) return false;
                if (dateTo && app.sort_time > dateTo) return false;

                return true;
            });

            // Sorting
            filtered.sort((a, b) => {
                switch (preferences.sortBy) {
                    case "date-asc":
                        return a.sort_time - b.sort_time;
                    case "name-asc":
                        return a.full_name.localeCompare(b.full_name, "de");
                    case "name-desc":
                        return b.full_name.localeCompare(a.full_name, "de");
                    case "paid-first":
                        return (b.is_payed ? 1 : 0) - (a.is_payed ? 1 : 0);
                    case "open-first":
                        return (a.is_payed ? 1 : 0) - (b.is_payed ? 1 : 0);
                    case "date-desc":
                    default:
                        return b.sort_time - a.sort_time;
                }
            });

            return filtered;
        }

        // --- Summary Metrics Updates ---
        function updateSummaryMetrics(items) {
            const list = items || allApplications;
            const total = list.length;
            let paidCount = 0;
            let paidSum = 0;
            let openCount = 0;
            let openSum = 0;
            let docsCount = 0;

            list.forEach(app => {
                const price = app.numeric_price;
                if (app.is_payed) {
                    paidCount++;
                    paidSum += price;
                } else {
                    openCount++;
                    openSum += price;
                }
                docsCount += app.document_count;
            });

            if (metricTotal) metricTotal.textContent = total;
            if (metricPaid) metricPaid.textContent = paidCount;
            if (metricPaidSum) metricPaidSum.textContent = paidSum.toLocaleString("de-DE") + " DH";
            if (metricOpen) metricOpen.textContent = openCount;
            if (metricOpenSum) metricOpenSum.textContent = openSum.toLocaleString("de-DE") + " DH";
            if (metricDocs) metricDocs.textContent = docsCount;
        }

        // --- Dynamic Filter Options ---
        function updateFilterDropdownOptions() {
            if (filterPack) {
                const current = filterPack.value;
                const packs = Array.from(new Set(allApplications.map(a => a.pack).filter(p => !isMissingVal(p)))).sort();
                filterPack.innerHTML = '<option value="">All Packages</option>' + packs.map(p => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("");
                if (packs.includes(current)) filterPack.value = current;
            }

            if (filterField) {
                const current = filterField.value;
                const fields = Array.from(new Set(allApplications.map(a => a.field).filter(f => !isMissingVal(f)))).sort();
                filterField.innerHTML = '<option value="">All Fields</option>' + fields.map(f => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`).join("");
                if (fields.includes(current)) filterField.value = current;
            }

            if (filterBank) {
                const current = filterBank.value;
                const banks = Array.from(new Set(allApplications.map(a => a.bank).filter(b => !isMissingVal(b)))).sort();
                filterBank.innerHTML = '<option value="">All Payment Methods</option>' + banks.map(b => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`).join("");
                if (banks.includes(current)) filterBank.value = current;
            }
        }

        // --- Active Filter Chips Bar ---
        function updateActiveFilterChips() {
            if (!activeFilterChips) return;
            const chips = [];

            if (searchInput?.value.trim()) chips.push({ label: `Search: "${searchInput.value.trim()}"`, clear: () => { searchInput.value = ""; searchClearBtn.hidden = true; } });
            if (filterPack?.value) chips.push({ label: `Package: ${filterPack.value}`, clear: () => { filterPack.value = ""; } });
            if (filterLanguage?.value) chips.push({ label: `Language: ${filterLanguage.value}`, clear: () => { filterLanguage.value = ""; } });
            if (filterPayment?.value) chips.push({ label: `Status: ${filterPayment.value === "paid" ? "Paid" : "Open"}`, clear: () => { filterPayment.value = ""; } });
            if (filterField?.value) chips.push({ label: `Field: ${filterField.value}`, clear: () => { filterField.value = ""; } });
            if (filterBank?.value) chips.push({ label: `Method: ${filterBank.value}`, clear: () => { filterBank.value = ""; } });
            if (filterDateFrom?.value) chips.push({ label: `From: ${filterDateFrom.value}`, clear: () => { filterDateFrom.value = ""; } });
            if (filterDateTo?.value) chips.push({ label: `To: ${filterDateTo.value}`, clear: () => { filterDateTo.value = ""; } });

            if (activeFilterCountBadge) {
                activeFilterCountBadge.hidden = chips.length === 0;
                activeFilterCountBadge.textContent = chips.length;
            }

            if (!chips.length) {
                activeFilterChips.hidden = true;
                activeFilterChips.innerHTML = "";
                return;
            }

            activeFilterChips.hidden = false;
            activeFilterChips.innerHTML = chips.map((c, i) => `
                <span class="sp-chip">
                    <span>${escapeHtml(c.label)}</span>
                    <button type="button" class="sp-chip-remove" data-chip-idx="${i}" title="Remove filter">&times;</button>
                </span>
            `).join("") + '<button type="button" id="sp-chip-clear-all" class="sp-btn-link-sm">Clear all filters</button>';

            activeFilterChips.querySelectorAll("[data-chip-idx]").forEach(btn => {
                btn.addEventListener("click", () => {
                    const idx = Number(btn.dataset.chipIdx);
                    if (chips[idx]) chips[idx].clear();
                    preferences.currentPage = 1;
                    renderView();
                });
            });

            document.getElementById("sp-chip-clear-all")?.addEventListener("click", clearAllFilters);
        }

        function clearAllFilters() {
            if (searchInput) searchInput.value = "";
            if (searchClearBtn) searchClearBtn.hidden = true;
            if (filterPack) filterPack.value = "";
            if (filterLanguage) filterLanguage.value = "";
            if (filterPayment) filterPayment.value = "";
            if (filterField) filterField.value = "";
            if (filterBank) filterBank.value = "";
            if (filterDateFrom) filterDateFrom.value = "";
            if (filterDateTo) filterDateTo.value = "";
            preferences.currentPage = 1;
            renderView();
        }

        // =====================================================================
        // DATASET AVAILABILITY INTELLIGENCE & BADGE ENGINE
        // Matches client profession against existing JobScout Ausbildung datasets.
        // Statuses:
        // - "available" (Green "Available"): Matching Ausbildung dataset exists.
        // - "similar" (Yellow "Similar"): Related profession dataset exists.
        // - "missing" (Red "Unavailable"): No matching or related dataset exists.
        // =====================================================================

        const PROFESSION_CLUSTERS = {
            it: {
                name: "IT & Computer Science",
                tokens: ["fachinformatiker", "fachinformatikerin", "fachinformatik", "informatik", "informatiker", "informatikerin", "anwendungsentwicklung", "systemintegration", "daten- und prozessanalyse", "datenanalyse", "digitale vernetzung", "softwareentwickler", "softwareentwicklerin", "it-system", "it-system-management", "it-systemkaufmann", "it-systemkauffrau", "informatikkaufmann", "informatikkauffrau", "medieninformatik", "medieninformatiker", "fachberater", "webentwickler", "systemadministrator", "programmierer", "fachberater integrierte systeme"]
            },
            pflege_gesundheit: {
                name: "Nursing & Healthcare",
                tokens: ["pflegefachmann", "pflegefachfrau", "pflegefachkraft", "altenpfleger", "altenpflegerin", "gesundheits- und krankenpfleger", "krankenpfleger", "krankenschwester", "pflegehelfer", "pflegehelferin", "pflegeassistent", "notfallsanitaeter", "notfallsanitaeterin", "notfallsanitäter", "mfa", "medizinische fachangestellte", "zfa", "zmfa", "zahnmedizinische fachangestellte", "physiotherapeut", "physiotherapeutin", "ergotherapeut", "hebamme", "ota", "operationstechnischer assistent"]
            },
            gastronomie_ernaehrung: {
                name: "Hospitality & Culinary",
                tokens: ["koch", "kochin", "koechin", "koche", "koeche", "beikoch", "beikoechin", "chefkoch", "jungkoch", "kuechenchef", "gastronomiekoch", "diaetkoch", "restaurantfachmann", "restaurantfachfrau", "hotelfachmann", "hotelfachfrau", "fachkraft gastgewerbe", "gastronom", "baecker", "baeckerin", "konditor", "konditorin", "fleischer", "fleischerin", "metzger", "metzgerin", "fachverkaeufer lebensmittel"]
            },
            lager_logistik: {
                name: "Warehouse & Logistics",
                tokens: ["fachkraft fuer lagerlogistik", "lagerlogistik", "fachlagerist", "fachlageristin", "lagerist", "lageristin", "kommissionierer", "logistik", "spedition", "kaufmann fuer spedition", "kauffrau fuer spedition", "spedition und logistikdienstleistung", "berufskraftfahrer", "berufskraftfahrerin", "fachkraft f r lagerlogistik"]
            },
            wirtschaft_kaufmaennisch: {
                name: "Business & Administration",
                tokens: ["kaufmann", "kauffrau", "kaufleute", "industriekaufmann", "industriekauffrau", "industriekaufleute", "bueromanagement", "einzelhandel", "verkaeufer", "verkaeuferin", "grosshandel", "aussenhandel", "bankkaufmann", "bankkauffrau", "immobilienkaufmann", "immobilienkauffrau", "automobilkaufmann", "automobilkauffrau", "e-commerce", "steuerfachangestellter", "steuerfachangestellte", "verwaltungsfachangestellter", "handelsfachwirt"]
            },
            technik_elektro: {
                name: "Engineering & Skilled Trades",
                tokens: ["mechatroniker", "mechatronikerin", "kfz-mechatroniker", "kfz-mechatronikerin", "kraftfahrzeugmechatroniker", "industriemechaniker", "industriemechanikerin", "anlagenmechaniker", "anlagenmechanikerin", "konstruktionsmechaniker", "zerspanungsmechaniker", "elektroniker", "elektronikerin", "elektriker", "elektroinstallateur", "elektrotechnik", "schreiner", "schreinerin", "tischler", "tischlerin", "maler", "lackierer", "dachdecker", "zimmerer", "metallbauer", "feinwerkmechaniker"]
            }
        };

        const GENERIC_AFFIXES = new Set([
            "mann", "frau", "frauen", "leute", "fach", "kraft", "kraefte", "krafte",
            "helfer", "helferin", "assistent", "assistentin", "beruf", "ausbildung",
            "wesen", "dienst", "stelle"
        ]);

        const GERMAN_STOP_WORDS = new Set([
            "ausbildung", "ausbildungsplatz", "ausbildungsplaetze", "auszubildende", "auszubildender",
            "azubi", "azubis", "lehre", "lehrstelle", "duales", "studium", "stelle", "stellen",
            "platz", "job", "jobs", "fachkraft", "facharbeiter", "geselle", "praktikum", "zum",
            "zur", "als", "fur", "fuer", "im", "in", "am", "an", "der", "die", "das", "den",
            "dem", "des", "ein", "eine", "einen", "mit", "ohne", "und", "oder", "ab", "mwd",
            "wmd", "gn", "mfd"
        ]);

        let cachedDatasets = [];
        let datasetsLoaded = false;
        let lastDatasetFetchTime = 0;

        function normalizeUmlauts(str) {
            if (!str) return "";
            return String(str)
                .toLowerCase()
                .replace(/ä/g, "ae")
                .replace(/ö/g, "oe")
                .replace(/ü/g, "ue")
                .replace(/ß/g, "ss");
        }

        function cleanProfessionTokens(rawStr) {
            if (!rawStr) return [];
            const cleaned = normalizeUmlauts(
                String(rawStr)
                    .replace(/[\(\[\{][^\)\]\}]{1,10}[\)\]\}]/g, " ")
                    .replace(/\b(m\/w\/d|w\/m\/d|d\/m\/w|m\/f\/d|gn|mwd|wmd|dmw|mfd)\b/gi, " ")
                    .replace(/[^a-zA-Z0-9\-]+/g, " ")
            );
            return cleaned
                .split(/\s+/)
                .filter(w => w.length > 2 && !GERMAN_STOP_WORDS.has(w) && !GENERIC_AFFIXES.has(w));
        }

        function normalizeMorphology(w) {
            if (w.endsWith("innen")) return w.slice(0, -5);
            if (w.endsWith("in") && w.length > 4) return w.slice(0, -2);
            if (w.endsWith("frauen")) return w.slice(0, -6) + "mann";
            if (w.endsWith("frau")) return w.slice(0, -4) + "mann";
            if (w.endsWith("leute")) return w.slice(0, -5) + "mann";
            return w;
        }

        function isExactMorphologicalMatch(t1, t2) {
            const n1 = normalizeMorphology(t1);
            const n2 = normalizeMorphology(t2);
            if (n1 === n2) return true;
            if ((n1.startsWith("koch") || n1.startsWith("koech")) && (n2.startsWith("koch") || n2.startsWith("koech"))) return true;
            if (n1.startsWith("pflegefach") && n2.startsWith("pflegefach")) return true;
            if (n1.startsWith("fachinformatik") && n2.startsWith("fachinformatik")) return true;
            if (n1.includes("lagerlogistik") && n2.includes("lagerlogistik")) return true;
            return false;
        }

        function getClustersForTokens(tokens) {
            const matched = new Set();
            tokens.forEach(t => {
                if (GENERIC_AFFIXES.has(t) || t.length < 3) return;
                Object.entries(PROFESSION_CLUSTERS).forEach(([k, cl]) => {
                    for (const kw of cl.tokens) {
                        const normKw = normalizeUmlauts(kw);
                        if (t === normKw || (t.length >= 5 && (t.includes(normKw) || normKw.includes(t)))) {
                            matched.add(k);
                            break;
                        }
                    }
                });
            });
            return matched;
        }

        function formatProfessionTitle(str) {
            if (!str) return "";
            let s = String(str).trim();
            s = s.replace(/_/g, " ");
            s = s.replace(/\.[a-zA-Z0-9]+$/, "");
            s = s.replace(/_[0-9a-fA-F]{6,12}$/, "");
            s = s.replace(/\bf\s*r\b/gi, "für");
            return s.split(/\s+/).map(word => {
                if (/^(als|zum|zur|fuer|für|im|in|und|oder|von|der|die|das)$/i.test(word)) {
                    return word.toLowerCase();
                }
                return word.charAt(0).toUpperCase() + word.slice(1);
            }).join(" ");
        }

        function formatNumber(num) {
            if (num === null || num === undefined || isNaN(num)) return "0";
            return Number(num).toLocaleString("en-US");
        }

        function formatDateDisplay(val) {
            if (!val) return "N/A";
            if (typeof val === "string" && /^\d{2}\.\d{2}\.\d{4}/.test(val)) {
                return val;
            }
            try {
                const d = new Date(val);
                if (!isNaN(d.getTime())) {
                    const pad = n => String(n).padStart(2, "0");
                    return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}.${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
                }
            } catch (_) {}
            return String(val);
        }

        function getDatasetMatchForProfession(professionStr) {
            const query = String(professionStr || "").trim();
            if (!query || /^(k\.?\s*a\.?|n\/?a|undefined|null|bewerber|unnamed candidate)$/i.test(query)) {
                return {
                    status: "missing",
                    label: "Unavailable",
                    match_type: null,
                    matched_profession: null,
                    query_profession: query,
                    matched_dataset: null,
                    matched_datasets: [],
                    total_listings: 0,
                    details: "No matching dataset found."
                };
            }

            const clientTokens = cleanProfessionTokens(query);
            if (!clientTokens.length) {
                return {
                    status: "missing",
                    label: "Unavailable",
                    match_type: null,
                    matched_profession: null,
                    query_profession: query,
                    matched_dataset: null,
                    matched_datasets: [],
                    total_listings: 0,
                    details: "No matching dataset found."
                };
            }

            if (!cachedDatasets || !cachedDatasets.length) {
                return {
                    status: "missing",
                    label: "Unavailable",
                    match_type: null,
                    matched_profession: null,
                    query_profession: query,
                    matched_dataset: null,
                    matched_datasets: [],
                    total_listings: 0,
                    details: "No matching dataset found."
                };
            }

            // PASS 1: Direct / Exact Match ("available" -> Green "Available")
            const exactMatches = [];
            const seenExactFiles = new Set();

            for (const ds of cachedDatasets) {
                const fn = String(ds.filename || "").trim();
                if (fn && seenExactFiles.has(fn)) continue;

                const domain = normalizeUmlauts(ds.domain_name || ds.filename || "");
                const dsTokens = cleanProfessionTokens(domain);

                let matched = false;
                for (const cTok of clientTokens) {
                    for (const dTok of dsTokens) {
                        if (isExactMorphologicalMatch(cTok, dTok)) {
                            matched = true;
                            break;
                        }
                    }
                    if (matched) break;
                }

                // Substring inclusion for core root (>= 6 chars)
                if (!matched) {
                    for (const cTok of clientTokens) {
                        if (cTok.length >= 6 && domain.includes(cTok) && !GENERIC_AFFIXES.has(cTok)) {
                            matched = true;
                            break;
                        }
                    }
                }

                if (matched) {
                    exactMatches.push(ds);
                    if (fn) seenExactFiles.add(fn);
                }
            }

            if (exactMatches.length > 0) {
                const totalListings = exactMatches.reduce((acc, d) => acc + (Number(d.row_count) || 0), 0);
                const primaryDs = exactMatches[0];
                const matchedProf = primaryDs.domain_name || primaryDs.filename || query;
                return {
                    status: "available",
                    label: "Available",
                    match_type: "Exact",
                    matched_profession: formatProfessionTitle(matchedProf),
                    matched_dataset: primaryDs,
                    matched_datasets: exactMatches,
                    total_listings: totalListings,
                    details: `Matching dataset available (${totalListings} listings in ${exactMatches.length} file(s))`
                };
            }

            // PASS 2: Related / Cluster Match ("similar" -> Yellow "Similar")
            const clientClusters = getClustersForTokens(clientTokens);
            const similarMatches = [];
            const seenSimilarFiles = new Set();

            for (const ds of cachedDatasets) {
                const fn = String(ds.filename || "").trim();
                if (fn && seenSimilarFiles.has(fn)) continue;

                const domain = normalizeUmlauts(ds.domain_name || ds.filename || "");
                const dsTokens = cleanProfessionTokens(domain);
                const dsClusters = getClustersForTokens(dsTokens);

                let matched = false;
                for (const cl of clientClusters) {
                    if (dsClusters.has(cl)) {
                        matched = true;
                        break;
                    }
                }

                if (!matched) {
                    for (const cTok of clientTokens) {
                        for (const dTok of dsTokens) {
                            if (cTok.length >= 5 && dTok.length >= 5 && (cTok.startsWith(dTok.slice(0, 5)) || dTok.startsWith(cTok.slice(0, 5)))) {
                                matched = true;
                                break;
                            }
                        }
                        if (matched) break;
                    }
                }

                if (matched) {
                    similarMatches.push(ds);
                    if (fn) seenSimilarFiles.add(fn);
                }
            }

            if (similarMatches.length > 0) {
                const totalListings = similarMatches.reduce((acc, d) => acc + (Number(d.row_count) || 0), 0);
                const primaryDs = similarMatches[0];
                const matchedProf = primaryDs.domain_name || primaryDs.filename || query;
                return {
                    status: "similar",
                    label: "Similar",
                    match_type: "Similar",
                    matched_profession: formatProfessionTitle(matchedProf),
                    matched_dataset: primaryDs,
                    matched_datasets: similarMatches,
                    total_listings: totalListings,
                    details: `Related dataset available (${totalListings} listings in ${similarMatches.length} file(s))`
                };
            }

            // PASS 3: No Match ("missing" -> Red "Unavailable")
            return {
                status: "missing",
                label: "Unavailable",
                match_type: null,
                matched_profession: null,
                query_profession: query,
                matched_dataset: null,
                matched_datasets: [],
                total_listings: 0,
                details: "No matching dataset found."
            };
        }

        function renderDatasetAvailabilityBadge(fieldStr, extraId = "", locationStr = "") {
            const match = getDatasetMatchForProfession(fieldStr);
            const idAttr = extraId ? ` id="${escapeHtml(extraId)}"` : "";
            const locAttr = locationStr ? ` data-location="${escapeHtml(locationStr)}"` : "";
            const ariaLabel = `Dataset: ${match.label} - ${match.details || ""}`;
            return `
                <span class="sp-dataset-badge sp-dataset-badge--${match.status}" data-profession="${escapeHtml(fieldStr || "")}"${locAttr}${idAttr} tabindex="0" role="button" aria-haspopup="dialog" aria-label="${escapeHtml(ariaLabel)}">
                    <span class="sp-dataset-badge-dot"></span>
                    <span>${escapeHtml(match.label)}</span>
                </span>
            `;
        }

        // --- Tooltip Controller Engine ---
        let datasetTooltipEl = null;
        let activeTooltipBadge = null;
        let tooltipShowTimer = null;
        let tooltipHideTimer = null;

        function getOrCreateDatasetTooltip() {
            if (!datasetTooltipEl) {
                datasetTooltipEl = document.getElementById("sp-dataset-tooltip");
                if (!datasetTooltipEl) {
                    datasetTooltipEl = document.createElement("div");
                    datasetTooltipEl.id = "sp-dataset-tooltip";
                    datasetTooltipEl.className = "sp-dataset-tooltip";
                    datasetTooltipEl.setAttribute("role", "tooltip");
                    datasetTooltipEl.setAttribute("aria-hidden", "true");
                    document.body.appendChild(datasetTooltipEl);

                    datasetTooltipEl.addEventListener("mouseenter", () => {
                        clearTimeout(tooltipHideTimer);
                    });
                    datasetTooltipEl.addEventListener("mouseleave", () => {
                        scheduleHideTooltip(160);
                    });
                }
            }
            return datasetTooltipEl;
        }

        function renderTooltipContent(match, locationStr = "") {
            if (match.status === "missing") {
                const rawProfession = match.query_profession || "";
                const displayProfession = formatProfessionTitle(rawProfession) || "Profession";
                const locAttr = locationStr ? ` data-location="${escapeHtml(locationStr)}"` : "";
                return `
                    <div class="sp-dt-card sp-dt-card--missing">
                        <div class="sp-dt-header">
                            <div class="sp-dt-prof-title" title="${escapeHtml(displayProfession)}">
                                ${escapeHtml(displayProfession)}
                            </div>
                            <span class="sp-dt-badge sp-dt-badge--missing">
                                <span class="sp-dt-dot"></span> Unavailable
                            </span>
                        </div>
                        <div class="sp-dt-missing-body">
                            <div class="sp-dt-empty-msg">
                                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                                    <circle cx="12" cy="12" r="10"></circle>
                                    <line x1="12" y1="8" x2="12" y2="12"></line>
                                    <line x1="12" y1="16" x2="12.01" y2="16"></line>
                                </svg>
                                <span>No matching dataset found.</span>
                            </div>
                            <button type="button" class="sp-dt-action-btn" data-action="search-ausbildung" data-profession="${escapeHtml(rawProfession || displayProfession)}"${locAttr}>
                                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                                    <circle cx="11" cy="11" r="8"></circle>
                                    <line x1="21" y1="21" x2="16.65" y2="16.65"></line>
                                </svg>
                                <span>Search Ausbildung Now</span>
                            </button>
                        </div>
                    </div>
                `;
            }

            const isAvailable = match.status === "available";
            const badgeClass = isAvailable ? "sp-dt-badge--available" : "sp-dt-badge--similar";
            const matchTypeLabel = match.match_type || (isAvailable ? "Exact" : "Similar");
            const matchedProf = match.matched_profession || "Profession";
            const totalRows = Number(match.total_listings) || 0;
            const datasets = match.matched_datasets || (match.matched_dataset ? [match.matched_dataset] : []);
            const isMulti = datasets.length > 1;

            let latestDate = "N/A";
            if (datasets.length > 0) {
                const dates = datasets.map(d => d.modified_at).filter(Boolean);
                if (dates.length > 0) {
                    latestDate = formatDateDisplay(dates[0]);
                }
            }

            let datasetsHtml = "";
            if (isMulti) {
                datasetsHtml = `
                    <div class="sp-dt-section">
                        <div class="sp-dt-section-title">Related Datasets (${datasets.length}):</div>
                        <div class="sp-dt-files-list">
                            ${datasets.map(d => `
                                <div class="sp-dt-file-item">
                                    <div class="sp-dt-file-name" title="${escapeHtml(d.filename || "")}">
                                        ${escapeHtml(d.filename || "Dataset")}
                                    </div>
                                    <div class="sp-dt-file-meta">
                                        <span class="sp-dt-file-rows">${formatNumber(d.row_count || 0)} rows</span>
                                        <span class="sp-dt-file-sep">&bull;</span>
                                        <span class="sp-dt-file-date">${escapeHtml(formatDateDisplay(d.modified_at))}</span>
                                    </div>
                                </div>
                            `).join("")}
                        </div>
                    </div>
                `;
            } else if (datasets.length === 1) {
                const ds = datasets[0];
                datasetsHtml = `
                    <div class="sp-dt-row">
                        <span class="sp-dt-label">Filename:</span>
                        <span class="sp-dt-val sp-dt-val--file" title="${escapeHtml(ds.filename || "")}">
                            ${escapeHtml(ds.filename || "N/A")}
                        </span>
                    </div>
                `;
            }

            return `
                <div class="sp-dt-card sp-dt-card--${match.status}">
                    <div class="sp-dt-header">
                        <div class="sp-dt-prof-title" title="${escapeHtml(matchedProf)}">
                            ${escapeHtml(matchedProf)}
                        </div>
                        <span class="sp-dt-badge ${badgeClass}">
                            <span class="sp-dt-dot"></span> ${escapeHtml(matchTypeLabel)}
                        </span>
                    </div>

                    <div class="sp-dt-body">
                        <div class="sp-dt-row">
                            <span class="sp-dt-label">Match Type:</span>
                            <span class="sp-dt-val">${escapeHtml(matchTypeLabel)}</span>
                        </div>
                        <div class="sp-dt-row">
                            <span class="sp-dt-label">Job Listings:</span>
                            <span class="sp-dt-val sp-dt-val--highlight">
                                ${formatNumber(totalRows)} rows${isMulti ? " (Total)" : ""}
                            </span>
                        </div>
                        <div class="sp-dt-row">
                            <span class="sp-dt-label">Last Updated:</span>
                            <span class="sp-dt-val">${escapeHtml(latestDate)}</span>
                        </div>
                        ${datasetsHtml}
                    </div>
                </div>
            `;
        }

        function positionTooltip(badgeEl, tooltipEl) {
            if (!badgeEl || !tooltipEl) return;
            const rect = badgeEl.getBoundingClientRect();
            const tipWidth = tooltipEl.offsetWidth || 300;
            const tipHeight = tooltipEl.offsetHeight || 160;
            const margin = 10;

            let left = rect.left + (rect.width / 2) - (tipWidth / 2);
            if (left < margin) {
                left = margin;
            } else if (left + tipWidth > window.innerWidth - margin) {
                left = window.innerWidth - tipWidth - margin;
            }

            let top;
            let placement = "top";
            const spaceAbove = rect.top;
            const spaceBelow = window.innerHeight - rect.bottom;

            if (spaceAbove >= tipHeight + 10) {
                top = rect.top - tipHeight - 6;
                placement = "top";
            } else if (spaceBelow >= tipHeight + 10) {
                top = rect.bottom + 6;
                placement = "bottom";
            } else {
                if (spaceAbove > spaceBelow) {
                    top = Math.max(margin, rect.top - tipHeight - 6);
                    placement = "top";
                } else {
                    top = Math.min(window.innerHeight - tipHeight - margin, rect.bottom + 6);
                    placement = "bottom";
                }
            }

            tooltipEl.style.left = `${Math.round(left)}px`;
            tooltipEl.style.top = `${Math.round(top)}px`;
            tooltipEl.dataset.placement = placement;
        }

        function showTooltip(badgeEl) {
            if (!badgeEl) return;
            const profession = badgeEl.dataset.profession || "";
            const locationStr = badgeEl.dataset.location || "";
            const match = getDatasetMatchForProfession(profession);
            if (!match.query_profession) {
                match.query_profession = profession;
            }

            const tooltipEl = getOrCreateDatasetTooltip();
            tooltipEl.innerHTML = renderTooltipContent(match, locationStr);
            tooltipEl.setAttribute("aria-hidden", "false");
            tooltipEl.classList.add("is-visible");

            activeTooltipBadge = badgeEl;
            positionTooltip(badgeEl, tooltipEl);
        }

        function hideTooltip() {
            clearTimeout(tooltipShowTimer);
            clearTimeout(tooltipHideTimer);
            if (datasetTooltipEl) {
                datasetTooltipEl.classList.remove("is-visible");
                datasetTooltipEl.setAttribute("aria-hidden", "true");
            }
            activeTooltipBadge = null;
        }

        function scheduleShowTooltip(badgeEl, delay = 80) {
            clearTimeout(tooltipHideTimer);
            clearTimeout(tooltipShowTimer);
            tooltipShowTimer = setTimeout(() => {
                showTooltip(badgeEl);
            }, delay);
        }

        function scheduleHideTooltip(delay = 180) {
            clearTimeout(tooltipShowTimer);
            clearTimeout(tooltipHideTimer);
            tooltipHideTimer = setTimeout(() => {
                hideTooltip();
            }, delay);
        }

        async function loadAvailableDatasets(force = false) {
            const now = Date.now();
            if (!force && datasetsLoaded && (now - lastDatasetFetchTime < 15000)) {
                return cachedDatasets;
            }

            try {
                const res = await fetch("/api/ausbildungen/files?only_scraped=true");
                if (res.ok) {
                    const data = await res.json();
                    if (data.success && Array.isArray(data.files)) {
                        cachedDatasets = data.files.filter(f => f && f.scraped !== false);
                        datasetsLoaded = true;
                        lastDatasetFetchTime = now;
                        updateAllDatasetBadges();
                    }
                }
            } catch (err) {
                console.debug("Could not fetch ausbildungen datasets for badges", err);
            }
            return cachedDatasets;
        }

        function updateAllDatasetBadges() {
            const badgeNodes = document.querySelectorAll(".sp-dataset-badge[data-profession]");
            badgeNodes.forEach(node => {
                const profession = node.dataset.profession || "";
                const match = getDatasetMatchForProfession(profession);
                node.className = `sp-dataset-badge sp-dataset-badge--${match.status}`;
                node.setAttribute("aria-label", `Dataset: ${match.label} - ${match.details || ""}`);
                const labelSpan = node.querySelector("span:last-child");
                if (labelSpan) {
                    labelSpan.textContent = match.label;
                }
            });

            // If a tooltip is currently visible, update its contents dynamically in real-time
            if (activeTooltipBadge && datasetTooltipEl && datasetTooltipEl.classList.contains("is-visible")) {
                showTooltip(activeTooltipBadge);
            }
        }

        // --- Render Main Views (Cards, Compact, Table) ---
        function renderView() {
            const filtered = getFilteredAndSortedApplications();
            updateSummaryMetrics(filtered);
            updateActiveFilterChips();

            if (!filtered.length) {
                if (cardsView) cardsView.innerHTML = "";
                if (compactView) compactView.innerHTML = "";
                if (tableBody) tableBody.innerHTML = "";
                if (emptyState) emptyState.hidden = false;
                if (paginationBar) paginationBar.hidden = true;
                return;
            }

            if (emptyState) emptyState.hidden = true;

            // Pagination calculation
            const totalItems = filtered.length;
            const pageSize = preferences.pageSize === "all" ? totalItems : Number(preferences.pageSize) || 25;
            const totalPages = Math.ceil(totalItems / pageSize) || 1;
            if (preferences.currentPage > totalPages) preferences.currentPage = totalPages;
            if (preferences.currentPage < 1) preferences.currentPage = 1;

            const startIdx = (preferences.currentPage - 1) * pageSize;
            const endIdx = preferences.pageSize === "all" ? totalItems : Math.min(startIdx + pageSize, totalItems);
            const pageItems = filtered.slice(startIdx, endIdx);

            renderPagination(totalItems, startIdx, endIdx, totalPages);

            // Apply view mode visibility
            if (cardsView) {
                cardsView.hidden = preferences.viewMode !== "cards";
                cardsView.dataset.cols = preferences.columns;
                cardsView.dataset.density = preferences.density;
            }
            if (compactView) {
                compactView.hidden = preferences.viewMode !== "compact";
                compactView.dataset.density = preferences.density;
            }
            if (tableView) {
                tableView.hidden = preferences.viewMode !== "table";
            }
            if (colsControlWrap) {
                colsControlWrap.hidden = preferences.viewMode !== "cards";
            }

            // Sync View Switcher Buttons
            if (viewCardsBtn) viewCardsBtn.classList.toggle("is-active", preferences.viewMode === "cards");
            if (viewCompactBtn) viewCompactBtn.classList.toggle("is-active", preferences.viewMode === "compact");
            if (viewTableBtn) viewTableBtn.classList.toggle("is-active", preferences.viewMode === "table");

            if (preferences.viewMode === "cards") {
                renderCards(pageItems);
            } else if (preferences.viewMode === "compact") {
                renderCompact(pageItems);
            } else {
                renderTable(pageItems);
            }
        }

        // 1. CARDS RENDERER
        function renderCards(items) {
            if (!cardsView) return;
            const vis = preferences.visibleColumns;

            cardsView.innerHTML = items.map(app => {
                const initials = getInitials(app.full_name);
                const statusBadge = app.is_payed
                    ? '<span class="sp-status-pill is-paid">&#10003; Paid</span>'
                    : '<span class="sp-status-pill is-open">Open</span>';

                return `
                    <article class="sp-card" data-app-id="${escapeHtml(app.id)}">
                        <div class="sp-card-head">
                            <div class="sp-card-user-info">
                                <div class="sp-avatar">${escapeHtml(initials)}</div>
                                <div class="sp-card-names">
                                    <h3 class="sp-card-name" title="${escapeHtml(app.full_name)}">${escapeHtml(app.full_name)}</h3>
                                    ${vis.field ? `
                                        <div class="sp-card-field-line">
                                            <span class="sp-card-field" title="${escapeHtml(app.field)}">${escapeHtml(app.field)}</span>
                                            ${renderDatasetAvailabilityBadge(app.field, "", app.city || app.ort || app.location || (app.raw && (app.raw.city || app.raw.ort || app.raw.location)) || "")}
                                        </div>
                                    ` : ""}
                                </div>
                            </div>
                            ${vis.status ? statusBadge : ""}
                        </div>

                        <div class="sp-card-badges-row">
                            ${vis.language ? `<span class="sp-tag-pill sp-pill-lang">${escapeHtml(app.language_level)}</span>` : ""}
                            ${vis.pack ? `<span class="sp-tag-pill">${escapeHtml(app.pack)}</span>` : ""}
                            ${vis.documents ? `<span class="sp-tag-pill sp-pill-doc">${app.document_count} ${app.document_count === 1 ? "Doc" : "Docs"}</span>` : ""}
                        </div>

                        <div class="sp-card-meta">
                            ${vis.pack ? `
                                <div class="sp-meta-item">
                                    <span class="sp-meta-key">
                                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="1" x2="12" y2="23"></line><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"></path></svg>
                                        Amount:
                                    </span>
                                    <strong class="sp-meta-val sp-price-val">${escapeHtml(app.price)}</strong>
                                </div>
                            ` : ""}
                            ${vis.bank && !isMissingVal(app.bank) ? `
                                <div class="sp-meta-item">
                                    <span class="sp-meta-key">
                                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="5" width="20" height="14" rx="2"></rect><line x1="2" y1="10" x2="22" y2="10"></line></svg>
                                        Method:
                                    </span>
                                    <strong class="sp-meta-val">${escapeHtml(app.bank)}</strong>
                                </div>
                            ` : ""}
                            ${vis.date ? `
                                <div class="sp-meta-item">
                                    <span class="sp-meta-key">
                                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line></svg>
                                        Submitted:
                                    </span>
                                    <span class="sp-meta-val">${escapeHtml(app.created_at_display)}</span>
                                </div>
                            ` : ""}
                        </div>

                        <div class="sp-card-actions">
                            <button type="button" class="sp-btn-action-ghost sp-btn-action-documents" data-action="documents" data-app-id="${escapeHtml(app.id)}" title="View candidate documents">
                                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>
                                <span>Documents</span>
                            </button>
                            <button type="button" class="sp-btn-action-primary" data-action="next-step" data-app-id="${escapeHtml(app.id)}">Next Step</button>
                            ${renderOnboardingAction(app)}
                            ${!app.is_payed ? `
                                <button type="button" class="sp-btn-action-ghost" data-action="pay" data-app-id="${escapeHtml(app.id)}" title="Mark as Paid">✓ Mark Paid</button>
                            ` : ""}
                        </div>
                    </article>
                `;
            }).join("");

            // Click card opens drawer (unless clicked on action buttons)
            cardsView.querySelectorAll(".sp-card").forEach(card => {
                card.addEventListener("click", (e) => {
                    if (e.target.closest("[data-action]") || e.target.closest(".sp-card-actions")) return;
                    const id = card.dataset.appId;
                    openDetailsDrawer(id);
                });
            });
        }

        // 2. COMPACT LIST RENDERER
        function renderCompact(items) {
            if (!compactView) return;
            const vis = preferences.visibleColumns;

            compactView.innerHTML = items.map(app => {
                const initials = getInitials(app.full_name);
                const statusBadge = app.is_payed
                    ? '<span class="sp-status-pill is-paid">&#10003; Paid</span>'
                    : '<span class="sp-status-pill is-open">Open</span>';

                return `
                    <div class="sp-compact-row" data-app-id="${escapeHtml(app.id)}">
                        <div class="sp-compact-left">
                            <div class="sp-avatar sp-avatar-sm">${escapeHtml(initials)}</div>
                            <div class="sp-compact-user-meta">
                                <strong class="sp-compact-name">${escapeHtml(app.full_name)}</strong>
                                <span class="sp-compact-sub">${escapeHtml(!isMissingVal(app.email) ? app.email : app.whatsapp)}</span>
                            </div>
                        </div>

                        <div class="sp-compact-mid">
                            ${vis.field ? `
                                <div class="sp-compact-field-line">
                                    <span class="sp-tag-pill">${escapeHtml(app.field)}</span>
                                    ${renderDatasetAvailabilityBadge(app.field, "", app.city || app.ort || app.location || (app.raw && (app.raw.city || app.raw.ort || app.raw.location)) || "")}
                                </div>
                            ` : ""}
                            ${vis.language ? `<span class="sp-tag-pill sp-pill-lang">${escapeHtml(app.language_level)}</span>` : ""}
                            ${vis.pack ? `<strong class="sp-price-val">${escapeHtml(app.price)}</strong>` : ""}
                            ${vis.documents ? `<span class="sp-tag-pill sp-pill-doc" data-action="documents" data-app-id="${escapeHtml(app.id)}" style="cursor:pointer;" title="View candidate documents">${app.document_count} ${app.document_count === 1 ? "Doc" : "Docs"}</span>` : ""}
                            ${vis.date ? `<span class="sp-compact-sub">${escapeHtml(app.created_at_display)}</span>` : ""}
                        </div>

                        <div class="sp-compact-right">
                            ${vis.status ? statusBadge : ""}
                            ${renderOnboardingAction(app, true)}
                            ${!app.is_payed ? `
                                <button type="button" class="sp-btn-action-ghost" data-action="pay" data-app-id="${escapeHtml(app.id)}" title="Mark as Paid">✓ Mark Paid</button>
                            ` : ""}
                            <button type="button" class="sp-btn-action-ghost" data-action="documents" data-app-id="${escapeHtml(app.id)}" title="View candidate documents">Documents</button>
                            <button type="button" class="sp-btn-action-primary" data-action="next-step" data-app-id="${escapeHtml(app.id)}">Next Step</button>
                        </div>
                    </div>
                `;
            }).join("");

            compactView.querySelectorAll(".sp-compact-row").forEach(row => {
                row.addEventListener("click", (e) => {
                    if (e.target.closest("[data-action]") || e.target.closest(".sp-compact-right")) return;
                    const id = row.dataset.appId;
                    openDetailsDrawer(id);
                });
            });
        }

        // 3. TABLE RENDERER
        function renderTable(items) {
            if (!tableBody) return;
            const vis = preferences.visibleColumns;

            // Update th visibility
            if (tableView) {
                tableView.querySelectorAll("th[data-col], td[data-col]").forEach(cell => {
                    const col = cell.dataset.col;
                    if (col in vis) cell.hidden = !vis[col];
                });
            }

            tableBody.innerHTML = items.map(app => {
                const isSelected = selectedIds.has(app.id);
                const statusBadge = app.is_payed
                    ? '<span class="sp-status-pill is-paid">&#10003; Paid</span>'
                    : '<span class="sp-status-pill is-open">Open</span>';

                return `
                    <tr class="${isSelected ? "is-selected" : ""}" data-app-id="${escapeHtml(app.id)}">
                        <td class="td-checkbox">
                            <input type="checkbox" class="sp-row-checkbox" data-app-id="${escapeHtml(app.id)}" ${isSelected ? "checked" : ""}>
                        </td>
                        <td>
                            <div class="sp-card-user-info">
                                <div class="sp-avatar sp-avatar-sm">${escapeHtml(getInitials(app.full_name))}</div>
                                <strong class="sp-compact-name">${escapeHtml(app.full_name)}</strong>
                            </div>
                        </td>
                        <td data-col="email">${escapeHtml(app.email)}</td>
                        <td data-col="whatsapp">${escapeHtml(app.whatsapp)}</td>
                        <td data-col="field"><span class="sp-tag-pill">${escapeHtml(app.field)}</span></td>
                        <td data-col="language"><span class="sp-tag-pill sp-pill-lang">${escapeHtml(app.language_level)}</span></td>
                        <td data-col="pack">
                            <strong>${escapeHtml(app.pack)}</strong>
                            <small class="sp-price-val" style="display:block;">${escapeHtml(app.price)}</small>
                        </td>
                        <td data-col="bank">${escapeHtml(app.bank)}</td>
                        <td data-col="status">${statusBadge}</td>
                        <td data-col="documents"><span class="sp-tag-pill sp-pill-doc" data-action="documents" data-app-id="${escapeHtml(app.id)}" style="cursor:pointer;" title="View candidate documents">${app.document_count} ${app.document_count === 1 ? "Doc" : "Docs"}</span></td>
                        <td data-col="date"><small>${escapeHtml(app.created_at_display)}</small></td>
                        <td class="td-actions">
                            <div style="display: flex; gap: 6px; justify-content: flex-end; align-items: center;">
                                ${renderOnboardingAction(app, true)}
                                ${!app.is_payed ? `
                                    <button type="button" class="sp-btn-action-ghost" data-action="pay" data-app-id="${escapeHtml(app.id)}" title="Mark as Paid">✓ Mark Paid</button>
                                ` : ""}
                                <button type="button" class="sp-btn-action-ghost" data-action="documents" data-app-id="${escapeHtml(app.id)}" title="View candidate documents">Documents</button>
                                <button type="button" class="sp-btn-action-primary" data-action="next-step" data-app-id="${escapeHtml(app.id)}">Next Step</button>
                            </div>
                        </td>
                    </tr>
                `;
            }).join("");

            // Re-apply column visibility to td elements
            tableView.querySelectorAll("td[data-col]").forEach(td => {
                const col = td.dataset.col;
                if (col in vis) td.hidden = !vis[col];
            });

            // Row click opens drawer (unless clicked on action buttons or checkboxes)
            tableBody.querySelectorAll("tr").forEach(tr => {
                tr.addEventListener("click", (e) => {
                    if (e.target.closest("[data-action]") || e.target.closest(".td-actions") || e.target.closest(".td-checkbox") || e.target.closest("input")) return;
                    const id = tr.dataset.appId;
                    openDetailsDrawer(id);
                });
            });

            // Checkbox handling
            tableBody.querySelectorAll(".sp-row-checkbox").forEach(cb => {
                cb.addEventListener("change", () => {
                    const id = cb.dataset.appId;
                    if (cb.checked) selectedIds.add(id);
                    else selectedIds.delete(id);
                    cb.closest("tr").classList.toggle("is-selected", cb.checked);
                    syncSelectAllState(items);
                });
            });

            syncSelectAllState(items);
        }

        function syncSelectAllState(pageItems) {
            if (!tableSelectAll) return;
            const allChecked = pageItems.length > 0 && pageItems.every(app => selectedIds.has(app.id));
            tableSelectAll.checked = allChecked;
        }

        tableSelectAll?.addEventListener("change", () => {
            const filtered = getFilteredAndSortedApplications();
            const pageSize = preferences.pageSize === "all" ? filtered.length : Number(preferences.pageSize) || 25;
            const startIdx = (preferences.currentPage - 1) * pageSize;
            const pageItems = filtered.slice(startIdx, startIdx + pageSize);

            pageItems.forEach(app => {
                if (tableSelectAll.checked) selectedIds.add(app.id);
                else selectedIds.delete(app.id);
            });
            renderView();
        });

        // --- Pagination Navigation ---
        function renderPagination(totalItems, startIdx, endIdx, totalPages) {
            if (!paginationBar) return;
            paginationBar.hidden = false;

            if (pageInfo) pageInfo.textContent = `Showing ${totalItems > 0 ? startIdx + 1 : 0}–${endIdx} of ${totalItems}`;

            if (pageFirstBtn) pageFirstBtn.disabled = preferences.currentPage <= 1;
            if (pagePrevBtn) pagePrevBtn.disabled = preferences.currentPage <= 1;
            if (pageNextBtn) pageNextBtn.disabled = preferences.currentPage >= totalPages;
            if (pageLastBtn) pageLastBtn.disabled = preferences.currentPage >= totalPages;

            if (pageNumbers) {
                let html = "";
                const maxButtons = 5;
                let startPage = Math.max(1, preferences.currentPage - 2);
                let endPage = Math.min(totalPages, startPage + maxButtons - 1);
                if (endPage - startPage < maxButtons - 1) {
                    startPage = Math.max(1, endPage - maxButtons + 1);
                }

                for (let p = startPage; p <= endPage; p++) {
                    html += `<button type="button" class="sp-page-btn ${p === preferences.currentPage ? "is-active" : ""}" data-page="${p}">${p}</button>`;
                }
                pageNumbers.innerHTML = html;

                pageNumbers.querySelectorAll("[data-page]").forEach(btn => {
                    btn.addEventListener("click", () => {
                        preferences.currentPage = Number(btn.dataset.page);
                        renderView();
                    });
                });
            }
        }

        pageFirstBtn?.addEventListener("click", () => { preferences.currentPage = 1; renderView(); });
        pagePrevBtn?.addEventListener("click", () => { if (preferences.currentPage > 1) { preferences.currentPage--; renderView(); } });
        pageNextBtn?.addEventListener("click", () => { preferences.currentPage++; renderView(); });
        pageLastBtn?.addEventListener("click", () => {
            const filtered = getFilteredAndSortedApplications();
            const pageSize = preferences.pageSize === "all" ? filtered.length : Number(preferences.pageSize) || 25;
            preferences.currentPage = Math.ceil(filtered.length / pageSize) || 1;
            renderView();
        });

        pageSizeSelect?.addEventListener("change", () => {
            preferences.pageSize = pageSizeSelect.value;
            preferences.currentPage = 1;
            savePreferences();
            renderView();
        });

        // --- Details Drawer 4-Tab Controller ---
        function switchDrawerTab(tabName, focusButton = false) {
            const validTabs = ["overview", "documents", "payment", "activity"];
            const targetTab = validTabs.includes(tabName) ? tabName : "overview";
            activeDrawerTab = targetTab;

            drawerTabButtons.forEach(btn => {
                const isActive = btn.dataset.drawerTab === targetTab;
                btn.classList.toggle("is-active", isActive);
                btn.setAttribute("aria-selected", isActive ? "true" : "false");
                btn.setAttribute("tabindex", isActive ? "0" : "-1");
                if (isActive && focusButton) {
                    btn.focus();
                }
            });

            drawerTabPanels.forEach(panel => {
                const isActive = panel.dataset.drawerPanel === targetTab;
                panel.classList.toggle("is-active", isActive);
                panel.hidden = !isActive;
            });

            if (drawerBody) {
                drawerBody.scrollTop = 0;
            }
        }

        drawerTabButtons.forEach((btn, idx) => {
            btn.addEventListener("click", () => {
                switchDrawerTab(btn.dataset.drawerTab, false);
            });

            btn.addEventListener("keydown", e => {
                if (!drawerTabButtons.length) return;
                let nextIdx = -1;
                if (e.key === "ArrowRight") {
                    nextIdx = (idx + 1) % drawerTabButtons.length;
                } else if (e.key === "ArrowLeft") {
                    nextIdx = (idx - 1 + drawerTabButtons.length) % drawerTabButtons.length;
                } else if (e.key === "Home") {
                    nextIdx = 0;
                } else if (e.key === "End") {
                    nextIdx = drawerTabButtons.length - 1;
                }
                if (nextIdx >= 0) {
                    e.preventDefault();
                    switchDrawerTab(drawerTabButtons[nextIdx].dataset.drawerTab, true);
                }
            });
        });

        function syncDrawerPaymentSection(app) {
            const isPaid = Boolean(app.is_payed);

            if (dStatusPill) {
                dStatusPill.className = `sp-status-pill ${isPaid ? "is-paid" : "is-open"}`;
                dStatusPill.innerHTML = isPaid ? "&#10003; Paid" : "Open";
            }

            if (dTabPayDot) {
                dTabPayDot.className = `sp-drawer-tab-dot ${isPaid ? "is-paid" : "is-open"}`;
                dTabPayDot.title = isPaid ? "Payment Status: Paid" : "Payment Status: Open";
            }

            if (dPayBanner) {
                dPayBanner.classList.toggle("is-paid", isPaid);
                dPayBanner.classList.toggle("is-open", !isPaid);
            }

            if (dPayStatusBadge) {
                dPayStatusBadge.className = `sp-status-pill ${isPaid ? "is-paid" : "is-open"}`;
                dPayStatusBadge.innerHTML = isPaid ? "&#10003; Paid" : "Payment Pending";
            }

            if (dPayActionTitle) {
                dPayActionTitle.textContent = isPaid ? "Payment Confirmed" : "Confirm Candidate Payment";
            }

            if (dPayHelper) {
                dPayHelper.textContent = isPaid
                    ? "Payment has been verified. This candidate is eligible for JobScout onboarding and automated workflows."
                    : "Verify that the invoice amount has been received before marking this application as paid.";
            }

            if (dPayToggleBtn) {
                dPayToggleBtn.className = `sp-btn-pay-status ${isPaid ? "is-paid" : ""}`;
                dPayToggleBtn.textContent = isPaid ? "✓ Marked as Paid" : "Mark as Paid";
                dPayToggleBtn.disabled = isPaid;
            }
        }

        function renderDrawerActivity(app) {
            const rec = onboardingRecords[app.id];
            const isImporting = importingIds.has(app.id);

            if (dCreated) dCreated.textContent = app.created_at_display;
            if (dActivityImported) {
                dActivityImported.textContent = rec?.imported_at ? formatCreatedAt(rec.imported_at) : "Not imported";
            }
            if (dActivitySource) {
                dActivitySource.textContent = "Supabase Online Applications";
            }
            if (dActivityId) {
                dActivityId.textContent = app.id || "N/A";
            }

            if (!dActivityTimeline) return;

            const events = [];

            // 1. Submission event
            events.push({
                tone: "primary",
                title: "Application Submitted",
                meta: app.created_at_display || "N/A",
                desc: `Candidate submitted ${escapeHtml(app.pack)} application for ${escapeHtml(app.field)} (${app.document_count} ${app.document_count === 1 ? "document" : "documents"} attached).`
            });

            // 2. Payment status event
            if (app.is_payed) {
                events.push({
                    tone: "success",
                    title: "Payment Verified",
                    meta: `${app.price} via ${app.bank}`,
                    desc: "Invoice payment confirmed and marked as paid."
                });
            } else {
                events.push({
                    tone: "warning",
                    title: "Payment Pending",
                    meta: `${app.price} (${app.bank})`,
                    desc: "Waiting for payment confirmation before automated onboarding."
                });
            }

            // 3. Onboarding / Talent Dossier event
            if (isImporting) {
                events.push({
                    tone: "primary",
                    title: "Talent Dossier Import in Progress",
                    meta: "Running now",
                    desc: "Downloading documents and extracting candidate profile into JobScout."
                });
            } else if (rec) {
                if (rec.status === "IMPORT_FAILED") {
                    events.push({
                        tone: "danger",
                        title: "Talent Dossier Import Failed",
                        meta: rec.imported_at ? formatCreatedAt(rec.imported_at) : "Error",
                        desc: escapeHtml(rec.last_error || "Import encountered an error.")
                    });
                } else if (rec.status === "READY" || rec.status === "PROFILE_REVIEW_REQUIRED" || rec.jobscout_client_id) {
                    const missingNote = (rec.missing_fields && rec.missing_fields.length)
                        ? `Missing fields: ${escapeHtml(rec.missing_fields.join(", "))}.`
                        : "All core profile fields verified.";
                    events.push({
                        tone: rec.status === "PROFILE_REVIEW_REQUIRED" ? "warning" : "success",
                        title: rec.status === "PROFILE_REVIEW_REQUIRED"
                            ? "Imported to JobScout (Review Recommended)"
                            : "Imported to JobScout Talent Dossier",
                        meta: rec.imported_at ? formatCreatedAt(rec.imported_at) : (rec.jobscout_client_id || "Imported"),
                        desc: `Client ID: ${escapeHtml(rec.jobscout_client_id || "N/A")} · ${rec.cv_parsed ? "CV extracted" : "No CV extraction"} · ${missingNote}`
                    });
                }
            } else {
                events.push({
                    tone: "neutral",
                    title: "Talent Dossier Not Imported",
                    meta: "Pending import",
                    desc: app.is_payed
                        ? "Candidate is ready to be imported into JobScout."
                        : "Requires payment confirmation before importing into JobScout."
                });
            }

            dActivityTimeline.innerHTML = events.map(ev => `
                <div class="sp-activity-item sp-activity-item--${ev.tone}">
                    <div class="sp-activity-dot"></div>
                    <div class="sp-activity-content">
                        <div class="sp-activity-head">
                            <strong class="sp-activity-title">${escapeHtml(ev.title)}</strong>
                            <span class="sp-activity-meta">${escapeHtml(ev.meta)}</span>
                        </div>
                        <p class="sp-activity-desc">${ev.desc}</p>
                    </div>
                </div>
            `).join("");
        }

        // --- Details Drawer Logic ---
        async function openDetailsDrawer(applicationId, initialTab = null) {
            const app = allApplications.find(a => a.id === applicationId);
            if (!app) return;
            const isSameApplicant = activeApplicant && activeApplicant.id === app.id && detailsDrawer && !detailsDrawer.hidden;
            activeApplicant = app;

            if (dAvatar) dAvatar.textContent = getInitials(app.full_name);
            if (dName) dName.textContent = app.full_name;
            if (dPackTag) dPackTag.textContent = app.pack;
            if (dLangTag) {
                const hasLang = !isMissingVal(app.language_level);
                dLangTag.hidden = !hasLang;
                dLangTag.textContent = hasLang ? `Language: ${app.language_level}` : "";
            }

            if (dFullName) dFullName.textContent = app.full_name;
            if (dId) dId.textContent = app.id;

            if (dEmail) {
                dEmail.textContent = app.email;
                dEmail.href = !isMissingVal(app.email) ? `mailto:${app.email}` : "#";
            }
            if (dWhatsapp) {
                dWhatsapp.textContent = app.whatsapp;
                const cleanPhone = app.whatsapp.replace(/[^0-9]/g, "");
                dWhatsapp.href = cleanPhone ? `https://wa.me/${cleanPhone}` : "#";
            }

            if (dField) {
                const appLoc = app.city || app.ort || app.location || (app.raw && (app.raw.city || app.raw.ort || app.raw.location)) || "";
                dField.innerHTML = `${escapeHtml(app.field)} ${renderDatasetAvailabilityBadge(app.field, "sp-d-dataset-badge", appLoc)}`;
            }
            if (dLanguage) dLanguage.textContent = app.language_level;
            if (dPack) dPack.textContent = app.pack;
            if (dPrice) dPrice.textContent = app.price;
            if (dBank) dBank.textContent = app.bank;

            if (dTabDocBadge) {
                dTabDocBadge.textContent = String(app.document_count || 0);
            }
            if (dDocCount) {
                dDocCount.textContent = `${app.document_count} ${app.document_count === 1 ? "Document" : "Documents"}`;
            }

            syncDrawerPaymentSection(app);

            // Switch to requested tab or default to Overview when opening a new candidate
            if (initialTab) {
                switchDrawerTab(initialTab, false);
            } else if (!isSameApplicant) {
                switchDrawerTab("overview", false);
            }

            // Lazy generate signed URLs for documents in drawer
            renderDrawerDocuments(app.documents, app.document_meta || {});

            // Render Onboarding Dossier Section in Drawer
            renderDrawerOnboarding(app);

            // Render Activity Tab
            renderDrawerActivity(app);

            if (drawerBackdrop) drawerBackdrop.hidden = false;
            if (detailsDrawer) detailsDrawer.hidden = false;
        }

        async function renderDrawerDocuments(paths, docMetaMap = {}) {
            if (!dDocsContainer) return;
            if (!paths || !paths.length) {
                dDocsContainer.innerHTML = `
                    <div class="sp-doc-empty">
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="1.75" style="margin-bottom:6px;"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline></svg>
                        <div>No application documents have been uploaded for this candidate.</div>
                    </div>
                `;
                return;
            }

            dDocsContainer.innerHTML = `
                <div class="sp-doc-empty sp-doc-loading">
                    <span class="sp-spin-inline">&#9696;</span>
                    <span>Loading document links...</span>
                </div>
            `;

            try {
                const signedDocs = await Promise.all(paths.map(async path => {
                    try {
                        return await getSignedDocument(path, docMetaMap[path] || null);
                    } catch (e) {
                        const rawName = String(path || "").split("/").pop() || String(path || "");
                        const fileInfo = getFileTypeInfo(rawName);
                        return {
                            path,
                            name: getHumanDocumentName(path),
                            rawName,
                            ext: fileInfo.ext,
                            typeLabel: fileInfo.typeLabel,
                            sizeLabel: "",
                            error: true
                        };
                    }
                }));

                dDocsContainer.innerHTML = signedDocs.map(doc => {
                    if (doc.error || !doc.url) {
                        return `
                            <div class="sp-doc-item is-error">
                                <div class="sp-doc-info">
                                    <span class="sp-doc-badge">${escapeHtml(doc.ext || "DOC")}</span>
                                    <div class="sp-doc-meta">
                                        <strong class="sp-doc-name" title="${escapeHtml(doc.rawName || doc.name)}">${escapeHtml(doc.name)}</strong>
                                        <span class="sp-doc-sub sp-doc-sub--error" title="${escapeHtml(doc.rawName || "")}">Link unavailable &bull; ${escapeHtml(doc.rawName || "Storage error")}</span>
                                    </div>
                                </div>
                            </div>
                        `;
                    }

                    const ext = (doc.ext || doc.name.split(".").pop() || "DOC").toUpperCase();
                    const typeAndSize = [doc.typeLabel || `${ext} File`, doc.sizeLabel].filter(Boolean).join(" • ");
                    return `
                        <div class="sp-doc-item">
                            <div class="sp-doc-info">
                                <span class="sp-doc-badge ${escapeHtml(ext.toLowerCase())}">${escapeHtml(ext)}</span>
                                <div class="sp-doc-meta">
                                    <div class="sp-doc-title-row">
                                        <strong class="sp-doc-name" title="${escapeHtml(doc.name)}">${escapeHtml(doc.name)}</strong>
                                        <span class="sp-doc-type-chip">${escapeHtml(typeAndSize)}</span>
                                    </div>
                                    <span class="sp-doc-sub" title="${escapeHtml(doc.rawName)}">${escapeHtml(doc.rawName)}</span>
                                </div>
                            </div>
                            <div class="sp-doc-actions">
                                <a href="${escapeHtml(doc.url)}" target="_blank" rel="noopener noreferrer" class="sp-doc-btn" title="Preview document in new tab">Preview</a>
                                <a href="${escapeHtml(doc.url)}" download="${escapeHtml(doc.name)}" class="sp-doc-btn" title="Download document">Download</a>
                                <button type="button" class="sp-doc-btn" data-copy-link="${escapeHtml(doc.url)}" title="Copy signed document link">Copy</button>
                            </div>
                        </div>
                    `;
                }).join("");

                dDocsContainer.querySelectorAll("[data-copy-link]").forEach(btn => {
                    btn.addEventListener("click", () => {
                        const url = btn.dataset.copyLink;
                        navigator.clipboard?.writeText(url).then(() => {
                            btn.textContent = "Copied!";
                            setStatus("Document link copied to clipboard.");
                            setTimeout(() => { btn.textContent = "Copy"; }, 2000);
                        });
                    });
                });
            } catch (err) {
                dDocsContainer.innerHTML = '<div class="sp-doc-empty sp-doc-error">Failed to load application documents. Please try refreshing.</div>';
            }
        }

        function closeDetailsDrawer() {
            if (drawerBackdrop) drawerBackdrop.hidden = true;
            if (detailsDrawer) detailsDrawer.hidden = true;
            activeApplicant = null;
        }

        drawerCloseBtn?.addEventListener("click", closeDetailsDrawer);
        drawerBackdrop?.addEventListener("click", closeDetailsDrawer);
        document.addEventListener("keydown", e => {
            if (e.key === "Escape" && detailsDrawer && !detailsDrawer.hidden) {
                closeDetailsDrawer();
            }
        });

        // Copy buttons in drawer
        function flashCopiedState(btn) {
            if (!btn) return;
            btn.classList.add("is-copied");
            setTimeout(() => btn.classList.remove("is-copied"), 1800);
        }

        copyEmailBtn?.addEventListener("click", () => {
            if (activeApplicant?.email && !isMissingVal(activeApplicant.email)) {
                navigator.clipboard?.writeText(activeApplicant.email);
                flashCopiedState(copyEmailBtn);
                setStatus("Email copied to clipboard!");
            }
        });
        copyWhatsappBtn?.addEventListener("click", () => {
            if (activeApplicant?.whatsapp && !isMissingVal(activeApplicant.whatsapp)) {
                navigator.clipboard?.writeText(activeApplicant.whatsapp);
                flashCopiedState(copyWhatsappBtn);
                setStatus("WhatsApp number copied!");
            }
        });
        copyIdBtn?.addEventListener("click", () => {
            if (activeApplicant?.id) {
                navigator.clipboard?.writeText(activeApplicant.id);
                flashCopiedState(copyIdBtn);
                setStatus("Candidate ID copied!");
            }
        });

        // Pay Toggle in drawer
        dPayToggleBtn?.addEventListener("click", async () => {
            if (!activeApplicant || activeApplicant.is_payed) return;
            dPayToggleBtn.disabled = true;
            dPayToggleBtn.textContent = "Saving...";
            try {
                await markAsPayed(activeApplicant.id);
                openDetailsDrawer(activeApplicant.id, activeDrawerTab);
            } catch (err) {
                dPayToggleBtn.disabled = false;
                dPayToggleBtn.textContent = "Mark as Paid";
            }
        });

        // Drawer Action Buttons
        dNextStepBtn?.addEventListener("click", () => {
            if (activeApplicant) nextStep(activeApplicant.id);
        });
        dEditBtn?.addEventListener("click", () => {
            if (activeApplicant) editApplication(activeApplicant.id);
        });
        dDeleteBtn?.addEventListener("click", () => {
            if (activeApplicant) deleteApplication(activeApplicant.id);
        });
        dOnboardBtn?.addEventListener("click", () => {
            const action = dOnboardBtn.dataset.action;
            if (action === "onboard" && activeApplicant) {
                handleOnboardCandidate(activeApplicant.id);
            } else if (action === "open-candidate") {
                handleOpenCandidate(dOnboardBtn.dataset.clientId);
            }
        });

        function formatMissingFieldName(fieldKey) {
            const map = {
                full_name: "Full Name",
                email: "Email Address",
                phone: "Phone / WhatsApp",
                whatsapp: "WhatsApp",
                profession: "Profession",
                field: "Profession / Field",
                german_level: "German Level",
                language_level: "Language Level",
                preferred_locations: "Preferred Locations",
                address: "Address",
                birth_date: "Date of Birth",
                nationality: "Nationality",
                education: "Education",
                experience: "Work Experience",
                cv: "Resume / CV"
            };
            const raw = String(fieldKey || "").trim();
            if (!raw) return "";
            if (map[raw.toLowerCase()]) return map[raw.toLowerCase()];
            return raw
                .replace(/_/g, " ")
                .replace(/\b\w/g, c => c.toUpperCase());
        }

        function renderDrawerOnboarding(app) {
            if (!dOnboardContainer) return;
            const rec = onboardingRecords[app.id];
            const isImporting = importingIds.has(app.id) || (rec && rec.status === "IMPORTING");
            const isImported = Boolean(
                rec && (rec.status === "READY" || rec.status === "PROFILE_REVIEW_REQUIRED" || rec.jobscout_client_id)
            );
            const isFailed = Boolean(rec && rec.status === "IMPORT_FAILED");

            let statusLabel = "Not Imported";
            let statusPillClass = "sp-onboard-pill is-pending";
            let importStatusValue = "Not Imported";
            let headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-neutral";
            let headerPillText = "Not Imported";

            if (isImporting) {
                statusLabel = "Importing...";
                statusPillClass = "sp-btn-action-onboard is-loading";
                importStatusValue = "Import in Progress";
                headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-loading";
                headerPillText = "Importing...";
            } else if (isImported) {
                if (rec.status === "PROFILE_REVIEW_REQUIRED") {
                    statusLabel = "Review Recommended";
                    statusPillClass = "sp-onboard-badge is-warning";
                    importStatusValue = "Imported (Review Recommended)";
                    headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-warning";
                    headerPillText = "Review Needed";
                } else {
                    statusLabel = "✓ Imported";
                    statusPillClass = "sp-onboard-badge is-imported";
                    importStatusValue = "Imported";
                    headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-imported";
                    headerPillText = "Imported";
                }
            } else if (isFailed) {
                statusLabel = "Import Failed";
                statusPillClass = "sp-onboard-pill is-error";
                importStatusValue = "Import Failed";
                headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-error";
                headerPillText = "Import Failed";
            } else if (!app.is_payed) {
                statusLabel = "Payment Pending";
                statusPillClass = "sp-onboard-pill is-pending";
                importStatusValue = "Not Imported (Payment Pending)";
                headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-neutral";
                headerPillText = "Not Imported";
            } else {
                statusLabel = "Not Imported";
                statusPillClass = "sp-onboard-pill is-pending";
                importStatusValue = "Not Imported (Ready to Import)";
                headerPillClass = "sp-drawer-subtag sp-drawer-subtag--dossier is-neutral";
                headerPillText = "Not Imported";
            }

            if (dDossierPill) {
                dDossierPill.className = headerPillClass;
                dDossierPill.textContent = headerPillText;
            }

            const clientId = (isImported && rec?.jobscout_client_id) ? rec.jobscout_client_id : "Not assigned";

            let docCountDisplay = `${app.document_count} uploaded (Not imported)`;
            if (isImported || (rec && typeof rec.document_count === "number")) {
                const importedCount = Number(rec.document_count ?? 0);
                docCountDisplay = `${importedCount} ${importedCount === 1 ? "Document" : "Documents"} Imported`;
            }

            let cvStatusDisplay = "Not Analyzed";
            let cvToneClass = "is-muted";
            if (isImported) {
                if (rec.cv_parsed) {
                    cvStatusDisplay = "Extracted";
                    cvToneClass = "is-ok";
                } else {
                    cvStatusDisplay = "Not Extracted";
                    cvToneClass = "is-warn";
                }
            } else if (isFailed) {
                cvStatusDisplay = rec.cv_parsed ? "Extracted" : "Failed / Not Analyzed";
                cvToneClass = "is-warn";
            }

            let missingDisplay = "Not analyzed yet";
            let missingToneClass = "is-muted";
            if (isImported || isFailed) {
                if (Array.isArray(rec?.missing_fields) && rec.missing_fields.length > 0) {
                    missingDisplay = rec.missing_fields.map(formatMissingFieldName).filter(Boolean).join(", ");
                    missingToneClass = "is-warn";
                } else if (isImported) {
                    missingDisplay = "None";
                    missingToneClass = "is-ok";
                }
            }

            const importedAt = (rec && rec.imported_at) ? formatCreatedAt(rec.imported_at) : "Not imported";

            dOnboardContainer.innerHTML = `
                <div class="sp-onboard-card-header">
                    <span class="sp-onboard-card-title">Dossier Status</span>
                    <span class="${statusPillClass}">${escapeHtml(statusLabel)}</span>
                </div>
                <div class="sp-onboard-kv-grid">
                    <div class="sp-onboard-kv-item">
                        <span class="sp-onboard-kv-label">Import Status</span>
                        <span class="sp-onboard-kv-value">${escapeHtml(importStatusValue)}</span>
                    </div>
                    <div class="sp-onboard-kv-item">
                        <span class="sp-onboard-kv-label">CV Analysis Status</span>
                        <span class="sp-onboard-kv-value ${cvToneClass}">${escapeHtml(cvStatusDisplay)}</span>
                    </div>
                    <div class="sp-onboard-kv-item">
                        <span class="sp-onboard-kv-label">Document Count</span>
                        <span class="sp-onboard-kv-value">${escapeHtml(docCountDisplay)}</span>
                    </div>
                    <div class="sp-onboard-kv-item">
                        <span class="sp-onboard-kv-label">Imported On</span>
                        <span class="sp-onboard-kv-value">${escapeHtml(importedAt)}</span>
                    </div>
                    <div class="sp-onboard-kv-item">
                        <span class="sp-onboard-kv-label">Client ID</span>
                        <code class="sp-onboard-kv-value">${escapeHtml(clientId)}</code>
                    </div>
                    <div class="sp-onboard-kv-item">
                        <span class="sp-onboard-kv-label">Missing Information</span>
                        <span class="sp-onboard-kv-value ${missingToneClass}">${escapeHtml(missingDisplay)}</span>
                    </div>
                </div>
                ${rec?.last_error ? `
                    <div class="sp-onboard-error-note">
                        <strong>Error:</strong> ${escapeHtml(rec.last_error)}
                    </div>
                ` : ""}
            `;

            if (dOnboardBtn) {
                if (isImporting) {
                    dOnboardBtn.disabled = true;
                    dOnboardBtn.className = "sp-btn-action-onboard is-loading";
                    dOnboardBtn.innerHTML = '<span class="sp-spin-inline">&#9696;</span> <span>Importing...</span>';
                    dOnboardBtn.dataset.action = "";
                } else if (!app.is_payed) {
                    dOnboardBtn.disabled = true;
                    dOnboardBtn.className = "sp-btn-action-onboard";
                    dOnboardBtn.textContent = "Payment Pending";
                    dOnboardBtn.title = "Confirm payment before importing candidate";
                    dOnboardBtn.dataset.action = "";
                } else if (isImported) {
                    dOnboardBtn.disabled = false;
                    dOnboardBtn.className = "sp-btn-link-profile";
                    dOnboardBtn.style.padding = "9px 14px";
                    dOnboardBtn.style.fontSize = "12.5px";
                    dOnboardBtn.title = "Open candidate profile in Autofill Hub";
                    dOnboardBtn.innerHTML = '<span>✓ Open in Autofill Hub &rarr;</span>';
                    dOnboardBtn.dataset.action = "open-candidate";
                    dOnboardBtn.dataset.clientId = rec.jobscout_client_id || "";
                } else {
                    dOnboardBtn.disabled = false;
                    dOnboardBtn.className = "sp-btn-action-onboard";
                    dOnboardBtn.style.padding = "9px 14px";
                    dOnboardBtn.style.fontSize = "12.5px";
                    dOnboardBtn.title = "Import candidate into JobScout Talent Dossier";
                    dOnboardBtn.textContent = isFailed ? "Retry Import" : "Import Candidate";
                    dOnboardBtn.dataset.action = "onboard";
                    dOnboardBtn.dataset.appId = app.id;
                }
            }
        }

        async function handleOnboardCandidate(applicationId) {
            if (!applicationId || importingIds.has(applicationId)) return;

            const app = allApplications.find(a => a.id === applicationId);
            if (!app) return;

            if (!app.is_payed) {
                setStatus("Candidate cannot be imported while payment is pending.", true);
                return;
            }

            try {
                importingIds.add(applicationId);
                renderView();
                if (activeApplicant && activeApplicant.id === applicationId) {
                    renderDrawerOnboarding(activeApplicant);
                    renderDrawerActivity(activeApplicant);
                }

                setStatus(`Starting onboarding for "${app.full_name}"...`, false);

                const response = await fetch("/api/supabase/onboard-candidate", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ application_id: applicationId })
                });

                const data = await response.json();

                if (!response.ok || !data.success) {
                    throw new Error(data.error || data.message || `HTTP ${response.status}`);
                }

                // Update local onboarding records cache
                const docCount = typeof data.documents_imported === "number"
                    ? data.documents_imported
                    : (Array.isArray(data.documents_imported) ? data.documents_imported.length : 0);

                onboardingRecords[applicationId] = {
                    supabase_application_id: applicationId,
                    jobscout_client_id: data.client_id,
                    status: data.onboarding_status,
                    payment_verified: true,
                    imported_at: new Date().toISOString(),
                    document_count: docCount,
                    cv_parsed: Boolean(data.cv_parsed),
                    missing_fields: data.missing_fields || [],
                    last_error: null
                };

                setStatus(`✓ Candidate "${data.client_id}" imported successfully!`, false);

            } catch (err) {
                console.error("Onboarding failed:", err);
                setStatus(`Import failed: ${err.message}`, true);

                onboardingRecords[applicationId] = {
                    ...(onboardingRecords[applicationId] || {}),
                    status: "IMPORT_FAILED",
                    last_error: err.message
                };
            } finally {
                importingIds.delete(applicationId);
                renderView();
                if (activeApplicant && activeApplicant.id === applicationId) {
                    renderDrawerOnboarding(activeApplicant);
                    renderDrawerActivity(activeApplicant);
                }
            }
        }

        async function handleOpenCandidate(clientId) {
            if (!clientId) return;

            try {
                sessionStorage.setItem("autofill:target-client-id", clientId);

                // Make background call to set active client
                fetch("/api/clients/active", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ client_id: clientId })
                }).catch(() => {});

                closeDetailsDrawer();

                const autofillNavLink = document.querySelector('[data-section-link="autofill"]');
                if (autofillNavLink) {
                    autofillNavLink.click();
                } else {
                    window.location.href = "/autofill";
                }
            } catch (err) {
                console.error("Could not switch to Autofill Hub:", err);
            }
        }

        // --- Core Supabase Actions (Preserved) ---
        async function markAsPayed(applicationId) {
            try {
                setStatus("Marking as paid...", false);
                const client = await getSupabaseClient();
                const response = await client
                    .from("applications")
                    .update({ is_payed: true })
                    .eq("id", applicationId);

                if (response.error) throw response.error;

                const app = allApplications.find(a => a.id === applicationId);
                if (app) app.is_payed = true;

                if (activeApplicant && activeApplicant.id === applicationId) {
                    activeApplicant.is_payed = true;
                    syncDrawerPaymentSection(activeApplicant);
                    renderDrawerOnboarding(activeApplicant);
                    renderDrawerActivity(activeApplicant);
                }

                setStatus("✓ Marked as paid.", false);
                renderView();
            } catch (err) {
                console.error("Mark as paid failed:", err);
                setStatus(`Failed to update payment status: ${err.message}`, true);
            }
        }

        async function nextStep(applicationId) {
            const application = allApplications.find(a => a.id === applicationId);
            if (!application) return;

            setStatus("Preparing Next Step (Cover Letter)...");
            const signedDocuments = await Promise.all(application.documents.map(p => getSignedDocument(p, application.document_meta?.[p]).catch(() => null)));
            const validDocs = signedDocuments.filter(Boolean);

            const prepared = {
                ...application,
                source_label: "Supabase",
                documents: validDocs,
                document_count: validDocs.length
            };

            const serialized = JSON.stringify(prepared);
            window.sessionStorage.setItem(APPLICATION_STORAGE_PREFIX + application.id, serialized);
            window.sessionStorage.setItem(LAST_APPLICATION_KEY, application.id);

            window.location.href = `/create-anschreibens?application_id=${encodeURIComponent(application.id)}&source=supabase`;
        }

        async function editApplication(applicationId) {
            const application = allApplications.find(a => a.id === applicationId);
            if (!application) return;

            const signedDocuments = await Promise.all(application.documents.map(p => getSignedDocument(p, application.document_meta?.[p]).catch(() => null)));
            const validDocs = signedDocuments.filter(Boolean);

            const prepared = {
                ...application,
                source_label: "Supabase",
                documents: validDocs,
                document_count: validDocs.length
            };

            window.sessionStorage.setItem(APPLICATION_STORAGE_PREFIX + application.id, JSON.stringify(prepared));
            window.sessionStorage.setItem(LAST_APPLICATION_KEY, application.id);

            window.location.href = `/create-anschreibens?application_id=${encodeURIComponent(application.id)}&source=supabase&mode=edit`;
        }

        async function deleteApplication(applicationId) {
            const application = allApplications.find(a => a.id === applicationId);
            if (!application) return;

            if (!confirm(`Delete application for "${application.full_name}"? This action cannot be undone.`)) {
                return;
            }

            try {
                pendingDeletes.add(applicationId);
                closeDetailsDrawer();
                setStatus("Deleting application...", false);

                const client = await getSupabaseClient();
                if (application.documents.length) {
                    await client.storage.from(STORAGE_BUCKET).remove(application.documents).catch(() => {});
                }

                const res = await client.from("applications").delete().eq("id", applicationId);
                if (res.error) throw res.error;

                allApplications = allApplications.filter(a => a.id !== applicationId);
                selectedIds.delete(applicationId);
                updateFilterDropdownOptions();
                setStatus("✓ Application deleted successfully.", false);
                renderView();
            } catch (err) {
                setStatus("Delete failed: " + err.message, true);
            } finally {
                pendingDeletes.delete(applicationId);
            }
        }

        // --- Export to CSV / JSON ---
        function exportApplications(format) {
            const filtered = getFilteredAndSortedApplications();
            const exportData = selectedIds.size > 0
                ? filtered.filter(a => selectedIds.has(a.id))
                : filtered;

            if (!exportData.length) {
                setStatus("No data available to export.", true);
                return;
            }

            const timestamp = new Date().toISOString().slice(0, 10);

            if (format === "json") {
                const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: "application/json" });
                const url = URL.createObjectURL(blob);
                const a = document.createElement("a");
                a.href = url;
                a.download = `applications_${timestamp}.json`;
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                URL.revokeObjectURL(url);
                setStatus(`✓ Exported ${exportData.length} applications as JSON.`);
            } else {
                const headers = ["Name", "Email", "WhatsApp", "Profession", "Language Level", "Application Package", "Invoice Amount", "Payment Method", "Payment Status", "Documents", "Submitted On"];
                const rows = exportData.map(a => [
                    `"${a.full_name.replace(/"/g, '""')}"`,
                    `"${a.email}"`,
                    `"${a.whatsapp}"`,
                    `"${a.field}"`,
                    `"${a.language_level}"`,
                    `"${a.pack}"`,
                    `"${a.price}"`,
                    `"${a.bank}"`,
                    `"${a.is_payed ? 'Paid' : 'Open'}"`,
                    a.document_count,
                    `"${a.created_at_display}"`
                ]);
                const csv = [headers.join(","), ...rows.map(r => r.join(","))].join("\n");
                const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
                const url = URL.createObjectURL(blob);
                const a = document.createElement("a");
                a.href = url;
                a.download = `applications_${timestamp}.csv`;
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                URL.revokeObjectURL(url);
                setStatus(`✓ Exported ${exportData.length} applications as CSV.`);
            }
            if (exportMenu) exportMenu.hidden = true;
        }

        // Export dropdown toggle
        exportBtn?.addEventListener("click", e => {
            e.stopPropagation();
            if (exportMenu) exportMenu.hidden = !exportMenu.hidden;
        });

        document.querySelectorAll("[data-export-format]").forEach(btn => {
            btn.addEventListener("click", () => exportApplications(btn.dataset.exportFormat));
        });

        document.addEventListener("click", () => {
            if (exportMenu) exportMenu.hidden = true;
            if (colVisibilityMenu) colVisibilityMenu.hidden = true;
        });

        // Action delegation across views
        root.addEventListener("click", e => {
            const btn = e.target.closest("[data-action]");
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            const action = btn.dataset.action;
            const id = btn.dataset.appId;

            if (action === "open-candidate") {
                handleOpenCandidate(btn.dataset.clientId);
                return;
            }

            if (!id) return;

            if (action === "details") openDetailsDrawer(id);
            if (action === "documents") openDetailsDrawer(id, "documents");
            if (action === "next-step") nextStep(id);
            if (action === "pay") markAsPayed(id);
            if (action === "onboard") handleOnboardCandidate(id);
        });

        // --- Event Listeners for Toolbar & Customization ---
        viewCardsBtn?.addEventListener("click", () => {
            preferences.viewMode = "cards";
            savePreferences();
            renderView();
        });
        viewCompactBtn?.addEventListener("click", () => {
            preferences.viewMode = "compact";
            savePreferences();
            renderView();
        });
        viewTableBtn?.addEventListener("click", () => {
            preferences.viewMode = "table";
            savePreferences();
            renderView();
        });

        columnsSelect?.addEventListener("change", () => {
            preferences.columns = columnsSelect.value;
            savePreferences();
            renderView();
        });

        densitySelect?.addEventListener("change", () => {
            preferences.density = densitySelect.value;
            savePreferences();
            renderView();
        });

        sortSelect?.addEventListener("change", () => {
            preferences.sortBy = sortSelect.value;
            savePreferences();
            renderView();
        });

        // Column Visibility Dropdown
        colVisibilityBtn?.addEventListener("click", e => {
            e.stopPropagation();
            if (colVisibilityMenu) colVisibilityMenu.hidden = !colVisibilityMenu.hidden;
        });
        colVisibilityMenu?.addEventListener("click", e => e.stopPropagation());

        colVisibilityMenu?.querySelectorAll("input[data-col]").forEach(cb => {
            const col = cb.dataset.col;
            cb.checked = preferences.visibleColumns[col] !== false;
            cb.addEventListener("change", () => {
                preferences.visibleColumns[col] = cb.checked;
                savePreferences();
                renderView();
            });
        });

        resetPrefsBtn?.addEventListener("click", () => {
            preferences = { ...defaultPreferences, visibleColumns: { ...defaultPreferences.visibleColumns } };
            savePreferences();
            syncControlsToPreferences();
            renderView();
            setStatus("View preferences reset to defaults.");
        });

        function syncControlsToPreferences() {
            if (columnsSelect) columnsSelect.value = preferences.columns;
            if (densitySelect) densitySelect.value = preferences.density;
            if (sortSelect) sortSelect.value = preferences.sortBy;
            if (pageSizeSelect) pageSizeSelect.value = preferences.pageSize;
            if (colVisibilityMenu) {
                colVisibilityMenu.querySelectorAll("input[data-col]").forEach(cb => {
                    cb.checked = preferences.visibleColumns[cb.dataset.col] !== false;
                });
            }
        }

        // Filter Toggle & Clear
        filterToggleBtn?.addEventListener("click", () => {
            if (filterDrawer) filterDrawer.hidden = !filterDrawer.hidden;
        });

        filterClearAllBtn?.addEventListener("click", clearAllFilters);
        emptyResetBtn?.addEventListener("click", clearAllFilters);

        // Search Input & Debouncing
        let searchTimer = null;
        searchInput?.addEventListener("input", () => {
            if (searchClearBtn) searchClearBtn.hidden = !searchInput.value;
            clearTimeout(searchTimer);
            searchTimer = setTimeout(() => {
                preferences.currentPage = 1;
                renderView();
            }, 200);
        });

        searchClearBtn?.addEventListener("click", () => {
            if (searchInput) searchInput.value = "";
            searchClearBtn.hidden = true;
            preferences.currentPage = 1;
            renderView();
        });

        // Filter Inputs Event Listeners
        [filterPack, filterLanguage, filterPayment, filterField, filterBank, filterDateFrom, filterDateTo].forEach(el => {
            el?.addEventListener("change", () => {
                preferences.currentPage = 1;
                renderView();
            });
        });

        // --- Data Fetching from Supabase ---
        async function loadApplications(force) {
            if ((hasLoaded && !force) || isLoading) return;

            setLoading(true);
            setStatus("Loading applications from Supabase...", false);
            if (emptyState) emptyState.hidden = true;

            try {
                const client = await getSupabaseClient();
                const [response, statusRes] = await Promise.all([
                    client
                        .from("applications")
                        .select("id,created_at,pack,full_name,email,whatsapp,bank,language_level,field,documents,is_payed")
                        .order("created_at", { ascending: false }),
                    fetch("/api/supabase/onboarding-status").then(r => r.ok ? r.json() : null).catch(() => null)
                ]);

                if (response.error) throw response.error;

                if (statusRes && statusRes.records) {
                    onboardingRecords = statusRes.records;
                }

                allApplications = (response.data || []).map(normalizeApplication);
                updateFilterDropdownOptions();
                syncControlsToPreferences();
                renderView();
                setStatus("", false);
                hasLoaded = true;
                loadAvailableDatasets(false);
            } catch (error) {
                console.error("Supabase load failed.", error);
                if (emptyState) emptyState.hidden = true;
                setStatus(error.message || "Could not load Supabase applications.", true);
            } finally {
                setLoading(false);
            }
        }

        refreshBtn?.addEventListener("click", () => {
            signedDocumentCache.clear();
            hasLoaded = false;
            loadAvailableDatasets(true);
            loadApplications(true);
        });

        // Auto-update dataset availability on dataset change events or window focus
        window.addEventListener("ausbildungDatasetsChanged", (e) => {
            if (e.detail && Array.isArray(e.detail.files)) {
                cachedDatasets = e.detail.files;
                datasetsLoaded = true;
                lastDatasetFetchTime = Date.now();
                updateAllDatasetBadges();
            } else {
                loadAvailableDatasets(true);
            }
        });

        window.addEventListener("focus", () => {
            if (cardsView && !cardsView.hidden) {
                loadAvailableDatasets(false);
            }
        });

        // -------------------------------------------------------------
        // Tooltip Event Listeners (Hover, Focus, Mobile Tap, Dismiss)
        // -------------------------------------------------------------
        document.addEventListener("pointerover", (e) => {
            const badge = e.target.closest(".sp-dataset-badge");
            if (badge) {
                scheduleShowTooltip(badge, 80);
            }
        });

        document.addEventListener("pointerout", (e) => {
            const badge = e.target.closest(".sp-dataset-badge");
            if (badge) {
                const related = e.relatedTarget;
                if (datasetTooltipEl && datasetTooltipEl.contains(related)) {
                    return;
                }
                scheduleHideTooltip(160);
            }
        });

        document.addEventListener("focusin", (e) => {
            const badge = e.target.closest(".sp-dataset-badge");
            if (badge) {
                showTooltip(badge);
            }
        });

        document.addEventListener("focusout", (e) => {
            const badge = e.target.closest(".sp-dataset-badge");
            if (badge) {
                scheduleHideTooltip(120);
            }
        });

        function triggerAusbildungSearch(profession, location = "") {
            hideTooltip();

            // Navigate to Search section
            const searchNav = document.querySelector('[data-section-link="search"]');
            if (searchNav) {
                searchNav.click();
            } else {
                window.history.pushState({}, "", "/");
                window.dispatchEvent(new PopStateEvent("popstate"));
            }

            // Select Ausbildung mode, populate keyword and location, and start scraping
            setTimeout(() => {
                const modeAusbildung = document.getElementById("mode_ausbildung");
                if (modeAusbildung) {
                    modeAusbildung.checked = true;
                    modeAusbildung.dispatchEvent(new Event("change"));
                }

                const kwInput = document.getElementById("keyword");
                if (kwInput) {
                    const clean = String(profession || "").replace(/[\(\[\{][^\)\]\}]{1,10}[\)\]\}]/g, "").trim();
                    if (/^ausbildung\s+(als|zum|zur)?/i.test(clean)) {
                        kwInput.value = clean;
                    } else if (clean) {
                        kwInput.value = `Ausbildung als ${clean}`;
                    } else {
                        kwInput.value = "Ausbildung als ";
                    }
                }

                const locInput = document.getElementById("location");
                if (locInput && location) {
                    locInput.value = String(location).trim();
                }

                const searchForm = document.getElementById("search_form_1");
                if (searchForm) {
                    searchForm.scrollIntoView({ behavior: "smooth", block: "center" });
                    // Automatically trigger search discovery and scraping for the missing profession
                    setTimeout(() => {
                        const submitBtn = document.getElementById("search_btn_1");
                        if (submitBtn) {
                            submitBtn.click();
                        } else {
                            searchForm.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
                        }
                    }, 120);
                } else if (kwInput) {
                    kwInput.focus();
                }
            }, 100);
        }

        document.addEventListener("click", (e) => {
            const actionBtn = e.target.closest('[data-action="search-ausbildung"]');
            if (actionBtn) {
                e.preventDefault();
                e.stopPropagation();
                const prof = actionBtn.dataset.profession || "";
                const loc = actionBtn.dataset.location || "";
                triggerAusbildungSearch(prof, loc);
                return;
            }

            const badge = e.target.closest(".sp-dataset-badge");
            if (badge) {
                e.stopPropagation();
                if (activeTooltipBadge === badge && datasetTooltipEl && datasetTooltipEl.classList.contains("is-visible")) {
                    hideTooltip();
                } else {
                    showTooltip(badge);
                }
                return;
            }
            if (datasetTooltipEl && !datasetTooltipEl.contains(e.target)) {
                hideTooltip();
            }
        });

        document.addEventListener("keydown", (e) => {
            if (e.key === "Escape") {
                hideTooltip();
            }
        });

        window.addEventListener("scroll", () => {
            if (activeTooltipBadge && datasetTooltipEl && datasetTooltipEl.classList.contains("is-visible")) {
                positionTooltip(activeTooltipBadge, datasetTooltipEl);
            }
        }, { passive: true });

        window.addEventListener("resize", () => {
            if (activeTooltipBadge && datasetTooltipEl && datasetTooltipEl.classList.contains("is-visible")) {
                positionTooltip(activeTooltipBadge, datasetTooltipEl);
            }
        }, { passive: true });

        return {
            show() {
                loadAvailableDatasets(true);
                loadApplications(false);
            },
            hide() {
                closeDetailsDrawer();
                hideTooltip();
            }
        };
    };
})();
