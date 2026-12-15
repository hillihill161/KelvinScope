// Read only the temporary project selected by the CLI. No source edits or saves.
const { path } = __CLI__.args;
let ready = false;
for (let i = 0; i < 18 && !ready; i++) {
    ready = await eda.dmt_Project.waitForReady(path, 1800);
    if (!ready) await new Promise(resolve => setTimeout(resolve, 400));
}
if (!ready || !eda.sys_Environment.isClient()) throw Error('工程副本未就绪');
const project = await eda.dmt_Project.getCurrentProjectInfo();
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
if (!project?.uuid || ![...pcbs, ...schematics].every(o => o.parentProjectUuid === project.uuid))
    throw Error('工程树与当前工程不匹配');
const file = await eda.sys_FileManager.getProjectFile('snapshot', undefined, 'epro2');
if (!file?.size) throw Error('工程导出为空，请检查工程下载权限');
const boards = [];
for (const doc of pcbs) {
    const tab = await eda.dmt_EditorControl.openDocument(doc.uuid);
    if (!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab, 35000))
        throw Error('PCB 打开失败 ' + doc.uuid);
    const active = await eda.dmt_Pcb.getCurrentPcbInfo();
    if (active?.uuid !== doc.uuid || active.parentProjectUuid !== project.uuid)
        throw Error('PCB 身份不匹配');
    const components = await eda.pcb_PrimitiveComponent.getAll();
    const pins = [];
    for (const c of components) {
        for (const p of await c.getAllPins()) {
            pins.push({
                component: c.getState_PrimitiveId(), ref: c.getState_Designator(),
                id: p.getState_PrimitiveId(), num: String(p.getState_PadNumber()),
                net: p.getState_Net() ?? '', layer: p.getState_Layer(),
                xy_mil: [p.getState_X(), p.getState_Y()]
            });
        }
    }
    const pours = (await eda.pcb_PrimitivePour.getAll()).map(x => x.getState_PrimitiveId());
    const poured = (await eda.pcb_PrimitivePoured.getAll()).length;
    const drc = await eda.pcb_Drc.check(true, false, false);
    const errors = drc === false ? await eda.pcb_Drc.check(true, false, true) : [];
    boards.push({
        uuid: doc.uuid, pins, pours, poured, drc,
        components: components.map(c => c.getState_PrimitiveId()),
        errors: errors.map(e => ({name: e.name, count: e.count}))
    });
}
if ((await eda.dmt_Project.getCurrentProjectInfo())?.uuid !== project.uuid)
    throw Error('导出期间工程已切换');
const payload = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(',')[1]);
    reader.onerror = reject;
    reader.readAsDataURL(file);
});
return {
    version: eda.sys_Environment.getEditorCurrentVersion(),
    boards, schematics: schematics.map(x => x.uuid),
    pages: pages.map(x => ({uuid: x.uuid, schematic: x.parentSchematicUuid})),
    payload
};
