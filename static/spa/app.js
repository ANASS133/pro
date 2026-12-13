(function () {
    const root = document.querySelector(".spa-shell");
    if (!root) {
        return;
    }

    const routeToSection = {
        "/": "search",
        "/dashboard": "dashboard",
        "/firebase": "supabase",
        "/supabase": "supabase",
        "/money": "money",
        "/ausbildungen": "ausbildungen",
        "/create-anschreibens": "create-anschreibens",
        "/send-emails": "send-emails",
        "/google-maps": "search",
        "/autofill": "autofill",
        "/autofill-hub": "autofill",
        "/ai-settings": "ai-settings",
        "/ki-einstellungen": "ai-settings",
        "/whatsapp": "whatsapp",
    };

    const sectionToRoute = {
        search: "/",
        dashboard: "/dashboard",
        supabase: "/supabase",
        money: "/money",
        ausbildungen: "/ausbildungen",
        "create-anschreibens": "/create-anschreibens",
        "send-emails": "/send-emails",
        autofill: "/autofill",
        "ai-settings": "/ai-settings",
        whatsapp: "/whatsapp",
    };

    const titleBySection = {
        search: "JobScout | Search",
        dashboard: "JobScout | Dashboard",
        supabase: "JobScout | Applications",
        money: "JobScout | Revenue & Money",
        ausbildungen: "JobScout | Apprenticeships",
        "create-anschreibens": "JobScout | Cover Letters",
        "send-emails": "JobScout | Send Emails",
        autofill: "JobScout | Autofill Hub",
        "ai-settings": "JobScout | AI Settings",
        whatsapp: "JobScout | WhatsApp AI Center",
    };

    const sections = Array.from(document.querySelectorAll("[data-section]"));
    const navLinks = Array.from(document.querySelectorAll("[data-section-link]"));
    const factories = window.SPASections || {};
    const controllers = {
        search: typeof factories.createSearchSection === "function"
            ? factories.createSearchSection()
            : { show() {}, hide() {} },
        dashboard: typeof factories.createDashboardSection === "function"
            ? factories.createDashboardSection()
            : { show() {}, hide() {} },
        supabase: typeof factories.createSupabaseSection === "function"
            ? factories.createSupabaseSection()
            : { show() {}, hide() {} },
        money: typeof factories.createMoneySection === "function"
            ? factories.createMoneySection()
            : { show() {}, hide() {} },
        ausbildungen: typeof factories.createAusbildungenSection === "function"
            ? factories.createAusbildungenSection()
            : { show() {}, hide() {} },
        "create-anschreibens": typeof factories.createCreateAnschreibensSection === "function"
            ? factories.createCreateAnschreibensSection()
            : { show() {}, hide() {} },
        "send-emails": typeof factories.createSendEmailsSection === "function"
            ? factories.createSendEmailsSection()
            : { show() {}, hide() {} },
        autofill: typeof factories.createAutofillHubSection === "function"
            ? factories.createAutofillHubSection()
            : { show() {}, hide() {} },
        "ai-settings": typeof factories.createAISettingsSection === "function"
            ? factories.createAISettingsSection()
            : { show() {}, hide() {} },
        whatsapp: typeof factories.createWhatsAppSection === "function"
            ? factories.createWhatsAppSection()
            : { show() {}, hide() {} },
    };

    let activeSection = "";

    function normalizePath(pathname) {
        const value = String(pathname || "/").trim() || "/";
        if (value.length > 1 && value.endsWith("/")) {
            return value.slice(0, -1);
        }
        return value;
    }

    function getSectionForPath(pathname) {
        return routeToSection[normalizePath(pathname)] || window.APP_INITIAL_SECTION || "search";
    }

    function setActiveNav(sectionKey) {
        navLinks.forEach((link) => {
            const isActive = String(link.dataset.sectionLink || "") === sectionKey;
            link.classList.toggle("is-active", isActive);
            if (isActive) {
                link.setAttribute("aria-current", "page");
            } else {
                link.removeAttribute("aria-current");
            }
        });
    }

    function showSection(sectionKey, pushState) {
        const normalizedSection = sectionToRoute[sectionKey] ? sectionKey : "search";

        if (normalizedSection === activeSection) {
            if (pushState && normalizePath(window.location.pathname) !== sectionToRoute[normalizedSection]) {
                window.history.pushState({}, "", sectionToRoute[normalizedSection]);
            }
            if (normalizedSection === "search") controllers.search.show();
            setActiveNav(normalizedSection);
            document.title = titleBySection[normalizedSection] || titleBySection.search;
            return;
        }

        if (activeSection && controllers[activeSection] && typeof controllers[activeSection].hide === "function") {
            controllers[activeSection].hide();
        }

        sections.forEach((section) => {
            section.hidden = String(section.dataset.section || "") !== normalizedSection;
        });

        activeSection = normalizedSection;
        setActiveNav(normalizedSection);
        document.title = titleBySection[normalizedSection] || titleBySection.search;

        if (pushState && normalizePath(window.location.pathname) !== sectionToRoute[normalizedSection]) {
            window.history.pushState({}, "", sectionToRoute[normalizedSection]);
        }

        if (controllers[normalizedSection] && typeof controllers[normalizedSection].show === "function") {
            controllers[normalizedSection].show();
        }
    }

    document.addEventListener("click", (event) => {
        const link = event.target.closest("[data-section-link]");
        if (!link) {
            return;
        }

        event.preventDefault();
        showSection(String(link.dataset.sectionLink || "search"), true);
    });

    window.addEventListener("popstate", () => {
        showSection(getSectionForPath(window.location.pathname), false);
    });

    showSection(getSectionForPath(window.location.pathname), false);

    // Sidebar Collapse Logic
    const sidebar = document.getElementById("shell-sidebar");
    const collapseBtn = document.getElementById("sidebar-collapse-btn");

    if (sidebar && collapseBtn) {
        const isCollapsed = localStorage.getItem("sidebar_collapsed") === "true";
        if (isCollapsed) {
            sidebar.classList.add("is-collapsed");
        }

        const toggleSidebar = () => {
            sidebar.classList.toggle("is-collapsed");
            const collapsedNow = sidebar.classList.contains("is-collapsed");
            localStorage.setItem("sidebar_collapsed", collapsedNow ? "true" : "false");
        };

        collapseBtn.addEventListener("click", toggleSidebar);

        const brandBadge = document.getElementById("sidebar-brand-badge");
        if (brandBadge) {
            brandBadge.addEventListener("click", () => {
                if (sidebar.classList.contains("is-collapsed")) {
                    toggleSidebar();
                }
            });
        }
    }

    // Continuous backend liveness is owned by backend-health.js, independently of SSE.

    // Sidebar Real-Time System Monitor (3s polling)
    const sysMonRoot = document.getElementById("sidebar-system-monitor");
    if (sysMonRoot) {
        const dotEl = document.getElementById("sys-mon-dot");
        const workersBadgeEl = document.getElementById("sys-mon-workers-badge");
        const ramTextEl = document.getElementById("sys-mon-ram-text");
        const ramBarEl = document.getElementById("sys-mon-ram-bar");
        const cpuTextEl = document.getElementById("sys-mon-cpu-text");
        const cpuBarEl = document.getElementById("sys-mon-cpu-bar");
        const appRamEl = document.getElementById("sys-mon-app-ram");
        const scraperRamEl = document.getElementById("sys-mon-scraper-ram");
        const workersCountEl = document.getElementById("sys-mon-workers-count");

        let sysMonInFlight = false;

        function clampPercent(val) {
            const num = Number(val);
            if (!Number.isFinite(num)) return 0;
            return Math.max(0, Math.min(100, num));
        }

        function levelClassForPercent(pct) {
            if (pct > 80) return "is-high";
            if (pct >= 60) return "is-mid";
            return "is-low";
        }

        function formatMegabytes(mbVal) {
            const mb = Number(mbVal);
            if (!Number.isFinite(mb) || mb <= 0) return "0 MB";
            if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
            return `${Math.round(mb)} MB`;
        }

        function updateBar(barEl, pct) {
            if (!barEl) return;
            const clamped = clampPercent(pct);
            barEl.style.width = `${clamped.toFixed(1)}%`;
            barEl.classList.remove("is-low", "is-mid", "is-high");
            barEl.classList.add(levelClassForPercent(clamped));
        }

        async function pollSystemResources() {
            if (sysMonInFlight || document.hidden) return;
            sysMonInFlight = true;
            try {
                const res = await fetch("/api/system/resources", { cache: "no-store" });
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                const data = await res.json();

                const ramUsed = Number(data?.ram?.used_gb ?? 0);
                const ramTotal = Number(data?.ram?.total_gb ?? 0);
                const ramPct = clampPercent(data?.ram?.percent ?? 0);
                const cpuPct = clampPercent(data?.cpu?.percent ?? 0);
                const appMb = Number(data?.jobscout?.ram_mb ?? 0);
                const scraperMb = Number(data?.scrapers?.ram_mb ?? 0);
                const scraperProcs = Number(data?.scrapers?.process_count ?? 0);
                const activeWorkers = Number(data?.scrapers?.active_workers ?? 0);

                if (ramTextEl) {
                    ramTextEl.textContent = `${ramUsed.toFixed(1)}/${ramTotal.toFixed(1)}G (${Math.round(ramPct)}%)`;
                    ramTextEl.title = `System RAM: ${ramUsed.toFixed(2)} GB / ${ramTotal.toFixed(2)} GB (${ramPct.toFixed(1)}%)`;
                }
                updateBar(ramBarEl, ramPct);

                if (cpuTextEl) {
                    cpuTextEl.textContent = `${cpuPct.toFixed(1)}%`;
                }
                updateBar(cpuBarEl, cpuPct);

                if (appRamEl) {
                    appRamEl.textContent = formatMegabytes(appMb);
                }
                if (scraperRamEl) {
                    scraperRamEl.textContent = formatMegabytes(scraperMb);
                    scraperRamEl.parentElement.title = `Scraper subprocesses & browsers: ${formatMegabytes(scraperMb)} (${scraperProcs} proc${scraperProcs === 1 ? "" : "s"})`;
                }
                if (workersCountEl) {
                    workersCountEl.textContent = String(activeWorkers);
                    workersCountEl.classList.toggle("is-active", activeWorkers > 0);
                }
                if (workersBadgeEl) {
                    workersBadgeEl.textContent = `${activeWorkers} W`;
                    workersBadgeEl.classList.toggle("is-active", activeWorkers > 0);
                    workersBadgeEl.title = `${activeWorkers} active scraper worker${activeWorkers === 1 ? "" : "s"}`;
                }
                if (dotEl) {
                    const peak = Math.max(ramPct, cpuPct);
                    dotEl.classList.remove("is-warn", "is-high", "is-offline");
                    if (peak > 80) {
                        dotEl.classList.add("is-high");
                    } else if (peak >= 60) {
                        dotEl.classList.add("is-warn");
                    }
                }
            } catch (_err) {
                if (dotEl) {
                    dotEl.classList.remove("is-warn", "is-high");
                    dotEl.classList.add("is-offline");
                }
            } finally {
                sysMonInFlight = false;
            }
        }

        pollSystemResources();
        window.setInterval(pollSystemResources, 3000);
        document.addEventListener("visibilitychange", () => {
            if (!document.hidden) {
                pollSystemResources();
            }
        });
    }

})();
