(function () {
    const sections = window.SPASections || {};

    function createAnschreibenSection(config) {
        const prefix = String(config?.prefix || "").trim();
        const root = document.getElementById(`${prefix}-section`);
        if (!root || !prefix) {
            return {
                show() {},
                hide() {},
            };
        }

        const utils = window.SPAUtils || {};
        const fetchJson = typeof utils.fetchJson === "function"
            ? utils.fetchJson
            : async function fallbackFetchJson(url, options) {
                const response = await fetch(url, options);
                const payload = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(payload.error || payload.message || `Request failed (${response.status})`);
                }
                return payload;
            };
        const escapeHtml = typeof utils.escapeHtml === "function"
            ? utils.escapeHtml
            : function fallbackEscapeHtml(value) {
                return String(value ?? "")
                    .replace(/&/g, "&amp;")
                    .replace(/</g, "&lt;")
                    .replace(/>/g, "&gt;")
                    .replace(/"/g, "&quot;")
                    .replace(/'/g, "&#39;");
            };

        const API_BASE = "/api";
        const defaultTemplate = "";
        const defaultFilenameFormatLabel = String(config?.defaultFilenameFormatLabel || "Auto from Company");
        const dataSourceMode = String(config?.dataSourceMode || "export-selector");
        const transferEnabled = Boolean(config?.transferEnabled);
        const defaultLayout = {
            font_size: 11,
            line_height: 5,
            margin_top: 20,
            margin_left: 20,
            margin_right: 20,
            margin_bottom: 20,
            text_width: 170,
            text_height: 257,
        };

        const state = {
            sessionId: null,
            editCampaignId: null,
            columns: [],
            previewRows: [],
            designPdfName: null,
            activeBgTemplateId: null,
            cachedBgTemplates: null,
            transferReadyCount: 0,
            templates: [defaultTemplate],
            activeTemplateIndex: 0,
            filenameFormat: "{{Unternehmen}}",
            variantNames: ["Variation 1"],
            previewRowIndex: 0,
            workMode: "bulk",
            uploadedSourceFile: null,
            activeProfessionKey: "",
            isDirty: false,
            history: [],
            historyIndex: -1,
            displayMode: "split",
            livePreviewObjectUrl: "",
            livePreviewDebounceTimer: null,
            autoFit: true,
            minFontSize: 8.0,
            selectedFont: "helvetica",
            showFoldMarks: false,
            dinPreset: null,
            watermarkText: "",
        };

        function byId(name) {
            return document.getElementById(`${prefix}-${name}`);
        }

        const els = {
            studioRoot: document.getElementById(`${prefix}-studio`),
            modeBtns: root.querySelectorAll(".as-mode-btn"),
            saveStatusPill: byId("saveStatusPill"),
            duplicateTemplateBtn: byId("duplicateTemplateBtn"),
            renameTemplateBtn: byId("renameTemplateBtn"),
            activeVariantTitle: document.getElementById("as-active-variant-title"),
            wordCountEl: document.getElementById("as-word-count"),
            charCountEl: document.getElementById("as-char-count"),
            autoDraftNote: document.getElementById("as-auto-draft-note"),
            editorUndoBtn: document.getElementById("as-editor-undo"),
            editorRedoBtn: document.getElementById("as-editor-redo"),
            livePreviewIframe: document.getElementById("as-live-preview-iframe"),
            livePreviewPlaceholder: document.getElementById("as-preview-placeholder"),
            liveDocName: document.getElementById("as-live-doc-name"),
            recordPrevBtn: document.getElementById("as-record-prev"),
            recordNextBtn: document.getElementById("as-record-next"),
            recordIndicator: document.getElementById("as-record-indicator"),
            refreshPreviewBtn: document.getElementById("as-refresh-preview"),
            checkRecords: document.getElementById("as-check-records"),
            checkVariants: document.getElementById("as-check-variants"),
            checkDesign: document.getElementById("as-check-design"),
            checkPlaceholders: document.getElementById("as-check-placeholders"),
            readinessPill: document.getElementById("as-readiness-pill"),
            placeholderSearch: document.getElementById("as-placeholder-search"),
            placeholderAccordion: document.getElementById("as-placeholder-accordion"),
            placeholderToggle: document.getElementById("as-placeholder-toggle"),
            placeholderCounter: document.getElementById("as-placeholder-counter"),
            error: byId("error"),
            exportSelect: byId("exportSelect"),
            clientSelect: byId("clientSelect"),
            loadExportBtn: byId("loadExportBtn"),
            sourcePrompt: byId("sourcePrompt"),
            fileInfo: byId("fileInfo"),
            fileName: byId("fileName"),
            rowCount: byId("rowCount"),
            applicationSummary: byId("applicationSummary"),
            summaryName: byId("summaryName"),
            summaryEmail: byId("summaryEmail"),
            summaryWhatsapp: byId("summaryWhatsapp"),
            summaryBereich: byId("summaryBereich"),
            summaryBewerbungen: byId("summaryBewerbungen"),
            summaryDocuments: byId("summaryDocuments"),
            columnList: byId("columnList"),
            dataPreview: byId("dataPreview"),
            previewTable: byId("previewTable"),
            designDropZone: byId("designDropZone"),
            designFileInput: byId("designFileInput"),
            designFileInfo: byId("designFileInfo"),
            designFileName: byId("designFileName"),
            removeDesignBtn: byId("removeDesignBtn"),
            bgTemplatesBtn: byId("bgTemplatesBtn"),
            bgTemplatesModal: byId("bgTemplatesModal"),
            closeBgTemplatesBtn: byId("closeBgTemplatesBtn"),
            cancelBgModalBtn: byId("cancelBgModalBtn"),
            clearBgTemplateBtn: byId("clearBgTemplateBtn"),
            bgTemplatesList: byId("bgTemplatesList"),
            placeholderTags: byId("placeholderTags"),
            templateList: byId("templateList"),
            addTemplateBtn: byId("addTemplateBtn"),
            deleteTemplateBtn: byId("deleteTemplateBtn"),
            formatToolbar: byId("formatToolbar"),
            templateEditor: byId("templateEditor"),
            saveTemplateBtn: byId("saveTemplateBtn"),
            resetTemplateBtn: byId("resetTemplateBtn"),
            validationResult: byId("validationResult"),
            filenameFormat: byId("filenameFormat"),
            fontSizeInput: byId("fontSizeInput"),
            lineHeightInput: byId("lineHeightInput"),
            marginTopInput: byId("marginTopInput"),
            marginLeftInput: byId("marginLeftInput"),
            marginRightInput: byId("marginRightInput"),
            marginBottomInput: byId("marginBottomInput"),
            textWidthInput: byId("textWidthInput"),
            textHeightInput: byId("textHeightInput"),
            resetLayoutBtn: byId("resetLayoutBtn"),
            previewBtn: byId("previewBtn"),
            generateBtn: byId("generateBtn"),
            toEmailBtn: byId("toEmailBtn"),
            progressArea: byId("progressArea"),
            progressFill: byId("progressFill"),
            progressText: byId("progressText"),
            previewModal: byId("previewModal"),
            pdfPreview: byId("pdfPreview"),
            closeModalBtn: byId("closeModalBtn"),
            closeFooterBtn: byId("closeFooterBtn"),
            toast: byId("toast"),
            pdfContainer: byId("pdfContainer"),
            pdfIframe: byId("pdfIframe"),
            extractPageInput: byId("extractPageInput"),
            extractBtn: byId("extractBtn"),
            extractStatus: byId("extractStatus"),
            aiTemplatizeBtn: byId("aiTemplatizeBtn"),
            aiTemplatizeStatus: byId("aiTemplatizeStatus"),
            documentList: byId("documentList"),
            documentViewerTitle: byId("documentViewerTitle"),
            documentOpenLink: byId("documentOpenLink"),
            atsTailorBtn: byId("atsTailorBtn"),
            atsModal: byId("atsModal"),
            closeAtsModalBtn: byId("closeAtsModalBtn"),
            atsJobTitle: byId("atsJobTitle"),
            atsCompanyName: byId("atsCompanyName"),
            atsRequirements: byId("atsRequirements"),
            atsCustomBullets: byId("atsCustomBullets"),
            atsRunBtn: byId("atsRunBtn"),
            atsCostBadge: byId("atsCostBadge"),
            atsCostText: byId("atsCostText"),
            atsResultArea: byId("atsResultArea"),
            atsResultBullets: byId("atsResultBullets"),
            atsInsertBtn: byId("atsInsertBtn"),
            atsCopyBtn: byId("atsCopyBtn"),
            goldenHookBtn: byId("goldenHookBtn"),
            goldenHookModal: byId("goldenHookModal"),
            closeGoldenHookModalBtn: byId("closeGoldenHookModalBtn"),
            hookCompanyName: byId("hookCompanyName"),
            hookJobTitle: byId("hookJobTitle"),
            hookContext: byId("hookContext"),
            hookRunBtn: byId("hookRunBtn"),
            hookCostBadge: byId("hookCostBadge"),
            hookCostText: byId("hookCostText"),
            hookResultArea: byId("hookResultArea"),
            hookResultText: byId("hookResultText"),
            hookInsertBtn: byId("hookInsertBtn"),
            hookCopyBtn: byId("hookCopyBtn"),
            expQuickTab: document.getElementById("as-exp-quick-tab"),
            expAdvancedTab: document.getElementById("as-exp-advanced-tab"),
            quickGenPanel: document.getElementById("as-quick-generator-panel"),
            advToolbar: document.getElementById("as-advanced-toolbar"),
            advEditorWrapper: document.getElementById("as-advanced-editor-wrapper"),
            toggleAdvEditor: document.getElementById("as-toggle-advanced-editor"),
            quickClientSelect: document.getElementById("as-quick-client-select"),
            quickCvCard: document.getElementById("as-quick-cv-card"),
            quickCvAvatar: document.getElementById("as-quick-cv-avatar"),
            quickCvName: document.getElementById("as-quick-cv-name"),
            quickCvBadge: document.getElementById("as-quick-cv-badge"),
            quickCvField: document.getElementById("as-quick-cv-field"),
            quickCvLocation: document.getElementById("as-quick-cv-location"),
            quickCvEmail: document.getElementById("as-quick-cv-email"),
            quickCvExp: document.getElementById("as-quick-cv-exp"),
            quickCvTarget: document.getElementById("as-quick-cv-target"),
            quickCvSkillsRow: document.getElementById("as-quick-cv-skills-row"),
            quickCompanyInput: document.getElementById("as-quick-company-input"),
            quickPositionInput: document.getElementById("as-quick-position-input"),
            quickCityInput: document.getElementById("as-quick-city-input"),
            quickContactInput: document.getElementById("as-quick-contact-input"),
            quickGenerateBtn: document.getElementById("as-quick-generate-btn"),
            quickGenerateText: document.getElementById("as-quick-generate-text"),
            quickGenStatus: document.getElementById("as-quick-gen-status"),
            quickDownloadPdfBtn: document.getElementById("as-quick-download-pdf-btn"),
            quickCopyTextBtn: document.getElementById("as-quick-copy-text-btn"),
            quickPreviewWinBtn: document.getElementById("as-quick-preview-win-btn"),
            aiEnginePill: document.getElementById("as-ai-engine-pill"),
            quickRefineBar: document.getElementById("as-quick-refine-bar"),
            btnRegenerate: document.getElementById("as-btn-regenerate"),
            btnImprove: document.getElementById("as-btn-improve"),
            btnConcise: document.getElementById("as-btn-concise"),
            btnFormal: document.getElementById("as-btn-formal"),
            btnNatural: document.getElementById("as-btn-natural"),
            editorRefineStatus: document.getElementById("as-editor-refine-status"),
            modeSingleBtn: document.getElementById("as-mode-single-btn"),
            modeBulkBtn: document.getElementById("as-mode-bulk-btn"),
            openDesignDrawerBtn: document.getElementById("as-open-design-drawer-btn"),
            closeDesignDrawerBtn: document.getElementById("as-close-design-drawer-btn"),
            designDrawer: document.getElementById("as-design-drawer"),
            designDrawerBackdrop: document.getElementById("as-design-drawer-backdrop"),
            designActiveDot: document.getElementById("as-design-active-dot"),
            blockerBanner: document.getElementById("as-blocker-banner"),
            blockerText: document.getElementById("as-blocker-text"),
            moreAiMenu: document.getElementById("as-more-ai-menu"),
            generateBtnLabel: document.getElementById("as-generate-btn-label"),
            previewDownloadBtn: document.getElementById("as-preview-download-btn"),
            layoutPresetBtns: root.querySelectorAll("[data-layout-preset]"),
            sourceFileDropzone: document.getElementById("as-source-file-dropzone"),
            sourceFileInput: document.getElementById("as-source-file-input"),
            sourceFilePill: document.getElementById("as-source-file-pill"),
            sourceTypeBadge: document.getElementById("as-source-type-badge"),
            sourceFileName: document.getElementById("as-source-file-name"),
            sourceFileClear: document.getElementById("as-source-file-clear"),
            professionPills: root.querySelectorAll("[data-profession-template]"),
            abVariantsToggle: document.getElementById("as-ab-variants-toggle"),
            buildTemplateBtn: document.getElementById("as-build-template-btn"),
            buildTemplateText: document.getElementById("as-build-template-text"),
            generateAbBtn: document.getElementById("as-generate-ab-btn"),
            inlineStationeryBtn: document.getElementById("as-inline-stationery-btn"),
            toEmailLabel: document.getElementById("as-to-email-label"),
        };

        const requiredKeys = [
            "templateEditor",
            "previewBtn",
            "generateBtn",
            "progressArea",
            "previewModal",
            "pdfPreview",
            "designDropZone",
            "designFileInput",
            "designFileInfo",
            "designFileName",
            "placeholderTags",
            "templateList",
            "addTemplateBtn",
            "deleteTemplateBtn",
            "formatToolbar",
            "saveTemplateBtn",
            "resetTemplateBtn",
            "validationResult",
            "filenameFormat",
            "fontSizeInput",
            "lineHeightInput",
            "marginTopInput",
            "marginLeftInput",
            "marginRightInput",
            "marginBottomInput",
            "textWidthInput",
            "textHeightInput",
            "resetLayoutBtn",
            "progressFill",
            "progressText",
            "closeModalBtn",
            "closeFooterBtn",
            "toast",
            "columnList",
        ];

        if (requiredKeys.some((key) => !els[key])) {
            return {
                show() {},
                hide() {},
            };
        }

        if (!els.exportSelect) {
            return {
                show() {},
                hide() {},
            };
        }

        if (dataSourceMode === "firebase-application" && !els.sourcePrompt) {
            return {
                show() {},
                hide() {},
            };
        }

        const applicationStoragePrefix = "create-anschreibens:application:";
        const lastApplicationKey = "create-anschreibens:last-application";
        const firebaseApplicationStoragePrefix = "create-anschreibens:firebase-application:";
        const firebaseLastApplicationKey = "create-anschreibens:last-firebase-application";
        const noDataMessage = dataSourceMode === "firebase-application"
            ? "Please load an application first"
            : "Please load export data first";

        let initialized = false;
        let toastTimer = null;
        let previewObjectUrl = "";
        let lastBootstrapKey = "";
        let exportOptionsLoaded = false;
        let exportOptionsRequest = null;
        let firebaseBereich = "";

        function ensureTemplateState() {
            if (!Array.isArray(state.templates) || !state.templates.length) {
                state.templates = [defaultTemplate];
            }
            if (!Array.isArray(state.variantNames)) {
                state.variantNames = [];
            }
            while (state.variantNames.length < state.templates.length) {
                state.variantNames.push(`Variation ${state.variantNames.length + 1}`);
            }
            if (
                state.activeTemplateIndex < 0
                || state.activeTemplateIndex >= state.templates.length
            ) {
                state.activeTemplateIndex = 0;
            }
        }

        function toNumber(value, fallback) {
            const n = Number.parseFloat(value);
            return Number.isFinite(n) ? n : fallback;
        }

        function clampPercent(value) {
            const parsed = Number(value || 0);
            if (!Number.isFinite(parsed)) {
                return 0;
            }
            return Math.max(0, Math.min(100, parsed));
        }

        function clearInlineError() {
            if (!els.error) {
                return;
            }
            els.error.hidden = true;
            els.error.textContent = "";
        }

        function showInlineError(message) {
            if (!els.error) {
                return;
            }
            els.error.textContent = String(message || "").trim() || "Unknown error.";
            els.error.hidden = false;
        }

        function showToast(message, timeout) {
            const duration = Number(timeout || 2600);
            if (toastTimer) {
                window.clearTimeout(toastTimer);
            }
            els.toast.textContent = String(message || "").trim();
            els.toast.hidden = false;
            toastTimer = window.setTimeout(() => {
                els.toast.hidden = true;
            }, duration);
        }

        function showProgress(message, percent) {
            els.progressArea.hidden = false;
            els.progressText.textContent = String(message || "");
            els.progressFill.style.width = `${clampPercent(percent)}%`;
        }

        function hideProgress() {
            els.progressArea.hidden = true;
            els.progressText.textContent = "Generating PDFs...";
            els.progressFill.style.width = "0%";
        }

        function setValidation(type, message) {
            els.validationResult.className = "anschreiben-validation-result";
            if (type === "ok") {
                els.validationResult.classList.add("is-ok");
            } else if (type === "warn") {
                els.validationResult.classList.add("is-warn");
            }
            els.validationResult.textContent = String(message || "");
            els.validationResult.hidden = false;
        }

        function clearValidation() {
            els.validationResult.className = "anschreiben-validation-result";
            els.validationResult.textContent = "";
            els.validationResult.hidden = true;
        }

        function syncFilenameFormatDisplay(filenameFormat) {
            const raw = String(filenameFormat || "{{Unternehmen}}").trim() || "{{Unternehmen}}";
            state.filenameFormat = raw;
            els.filenameFormat.value = raw === "{{Unternehmen}}" ? defaultFilenameFormatLabel : raw;
        }

        const LAYOUT_PRESETS = {
            din5008: {
                font_size: 11,
                line_height: 5,
                margin_top: 20,
                margin_bottom: 20,
                margin_left: 20,
                margin_right: 20,
                text_width: 170,
                text_height: 257,
            },
            compact: {
                font_size: 10,
                line_height: 4.5,
                margin_top: 16,
                margin_bottom: 16,
                margin_left: 18,
                margin_right: 18,
                text_width: 174,
                text_height: 265,
            },
            spacious: {
                font_size: 11.5,
                line_height: 5.5,
                margin_top: 24,
                margin_bottom: 24,
                margin_left: 24,
                margin_right: 24,
                text_width: 162,
                text_height: 249,
            },
        };

        function matchesLayoutPreset(preset) {
            return (
                toNumber(els.fontSizeInput.value, defaultLayout.font_size) === preset.font_size
                && toNumber(els.lineHeightInput.value, defaultLayout.line_height) === preset.line_height
                && toNumber(els.marginTopInput.value, defaultLayout.margin_top) === preset.margin_top
                && toNumber(els.marginBottomInput.value, defaultLayout.margin_bottom) === preset.margin_bottom
                && toNumber(els.marginLeftInput.value, defaultLayout.margin_left) === preset.margin_left
                && toNumber(els.marginRightInput.value, defaultLayout.margin_right) === preset.margin_right
                && toNumber(els.textWidthInput.value, defaultLayout.text_width) === preset.text_width
                && toNumber(els.textHeightInput.value, defaultLayout.text_height) === preset.text_height
            );
        }

        function syncLayoutPresetState() {
            let activeKey = null;
            Object.entries(LAYOUT_PRESETS).forEach(([key, preset]) => {
                if (matchesLayoutPreset(preset)) {
                    activeKey = key;
                }
            });
            if (els.layoutPresetBtns) {
                els.layoutPresetBtns.forEach((btn) => {
                    btn.classList.toggle("is-active", btn.dataset.layoutPreset === activeKey);
                });
            }
            updateDesignIndicator(activeKey);
        }

        function updateDesignIndicator(activePresetKey) {
            if (!els.designActiveDot) return;
            const hasStationery = Boolean(state.activeBgTemplateId || state.designPdfName);
            const isDefaultPreset = activePresetKey ? activePresetKey === "din5008" : matchesLayoutPreset(LAYOUT_PRESETS.din5008);
            els.designActiveDot.hidden = !(hasStationery || !isDefaultPreset);
        }

        function applyLayoutPreset(presetKey) {
            const preset = LAYOUT_PRESETS[presetKey];
            if (!preset) return;
            setLayoutInputs(preset);
            syncLayoutPresetState();
            scheduleLivePreviewUpdate();
        }

        function setLayoutInputs(layout) {
            const normalizedLayout = layout || {};
            els.fontSizeInput.value = normalizedLayout.font_size ?? defaultLayout.font_size;
            els.lineHeightInput.value = normalizedLayout.line_height ?? defaultLayout.line_height;
            els.marginTopInput.value = normalizedLayout.margin_top ?? defaultLayout.margin_top;
            els.marginLeftInput.value = normalizedLayout.margin_left ?? defaultLayout.margin_left;
            els.marginRightInput.value = normalizedLayout.margin_right ?? defaultLayout.margin_right;
            els.marginBottomInput.value = normalizedLayout.margin_bottom ?? defaultLayout.margin_bottom;
            els.textWidthInput.value = normalizedLayout.text_width ?? defaultLayout.text_width;
            els.textHeightInput.value = normalizedLayout.text_height ?? defaultLayout.text_height;

            if (normalizedLayout.auto_fit !== undefined) state.autoFit = Boolean(normalizedLayout.auto_fit);
            if (normalizedLayout.font) state.selectedFont = normalizedLayout.font;
            if (normalizedLayout.din_5008_preset) state.dinPreset = normalizedLayout.din_5008_preset;
            if (normalizedLayout.show_fold_marks !== undefined) state.showFoldMarks = Boolean(normalizedLayout.show_fold_marks);
            if (normalizedLayout.watermark !== undefined) state.watermarkText = normalizedLayout.watermark;
            syncLayoutPresetState();
        }

        function getLayoutOptions() {
            const opts = {
                font_size: toNumber(els.fontSizeInput.value, defaultLayout.font_size),
                line_height: toNumber(els.lineHeightInput.value, defaultLayout.line_height),
                margin_top: toNumber(els.marginTopInput.value, defaultLayout.margin_top),
                margin_left: toNumber(els.marginLeftInput.value, defaultLayout.margin_left),
                margin_right: toNumber(els.marginRightInput.value, defaultLayout.margin_right),
                margin_bottom: toNumber(els.marginBottomInput.value, defaultLayout.margin_bottom),
                text_width: toNumber(els.textWidthInput.value, defaultLayout.text_width),
                text_height: toNumber(els.textHeightInput.value, defaultLayout.text_height),
                auto_fit: state.autoFit !== undefined ? state.autoFit : true,
                min_font_size: state.minFontSize || 8.0,
                font: state.selectedFont || "helvetica",
                show_fold_marks: Boolean(state.showFoldMarks),
            };
            if (state.dinPreset) {
                opts.din_5008_preset = state.dinPreset;
            }
            if (state.watermarkText) {
                opts.watermark = state.watermarkText;
            }
            return opts;
        }

        function persistActiveTemplateValue() {
            ensureTemplateState();
            state.templates[state.activeTemplateIndex] = els.templateEditor.value || "";
        }

        function updateEditorStats() {
            const text = els.templateEditor?.value || "";
            const trimmed = text.trim();
            const words = trimmed ? trimmed.split(/\s+/).length : 0;
            const chars = text.length;
            if (els.wordCountEl) {
                els.wordCountEl.textContent = `${words} ${words === 1 ? 'word' : 'words'}`;
            }
            if (els.charCountEl) {
                els.charCountEl.textContent = `${chars} ${chars === 1 ? 'character' : 'characters'}`;
            }
        }

        function setSaveStatus(saved) {
            state.isDirty = !saved;
            if (els.saveStatusPill) {
                els.saveStatusPill.className = `as-save-indicator ${saved ? 'is-saved' : 'is-unsaved'}`;
                const textEl = els.saveStatusPill.querySelector(".as-save-text");
                if (textEl) {
                    textEl.textContent = saved ? "Saved" : "Unsaved";
                }
            }
            if (els.autoDraftNote) {
                els.autoDraftNote.textContent = saved ? "All changes saved" : "Unsaved changes";
            }
            updateReadiness();
        }

        function updateReadiness() {
            const count = state.previewRows?.length || 0;
            const editorText = els.templateEditor?.value || "";
            const matches = editorText.match(/\{\{([^}]+)\}\}/g) || [];
            const knownTokens = new Set([
                ...state.columns,
                "Bewerber_Name",
                "Bewerber_Email",
                "Bewerber_Telefon",
                "Bewerber_Strasse",
                "Bewerber_PLZ_Ort",
                "Bewerber_Titel",
                "Bewerber_Erfahrung",
                "Unternehmen",
                "Strasse",
                "PLZ",
                "Ort",
                "Position",
                "custom_hook",
                "salutation",
                "ansprechpartner",
                "geschaeftsfuehrer",
                "heutigenDatum",
            ]);
            const unresolved = matches
                .map(m => m.replace(/^\{\{|\}\}$/g, "").trim())
                .filter(t => t && !knownTokens.has(t));

            if (els.generateBtnLabel) {
                els.generateBtnLabel.textContent = count > 0
                    ? `Generate All PDFs (${count})`
                    : "Generate All PDFs";
            }

            if (els.checkRecords) {
                els.checkRecords.textContent = `${count} ${count === 1 ? 'Contact' : 'Contacts'}`;
            }
            if (els.checkVariants) {
                const vCount = state.templates?.length || 1;
                els.checkVariants.textContent = `${vCount} ${vCount === 1 ? 'Variation' : 'Variations'}`;
            }
            if (els.checkDesign) {
                if (state.activeBgTemplateId) {
                    els.checkDesign.textContent = `Stationery (${state.activeBgTemplateId})`;
                } else if (state.designPdfName) {
                    els.checkDesign.textContent = "Custom PDF";
                } else {
                    els.checkDesign.textContent = "Standard";
                }
            }
            if (els.checkPlaceholders) {
                if (unresolved.length > 0 && state.columns.length > 0) {
                    els.checkPlaceholders.textContent = `${unresolved.length} incomplete`;
                    els.checkPlaceholders.className = "as-item-val is-warn";
                } else {
                    els.checkPlaceholders.textContent = "Valid";
                    els.checkPlaceholders.className = "as-item-val is-ok";
                }
            }
            if (els.readinessPill) {
                const hasData = count > 0;
                const hasText = Boolean(editorText.trim());
                if (hasData && hasText) {
                    els.readinessPill.textContent = "Ready";
                    els.readinessPill.className = "as-readiness-pill ready";
                } else {
                    els.readinessPill.textContent = !hasData ? "Waiting for data" : "Empty text";
                    els.readinessPill.className = "as-readiness-pill waiting";
                }
            }

            if (els.blockerBanner && els.blockerText) {
                let blocker = "";
                if (unresolved.length > 0 && state.columns.length > 0) {
                    blocker = `Unmatched placeholders: ${unresolved.map((t) => `{{${t}}}`).join(", ")}`;
                } else if (state.workMode === "bulk" && (!state.sessionId || count === 0)) {
                    blocker = "Pick a Leads List in the top bar to preview companies and generate PDFs.";
                } else if (state.workMode === "single" && !state.clientId && !editorText.trim()) {
                    blocker = "Select a candidate profile to generate a tailored Anschreiben.";
                }

                if (blocker) {
                    els.blockerText.textContent = blocker;
                    els.blockerBanner.hidden = false;
                } else {
                    els.blockerText.textContent = "";
                    els.blockerBanner.hidden = true;
                }
            }
        }

        function renderTemplateList() {
            ensureTemplateState();
            els.templateList.innerHTML = "";

            state.templates.forEach((template, index) => {
                const button = document.createElement("button");
                button.type = "button";
                button.className = `as-var-tab${index === state.activeTemplateIndex ? " is-active" : ""}${template.trim() ? "" : " is-empty"}`;
                const name = state.variantNames[index] || `Variation ${index + 1}`;
                button.innerHTML = `<span>${escapeHtml(name)}</span>${template.trim() ? "" : ' <span class="as-tab-empty">(empty)</span>'}`;
                button.title = `Select ${name}`;
                button.addEventListener("click", () => switchTemplate(index));
                els.templateList.appendChild(button);
            });

            if (els.activeVariantTitle) {
                els.activeVariantTitle.textContent = state.variantNames[state.activeTemplateIndex] || `Variation ${state.activeTemplateIndex + 1}`;
            }

            els.deleteTemplateBtn.disabled = state.templates.length <= 1;
            updateEditorStats();
            updateReadiness();
        }

        function loadActiveTemplateIntoEditor() {
            ensureTemplateState();
            els.templateEditor.value = state.templates[state.activeTemplateIndex] || "";
            renderTemplateList();
            pushHistory(els.templateEditor.value);
            scheduleLivePreviewUpdate();
        }

        function switchTemplate(index) {
            persistActiveTemplateValue();
            state.activeTemplateIndex = index;
            loadActiveTemplateIntoEditor();
        }

        function addTemplate() {
            persistActiveTemplateValue();
            state.templates.push("");
            state.variantNames.push(`Variation ${state.templates.length}`);
            state.activeTemplateIndex = state.templates.length - 1;
            loadActiveTemplateIntoEditor();
            setSaveStatus(false);
        }

        function duplicateActiveTemplate() {
            persistActiveTemplateValue();
            const currentContent = state.templates[state.activeTemplateIndex] || "";
            const currentName = state.variantNames[state.activeTemplateIndex] || `Variation ${state.activeTemplateIndex + 1}`;
            state.templates.push(currentContent);
            state.variantNames.push(`${currentName} (Copy)`);
            state.activeTemplateIndex = state.templates.length - 1;
            loadActiveTemplateIntoEditor();
            setSaveStatus(false);
            showToast("Variation duplicated");
        }

        function renameActiveTemplate() {
            ensureTemplateState();
            const currentName = state.variantNames[state.activeTemplateIndex] || `Variation ${state.activeTemplateIndex + 1}`;
            const newName = window.prompt("Enter variation name:", currentName);
            if (newName && newName.trim()) {
                state.variantNames[state.activeTemplateIndex] = newName.trim();
                renderTemplateList();
                showToast(`Variation renamed to "${newName.trim()}"`);
            }
        }

        function deleteActiveTemplate() {
            ensureTemplateState();
            if (state.templates.length <= 1) {
                if (window.confirm("Do you want to clear this variation?")) {
                    state.templates[0] = "";
                    loadActiveTemplateIntoEditor();
                    setSaveStatus(false);
                    showToast("Variation cleared");
                }
                return;
            }
            if (window.confirm("Are you sure you want to delete this variation?")) {
                state.templates.splice(state.activeTemplateIndex, 1);
                state.variantNames.splice(state.activeTemplateIndex, 1);
                state.activeTemplateIndex = Math.max(0, state.activeTemplateIndex - 1);
                loadActiveTemplateIntoEditor();
                setSaveStatus(false);
                showToast("Variation deleted");
            }
        }

        function pushHistory(text) {
            if (state.historyIndex >= 0 && state.history[state.historyIndex] === text) {
                return;
            }
            if (state.historyIndex < state.history.length - 1) {
                state.history = state.history.slice(0, state.historyIndex + 1);
            }
            state.history.push(text);
            if (state.history.length > 50) {
                state.history.shift();
            }
            state.historyIndex = state.history.length - 1;
        }

        function editorUndo() {
            if (state.historyIndex > 0) {
                state.historyIndex--;
                els.templateEditor.value = state.history[state.historyIndex] || "";
                persistActiveTemplateValue();
                updateEditorStats();
                setSaveStatus(false);
                scheduleLivePreviewUpdate();
            }
        }

        function editorRedo() {
            if (state.historyIndex < state.history.length - 1) {
                state.historyIndex++;
                els.templateEditor.value = state.history[state.historyIndex] || "";
                persistActiveTemplateValue();
                updateEditorStats();
                setSaveStatus(false);
                scheduleLivePreviewUpdate();
            }
        }

        function setDisplayMode(_mode) {
            state.displayMode = "split";
            if (els.studioRoot) {
                els.studioRoot.dataset.displayMode = "split";
            }
            if (!els.livePreviewIframe || !els.livePreviewIframe.src) {
                updateLivePreview(state.previewRowIndex, true).catch(() => {});
            }
        }

        function initDisplayMode() {
            setDisplayMode("split");
        }

        function setWorkMode(mode) {
            const targetMode = mode === "bulk" ? "bulk" : "single";
            state.workMode = targetMode;
            if (els.studioRoot) {
                els.studioRoot.dataset.workMode = targetMode;
            }
            if (els.modeSingleBtn) {
                const isSingle = targetMode === "single";
                els.modeSingleBtn.classList.toggle("is-active", isSingle);
                els.modeSingleBtn.setAttribute("aria-selected", String(isSingle));
            }
            if (els.modeBulkBtn) {
                const isBulk = targetMode === "bulk";
                els.modeBulkBtn.classList.toggle("is-active", isBulk);
                els.modeBulkBtn.setAttribute("aria-selected", String(isBulk));
            }
            updateReadiness();
        }

        function openDesignDrawer() {
            if (els.designDrawer) els.designDrawer.hidden = false;
            if (els.designDrawerBackdrop) els.designDrawerBackdrop.hidden = false;
        }

        function closeDesignDrawer() {
            if (els.designDrawer) els.designDrawer.hidden = true;
            if (els.designDrawerBackdrop) els.designDrawerBackdrop.hidden = true;
        }

        async function updateLivePreview(rowIndex = state.previewRowIndex, silent = true) {
            if (!state.sessionId || !Array.isArray(state.previewRows) || state.previewRows.length === 0) {
                if (els.livePreviewPlaceholder) els.livePreviewPlaceholder.hidden = false;
                if (els.livePreviewIframe) {
                    els.livePreviewIframe.hidden = true;
                    els.livePreviewIframe.src = "";
                }
                if (els.recordIndicator) els.recordIndicator.textContent = "0 / 0";
                if (els.liveDocName) els.liveDocName.textContent = "No Data";
                return;
            }

            const total = state.previewRows.length;
            const clampedIndex = Math.max(0, Math.min(total - 1, Number(rowIndex) || 0));
            state.previewRowIndex = clampedIndex;

            if (els.recordIndicator) {
                els.recordIndicator.textContent = `${clampedIndex + 1} / ${total}`;
            }

            const currentRow = state.previewRows[clampedIndex] || {};
            const recipientLabel = currentRow["Unternehmen"]
                || currentRow["Firma"]
                || currentRow["Company"]
                || currentRow["Nachname"]
                || `Recipient ${clampedIndex + 1}`;

            if (els.liveDocName) {
                els.liveDocName.textContent = recipientLabel;
            }

            try {
                await saveTemplate({ silent: true });

                const response = await fetch(`${API_BASE}/preview-pdf`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        session_id: state.sessionId,
                        row_index: clampedIndex,
                        row_data: currentRow,
                        layout_options: getLayoutOptions(),
                    }),
                });

                if (!response.ok) {
                    return;
                }

                if (state.livePreviewObjectUrl) {
                    URL.revokeObjectURL(state.livePreviewObjectUrl);
                    state.livePreviewObjectUrl = "";
                }

                const blob = await response.blob();
                state.livePreviewBlob = blob;
                state.livePreviewObjectUrl = URL.createObjectURL(blob);

                if (els.livePreviewIframe) {
                    els.livePreviewIframe.src = state.livePreviewObjectUrl;
                    els.livePreviewIframe.hidden = false;
                }
                if (els.livePreviewPlaceholder) {
                    els.livePreviewPlaceholder.hidden = true;
                }
            } catch (_e) {
                // Ignore silent preview errors
            }
        }

        function scheduleLivePreviewUpdate() {
            if (state.livePreviewDebounceTimer) {
                window.clearTimeout(state.livePreviewDebounceTimer);
            }
            state.livePreviewDebounceTimer = window.setTimeout(() => {
                if (state.displayMode !== "editor") {
                    updateLivePreview(state.previewRowIndex, true).catch(() => {});
                }
            }, 1000);
        }

        function nextPreviewRecord() {
            if (!state.previewRows || !state.previewRows.length) return;
            if (state.previewRowIndex < state.previewRows.length - 1) {
                updateLivePreview(state.previewRowIndex + 1, false);
            }
        }

        function prevPreviewRecord() {
            if (!state.previewRows || !state.previewRows.length) return;
            if (state.previewRowIndex > 0) {
                updateLivePreview(state.previewRowIndex - 1, false);
            }
        }

        function insertPlaceholder(placeholderName) {
            const token = `{{${placeholderName}}}`;
            wrapSelection(token, "");
            persistActiveTemplateValue();
            renderTemplateList();
            setSaveStatus(false);
            scheduleLivePreviewUpdate();
            showToast(`Inserted: ${token}`, 1200);
        }

        function createPlaceholderPill(name, category, label) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = `placeholder-pill placeholder-pill--${category}`;
            btn.title = label ? `${label} - Click to insert: {{${name}}}` : `Click to insert: {{${name}}}`;

            let iconSvg = "";
            if (category === "smart") {
                iconSvg = `<svg class="pill-svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3L12 3Z"/></svg>`;
            } else if (category === "data") {
                iconSvg = `<svg class="pill-svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"></ellipse><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"></path><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"></path></svg>`;
            } else if (category === "system") {
                iconSvg = `<svg class="pill-svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line></svg>`;
            }

            btn.innerHTML = `<span class="pill-icon">${iconSvg}</span><span class="pill-text">{{${escapeHtml(name)}}}</span>`;
            btn.addEventListener("click", (e) => {
                e.preventDefault();
                insertPlaceholder(name);
                btn.classList.add("is-popping");
                window.setTimeout(() => btn.classList.remove("is-popping"), 250);
            });
            return btn;
        }

        function renderPlaceholders(columns = []) {
            if (!els.placeholderTags) return;
            els.placeholderTags.innerHTML = "";

            const smartTokens = [
                { name: "custom_hook", label: "Dynamic Opening Hook" },
                { name: "salutation", label: "Salutation (Dear...)" },
                { name: "ansprechpartner", label: "Contact Person" },
                { name: "geschaeftsfuehrer", label: "Managing Director" },
            ];

            const systemTokens = [
                { name: "heutigenDatum", label: "Today's Date" },
            ];

            const defaultCompanyTokens = ["Unternehmen", "Ort", "Stelle"];
            const defaultContactTokens = ["Vorname", "Nachname", "Email"];

            const rawCols = Array.isArray(columns) ? columns : [];
            const isSmartOrSys = (c) => ["custom_hook", "salutation", "ansprechpartner", "geschaeftsfuehrer", "heutigenDatum"].includes(c);

            const matchedContact = rawCols.filter(c => !isSmartOrSys(c) && /vorname|nachname|name|email|mail|telefon|phone|mobil/i.test(c));
            const contactCols = matchedContact.length ? matchedContact : defaultContactTokens;

            const matchedCompany = rawCols.filter(c => !isSmartOrSys(c) && !contactCols.includes(c) && /firma|unternehmen|company|arbeitgeber|ort|city|plz|straße|adresse|branche|job|beruf|stelle|position/i.test(c));
            const companyCols = matchedCompany.length ? matchedCompany : defaultCompanyTokens;

            const otherCols = rawCols.filter(c => !isSmartOrSys(c) && !contactCols.includes(c) && !companyCols.includes(c));

            function createGroupRow(badgeText, badgeClass, tokens, category) {
                if (!tokens || !tokens.length) return null;
                const row = document.createElement("div");
                row.className = "as-placeholder-group-row";

                const badge = document.createElement("span");
                badge.className = `as-group-badge ${badgeClass}`;
                badge.textContent = badgeText;
                row.appendChild(badge);

                const pillsWrap = document.createElement("div");
                pillsWrap.className = "as-pills-wrap";
                tokens.forEach((t) => {
                    const name = typeof t === "string" ? t : t.name;
                    const label = typeof t === "object" ? t.label : "";
                    pillsWrap.appendChild(createPlaceholderPill(name, category, label));
                });
                row.appendChild(pillsWrap);
                return row;
            }

            // 1. KI
            const kiRow = createGroupRow("AI", "bg-ki", smartTokens, "smart");
            if (kiRow) els.placeholderTags.appendChild(kiRow);

            // 2. Kontakt
            const contactRow = createGroupRow("Contact", "bg-contact", contactCols, "data");
            if (contactRow) els.placeholderTags.appendChild(contactRow);

            // 3. Unternehmen
            const companyRow = createGroupRow("Company", "bg-company", companyCols, "data");
            if (companyRow) els.placeholderTags.appendChild(companyRow);

            // 4. Datei-Spalten
            const dataRow = createGroupRow("File", "bg-data", otherCols, "data");
            if (dataRow) els.placeholderTags.appendChild(dataRow);

            // 5. System
            const sysRow = createGroupRow("System", "bg-sys", systemTokens, "system");
            if (sysRow) els.placeholderTags.appendChild(sysRow);

            const totalCount = smartTokens.length + systemTokens.length + contactCols.length + companyCols.length + otherCols.length;
            if (els.placeholderCounter) {
                els.placeholderCounter.textContent = `${totalCount} available`;
            }

            applyPlaceholderFilter();
        }

        function applyPlaceholderFilter() {
            if (!els.placeholderTags) return;
            const query = (els.placeholderSearch?.value || "").toLowerCase().trim();
            const pills = els.placeholderTags.querySelectorAll(".placeholder-pill");
            pills.forEach((pill) => {
                const text = pill.textContent.toLowerCase();
                const title = (pill.title || "").toLowerCase();
                const matches = !query || text.includes(query) || title.includes(query);
                pill.style.display = matches ? "inline-flex" : "none";
            });

            const rows = els.placeholderTags.querySelectorAll(".as-placeholder-group-row");
            rows.forEach((row) => {
                const visiblePills = row.querySelectorAll('.placeholder-pill:not([style*="display: none"])');
                row.style.display = visiblePills.length > 0 ? "flex" : "none";
            });
        }

        function renderColumns(columns) {
            els.columnList.innerHTML = "";
            (columns || []).forEach((column) => {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "anschreiben-column-tag";
                btn.title = `Click to insert {{${column}}} into template`;
                btn.textContent = `+ {{${column}}}`;
                btn.addEventListener("click", (e) => {
                    e.preventDefault();
                    insertPlaceholder(column);
                });
                els.columnList.appendChild(btn);
            });

            renderPlaceholders(columns);
        }

        function renderPreview(rows) {
            if (!els.previewTable || !els.dataPreview) return;
            
            if (!Array.isArray(rows) || !rows.length) {
                els.previewTable.innerHTML = "";
                els.dataPreview.hidden = true;
                return;
            }

            const headers = Object.keys(rows[0] || {});
            const thead = `<thead><tr>${headers.map((header) => `<th>${escapeHtml(header)}</th>`).join("")}</tr></thead>`;
            const tbody = `<tbody>${rows
                .map((row) => {
                    const cells = headers.map((header) => `<td>${escapeHtml(row?.[header] ?? "")}</td>`).join("");
                    return `<tr>${cells}</tr>`;
                })
                .join("")}</tbody>`;

            els.previewTable.innerHTML = `<table>${thead}${tbody}</table>`;
            els.dataPreview.hidden = false;
        }

        function setDesignFileState(filename) {
            state.designPdfName = filename ? String(filename).trim() : "";
            if (state.designPdfName) {
                els.designFileName.textContent = state.designPdfName;
                els.designFileInfo.hidden = false;
            } else {
                els.designFileName.textContent = "";
                els.designFileInfo.hidden = true;
            }
            updateDesignIndicator();
        }

        function setSourcePrompt(message) {
            if (!els.sourcePrompt) {
                return;
            }
            els.sourcePrompt.textContent = String(message || "");
            els.sourcePrompt.hidden = !String(message || "").trim();
        }

        function getApplicationIdFromUrl() {
            const params = new URLSearchParams(window.location.search);
            return params.get("application_id") || "";
        }

        function normalizeDocumentItem(doc) {
            if (!doc) return null;
            const url = doc.downloadURL || doc.url || doc.href || "";
            if (!url) return null;
            const name = doc.name || doc.filename || doc.fileName || "Untitled Document";
            const type = doc.contentType || doc.type || "";
            return { url, name, type };
        }

        function getPreviewUrlForDocument(url, type, name) {
            const t = String(type || "").toLowerCase();
            const n = String(name || "").toLowerCase();
            if (t.includes("pdf") || n.endsWith(".pdf") || t.includes("image") || n.match(/\.(jpg|jpeg|png|gif)$/i)) {
                return url;
            }
            return `https://docs.google.com/viewer?url=${encodeURIComponent(url)}&embedded=true`;
        }

        let activeDocumentIndex = 0;
        let currentDocuments = [];

        function renderApplicationDocuments(documents) {
            currentDocuments = [];
            if (Array.isArray(documents)) {
                currentDocuments = documents.map(normalizeDocumentItem).filter(Boolean);
            }
            if (!els.pdfContainer || !els.pdfIframe) return;

            if (currentDocuments.length === 0) {
                els.pdfContainer.hidden = true;
                if (els.sourcePrompt) els.sourcePrompt.hidden = false;
                return;
            }

            if (els.sourcePrompt) els.sourcePrompt.hidden = true;
            els.pdfContainer.hidden = false;
            
            // Set first doc URL for the extraction script logic
            els.pdfContainer.dataset.pdfUrl = currentDocuments[0].url;

            if (els.documentList) {
                els.documentList.innerHTML = "";
                currentDocuments.forEach((doc, idx) => {
                    const btn = document.createElement("button");
                    btn.type = "button";
                    btn.className = `anschreiben-document-pill ${idx === activeDocumentIndex ? "is-active" : ""}`;
                    btn.textContent = doc.name;
                    btn.title = doc.name;
                    btn.addEventListener("click", () => selectDocumentForViewer(idx));
                    els.documentList.appendChild(btn);
                });
            }
            
            if (activeDocumentIndex >= currentDocuments.length) {
                activeDocumentIndex = 0;
            }
            
            selectDocumentForViewer(activeDocumentIndex);
        }

        function selectDocumentForViewer(index) {
            if (!currentDocuments[index]) return;
            activeDocumentIndex = index;
            const doc = currentDocuments[index];
            
            if (els.documentViewerTitle) {
                els.documentViewerTitle.textContent = doc.name;
            }
            
            if (els.documentOpenLink) {
                els.documentOpenLink.href = doc.url;
            }
            
            if (els.pdfIframe) {
                els.pdfIframe.src = getPreviewUrlForDocument(doc.url, doc.type, doc.name);
                els.pdfContainer.dataset.pdfUrl = doc.url; // Update for extraction
            }
            
            if (els.documentList) {
                Array.from(els.documentList.children).forEach((btn, i) => {
                    btn.classList.toggle("is-active", i === index);
                });
            }
        }

        function renderCachedApplicationDocuments() {
            const urlAppId = getApplicationIdFromUrl();
            let appData = null;

            if (urlAppId) {
                const stored = window.sessionStorage.getItem(applicationStoragePrefix + urlAppId)
                    || window.sessionStorage.getItem(firebaseApplicationStoragePrefix + urlAppId);
                if (stored) {
                    try {
                        appData = JSON.parse(stored);
                    } catch (e) {}
                }
            }
            
            if (!appData) {
                const lastSelectedId = window.sessionStorage.getItem(lastApplicationKey)
                    || window.sessionStorage.getItem(firebaseLastApplicationKey);
                if (lastSelectedId) {
                    const stored = window.sessionStorage.getItem(applicationStoragePrefix + lastSelectedId)
                        || window.sessionStorage.getItem(firebaseApplicationStoragePrefix + lastSelectedId);
                    if (stored) {
                        try {
                            appData = JSON.parse(stored);
                            const url = new URL(window.location);
                            url.searchParams.set("application_id", lastSelectedId);
                            window.history.replaceState({}, "", url);
                        } catch (e) {}
                    }
                }
            }

            if (appData) {
                const docs = appData.documents || (appData.application_data && appData.application_data.documents) || [];
                if (docs.length > 0) {
                    renderApplicationDocuments(docs);
                }
            }
        }

        function renderApplicationSummary(summary) {
            if (!els.applicationSummary) {
                return;
            }

            const normalized = summary || {};
            const hasSummary = Boolean(
                normalized.full_name
                || normalized.email
                || normalized.whatsapp
                || normalized.bereich
                || normalized.bewerbungen
                || normalized.document_count,
            );

            els.applicationSummary.hidden = !hasSummary;
            if (!hasSummary) {
                return;
            }

            if (els.summaryName) {
                els.summaryName.textContent = String(normalized.full_name || "N/A");
            }
            if (els.summaryEmail) {
                els.summaryEmail.textContent = String(normalized.email || "N/A");
            }
            if (els.summaryWhatsapp) {
                els.summaryWhatsapp.textContent = String(normalized.whatsapp || "N/A");
            }
            if (els.summaryBereich) {
                els.summaryBereich.textContent = String(normalized.bereich || "N/A");
            }
            if (els.summaryBewerbungen) {
                els.summaryBewerbungen.textContent = String(normalized.bewerbungen || "N/A");
            }
            if (els.summaryDocuments) {
                els.summaryDocuments.textContent = String(normalized.document_count ?? 0);
            }
        }

        async function clearPdfSession(sessionId, keepalive) {
            const normalizedSessionId = String(sessionId || "").trim();
            if (!normalizedSessionId) {
                return;
            }
            const options = { method: "DELETE" };
            if (keepalive) {
                options.keepalive = true;
            }
            try {
                await fetch(`${API_BASE}/clear-session/${encodeURIComponent(normalizedSessionId)}`, options);
            } catch (_error) {
                // Best effort cleanup only.
            }
        }

        function adoptSession(newSessionId) {
            const previousSessionId = String(state.sessionId || "").trim();
            const normalizedNewSessionId = String(newSessionId || "").trim();
            if (previousSessionId && normalizedNewSessionId && previousSessionId !== normalizedNewSessionId) {
                clearPdfSession(previousSessionId, false).catch(() => {});
            }
            state.sessionId = normalizedNewSessionId || null;
        }

        function applyLoadedSession(data, displayName) {
            adoptSession(data.session_id);
            state.editCampaignId = data.edit_campaign_id || null;
            state.columns = Array.isArray(data.columns) ? data.columns : [];
            state.previewRows = Array.isArray(data.preview) ? data.preview : [];
            state.transferReadyCount = 0;
            state.templates = Array.isArray(data.templates) && data.templates.length
                ? data.templates.map((template) => String(template || ""))
                : [defaultTemplate];
            state.activeTemplateIndex = Number(data.active_template_index || 0);

            syncFilenameFormatDisplay(data.filename_format || "{{Unternehmen}}");
            setLayoutInputs(data.layout_options || defaultLayout);
            setDesignFileState(data.design_pdf_name || "");

            if (els.fileName) {
                els.fileName.textContent = String(displayName || "");
            }
            if (els.rowCount) {
                els.rowCount.textContent = data.row_count || state.previewRows.length || 0;
            }
            if (els.fileInfo) {
                els.fileInfo.hidden = false;
            }
            if (els.toEmailBtn) {
                els.toEmailBtn.hidden = true;
            }

            if (data.application_summary) {
                renderApplicationSummary(data.application_summary);
                setSourcePrompt("");
            } else if (dataSourceMode === "firebase-application") {
                renderApplicationSummary({});
                setSourcePrompt("");
            }
                
            const isEditCampaign = Boolean(data.edit_campaign_id);
            let docs = [];
            if (data.application_data && Array.isArray(data.application_data.documents)) {
                docs = data.application_data.documents;
            } else if (data.application_summary && Array.isArray(data.application_summary.documents)) {
                docs = data.application_summary.documents;
            }

            if (docs.length > 0) {
                renderApplicationDocuments(docs);
            } else if (!isEditCampaign) {
                renderCachedApplicationDocuments();
            } else {
                currentDocuments = [];
                if (els.pdfContainer) els.pdfContainer.hidden = true;
                if (els.sourcePrompt) {
                    els.sourcePrompt.hidden = false;
                    els.sourcePrompt.textContent = "No separate application documents are stored in the editor for this saved campaign.";
                }
            }

            renderColumns(state.columns);
            renderPreview(state.previewRows);
            loadActiveTemplateIntoEditor();
            clearValidation();
            clearInlineError();
            setSaveStatus(true);
            updateReadiness();
            updateLivePreview(0, true).catch(() => {});
        }

        async function loadStudioClients() {
            try {
                const res = await fetch("/api/clients");
                if (!res.ok) return;
                const data = await res.json();
                const clients = Array.isArray(data.clients) ? data.clients : [];
                
                const populate = (selectEl) => {
                    if (!selectEl) return;
                    const currentVal = selectEl.value;
                    const label = data.paid_supabase_count ? `Select paid client (${data.paid_supabase_count} from Supabase)...` : `Select candidate profile (${clients.length})...`;
                    selectEl.innerHTML = `<option value="">${label}</option>`;
                    clients.forEach((c) => {
                        const opt = document.createElement("option");
                        opt.value = c.id;
                        const name = c.name || c.contact?.full_name || c.id;
                        let field = c.field || c.profile?.field || "";
                        if (field) {
                            field = field.replace(/^ausbildung\s+als\s+/i, "Ausbildung ").trim();
                            field = ` — ${field}`;
                        }
                        const payBadge = c.is_payed ? "✓ " : "";
                        opt.textContent = `${payBadge}${name}${field}`;
                        selectEl.appendChild(opt);
                    });
                    if (currentVal && clients.some(c => c.id === currentVal)) {
                        selectEl.value = currentVal;
                    } else if (state.clientId && clients.some(c => c.id === state.clientId)) {
                        selectEl.value = state.clientId;
                    }
                };

                populate(els.clientSelect);
                populate(els.quickClientSelect);
            } catch (_) {}
        }

        async function onStudioClientSelected(clientId) {
            state.clientId = clientId || null;
            if (els.clientSelect && els.clientSelect.value !== (clientId || "")) {
                els.clientSelect.value = clientId || "";
            }
            if (els.quickClientSelect && els.quickClientSelect.value !== (clientId || "")) {
                els.quickClientSelect.value = clientId || "";
            }

            if (!clientId) {
                if (els.applicationSummary) els.applicationSummary.hidden = true;
                if (els.quickCvCard) els.quickCvCard.hidden = true;
                updateReadiness();
                return;
            }

            if (els.quickCvCard) {
                els.quickCvCard.hidden = false;
                if (els.quickCvBadge) els.quickCvBadge.textContent = "⏳ Loading CV from Supabase...";
            }

            try {
                const res = await fetch(`/api/clients/${encodeURIComponent(clientId)}`);
                if (!res.ok) return;
                const data = await res.json();
                if (data.client_id) {
                    state.clientId = data.client_id;
                }
                const client = data.client || {};
                const applicant = data.applicant || client.applicant || {};
                const contact = applicant.contact || client.contact || {};
                const personal = applicant.personal || client.personal || {};
                const profile = applicant.professional_profile || client.professional_profile || client.profile || data.profile || {};
                const skillsObj = applicant.skills || client.skills || {};
                const pkg = client.package || {};

                const clientName = personal.full_name || client.name || contact.full_name || clientId;
                const fieldName = profile.current_title || profile.headline || "Softwareentwickler";
                const candCity = (contact.address && contact.address.city) || contact.city || "";
                const candCountry = (contact.address && contact.address.country) || contact.country || "";
                const candPlz = (contact.address && contact.address.postal_code) || contact.zip || "";
                let fullLoc = "";
                if (candCity && candCountry && !["deutschland", "germany"].includes(candCountry.toLowerCase())) {
                    fullLoc = `${candCity}, ${candCountry}`;
                } else if (candPlz && candCity) {
                    fullLoc = `${candPlz} ${candCity}`;
                } else {
                    fullLoc = candCity || candCountry || "Deutschland";
                }

                const streetAddr = (contact.address && contact.address.street) ? `${contact.address.street} ${contact.address.house_number || ""}`.trim() : (contact.street || fullLoc);
                const cityZip = candPlz ? `${candPlz} ${candCity}` : fullLoc;
                const candEmail = contact.email || "";
                const candPhone = contact.phone_display || contact.phone || "";
                const yearsExp = profile.years_of_experience || (profile.experience_level === "Berufserfahren" ? 2 : 0);
                const expLabel = yearsExp ? `${yearsExp} ${yearsExp === 1 ? 'Jahr' : 'Jahre'} Berufserfahrung` : (profile.experience_level || "Berufseinstieg");
                const firstExp = (applicant.work_experience && applicant.work_experience[0]) || {};
                const expDetail = (firstExp.job_title || firstExp.position) ? ` (${firstExp.job_title || firstExp.position})` : "";
                const targetRole = profile.target_occupation || profile.target_title || "Ausbildung Fachinformatiker Anwendungsentwicklung";

                // Keep applicant banner synced silently without duplicating the CV card
                if (els.summaryName) els.summaryName.textContent = clientName;
                if (els.summaryBereich) els.summaryBereich.textContent = fieldName;
                if (els.summaryEmail) els.summaryEmail.textContent = candEmail;
                if (els.summaryWhatsapp) els.summaryWhatsapp.textContent = candPhone;
                if (els.summaryDocuments) els.summaryDocuments.textContent = `${(client.documents || applicant.documents ? 1 : 0)} Dokumente`;

                // Update Quick CV card
                if (els.quickCvName) els.quickCvName.textContent = clientName;
                if (els.quickCvField) els.quickCvField.textContent = fieldName;
                if (els.quickCvLocation) els.quickCvLocation.textContent = fullLoc || "Casablanca, Marokko";
                if (els.quickCvEmail) els.quickCvEmail.textContent = candEmail || "—";
                if (els.quickCvExp) els.quickCvExp.textContent = `${expLabel}${expDetail}`;
                if (els.quickCvTarget) els.quickCvTarget.textContent = `Ziel: ${targetRole}`;
                if (els.quickCvBadge) els.quickCvBadge.textContent = "✓ CV Parsed (Supabase)";

                // Render CV skill tags
                if (els.quickCvSkillsRow) {
                    els.quickCvSkillsRow.innerHTML = "";
                    const allSkills = [
                        ...(skillsObj.programming_languages || []),
                        ...(skillsObj.technologies_from_cv || []),
                        ...(skillsObj.backend || []),
                        ...(skillsObj.frontend || []),
                        ...(skillsObj.tools || [])
                    ];
                    const uniqueSkills = Array.from(new Set(allSkills)).slice(0, 8);
                    uniqueSkills.forEach((skill) => {
                        const badge = document.createElement("span");
                        badge.className = "as-skill-tag";
                        badge.textContent = skill;
                        els.quickCvSkillsRow.appendChild(badge);
                    });
                }
                if (els.quickCvCard) els.quickCvCard.hidden = false;

                // Pre-fill target vacancy inputs based on candidate profile
                let targetPos = profile.target_occupation || "Fachinformatiker Anwendungsentwicklung";
                if (!targetPos.toLowerCase().startsWith("ausbildung")) {
                    targetPos = `Ausbildung ${targetPos}`;
                }
                if (els.quickPositionInput) {
                    els.quickPositionInput.value = targetPos;
                }
                if (els.quickCityInput && (!els.quickCityInput.value.trim() || els.quickCityInput.value === "Köln")) {
                    els.quickCityInput.value = "Köln";
                }
                if (els.quickCompanyInput && !els.quickCompanyInput.value.trim()) {
                    els.quickCompanyInput.value = "Bechtle AG";
                }

                // Candidate placeholders to inject into session
                const candidateFields = {
                    "Bewerber_Name": clientName,
                    "Bewerber_Email": candEmail,
                    "Bewerber_Telefon": candPhone,
                    "Bewerber_Strasse": streetAddr,
                    "Bewerber_PLZ_Ort": cityZip,
                    "Bewerber_Titel": targetRole,
                    "Bewerber_Erfahrung": expLabel
                };

                // Add to state.columns if not present
                Object.keys(candidateFields).forEach((key) => {
                    if (!state.columns.includes(key)) {
                        state.columns.push(key);
                    }
                });

                // Update state.previewRows with candidate values
                if (Array.isArray(state.previewRows)) {
                    state.previewRows.forEach((row) => {
                        Object.assign(row, candidateFields);
                    });
                }

                // If active template is empty or default, provide a personalized intro
                if (els.templateEditor) {
                    let curText = els.templateEditor.value || "";
                    if (!curText.includes("{{Bewerber_Name}}") && (curText === defaultTemplate || !curText.trim())) {
                        els.templateEditor.value = `{{Bewerber_Name}}\n{{Bewerber_Strasse}}\n{{Bewerber_PLZ_Ort}}\n{{Bewerber_Telefon}} | {{Bewerber_Email}}\n\n` +
                            `{{Unternehmen}}\n{{Strasse}}\n{{PLZ}} {{Ort}}\n\n` +
                            `{{Ort}}, den {{heutigenDatum}}\n\n` +
                            `Bewerbung als {{Position}}\n\n` +
                            `Sehr geehrte Damen und Herren,\n\n` +
                            `mit großem Interesse bewerbe ich mich bei {{Unternehmen}} auf die ausgeschriebene Position als {{Position}}.\n\n` +
                            `Mit freundlichen Grüßen,\n{{Bewerber_Name}}`;
                        persistActiveTemplateValue();
                        renderTemplateList();
                    }
                }

                renderColumns(state.columns);
                renderPreview(state.previewRows);
                renderPlaceholders(state.columns);
                updateEditorStats();
                updateReadiness();
                scheduleLivePreviewUpdate();

                // Sync candidate selection to active backend PDF session
                if (state.sessionId) {
                    fetch(`${API_BASE}/create-anschreibens/direct-jobs-bootstrap`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            session_id: state.sessionId,
                            client_id: clientId,
                            jobs: state.previewRows
                        })
                    }).catch(() => {});
                } else {
                    const comp = (els.quickCompanyInput && els.quickCompanyInput.value.trim()) || "Bechtle AG";
                    const pos = (els.quickPositionInput && els.quickPositionInput.value.trim()) || "Ausbildung Fachinformatiker Anwendungsentwicklung";
                    const city = (els.quickCityInput && els.quickCityInput.value.trim()) || "Köln";
                    fetch(`${API_BASE}/create-anschreibens/direct-jobs-bootstrap`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            client_id: clientId,
                            jobs: [{
                                company: comp,
                                title: pos,
                                location: city,
                                contact_person: (els.quickContactInput && els.quickContactInput.value.trim()) || "",
                                source: "Quick Studio"
                            }]
                        })
                    }).then(r => r.ok ? r.json() : null).then(bData => {
                        if (bData && bData.session) {
                            applyLoadedSession(bData.session, `${comp} - ${pos}`);
                        }
                    }).catch(() => {});
                }

                showToast(`Candidate ${clientName} selected for cover letter`);
            } catch (err) {
                showToast("Error loading candidate profile");
            }
        }

        function buildAutoloadDisplayName(source) {
            if (source === "manual") {
                return "Collected Jobs (Manual Extraction)";
            }
            if (source === "auto") {
                return "Collected Jobs (Auto Extraction)";
            }
            return "Collected Jobs";
        }

        async function uploadDesignPdf(file) {
            if (!state.sessionId) {
                showToast(noDataMessage);
                return;
            }

            const formData = new FormData();
            formData.append("file", file);
            formData.append("session_id", state.sessionId);

            clearInlineError();
            showProgress("Uploading design PDF...", 30);

            const data = await fetchJson(`${API_BASE}/upload-design-pdf`, {
                method: "POST",
                body: formData,
            });

            setDesignFileState(file.name || data.filename || "");
            showProgress("Design PDF saved", 100);
            window.setTimeout(hideProgress, 500);
            showToast("Design PDF uploaded successfully");
        }

        async function saveTemplate(options) {
            const configOptions = options || {};
            if (!state.sessionId) {
                if (!configOptions.silent) {
                    showToast(noDataMessage);
                }
                return;
            }

            persistActiveTemplateValue();
            clearInlineError();

            const data = await fetchJson(`${API_BASE}/save-template`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    session_id: state.sessionId,
                    templates: state.templates,
                    active_template_index: state.activeTemplateIndex,
                }),
            });

            if (Array.isArray(data.missing_placeholders) && data.missing_placeholders.length) {
                setValidation("warn", `Unknown placeholders: ${data.missing_placeholders.join(", ")}`);
            } else {
                setValidation("ok", "Template saved. All placeholders are valid.");
            }

            if (!configOptions.silent) {
                showToast(`Templates saved (${data.template_count || state.templates.length})`);
            }
            setSaveStatus(true);
        }

        async function previewPdf() {
            if (!state.sessionId) {
                showToast(noDataMessage);
                return;
            }

            await saveTemplate({ silent: true });

            if (Array.isArray(state.previewRows) && state.previewRows.length > 0) {
                try {
                    await fetch(`${API_BASE}/create-anschreibens/sync-session-row`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            session_id: state.sessionId,
                            row_index: 0,
                            row_data: state.previewRows[0]
                        })
                    });
                } catch (_e) {}
            }

            clearInlineError();
            showProgress("Generating preview...", 45);

            const curRow = (state.previewRows && state.previewRows[0]) || {};
            const response = await fetch(`${API_BASE}/preview-pdf`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    session_id: state.sessionId,
                    row_index: 0,
                    row_data: curRow,
                    layout_options: getLayoutOptions(),
                }),
            });

            if (!response.ok) {
                const payload = await response.json().catch(() => ({}));
                throw new Error(payload.error || "Preview failed");
            }

            if (previewObjectUrl) {
                URL.revokeObjectURL(previewObjectUrl);
                previewObjectUrl = "";
            }

            const blob = await response.blob();
            previewObjectUrl = URL.createObjectURL(blob);
            els.pdfPreview.src = previewObjectUrl;
            els.previewModal.hidden = false;

            showProgress("Preview ready", 100);
            window.setTimeout(hideProgress, 500);
        }

        async function generatePdfs() {
            if (!state.sessionId) {
                showToast(noDataMessage);
                return;
            }

            await saveTemplate({ silent: true });

            if (Array.isArray(state.previewRows) && state.previewRows.length > 0) {
                try {
                    await fetch(`${API_BASE}/create-anschreibens/sync-session-row`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            session_id: state.sessionId,
                            row_index: 0,
                            row_data: state.previewRows[0]
                        })
                    });
                } catch (_e) {}
            }

            clearInlineError();
            showProgress("Generating PDFs...", 35);

            const data = await fetchJson(`${API_BASE}/generate-pdfs`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    session_id: state.sessionId,
                    layout_options: getLayoutOptions(),
                }),
            });

            showProgress("PDFs saved", 100);
            window.setTimeout(hideProgress, 500);

            const skipped = Number(data.skipped || 0);
            if (state.editCampaignId) {
                showToast(
                    skipped > 0
                        ? `Campaign updated: ${data.count || 0} PDFs, ${skipped} rows skipped`
                        : "Cover letters updated for open recipients",
                );
            } else if (skipped > 0) {
                showToast(`Done: ${data.count || 0} PDFs, ${skipped} rows skipped`);
            } else {
                showToast(`Done: ${data.count || 0} PDFs in ${data.output_folder || "project folder"}`);
            }

            state.transferReadyCount = Number(data.transfer_ready || 0);
            if (els.toEmailLabel) {
                els.toEmailLabel.textContent = state.transferReadyCount > 0
                    ? `Send Emails (${state.transferReadyCount}) →`
                    : "Send Emails →";
            }
            if (
                transferEnabled
                && !state.editCampaignId
                && state.transferReadyCount > 0
                && els.toEmailBtn
            ) {
                els.toEmailBtn.hidden = false;
            }
        }

        async function transferToEmailSender() {
            if (!state.sessionId) {
                showToast(noDataMessage);
                return;
            }

            clearInlineError();
            showProgress("Preparing transfer to Email Sender...", 40);

            const data = await fetchJson(`${API_BASE}/prepare-email-transfer`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ session_id: state.sessionId }),
            });

            showProgress("Transfer ready", 100);
            window.setTimeout(hideProgress, 300);
            window.location.href = data.redirect_url || "/send-emails";
        }

        function closePreview() {
            els.previewModal.hidden = true;
            els.pdfPreview.src = "";
            if (previewObjectUrl) {
                URL.revokeObjectURL(previewObjectUrl);
                previewObjectUrl = "";
            }
        }

        async function aiTemplatize() {
            const text = (els.templateEditor.value || "").trim();
            if (!text) {
                showToast("No text available to process.");
                return;
            }

            const placeholders = [...state.columns];
            if (!placeholders.includes("heutigenDatum")) {
                placeholders.push("heutigenDatum");
            }
            if (!placeholders.length) {
                showToast("No placeholders available. Please load data first.");
                return;
            }

            if (els.aiTemplatizeBtn) {
                els.aiTemplatizeBtn.disabled = true;
            }
            if (els.aiTemplatizeStatus) {
                els.aiTemplatizeStatus.hidden = false;
                els.aiTemplatizeStatus.textContent = "AI is processing text...";
            }
            clearInlineError();
            showProgress("AI is analyzing text and inserting placeholders...", 50);

            try {
                const data = await fetchJson(`${API_BASE}/ai-templatize`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ text, placeholders }),
                });

                if (data.text) {
                    els.templateEditor.value = data.text;
                    persistActiveTemplateValue();
                    renderTemplateList();
                    showProgress("AI template created", 100);
                    window.setTimeout(hideProgress, 600);
                    showToast("AI template created successfully");
                } else {
                    hideProgress();
                    showToast("AI did not return any text.");
                }
            } catch (error) {
                hideProgress();
                showInlineError(error.message || "AI processing failed.");
                showToast(error.message || "AI processing failed.");
            } finally {
                if (els.aiTemplatizeBtn) {
                    els.aiTemplatizeBtn.disabled = false;
                }
                if (els.aiTemplatizeStatus) {
                    els.aiTemplatizeStatus.hidden = true;
                }
            }
        }

        let currentTailoredBullets = [];

        function openAtsModal() {
            if (!els.atsModal) return;
            if (state.previewRows && state.previewRows.length > 0) {
                const firstRow = state.previewRows[0];
                const possibleCompany = firstRow["Unternehmen"] || firstRow["Firma"] || firstRow["Company"];
                if (possibleCompany && els.atsCompanyName) {
                    els.atsCompanyName.value = possibleCompany;
                }
                const possibleRole = firstRow["Beruf"] || firstRow["Stelle"] || firstRow["Job"] || firstRow["Position"];
                if (possibleRole && els.atsJobTitle) {
                    els.atsJobTitle.value = possibleRole;
                }
            }
            els.atsModal.hidden = false;
        }

        function closeAtsModal() {
            if (els.atsModal) els.atsModal.hidden = true;
        }

        async function runAtsTailoring() {
            if (!els.atsRunBtn) return;
            const jobTitle = (els.atsJobTitle?.value || "").trim();
            const companyName = (els.atsCompanyName?.value || "").trim();
            const jobRequirements = (els.atsRequirements?.value || "").trim();
            const currentBullets = (els.atsCustomBullets?.value || "").trim();

            els.atsRunBtn.disabled = true;
            els.atsRunBtn.innerHTML = "<span>⚡ Optimizing with Luna...</span>";
            if (els.atsCostBadge) els.atsCostBadge.hidden = true;
            if (els.atsResultArea) els.atsResultArea.hidden = true;

            try {
                const data = await fetchJson("/api/pdf/ats-tailor", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        job_title: jobTitle,
                        company_name: companyName,
                        job_requirements: jobRequirements,
                        current_bullets: currentBullets,
                        profile_id: "anass_sibbi"
                    })
                });

                if (!data.success) {
                    throw new Error(data.error || "ATS optimization failed");
                }

                currentTailoredBullets = data.tailored_bullets || [];

                if (els.atsResultBullets) {
                    els.atsResultBullets.innerHTML = currentTailoredBullets
                        .map(b => `<div class="ats-bullet-item">• ${escapeHtml(b)}</div>`)
                        .join("");
                }

                if (els.atsCostBadge) {
                    els.atsCostBadge.hidden = true;
                }

                if (els.atsResultArea) els.atsResultArea.hidden = false;
                showToast("ATS keywords optimized successfully!");
            } catch (err) {
                showToast(err.message || "Optimization failed");
            } finally {
                els.atsRunBtn.disabled = false;
                els.atsRunBtn.innerHTML = '<span>Generate Optimized Bullet Points</span>';
            }
        }

        function insertTailoredBullets() {
            if (!currentTailoredBullets || !currentTailoredBullets.length) return;
            const formattedText = "\n" + currentTailoredBullets.map(b => `• ${b}`).join("\n") + "\n";
            const editor = els.templateEditor;
            if (!editor) return;

            const start = editor.selectionStart ?? editor.value.length;
            const end = editor.selectionEnd ?? editor.value.length;
            const before = editor.value.substring(0, start);
            const after = editor.value.substring(end);
            editor.value = before + formattedText + after;

            persistActiveTemplateValue();
            renderTemplateList();
            closeAtsModal();
            showToast("Bullet points inserted into cover letter");
        }

        function copyTailoredBullets() {
            if (!currentTailoredBullets || !currentTailoredBullets.length) return;
            const formattedText = currentTailoredBullets.map(b => `• ${b}`).join("\n");
            navigator.clipboard.writeText(formattedText).then(() => {
                showToast("Copied to clipboard!");
            }).catch(() => {
                showToast("Copy failed");
            });
        }

        let currentGoldenHook = "";

        function openGoldenHookModal() {
            if (!els.goldenHookModal) return;
            if (state.previewRows && state.previewRows.length > 0) {
                const firstRow = state.previewRows[0];
                const possibleCompany = firstRow["Unternehmen"] || firstRow["Firma"] || firstRow["Company"];
                if (possibleCompany && els.hookCompanyName) {
                    els.hookCompanyName.value = possibleCompany;
                }
                const possibleRole = firstRow["Beruf"] || firstRow["Stelle"] || firstRow["Job"] || firstRow["Position"];
                if (possibleRole && els.hookJobTitle) {
                    els.hookJobTitle.value = possibleRole;
                }
            }
            els.goldenHookModal.hidden = false;
        }

        function closeGoldenHookModal() {
            if (els.goldenHookModal) els.goldenHookModal.hidden = true;
        }

        async function runGoldenHook() {
            if (!els.hookRunBtn) return;
            const company = (els.hookCompanyName?.value || "").trim();
            const jobTitle = (els.hookJobTitle?.value || "").trim();
            const context = (els.hookContext?.value || "").trim();

            els.hookRunBtn.disabled = true;
            els.hookRunBtn.innerHTML = "<span>✨ Generating Hook with Luna...</span>";
            if (els.hookCostBadge) els.hookCostBadge.hidden = true;
            if (els.hookResultArea) els.hookResultArea.hidden = true;

            try {
                const data = await fetchJson("/api/pdf/golden-hook", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        company_name: company,
                        job_title: jobTitle,
                        job_requirements: context,
                        profile_id: "anass_sibbi"
                    })
                });

                if (!data.success) {
                    throw new Error(data.error || "Golden Hook generation failed");
                }

                currentGoldenHook = data.hook || "";
                if (els.hookResultText) {
                    els.hookResultText.textContent = `"${currentGoldenHook}"`;
                }

                if (els.hookCostBadge) {
                    els.hookCostBadge.hidden = true;
                }

                if (els.hookResultArea) els.hookResultArea.hidden = false;
                showToast("Golden Hook generated successfully!");
            } catch (err) {
                showToast(err.message || "Generation failed");
            } finally {
                els.hookRunBtn.disabled = false;
                els.hookRunBtn.innerHTML = '<span>Generate Golden Hook</span>';
            }
        }

        function insertGoldenHook() {
            if (!currentGoldenHook) return;
            const editor = els.templateEditor;
            if (!editor) return;

            const formattedText = currentGoldenHook + "\n\n";
            const start = editor.selectionStart ?? 0;
            const end = editor.selectionEnd ?? 0;
            const before = editor.value.substring(0, start);
            const after = editor.value.substring(end);
            editor.value = before + formattedText + after;

            persistActiveTemplateValue();
            renderTemplateList();
            closeGoldenHookModal();
            showToast("Golden Hook inserted");
        }

        function copyGoldenHook() {
            if (!currentGoldenHook) return;
            navigator.clipboard.writeText(currentGoldenHook).then(() => {
                showToast("Copied to clipboard!");
            }).catch(() => {
                showToast("Copy failed");
            });
        }

        function wrapSelection(prefixValue, suffixValue) {
            const textarea = els.templateEditor;
            const start = textarea.selectionStart ?? 0;
            const end = textarea.selectionEnd ?? 0;
            const selectedText = textarea.value.slice(start, end);
            const replacement = `${prefixValue}${selectedText}${suffixValue}`;

            textarea.setRangeText(replacement, start, end, "end");
            textarea.focus();

            const selectionStart = start + prefixValue.length;
            const selectionEnd = selectionStart + selectedText.length;
            textarea.setSelectionRange(selectionStart, selectionEnd);
        }

        function handleDesignFiles(fileList) {
            const file = fileList?.[0];
            if (!file) {
                return;
            }

            if (!/\.pdf$/i.test(file.name)) {
                showToast("Please select a PDF file (.pdf)");
                return;
            }

            state.activeBgTemplateId = null;
            uploadDesignPdf(file).catch((error) => {
                hideProgress();
                showInlineError(error.message || "Design PDF upload failed");
                showToast(error.message || "Design PDF upload failed");
            });
        }

        async function openBgTemplatesModal() {
            if (!els.bgTemplatesModal) return;
            els.bgTemplatesModal.hidden = false;
            await loadAndRenderBgTemplates();
        }

        function closeBgTemplatesModal() {
            if (els.bgTemplatesModal) {
                els.bgTemplatesModal.hidden = true;
            }
        }

        async function loadAndRenderBgTemplates() {
            if (!els.bgTemplatesList) return;
            if (!state.cachedBgTemplates) {
                els.bgTemplatesList.innerHTML = '<div class="bg-loading-state"><span class="spinner-ring"></span> Loading templates...</div>';
                try {
                    const data = await fetchJson(`${API_BASE}/pdf-background-templates`);
                    state.cachedBgTemplates = Array.isArray(data.templates) ? data.templates : [];
                } catch (e) {
                    els.bgTemplatesList.innerHTML = `<div class="bg-error-state">Templates could not be loaded: ${escapeHtml(e.message)}</div>`;
                    return;
                }
            }
            renderBgTemplatesList(state.cachedBgTemplates);
        }

        function renderBgTemplatesList(templates) {
            if (!els.bgTemplatesList) return;
            if (!templates || !templates.length) {
                els.bgTemplatesList.innerHTML = '<div class="empty-state">No templates available.</div>';
                return;
            }

            els.bgTemplatesList.innerHTML = templates.map((t) => {
                const isActive = state.activeBgTemplateId === t.id
                    || (state.designPdfName && state.designPdfName.toLowerCase().includes(t.name.toLowerCase()));
                return `
                    <div class="bg-template-card ${isActive ? 'is-active' : ''}" data-template-id="${escapeHtml(t.id)}">
                        <div class="bg-card-preview-wrap">
                            <div class="bg-mini-sheet" style="--p-color: ${t.primaryColor || '#4F46E5'}; --s-color: ${t.secondaryColor || '#818CF8'};">
                                <div class="bg-mini-header"></div>
                                <div class="bg-mini-accent"></div>
                                <div class="bg-mini-body">
                                    <span class="bg-mini-line w-80"></span>
                                    <span class="bg-mini-line w-60"></span>
                                    <span class="bg-mini-line w-90"></span>
                                    <span class="bg-mini-line w-70"></span>
                                    <span class="bg-mini-line w-50"></span>
                                </div>
                                <div class="bg-mini-din-mark mark-1"></div>
                                <div class="bg-mini-din-mark mark-2"></div>
                                <div class="bg-mini-din-mark mark-3"></div>
                                <div class="bg-mini-footer"></div>
                            </div>
                            ${isActive ? '<span class="bg-active-tag">✓ Active</span>' : ''}
                        </div>
                        <div class="bg-card-info">
                            <div class="bg-card-top-row">
                                <span class="bg-category-badge">${escapeHtml(t.category || "Design")}</span>
                                <span class="bg-color-dot" style="background-color: ${t.primaryColor};" title="Primary color: ${t.primaryColor}"></span>
                            </div>
                            <h4 class="bg-card-title">${escapeHtml(t.name)}</h4>
                            <p class="bg-card-desc">${escapeHtml(t.description || "")}</p>
                            <div class="bg-card-actions">
                                <a href="${API_BASE}/pdf-background-templates/${encodeURIComponent(t.id)}/pdf" target="_blank" class="bg-btn-preview" title="View full A4 template in new tab">
                                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg>
                                    Preview
                                </a>
                                <button type="button" class="bg-btn-select ${isActive ? 'is-selected' : ''}" data-action="select-template" data-template-id="${escapeHtml(t.id)}">
                                    ${isActive ? '✓ Selected' : 'Select'}
                                </button>
                            </div>
                        </div>
                    </div>
                `;
            }).join("");

            els.bgTemplatesList.querySelectorAll('[data-action="select-template"]').forEach((btn) => {
                btn.addEventListener("click", async (e) => {
                    e.stopPropagation();
                    const templateId = btn.getAttribute("data-template-id");
                    if (templateId) {
                        await applyBgTemplate(templateId);
                    }
                });
            });

            els.bgTemplatesList.querySelectorAll('.bg-template-card').forEach((card) => {
                card.addEventListener("click", async (e) => {
                    if (e.target.closest('.bg-btn-preview')) return;
                    const templateId = card.getAttribute("data-template-id");
                    if (templateId) {
                        await applyBgTemplate(templateId);
                    }
                });
            });
        }

        async function applyBgTemplate(templateId) {
            if (!state.sessionId) {
                showToast(noDataMessage);
                return;
            }

            try {
                showProgress("Applying background template...", 40);
                const res = await fetchJson(`${API_BASE}/set-background-template`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        session_id: state.sessionId,
                        template_id: templateId,
                    }),
                });

                state.activeBgTemplateId = templateId;
                setDesignFileState(res.filename || `Template: ${templateId}`);

                if (res.recommendedMargins) {
                    const m = res.recommendedMargins;
                    if (els.marginTopInput && m.margin_top !== undefined) els.marginTopInput.value = m.margin_top;
                    if (els.marginLeftInput && m.margin_left !== undefined) els.marginLeftInput.value = m.margin_left;
                    if (els.marginRightInput && m.margin_right !== undefined) els.marginRightInput.value = m.margin_right;
                    if (els.marginBottomInput && m.margin_bottom !== undefined) els.marginBottomInput.value = m.margin_bottom;
                    if (els.textWidthInput && m.text_width !== undefined) els.textWidthInput.value = m.text_width;
                    if (els.textHeightInput && m.text_height !== undefined) els.textHeightInput.value = m.text_height;
                }

                closeBgTemplatesModal();
                showProgress("Template activated!", 100);
                window.setTimeout(hideProgress, 400);
                showToast(`Stationery "${res.template?.name || templateId}" activated successfully!`);
                updateReadiness();
                scheduleLivePreviewUpdate();
            } catch (err) {
                hideProgress();
                showToast(err.message || "Failed to apply template");
            }
        }

        async function clearBgTemplate() {
            if (!state.sessionId) {
                setDesignFileState("");
                state.activeBgTemplateId = null;
                closeBgTemplatesModal();
                updateReadiness();
                scheduleLivePreviewUpdate();
                return;
            }

            try {
                await fetchJson(`${API_BASE}/set-background-template`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        session_id: state.sessionId,
                        template_id: "none",
                    }),
                });

                state.activeBgTemplateId = null;
                setDesignFileState("");
                closeBgTemplatesModal();
                showToast("Background removed. Using standard layout.");
                updateReadiness();
                scheduleLivePreviewUpdate();
            } catch (err) {
                showToast(err.message || "Failed to remove background");
            }
        }

        function bindDropZone(dropZone, fileInput, handler) {
            dropZone.addEventListener("click", () => fileInput.click());
            fileInput.addEventListener("change", (event) => handler(event.target.files));

            ["dragenter", "dragover"].forEach((eventName) => {
                dropZone.addEventListener(eventName, (event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    dropZone.classList.add("is-dragover");
                });
            });

            ["dragleave", "drop"].forEach((eventName) => {
                dropZone.addEventListener(eventName, (event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    dropZone.classList.remove("is-dragover");
                });
            });

            dropZone.addEventListener("drop", (event) => handler(event.dataTransfer?.files));
        }

        function updateSectionQuery(params) {
            const url = new URL(window.location.href);
            url.search = params.toString();
            window.history.replaceState({}, "", `${url.pathname}${url.search}`);
        }

        function renderExportOptions(files) {
            const items = Array.isArray(files) ? files : [];
            const currentValue = String(els.exportSelect.value || "").trim();
            const params = new URLSearchParams(window.location.search);
            const queryValue = String(params.get("filename") || "").trim();
            const targetValue = currentValue || queryValue;

            els.exportSelect.innerHTML = "";

            const placeholder = document.createElement("option");
            placeholder.value = "";
            placeholder.textContent = items.length
                ? "Select Leads List (Excel / CSV)..."
                : "No Leads Lists found";
            els.exportSelect.appendChild(placeholder);

            items.forEach((item) => {
                const option = document.createElement("option");
                const filename = String(item?.filename || "").trim();
                const rowCountDisplay = String(item?.row_count_display ?? "N/A");
                const domainName = String(item?.domain_name || filename).trim() || filename;

                option.value = filename;
                option.textContent = `${domainName} (${rowCountDisplay} leads)`;
                els.exportSelect.appendChild(option);
            });

            if (targetValue && items.some((item) => String(item?.filename || "").trim() === targetValue)) {
                els.exportSelect.value = targetValue;
            }

            els.exportSelect.disabled = !items.length;
            if (els.loadExportBtn) {
                els.loadExportBtn.disabled = !String(els.exportSelect.value || "").trim();
            }
        }

        async function ensureExportOptionsLoaded(force) {
            if (!els.exportSelect) {
                return [];
            }
            if (exportOptionsLoaded && !force) {
                return [];
            }
            if (exportOptionsRequest) {
                return exportOptionsRequest;
            }

            exportOptionsRequest = fetchJson(`${API_BASE}/create-anschreibens/exports`)
                .then((payload) => {
                    const files = Array.isArray(payload.files) ? payload.files : [];
                    renderExportOptions(files);
                    exportOptionsLoaded = true;
                    return files;
                })
                .catch((error) => {
                    renderExportOptions([]);
                    throw error;
                })
                .finally(() => {
                    exportOptionsRequest = null;
                });

            return exportOptionsRequest;
        }

        async function loadExportFilename(filename, updateQuery) {
            const normalizedFilename = String(filename || "").trim();
            if (!normalizedFilename) {
                showToast("Please select a domain first");
                return;
            }

            clearInlineError();
            showProgress("Loading export data...", 25);

            const urlParams = new URLSearchParams(window.location.search);
            const applicationId = urlParams.get("application_id") || "";
            const cachedApplication = getCachedApplication(applicationId);

            let payload;
            if (applicationId && cachedApplication) {
                payload = await fetchJson(`${API_BASE}/create-anschreibens/application-bootstrap`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        filename: normalizedFilename,
                        application_id: applicationId,
                        application: cachedApplication,
                        source_label: cachedApplication.source_label || "Supabase",
                    }),
                });
            } else {
                let url = `${API_BASE}/create-anschreibens/bootstrap?filename=${encodeURIComponent(normalizedFilename)}`;
                if (applicationId) {
                    url += `&application_id=${encodeURIComponent(applicationId)}`;
                }
                payload = await fetchJson(url);
            }
            if (!payload.session) {
                hideProgress();
                return;
            }

            applyLoadedSession(
                payload.session,
                payload.session.display_name || payload.session.filename || normalizedFilename,
            );
            if (els.exportSelect) {
                els.exportSelect.value = normalizedFilename;
            }
            if (els.loadExportBtn) {
                els.loadExportBtn.disabled = false;
            }
            setWorkMode("bulk");
            if (updateQuery) {
                const params = new URLSearchParams();
                params.set("filename", normalizedFilename);
                if (applicationId) {
                    params.set("application_id", applicationId);
                }
                updateSectionQuery(params);
            }
            showProgress("Export data loaded", 100);
            window.setTimeout(hideProgress, 600);
            showToast("Export data loaded");
        }

        function getCreateBootstrapQueryInfo() {
            const params = new URLSearchParams(window.location.search);
            const editCampaignId = String(params.get("edit_campaign") || "").trim();
            const autoloadSource = String(params.get("autoload") || "").trim();
            const filename = String(params.get("filename") || "").trim();
            const applicationId = String(params.get("application_id") || "").trim();
            const query = new URLSearchParams();

            if (editCampaignId) {
                query.set("edit_campaign", editCampaignId);
            } else if (autoloadSource) {
                query.set("autoload", autoloadSource);
            } else if (filename) {
                query.set("filename", filename);
            }

            if (applicationId) {
                query.set("application_id", applicationId);
            }

            return {
                key: query.toString(),
                query: query.toString(),
                editCampaignId,
                autoloadSource,
                filename,
                applicationId,
                application: getCachedApplication(applicationId),
            };
        }

        async function bootstrapCreateFromUrl() {
            const bootstrap = getCreateBootstrapQueryInfo();
            if (!bootstrap.key || bootstrap.key === lastBootstrapKey) {
                return;
            }

            lastBootstrapKey = bootstrap.key;
            clearInlineError();
            showProgress("Loading cover letter data...", 25);

            try {
                let payload;
                if (bootstrap.applicationId && !bootstrap.editCampaignId && !bootstrap.autoloadSource) {
                    if (!bootstrap.application) {
                        try {
                            const cRes = await fetch(`/api/supabase/candidate-by-application/${encodeURIComponent(bootstrap.applicationId)}`);
                            if (cRes.ok) {
                                const cData = await cRes.json();
                                if (cData && cData.found && cData.client) {
                                    const c = cData.client;
                                    bootstrap.application = {
                                        id: bootstrap.applicationId,
                                        full_name: c.name || c.contact?.full_name || "",
                                        email: c.contact?.email || "",
                                        whatsapp: c.contact?.phone || "",
                                        field: c.profile?.field || "",
                                        bereich: c.profile?.field || "",
                                        pack: c.package?.name || "",
                                        source_label: `JobScout (${c.id})`,
                                        documents: (c.documents || []).map(d => ({
                                            path: d.filename || d.name,
                                            name: d.name || d.filename,
                                            is_cv: Boolean(d.is_cv)
                                        }))
                                    };
                                }
                            }
                        } catch (_) {}
                    }

                    if (bootstrap.application) {
                        payload = await fetchJson(`${API_BASE}/create-anschreibens/application-bootstrap`, {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({
                                filename: bootstrap.filename || "",
                                application_id: bootstrap.applicationId,
                                application: bootstrap.application,
                                source_label: bootstrap.application.source_label || "Supabase",
                            }),
                        });
                    } else {
                        payload = await fetchJson(`${API_BASE}/create-anschreibens/bootstrap?${bootstrap.query}`);
                    }
                } else {
                    payload = await fetchJson(`${API_BASE}/create-anschreibens/bootstrap?${bootstrap.query}`);
                }
                if (!payload.session) {
                    hideProgress();
                    return;
                }

                let displayName = payload.session.display_name || "";
                if (payload.mode === "edit_campaign") {
                    displayName = displayName || `Campaign ${payload.session.edit_campaign_id || ""}`.trim();
                } else if (payload.mode === "autoload") {
                    displayName = buildAutoloadDisplayName(payload.session.source);
                } else if (payload.mode === "export_file") {
                    displayName = displayName || payload.session.filename || "Export file";
                } else if (payload.mode === "firebase_only") {
                    displayName = "Application (Please select domain)";
                } else if (payload.mode === "application") {
                    displayName = displayName || "Application";
                }

                applyLoadedSession(payload.session, displayName);
                if (els.exportSelect && payload.session.filename) {
                    els.exportSelect.value = String(payload.session.filename || "");
                    if (els.loadExportBtn) {
                        els.loadExportBtn.disabled = !String(els.exportSelect.value || "").trim();
                    }
                }
                if (payload.mode === "edit_campaign" || payload.mode === "autoload" || payload.mode === "export_file" || payload.session.filename) {
                    setWorkMode("bulk");
                }

                if (payload.session.application_summary) {
                    const summary = payload.session.application_summary;
                    firebaseBereich = String(summary.bereich || "").trim();
                    if (firebaseBereich && (payload.mode === "firebase_only" || payload.mode === "application")) {
                        autoSelectBereichDomain();
                    }
                }

                if (payload.mode === "firebase_only" || (payload.mode === "application" && !payload.session.filename)) {
                    showProgress("Application loaded", 100);
                    window.setTimeout(hideProgress, 600);
                    showToast("Application loaded. Please select an export domain.");
                } else {
                    showProgress(
                        payload.mode === "edit_campaign" ? "Cover letter loaded" : "Data loaded",
                        100,
                    );
                    window.setTimeout(hideProgress, 600);
                    showToast(
                        payload.mode === "edit_campaign"
                            ? "Saved cover letter loaded"
                            : "Cover letter data loaded",
                    );
                }
            } catch (error) {
                hideProgress();
                showInlineError(error.message || "Could not load cover letter data.");
                showToast(error.message || "Could not load cover letter data.");
            }
        }

        function getCachedApplication(applicationId) {
            const normalizedApplicationId = String(applicationId || "").trim();
            if (!normalizedApplicationId) {
                return null;
            }

            try {
                const rawValue = window.sessionStorage.getItem(`${applicationStoragePrefix}${normalizedApplicationId}`)
                    || window.sessionStorage.getItem(`${firebaseApplicationStoragePrefix}${normalizedApplicationId}`);
                return rawValue ? JSON.parse(rawValue) : null;
            } catch (_error) {
                return null;
            }
        }

        function getFirebaseBootstrapInfo() {
            const params = new URLSearchParams(window.location.search);
            const queryApplicationId = String(params.get("application_id") || "").trim();
            let fallbackApplicationId = "";

            try {
                fallbackApplicationId = String(
                    window.sessionStorage.getItem(lastApplicationKey)
                    || window.sessionStorage.getItem(firebaseLastApplicationKey)
                    || "",
                ).trim();
            } catch (_error) {
                fallbackApplicationId = "";
            }

            const applicationId = queryApplicationId || fallbackApplicationId;
            return {
                key: applicationId,
                applicationId,
                application: getCachedApplication(applicationId),
            };
        }

        async function bootstrapFirebaseFromUrl() {
            const bootstrap = getFirebaseBootstrapInfo();
            if (!bootstrap.applicationId) {
                setSourcePrompt("No application selected yet. Open the Applications list and click Next Step on an entry.");
                renderApplicationSummary(null);
                return;
            }
            if (bootstrap.key === lastBootstrapKey) {
                return;
            }

            lastBootstrapKey = bootstrap.key;
            clearInlineError();
            showProgress("Loading application...", 25);

            try {
                if (!bootstrap.application) {
                    try {
                        const cRes = await fetch(`/api/supabase/candidate-by-application/${encodeURIComponent(bootstrap.applicationId)}`);
                        if (cRes.ok) {
                            const cData = await cRes.json();
                            if (cData && cData.found && cData.client) {
                                const c = cData.client;
                                bootstrap.application = {
                                    id: bootstrap.applicationId,
                                    full_name: c.name || c.contact?.full_name || "",
                                    email: c.contact?.email || "",
                                    whatsapp: c.contact?.phone || "",
                                    field: c.profile?.field || "",
                                    bereich: c.profile?.field || "",
                                    pack: c.package?.name || "",
                                    source_label: `JobScout (${c.id})`,
                                    documents: (c.documents || []).map(d => ({
                                        path: d.filename || d.name,
                                        name: d.name || d.filename,
                                        is_cv: Boolean(d.is_cv)
                                    }))
                                };
                            }
                        }
                    } catch (_) {}
                }

                const payload = await fetchJson(`${API_BASE}/create-anschreibens/application-bootstrap`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        application_id: bootstrap.applicationId,
                        application: bootstrap.application || undefined,
                        source_label: "Supabase",
                    }),
                });
                if (!payload.session) {
                    hideProgress();
                    return;
                }

                applyLoadedSession(
                    payload.session,
                    payload.session.display_name || `Application ${bootstrap.applicationId}`,
                );
                renderApplicationSummary(payload.session.application_summary || {});
                setSourcePrompt("");

                const params = new URLSearchParams();
                params.set("application_id", bootstrap.applicationId);
                updateSectionQuery(params);

                showProgress("Application loaded", 100);
                window.setTimeout(hideProgress, 600);
                showToast("Application loaded");

                const summary = payload.session.application_summary || {};
                firebaseBereich = String(summary.bereich || "").trim();
            } catch (error) {
                hideProgress();
                showInlineError(error.message || "Could not load application.");
                showToast(error.message || "Could not load application.");
            }
        }

        function autoSelectBereichDomain() {
            if (!firebaseBereich || !els.exportSelect) return;

            const bereichLower = firebaseBereich.toLowerCase();
            const options = Array.from(els.exportSelect.options);
            let bestMatch = null;

            for (const option of options) {
                if (!option.value) continue;
                const label = option.textContent.toLowerCase();
                const value = option.value.toLowerCase();
                if (value.includes(bereichLower) || label.includes(bereichLower) || bereichLower.includes(value.replace(/\.xlsx?$|\.csv$/i, "").replace(/[_-]/g, " ").trim())) {
                    bestMatch = option.value;
                    break;
                }
            }

            if (!bestMatch) {
                const bereichWords = bereichLower.split(/\s+/).filter(w => w.length > 2);
                for (const option of options) {
                    if (!option.value) continue;
                    const label = option.textContent.toLowerCase();
                    const matchCount = bereichWords.filter(w => label.includes(w)).length;
                    if (matchCount >= Math.max(1, Math.floor(bereichWords.length * 0.5))) {
                        bestMatch = option.value;
                        break;
                    }
                }
            }

            if (bestMatch) {
                els.exportSelect.value = bestMatch;
                if (els.loadExportBtn) {
                    els.loadExportBtn.disabled = false;
                }
                loadExportFilename(bestMatch, false).catch(() => {});
            }
        }

        async function loadAiStatus() {
            if (!els.aiEnginePill) return;
            try {
                const res = await fetch("/api/ai-status");
                if (res.ok) {
                    const data = await res.json();
                    const isConnected = Boolean(
                        data.is_configured
                        || data.status === "connected"
                        || (data.status === "configured" && data.ai_connected)
                    );
                    if (isConnected) {
                        const prov = String(data.primary_provider || data.active_provider || "AI").toUpperCase();
                        const model = String(data.active_model || "");
                        els.aiEnginePill.textContent = model ? `${prov} (${model}) • Ready` : `${prov} • Ready`;
                        els.aiEnginePill.className = "as-ai-status-pill is-connected";
                    } else {
                        els.aiEnginePill.textContent = "Fallback Template Mode";
                        els.aiEnginePill.className = "as-ai-status-pill is-offline";
                    }
                }
            } catch (_e) {
                if (els.aiEnginePill) {
                    els.aiEnginePill.textContent = "AI Engine Offline";
                    els.aiEnginePill.className = "as-ai-status-pill is-offline";
                }
            }
        }

        function bindEvents() {
            bindDropZone(els.designDropZone, els.designFileInput, handleDesignFiles);

            if (els.exportSelect) {
                els.exportSelect.addEventListener("change", () => {
                    const selected = String(els.exportSelect.value || "").trim();
                    if (els.loadExportBtn) {
                        els.loadExportBtn.disabled = !selected;
                    }
                    if (!selected) return;
                    loadExportFilename(selected, true).catch((error) => {
                        hideProgress();
                        showInlineError(error.message || "Could not load export data.");
                        showToast(error.message || "Could not load export data.");
                    });
                });
            }

            if (els.loadExportBtn && els.exportSelect) {
                els.loadExportBtn.addEventListener("click", () => {
                    loadExportFilename(els.exportSelect.value, true).catch((error) => {
                        hideProgress();
                        showInlineError(error.message || "Could not load export data.");
                        showToast(error.message || "Could not load export data.");
                    });
                });
            }

            if (els.modeSingleBtn) {
                els.modeSingleBtn.addEventListener("click", () => setWorkMode("single"));
            }
            if (els.modeBulkBtn) {
                els.modeBulkBtn.addEventListener("click", () => setWorkMode("bulk"));
            }

            if (els.openDesignDrawerBtn) {
                els.openDesignDrawerBtn.addEventListener("click", openDesignDrawer);
            }
            if (els.closeDesignDrawerBtn) {
                els.closeDesignDrawerBtn.addEventListener("click", closeDesignDrawer);
            }
            if (els.designDrawerBackdrop) {
                els.designDrawerBackdrop.addEventListener("click", closeDesignDrawer);
            }

            if (els.layoutPresetBtns) {
                els.layoutPresetBtns.forEach((btn) => {
                    btn.addEventListener("click", () => {
                        applyLayoutPreset(btn.dataset.layoutPreset);
                    });
                });
            }

            if (els.inlineStationeryBtn) {
                els.inlineStationeryBtn.addEventListener("click", openBgTemplatesModal);
            }

            function setUploadedSourceFile(file, detectedType) {
                state.uploadedSourceFile = file || null;
                if (file && els.sourceFilePill && els.sourceFileName && els.sourceTypeBadge) {
                    els.sourceFileName.textContent = file.name;
                    els.sourceTypeBadge.textContent = detectedType === "anschreiben"
                        ? "Anschreiben Detected"
                        : detectedType === "cv"
                            ? "CV Detected"
                            : "Document Ready";
                    els.sourceFilePill.hidden = false;
                } else if (els.sourceFilePill) {
                    els.sourceFilePill.hidden = true;
                }
            }

            async function buildFromSource(options = {}) {
                const file = options.file !== undefined ? options.file : state.uploadedSourceFile;
                const professionKey = options.professionKey !== undefined ? options.professionKey : state.activeProfessionKey;
                const existingText = options.existingText !== undefined
                    ? options.existingText
                    : (els.templateEditor ? els.templateEditor.value.trim() : "");
                const generateAb = options.generateAb !== undefined
                    ? Boolean(options.generateAb)
                    : Boolean(els.abVariantsToggle ? els.abVariantsToggle.checked : true);

                if (els.buildTemplateBtn) els.buildTemplateBtn.disabled = true;
                if (els.generateAbBtn) els.generateAbBtn.disabled = true;
                if (els.buildTemplateText) els.buildTemplateText.textContent = generateAb ? "Building 3 A/B variations..." : "Building template...";
                if (els.quickGenStatus) {
                    els.quickGenStatus.hidden = false;
                    els.quickGenStatus.textContent = file
                        ? `Analyzing "${file.name}" and wiring bulk placeholders...`
                        : "Synthesizing bulk cover letter template...";
                }

                try {
                    let res;
                    if (file) {
                        const fd = new FormData();
                        fd.append("file", file);
                        if (state.sessionId) fd.append("session_id", state.sessionId);
                        if (professionKey) fd.append("profession_key", professionKey);
                        fd.append("generate_ab", generateAb ? "true" : "false");
                        res = await fetch(`${API_BASE}/create-anschreibens/build-from-source`, {
                            method: "POST",
                            body: fd,
                        });
                    } else {
                        res = await fetch(`${API_BASE}/create-anschreibens/build-from-source`, {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({
                                session_id: state.sessionId || "",
                                profession_key: professionKey || "",
                                existing_text: !professionKey ? existingText : "",
                                generate_ab: generateAb,
                            }),
                        });
                    }

                    const data = await res.json().catch(() => ({}));
                    if (!res.ok || !data.success || !Array.isArray(data.templates) || !data.templates.length) {
                        throw new Error(data.error || "Could not build bulk template.");
                    }

                    if (file) {
                        setUploadedSourceFile(file, data.detected_type);
                    }

                    // Apply extracted applicant info to previewRows if present
                    const appInfo = data.extracted_applicant || {};
                    if (Array.isArray(state.previewRows) && state.previewRows.length > 0 && (appInfo.name || appInfo.email || appInfo.phone)) {
                        state.previewRows.forEach((row) => {
                            if (appInfo.name && !row.Bewerber_Name) row.Bewerber_Name = appInfo.name;
                            if (appInfo.email && !row.Bewerber_Email) row.Bewerber_Email = appInfo.email;
                            if (appInfo.phone && !row.Bewerber_Telefon) row.Bewerber_Telefon = appInfo.phone;
                        });
                        ["Bewerber_Name", "Bewerber_Email", "Bewerber_Telefon"].forEach((col) => {
                            if (!state.columns.includes(col)) state.columns.push(col);
                        });
                        renderPlaceholders(state.columns);
                    }

                    state.templates = data.templates.map((t) => String(t || ""));
                    state.variantNames = Array.isArray(data.variant_names) && data.variant_names.length
                        ? data.variant_names
                        : state.templates.map((_, i) => `Variation ${i + 1}`);
                    state.activeTemplateIndex = 0;

                    loadActiveTemplateIntoEditor();
                    setSaveStatus(false);
                    updateReadiness();

                    if (state.sessionId) {
                        await saveTemplate({ silent: true });
                        await updateLivePreview(state.previewRowIndex || 0, false);
                    }

                    const modeTag = data.detected_type === "cv"
                        ? "from CV"
                        : data.detected_type === "anschreiben"
                            ? "from Anschreiben"
                            : "from Profession Template";
                    showToast(`Ready: ${state.templates.length} variation(s) built ${modeTag}!`);
                } catch (err) {
                    showToast(err.message || "Failed to build template");
                    showInlineError(err.message || "Failed to build template");
                } finally {
                    if (els.buildTemplateBtn) els.buildTemplateBtn.disabled = false;
                    if (els.generateAbBtn) els.generateAbBtn.disabled = false;
                    if (els.buildTemplateText) els.buildTemplateText.textContent = "Build Bulk Template (AI)";
                    if (els.quickGenStatus) els.quickGenStatus.hidden = true;
                }
            }

            if (els.sourceFileDropzone && els.sourceFileInput) {
                bindDropZone(els.sourceFileDropzone, els.sourceFileInput, (fileList) => {
                    const file = fileList && fileList[0];
                    if (!file) return;
                    if (!/\.(pdf|docx|txt)$/i.test(file.name)) {
                        showToast("Please drop a .pdf, .docx, or .txt file");
                        return;
                    }
                    state.activeProfessionKey = "";
                    if (els.professionPills) {
                        els.professionPills.forEach((p) => p.classList.remove("is-active"));
                    }
                    setUploadedSourceFile(file, "auto");
                    buildFromSource({ file, professionKey: "" }).catch(() => {});
                });
            }

            if (els.sourceFileClear) {
                els.sourceFileClear.addEventListener("click", () => {
                    setUploadedSourceFile(null);
                    if (els.sourceFileInput) els.sourceFileInput.value = "";
                });
            }

            if (els.professionPills) {
                els.professionPills.forEach((pill) => {
                    pill.addEventListener("click", () => {
                        const key = pill.dataset.professionTemplate || "";
                        state.activeProfessionKey = key;
                        setUploadedSourceFile(null);
                        if (els.sourceFileInput) els.sourceFileInput.value = "";
                        els.professionPills.forEach((p) => p.classList.toggle("is-active", p === pill));
                        buildFromSource({ file: null, professionKey: key }).catch(() => {});
                    });
                });
            }

            if (els.buildTemplateBtn) {
                els.buildTemplateBtn.addEventListener("click", () => {
                    buildFromSource().catch(() => {});
                });
            }

            if (els.generateAbBtn) {
                els.generateAbBtn.addEventListener("click", () => {
                    const currentText = els.templateEditor ? els.templateEditor.value.trim() : "";
                    buildFromSource({
                        file: state.uploadedSourceFile,
                        professionKey: currentText ? "" : state.activeProfessionKey,
                        existingText: currentText,
                        generateAb: true,
                    }).catch(() => {});
                });
            }

            if (els.clientSelect) {
                els.clientSelect.addEventListener("change", (e) => {
                    if (els.quickClientSelect) els.quickClientSelect.value = e.target.value;
                    onStudioClientSelected(e.target.value).catch(() => {});
                });
            }

            function setStudioExperience(mode) {
                if (mode === "advanced") {
                    if (els.expQuickTab) els.expQuickTab.classList.remove("is-active");
                    if (els.expAdvancedTab) els.expAdvancedTab.classList.add("is-active");
                    if (els.quickGenPanel) els.quickGenPanel.hidden = true;
                    if (els.advToolbar) els.advToolbar.hidden = false;
                    if (els.advEditorWrapper) els.advEditorWrapper.hidden = false;
                } else {
                    if (els.expQuickTab) els.expQuickTab.classList.add("is-active");
                    if (els.expAdvancedTab) els.expAdvancedTab.classList.remove("is-active");
                    if (els.quickGenPanel) els.quickGenPanel.hidden = false;
                    if (els.advToolbar) els.advToolbar.hidden = true;
                    if (els.advEditorWrapper) els.advEditorWrapper.hidden = true;
                }
            }

            if (els.expQuickTab) {
                els.expQuickTab.addEventListener("click", () => setStudioExperience("quick"));
            }
            if (els.expAdvancedTab) {
                els.expAdvancedTab.addEventListener("click", () => setStudioExperience("advanced"));
            }
            if (els.toggleAdvEditor) {
                els.toggleAdvEditor.addEventListener("click", () => setStudioExperience("advanced"));
            }

            if (els.quickClientSelect) {
                els.quickClientSelect.addEventListener("change", (e) => {
                    const val = e.target.value;
                    if (els.clientSelect) els.clientSelect.value = val;
                    onStudioClientSelected(val).catch(() => {});
                });
            }

            if (els.quickGenerateBtn) {
                els.quickGenerateBtn.addEventListener("click", async () => {
                    const activeClientSelect = els.clientSelect || els.quickClientSelect;
                    let clientId = (activeClientSelect ? activeClientSelect.value : "") || state.clientId;
                    if (!clientId && activeClientSelect && activeClientSelect.options.length > 1) {
                        clientId = activeClientSelect.options[1].value;
                        activeClientSelect.value = clientId;
                        await onStudioClientSelected(clientId);
                    }
                    if (!clientId) {
                        showToast("Please select a candidate profile first.");
                        return;
                    }

                    const company = (els.quickCompanyInput && els.quickCompanyInput.value.trim()) || "Bechtle AG";
                    const position = (els.quickPositionInput && els.quickPositionInput.value.trim()) || "Ausbildung Fachinformatiker Anwendungsentwicklung";
                    const city = (els.quickCityInput && els.quickCityInput.value.trim()) || "Köln";
                    const contactPerson = (els.quickContactInput && els.quickContactInput.value.trim()) || "";

                    els.quickGenerateBtn.disabled = true;
                    if (els.quickGenerateText) els.quickGenerateText.textContent = "AI generating Anschreiben...";
                    if (els.quickGenStatus) {
                        els.quickGenStatus.hidden = false;
                        els.quickGenStatus.textContent = "Analyzing candidate profile and synthesizing tailored DIN 5008 cover letter...";
                    }

                    try {
                        const res = await fetch("/api/ai-generate-anschreiben", {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({
                                client_id: clientId,
                                company: company,
                                position: position,
                                city: city,
                                contact_person: contactPerson,
                            }),
                        });
                        if (!res.ok) {
                            const errData = await res.json().catch(() => ({}));
                            throw new Error(errData.error || "Generation request failed.");
                        }
                        const data = await res.json();
                        if (!data.success || !data.text) {
                            throw new Error(data.error || "Could not generate cover letter text.");
                        }

                        if (els.templateEditor) {
                            els.templateEditor.value = data.text;
                        }
                        state.templates[state.activeTemplateIndex] = data.text;
                        persistActiveTemplateValue();
                        renderTemplateList();
                        clearInlineError();

                        // Ensure backend session exists for PDF rendering
                        if (!state.sessionId) {
                            const bsRes = await fetch(`${API_BASE}/create-anschreibens/direct-jobs-bootstrap`, {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({
                                    client_id: clientId,
                                    jobs: [{
                                        company: company,
                                        title: position,
                                        location: city,
                                        contact_person: contactPerson,
                                        source: "Quick Studio",
                                    }],
                                }),
                            });
                            if (bsRes.ok) {
                                const bsData = await bsRes.json();
                                if (bsData.session) {
                                    applyLoadedSession(bsData.session, `${company} - ${position}`);
                                }
                            }
                        } else if (Array.isArray(state.previewRows) && state.previewRows.length > 0) {
                            const row = state.previewRows[state.previewRowIndex || 0];
                            if (row) {
                                row["Unternehmen"] = company;
                                row["Position"] = position;
                                row["Titel"] = position;
                                row["Ort"] = city;
                                if (contactPerson) row["Ansprechpartner"] = contactPerson;
                            }
                        }

                        await saveTemplate({ silent: true });
                        await updateLivePreview(state.previewRowIndex || 0, false);
                        if (els.quickRefineBar) els.quickRefineBar.style.display = "flex";
                        showToast("✨ Tailored Anschreiben generated! Live preview ready.");
                    } catch (err) {
                        showToast(`Error: ${err.message || "Failed to generate Anschreiben"}`);
                        showInlineError(err.message || "Failed to generate Anschreiben");
                    } finally {
                        els.quickGenerateBtn.disabled = false;
                        if (els.quickGenerateText) els.quickGenerateText.textContent = "Generate with AI";
                        if (els.quickGenStatus) els.quickGenStatus.hidden = true;
                    }
                });
            }

            const handleSinglePdfDownload = () => {
                if (state.livePreviewBlob) {
                    const blobUrl = URL.createObjectURL(state.livePreviewBlob);
                    const a = document.createElement("a");
                    a.href = blobUrl;
                    const cand = (els.quickCvName && els.quickCvName.textContent.trim()) || "Bewerber";
                    const comp = (els.quickCompanyInput && els.quickCompanyInput.value.trim()) || "Unternehmen";
                    a.download = `Anschreiben_${cand.replace(/\s+/g, "_")}_${comp.replace(/\s+/g, "_")}.pdf`;
                    document.body.appendChild(a);
                    a.click();
                    document.body.removeChild(a);
                    URL.revokeObjectURL(blobUrl);
                    showToast("PDF downloaded successfully!");
                } else {
                    generatePdfs().catch(() => {});
                }
            };

            if (els.quickDownloadPdfBtn) {
                els.quickDownloadPdfBtn.addEventListener("click", handleSinglePdfDownload);
            }
            if (els.previewDownloadBtn) {
                els.previewDownloadBtn.addEventListener("click", handleSinglePdfDownload);
            }

            if (els.quickCopyTextBtn) {
                els.quickCopyTextBtn.addEventListener("click", () => {
                    const txt = (els.templateEditor ? els.templateEditor.value : "").trim();
                    if (!txt) {
                        showToast("No cover letter text to copy yet. Click Generate first!");
                        return;
                    }
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        navigator.clipboard.writeText(txt).then(() => {
                            showToast("📋 Anschreiben text copied to clipboard!");
                        }).catch(() => {
                            showToast("Clipboard copy failed.");
                        });
                    } else {
                        showToast("Clipboard copy not supported in this browser.");
                    }
                });
            }

            if (els.quickPreviewWinBtn) {
                els.quickPreviewWinBtn.addEventListener("click", () => {
                    if (state.livePreviewObjectUrl) {
                        window.open(state.livePreviewObjectUrl, "_blank");
                    } else {
                        previewPdf().catch(() => {});
                    }
                });
            }

            async function executeRefineAction(action) {
                const currentText = (els.templateEditor ? els.templateEditor.value : "").trim();
                if (!currentText) {
                    showToast("Please generate or enter a cover letter first before polishing.");
                    return;
                }
                const company = (els.quickCompanyInput && els.quickCompanyInput.value.trim()) || "Bechtle AG";
                const position = (els.quickPositionInput && els.quickPositionInput.value.trim()) || "Ausbildung Fachinformatiker Anwendungsentwicklung";

                const refineButtons = document.querySelectorAll(".as-refine-btn, .as-btn-refine-action");
                refineButtons.forEach((btn) => { btn.disabled = true; });
                if (els.editorRefineStatus) {
                    els.editorRefineStatus.hidden = false;
                    els.editorRefineStatus.textContent = `Polishing (${action})...`;
                }
                if (els.quickGenStatus) {
                    els.quickGenStatus.hidden = false;
                    els.quickGenStatus.textContent = `Refining letter with AI (${action})...`;
                }

                try {
                    const res = await fetch("/api/ai-refine-anschreiben", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            text: currentText,
                            action: action,
                            company: company,
                            position: position,
                        }),
                    });

                    if (!res.ok) {
                        const errData = await res.json().catch(() => ({}));
                        throw new Error(errData.error || "Refinement request failed.");
                    }

                    const data = await res.json();
                    if (!data.success || !data.text) {
                        throw new Error(data.error || "Could not refine cover letter text.");
                    }

                    if (els.templateEditor) {
                        els.templateEditor.value = data.text;
                    }
                    state.templates[state.activeTemplateIndex] = data.text;
                    persistActiveTemplateValue();
                    renderTemplateList();
                    updateEditorStats();
                    pushHistory(data.text);

                    await saveTemplate({ silent: true });
                    await updateLivePreview(state.previewRowIndex || 0, false);
                    if (els.quickRefineBar) els.quickRefineBar.style.display = "flex";
                    showToast(`✨ Cover letter polished (${action})!`);
                } catch (err) {
                    showToast(`Error: ${err.message || "Failed to refine letter"}`);
                    showInlineError(err.message || "Failed to refine letter");
                } finally {
                    refineButtons.forEach((btn) => { btn.disabled = false; });
                    if (els.editorRefineStatus) els.editorRefineStatus.hidden = true;
                    if (els.quickGenStatus) els.quickGenStatus.hidden = true;
                }
            }

            if (els.btnRegenerate) {
                els.btnRegenerate.addEventListener("click", () => {
                    if (els.quickGenerateBtn) els.quickGenerateBtn.click();
                });
            }
            if (els.btnImprove) els.btnImprove.addEventListener("click", () => executeRefineAction("improve"));
            if (els.btnConcise) els.btnConcise.addEventListener("click", () => executeRefineAction("concise"));
            if (els.btnFormal) els.btnFormal.addEventListener("click", () => executeRefineAction("formal"));
            if (els.btnNatural) els.btnNatural.addEventListener("click", () => executeRefineAction("natural"));

            document.querySelectorAll(".as-btn-refine-action").forEach((btn) => {
                btn.addEventListener("click", (e) => {
                    const action = e.currentTarget.getAttribute("data-action") || "improve";
                    executeRefineAction(action);
                });
            });

            [els.quickCompanyInput, els.quickPositionInput, els.quickCityInput, els.quickContactInput].forEach((inp) => {
                if (!inp) return;
                inp.addEventListener("input", () => {
                    if (Array.isArray(state.previewRows) && state.previewRows.length > 0) {
                        const row = state.previewRows[state.previewRowIndex || 0];
                        if (row) {
                            if (els.quickCompanyInput) row["Unternehmen"] = els.quickCompanyInput.value.trim();
                            if (els.quickPositionInput) {
                                row["Position"] = els.quickPositionInput.value.trim();
                                row["Titel"] = els.quickPositionInput.value.trim();
                            }
                            if (els.quickCityInput) row["Ort"] = els.quickCityInput.value.trim();
                            if (els.quickContactInput) row["Ansprechpartner"] = els.quickContactInput.value.trim();
                            scheduleLivePreviewUpdate();
                        }
                    }
                });
            });

            if (els.extractBtn) {
                els.extractBtn.addEventListener("click", async () => {
                    const pageStr = els.extractPageInput ? els.extractPageInput.value : "1";
                    const page = parseInt(pageStr, 10);
                    const pdfUrl = els.pdfContainer ? els.pdfContainer.dataset.pdfUrl : null;
                    
                    if (!pdfUrl) {
                        showToast("No PDF available. Please load an application first.");
                        return;
                    }
                    if (isNaN(page) || page < 1) {
                        showToast("Please enter a valid page number (>= 1).");
                        return;
                    }

                    els.extractBtn.disabled = true;
                    if (els.extractStatus) {
                        els.extractStatus.hidden = false;
                        els.extractStatus.textContent = "Extracting...";
                    }

                    try {
                        const data = await fetchJson("/api/extract-pdf-text", {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ pdf_url: pdfUrl, page: page }),
                        });
                        
                        els.templateEditor.value = data.text || "";
                        persistActiveTemplateValue();
                        renderTemplateList();
                        
                        showToast("Text extracted successfully");

                        // Automatically trigger AI templatize if columns are loaded
                        if (state.columns.length > 0) {
                            aiTemplatize().catch(() => {});
                        }
                    } catch (error) {
                        showInlineError(error.message || "Text extraction failed.");
                        showToast(error.message || "Text extraction failed.");
                    } finally {
                        els.extractBtn.disabled = false;
                        if (els.extractStatus) els.extractStatus.hidden = true;
                    }
                });
            }

            if (els.aiTemplatizeBtn) {
                els.aiTemplatizeBtn.addEventListener("click", () => {
                    if (els.moreAiMenu) els.moreAiMenu.open = false;
                    aiTemplatize().catch((error) => {
                        hideProgress();
                        showInlineError(error.message || "AI processing failed.");
                        showToast(error.message || "AI processing failed.");
                    });
                });
            }

            els.saveTemplateBtn.addEventListener("click", () => {
                saveTemplate().catch((error) => {
                    showInlineError(error.message || "Could not save template.");
                    showToast(error.message || "Could not save template.");
                });
            });

            els.resetTemplateBtn.addEventListener("click", () => {
                els.templateEditor.value = defaultTemplate;
                persistActiveTemplateValue();
                renderTemplateList();
                clearValidation();
                showToast("Active variation cleared");
            });

            els.addTemplateBtn.addEventListener("click", () => {
                addTemplate();
                showToast("New variation created");
            });

            els.deleteTemplateBtn.addEventListener("click", () => {
                deleteActiveTemplate();
                showToast("Variation removed");
            });

            els.resetLayoutBtn.addEventListener("click", () => {
                setLayoutInputs(defaultLayout);
                showToast("Layout reset to defaults");
            });

            els.previewBtn.addEventListener("click", () => {
                previewPdf().catch((error) => {
                    hideProgress();
                    showInlineError(error.message || "Preview failed");
                    showToast(error.message || "Preview failed");
                });
            });

            els.generateBtn.addEventListener("click", () => {
                generatePdfs().catch((error) => {
                    hideProgress();
                    showInlineError(error.message || "Generation failed");
                    showToast(error.message || "Generation failed");
                });
            });

            if (els.toEmailBtn) {
                els.toEmailBtn.addEventListener("click", () => {
                    transferToEmailSender().catch((error) => {
                        hideProgress();
                        showInlineError(error.message || "Transfer failed");
                        showToast(error.message || "Transfer failed");
                    });
                });
            }

            els.closeModalBtn.addEventListener("click", closePreview);
            els.closeFooterBtn.addEventListener("click", closePreview);

            if (els.atsTailorBtn) {
                els.atsTailorBtn.addEventListener("click", () => {
                    if (els.moreAiMenu) els.moreAiMenu.open = false;
                    openAtsModal();
                });
            }
            if (els.closeAtsModalBtn) els.closeAtsModalBtn.addEventListener("click", closeAtsModal);
            if (els.atsRunBtn) els.atsRunBtn.addEventListener("click", runAtsTailoring);
            if (els.atsInsertBtn) els.atsInsertBtn.addEventListener("click", insertTailoredBullets);
            if (els.atsCopyBtn) els.atsCopyBtn.addEventListener("click", copyTailoredBullets);

            if (els.goldenHookBtn) {
                els.goldenHookBtn.addEventListener("click", () => {
                    if (els.moreAiMenu) els.moreAiMenu.open = false;
                    openGoldenHookModal();
                });
            }
            if (els.moreAiMenu) {
                document.addEventListener("click", (event) => {
                    if (els.moreAiMenu.open && !els.moreAiMenu.contains(event.target)) {
                        els.moreAiMenu.open = false;
                    }
                });
            }
            if (els.closeGoldenHookModalBtn) els.closeGoldenHookModalBtn.addEventListener("click", closeGoldenHookModal);
            if (els.hookRunBtn) els.hookRunBtn.addEventListener("click", runGoldenHook);
            if (els.hookInsertBtn) els.hookInsertBtn.addEventListener("click", insertGoldenHook);
            if (els.hookCopyBtn) els.hookCopyBtn.addEventListener("click", copyGoldenHook);

            if (els.modeBtns) {
                els.modeBtns.forEach((btn) => {
                    btn.addEventListener("click", () => setDisplayMode(btn.dataset.mode));
                });
            }

            if (els.duplicateTemplateBtn) {
                els.duplicateTemplateBtn.addEventListener("click", duplicateActiveTemplate);
            }

            if (els.renameTemplateBtn) {
                els.renameTemplateBtn.addEventListener("click", renameActiveTemplate);
            }

            if (els.placeholderToggle) {
                els.placeholderToggle.addEventListener("click", () => {
                    if (els.placeholderAccordion) {
                        els.placeholderAccordion.classList.toggle("is-collapsed");
                    }
                });
            }

            if (els.placeholderSearch) {
                els.placeholderSearch.addEventListener("input", applyPlaceholderFilter);
            }

            if (els.editorUndoBtn) {
                els.editorUndoBtn.addEventListener("click", editorUndo);
            }

            if (els.editorRedoBtn) {
                els.editorRedoBtn.addEventListener("click", editorRedo);
            }

            if (els.recordPrevBtn) {
                els.recordPrevBtn.addEventListener("click", prevPreviewRecord);
            }

            if (els.recordNextBtn) {
                els.recordNextBtn.addEventListener("click", nextPreviewRecord);
            }

            if (els.refreshPreviewBtn) {
                els.refreshPreviewBtn.addEventListener("click", () => {
                    updateLivePreview(state.previewRowIndex, false).catch(() => {});
                });
            }

            [
                els.fontSizeInput,
                els.lineHeightInput,
                els.marginTopInput,
                els.marginLeftInput,
                els.marginRightInput,
                els.marginBottomInput,
                els.textWidthInput,
                els.textHeightInput,
            ].forEach((inputEl) => {
                inputEl?.addEventListener("input", () => {
                    syncLayoutPresetState();
                    scheduleLivePreviewUpdate();
                });
            });

            els.templateEditor.addEventListener("input", () => {
                persistActiveTemplateValue();
                renderTemplateList();
                updateEditorStats();
                setSaveStatus(false);
                pushHistory(els.templateEditor.value);
                scheduleLivePreviewUpdate();
            });

            els.templateEditor.addEventListener("keydown", (event) => {
                if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
                    event.preventDefault();
                    saveTemplate().catch((error) => {
                        showInlineError(error.message || "Could not save template.");
                        showToast(error.message || "Could not save template.");
                    });
                } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z" && !event.shiftKey) {
                    event.preventDefault();
                    editorUndo();
                } else if ((event.ctrlKey || event.metaKey) && (event.key.toLowerCase() === "y" || (event.key.toLowerCase() === "z" && event.shiftKey))) {
                    event.preventDefault();
                    editorRedo();
                }
            });

            els.formatToolbar.addEventListener("click", (event) => {
                const button = event.target.closest(".anschreiben-format-btn, .as-fmt-btn");
                if (!button || button.id === "as-editor-undo" || button.id === "as-editor-redo") {
                    return;
                }
                wrapSelection(button.dataset.prefix || "", button.dataset.suffix || "");
                persistActiveTemplateValue();
                renderTemplateList();
                setSaveStatus(false);
                pushHistory(els.templateEditor.value);
                scheduleLivePreviewUpdate();
            });

            if (els.bgTemplatesBtn) els.bgTemplatesBtn.addEventListener("click", openBgTemplatesModal);
            if (els.closeBgTemplatesBtn) els.closeBgTemplatesBtn.addEventListener("click", closeBgTemplatesModal);
            if (els.cancelBgModalBtn) els.cancelBgModalBtn.addEventListener("click", closeBgTemplatesModal);
            if (els.clearBgTemplateBtn) els.clearBgTemplateBtn.addEventListener("click", clearBgTemplate);
            if (els.removeDesignBtn) els.removeDesignBtn.addEventListener("click", clearBgTemplate);
            if (els.bgTemplatesModal) {
                els.bgTemplatesModal.addEventListener("click", (e) => {
                    if (e.target === els.bgTemplatesModal) closeBgTemplatesModal();
                });
            }

            window.addEventListener("ausbildungDatasetsChanged", (event) => {
                if (Array.isArray(event?.detail?.files)) {
                    renderExportOptions(event.detail.files);
                    exportOptionsLoaded = true;
                }
            });

            window.addEventListener("keydown", (event) => {
                if (event.key === "Escape") {
                    closePreview();
                    closeAtsModal();
                    closeGoldenHookModal();
                    closeBgTemplatesModal();
                    closeDesignDrawer();
                    if (els.moreAiMenu) els.moreAiMenu.open = false;
                }
            });

            window.addEventListener("beforeunload", () => {
                if (state.sessionId) {
                    clearPdfSession(state.sessionId, true).catch(() => {});
                }
            });
        }

        function ensureInitialized() {
            if (initialized) {
                return;
            }
            initialized = true;
            initDisplayMode();
            setWorkMode(state.workMode);
            setLayoutInputs(defaultLayout);
            syncFilenameFormatDisplay("{{Unternehmen}}");
            loadActiveTemplateIntoEditor();
            renderPlaceholders(state.columns || []);
            updateEditorStats();
            setSaveStatus(true);
            updateReadiness();
            if (els.toEmailBtn && !transferEnabled) {
                els.toEmailBtn.hidden = true;
            }
            renderCachedApplicationDocuments();
            bindEvents();
        }

        return {
            show() {
                ensureInitialized();
                clearInlineError();
                loadStudioClients().catch(() => {});
                loadAiStatus().catch(() => {});
                if (els.templateEditor && els.templateEditor.value.trim() && els.quickRefineBar) {
                    els.quickRefineBar.style.display = "flex";
                }

                // Check for direct session transferred from Search results
                const directSessionRaw = window.sessionStorage.getItem("anschreiben:direct-session");
                if (directSessionRaw) {
                    try {
                        window.sessionStorage.removeItem("anschreiben:direct-session");
                        const directSession = JSON.parse(directSessionRaw);
                        if (directSession && directSession.session_id) {
                            setWorkMode("bulk");
                            applyLoadedSession(directSession, directSession.display_name || "Direct from Search");
                            showToast(`⚡ ${directSession.row_count || directSession.preview?.length || 0} jobs loaded from search`);
                            return;
                        }
                    } catch (_) {}
                }

                const exportPromise = ensureExportOptionsLoaded(true)
                    .then(() => {
                        let pendingFilename = "";
                        try {
                            pendingFilename = String(window.sessionStorage.getItem("anschreiben:pending-filename") || "").trim();
                            if (pendingFilename) {
                                window.sessionStorage.removeItem("anschreiben:pending-filename");
                            }
                        } catch (_e) {}

                        if (pendingFilename && els.exportSelect) {
                            const hasOption = Array.from(els.exportSelect.options).some((opt) => opt.value === pendingFilename);
                            if (hasOption) {
                                els.exportSelect.value = pendingFilename;
                                loadExportFilename(pendingFilename, true).catch(() => {});
                                return true;
                            }
                        }
                        return false;
                    })
                    .catch((error) => {
                        showInlineError(error.message || "Export files could not be loaded.");
                        return false;
                    })
                    .then((loadedPending) => {
                        if (!loadedPending && dataSourceMode === "export-selector") {
                            bootstrapCreateFromUrl().catch(() => {});
                        }
                    });

                if (dataSourceMode === "firebase-application") {
                    const firebasePromise = bootstrapFirebaseFromUrl().catch(() => {});
                    Promise.all([exportPromise, firebasePromise]).then(() => {
                        autoSelectBereichDomain();
                    });
                }
            },
            hide() {
                closePreview();
                closeAtsModal();
                closeGoldenHookModal();
            },
        };
    }

    sections.buildAnschreibenSection = createAnschreibenSection;
    sections.createCreateAnschreibensSection = function createCreateAnschreibensSection() {
        return createAnschreibenSection({
            prefix: "create-anschreibens",
            dataSourceMode: "export-selector",
            defaultFilenameFormatLabel: "Auto from Company",
            transferEnabled: true,
        });
    };

    window.SPASections = sections;
})();
