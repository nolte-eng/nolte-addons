/** @odoo-module **/
// One in-flight snapshot at a time; a newer edit is never acknowledged by
// an older response. Network failures retain the local copy for retry.
export function createDraftBackupQueue({snapshot, enabled, send, saved, failed, delay=1800, retryDelay=15000}) {
    let timer, running=null, dirty=false, blocked=false;
    const schedule = () => { dirty=true; clearTimeout(timer); timer=setTimeout(() => flush(), delay); };
    const flush = (retry=false) => {
        clearTimeout(timer);
        if (retry) blocked=false;
        if (running) return running;
        if (!dirty || blocked || !enabled()) return Promise.resolve();
        const draft = snapshot();
        if (!draft) return Promise.resolve();
        dirty=false;
        const controller=new AbortController();
        const timeout=setTimeout(() => controller.abort(), 15000);
        running=Promise.resolve().then(() => send(draft, controller.signal)).then(result => saved(draft, result)).catch(error => {
            dirty=true;
            blocked=String(error.message).includes("aktuelle Fassung") || String(error.message).includes("Weiterbearbeiten");
            failed(error);
        }).finally(() => {
            clearTimeout(timeout); running=null;
            if (dirty && !blocked && enabled()) timer=setTimeout(() => flush(), retryDelay);
        });
        return running;
    };
    return {schedule, flush, pause:async () => {clearTimeout(timer); if (running) await running;}, reset:() => {clearTimeout(timer); dirty=false; blocked=false;}};
}
