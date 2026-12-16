// Query a local, single-board copy only. No writes, imports or saves.
const {path}=__CLI__.args;
let ready=false;
for(let i=0; i<18 && !ready; ++i) {
    ready=await eda.dmt_Project.waitForReady(path,1800);
    if(!ready) await new Promise(resolve=>setTimeout(resolve,400));
}
if(!eda.sys_Environment.isClient() || !ready)
    throw Error('副本尚未就绪');
const project=await eda.dmt_Project.getCurrentProjectInfo();
const pcbs=await eda.dmt_Pcb.getAllPcbsInfo();
const sch=await eda.dmt_Schematic.getAllSchematicsInfo();
const pages=await eda.dmt_Schematic.getAllSchematicPagesInfo();
if(!project?.uuid || pcbs.length!==1 || sch.length!==1 || !pages.length ||
    ![...pcbs,...sch].every(d=>d.parentProjectUuid===project.uuid) ||
    !pages.every(p=>p.parentSchematicUuid===sch[0].uuid)) throw Error('需要单板、单原理图工程');
async function focus(id) {
    const tab=await eda.dmt_EditorControl.openDocument(id);
    if(!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab,35000))
        throw Error('文档未就绪 '+id);
}
await focus(pages[0].uuid);
if((await eda.dmt_Schematic.getCurrentSchematicPageInfo())?.uuid!==pages[0].uuid ||
    !(await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:35000})).ok)
    throw Error('原理图身份或同步异常');
const schematic=await eda.sch_Netlist.getNetlist('JLCEDA');
await focus(pcbs[0].uuid);
if((await eda.dmt_Pcb.getCurrentPcbInfo())?.uuid!==pcbs[0].uuid)
    throw Error('PCB 身份异常');
const pcb=await eda.pcb_Net.getNetlist('JLCEDA');
if((await eda.dmt_Project.getCurrentProjectInfo())?.uuid!==project.uuid || !schematic || !pcb)
    throw Error('工程切换或网表为空');
return {version:eda.sys_Environment.getEditorCurrentVersion(), uuid:pcbs[0].uuid,
    pages:pages.map(p=>p.uuid), schematic, pcb};
