/** @odoo-module **/
import {createDraftBackupQueue} from "./draft_backup.js?v=1";
const DRAFT_KEY = "nolte-stundenbericht-drafts-v1";
const SYNCED_STATE_KEY = "nolte-stundenbericht-sync-complete-v1";
const taskOptionLabel = assignment => `${assignment.customerName || "Ohne Kundenzuordnung"} · ${assignment.name || "Einsatzauftrag"}`;
const uuid = () => window.nolteUuid();
let draftOwner = null;
const allDrafts = () => { try { const value=JSON.parse(localStorage.getItem(DRAFT_KEY) || "[]"); return Array.isArray(value) ? value : []; } catch { return []; } };
const belongsToOwner = draft => draftOwner !== null && String(draft.employeeId) === String(draftOwner);
const drafts = () => allDrafts().filter(belongsToOwner);
const storeDrafts = value => localStorage.setItem(DRAFT_KEY, JSON.stringify([...allDrafts().filter(item => !belongsToOwner(item)), ...value]));
const rpc = (url, params, options={}) => fetch(url, {
    signal: options.signal,
    method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({jsonrpc: "2.0", method: "call", params, id: Date.now()}),
}).then(response => response.json()).then(response => {
    if (response.error) throw Error(response.error.data?.message || response.error.message);
    return response.result;
});

