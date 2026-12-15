const id = __CLI__.args.uuid;
let ready=false;
for(let i=0;i<12 && !ready;i++){
 ready=await eda.dmt_Project.waitForReady(__CLI__.args.path,2500);
 if(!ready)await new Promise(resolve=>setTimeout(resolve,400));
}
if(!ready)throw Error('project not ready '+JSON.stringify(await eda.dmt_Project.getCurrentProjectInfo()));
const project = await eda.dmt_Project.getCurrentProjectInfo();
const docs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!project || !docs?.some(d=>d.uuid===id && d.parentProjectUuid===project.uuid)) throw Error(JSON.stringify([project?.uuid,docs]));
const tab = await eda.dmt_EditorControl.openDocument(id);
if(!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab,25000)) throw Error('PCB not ready');
if((await eda.dmt_Pcb.getCurrentPcbInfo())?.uuid!==id) throw Error('wrong PCB');
const read = (p,keys)=>Object.fromEntries(keys.split(' ').map(k=>[k,p['getState_'+k]()]));
const components=[];
for(const c of await eda.pcb_PrimitiveComponent.getAll()){
 const pins=await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.getState_PrimitiveId());
 components.push({...read(c,'PrimitiveId Designator X Y Rotation Layer'),pads:pins.map(p=>read(p,'PrimitiveId PadNumber Net X Y Layer Rotation Pad Hole'))});
}
const lines=(await eda.pcb_PrimitiveLine.getAll()).map(p=>read(p,'PrimitiveId Net Layer StartX StartY EndX EndY LineWidth'));
const vias=(await eda.pcb_PrimitiveVia.getAll()).map(p=>read(p,'PrimitiveId Net X Y Diameter HoleDiameter'));
const pours=(await eda.pcb_PrimitivePoured.getAll()).map(p=>({...read(p,'PourPrimitiveId Layer'),count:p.getState_PourFills().length}));
const nets=await eda.pcb_Net.getAllNetsName();
const file=await eda.pcb_ManufactureData.getGerberFile(undefined,false,'mm');
if(!file?.size) throw Error('empty Gerber');
const zip=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result.split(',')[1]);r.onerror=reject;r.readAsDataURL(file)});
return {id,components,lines,vias,pours,nets,zip};
