// Only called on a private copy in a fresh CLI session.
const {path, uuid, ids, rebuild} = __CLI__.args;
let ready = false;
for (let i = 0; i < 14 && !ready; i++) {
    ready = await eda.dmt_Project.waitForReady(path, 2500);
    if (!ready) await new Promise(r => setTimeout(r, 400));
}
if (!ready || !eda.sys_Environment.isClient() ||
    eda.sys_Environment.getEditorCurrentVersion() !== "4.1.126") throw Error("project or version mismatch");
const p = await eda.dmt_Project.getCurrentProjectInfo();
const docs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!p || !docs?.some(x => x.uuid === uuid && x.parentProjectUuid === p.uuid)) throw Error("document mismatch");
const tab = await eda.dmt_EditorControl.openDocument(uuid);
if (!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab, 35000)) throw Error("PCB not ready");
const board = await eda.dmt_Pcb.getCurrentPcbInfo();
if (board?.uuid !== uuid || board.parentProjectUuid !== p.uuid) throw Error("unexpected PCB");
const parents = (await eda.pcb_PrimitivePour.getAll()).map(v => v.getState_PrimitiveId());
if (JSON.stringify(parents.sort()) !== JSON.stringify(ids.sort())) throw Error("mismatched pours");
const read = ps => ps.map(o => ({
    parent: o.getState_PourPrimitiveId(),
    layer: o.getState_Layer(),
    fill: o.getState_PourFills().map(x => ({
        path: x.path.getSourceStrictComplex(), strokeWidth: x.lineWidth, fill: x.fill
    }))
}));
const current = read(await eda.pcb_PrimitivePoured.getAll());
if (rebuild === "inspect") return {project: {uuid: p.uuid, name: p.name}, board, reloaded: current};
if (rebuild) {
    const rebuilt = read(await eda.pcb_PrimitivePour.rebuildAllCopperRegions());
    if (!rebuilt.length) return {project: {uuid: p.uuid, name: p.name}, board, before: current, rebuilt, save: null};
    const save = await eda.pcb_Document.save();
    if (save !== true) throw Error("save failed");
    return {project: {uuid: p.uuid, name: p.name}, board, before: current, rebuilt, save};
}
const drc = await eda.pcb_Drc.check(true, false, false);
if (drc !== true) return {project: {uuid: p.uuid, name: p.name}, board, reloaded: current, drc};
const file = await eda.pcb_ManufactureData.getGerberFile(undefined, false, 'mm');
if (!file?.size) throw Error("empty Gerber");
const b64 = await new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result.split(',')[1]);
    r.onerror = reject;
    r.readAsDataURL(file);
});
return {project: {uuid: p.uuid, name: p.name}, board, reloaded: current, drc, gerberBytes: file.size, b64};