document.addEventListener("DOMContentLoaded", () => {
    const app = document.querySelector("#nolte-stundenbericht-mobile");
    if (!app) return;
    const form = app.querySelector("[data-report-form]");
    // A focused number input can change on a laptop's wheel/trackpad gesture.
    // Release focus before subsequent gestures scroll the page normally.
    app.addEventListener("wheel", event => {
        const input = event.target.closest?.(".ns-kilometer-input");
        if (input && input === document.activeElement) {
            event.preventDefault();
            input.blur();
        }
    }, {capture: true, passive: false});

    const entryParams = new URLSearchParams(window.location.search);
    const entryTaskId = /^\d+$/.test(entryParams.get("task_id") || "") ? entryParams.get("task_id") : null;
    const entryReportId = /^\d+$/.test(entryParams.get("report_id") || "") ? entryParams.get("report_id") : null;
    const taskBackLink = app.querySelector("[data-task-back-link]");
    const updateTaskBackLink = taskId => {
        if (!taskBackLink) return;
        taskBackLink.classList.toggle("d-none", !taskId);
        taskBackLink.href = taskId ? `/odoo/project.task/${encodeURIComponent(taskId)}` : "#";
    };
    const message = app.querySelector("[data-message]");
    const customerEmailPanel = app.querySelector("[data-customer-email-panel]");
    const companyServiceEmail = app.querySelector("[data-company-service-email]");
    const customerEmailCompose = app.querySelector("[data-customer-email-compose]");
    const status = app.querySelector("[data-status]");
    const draftState = app.querySelector("[data-draft-state]");
    const confirmation = app.querySelector("[data-confirmation]");
    const canvas = app.querySelector("[data-signature]");
    const context = canvas.getContext("2d");
    const field = name => form.elements.namedItem(name);
    const workDescription = field("workDescription");
    const growWorkDescription = () => {
        if (workDescription.clientWidth && workDescription.scrollHeight > workDescription.clientHeight) {
            const borderHeight = workDescription.offsetHeight - workDescription.clientHeight;
            workDescription.style.height = `${workDescription.scrollHeight + borderHeight}px`;
        }
    };
    workDescription.addEventListener("input", growWorkDescription);
    if ("ResizeObserver" in window) {
        new ResizeObserver(() => requestAnimationFrame(growWorkDescription)).observe(workDescription);
    }
    const customerName = app.querySelector("[data-customer-name]");
    const customerCard = app.querySelector("[data-customer-card]");
    const manualCustomer = app.querySelector("[data-manual-customer]");
    const workTemplateSelect = app.querySelector("[data-work-template-select]");
    const workTemplateInsert = app.querySelector("[data-work-template-insert]");
    const workTemplateRefresh = app.querySelector("[data-work-template-refresh]");
    const workTemplatePreview = app.querySelector("[data-work-template-preview]");
    const workTemplateStatus = app.querySelector("[data-work-template-status]");
    const workTemplatesById = new Map();
    const showWorkTemplate = () => {
        const template = workTemplatesById.get(workTemplateSelect.value);
        workTemplateInsert.disabled = !template;
        workTemplatePreview.textContent = template?.body || "";
        workTemplatePreview.classList.toggle("d-none", !template);
    };
    const renderWorkTemplates = templates => {
        const selected = workTemplateSelect.value;
        workTemplatesById.clear();
        workTemplateSelect.replaceChildren();
        const empty = document.createElement("option");
        empty.value = "";
        empty.textContent = "Frei schreiben – ohne Vorlage";
        workTemplateSelect.append(empty);
        for (const template of templates) {
            workTemplatesById.set(String(template.id), template);
            const option = document.createElement("option");
            option.value = String(template.id);
            option.textContent = template.name;
            workTemplateSelect.append(option);
        }
        workTemplateSelect.value = workTemplatesById.has(selected) ? selected : "";
        workTemplateStatus.textContent = templates.length
            ? "Vorlage auswählen oder direkt frei schreiben. Vorhandener Text bleibt beim Einfügen erhalten."
            : "Noch keine zentralen Vorlagen hinterlegt. Du kannst weiterhin frei schreiben.";
        showWorkTemplate();
    };
    workTemplateSelect.addEventListener("change", showWorkTemplate);
    workTemplateRefresh.addEventListener("click", async () => {
        workTemplateRefresh.disabled = true;
        try {
            renderWorkTemplates(await rpc("/nolte_stundenbericht/api/v1/work-templates", {}));
        } catch {
            workTemplateStatus.textContent = "Vorlagen konnten nicht aktualisiert werden. Freies Schreiben bleibt möglich.";
        } finally {
            workTemplateRefresh.disabled = false;
        }
    });
    workTemplateInsert.addEventListener("click", () => {
        const template = workTemplatesById.get(workTemplateSelect.value);
        if (!template) return;
        const description = field("workDescription");
        const existing = description.value.trimEnd();
        description.value = existing ? `${existing}\n\n${template.body}` : template.body;
        description.dispatchEvent(new Event("input", {bubbles: true}));
        description.focus();
        workTemplateStatus.textContent = `Vorlage „${template.name}“ eingefügt. Du kannst den Text frei bearbeiten.`;
    });
    const dayDate = app.querySelector("[data-day-date]");
    const dayList = app.querySelector("[data-day-list]");
    const timeEmployee = app.querySelector("[data-time-employee]");
    let bootstrapData = null;
    let startNewReport = false;
    let restoringDraft = false;
    let report = null;
    let currentDraft = null;
    let syncCompleted = false;
    let syncInProgress = false;
    let contentRevision = 0;
    let persistedContentRevision = 0;
    let activeView = "home";
    const transferStatus = app.querySelector("[data-transfer-status]");
    const transferRetry = app.querySelector("[data-transfer-retry]");
    let drawing = false;
    let lastPoint = null;
    let hasSignature = false;
    let days = {};
    let employeeSchedules = {};
    // Einsatzweite Übernachtungssumme pro Mitarbeiter (nicht pro Tag).
    let employeeOvernights = {};
    let activeEmployeeId = "self";
    let ownEmployeeId = null;
    let employeeOptions = [];
    const assignmentsById = new Map();
    const say = (text, error = false) => { message.textContent = text; message.className = `alert ${error ? "alert-danger" : "alert-info"}`; };
    const updateCustomerEmailPanel = () => {
        if (!customerEmailPanel) return;
        const canSend = Boolean(report?.canSendCustomerEmail);
        customerEmailPanel.classList.toggle("d-none", !canSend);
        if (canSend) {
            companyServiceEmail.textContent = report.companyServiceEmail || "E-Mail-Adresse beim Unternehmen fehlt";
            customerEmailCompose.href = report.composeEmailUrl;
            if (report.customerPdfUrl) app.querySelector("[data-pdf-link]").href = report.customerPdfUrl;
        }
    };
    const online = () => { status.textContent = navigator.onLine ? "Online" : "Offline"; status.className = `badge ${navigator.onLine ? "text-bg-success" : "text-bg-secondary"}`; };
    const isQuarterHour = value => /^(?:[01]\d|2[0-3]):(?:00|15|30|45)$/.test(value || "");
    const validateTimeBlocks = () => {
        const allSchedules = {...employeeSchedules, [String(activeEmployeeId)]: days};
        for (const [employeeId, employeeDays] of Object.entries(allSchedules)) for (const [date, segments] of Object.entries(employeeDays || {})) {
            for (const segment of segments) {
                if (Boolean(segment.start) !== Boolean(segment.end)) {
                    say(`${date}: Bitte bei ${segmentLabel(segment.type)} Anfang und Ende vollständig auswählen.`, true);
                    return false;
                }
                if (segment.start && (!isQuarterHour(segment.start) || !isQuarterHour(segment.end))) {
                    say(`${date}: ${segmentLabel(segment.type)} muss im 15-Minuten-Raster erfasst werden.`, true);
                    return false;
                }
            }
        }
        return true;
    };
    const segmentLabel = type => ({outbound_travel: "Hinfahrt", return_travel: "Rückfahrt", work: "Arbeitszeit", break: "Pause"}[type] || type);
    const duration = segment => {
        if (!segment?.start || !segment?.end) return 0;
        const [sh, sm] = segment.start.split(":").map(Number), [eh, em] = segment.end.split(":").map(Number);
        let minutes = eh * 60 + em - sh * 60 - sm;
        return minutes < 0 ? minutes + 1440 : minutes;
    };
    const showDuration = value => `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")} h`;
    const addClockMinutes = (value, minutes) => {
        if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value || "")) return "";
        const [hour, minute] = value.split(":").map(Number);
        const total = (hour * 60 + minute + minutes) % 1440;
        return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
    };
    const newSegment = type => ({segmentUuid: uuid(), type, start: "", end: "", kilometers: 0, internalOnly: false});
    const saveActiveSchedule = () => { employeeSchedules[String(activeEmployeeId)] = days; };
    const switchEmployee = (employeeId, date) => {
        saveActiveSchedule();
        activeEmployeeId = String(employeeId);
        days = employeeSchedules[activeEmployeeId] || {};
        employeeSchedules[activeEmployeeId] = days;
        employeeOvernights[activeEmployeeId] ??= 0;
        if (!Object.keys(days).length) days[dayDate.value || field("serviceDate").value] = [];
        dayDate.value = date || Object.keys(days).sort()[0] || field("serviceDate").value;
        renderDays();
        renderEmployeeOvernight();
        scheduleAutoSave();
    };
    let timePicker = null;
    const closeTimePicker = () => { timePicker?.remove(); timePicker = null; };
    const timeButton = (date, segment, key, label, defaultTime = "") => {
        const button = document.createElement("button");
        button.type = "button"; button.className = "ns-time-input form-control text-start"; button.textContent = segment[key] || "--:--";
        button.setAttribute("aria-label", label);
        button.onclick = () => {
            closeTimePicker();
            let [hour, minute] = (segment[key] || defaultTime || (key === "start" ? "08:00" : "16:00")).split(":");
            const picker = document.createElement("div"); picker.className = "ns-time-picker";
            picker.innerHTML = `<header><strong>${label}</strong><button type="button" data-clear="">Leeren</button></header><div class="ns-time-columns"><div>${Array.from({length:24}, (_, i) => String(i).padStart(2, "0")).map(value => `<button type="button" data-hour="${value}" class="${value === hour ? "selected" : ""}">${value}</button>`).join("")}</div><span>:</span><div>${["00", "15", "30", "45"].map(value => `<button type="button" data-minute="${value}" class="${value === minute ? "selected" : ""}">${value}</button>`).join("")}</div></div>`;
            document.body.append(picker);
            const rect = button.getBoundingClientRect();
            picker.style.left = `${Math.max(12, Math.min(rect.left, window.innerWidth - picker.offsetWidth - 12))}px`;
            picker.style.top = `${Math.max(12, Math.min(rect.bottom + 5, window.innerHeight - picker.offsetHeight - 12))}px`;
            picker.querySelector("[data-hour].selected")?.scrollIntoView({block:"center"});
            picker.onclick = event => {
                const hourButton = event.target.closest("[data-hour]"); const minuteButton = event.target.closest("[data-minute]");
                if (event.target.closest("[data-clear]")) { segment[key] = ""; closeTimePicker(); renderDays(); scheduleAutoSave(); return; }
                if (hourButton) { hour = hourButton.dataset.hour; picker.querySelectorAll("[data-hour]").forEach(item => item.classList.toggle("selected", item === hourButton)); }
                if (minuteButton) {
                    segment[key] = `${hour}:${minuteButton.dataset.minute}`;
                    closeTimePicker(); renderDays(); scheduleAutoSave();
                }
            };
            timePicker = picker;
        };
        return button;
    };
    document.addEventListener("pointerdown", event => { if (timePicker && !timePicker.contains(event.target) && !event.target.closest(".ns-time-input")) closeTimePicker(); });
    const segmentRow = (date, segment) => {
        const row = document.createElement("div"); row.className = "ns-segment-row border rounded p-2 mb-2 bg-light";
        const header = document.createElement("div"); header.className = "d-flex justify-content-between align-items-center mb-2";
        const title = document.createElement("strong"); title.textContent = segmentLabel(segment.type); header.append(title);
        const remove = document.createElement("button"); remove.type = "button"; remove.className = "btn btn-sm btn-outline-danger"; remove.textContent = "Entfernen";
        remove.onclick = () => { days[date] = days[date].filter(item => item.segmentUuid !== segment.segmentUuid); renderDays(); scheduleAutoSave(); };
        header.append(remove); row.append(header);
        const grid = document.createElement("div"); grid.className = "row g-2 align-items-end";
        const workEnd = [...(days[date] || [])].reverse().find(item => item.type === "work" && item.end)?.end || "";
        const startDefault = segment.type === "return_travel" ? workEnd : "";
        const start = document.createElement("div"); start.className = "col-6 col-md-3"; start.innerHTML = "<label class=\"form-label small mb-1\">von</label>"; start.append(timeButton(date, segment, "start", `${segmentLabel(segment.type)} – Startzeit`, startDefault));
        const endDefault = segment.type.includes("travel") ? (addClockMinutes(segment.start, 120) || "10:00") : "";
        const end = document.createElement("div"); end.className = "col-6 col-md-3"; end.innerHTML = "<label class=\"form-label small mb-1\">bis</label>"; end.append(timeButton(date, segment, "end", `${segmentLabel(segment.type)} – Endzeit`, endDefault));
        grid.append(start, end);
        if (segment.type.includes("travel")) {
            const km = document.createElement("div"); km.className = "col-12 col-md-3"; km.innerHTML = "<label class=\"form-label small mb-1\">Kilometer</label>";
            const input = document.createElement("input"); input.className = "form-control ns-kilometer-input"; input.type = "number"; input.min = "0"; input.step = "0.1"; input.inputMode = "decimal"; input.value = segment.kilometers || ""; input.oninput = () => { segment.kilometers = Number(input.value || 0); renderTimeTable(); scheduleAutoSave(); }; km.append(input); grid.append(km);
        }
        const total = document.createElement("div"); total.className = "col-12 col-md-3 small text-muted"; total.textContent = segment.start && segment.end ? `Dauer: ${showDuration(duration(segment))}` : "Zeit auswählen"; grid.append(total);
        row.append(grid); return row;
    };
    const renderTimeTable = () => {
        const body = app.querySelector("[data-time-table-body]");
        if (!body) return;
        body.replaceChildren();
        const footer = app.querySelector("[data-time-table-totals]");
        footer.replaceChildren();
        const allSchedules = {...employeeSchedules, [String(activeEmployeeId)]: days};
        const employeeName = employeeId => employeeOptions.find(item => String(item.id) === String(employeeId))?.name || "–";
        const entries = Object.entries(allSchedules).flatMap(([employeeId, employeeDays]) => Object.keys(employeeDays || {}).map(date => ({employeeId, date, segments: employeeDays[date] || []})))
            .sort((a, b) => a.date.localeCompare(b.date) || employeeName(a.employeeId).localeCompare(employeeName(b.employeeId), "de"));
        if (!entries.length) {
            const row = document.createElement("tr");
            const cell = document.createElement("td");
            cell.colSpan = 9;
            cell.className = "text-muted";
            cell.textContent = "Noch keine Zeiten erfasst.";
            row.append(cell);
            body.append(row);
            return;
        }
        const types = ["outbound_travel", "work", "break", "return_travel"];
        const totals = {minutes: [0, 0, 0, 0], outboundKm: 0, returnKm: 0};
        const kilometersText = value => Number(value).toLocaleString("de-DE", {maximumFractionDigits: 1});
        const appendCell = (row, text, className = "") => {
            const cell = document.createElement("td");
            cell.textContent = text;
            cell.className = className;
            row.append(cell);
            return cell;
        };
        entries.forEach(({employeeId, date, segments}) => {
            const row = document.createElement("tr");
            const dateLabel = new Date(`${date}T00:00:00`).toLocaleDateString("de-DE", {day: "2-digit", month: "2-digit", year: "numeric"});
            const dateCell = appendCell(row, dateLabel);
            if (employeeOptions.some(employee => String(employee.id) === employeeId)) {
                const edit = document.createElement("button");
                edit.type = "button";
                edit.className = "btn btn-link p-0 border-0 text-start";
                edit.textContent = dateLabel;
                edit.setAttribute("aria-label", `Zeiten bearbeiten: ${employeeName(employeeId)}, ${dateLabel}`);
                dateCell.replaceChildren(edit);
                row.style.cursor = "pointer";
                row.onclick = () => {
                    timeEmployee.value = employeeId;
                    switchEmployee(employeeId, date);
                    const day = dayList.querySelector("details[open]");
                    day?.querySelector("summary")?.focus({preventScroll: true});
                    day?.scrollIntoView({block: "center"});
                };
            }
            appendCell(row, employeeName(employeeId));
            const grouped = types.map(type => segments.filter(segment => segment.type === type));
            grouped.forEach((items, index) => {
                const minutes = items.reduce((sum, item) => sum + duration(item), 0);
                totals.minutes[index] += minutes;
                const cell = appendCell(row, "");
                const ranges = items.filter(item => item.start || item.end);
                if (!ranges.length) { cell.textContent = "–"; return; }
                ranges.forEach(item => {
                    const range = document.createElement("div");
                    range.textContent = `${item.start || "–"}–${item.end || "–"}`;
                    cell.append(range);
                });
                const subtotal = document.createElement("small");
                subtotal.className = "d-block text-muted";
                subtotal.textContent = showDuration(minutes);
                cell.append(subtotal);
            });
            const outboundKm = grouped[0].reduce((sum, item) => sum + Number(item.kilometers || 0), 0);
            const returnKm = grouped[3].reduce((sum, item) => sum + Number(item.kilometers || 0), 0);
            totals.outboundKm += outboundKm;
            totals.returnKm += returnKm;
            [outboundKm, returnKm, outboundKm + returnKm].forEach(value => appendCell(row, value ? kilometersText(value) : "–", "text-end"));
            body.append(row);
        });
        const totalRow = document.createElement("tr");
        appendCell(totalRow, "Gesamtsumme").colSpan = 2;
        totals.minutes.forEach(value => appendCell(totalRow, showDuration(value)));
        [totals.outboundKm, totals.returnKm, totals.outboundKm + totals.returnKm].forEach(value => appendCell(totalRow, kilometersText(value), "text-end"));
        footer.append(totalRow);
    };
    if (!field("serviceDate").value) field("serviceDate").value = new Date().toISOString().slice(0, 10);
    if (!dayDate.value) dayDate.value = field("serviceDate").value;
    online();
    window.addEventListener("online", online);
    window.addEventListener("offline", online);
    document.head.insertAdjacentHTML("beforeend", '<link rel="manifest" href="/nolte_stundenbericht/manifest.webmanifest">');
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/nolte_stundenbericht/service-worker.js?v=61", {scope: "/"}).catch(() => null);
    const boot = rpc("/nolte_stundenbericht/api/v1/bootstrap", entryTaskId ? {task_id: entryTaskId} : {}).catch(error => {
        let cached;
        try { cached=JSON.parse(localStorage.getItem("nolte-stundenbericht-bootstrap-v1") || "null"); } catch {}
        if (cached?.employee && (!navigator.onLine || error instanceof TypeError)) return cached;
        throw error;
    }).then(data => {
        draftOwner = data.employee.id;
        try { localStorage.setItem("nolte-stundenbericht-bootstrap-v1", JSON.stringify(data)); } catch {}
        bootstrapData = data;
        renderWorkTemplates(data.workTemplates || []);
        const countryField = field("countryRateKey");
        const selectedCountry = countryField.value || "DE";
        if (data.countries?.length) {
            countryField.replaceChildren(...data.countries.map(country => {
                const option = document.createElement("option");
                option.value = country.code;
                option.textContent = country.name;
                return option;
            }));
        }
        if (![...countryField.options].some(option => option.value === selectedCountry)) {
            const option = document.createElement("option");
            option.value = selectedCountry; option.textContent = `${selectedCountry} (gespeichertes Einsatzland)`;
            countryField.append(option);
        }
        countryField.value = selectedCountry;
        const initialOvernights = employeeOvernights[activeEmployeeId] || 0;
        ownEmployeeId = String(data.employee.id);
        activeEmployeeId = ownEmployeeId;
        employeeOvernights[activeEmployeeId] ??= initialOvernights;
        delete employeeOvernights.self;
        employeeOptions = data.employees?.length ? data.employees : [data.employee];
        employeeSchedules[activeEmployeeId] = days;
        timeEmployee.replaceChildren();
        employeeOptions.forEach(employee => {
            const option = document.createElement("option"); option.value = employee.id; option.textContent = employee.name;
            timeEmployee.append(option);
        });
        timeEmployee.value = activeEmployeeId;
        timeEmployee.closest("[data-time-employee-wrap]").classList.toggle("d-none", employeeOptions.length < 2);
        timeEmployee.addEventListener("change", () => switchEmployee(timeEmployee.value));
        renderEmployeeOvernight();
        for (const assignment of data.assignments || []) {
            assignmentsById.set(String(assignment.id), assignment);
            const option = document.createElement("option");
            option.value = assignment.id;
            // The user needs to recognize the customer when choosing an
            // assignment. Technician instructions are shown separately below.
            option.textContent = taskOptionLabel(assignment);
            option.dataset.customerId = assignment.customerId || "";
            option.dataset.customerName = assignment.customerName || "";
            option.dataset.customerAddress = assignment.customerAddress || "";
            option.dataset.contactName = assignment.contactName || "";
            option.dataset.contactPhone = assignment.contactPhone || "";
            option.dataset.contactEmail = assignment.contactEmail || "";
            option.dataset.serviceLocation = assignment.serviceLocation || "";
            option.dataset.serviceLocationName = assignment.serviceLocationName || "";
            option.dataset.serviceLocationContactName = assignment.serviceLocationContactName || "";
            option.dataset.serviceLocationContactPhone = assignment.serviceLocationContactPhone || "";
            option.dataset.serviceLocationDiffers = assignment.serviceLocationDiffers ? "1" : "";
            option.dataset.machineNumber = assignment.machineNumber || "";
            option.dataset.machineType = assignment.machineType || "";
            option.dataset.overnightCount = assignment.overnightCount || 0;
            option.dataset.taskWorkOrderDescription = assignment.workOrderDescription || "";
            field("taskId").append(option);
        }
        renderDays();
        window.dispatchEvent(new Event("nolte:drafts-changed"));
        return data;
    });
    const applyTaskDefaults = () => {
        const taskId = String(field("taskId").value || "");
        updateTaskBackLink(taskId);
        const task = field("taskId").selectedOptions[0];
        const assignment = assignmentsById.get(taskId);
        const historyWrap = app.querySelector("[data-customer-history-wrap]");
        const historyLink = app.querySelector("[data-customer-history-link]");
        historyWrap.classList.toggle("d-none", !taskId);
        historyLink.href = taskId ? `/my/stundenbericht/history/${encodeURIComponent(taskId)}` : "#";
        // Technician instructions live only in the task description. Never
        // display the task title as a substitute for these instructions.
        const workOrder = String(
            assignment?.workOrderDescription || task?.dataset.taskWorkOrderDescription || ""
        )
            .replace(/\u00a0/g, " ").trim();
        app.querySelector("[data-work-order-card]").classList.toggle("d-none", !taskId);
        app.querySelector("[data-work-order-card] [data-work-order-description]").textContent = workOrder;
        customerName.value = task?.dataset.customerName || "";
        customerCard.classList.toggle("d-none", !task?.value);
        manualCustomer.classList.toggle("d-none", Boolean(task?.value));
        customerCard.querySelector("[data-customer-display]").textContent = task?.dataset.customerName || "";
        customerCard.querySelector("[data-customer-address]").textContent = task?.dataset.customerAddress || "";
        const contact = customerCard.querySelector("[data-contact-display]");
        // Old drafts may contain the string "false" from dataset conversion.
        const contactText = value => typeof value === "string" && value !== "false" ? value : "";
        const contactName = contactText(task?.dataset.contactName);
        const contactPhone = contactText(task?.dataset.contactPhone);
        const contactEmail = contactText(task?.dataset.contactEmail);
        field("manualContactEmail").placeholder = contactEmail || "name@firma.de";
        const contactParts = [contactPhone, contactEmail].filter(Boolean).join(" · ");
        contact.classList.toggle("d-none", !(contactName || contactParts));
        customerCard.querySelector("[data-contact-name]").textContent = contactName;
        customerCard.querySelector("[data-contact-phone]").textContent = contactParts ? (contactName ? " · " : "") + contactParts : "";
        customerCard.querySelector("[data-contact-email]").textContent = "";
        const locationWrap = app.querySelector("[data-service-location-wrap]");
        const locationDiffers = task?.dataset.serviceLocationDiffers === "1";
        locationWrap.classList.toggle("d-none", Boolean(task?.value) && !locationDiffers);
        app.querySelector("[data-service-location-label]").textContent = locationDiffers ? "Einsatzort (abweichend vom Kunden)" : "Einsatzort";
        app.querySelector("[data-service-location-name-label]").textContent = locationDiffers ? "Firma am Einsatzort (abweichend vom Auftraggeber)" : "Firma am Einsatzort";
        if (!task?.value) return;
        field("serviceLocation").value = task.dataset.serviceLocation || "";
        field("serviceLocationName").value = task.dataset.serviceLocationName || "";
        field("serviceLocationContactName").value = task.dataset.serviceLocationContactName || "";
        field("serviceLocationContactPhone").value = task.dataset.serviceLocationContactPhone || "";
        field("machineNumber").value = task.dataset.machineNumber || "";
        field("machineType").value = task.dataset.machineType || "";
    };
    // Claim before any autosave can associate data with a stale assignment.
    let taskClaimInProgress = false;
    field("taskId").addEventListener("input", event => event.stopPropagation());
    field("taskId").addEventListener("change", async event => {
        event.stopPropagation();
        clearTimeout(autoSaveTimer);
        const select = field("taskId");
        if (taskClaimInProgress) return;
        const chosen = select.value;
        if (!chosen) { applyTaskDefaults(); scheduleAutoSave(); window.dispatchEvent(new Event("nolte:material-context-changed")); return; }
        select.disabled = true;
        taskClaimInProgress = true;
        try {
            const claimed = await rpc("/nolte_stundenbericht/api/v1/tasks/claim", {task_id: Number(chosen), resume: !startNewReport});
            startNewReport = false;
            if (claimed.reportId) {
                const data = await rpc("/nolte_stundenbericht/api/v1/reports/load", {report_id: claimed.reportId});
                await loadServerReport(data);
            } else {
                applyTaskDefaults();
                scheduleAutoSave();
            }
        } catch (error) {
            select.value = currentDraft?.taskId || "";
            applyTaskDefaults();
            say(`Auftrag konnte nicht übernommen werden: ${error.message}`, true);
        } finally { select.disabled = false; taskClaimInProgress = false; window.dispatchEvent(new Event("nolte:material-context-changed")); }
    });
    window.addEventListener("nolte:task-archived", event => {
        const id = String(event.detail.taskId || "");
        if (!id) return;
        assignmentsById.delete(id);
        [...field("taskId").options].find(option => option.value === id)?.remove();
    });
    const renderDays = () => {
        dayList.replaceChildren();
        const activeEmployee = employeeOptions.find(item => String(item.id) === String(activeEmployeeId));
        const employeeHeading = document.createElement("p"); employeeHeading.className = "small text-muted mb-2";
        employeeHeading.textContent = `Zeiterfassung für: ${activeEmployee?.name || "Mitarbeiter"}. Über die Auswahl kannst du weitere Mitarbeiter mit jeweils eigenen Zeiten erfassen.`;
        dayList.append(employeeHeading);
        Object.keys(days).sort().forEach(date => {
            const segments = days[date] || [];
            const work = segments.filter(item => item.type === "work").reduce((sum, item) => sum + duration(item), 0);
            const travel = segments.filter(item => item.type.includes("travel")).reduce((sum, item) => sum + duration(item), 0);
            const breaks = segments.filter(item => item.type === "break").reduce((sum, item) => sum + duration(item), 0);
            const details = document.createElement("details");
            details.className = "ns-day-card border rounded bg-white mb-2";
            details.open = date === dayDate.value;
            const label = new Date(`${date}T00:00:00`).toLocaleDateString("de-DE", {weekday:"short", day:"2-digit", month:"2-digit", year:"numeric"});
            const summary = document.createElement("summary");
            summary.className = "ns-day-summary p-2";
            summary.innerHTML = `<strong>${label}</strong><span class="ns-day-metrics ms-2 text-muted">Arbeit ${showDuration(work)} · Fahrt ${showDuration(travel)} · Pause ${showDuration(breaks)} · Einsatz ${showDuration(Math.max(0, work + travel - breaks))}</span>`;
            details.append(summary);
            const body = document.createElement("div");
            body.className = "ns-day-body border-top p-2";
            if (!segments.length) {
                const hint = document.createElement("p"); hint.className = "text-muted small mb-2";
                hint.textContent = "Noch keine Zeiten erfasst."; body.append(hint);
            }
            segments.forEach(segment => body.append(segmentRow(date, segment)));
            const buttons = document.createElement("div"); buttons.className = "ns-day-actions d-flex flex-wrap gap-1 mt-2";
            [["outbound_travel", "＋ Hinfahrt"], ["work", "＋ Arbeitszeit"], ["break", "＋ Pause"], ["return_travel", "＋ Rückfahrt"]].forEach(([type, text]) => {
                const button = document.createElement("button"); button.type = "button";
                button.className = type === "break" ? "btn btn-outline-secondary" : "btn btn-outline-primary";
                button.textContent = text; buttons.append(button);
                button.onclick = () => {
                    const segment = newSegment(type);
                    if (type === "break") {
                        segment.start = "12:00";
                        segment.end = "12:30";
                    }
                    if (type === "work") segment.start = [...days[date]].reverse().find(item => item.type === "outbound_travel" && item.end)?.end || "";
                    // Return travel stays empty until the technician chooses a value;
                    // its start-time picker is preselected to the work end.
                    days[date].push(segment); dayDate.value = date; renderDays(); scheduleAutoSave();
                };
            });
            const deleteDay = document.createElement("button"); deleteDay.type = "button";
            deleteDay.className = "btn btn-outline-danger ms-auto"; deleteDay.textContent = "Einsatztag löschen";
            deleteDay.onclick = () => { delete days[date]; const remaining = Object.keys(days).sort(); dayDate.value = remaining[0] || field("serviceDate").value; renderDays(); scheduleAutoSave(); };
            const management = document.createElement("div"); management.className = "ns-day-management d-flex flex-wrap gap-2 border-top pt-2 mt-2";
            if (segments.length) {
                const copyDay = document.createElement("button"); copyDay.type = "button";
                copyDay.className = "btn btn-outline-secondary"; copyDay.textContent = "Tag kopieren …";
                copyDay.onclick = () => window.nolteDayCopy.open({
                    date, employeeName: activeEmployee?.name || "Mitarbeiter",
                    employees: employeeOptions.filter(item => String(item.id) !== String(activeEmployeeId)),
                    onNext: () => {
                    const next = new Date(`${date}T00:00:00Z`);
                    next.setUTCDate(next.getUTCDate() + 1);
                    const nextDate = next.toISOString().slice(0, 10);
                    if ((days[nextDate] || []).length) {
                        return {success: false, message: `Am ${new Date(`${nextDate}T00:00:00`).toLocaleDateString("de-DE")} sind bereits Zeiten erfasst. Es wurde nichts überschrieben.`};
                    }
                    days[nextDate] = segments.map(item => ({
                        ...item,
                        segmentUuid: uuid(),
                        start: item.start || "",
                        end: item.end || "",
                        kilometers: Number(item.kilometers || 0),
                        internalOnly: Boolean(item.internalOnly),
                    }));
                    dayDate.value = nextDate;
                    renderDays();
                    scheduleAutoSave();
                    say(`Alle Zeitsegmente von ${new Date(`${date}T00:00:00`).toLocaleDateString("de-DE")} wurden auf ${new Date(`${nextDate}T00:00:00`).toLocaleDateString("de-DE")} kopiert. Bitte bei Bedarf anpassen.`);
                    return {success: true};
                    },
                    onEmployees: targetIds => {
                        const copied = [], skipped = [];
                        for (const targetEmployeeId of targetIds) {
                        const targetName = employeeOptions.find(item => String(item.id) === targetEmployeeId)?.name;
                        if (!targetName || targetEmployeeId === String(activeEmployeeId)) continue;
                        const targetSchedule = employeeSchedules[targetEmployeeId] ||= {};
                        if ((targetSchedule[date] || []).length) {
                            skipped.push(targetName);
                            continue;
                        }
                        targetSchedule[date] = segments.map(item => ({
                            ...item,
                            segmentUuid: uuid(),
                            start: item.start || "",
                            end: item.end || "",
                            kilometers: Number(item.kilometers || 0),
                            internalOnly: Boolean(item.internalOnly),
                        }));
                        copied.push(targetName);
                        }
                        if (copied.length) { renderDays(); scheduleAutoSave(); }
                        const message = [copied.length ? `Tag kopiert für: ${copied.join(", ")}. Bitte Zeiten kontrollieren.` : "Keine Zeiten kopiert.", skipped.length ? `Bereits vorhandene Zeiten bei ${skipped.join(", ")} wurden nicht überschrieben.` : ""].filter(Boolean).join(" ");
                        say(message, !copied.length);
                        return {success: copied.length > 0, message};
                    },
                });
                management.append(copyDay);
            }
            management.append(deleteDay); body.append(buttons, management); details.append(body); dayList.append(details);
        });
        renderTimeTable();
    };
    const employeeOvernightInput = app.querySelector("[data-employee-overnights]");
    const renderEmployeeOvernight = () => {
        employeeOvernightInput.value = Number(employeeOvernights[activeEmployeeId] || 0);
        const employeeName = employeeOptions.find(item => String(item.id) === String(activeEmployeeId))?.name || "Mitarbeiter";
        employeeOvernightInput.closest("[data-employee-overnights-wrap]").querySelector("[data-employee-overnights-label]").textContent = `Übernachtungen für ${employeeName} im gesamten Einsatz`;
    };
    employeeOvernightInput.addEventListener("input", () => { employeeOvernights[activeEmployeeId] = Math.max(0, Math.floor(Number(employeeOvernightInput.value || 0))); renderTimeTable(); scheduleAutoSave(); });
    dayDate.addEventListener("change", () => { if (!days[dayDate.value]) days[dayDate.value] = []; renderDays(); scheduleAutoSave(); });
    app.querySelector("[data-day-add]").onclick = () => {
        const selected = dayDate.value || field("serviceDate").value;
        const next = new Date(`${selected}T12:00:00Z`);
        if (Number.isNaN(next.valueOf()) || next.toISOString().slice(0, 10) !== selected) return;
        let date = selected;
        // Reuse an empty selected day (including blank time rows). Advance
        // only past days that already contain input, without changing it.
        while ((days[date] || []).some(segment => segment.start || segment.end || Number(segment.kilometers))) {
            next.setUTCDate(next.getUTCDate() + 1);
            date = next.toISOString().slice(0, 10);
        }
        days[date] ||= [];
        dayDate.value = date;
        renderDays();
        scheduleAutoSave();
    };
    days[dayDate.value] = days[dayDate.value] || []; renderDays();
    const buildDraftNow = bootstrap => {
        const task = field("taskId").selectedOptions[0];
        currentDraft ||= {mobileUuid:uuid(), mobileRevision:0};
        saveActiveSchedule();
        const employeeDays = Object.entries(employeeSchedules).flatMap(([employeeId, employeeDates]) => Object.keys(employeeDates || {}).sort().map(date => ({employeeId: Number(employeeId), date, segments: (employeeDates[date] || []).filter(segment => isQuarterHour(segment.start) && isQuarterHour(segment.end))}))).filter(item => item.segments.length);
        const serviceDays = Object.keys(days).sort().map(date => ({date, segments: (days[date] || []).filter(segment => isQuarterHour(segment.start) && isQuarterHour(segment.end))})).filter(item => item.segments.length);
        return JSON.parse(JSON.stringify({
            mobileUuid: currentDraft?.mobileUuid || uuid(),
            mobileRevision: (currentDraft?.mobileRevision || 0) + 1,
            serverRevision: currentDraft?.serverRevision,
            serverSavedRevision: currentDraft?.serverSavedRevision,
            lastBackupAttempt: currentDraft?.lastBackupAttempt,
            employeeId: bootstrap.employee.id,
            employeeIds: [...new Set([Number(bootstrap.employee.id), ...Object.keys(employeeSchedules).filter(id => id !== "self").map(Number)])],
            employeeDays,
            employeeSchedules,
            activeEmployeeId: Number(activeEmployeeId),
            taskId: field("taskId").value || currentDraft?.taskId || null,
            taskName: task?.textContent || "",
            customerName: task?.dataset.customerName || field("manualCustomerName").value || "",
            partnerId: task?.dataset.customerId || field("manualPartnerId")?.value || null,
            manualCustomerName: field("manualCustomerName").value,
            manualCustomerStreet: field("manualCustomerStreet").value,
            manualCustomerZip: field("manualCustomerZip").value,
            manualCustomerCity: field("manualCustomerCity").value,
            manualContactName: field("manualContactName").value,
            manualContactPhone: field("manualContactPhone").value,
            manualContactEmail: field("manualContactEmail").value,
            serviceDate: employeeDays.map(item => item.date).sort()[0] || field("serviceDate").value,
            countryRateKey: field("countryRateKey").value,
            serviceLocation: field("serviceLocation").value,
            serviceLocationName: field("serviceLocationName").value,
            serviceLocationContactName: field("serviceLocationContactName").value,
            serviceLocationContactPhone: field("serviceLocationContactPhone").value,
            machineNumber: field("machineNumber").value,
            machineType: field("machineType").value,
            overnightCount: Object.values(employeeOvernights).reduce((sum, count) => sum + Number(count || 0), 0),
            employeeOvernights,
            publicNote: field("publicNote").value,
            workDescription: field("workDescription").value,
            workResult: field("workResult").value,
            flatRates: window.nolteStundenbericht?.flatRates?.export?.() || [],
            flatRateIds: (window.nolteStundenbericht?.flatRates?.export?.() || []).map(item => item.id),
            materials: window.nolteStundenbericht?.materials?.export?.() || [],
            checklist: window.nolteStundenbericht?.checklist?.export?.() || [],
            days: serviceDays,
            segments: serviceDays[0]?.segments || [],
        }));
    };
    const buildDraft = async () => buildDraftNow(await boot);
    const backup = createDraftBackupQueue({
        snapshot: () => currentDraft ? JSON.parse(JSON.stringify(currentDraft)) : null,
        enabled: () => navigator.onLine && !syncCompleted && !syncInProgress && !taskClaimInProgress && !restoringDraft && Boolean(currentDraft) && (!report || ["draft", "returned"].includes(report.state)),
        send: (draft, signal) => {
            const attempted={...draft}; delete attempted.lastBackupAttempt;
            const entries=drafts();
            for (const item of entries) if (item.mobileUuid===draft.mobileUuid) item.lastBackupAttempt=attempted;
            try { storeDrafts(entries); } catch {}
            if (currentDraft?.mobileUuid===draft.mobileUuid) currentDraft.lastBackupAttempt=attempted;
            return rpc("/nolte_stundenbericht/api/v1/reports/save-draft", {payload:attempted}, {signal});
        },
        saved: (sent, result) => {
            const entries = drafts();
            for (const item of entries) if (item.mobileUuid === sent.mobileUuid) {
                item.serverRevision=result.serverRevision;
                item.serverSavedRevision=sent.mobileRevision;
            }
            try { storeDrafts(entries); } catch {}
            if (currentDraft?.mobileUuid === sent.mobileUuid) {
                currentDraft.serverRevision=result.serverRevision;
                currentDraft.serverSavedRevision=sent.mobileRevision;
                if (report?.mobileUuid === sent.mobileUuid) report.serverRevision=result.serverRevision;
                draftState.textContent = currentDraft.mobileRevision === sent.mobileRevision ? "Entwurf auf dem Server gespeichert" : "Neue Änderungen werden noch gesichert …";
            }
            window.dispatchEvent(new Event("nolte:server-draft-saved"));
        },
        failed: error => { draftState.textContent = `Nur auf diesem Gerät gesichert · ${error.message || "Server nicht erreichbar"}`; },
    });
    // Also transfer during continuous typing, when a debounce alone never fires.
    setInterval(async () => {
        if (bootstrapData && !syncInProgress && !taskClaimInProgress && !restoringDraft && contentRevision !== persistedContentRevision && (!report || ["draft", "returned"].includes(report.state))) {
            try { await saveDraftLocally(true); } catch { draftState.textContent="Die lokale Sicherung konnte nicht aktualisiert werden."; }
        }
        backup.flush();
    }, 10000);
    window.addEventListener("online", () => backup.flush(true));
    const persistBeforeSuspension = () => {
        if (!bootstrapData || syncInProgress || restoringDraft || (!currentDraft && !contentRevision)) return;
        // Opening the signature composer hides the app. A fully transferred
        // report must not become a pending raw draft just because of that.
        if (syncCompleted && contentRevision === persistedContentRevision) return;
        if (report && !["draft", "returned"].includes(report.state)) return;
        clearTimeout(autoSaveTimer);
        try {
            currentDraft=buildDraftNow(bootstrapData);
            storeDrafts([...drafts().filter(item => item.mobileUuid !== currentDraft.mobileUuid), currentDraft]);
            backup.schedule();
            backup.flush();
        } catch { draftState.textContent="Sicherung fehlgeschlagen. Bitte die Seite geöffnet lassen."; backup.schedule(); backup.flush(); }
    };
    window.addEventListener("pagehide", persistBeforeSuspension);
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") persistBeforeSuspension(); });
    const saveDraftLocally = async (automatic = false) => {
        currentDraft = await buildDraft();
        if (!restoringDraft && !syncInProgress) backup.schedule();
        storeDrafts([...drafts().filter(item => item.mobileUuid !== currentDraft.mobileUuid), currentDraft]);
        persistedContentRevision = contentRevision;
        window.dispatchEvent(new Event("nolte:drafts-changed"));
        const timestamp = new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
        draftState.textContent = `Auf diesem Gerät gespeichert · ${timestamp}`;
        if (!restoringDraft && !syncInProgress) backup.schedule();
        if (!automatic) say("Entwurf ist lokal gespeichert und wird bei Verbindung zusätzlich auf dem Server gesichert.");
    };
    let autoSaveTimer;
    const scheduleAutoSave = () => {
        contentRevision += 1;
        syncCompleted = false;
        localStorage.removeItem(SYNCED_STATE_KEY);
        confirmation.classList.add("d-none");
        hasSignature = false;
        context.clearRect(0, 0, canvas.width, canvas.height);
        clearTimeout(autoSaveTimer);
        autoSaveTimer = setTimeout(() => {
            saveDraftLocally(true).catch(() => {
                draftState.textContent = "Lokale Sicherung wird erneut versucht.";
            });
        }, 800);
    };
    const loadDraft = async draft => {
        if (syncInProgress) return say("Bitte die laufende Übertragung abwarten.");
        await boot;
        clearTimeout(autoSaveTimer);
        await backup.pause();
        backup.reset();
        workTemplateSelect.value = "";
        showWorkTemplate();
        syncCompleted = false;
        localStorage.removeItem(SYNCED_STATE_KEY);
        const latestLocal = drafts().find(item => item.mobileUuid === draft.mobileUuid);
        if (latestLocal?.serverRevision > (draft.serverRevision || 0)) draft = {...draft, serverRevision:latestLocal.serverRevision, serverSavedRevision:latestLocal.serverSavedRevision};
        currentDraft = draft;
        persistedContentRevision = contentRevision;
        report = null;
        hasSignature = false;
        context.clearRect(0, 0, canvas.width, canvas.height);
        confirmation.classList.add("d-none");
        const ownId = String(draft.employeeId || activeEmployeeId);
        employeeSchedules = {};
        employeeOvernights = draft.employeeOvernights || {};
        if (draft.employeeSchedules) {
            employeeSchedules = draft.employeeSchedules;
        } else if (draft.employeeDays?.length) {
            draft.employeeDays.forEach(item => {
                const key = String(item.employeeId);
                employeeSchedules[key] ||= {};
                employeeSchedules[key][item.date] = item.segments || [];
                if (item.overnightCount && employeeOvernights[key] === undefined) employeeOvernights[key] = Number(item.overnightCount || 0);
            });
        } else {
            employeeSchedules[ownId] = Object.fromEntries((draft.days || [{date: draft.serviceDate, segments: draft.segments || []}]).filter(item => item.date).map(item => [item.date, item.segments || []]));
        }
        activeEmployeeId = String(draft.activeEmployeeId || ownId);
        employeeSchedules[activeEmployeeId] ||= {};
        employeeOvernights[activeEmployeeId] ??= 0;
        days = employeeSchedules[activeEmployeeId];
        field("serviceDate").value = draft.serviceDate || "";
        dayDate.value = Object.keys(days).sort()[0] || draft.serviceDate || "";
        if (timeEmployee.querySelector(`option[value="${activeEmployeeId}"]`)) timeEmployee.value = activeEmployeeId;
        field("taskId").value = draft.taskId || "";
        applyTaskDefaults();
        field("manualCustomerName").value = draft.manualCustomerName || "";
        if (field("manualPartnerId")) field("manualPartnerId").value = draft.partnerId || "";
        field("manualCustomerStreet").value = draft.manualCustomerStreet || "";
        field("manualCustomerZip").value = draft.manualCustomerZip || "";
        field("manualCustomerCity").value = draft.manualCustomerCity || "";
        field("manualContactName").value = draft.manualContactName || "";
        field("manualContactPhone").value = draft.manualContactPhone || "";
        field("manualContactEmail").value = draft.manualContactEmail || "";
        const savedCountryKey = draft.countryRateKey || "DE";
        if (![...field("countryRateKey").options].some(option => option.value === savedCountryKey)) {
            const option = document.createElement("option"); option.value = savedCountryKey;
            option.textContent = `${savedCountryKey} (gespeichertes Einsatzland)`;
            field("countryRateKey").append(option);
        }
        field("countryRateKey").value = savedCountryKey;
        field("serviceLocation").value = draft.serviceLocation || "";
        field("serviceLocationName").value = draft.serviceLocationName || "";
        field("serviceLocationContactName").value = draft.serviceLocationContactName || "";
        field("serviceLocationContactPhone").value = draft.serviceLocationContactPhone || "";
        field("machineNumber").value = draft.machineNumber || "";
        field("machineType").value = draft.machineType || "";
        // Migrate legacy drafts that stored one report-wide count.
        // Migrate drafts whose counts were stored by date to one value per employee.
        for (const [employeeId, counts] of Object.entries(employeeOvernights)) {
            if (counts && typeof counts === "object") employeeOvernights[employeeId] = Object.values(counts).reduce((sum, count) => sum + Number(count || 0), 0);
        }
        if (!Object.values(employeeOvernights).some(count => Number(count) > 0) && Number(draft.overnightCount || 0)) employeeOvernights[activeEmployeeId] = Number(draft.overnightCount);
        field("publicNote").value = draft.publicNote || "";
        field("workDescription").value = draft.workDescription || "";
        field("workResult").value = draft.workResult || "";
        renderDays();
        renderEmployeeOvernight();
        window.nolteStundenbericht?.flatRates?.import?.(draft.flatRates || []);
        window.nolteStundenbericht?.materials?.import?.(draft.materials || []);
        window.nolteStundenbericht?.checklist?.import?.(draft.checklist || []);
        window.dispatchEvent(new Event("nolte:draft-loaded"));
        window.dispatchEvent(new CustomEvent("nolte:show-view", {detail: "general"}));
        window.nolteStundenbericht?.refreshTimePickers?.();
        if (!restoringDraft && (!draft.serverRevision || draft.mobileRevision > (draft.serverSavedRevision || 0))) backup.schedule();
        say("Entwurf wurde geladen. Änderungen werden automatisch lokal und bei Verbindung auf dem Server gesichert.");
        form.scrollIntoView({behavior: "smooth"});
    };
    const newReport = async () => {
        if (syncInProgress) return say("Bitte die laufende Übertragung abwarten.");
        if (!confirm("Einen neuen Bericht beginnen? Der aktuelle Entwurf bleibt unter Berichte verfügbar.")) return;
        clearTimeout(autoSaveTimer);
        if ((currentDraft || contentRevision) && (!report || ["draft", "returned"].includes(report.state))) await saveDraftLocally(true);
        await backup.flush();
        await backup.pause();
        backup.reset();
        startNewReport = true;
        syncCompleted = false;
        localStorage.removeItem(SYNCED_STATE_KEY);
        form.reset();
        showWorkTemplate();
        window.nolteStundenbericht?.refreshTimePickers?.();
        field("serviceDate").value = new Date().toISOString().slice(0, 10);
        if (ownEmployeeId && employeeOptions.some(item => String(item.id) === ownEmployeeId)) {
            activeEmployeeId = ownEmployeeId;
            timeEmployee.value = ownEmployeeId;
        }
        days = {[field("serviceDate").value]: []}; employeeSchedules = {[String(activeEmployeeId)]: days}; employeeOvernights = {[String(activeEmployeeId)]: 0}; dayDate.value = field("serviceDate").value; renderDays(); renderEmployeeOvernight();
        field("countryRateKey").value = "DE";
        customerName.value = "";
        applyTaskDefaults();
        currentDraft = null; report = null; hasSignature = false; contentRevision = 0; persistedContentRevision = 0;
        draftState.textContent = "";
        context.clearRect(0, 0, canvas.width, canvas.height);
        confirmation.classList.add("d-none");
        window.dispatchEvent(new Event("nolte:new-report"));
        window.dispatchEvent(new CustomEvent("nolte:show-view", {detail: "general"}));
        say("Neuer Bericht gestartet.");
        window.scrollTo({top: 0, behavior: "smooth"});
    };
    const deleteDraft = async draft => {
        if (syncInProgress) return say("Bitte die laufende Übertragung abwarten.");
        clearTimeout(autoSaveTimer);
        await backup.pause();
        if (currentDraft?.mobileUuid === draft.mobileUuid) backup.reset();
        storeDrafts(drafts().filter(item => item.mobileUuid !== draft.mobileUuid));
        if (currentDraft?.mobileUuid === draft.mobileUuid) {
            form.reset();
            window.nolteStundenbericht?.refreshTimePickers?.();
            field("serviceDate").value = new Date().toISOString().slice(0, 10);
            if (ownEmployeeId && employeeOptions.some(item => String(item.id) === ownEmployeeId)) {
                activeEmployeeId = ownEmployeeId;
                timeEmployee.value = ownEmployeeId;
            }
            days = {[field("serviceDate").value]: []}; employeeSchedules = {[String(activeEmployeeId)]: days}; employeeOvernights = {[String(activeEmployeeId)]: 0}; dayDate.value = field("serviceDate").value; renderDays(); renderEmployeeOvernight();
            field("countryRateKey").value = "DE";
            currentDraft = null; report = null; hasSignature = false; contentRevision = 0; persistedContentRevision = 0;
            context.clearRect(0, 0, canvas.width, canvas.height);
            confirmation.classList.add("d-none"); draftState.textContent = "";
            window.dispatchEvent(new Event("nolte:new-report"));
        }
        window.dispatchEvent(new CustomEvent("nolte:draft-deleted", {detail: {mobileUuid: draft.mobileUuid}}));
        window.dispatchEvent(new Event("nolte:drafts-changed"));
    };
    const ensureDraft = async () => {
        if (!currentDraft) await saveDraftLocally(true);
        return currentDraft?.mobileUuid || null;
    };
    const loadServerReport = async data => {
        if (syncInProgress) return say("Bitte die laufende Übertragung abwarten.");
        await boot;
        let local = drafts().find(item => item.mobileUuid === data.mobileUuid);
        const raw = data.draftPayload || {};
        const matchesSaved = candidate => candidate && Object.entries(raw).filter(([key]) => key !== "_savedServerRevision").every(([key,value]) => JSON.stringify(candidate[key]) === JSON.stringify(value));
        if (local && raw._savedServerRevision === data.serverRevision && (matchesSaved(local) || matchesSaved(local.lastBackupAttempt))) {
            local={...local, serverRevision:data.serverRevision, serverSavedRevision:raw.mobileRevision};
            try { storeDrafts([...drafts().filter(item => item.mobileUuid !== local.mobileUuid), local]); } catch {}
        }
        if (["draft", "returned"].includes(data.state) && local && local.mobileRevision > (local.serverSavedRevision || 0)) {
            if (local.serverRevision === data.serverRevision || !data.serverRevision) {
                await loadDraft(local);
                report=data;
                window.dispatchEvent(new Event("nolte:report-updated"));
                backup.schedule();
                say("Die neueren Eingaben auf diesem Gerät wurden geladen und bleiben gesichert.");
                return;
            }
            // Do not overwrite the only local copy with another device's data.
            throw Error("Auf diesem Gerät liegen noch eigene Änderungen, auf dem Server eine andere Fassung. Die lokale Kopie bleibt unter Entwürfe auf diesem Gerät verfügbar. Bitte beide Fassungen im Büro abgleichen.");
        }
        const editableKeys = "employeeDays employeeSchedules activeEmployeeId taskId taskName customerName partnerId manualCustomerName manualCustomerStreet manualCustomerZip manualCustomerCity manualContactName manualContactPhone manualContactEmail serviceDate countryRateKey serviceLocation serviceLocationName serviceLocationContactName serviceLocationContactPhone machineNumber machineType overnightCount employeeOvernights publicNote workDescription workResult flatRates flatRateIds materials checklist days segments".split(" ");
        data = {...data, ...Object.fromEntries(editableKeys.filter(key => key in raw).map(key => [key, raw[key]]))};
        // Internal-amendment responses contain canonical members rather than
        // the load endpoint's form-specific employee/day wrappers.
        data = {...data, employeeId: data.employeeId || currentDraft?.employeeId || Number(activeEmployeeId), partnerId: data.partnerId ?? currentDraft?.partnerId};
        data.employeeDays ||= (data.members || []).map(member => ({employeeId:member.employeeId, employeeName:member.employeeName, date:member.serviceDate, segments:member.segments || []}));
        const taskId = data.taskId ? String(data.taskId) : "";
        if (taskId) {
            const task = data.taskDefaults || assignmentsById.get(taskId) || {name:data.taskName};
            assignmentsById.set(taskId, task);
            let option = [...field("taskId").options].find(item => item.value === taskId);
            if (!option) {
                option = document.createElement("option");
                option.value = taskId;
                field("taskId").append(option);
            }
            option.textContent = taskOptionLabel(task);
            const values = {
                customerId: task.customerId ?? data.partnerId,
                customerName: task.customerName ?? data.customerName,
                customerAddress: task.customerAddress,
                contactName: task.contactName,
                contactPhone: task.contactPhone,
                contactEmail: task.contactEmail,
                serviceLocation: task.serviceLocation ?? data.serviceLocation,
                serviceLocationName: task.serviceLocationName ?? data.serviceLocationName,
                serviceLocationContactName: task.serviceLocationContactName ?? data.serviceLocationContactName,
                serviceLocationContactPhone: task.serviceLocationContactPhone ?? data.serviceLocationContactPhone,
                serviceLocationDiffers: task.serviceLocationDiffers ? "1" : "",
                machineNumber: task.machineNumber ?? data.machineNumber,
                machineType: task.machineType ?? data.machineType,
                overnightCount: task.overnightCount ?? data.overnightCount,
                taskWorkOrderDescription: task.workOrderDescription,
            };
            for (const [key, value] of Object.entries(values)) {
                if (value !== undefined && value !== null) option.dataset[key] = value === false ? "" : String(value);
            }
        }
        const ownDays = data.days || (data.members || []).filter(member => member.employeeId === data.employeeId).map(member => ({date: member.serviceDate, segments: member.segments || []}));
        const employeeOvernightValues = Object.fromEntries((data.employeeAssignments || []).map(item => [String(item.employeeId), Number(item.overnightCount || 0)]));
        if (!Object.keys(employeeOvernightValues).length) {
            for (const member of data.members || []) employeeOvernightValues[String(member.employeeId)] = (employeeOvernightValues[String(member.employeeId)] || 0) + Number(member.overnightCount || 0);
        }
        const draft = {
            ...data,
            serverSavedRevision:data.mobileRevision,
            employeeOvernights: raw.employeeOvernights || employeeOvernightValues,
            mobileRevision: data.mobileRevision || 0,
            employeeId: data.employeeId,
            taskId,
            days: ownDays,
            segments: ownDays[0]?.segments || [],
            partnerId: data.partnerId || null,
            countryRateKey: data.countryRateKey || "DE",
            serviceLocationContactName: data.serviceLocationContactName || data.taskDefaults?.serviceLocationContactName || "",
            serviceLocationContactPhone: data.serviceLocationContactPhone || data.taskDefaults?.serviceLocationContactPhone || "",
            publicNote: data.publicNote || "",
            flatRates: data.flatRates || [],
            materials: data.materials || [],
            checklist: data.checklist || [],
        };
        restoringDraft = true;
        try {
            await loadDraft(draft);
            currentDraft.serverRevision = data.serverRevision;
            try { await saveDraftLocally(true); } catch { draftState.textContent="Vom Server geladen; die lokale Sicherung ist gerade nicht verfügbar."; }
        } finally { restoringDraft = false; }
        report = data;
        window.dispatchEvent(new Event("nolte:report-updated"));
        syncCompleted = !["draft", "returned"].includes(data.state);
        currentDraft.serverSavedRevision = currentDraft.mobileRevision;
        try { storeDrafts([...drafts().filter(item => item.mobileUuid !== currentDraft.mobileUuid), currentDraft]); } catch {}
        if (syncCompleted) window.dispatchEvent(new Event("nolte:sync-complete"));
        say("Gespeicherte Berichtsdaten wurden geladen. Änderungen kannst du bearbeiten und erneut synchronisieren.");
    };
    window.nolteStundenbericht = {getMaterialContext: () => ({mobileUuid:currentDraft?.mobileUuid, taskId:field("taskId").value, busy:taskClaimInProgress}), drafts, loadDraft, loadServerReport, newReport, deleteDraft, ensureDraft, getCurrentDraftUuid: () => currentDraft?.mobileUuid || null, getCurrentReport: () => report, getCurrentEmployeeId: () => currentDraft?.employeeId || Number(activeEmployeeId), getTaskLabel: taskId => assignmentsById.get(String(taskId))?.customerName || ""};
    if (taskBackLink) taskBackLink.onclick = async event => {
        event.preventDefault();
        if (syncInProgress) return say("Bitte die laufende Übertragung abwarten.", true);
        try {
            clearTimeout(autoSaveTimer);
            if (!syncCompleted) await saveDraftLocally(true);
            await backup.flush();
            window.location.assign(taskBackLink.href);
        } catch {
            say("Die Eingaben konnten nicht lokal gespeichert werden. Bitte diese Seite nicht schließen.", true);
        }
    };
    if (entryTaskId) boot.then(async () => {
        taskClaimInProgress = true;
        const claimed = await rpc("/nolte_stundenbericht/api/v1/tasks/claim", {task_id: Number(entryTaskId)});
        const loadReportId = entryReportId || claimed?.reportId;
        if (loadReportId) {
            const data = await rpc("/nolte_stundenbericht/api/v1/reports/load", {report_id: Number(loadReportId)});
            if (String(data.taskId) !== entryTaskId) throw Error("Der Bericht gehört nicht zu diesem Einsatzauftrag.");
            await loadServerReport(data);
        } else {
            const local = drafts().filter(item => String(item.taskId) === entryTaskId).at(-1);
            if (local) await loadDraft(local);
            else {
                field("taskId").value = entryTaskId;
                applyTaskDefaults();
                await saveDraftLocally(true);
            }
        }
        window.dispatchEvent(new CustomEvent("nolte:show-view", {detail: "general"}));
    }).catch(error => say(`Stundenbericht konnte nicht geöffnet werden: ${error.message}`, true)).finally(() => { taskClaimInProgress = false; });
    app.querySelectorAll("[data-new-report]").forEach(button => { button.onclick = newReport; });
    form.addEventListener("input", scheduleAutoSave);
    form.addEventListener("change", scheduleAutoSave);
    window.addEventListener("nolte:report-content-changed", scheduleAutoSave);
    const synchronizeForSignature = async () => {
        if (syncInProgress || taskClaimInProgress) return;
        if (syncCompleted && report) {
            confirmation.classList.remove("d-none");
            return;
        }
        syncInProgress = true;
        await backup.pause();
        backup.reset();
        transferRetry.classList.add("d-none");
        confirmation.classList.add("d-none");
        transferStatus.textContent = "Bericht wird übertragen …";
        let locallySaved = false;
        try {
            clearTimeout(autoSaveTimer);
            // Persist before networking, even when the form is incomplete or
            // offline. Only this report is transferred, not unrelated drafts.
            await saveDraftLocally(true);
            locallySaved = true;
            await window.nolteStundenbericht?.checklist?.ready?.();
            await window.nolteStundenbericht?.materials?.ready?.();
            window.nolteStundenbericht?.materials?.validate?.();
            await saveDraftLocally(true);
            if (!validateTimeBlocks() || !form.checkValidity()) {
                transferStatus.textContent = "Bitte die Pflichtfelder und Zeiten prüfen. Deine Eingaben sind lokal gespeichert.";
                say(transferStatus.textContent, true);
                transferRetry.classList.remove("d-none");
                window.dispatchEvent(new CustomEvent("nolte:show-view", {detail: "general"}));
                form.reportValidity();
                return;
            }
            if (!navigator.onLine) throw Error("Keine Internetverbindung. Die Übertragung wird bei Verbindung erneut versucht.");
            const active = currentDraft;
            const sentRevision = contentRevision;
            const result = await rpc("/nolte_stundenbericht/api/v1/reports/upsert", {payload: active});
            report = result;
            // Keep the UUID and server revision so later edits update the same
            // report instead of creating another one.
            currentDraft = {...currentDraft, serverRevision: result.serverRevision, serverSavedRevision:active.mobileRevision, taskId: result.taskId || currentDraft.taskId};
            updateTaskBackLink(result.taskId || currentDraft.taskId);
            if (sentRevision !== contentRevision) {
                await saveDraftLocally(true);
                transferStatus.textContent = "Es gibt neue Änderungen. Bitte „Unterschrift“ erneut öffnen.";
                transferRetry.classList.remove("d-none");
                return;
            }
            storeDrafts([...drafts().filter(item => item.mobileUuid !== active.mobileUuid), {...currentDraft, serverSavedRevision:currentDraft.mobileRevision}]);
            draftState.textContent = "Auf dem Server gespeichert";
            const previewPanel = app.querySelector("[data-pdf-preview]");
            const previewLink = app.querySelector("[data-pdf-link]");
            if (report?.previewPdfUrl && previewPanel && previewLink) {
                previewLink.href = report.previewPdfUrl;
                previewPanel.querySelector("[data-pdf-title]").textContent = "PDF-Vorschau";
                previewPanel.querySelector("[data-pdf-description]").textContent = "So sieht der Bericht für den Kunden aus. Die finale Fassung enthält zusätzlich die Kundenunterschrift.";
                previewPanel.classList.remove("d-none");
            }
            updateCustomerEmailPanel();
            syncCompleted = true;
            backup.reset();
            localStorage.setItem(SYNCED_STATE_KEY, "1");
            transferStatus.textContent = "Bericht übertragen. Bitte prüfen und unterschreiben lassen.";
            window.dispatchEvent(new Event("nolte:sync-complete"));
            window.dispatchEvent(new Event("nolte:drafts-changed"));
            say("Stundenbericht wurde synchronisiert. Bitte jetzt vom Kunden bestätigen lassen.");
            confirmation.classList.remove("d-none");
            if (activeView === "signature") confirmation.scrollIntoView({behavior: "smooth"});
        } catch (error) {
            transferStatus.textContent = locallySaved
                ? `Übertragung fehlgeschlagen: ${error.message} Die lokale Sicherung bleibt erhalten.`
                : `Lokales Speichern fehlgeschlagen: ${error.message} Bitte diese Seite nicht schließen.`;
            transferRetry.classList.remove("d-none");
        } finally {
            syncInProgress = false;
        }
    };
    transferRetry.onclick = synchronizeForSignature;
    window.addEventListener("nolte:view-selected", event => {
        activeView = event.detail;
        if (activeView === "signature") synchronizeForSignature();
    });
    window.addEventListener("online", () => { if (activeView === "signature" && !syncCompleted) synchronizeForSignature(); });
    const point = event => { const rect = canvas.getBoundingClientRect(); return {x: (event.clientX - rect.left) * canvas.width / rect.width, y: (event.clientY - rect.top) * canvas.height / rect.height}; };
    canvas.onpointerdown = event => { event.preventDefault(); drawing = true; canvas.setPointerCapture?.(event.pointerId); lastPoint = point(event); };
    canvas.onpointermove = event => {
        if (!drawing) return;
        event.preventDefault();
        const next = point(event); context.lineWidth = 2.5; context.lineCap = "round";
        context.beginPath(); context.moveTo(lastPoint.x, lastPoint.y); context.lineTo(next.x, next.y); context.stroke();
        lastPoint = next; hasSignature = true;
    };
    const stopDrawing = event => { drawing = false; if (canvas.hasPointerCapture?.(event.pointerId)) canvas.releasePointerCapture?.(event.pointerId); };
    canvas.onpointerup = canvas.onpointercancel = stopDrawing;
    app.querySelector("[data-signature-clear]").onclick = () => { context.clearRect(0, 0, canvas.width, canvas.height); hasSignature = false; };
    app.querySelector("[data-confirm]").onclick = async () => {
        const signer = app.querySelector("[data-signer-name]").value.trim();
        if (!syncCompleted || syncInProgress || taskClaimInProgress || !report || !signer || !hasSignature) return say("Bericht bitte zuerst übertragen und Name sowie Unterschrift ergänzen.", true);
        try {
            report = await rpc("/nolte_stundenbericht/api/v1/reports/customer-confirm", {mobile_uuid: report.mobileUuid, signer_name: signer, signature: canvas.toDataURL("image/png"), expected_server_revision: report.serverRevision});
            storeDrafts(drafts().filter(item => item.mobileUuid !== report.mobileUuid));
            window.dispatchEvent(new Event("nolte:drafts-changed"));
            window.dispatchEvent(new Event("nolte:server-draft-saved"));
            window.dispatchEvent(new Event("nolte:report-updated"));
            updateCustomerEmailPanel();
            confirmation.classList.add("d-none"); say("Kundenbestätigung gespeichert.");
        } catch (error) { say(`Kundenbestätigung fehlgeschlagen: ${error.message}`, true); }
    };
});
