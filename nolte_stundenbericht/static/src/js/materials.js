document.addEventListener("DOMContentLoaded", () => {
    const app = document.querySelector("#nolte-stundenbericht-mobile");
    if (!app) return;
    const storageKey = "nolte_stundenbericht_materials_v1";
    let materials = [];
    let selectedProductId = null;
    let generation = 0;
    let catalogueError = null;
    const save = () => localStorage.setItem(storageKey, JSON.stringify(materials));
    const changed = () => { save(); window.dispatchEvent(new Event("nolte:report-content-changed")); };
    const list = app.querySelector("[data-material-list]");
    const status = document.createElement('p');
    status.className = 'small text-muted'; list.before(status);
    const zero = document.createElement('button'); zero.type='button'; zero.className='btn btn-sm btn-outline-secondary';
    zero.textContent='Nicht verwendete Positionen auf 0 setzen'; list.before(zero);
    const editable = () => !window.nolteStundenbericht?.getCurrentReport?.() || ['draft','returned'].includes(window.nolteStundenbericht.getCurrentReport().state);
    const render = () => {
        list.replaceChildren();
        zero.hidden=!materials.some(item=>item.sourceSaleLineId && item.consumptionRecorded===false);
        zero.disabled=!editable();
        materials.forEach((item, index) => {
            const row = document.createElement("div");
            row.className = "border-top py-2";
            const label = document.createElement("div");
            label.textContent = `${item.name}${item.note ? ` (${item.note})` : ""}`;
            const details=document.createElement('div'); details.className='small text-muted';
            const detail=()=>{details.textContent=item.sourceSaleLineId ? `Mitgeliefert: ${item.suppliedQuantity} ${item.unit} · In anderen Berichten verbraucht: ${item.consumedElsewhere || 0} · Rest: ${Math.max(0,Number(item.suppliedQuantity)-Number(item.consumedElsewhere||0)-Number(item.quantity||0))} ${item.unit}` : 'Zusätzlicher Artikel';}; detail();
            const caption=document.createElement('label'); caption.textContent=`Verbraucht (${item.unit})`;
            const input=document.createElement('input'); input.type='number'; input.min='0'; input.step='any'; input.className='form-control'; input.style.maxWidth='180px';
            input.placeholder='Verbrauch eintragen'; input.value=item.consumptionRecorded===false || item.quantity===null ? '' : item.quantity;
            input.disabled=!editable(); caption.append(input);
            input.oninput=()=>{item.quantity=input.value===''?null:Number(input.value); item.consumptionRecorded=input.value!==''; detail(); changed();};
            row.append(label,details,caption);
            if(!item.sourceSaleLineId){
                const remove=document.createElement('button'); remove.type='button'; remove.className='btn btn-sm btn-link text-danger'; remove.textContent='Entfernen'; remove.disabled=!editable();
                remove.onclick=()=>{materials.splice(index,1);changed();render();};row.append(remove);
            }
            list.append(row);
        });
    };
    zero.onclick=()=>{for(const item of materials)if(item.sourceSaleLineId && item.consumptionRecorded===false){item.quantity=0;item.consumptionRecorded=true;}changed();render();};
    const refresh = async () => {
        let context=window.nolteStundenbericht?.getMaterialContext?.();
        if(!context || context.busy || !editable())return;
        if(!context.mobileUuid && !context.taskId)return;
        if(!context.mobileUuid){await window.nolteStundenbericht.ensureDraft();context=window.nolteStundenbericht.getMaterialContext();}
        const token=++generation;
        try{
            const response=await fetch('/nolte_stundenbericht/api/v1/reports/supplied-materials',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({jsonrpc:'2.0',method:'call',id:Date.now(),params:{mobile_uuid:context.mobileUuid,task_id:context.taskId||null}})});
            const body=await response.json();if(body.error)throw Error(body.error.data?.message||body.error.message);
            if(token!==generation || !editable() || window.nolteStundenbericht.getMaterialContext().mobileUuid!==context.mobileUuid)return;
            const before=JSON.stringify(materials);
            const catalogue=body.result; const ids=new Set(catalogue.lines.map(line=>line.sourceSaleLineId));
            if(materials.some(item=>item.sourceSaleLineId && !ids.has(item.sourceSaleLineId)))throw Error('Die Auftragszuordnung wurde geändert. Bitte die vorhandenen Materialeingaben im Büro prüfen.');
            for(const line of catalogue.lines){
                const existing=materials.find(item=>item.sourceSaleLineId===line.sourceSaleLineId);
                if(existing)Object.assign(existing,line);
                else materials.push({...line,materialUuid:`supply-${line.sourceSaleLineId}-${context.mobileUuid}`,quantity:null,consumptionRecorded:false});
            }
            catalogueError=null;status.textContent=catalogue.orderName?`Mitgeliefertes Material aus ${catalogue.orderName}. Bitte den tatsächlichen Verbrauch eintragen; 0 = nicht verwendet.`:'';
            if(before!==JSON.stringify(materials))changed();render();
        }catch(error){if(token!==generation)return;catalogueError=error;status.textContent=`Mitgeliefertes Material konnte nicht geprüft werden: ${error.message}`;throw error;}
    };
    for(const name of ['nolte:draft-loaded','nolte:report-updated','nolte:material-context-changed'])window.addEventListener(name,()=>refresh().catch(()=>{}));
    app.querySelector("[data-material-add]").onclick = () => {
        const name = app.querySelector("[data-material-name]").value.trim();
        if (!name) return;
        if(!editable())return;
        const matching=materials.filter(item=>item.sourceSaleLineId && item.productId===selectedProductId);
        if(matching.length>1){status.textContent='Bitte den Verbrauch direkt bei der passenden mitgelieferten Position eintragen.';return;}
        if(matching.length){matching[0].quantity=Number(matching[0].quantity||0)+Number(app.querySelector('[data-material-quantity]').value||0);matching[0].consumptionRecorded=true;}
        else materials.push({consumptionRecorded:true,materialUuid: window.nolteUuid(), productId: selectedProductId, name, quantity: Number(app.querySelector("[data-material-quantity]").value || 0), unit: app.querySelector("[data-material-unit]").value.trim() || "Stk.", note: app.querySelector("[data-material-note]").value.trim()});
        app.querySelector("[data-material-name]").value = "";
        app.querySelector("[data-material-quantity]").value = "1";
        app.querySelector("[data-material-note]").value = "";
        selectedProductId = null;
        save(); render(); window.dispatchEvent(new Event("nolte:report-content-changed"));
    };
    const searchInput = app.querySelector("[data-product-search]");
    const results = app.querySelector("[data-product-results]");
    const search = async () => {
        const query = searchInput.value.trim();
        results.replaceChildren();
        if (query.length < 2) {
            const hint = document.createElement("div");
            hint.className = "list-group-item text-muted";
            hint.textContent = "Bitte mindestens zwei Zeichen eingeben.";
            results.append(hint); results.classList.remove("d-none");
            return;
        }
        const response = await fetch("/nolte_stundenbericht/api/v1/products/search", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({jsonrpc: "2.0", method: "call", id: Date.now(), params: {query}})});
        const body = await response.json();
        if (body.error) throw Error(body.error.data?.message || body.error.message);
        results.replaceChildren();
        for (const product of body.result || []) {
            const item = document.createElement("button"); item.type = "button"; item.className = "list-group-item list-group-item-action"; item.textContent = product.name;
            item.onclick = () => { selectedProductId = product.id; app.querySelector("[data-material-name]").value = product.name; app.querySelector("[data-material-unit]").value = product.unit || "Stk."; searchInput.value = ""; results.classList.add("d-none"); };
            results.append(item);
        }
        if (!results.childElementCount) {
            const empty = document.createElement("div");
            empty.className = "list-group-item text-muted";
            empty.textContent = "Keine passenden Odoo-Artikel gefunden.";
            results.append(empty);
        }
        results.classList.remove("d-none");
    };
    const showSearchError = error => {
        results.replaceChildren();
        const item = document.createElement("div");
        item.className = "list-group-item text-danger";
        item.textContent = `Artikelsuche nicht möglich: ${error.message}`;
        results.append(item); results.classList.remove("d-none");
    };
    app.querySelector("[data-product-search-button]").onclick = () => search().catch(showSearchError);
    searchInput.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); search().catch(() => null); } });
    let searchDelay;
    searchInput.addEventListener("input", () => {
        clearTimeout(searchDelay);
        if (searchInput.value.trim().length < 2) { results.classList.add("d-none"); return; }
        searchDelay = setTimeout(() => search().catch(showSearchError), 350);
    });
    const previousFetch = window.fetch;
    window.fetch = async (...args) => {
        if (String(args[0]).includes("/reports/upsert") && args[1]?.body) {
            const request = JSON.parse(args[1].body);
            if (!request.params.payload.materials) request.params.payload.materials = materials;
            args[1] = {...args[1], body: JSON.stringify(request)};
        }
        return previousFetch(...args);
    };
    window.addEventListener("nolte:new-report", () => { generation++; catalogueError=null;status.textContent=""; materials = []; localStorage.removeItem(storageKey); render(); });
    window.nolteStundenbericht = window.nolteStundenbericht || {};
    window.nolteStundenbericht.materials = {
        ready: refresh,
        validate: () => {
            if(catalogueError)throw catalogueError;
            for(const item of materials){
                if(item.consumptionRecorded===false || item.quantity===null || !Number.isFinite(Number(item.quantity)) || Number(item.quantity)<0 || (!item.sourceSaleLineId && Number(item.quantity)<=0))throw Error(`Bitte den Verbrauch für „${item.name}“ eintragen. 0 bedeutet nicht verwendet.`);
            }
        },
        export: () => materials.map(item => ({...item})),
        import: items => { generation++; catalogueError=null; materials = (items || []).map(item => ({...item, materialUuid: item.materialUuid || window.nolteUuid()})); selectedProductId = null; save(); render(); },
    };
    render();
});
