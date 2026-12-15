// Only runs in the temporary .eprj2 session, after the original snapshot and DRC.
const { path, uuid, ids } = __CLI__.args;
if (!await eda.dmt_Project.waitForReady(path, 15000) ||
    eda.sys_Environment.getEditorCurrentVersion() !== '4.1.126') throw Error('工程或版本不匹配');
const project = await eda.dmt_Project.getCurrentProjectInfo();
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!project || !pcbs.some(p => p.uuid === uuid && p.parentProjectUuid === project.uuid))
    throw Error('副本中未找到指定 PCB');
const tab = await eda.dmt_EditorControl.openDocument(uuid);
if (!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab, 35000)) throw Error('PCB 未就绪');
async function check() {
    const active = await eda.dmt_Pcb.getCurrentPcbInfo();
    if (active?.uuid !== uuid || active.parentProjectUuid !== project.uuid) throw Error('PCB 身份不匹配');
    const parents = (await eda.pcb_PrimitivePour.getAll()).map(x => x.getState_PrimitiveId());
    if (JSON.stringify(parents.sort()) !== JSON.stringify(ids.sort())) throw Error('覆铜父 ID 不符');
}
await check();
const source = await eda.sys_FileManager.getDocumentSource();
async function manufacture() {
    const file = await eda.pcb_ManufactureData.getGerberFile(undefined, false, 'mm');
    if (!source || !file?.size) throw Error('缺少 PCB 源码或制造层');
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(',')[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
    });
}
const cam = await manufacture();
await check();
const rebuilt = (await eda.pcb_PrimitivePour.rebuildAllCopperRegions()).map(o => ({
    parent: o.getState_PourPrimitiveId(),
    layer: o.getState_Layer(),
    fill: o.getState_PourFills().map(x => ({
        path: x.path.getSourceStrictComplex(), strokeWidth: x.lineWidth, fill: x.fill
    }))
}));
await check();
const after = await manufacture();
await check();
return {uuid, source, cam, rebuilt, after};
