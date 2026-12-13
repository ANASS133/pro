(function () {
    const sections = window.SPASections || {};

    sections.createSendEmailsSection = function createSendEmailsSection() {
        const form = document.getElementById('send-emails-bulkForm');
        const resultDiv = document.getElementById('send-emails-result');
        const sendBtn = document.getElementById('send-emails-sendBtn');
        const saveTemplateBtn = document.getElementById('send-emails-saveTemplateBtn');
        const stopSendBtn = document.getElementById('send-emails-stopSendBtn');
        const campaignIdInput = form ? form.querySelector('input[name="campaign_id"]') : null;
        const transferIdInput = form ? form.querySelector('input[name="transfer_session_id"]') : null;
        const dataFileInput = document.getElementById('send-emails-data_file');
        const dataFileName = document.getElementById('send-emails-data_file_name');
        const dropzone = document.getElementById('send-emails-dropzone');
        const dropzonePrompt = document.getElementById('cb-dropzone-prompt');
        const fileLoadedState = document.getElementById('cb-file-loaded-state');
        const fileMetaSummary = document.getElementById('cb-file-meta-summary');
        const fileStatsGrid = document.getElementById('cb-file-stats-grid');
        const statTotalRows = document.getElementById('stat-total-rows');
        const statValidEmails = document.getElementById('stat-valid-emails');
        const statDuplicateEmails = document.getElementById('stat-duplicate-emails');
        const statTotalColumns = document.getElementById('stat-total-columns');
        const recipientColumnInput = document.getElementById('send-emails-recipient_column');
        const columnChipsContainer = document.getElementById('cb-column-chips');
        const previewTable = document.getElementById('cb-preview-table');
        const previewTableHead = document.getElementById('cb-preview-table-head');
        const previewTableBody = document.getElementById('cb-preview-table-body');
        const tableEmptyState = document.getElementById('cb-table-empty-state');
        const tableRowCountBadge = document.getElementById('cb-table-row-count-badge');
        const headerRecipientCount = document.getElementById('cb-header-recipient-count');
        const headerStepIndicator = document.getElementById('cb-header-step-indicator');

        // Step 2 elements
        const subjectInput = document.getElementById('send-emails-subject_template');
        const bodyInput = document.getElementById('send-emails-body_template');
        const subjectCounter = document.getElementById('cb-subject-counter');
        const bodyCounter = document.getElementById('cb-body-counter');
        const templateVarChips = document.getElementById('cb-template-var-chips');
        const attachmentsInput = document.getElementById('send-emails-attachments');
        const attachmentsChipsList = document.getElementById('cb-attachments-chips-list');
        const oneDocumentToggle = document.getElementById('send-emails-one_document_enabled');
        const oneDocumentFields = document.getElementById('send-emails-oneDocumentFields');
        const oneDocumentBaseInput = document.getElementById('send-emails-one_document_base_file');
        const oneDocumentBaseName = document.getElementById('send-emails-one_document_base_file_name');
        const sampleRowSelect = document.getElementById('cb-sample-row-select');
        const previewToVal = document.getElementById('cb-preview-to-val');
        const previewSubjectVal = document.getElementById('cb-preview-subject-val');
        const previewBodyVal = document.getElementById('cb-preview-body-val');
        const pdfBatchSelect = document.getElementById('send-emails-pdf_batch_folder');
        const pdfsStatusPill = document.getElementById('cb-pdfs-status-pill');
        const pdfBatchPickerRow = document.getElementById('cb-pdf-batch-picker-row');
        const pdfTransferBanner = document.getElementById('cb-pdf-transfer-banner');
        const pdfBatchMatchSummary = document.getElementById('cb-pdf-batch-match-summary');
        const personalizedPdfsList = document.getElementById('cb-personalized-pdfs-list');
        const refreshPdfBatchesBtn = document.getElementById('cb-refresh-pdf-batches-btn');
        const previewAttachmentsVal = document.getElementById('cb-preview-attachments-val');

        // Step 3 elements
        const fullNameInput = document.getElementById('send-emails-full_name');
        const senderEmailInput = document.getElementById('send-emails-sender_email');
        const appPasswordInput = document.getElementById('send-emails-app_password');
        const pwToggleBtn = document.getElementById('cb-pw-toggle');
        const dayPresetSelect = document.getElementById('send-emails-day_preset');
        const limitInput = document.getElementById('send-emails-limit');
        const jitterMinInput = document.getElementById('send-emails-jitter_min_seconds');
        const jitterMaxInput = document.getElementById('send-emails-jitter_max_seconds');
        const batchSizeInput = document.getElementById('send-emails-batch_size');
        const batchPauseInput = document.getElementById('send-emails-batch_pause_minutes');

        // Step 4 elements
        const summarySender = document.getElementById('cb-summary-sender');
        const summaryRecipients = document.getElementById('cb-summary-recipients');
        const summaryAttachments = document.getElementById('cb-summary-attachments');
        const summaryDuration = document.getElementById('cb-summary-duration');
        const checkSender = document.getElementById('check-sender');
        const checkRecipients = document.getElementById('check-recipients');
        const checkSubject = document.getElementById('check-subject');
        const checkBody = document.getElementById('check-body');
        const testRecipientInput = document.getElementById('cb-test-recipient-input');
        const sendTestBtn = document.getElementById('cb-send-test-btn');
        const testBtnText = document.getElementById('cb-test-btn-text');
        const testBtnSpinner = document.getElementById('cb-test-btn-spinner');
        const testResultMsg = document.getElementById('cb-test-result-msg');
        const confirmCheckbox = document.getElementById('send-emails-confirm-checkbox');

        // Navigation & progress elements
        const wizardBackBtn = document.getElementById('cb-wizard-back-btn');
        const wizardNextBtn = document.getElementById('cb-wizard-next-btn');
        const autosaveIndicator = document.getElementById('cb-autosave-indicator');
        const sendProgressDock = document.getElementById('send-emails-sendProgressDock');
        const sendProgressText = document.getElementById('send-emails-sendProgressText');
        const sendProgressFill = document.getElementById('send-emails-sendProgressFill');
        const sendProgressStatusText = document.getElementById('send-emails-sendProgressStatusText');
        const errorDiv = document.getElementById('send-emails-error');
        const transferBox = document.getElementById('send-emails-transfer-box');
        const campaignBox = document.getElementById('send-emails-campaign-box');

        if (!form || !sendBtn) {
            return {
                show() {},
                hide() {},
            };
        }

        let currentStep = 1;
        let lastFocusedInput = subjectInput;
        let activeSendJobId = '';
        let sendJobPoll = null;
        let parsedDataRows = [];
        let detectedColumns = [];
        let totalFileRows = 0;
        let validEmailCount = 0;
        let duplicateCount = 0;
        let availablePdfBatches = [];
        let selectedBatchFiles = [];
        let selectedBatchLookup = new Map();
        let activeTransferInfo = null;
        let activeCampaignInfo = null;

        const escapeHtml = window.SPAUtils?.escapeHtml || ((value) => String(value || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;'));

        const SEND_FORM_STATE_KEY = 'aa_send_form_state_v2';
        const SEND_RESULT_FLASH_KEY = 'aa_send_result_flash_v1';

        const DAY_PRESETS = {
            day1: {
                limit: '100',
                jitter_min_seconds: '90',
                jitter_max_seconds: '140',
                batch_size: '10',
                batch_pause_minutes: '35'
            },
            day2: {
                limit: '200',
                jitter_min_seconds: '85',
                jitter_max_seconds: '130',
                batch_size: '15',
                batch_pause_minutes: '30'
            },
            day3: {
                limit: '300',
                jitter_min_seconds: '80',
                jitter_max_seconds: '120',
                batch_size: '20',
                batch_pause_minutes: '25'
            },
            day4: {
                limit: '500',
                jitter_min_seconds: '75',
                jitter_max_seconds: '110',
                batch_size: '20',
                batch_pause_minutes: '20'
            }
        };

        // --- STEP WIZARD NAVIGATION ---
        function goToStep(step) {
            const targetStep = Math.max(1, Math.min(4, Number(step) || 1));
            currentStep = targetStep;

            // Update Stepper List
            for (let i = 1; i <= 4; i++) {
                const item = document.getElementById(`stepper-item-${i}`);
                const pane = document.getElementById(`wizard-pane-${i}`);
                if (!item || !pane) continue;

                if (i < currentStep) {
                    item.className = 'stepper-item completed';
                    pane.classList.remove('active');
                } else if (i === currentStep) {
                    item.className = 'stepper-item active';
                    pane.classList.add('active');
                } else {
                    item.className = 'stepper-item upcoming';
                    pane.classList.remove('active');
                }
            }

            // Update Header Indicator
            if (headerStepIndicator) {
                headerStepIndicator.textContent = `${currentStep} / 4`;
            }

            // Update Footer Buttons
            if (wizardBackBtn) {
                wizardBackBtn.hidden = (currentStep === 1);
            }

            if (wizardNextBtn) {
                if (currentStep < 4) {
                    wizardNextBtn.hidden = false;
                    wizardNextBtn.querySelector('span').textContent = `Next to Step ${currentStep + 1}`;
                } else {
                    wizardNextBtn.hidden = true;
                }
            }

            if (sendBtn) {
                sendBtn.hidden = (currentStep !== 4);
                if (currentStep === 4) {
                    validateStep4();
                }
            }

            // Specific step hooks
            if (currentStep === 2) {
                updateLivePreview();
                updateCharCounters();
            } else if (currentStep === 3) {
                highlightActivePresetCard();
            } else if (currentStep === 4) {
                updateSummaryDashboard();
                validateStep4();
                // Default test recipient to sender email if empty
                if (testRecipientInput && !testRecipientInput.value.trim() && senderEmailInput?.value) {
                    testRecipientInput.value = senderEmailInput.value.trim();
                }
            }

            // Scroll smoothly to top of wizard container
            const container = document.querySelector('.campaign-builder-wrapper');
            if (container) {
                container.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }
        }

        window.CampaignWizard = {
            goToStep: goToStep
        };

        if (wizardBackBtn) {
            wizardBackBtn.addEventListener('click', () => {
                if (currentStep > 1) {
                    goToStep(currentStep - 1);
                }
            });
        }

        if (wizardNextBtn) {
            wizardNextBtn.addEventListener('click', () => {
                if (currentStep < 4) {
                    goToStep(currentStep + 1);
                }
            });
        }

        // --- STEP 1: FILE UPLOAD & PREVIEW ---
        async function handleUploadedDataFile(file) {
            if (!file) return;

            if (dropzonePrompt) dropzonePrompt.hidden = true;
            if (fileLoadedState) fileLoadedState.hidden = false;
            if (dataFileName) dataFileName.textContent = file.name;
            if (fileMetaSummary) fileMetaSummary.textContent = `Analyzing file (${formatFileSize(file.size)})...`;

            const formData = new FormData();
            formData.append('data_file', file);

            try {
                const response = await fetch('/api/send-bulk/preview-file', {
                    method: 'POST',
                    body: formData
                });
                const data = await response.json();

                if (!response.ok || !data.success) {
                    throw new Error(data.message || 'File analysis failed');
                }

                totalFileRows = data.total_rows || 0;
                validEmailCount = data.valid_email_count || 0;
                duplicateCount = data.duplicate_count || 0;
                detectedColumns = data.columns || [];
                parsedDataRows = data.preview_rows || [];

                // Update loaded summary
                if (fileMetaSummary) {
                    fileMetaSummary.textContent = `${totalFileRows} rows detected • ${formatFileSize(file.size)}`;
                }

                // Show & update stats
                if (fileStatsGrid) fileStatsGrid.hidden = false;
                if (statTotalRows) statTotalRows.textContent = totalFileRows;
                if (statValidEmails) statValidEmails.textContent = validEmailCount;
                if (statDuplicateEmails) statDuplicateEmails.textContent = duplicateCount;
                if (statTotalColumns) statTotalColumns.textContent = detectedColumns.length;
                if (headerRecipientCount) headerRecipientCount.textContent = totalFileRows;

                // Auto-set recipient column
                if (data.detected_recipient_column && recipientColumnInput) {
                    recipientColumnInput.value = data.detected_recipient_column;
                }

                renderColumnChips(detectedColumns, data.detected_recipient_column);
                renderPreviewTable(detectedColumns, parsedDataRows);
                renderDynamicVariablePills(detectedColumns);
                populateSampleRowSelector(parsedDataRows);
                if (pdfBatchSelect && !pdfBatchSelect.value && availablePdfBatches.length > 0) {
                    const newest = availablePdfBatches[0].folder;
                    pdfBatchSelect.value = newest;
                    await fetchBatchFiles(newest);
                } else {
                    refreshPersonalizedPdfsUI();
                }
                updateLivePreview();
                saveSendFormState();
            } catch (err) {
                if (fileMetaSummary) {
                    fileMetaSummary.textContent = `Error: ${err.message}`;
                }
                showErrorNotification(err.message || 'Error analyzing file.');
            }
        }

        function formatFileSize(bytes) {
            if (!bytes || bytes <= 0) return '0 B';
            const units = ['B', 'KB', 'MB', 'GB'];
            const i = Math.floor(Math.log(bytes) / Math.log(1024));
            return `${(bytes / Math.pow(1024, i)).toFixed(1)} ${units[i]}`;
        }

        function renderColumnChips(columns, activeCol) {
            if (!columnChipsContainer) return;
            columnChipsContainer.innerHTML = '';

            columns.forEach(col => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = `cb-col-chip ${col.toLowerCase() === (activeCol || '').toLowerCase() ? 'active' : ''}`;
                btn.textContent = col;
                btn.title = `Select column '${col}' as recipient email`;
                btn.addEventListener('click', () => {
                    if (recipientColumnInput) {
                        recipientColumnInput.value = col;
                        saveSendFormState();
                    }
                    columnChipsContainer.querySelectorAll('.cb-col-chip').forEach(c => c.classList.remove('active'));
                    btn.classList.add('active');
                    updateLivePreview();
                });
                columnChipsContainer.appendChild(btn);
            });
        }

        function renderPreviewTable(columns, rows) {
            if (!previewTable || !previewTableHead || !previewTableBody) return;

            if (!rows || rows.length === 0) {
                if (tableEmptyState) tableEmptyState.hidden = false;
                previewTable.hidden = true;
                if (tableRowCountBadge) tableRowCountBadge.textContent = '0 rows loaded';
                return;
            }

            if (tableEmptyState) tableEmptyState.hidden = true;
            previewTable.hidden = false;
            if (tableRowCountBadge) tableRowCountBadge.textContent = `${totalFileRows} rows found (Showing first ${rows.length})`;

            // Render Header
            let headHtml = '<tr><th style="width: 45px;">#</th>';
            columns.forEach(col => {
                const isEmail = col.toLowerCase().includes('mail') || col.toLowerCase() === (recipientColumnInput?.value || '').toLowerCase();
                headHtml += `<th>${escapeHtml(col)} ${isEmail ? '<span class="cb-pill-sm">Email</span>' : ''}</th>`;
            });
            headHtml += '</tr>';
            previewTableHead.innerHTML = headHtml;

            // Render Body
            let bodyHtml = '';
            rows.forEach((row, idx) => {
                bodyHtml += `<tr><td class="text-muted">${idx + 1}</td>`;
                columns.forEach(col => {
                    const val = row[col] || '';
                    const isEmail = val.includes('@') && val.includes('.');
                    bodyHtml += `<td>${isEmail ? `<span class="cb-table-email">${escapeHtml(val)}</span>` : escapeHtml(val)}</td>`;
                });
                bodyHtml += '</tr>';
            });
            previewTableBody.innerHTML = bodyHtml;
        }

        function renderDynamicVariablePills(columns) {
            if (!templateVarChips) return;

            // Preserve standard default pills
            const defaultVars = ['company', 'person', 'email', 'city'];
            const allVars = new Set(defaultVars);
            columns.forEach(col => {
                const cleaned = col.trim();
                if (cleaned) allVars.add(cleaned);
            });

            templateVarChips.innerHTML = '';
            allVars.forEach(v => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'cb-var-pill';
                btn.setAttribute('data-var', `{{${v}}}`);
                btn.textContent = `+ {{${v}}}`;
                btn.addEventListener('click', () => insertVariableAtCursor(`{{${v}}}`));
                templateVarChips.appendChild(btn);
            });
        }

        function populateSampleRowSelector(rows) {
            if (!sampleRowSelect) return;
            sampleRowSelect.innerHTML = '';

            if (!rows || rows.length === 0) {
                sampleRowSelect.innerHTML = '<option value="0">Row 1 (Sample)</option>';
                return;
            }

            rows.forEach((row, idx) => {
                const opt = document.createElement('option');
                opt.value = String(idx);
                const recCol = recipientColumnInput?.value || 'email';
                const recipient = row[recCol] || row['email'] || row['recipient'] || `Recipient ${idx + 1}`;
                const company = row['company'] || row['Unternehmen'] || row['firma'] || '';
                opt.textContent = `Row ${idx + 1}: ${recipient}${company ? ` (${company})` : ''}`;
                sampleRowSelect.appendChild(opt);
            });
        }

        // Drag & Drop Listeners
        if (dropzone) {
            ['dragenter', 'dragover'].forEach(eventName => {
                dropzone.addEventListener(eventName, (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    dropzone.classList.add('drag-active');
                });
            });

            ['dragleave', 'drop'].forEach(eventName => {
                dropzone.addEventListener(eventName, (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    dropzone.classList.remove('drag-active');
                });
            });

            dropzone.addEventListener('drop', (e) => {
                const files = e.dataTransfer?.files;
                if (files && files.length > 0) {
                    if (dataFileInput) {
                        dataFileInput.files = files;
                    }
                    handleUploadedDataFile(files[0]);
                }
            });
        }

        if (dataFileInput) {
            dataFileInput.addEventListener('change', () => {
                if (dataFileInput.files && dataFileInput.files[0]) {
                    handleUploadedDataFile(dataFileInput.files[0]);
                }
            });
        }

        // --- STEP 2: COMPOSE & LIVE PREVIEW ---
        function insertVariableAtCursor(variableStr) {
            const target = lastFocusedInput || subjectInput || bodyInput;
            if (!target) return;

            const start = target.selectionStart || 0;
            const end = target.selectionEnd || 0;
            const text = target.value;
            target.value = text.substring(0, start) + variableStr + text.substring(end);
            target.focus();
            const newCursorPos = start + variableStr.length;
            target.setSelectionRange(newCursorPos, newCursorPos);

            updateCharCounters();
            updateLivePreview();
            saveSendFormState();
        }

        if (subjectInput) {
            subjectInput.addEventListener('focus', () => { lastFocusedInput = subjectInput; });
            subjectInput.addEventListener('input', () => {
                updateCharCounters();
                updateLivePreview();
                saveSendFormState();
            });
        }

        if (bodyInput) {
            bodyInput.addEventListener('focus', () => { lastFocusedInput = bodyInput; });
            bodyInput.addEventListener('input', () => {
                updateCharCounters();
                updateLivePreview();
                saveSendFormState();
            });
        }

        function updateCharCounters() {
            if (subjectCounter && subjectInput) {
                subjectCounter.textContent = `${subjectInput.value.length} characters`;
            }
            if (bodyCounter && bodyInput) {
                const text = bodyInput.value.trim();
                const words = text ? text.split(/\s+/).length : 0;
                bodyCounter.textContent = `${words} words | ${bodyInput.value.length} characters`;
            }
        }

        function updateLivePreview() {
            if (!previewSubjectVal || !previewBodyVal) return;

            const rowIndex = Number(sampleRowSelect?.value || 0);
            const sampleRow = (parsedDataRows && parsedDataRows[rowIndex]) ? parsedDataRows[rowIndex] : {
                company: 'JobScout Partner GmbH',
                Unternehmen: 'JobScout Partner GmbH',
                person: 'Frau Dr. Schmidt',
                name: 'Frau Dr. Schmidt',
                email: 'kontakt@jobscout-partner.de',
                city: 'München'
            };

            const recCol = recipientColumnInput?.value || 'email';
            const recipientEmail = sampleRow[recCol] || sampleRow['email'] || 'empfaenger@unternehmen.de';
            if (previewToVal) {
                previewToVal.textContent = recipientEmail;
            }

            const rawSubject = subjectInput?.value || '';
            const rawBody = bodyInput?.value || '';

            const renderTemplate = (tmpl, data) => {
                if (!tmpl) return '';
                return tmpl.replace(/\{\{\s*([a-zA-Z0-9_\u00C0-\u017F]+)\s*\}\}/g, (match, key) => {
                    // Try exact, lower, and fallback lookup
                    if (data[key] !== undefined) return data[key];
                    const lowerKey = key.toLowerCase();
                    const foundKey = Object.keys(data).find(k => k.toLowerCase() === lowerKey);
                    if (foundKey && data[foundKey] !== undefined) return data[foundKey];
                    return match;
                });
            };

            const renderedSubject = renderTemplate(rawSubject, sampleRow);
            const renderedBody = renderTemplate(rawBody, sampleRow);

            previewSubjectVal.textContent = renderedSubject || 'No subject entered yet';
            previewBodyVal.textContent = renderedBody || 'Rendered email body preview will appear here...';

            if (previewAttachmentsVal) {
                const attChips = [];
                const matchedPdf = getMatchedPdfForRow(sampleRow, rowIndex);
                if (matchedPdf && matchedPdf.filename) {
                    const linkHtml = matchedPdf.previewUrl
                        ? `<a href="${escapeHtml(matchedPdf.previewUrl)}" target="_blank" rel="noopener noreferrer" class="cb-pdf-chip-preview">Preview &nearr;</a>`
                        : '';
                    attChips.push(
                        `<span class="cb-preview-att-chip is-personalized"><span>${escapeHtml(matchedPdf.filename)}</span>${linkHtml}</span>`
                    );
                }
                const staticFiles = Array.from(attachmentsInput?.files || []);
                if (staticFiles.length > 0) {
                    staticFiles.forEach((f) => {
                        attChips.push(
                            `<span class="cb-preview-att-chip"><span>${escapeHtml(f.name)}</span> (${formatFileSize(f.size)})</span>`
                        );
                    });
                } else if (activeCampaignInfo && Array.isArray(activeCampaignInfo.attachments) && activeCampaignInfo.attachments.length > 0) {
                    activeCampaignInfo.attachments.forEach((att) => {
                        if (!att || !att.filename) return;
                        const sizePart = att.size ? ` (${formatFileSize(att.size)})` : '';
                        attChips.push(
                            `<span class="cb-preview-att-chip"><span>${escapeHtml(att.filename)}</span>${sizePart} · Saved</span>`
                        );
                    });
                }
                previewAttachmentsVal.innerHTML = attChips.length > 0
                    ? attChips.join('')
                    : 'No attachments';
            }
        }

        if (sampleRowSelect) {
            sampleRowSelect.addEventListener('change', updateLivePreview);
        }

        // Attachments Management
        if (attachmentsInput) {
            attachmentsInput.addEventListener('change', () => {
                renderAttachmentsChips(Array.from(attachmentsInput.files || []));
                updateLivePreview();
                updateSummaryDashboard();
            });
        }

        function normalizePdfMatchKey(value) {
            return String(value || '')
                .trim()
                .toLowerCase()
                .replace(/[^a-z0-9äöüß]+/g, '');
        }

        function buildBatchLookup(files) {
            const map = new Map();
            (files || []).forEach((fname) => {
                const stem = String(fname || '').replace(/\.pdf$/i, '');
                if (!stem) return;
                map.set(`exact:${stem}`, fname);
                map.set(`lower:${stem.toLowerCase()}`, fname);
                const norm = normalizePdfMatchKey(stem);
                if (norm && !map.has(`norm:${norm}`)) {
                    map.set(`norm:${norm}`, fname);
                }
            });
            return map;
        }

        function getMatchedPdfForRow(row, rowIndex) {
            const safeRow = row || {};
            if (activeTransferInfo) {
                const fname = safeRow.filename || '';
                if (!fname) return null;
                return {
                    filename: fname,
                    previewUrl: `/api/send-emails/preview-generated-pdf?transfer=${encodeURIComponent(activeTransferInfo.id || '')}&row_index=${encodeURIComponent(rowIndex || 0)}`,
                };
            }
            if (activeCampaignInfo && Number(activeCampaignInfo.pdf_count || 0) > 0) {
                const fname = safeRow.filename || '';
                if (!safeRow.has_pdf || !fname || fname === 'N/A') return null;
                const actualIdx = Number.isInteger(safeRow.raw_row_index) ? safeRow.raw_row_index : (rowIndex || 0);
                return {
                    filename: fname,
                    previewUrl: `/api/send-emails/preview-generated-pdf?campaign=${encodeURIComponent(activeCampaignInfo.id || '')}&row_index=${encodeURIComponent(actualIdx)}`,
                };
            }

            const folder = pdfBatchSelect ? String(pdfBatchSelect.value || '').trim() : '';
            if (!folder || selectedBatchLookup.size === 0) return null;

            const company = String(
                safeRow.company || safeRow.Unternehmen || safeRow.Firma || safeRow.arbeitgeber || ''
            ).trim();
            if (!company) return null;

            const sanitized = company.replace(/[\\/*?:"<>|]/g, '').replace(/\s+/g, '_').replace(/^[_.]+|[_.]+$/g, '');
            const matched = selectedBatchLookup.get(`exact:${sanitized}`)
                || selectedBatchLookup.get(`exact:${company}`)
                || selectedBatchLookup.get(`lower:${sanitized.toLowerCase()}`)
                || selectedBatchLookup.get(`lower:${company.toLowerCase()}`)
                || selectedBatchLookup.get(`norm:${normalizePdfMatchKey(sanitized)}`)
                || selectedBatchLookup.get(`norm:${normalizePdfMatchKey(company)}`);

            if (!matched) return null;
            return {
                filename: matched,
                previewUrl: `/api/send-emails/preview-generated-pdf?folder=${encodeURIComponent(folder)}&filename=${encodeURIComponent(matched)}`,
            };
        }

        async function fetchBatchFiles(folder) {
            const cleanFolder = String(folder || '').trim();
            if (!cleanFolder) {
                selectedBatchFiles = [];
                selectedBatchLookup = new Map();
                refreshPersonalizedPdfsUI();
                return;
            }
            try {
                const res = await fetch(`/api/send-emails/generated-pdf-batches/${encodeURIComponent(cleanFolder)}/files`);
                const data = await res.json();
                if (res.ok && data.success) {
                    selectedBatchFiles = Array.isArray(data.files) ? data.files : [];
                    selectedBatchLookup = buildBatchLookup(selectedBatchFiles);
                } else {
                    selectedBatchFiles = [];
                    selectedBatchLookup = new Map();
                }
            } catch (_e) {
                selectedBatchFiles = [];
                selectedBatchLookup = new Map();
            }
            refreshPersonalizedPdfsUI();
            updateLivePreview();
        }

        async function loadGeneratedPdfBatches(autoSelectBest) {
            if (!pdfBatchSelect) return;
            try {
                const res = await fetch('/api/send-emails/generated-pdf-batches');
                if (res.status === 404) {
                    availablePdfBatches = [];
                    if (!activeTransferInfo && !activeCampaignInfo && pdfsStatusPill && pdfBatchMatchSummary) {
                        pdfsStatusPill.textContent = 'Server restart needed';
                        pdfsStatusPill.className = 'cb-badge cb-badge-neutral';
                        pdfBatchMatchSummary.textContent = 'Restart python app.py to enable generated PDF batch discovery.';
                    }
                    return;
                }
                const data = await res.json();
                availablePdfBatches = (res.ok && data.success && Array.isArray(data.batches)) ? data.batches : [];

                const prevVal = pdfBatchSelect.value;
                pdfBatchSelect.innerHTML = '<option value="">None (do not attach personalized PDFs)</option>';
                availablePdfBatches.forEach((b) => {
                    const opt = document.createElement('option');
                    opt.value = b.folder;
                    opt.textContent = `${b.folder} — ${b.pdf_count} PDFs (${b.modified_at})`;
                    pdfBatchSelect.appendChild(opt);
                });

                if (activeTransferInfo || (activeCampaignInfo && Number(activeCampaignInfo.pdf_count || 0) > 0)) {
                    refreshPersonalizedPdfsUI();
                    return;
                }

                let targetFolder = '';
                if (activeCampaignInfo && activeCampaignInfo.pdf_batch_folder && availablePdfBatches.some((b) => b.folder === activeCampaignInfo.pdf_batch_folder)) {
                    targetFolder = activeCampaignInfo.pdf_batch_folder;
                } else if (prevVal && availablePdfBatches.some((b) => b.folder === prevVal)) {
                    targetFolder = prevVal;
                } else if (autoSelectBest && !activeCampaignInfo && availablePdfBatches.length > 0) {
                    targetFolder = availablePdfBatches[0].folder;
                }

                if (targetFolder) {
                    pdfBatchSelect.value = targetFolder;
                    await fetchBatchFiles(targetFolder);
                } else {
                    refreshPersonalizedPdfsUI();
                }
            } catch (_e) {
                refreshPersonalizedPdfsUI();
            }
        }

        function refreshPersonalizedPdfsUI() {
            if (!personalizedPdfsList || !pdfsStatusPill) return;

            if (activeTransferInfo) {
                const count = Number(activeTransferInfo.pdf_count || activeTransferInfo.total_rows || 0);
                pdfsStatusPill.textContent = `${count} PDFs Linked`;
                pdfsStatusPill.className = 'cb-badge cb-badge-success';
                if (pdfBatchPickerRow) pdfBatchPickerRow.hidden = true;
                if (pdfTransferBanner) {
                    pdfTransferBanner.hidden = false;
                    pdfTransferBanner.textContent = `${count} personalized Anschreiben PDFs transferred from Cover Letter Studio and auto-attached per recipient.`;
                }
                const sampleChips = (parsedDataRows || []).slice(0, 6).map((row, idx) => {
                    const matched = getMatchedPdfForRow(row, idx);
                    if (!matched) return '';
                    return `<div class="cb-pdf-chip"><span>${escapeHtml(matched.filename)}</span><a href="${escapeHtml(matched.previewUrl)}" target="_blank" rel="noopener noreferrer" class="cb-pdf-chip-preview">Preview &nearr;</a></div>`;
                }).filter(Boolean);
                const extra = Math.max(0, count - sampleChips.length);
                if (extra > 0) {
                    sampleChips.push(`<span class="cb-pdf-chip-more">+ ${extra} more personalized PDFs</span>`);
                }
                personalizedPdfsList.innerHTML = sampleChips.length > 0
                    ? sampleChips.join('')
                    : '<span class="cb-attachments-empty">Transfer PDFs ready.</span>';
                updateSummaryDashboard();
                return;
            }

            if (activeCampaignInfo && Number(activeCampaignInfo.pdf_count || 0) > 0) {
                const count = Number(activeCampaignInfo.pdf_count || 0);
                pdfsStatusPill.textContent = `${count} PDFs Safeguarded`;
                pdfsStatusPill.className = 'cb-badge cb-badge-success';
                if (pdfBatchPickerRow) pdfBatchPickerRow.hidden = true;
                if (pdfTransferBanner) {
                    pdfTransferBanner.hidden = false;
                    pdfTransferBanner.textContent = `${count} personalized Anschreiben PDFs permanently safeguarded in this saved campaign.`;
                }
                const sampleChips = (parsedDataRows || []).slice(0, 6).map((row, idx) => {
                    const matched = getMatchedPdfForRow(row, idx);
                    if (!matched) return '';
                    return `<div class="cb-pdf-chip"><span>${escapeHtml(matched.filename)}</span><a href="${escapeHtml(matched.previewUrl)}" target="_blank" rel="noopener noreferrer" class="cb-pdf-chip-preview">Preview &nearr;</a></div>`;
                }).filter(Boolean);
                const extra = Math.max(0, count - sampleChips.length);
                if (extra > 0) {
                    sampleChips.push(`<span class="cb-pdf-chip-more">+ ${extra} more personalized PDFs</span>`);
                }
                personalizedPdfsList.innerHTML = sampleChips.length > 0
                    ? sampleChips.join('')
                    : '<span class="cb-attachments-empty">Campaign PDFs safeguarded.</span>';
                updateSummaryDashboard();
                return;
            }

            if (pdfTransferBanner) pdfTransferBanner.hidden = true;
            if (pdfBatchPickerRow) pdfBatchPickerRow.hidden = false;

            const folder = pdfBatchSelect ? String(pdfBatchSelect.value || '').trim() : '';
            if (!folder || selectedBatchFiles.length === 0) {
                pdfsStatusPill.textContent = availablePdfBatches.length ? 'None selected' : 'No batches found';
                pdfsStatusPill.className = 'cb-badge cb-badge-neutral';
                if (pdfBatchMatchSummary) {
                    pdfBatchMatchSummary.textContent = availablePdfBatches.length
                        ? 'Select a generated PDF batch above to attach each company’s personalized Anschreiben.'
                        : 'Generate PDFs in Anschreiben Studio first if you want per-company cover letters attached.';
                }
                personalizedPdfsList.innerHTML = '<span class="cb-attachments-empty">No generated Anschreiben PDFs selected.</span>';
                updateSummaryDashboard();
                return;
            }

            const totalPdfs = selectedBatchFiles.length;
            let sampleMatched = 0;
            if (Array.isArray(parsedDataRows) && parsedDataRows.length > 0) {
                parsedDataRows.forEach((row, idx) => {
                    if (getMatchedPdfForRow(row, idx)) sampleMatched++;
                });
            }

            pdfsStatusPill.textContent = `${totalPdfs} PDFs Ready`;
            pdfsStatusPill.className = 'cb-badge cb-badge-success';
            if (pdfBatchMatchSummary) {
                pdfBatchMatchSummary.textContent = parsedDataRows.length > 0
                    ? `Matched ${sampleMatched}/${parsedDataRows.length} preview rows in "${folder}" (${totalPdfs} total PDFs in batch).`
                    : `${totalPdfs} generated PDFs ready in "${folder}". Each recipient will receive the PDF matching its company name.`;
            }

            const sampleToDisplay = [];
            if (Array.isArray(parsedDataRows) && parsedDataRows.length > 0) {
                for (let i = 0; i < parsedDataRows.length && sampleToDisplay.length < 6; i++) {
                    const matched = getMatchedPdfForRow(parsedDataRows[i], i);
                    if (matched) sampleToDisplay.push(matched);
                }
            }
            if (sampleToDisplay.length === 0) {
                selectedBatchFiles.slice(0, 6).forEach((fname) => {
                    sampleToDisplay.push({
                        filename: fname,
                        previewUrl: `/api/send-emails/preview-generated-pdf?folder=${encodeURIComponent(folder)}&filename=${encodeURIComponent(fname)}`,
                    });
                });
            }

            const chipsHtml = sampleToDisplay.map((item) => (
                `<div class="cb-pdf-chip"><span>${escapeHtml(item.filename)}</span><a href="${escapeHtml(item.previewUrl)}" target="_blank" rel="noopener noreferrer" class="cb-pdf-chip-preview">Preview &nearr;</a></div>`
            ));
            const remaining = Math.max(0, totalPdfs - sampleToDisplay.length);
            if (remaining > 0) {
                chipsHtml.push(`<span class="cb-pdf-chip-more">+ ${remaining} more PDFs</span>`);
            }
            personalizedPdfsList.innerHTML = chipsHtml.join('');
            updateSummaryDashboard();
        }

        if (pdfBatchSelect) {
            pdfBatchSelect.addEventListener('change', () => {
                fetchBatchFiles(pdfBatchSelect.value).catch(() => {});
            });
        }
        if (refreshPdfBatchesBtn) {
            refreshPdfBatchesBtn.addEventListener('click', () => {
                loadGeneratedPdfBatches(false).catch(() => {});
            });
        }

        function renderAttachmentsChips(files) {
            if (!attachmentsChipsList) return;
            attachmentsChipsList.innerHTML = '';

            if (files && files.length > 0) {
                files.forEach((file) => {
                    const chip = document.createElement('div');
                    chip.className = 'cb-attachment-chip';
                    chip.innerHTML = `
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
                        <span class="cb-attachment-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</span>
                        <span class="cb-attachment-size">(${formatFileSize(file.size)})</span>
                    `;
                    attachmentsChipsList.appendChild(chip);
                });
                return;
            }

            const savedAttachments = activeCampaignInfo && Array.isArray(activeCampaignInfo.attachments)
                ? activeCampaignInfo.attachments
                : [];
            if (savedAttachments.length > 0) {
                savedAttachments.forEach((att) => {
                    if (!att || !att.filename) return;
                    const chip = document.createElement('div');
                    chip.className = 'cb-attachment-chip';
                    const sizeHtml = att.size ? `<span class="cb-attachment-size">(${formatFileSize(att.size)})</span>` : '';
                    chip.innerHTML = `
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
                        <span class="cb-attachment-name" title="${escapeHtml(att.filename)}">${escapeHtml(att.filename)}</span>
                        ${sizeHtml}
                        <span class="cb-badge cb-badge-success">Saved</span>
                    `;
                    attachmentsChipsList.appendChild(chip);
                });
                return;
            }

            attachmentsChipsList.innerHTML = '<span class="cb-attachments-empty">No attachments added yet.</span>';
        }

        // One Document Mode Toggle
        if (oneDocumentToggle && oneDocumentFields) {
            oneDocumentToggle.addEventListener('change', () => {
                oneDocumentFields.hidden = !oneDocumentToggle.checked;
                saveSendFormState();
            });
        }

        if (oneDocumentBaseInput && oneDocumentBaseName) {
            oneDocumentBaseInput.addEventListener('change', () => {
                const files = oneDocumentBaseInput.files || [];
                if (files.length > 0) {
                    oneDocumentBaseName.textContent = files[0].name;
                } else {
                    oneDocumentBaseName.textContent = 'No file selected';
                }
            });
        }

        // --- STEP 3: SETTINGS & PRESETS ---
        if (pwToggleBtn && appPasswordInput) {
            pwToggleBtn.addEventListener('click', () => {
                const isPassword = appPasswordInput.type === 'password';
                appPasswordInput.type = isPassword ? 'text' : 'password';
                const eyeOpen = pwToggleBtn.querySelector('.eye-open');
                const eyeClosed = pwToggleBtn.querySelector('.eye-closed');
                if (eyeOpen && eyeClosed) {
                    eyeOpen.hidden = isPassword;
                    eyeClosed.hidden = !isPassword;
                }
            });
        }

        function applyDayPreset(presetKey) {
            const preset = DAY_PRESETS[presetKey];
            if (!preset) return;

            if (limitInput) limitInput.value = preset.limit;
            if (jitterMinInput) jitterMinInput.value = preset.jitter_min_seconds;
            if (jitterMaxInput) jitterMaxInput.value = preset.jitter_max_seconds;
            if (batchSizeInput) batchSizeInput.value = preset.batch_size;
            if (batchPauseInput) batchPauseInput.value = preset.batch_pause_minutes;

            if (dayPresetSelect) dayPresetSelect.value = presetKey;
            highlightActivePresetCard(presetKey);
            saveSendFormState();
        }

        function highlightActivePresetCard(presetKey) {
            const key = presetKey || dayPresetSelect?.value || '';
            document.querySelectorAll('.cb-preset-card').forEach(card => {
                if (card.getAttribute('data-preset') === key) {
                    card.classList.add('active');
                } else {
                    card.classList.remove('active');
                }
            });
        }

        document.querySelectorAll('.cb-preset-card').forEach(card => {
            card.addEventListener('click', () => {
                const presetKey = card.getAttribute('data-preset');
                applyDayPreset(presetKey);
            });
        });

        // --- STEP 4: REVIEW & VALIDATION ---
        function updateSummaryDashboard() {
            if (summarySender) {
                summarySender.textContent = senderEmailInput?.value.trim() || 'Not specified';
            }
            if (summaryRecipients) {
                const count = totalFileRows || 0;
                summaryRecipients.textContent = `${count} Recipients`;
            }
            if (summaryAttachments) {
                const uploadedAttCount = attachmentsInput?.files?.length || 0;
                const savedAttCount = Array.isArray(activeCampaignInfo?.attachments) ? activeCampaignInfo.attachments.length : 0;
                const attCount = uploadedAttCount > 0 ? uploadedAttCount : savedAttCount;
                const hasOneDoc = oneDocumentToggle?.checked;
                const personalPdfCount = activeTransferInfo
                    ? Number(activeTransferInfo.pdf_count || activeTransferInfo.total_rows || 0)
                    : (activeCampaignInfo && Number(activeCampaignInfo.pdf_count || 0) > 0)
                        ? Number(activeCampaignInfo.pdf_count || 0)
                        : (pdfBatchSelect?.value ? selectedBatchFiles.length : 0);
                const parts = [];
                if (personalPdfCount > 0) parts.push(`${personalPdfCount} Personalized PDFs`);
                if (attCount > 0) parts.push(`${attCount} ${attCount === 1 ? 'Attachment' : 'Attachments'}`);
                if (hasOneDoc) parts.push('One Document PDF');
                summaryAttachments.textContent = parts.length > 0 ? parts.join(' + ') : 'No attachments';
            }
            if (summaryDuration) {
                const count = totalFileRows || 0;
                const jMin = Number(jitterMinInput?.value) || 80;
                const jMax = Number(jitterMaxInput?.value) || 120;
                const avgJitter = (jMin + jMax) / 2;
                const bSize = Number(batchSizeInput?.value) || 20;
                const bPause = (Number(batchPauseInput?.value) || 25) * 60;

                const batches = bSize > 0 ? Math.floor(count / bSize) : 0;
                const totalSeconds = (count * avgJitter) + (batches * bPause);

                if (totalSeconds < 60) {
                    summaryDuration.textContent = `~ ${Math.round(totalSeconds)} seconds`;
                } else if (totalSeconds < 3600) {
                    summaryDuration.textContent = `~ ${Math.round(totalSeconds / 60)} minutes`;
                } else {
                    const hours = Math.floor(totalSeconds / 3600);
                    const minutes = Math.round((totalSeconds % 3600) / 60);
                    summaryDuration.textContent = `~ ${hours}h ${minutes}m`;
                }
            }
        }

        function validateStep4() {
            let isValid = true;

            // 1. Sender credentials
            const hasSender = Boolean(senderEmailInput?.value.trim() && appPasswordInput?.value.trim());
            updateCheckItem(checkSender, hasSender);
            if (!hasSender) isValid = false;

            // 2. Recipients
            const hasRecipients = Boolean(totalFileRows > 0 || transferIdInput?.value || campaignIdInput?.value);
            updateCheckItem(checkRecipients, hasRecipients);
            if (!hasRecipients) isValid = false;

            // 3. Subject
            const hasSubject = Boolean(subjectInput?.value.trim());
            updateCheckItem(checkSubject, hasSubject);
            if (!hasSubject) isValid = false;

            // 4. Body
            const hasBody = Boolean(bodyInput?.value.trim());
            updateCheckItem(checkBody, hasBody);
            if (!hasBody) isValid = false;

            // Confirmation checkbox
            const isConfirmed = Boolean(confirmCheckbox?.checked);
            if (sendBtn) {
                sendBtn.disabled = !(isValid && isConfirmed);
            }

            return isValid;
        }

        function updateCheckItem(itemEl, isOk) {
            if (!itemEl) return;
            if (isOk) {
                itemEl.className = 'cb-check-item success';
            } else {
                itemEl.className = 'cb-check-item error';
            }
        }

        if (confirmCheckbox) {
            confirmCheckbox.addEventListener('change', validateStep4);
        }

        // Test Email Sender
        if (sendTestBtn) {
            sendTestBtn.addEventListener('click', async () => {
                const senderEmail = senderEmailInput?.value.trim();
                const appPassword = appPasswordInput?.value.trim();
                const testRecipient = testRecipientInput?.value.trim() || senderEmail;
                const subject = subjectInput?.value.trim();
                const body = bodyInput?.value.trim();

                if (!senderEmail || !appPassword) {
                    showTestResult('Please enter sender email and Gmail App Password in Step 3 first.', false);
                    return;
                }
                if (!testRecipient) {
                    showTestResult('Please provide a test recipient email address.', false);
                    return;
                }

                sendTestBtn.disabled = true;
                if (testBtnSpinner) testBtnSpinner.hidden = false;
                if (testBtnText) testBtnText.textContent = 'Sending test email...';

                try {
                    const testFormData = new FormData();
                    if (campaignIdInput?.value) {
                        testFormData.append('campaign_id', campaignIdInput.value);
                    }
                    testFormData.append('sender_email', senderEmail);
                    testFormData.append('app_password', appPassword);
                    testFormData.append('test_recipient', testRecipient);
                    testFormData.append('subject_template', subject || 'JobScout Test Email');
                    testFormData.append('body_template', body || 'This is a test email.');
                    testFormData.append('full_name', fullNameInput?.value.trim() || '');

                    // Include attachments if present
                    if (attachmentsInput?.files) {
                        Array.from(attachmentsInput.files).forEach(f => {
                            testFormData.append('attachments', f);
                        });
                    }

                    const response = await fetch('/api/send-bulk/test-email', {
                        method: 'POST',
                        body: testFormData
                    });
                    const data = await response.json();

                    if (!response.ok || !data.success) {
                        throw new Error(data.message || 'Error sending test email');
                    }

                    showTestResult(data.message || 'Test email sent successfully!', true);
                } catch (testErr) {
                    showTestResult(testErr.message || 'Test email could not be sent.', false);
                } finally {
                    sendTestBtn.disabled = false;
                    if (testBtnSpinner) testBtnSpinner.hidden = true;
                    if (testBtnText) testBtnText.textContent = 'Send Test Email Now';
                }
            });
        }

        function showTestResult(msg, isSuccess) {
            if (!testResultMsg) return;
            testResultMsg.hidden = false;
            testResultMsg.className = `cb-test-status ${isSuccess ? 'success' : 'error'}`;
            testResultMsg.textContent = msg;
        }

        function showErrorNotification(msg) {
            if (!errorDiv) return;
            errorDiv.textContent = msg;
            errorDiv.hidden = false;
        }

        // --- DRAFT PERSISTENCE (SECURITY-SAFE) ---
        // Excludes app_password!
        function saveSendFormState() {
            const state = {
                full_name: fullNameInput?.value || '',
                sender_email: senderEmailInput?.value || '',
                recipient_column: recipientColumnInput?.value || '',
                limit: limitInput?.value || '',
                day_preset: dayPresetSelect?.value || '',
                jitter_min_seconds: jitterMinInput?.value || '',
                jitter_max_seconds: jitterMaxInput?.value || '',
                batch_size: batchSizeInput?.value || '',
                batch_pause_minutes: batchPauseInput?.value || '',
                one_document_enabled: oneDocumentToggle?.checked ? '1' : '',
                one_document_page: document.getElementById('send-emails-one_document_page')?.value || '',
                one_document_action: document.getElementById('send-emails-one_document_action')?.value || 'replace',
                subject_template: subjectInput?.value || '',
                body_template: bodyInput?.value || ''
            };
            try {
                localStorage.setItem(SEND_FORM_STATE_KEY, JSON.stringify(state));
                if (autosaveIndicator) {
                    autosaveIndicator.classList.add('saving');
                    setTimeout(() => autosaveIndicator.classList.remove('saving'), 800);
                }
            } catch (_e) {
                // Ignore localStorage errors
            }
        }

        function restoreSendFormState() {
            const raw = localStorage.getItem(SEND_FORM_STATE_KEY);
            if (!raw) return;

            try {
                const state = JSON.parse(raw);
                if (fullNameInput && !fullNameInput.value) fullNameInput.value = state.full_name || '';
                if (senderEmailInput && !senderEmailInput.value) senderEmailInput.value = state.sender_email || '';
                if (recipientColumnInput && !recipientColumnInput.value) recipientColumnInput.value = state.recipient_column || 'email';
                if (limitInput && !limitInput.value) limitInput.value = state.limit || '';
                if (dayPresetSelect && !dayPresetSelect.value) dayPresetSelect.value = state.day_preset || '';
                if (jitterMinInput && !jitterMinInput.value) jitterMinInput.value = state.jitter_min_seconds || '';
                if (jitterMaxInput && !jitterMaxInput.value) jitterMaxInput.value = state.jitter_max_seconds || '';
                if (batchSizeInput && !batchSizeInput.value) batchSizeInput.value = state.batch_size || '';
                if (batchPauseInput && !batchPauseInput.value) batchPauseInput.value = state.batch_pause_minutes || '';

                if (oneDocumentToggle) {
                    oneDocumentToggle.checked = Boolean(state.one_document_enabled);
                    if (oneDocumentFields) oneDocumentFields.hidden = !oneDocumentToggle.checked;
                }
                const pageInput = document.getElementById('send-emails-one_document_page');
                if (pageInput && !pageInput.value) pageInput.value = state.one_document_page || '1';
                const actionInput = document.getElementById('send-emails-one_document_action');
                if (actionInput && !actionInput.value) actionInput.value = state.one_document_action || 'replace';

                if (subjectInput && !subjectInput.value) subjectInput.value = state.subject_template || '';
                if (bodyInput && !bodyInput.value) bodyInput.value = state.body_template || '';

                highlightActivePresetCard(state.day_preset);
                updateCharCounters();
                updateLivePreview();
            } catch (_e) {
                // Ignore parse errors
            }
        }

        function bindAutoSaveEvents() {
            [fullNameInput, senderEmailInput, recipientColumnInput, limitInput, jitterMinInput, jitterMaxInput, batchSizeInput, batchPauseInput].forEach(el => {
                if (!el) return;
                el.addEventListener('input', saveSendFormState);
                el.addEventListener('change', saveSendFormState);
            });
        }

        // --- CAMPAIGN & TRANSFER URL LOADER ---
        async function loadCampaignOrTransferData() {
            const urlParams = new URLSearchParams(window.location.search);
            const transferId = (urlParams.get('transfer') || '').trim();
            const campaignId = (urlParams.get('campaign') || '').trim();

            if (!transferId && !campaignId) return;

            try {
                const query = transferId 
                    ? `?transfer=${encodeURIComponent(transferId)}`
                    : `?campaign=${encodeURIComponent(campaignId)}`;
                
                const response = await fetch(`/api/send-emails/campaigns${query}`);
                const data = await response.json();

                if (!response.ok || !data.success) {
                    if (data.transfer_error) showErrorNotification(data.transfer_error);
                    if (data.campaign_error) showErrorNotification(data.campaign_error);
                    return;
                }

                if (data.campaign_info) {
                    renderCampaignInfo(data.campaign_info, data.active_send_job);
                } else if (data.transfer_info) {
                    renderTransferInfo(data.transfer_info);
                }
            } catch (err) {
                showErrorNotification('Error loading campaign data: ' + err.message);
            }
        }

        function renderCampaignInfo(campaignInfo, activeSendJob) {
            activeCampaignInfo = campaignInfo || null;
            activeTransferInfo = null;
            if (campaignIdInput) campaignIdInput.value = campaignInfo.id || '';
            if (transferIdInput) transferIdInput.value = '';
            if (dataFileInput) dataFileInput.disabled = true;
            if (dataFileName) dataFileName.textContent = `${campaignInfo.total_rows} recipients loaded`;
            if (fileMetaSummary) fileMetaSummary.textContent = `Saved campaign: ${campaignInfo.name || campaignInfo.id}`;
            if (dropzonePrompt) dropzonePrompt.hidden = true;
            if (fileLoadedState) fileLoadedState.hidden = false;

            totalFileRows = campaignInfo.total_rows || 0;
            if (headerRecipientCount) headerRecipientCount.textContent = totalFileRows;

            const savedPdfCount = Number(campaignInfo.pdf_count || 0);
            const savedAttCount = Array.isArray(campaignInfo.attachments) ? campaignInfo.attachments.length : 0;
            const savedExtras = [];
            if (savedPdfCount > 0) savedExtras.push(`${savedPdfCount} Personalized PDFs`);
            if (savedAttCount > 0) savedExtras.push(`${savedAttCount} ${savedAttCount === 1 ? 'Attachment' : 'Attachments'}`);
            if (campaignInfo.has_app_password || campaignInfo.app_password) savedExtras.push('App Password');

            const html = `
                <div class="campaign-box-head">
                    <div>
                        <strong>Saved template loaded:</strong> ${escapeHtml(campaignInfo.name)}<br>
                        Progress: ${campaignInfo.sent_rows}/${campaignInfo.total_rows} sent, ${campaignInfo.remaining_rows} remaining.
                        ${savedExtras.length > 0 ? `<br>Safeguarded: ${escapeHtml(savedExtras.join(' · '))}` : ''}
                        ${campaignInfo.one_document?.enabled ? `<br>One Document Mode: ${campaignInfo.one_document.action === 'add' ? 'Add' : 'Replace'} on page ${campaignInfo.one_document.page || 1}${campaignInfo.one_document.base_filename ? ` (${escapeHtml(campaignInfo.one_document.base_filename)})` : ''}` : ''}
                    </div>
                </div>
            `;
            if (campaignBox) {
                campaignBox.innerHTML = html;
                campaignBox.hidden = false;
            }

            if (fullNameInput) fullNameInput.value = campaignInfo.full_name || '';
            if (senderEmailInput) senderEmailInput.value = campaignInfo.sender_email || '';
            if (appPasswordInput) appPasswordInput.value = campaignInfo.app_password || '';
            if (recipientColumnInput) recipientColumnInput.value = campaignInfo.recipient_column || 'email';
            if (subjectInput) subjectInput.value = campaignInfo.subject_template || '';
            if (bodyInput) bodyInput.value = campaignInfo.body_template || '';

            if (limitInput) {
                limitInput.value = campaignInfo.last_limit != null ? String(campaignInfo.last_limit) : '';
            }
            if (jitterMinInput) {
                jitterMinInput.value = Number(campaignInfo.jitter_min_seconds || 0) > 0 ? String(campaignInfo.jitter_min_seconds) : '';
            }
            if (jitterMaxInput) {
                jitterMaxInput.value = Number(campaignInfo.jitter_max_seconds || 0) > 0 ? String(campaignInfo.jitter_max_seconds) : '';
            }
            if (batchSizeInput) {
                batchSizeInput.value = campaignInfo.batch_size != null ? String(campaignInfo.batch_size) : '';
            }
            if (batchPauseInput) {
                const pauseSec = Number(campaignInfo.batch_pause_seconds || 0);
                batchPauseInput.value = pauseSec > 0 ? String(Math.round((pauseSec / 60) * 100) / 100) : '';
            }

            const oneDoc = campaignInfo.one_document || {};
            if (oneDocumentToggle) {
                oneDocumentToggle.checked = Boolean(oneDoc.enabled);
                if (oneDocumentFields) oneDocumentFields.hidden = !oneDocumentToggle.checked;
            }
            const oneDocPageInput = document.getElementById('send-emails-one_document_page');
            if (oneDocPageInput) oneDocPageInput.value = String(oneDoc.page || 1);
            const oneDocActionInput = document.getElementById('send-emails-one_document_action');
            if (oneDocActionInput) oneDocActionInput.value = oneDoc.action || 'replace';
            if (oneDocumentBaseName) {
                oneDocumentBaseName.textContent = oneDoc.has_base_document
                    ? `Saved: ${oneDoc.base_filename || 'Base PDF'}`
                    : 'No file selected';
            }

            if (campaignInfo.preview && campaignInfo.preview.length > 0) {
                parsedDataRows = campaignInfo.preview.map(p => ({
                    ...(p.context || {}),
                    raw_row_index: p.raw_row_index,
                    has_pdf: Boolean(p.has_pdf),
                    recipient: p.recipient,
                    email: p.recipient,
                    company: p.company,
                    filename: p.has_pdf ? (p.filename || '') : ''
                }));
                const extraCols = Array.isArray(campaignInfo.columns) && campaignInfo.columns.length > 0
                    ? campaignInfo.columns
                    : Object.keys(parsedDataRows[0] || {}).filter(k => k !== 'raw_row_index' && k !== 'has_pdf');
                detectedColumns = extraCols;
                renderDynamicVariablePills(detectedColumns);
                populateSampleRowSelector(parsedDataRows);
                const tableCols = savedPdfCount > 0 ? ['email', 'company', 'filename'] : ['email', 'company'];
                renderPreviewTable(tableCols, parsedDataRows);
            }

            renderAttachmentsChips(Array.from(attachmentsInput?.files || []));
            updateCharCounters();
            refreshPersonalizedPdfsUI();
            updateLivePreview();
            updateSummaryDashboard();
            validateStep4();
            saveSendFormState();

            if (activeSendJob && activeSendJob.job_id) {
                attachToSendJob(activeSendJob.job_id);
            }
        }

        function renderTransferInfo(transferInfo) {
            activeTransferInfo = transferInfo || null;
            activeCampaignInfo = null;
            if (transferIdInput) transferIdInput.value = transferInfo.id || '';
            if (dataFileInput) dataFileInput.disabled = true;
            if (dataFileName) dataFileName.textContent = `${transferInfo.total_rows} recipients loaded from cover letters`;
            if (fileMetaSummary) fileMetaSummary.textContent = `${transferInfo.total_rows} recipients with personalized cover letter PDFs`;
            if (dropzonePrompt) dropzonePrompt.hidden = true;
            if (fileLoadedState) fileLoadedState.hidden = false;

            totalFileRows = transferInfo.total_rows || 0;
            if (headerRecipientCount) headerRecipientCount.textContent = totalFileRows;

            const html = `
                <div>
                    <strong>Cover letter transfer loaded:</strong> ${transferInfo.total_rows} recipients with attached PDF documents.
                </div>
            `;
            if (transferBox) {
                transferBox.innerHTML = html;
                transferBox.hidden = false;
            }

            if (fullNameInput && transferInfo.full_name) fullNameInput.value = transferInfo.full_name;
            if (senderEmailInput && transferInfo.sender_email) senderEmailInput.value = transferInfo.sender_email;
            if (subjectInput && transferInfo.email_subject_template) subjectInput.value = transferInfo.email_subject_template;
            if (bodyInput && transferInfo.email_body_template) bodyInput.value = transferInfo.email_body_template;

            if (transferInfo.preview && transferInfo.preview.length > 0) {
                parsedDataRows = transferInfo.preview.map(p => ({
                    ...(p.context || {}),
                    recipient: p.recipient,
                    email: p.recipient,
                    company: p.company || p.context?.company || p.context?.Unternehmen || 'N/A',
                    filename: p.filename
                }));
                const extraCols = Array.isArray(transferInfo.columns) && transferInfo.columns.length > 0
                    ? transferInfo.columns
                    : Object.keys(parsedDataRows[0] || {});
                detectedColumns = extraCols;
                renderDynamicVariablePills(detectedColumns);
                populateSampleRowSelector(parsedDataRows);
                renderPreviewTable(['email', 'company', 'filename'], parsedDataRows);
            }

            updateCharCounters();
            refreshPersonalizedPdfsUI();
            updateLivePreview();
            saveSendFormState();
            goToStep(2);
        }

        // --- SUBMISSION & SEND PROGRESS ---
        function setSendingUiActive() {
            if (sendBtn) {
                sendBtn.disabled = true;
                sendBtn.textContent = 'Sending in progress...';
            }
            if (saveTemplateBtn) saveTemplateBtn.disabled = true;
            if (stopSendBtn) {
                stopSendBtn.style.display = 'inline-flex';
                stopSendBtn.disabled = false;
                stopSendBtn.textContent = 'Save and stop';
            }
            if (sendProgressDock) sendProgressDock.classList.add('visible');
            if (sendProgressStatusText) sendProgressStatusText.textContent = 'Sending active';
        }

        function resetSendingUi() {
            if (sendBtn) {
                sendBtn.disabled = false;
                sendBtn.textContent = 'Launch Bulk Send Now';
            }
            if (saveTemplateBtn) saveTemplateBtn.disabled = false;
            if (stopSendBtn) {
                stopSendBtn.style.display = 'none';
                stopSendBtn.disabled = false;
            }
            if (sendProgressStatusText) sendProgressStatusText.textContent = 'Completed';
        }

        async function saveTemplateToDashboard() {
            if (!saveTemplateBtn) return;
            if (resultDiv) resultDiv.style.display = 'none';
            saveTemplateBtn.disabled = true;
            const prevLabel = saveTemplateBtn.innerHTML;
            saveTemplateBtn.innerHTML = '<span>Saving template...</span>';

            try {
                const formData = new FormData(form);
                const response = await fetch('/api/campaign/save', {
                    method: 'POST',
                    body: formData
                });
                const data = await response.json();
                if (!response.ok || !data.success) {
                    throw new Error(data.message || 'Template could not be saved');
                }

                if (data.campaign_id && campaignIdInput) {
                    campaignIdInput.value = data.campaign_id;
                    if (transferIdInput) transferIdInput.value = '';
                    const currentUrl = new URL(window.location.href);
                    currentUrl.searchParams.set('campaign', data.campaign_id);
                    currentUrl.searchParams.delete('transfer');
                    window.history.replaceState({}, '', currentUrl.toString());
                    try {
                        await loadCampaignOrTransferData();
                    } catch (_reloadErr) {
                        // Save succeeded; avoid overwriting success banner if UI reload fails.
                    }
                }

                saveSendFormState();
                if (resultDiv) {
                    resultDiv.className = 'cb-alert result success';
                    resultDiv.textContent = data.message || 'Template saved to dashboard successfully.';
                    resultDiv.style.display = 'block';
                }
            } catch (err) {
                if (resultDiv) {
                    resultDiv.className = 'cb-alert result error';
                    resultDiv.textContent = err.message || 'Template could not be saved.';
                    resultDiv.style.display = 'block';
                }
            } finally {
                saveTemplateBtn.disabled = false;
                saveTemplateBtn.innerHTML = prevLabel;
            }
        }

        function attachToSendJob(jobId) {
            activeSendJobId = String(jobId || '').trim();
            if (!activeSendJobId) return;

            setSendingUiActive();
            if (sendJobPoll) clearInterval(sendJobPoll);

            sendJobPoll = setInterval(async () => {
                try {
                    await pollSendJobStatus();
                } catch (err) {
                    if (sendJobPoll) {
                        clearInterval(sendJobPoll);
                        sendJobPoll = null;
                    }
                    resetSendingUi();
                    if (resultDiv) {
                        resultDiv.className = 'cb-alert result error';
                        resultDiv.textContent = err.message || 'Could not update send progress.';
                        resultDiv.style.display = 'block';
                    }
                }
            }, 1500);
        }

        async function pollSendJobStatus() {
            if (!activeSendJobId) return;

            const response = await fetch(`/api/send-bulk/status/${activeSendJobId}`);
            const data = await response.json();
            if (!response.ok || !data.success) {
                throw new Error(data.message || 'Could not load send status');
            }

            const job = data.job || {};
            updateSendProgress(job);

            if (job.campaign_id && campaignIdInput) {
                campaignIdInput.value = job.campaign_id;
            }

            if (job.status === 'completed' || job.status === 'failed') {
                if (sendJobPoll) {
                    clearInterval(sendJobPoll);
                    sendJobPoll = null;
                }
                activeSendJobId = '';
                resetSendingUi();
                if (resultDiv) {
                    resultDiv.className = `cb-alert result ${job.success ? 'success' : 'error'}`;
                    resultDiv.textContent = job.message || 'Campaign finished.';
                    resultDiv.style.display = 'block';
                }
            }
        }

        function updateSendProgress(job) {
            const total = Number(job.total || 0);
            const processed = Number(job.processed || 0);
            const sentSuccess = Number(job.sent_success || 0);
            const percent = Math.max(0, Math.min(100, Number(job.percent || 0)));
            const stageMessage = (job.message || '').trim();
            const remainingSeconds = Number(job.estimated_remaining_seconds);

            function formatEta(seconds) {
                if (!Number.isFinite(seconds) || seconds < 0) return '';
                if (seconds < 60) return `${Math.round(seconds)}s`;
                const hours = Math.floor(seconds / 3600);
                const minutes = Math.floor((seconds % 3600) / 60);
                const secs = Math.round(seconds % 60);
                if (hours > 0) return `${hours}h ${minutes}m`;
                if (minutes > 0) return `${minutes}m ${secs}s`;
                return `${secs}s`;
            }

            if (sendProgressDock) sendProgressDock.classList.add('visible');
            if (sendProgressFill) sendProgressFill.style.width = `${percent}%`;

            const etaText = total > processed && Number.isFinite(remainingSeconds)
                ? ` | ETA ${formatEta(remainingSeconds)}`
                : '';
            const base = `Sent ${sentSuccess}/${total} | Processed ${processed}/${total} | ${percent.toFixed(1)}%${etaText}`;
            if (sendProgressText) {
                sendProgressText.textContent = stageMessage ? `${base} | ${stageMessage}` : base;
            }
        }

        // Optional Reacher Email Verification Pre-Flight
        window.__cbInvalidEmails = [];
        const verifyEmailsBtn = document.getElementById('cb-verify-emails-btn');
        const verifySummaryEl = document.getElementById('cb-verify-summary');
        const verifyListEl = document.getElementById('cb-verify-list');
        if (verifyEmailsBtn) {
            verifyEmailsBtn.addEventListener('click', async () => {
                verifyEmailsBtn.disabled = true;
                if (verifySummaryEl) verifySummaryEl.textContent = 'Checking recipients...';
                try {
                    const recCol = recipientColumnInput?.value || 'email';
                    let resp;
                    if (dataFileInput?.files?.[0]) {
                        const fd = new FormData();
                        fd.append('data_file', dataFileInput.files[0]);
                        fd.append('recipient_column', recCol);
                        resp = await fetch('/api/send-bulk/verify-emails', { method: 'POST', body: fd });
                    } else {
                        const emails = (previewRowsData || []).map(r => r[recCol] || r.email || r.recipient || '').filter(Boolean);
                        resp = await fetch('/api/send-bulk/verify-emails', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ emails }),
                        });
                    }
                    const data = await resp.json();
                    if (!resp.ok || !data.success) {
                        throw new Error(data.message || 'Verification failed');
                    }
                    const s = data.summary || {};
                    const invalidList = Object.values(data.results || {}).filter(r => r.status === 'invalid').map(r => r.email);
                    window.__cbInvalidEmails = invalidList;
                    if (verifySummaryEl) {
                        verifySummaryEl.textContent = data.enabled
                            ? `Safe: ${s.safe || 0} | Risky: ${s.risky || 0} | Invalid: ${s.invalid || 0} | Unknown: ${s.unknown || 0}`
                            : `Verification disabled (all ${data.total || 0} marked unknown). Sending is not blocked.`;
                    }
                    if (verifyListEl) {
                        verifyListEl.innerHTML = Object.values(data.results || {}).slice(0, 50).map(r => {
                            const safeEmail = String(r.email || '').replace(/[<>&"]/g, '');
                            const safeStatus = String(r.status || 'unknown').replace(/[<>&"]/g, '');
                            return `<div><code>${safeEmail}</code> — <strong>${safeStatus}</strong></div>`;
                        }).join('');
                    }
                } catch (err) {
                    if (verifySummaryEl) verifySummaryEl.textContent = `Verification unavailable: ${err.message}. Sending is not blocked.`;
                } finally {
                    verifyEmailsBtn.disabled = false;
                }
            });
        }

        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (!validateStep4()) {
                showErrorNotification('Please review all required fields in the previous steps.');
                return;
            }

            setSendingUiActive();
            if (resultDiv) resultDiv.style.display = 'none';
            if (sendProgressText) sendProgressText.textContent = 'Starting campaign job...';
            if (sendProgressFill) sendProgressFill.style.width = '0%';

            try {
                const formData = new FormData(form);
                const excludeInvalidCheckbox = document.getElementById('cb-exclude-invalid-emails');
                if (excludeInvalidCheckbox && excludeInvalidCheckbox.checked && window.__cbInvalidEmails && window.__cbInvalidEmails.length) {
                    formData.set('excluded_emails', JSON.stringify(window.__cbInvalidEmails));
                }
                const response = await fetch('/api/send-bulk/start', {
                    method: 'POST',
                    body: formData
                });
                const data = await response.json();

                if (!response.ok || !data.success || !data.job_id) {
                    throw new Error(data.message || 'Could not start campaign job');
                }

                attachToSendJob(data.job_id);
                saveSendFormState();
                await pollSendJobStatus();
            } catch (err) {
                if (resultDiv) {
                    resultDiv.className = 'cb-alert result error';
                    resultDiv.textContent = err.message || 'Network error. Please try again.';
                    resultDiv.style.display = 'block';
                }
                resetSendingUi();
            }
        });

        if (stopSendBtn) {
            stopSendBtn.addEventListener('click', async () => {
                if (!activeSendJobId) return;
                stopSendBtn.disabled = true;
                stopSendBtn.textContent = 'Stopping...';

                try {
                    const response = await fetch(`/api/send-bulk/stop/${activeSendJobId}`, {
                        method: 'POST'
                    });
                    const data = await response.json();
                    if (!response.ok || !data.success) {
                        throw new Error(data.message || 'Could not request stop');
                    }
                } catch (stopErr) {
                    stopSendBtn.disabled = false;
                    stopSendBtn.textContent = 'Save and stop';
                    if (resultDiv) {
                        resultDiv.className = 'cb-alert result error';
                        resultDiv.textContent = stopErr.message || 'Could not request stop.';
                        resultDiv.style.display = 'block';
                    }
                }
            });
        }

        if (saveTemplateBtn) {
            saveTemplateBtn.addEventListener('click', () => {
                saveTemplateToDashboard().catch(() => {});
            });
        }

        function consumeTransientResult() {
            const raw = sessionStorage.getItem(SEND_RESULT_FLASH_KEY);
            if (!raw) return;
            sessionStorage.removeItem(SEND_RESULT_FLASH_KEY);

            try {
                const payload = JSON.parse(raw);
                if (!payload || !payload.message || !resultDiv) return;
                resultDiv.className = `cb-alert result ${payload.level === 'error' ? 'error' : 'success'}`;
                resultDiv.textContent = payload.message;
                resultDiv.style.display = 'block';
            } catch (_e) {
                // Ignore transient flash parse errors
            }
        }

        return {
            show() {
                consumeTransientResult();
                restoreSendFormState();
                bindAutoSaveEvents();
                goToStep(1);
                loadCampaignOrTransferData()
                    .then(() => loadGeneratedPdfBatches(true))
                    .catch(() => loadGeneratedPdfBatches(true).catch(() => {}));
            },
            hide() {
                if (sendJobPoll) {
                    clearInterval(sendJobPoll);
                    sendJobPoll = null;
                }
            }
        };
    };

    window.SPASections = sections;
})();
