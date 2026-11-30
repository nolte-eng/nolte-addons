/** @odoo-module **/
document.addEventListener("DOMContentLoaded", () => {
    const panel = document.querySelector("[data-return-trip]");
    if (!panel) return;
    const employee = panel.querySelector("[data-return-employee]");
    const day = panel.querySelector("[data-return-day]");
    const start = panel.querySelector("[data-return-start]");
    const end = panel.querySelector("[data-return-end]");
    const km = panel.querySelector("[data-return-km]");
    const button = panel.querySelector("[data-return-save]");
    const message = document.querySelector("[data-message]");
    const current = () => window.nolteStundenbericht?.getCurrentReport();
    const say = (text, error=false) => { message.textContent=text; message.className=`alert ${error ? "alert-danger" : "alert-info"}`; };
    let segmentUuid = null;
    const updateTrip = () => {
        const member = current()?.members?.find(item => String(item.employeeId) === employee.value && item.serviceDate === day.value);
        const trip = member?.segments?.filter(item => item.type === "return_travel" && item.internalOnly)?.at(-1);
        segmentUuid = trip?.segmentUuid || window.nolteUuid();
        start.value = trip?.start || ""; end.value = trip?.end || ""; km.value = trip?.kilometers || "";
    };
    const updateDays = () => {
        const dates = [...new Set((current()?.members || []).filter(item => String(item.employeeId) === employee.value).map(item => item.serviceDate))].sort();
        day.replaceChildren(...dates.map(date => new Option(date.split("-").reverse().join("."), date)));
        day.value = dates.at(-1) || "";
        updateTrip();
    };
    const refresh = () => {
        const report = current();
        const visible = report && ["customer_confirmed", "internally_amended"].includes(report.state);
        panel.classList.toggle("d-none", !visible);
        if (!visible) return;
        const people = new Map((report.members || []).map(item => [String(item.employeeId), item.employeeName]));
        employee.replaceChildren(...[...people].map(([id, name]) => new Option(name, id)));
        const ownEmployee = String(report.employeeId || window.nolteStundenbericht.getCurrentEmployeeId());
        if (people.has(ownEmployee)) employee.value = ownEmployee;
        updateDays();
    };
    employee.addEventListener("change", updateDays);
    day.addEventListener("change", updateTrip);
    for (const name of ["nolte:sync-complete", "nolte:report-updated", "nolte:new-report"]) window.addEventListener(name, refresh);
    refresh();
    button.addEventListener("click", async () => {
        const report = current();
        if (!report || !day.value || !employee.value || !start.value || !end.value) return say("Bitte Mitarbeiter, Einsatztag, Beginn und Ende der Rückfahrt eingeben.", true);
        button.disabled = true;
        try {
            // Preserve other internal return trips on this day when editing one.
            const member = report.members.find(item => String(item.employeeId) === employee.value && item.serviceDate === day.value);
            const segments = (member?.segments || []).filter(item => item.internalOnly && item.type === "return_travel" && item.segmentUuid !== segmentUuid);
            segments.push({segmentUuid, type:"return_travel", start:start.value, end:end.value, kilometers:Number(km.value || 0), internalOnly:true});
            const response = await fetch("/nolte_stundenbericht/api/v1/reports/internal-amendment", {
                method:"POST", credentials:"same-origin", headers:{"Content-Type":"application/json"},
                body:JSON.stringify({jsonrpc:"2.0",method:"call",id:Date.now(),params:{mobile_uuid:report.mobileUuid,expected_server_revision:report.serverRevision,payload:{employeeId:Number(employee.value),serviceDate:day.value,segments}}}),
            });
            const body = await response.json();
            if (body.error) throw Error(body.error.data?.message || body.error.message);
            await window.nolteStundenbericht.loadServerReport(body.result);
            window.dispatchEvent(new CustomEvent("nolte:show-view", {detail:"times"}));
            const warnings = [];
            if (body.result.expenseSyncState === "conflict") warnings.push(`Spesen: ${body.result.expenseSyncMessage}`);
            if (body.result.attendanceSyncState === "conflict") warnings.push(`Anwesenheit: ${body.result.attendanceSyncMessage}`);
            say(warnings.length ? `Rückfahrt gespeichert. Bitte prüfen: ${warnings.join(" · ")}` : "Rückfahrt gespeichert; Spesen und Anwesenheit wurden abgeglichen.", Boolean(warnings.length));
        } catch (error) { say(`Rückfahrt konnte nicht gespeichert werden: ${error.message}`, true); }
        finally { button.disabled = false; }
    });
});
