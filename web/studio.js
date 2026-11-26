"use strict";

const $ = id => document.getElementById(id);
const node = (tag, value="", className="") => {
  const el = document.createElement(tag);
  if (value !== "") el.textContent = value;
  if (className) el.className = className;
  return el;
};
const state = {shot:null, assets:[], shots:[], tools:[], presets:{}, takes:[], frame:null,
  layer:null, asset:null, tab:"stage", tool:"slate-join", imagePreview:null, pointer:null,
  playing:null, dialogAction:null, notice:null, repCopies:[], repPlan:null};

function notify(message, error=false) {
  const bar = $("notice");
  bar.textContent = message;
  bar.classList.remove("hidden");
  bar.classList.toggle("error",error);
  clearTimeout(state.notice);
  state.notice = setTimeout(() => bar.classList.add("hidden"), 4600);
}
function run(operation) {
  return (...args) => {
    try {
      return Promise.resolve(operation(...args)).catch(error => notify(error.message,true));
    } catch (error) {
      notify(error.message,true);
      return Promise.resolve();
    }
  };
}
async function fetchData(path, options={}) {
  const {data, ...settings} = options;
  if (data !== undefined) {
    settings.headers = {"Content-Type":"application/json",...settings.headers};
    settings.body = JSON.stringify(data);
  }
  const response = await fetch(path,settings);
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.error || `Request failed (${response.status}).`);
  }
  return response;
}
async function json(path, options) {
  return (await fetchData(path,options)).json();
}
const endpoint = suffix => `/api/shots/${state.shot.id}${suffix}`;
const currentLayer = () => state.shot?.scene.layers.find(layer => layer.id === state.layer);
const activeKey = () => currentLayer()?.keys.filter(key => key.frame <= state.frame).at(-1);
const sourceURL = (id,width=900) => endpoint(`/image/${id}?width=${width}`);

function option(val,text,selected=false) {
  const item = node("option",text); item.value=val; item.selected=selected; return item;
}
function populate(control, choices, selected, vacant) {
  control.replaceChildren();
  if (vacant !== undefined) control.append(option("",vacant,!selected));
  choices.forEach(([key,description]) => control.append(option(key,description,key===selected)));
}
function simple(className, val) {
  const p=node("p",val,className);
  return p;
}
function button(label, callback, className="quiet", aria=label) {
  const control=node("button",label,className);
  control.type="button"; control.setAttribute("aria-label",aria);
  control.addEventListener("click",run(callback));
  return control;
}
function stopPlay() {
  clearInterval(state.playing); state.playing=null;
  $("play").textContent="▶"; $("play").setAttribute("aria-label","Play timeline");
}
function setTab(name) {
  state.tab=name;
  document.querySelectorAll("[data-tab]").forEach(control => {
    control.toggleAttribute("aria-current",control.dataset.tab===name);
    if (control.dataset.tab===name) control.setAttribute("aria-current","page");
  });
  ["stage","take","inspect","export"].forEach(key => $(`panel-${key}`).classList.toggle("hidden",key!==name));
  if (name === "take" && state.shot) run(async () => {await refreshTakes(); renderTakes();})();
  if (name === "inspect") renderToolFields();
}
async function refreshShots() {
  state.shots=(await json("/api/shots")).shots;
  renderShots();
}
async function refreshTakes() {
  state.takes=state.shot ? (await json(endpoint("/takes"))).takes : [];
}
function renderShots() {
  const view=$("shots"); view.replaceChildren();
  if (!state.shots.length) view.append(simple("empty-list","No shots saved."));
  for (const shot of state.shots) {
    const control=button(shot.name, async () => open(shot.id),"shot-item");
    control.classList.toggle("selected",shot.id===state.shot?.id);
    view.append(control);
  }
}
function renderLayers() {
  const view=$("layers"); view.replaceChildren();
  if (!state.shot?.scene.layers.length) view.append(simple("empty-list","Add layers to place source images."));
  const scene=state.shot?.scene;
  if (!scene) return;
  for (const layer of [...scene.layers].reverse()) {
    const line=node("div","","layer-item"+(layer.id===state.layer?" selected":""));
    const dot=node("span","",`layer-dot ${layer.role}`);
    const title=button(layer.name,()=>selectLayer(layer.id),"layer-name",`Select ${layer.name}`);
    const acts=node("div","","layer-act");
    const visible=button(layer.visible?"◉":"○",async () => {
      const draft=structuredClone(state.shot.scene);
      const picked=draft.layers.find(item=>item.id===layer.id);
      picked.visible=!picked.visible;
      await saveScene(draft,"Layer visibility saved.");
    },"",`${layer.visible?"Hide":"Show"} ${layer.name}`);
    const edit=button("⋯",()=>layerDialog(layer),"",`Settings for ${layer.name}`);
    acts.append(visible,edit); line.append(dot,title,acts); view.append(line);
  }
}
function renderAssets() {
  const view=$("assets"); view.replaceChildren();
  if (!state.assets.length) view.append(simple("empty-list","Import a PNG, JPEG, TIFF or WebP."));
  for (const asset of state.assets.filter(item=>item.kind!=="capture")) {
    const thumb=node("img"); thumb.src=sourceURL(asset.id,80); thumb.alt="";
    thumb.loading="lazy";
    const copy=node("span"); copy.append(node("span",asset.name,"asset-file"),
      node("span",`${asset.width} × ${asset.height} · ${asset.origin}`,"asset-type"));
    const control=button("",()=>{
      state.asset=asset.id;
      $("viewport-mode").value="source";
      clearPreview(); renderAssets(); renderToolFields(); refreshImage();
    },"asset-card"+(asset.id===state.asset?" selected":""),`Preview ${asset.name}`);
    control.append(thumb,copy); view.append(control);
  }
}
function renderTimeline(scroll=false) {
  const view=$("frame-strip"); view.replaceChildren();
  const s=state.shot?.scene;
  if (!s) { $("frame-count").textContent="Frame —"; return; }
  for (let frame=s.first; frame<=s.last; frame++) {
    const key=currentLayer()?.keys.find(item=>item.frame===frame);
    const control=button("",()=>moveFrame(frame),
      "frame-button"+(key?" key":"")+(key?.evidence==="reference"?" reference":"")+(state.frame===frame?" selected":""),
      `Frame ${frame}`);
    control.append(node("span"),node("span",String(frame)));
    control.setAttribute("aria-pressed",String(frame===state.frame));
    view.append(control);
  }
  $("frame-count").textContent=`Frame ${state.frame} / ${s.last}`;
  if (scroll) {
    const active=view.querySelector(".selected");
    if (active) {
      const left=active.offsetLeft-view.offsetLeft;
      if (left<view.scrollLeft || left+active.clientWidth>view.scrollLeft+view.clientWidth) {
        view.scrollLeft=Math.max(0,left-view.clientWidth/2);
      }
    }
  }
}
function renderPlacement() {
  const layer=currentLayer(), cue=activeKey();
  const choices=state.assets.map(item=>[item.id,item.name]);
  populate($("placement-asset"),choices,cue?.asset,"No image");
  const pose=cue?.pose || {x:0,y:0,angle:0,scale:1,opacity:1,flip:false};
  for (const key of ["x","y","angle","scale","opacity"]) $(`pose-${key}`).value=pose[key];
  $("pose-flip").checked=pose.flip;
  $("pose-interpolation").value=cue?.inbetween || "hold";
  $("placement-kind").value=cue?.evidence || "original";
  $("key-note").value=cue?.frame===state.frame?cue.note:"";
  const moveDisabled=!layer || layer.locked;
  $("placement").querySelectorAll("input,select,button").forEach(control=>{control.disabled=moveDisabled;});
  $("delete-key").disabled=moveDisabled || cue?.frame!==state.frame;
  $("placement-message").textContent=!layer?"Choose a layer and an imported image.":layer.locked?
    `${layer.name} is locked.`:cue?.frame===state.frame?`${layer.name} · key at frame ${state.frame}`:
    cue?`${layer.name} · continues from frame ${cue.frame}`:`${layer.name} · no image at frame ${state.frame}`;
  renderRepSwap();
}

function repSpanList() {
  const scene=state.shot?.scene;
  if (!scene || !state.layer) return [];
  const top=(scene.representatives||[]).filter(s=>s.layer===state.layer);
  const layer=currentLayer();
  const nested=(layer?.representatives||[]).map(s=>({...s,layer:state.layer}));
  const seen=new Set(); const all=[];
  for (const span of [...top,...nested]) {
    const key=`${span.start}-${span.end}-${span.asset}-${span.source_asset||""}`;
    if (!seen.has(key)) {seen.add(key); all.push(span);}
  }
  return all.sort((a,b)=>a.start-b.start);
}
function renderRepSwap() {
  const select=$("rep-asset");
  if (!select) return;
  const choices=state.assets.map(item=>[item.id,item.name]);
  const planned=state.repPlan?.assignment;
  populate(select,choices,planned?.asset || $("rep-asset").value || activeKey()?.asset,"Choose image");
  if (planned?.origin) {$("rep-ox").value=planned.origin[0]??0;$("rep-oy").value=planned.origin[1]??0;state.repPlan=null;}
  if ($("rep-start").value==="") $("rep-start").value=state.frame ?? "";
  if ($("rep-end").value==="") $("rep-end").value=state.frame ?? "";
  const view=$("rep-spans"); view.replaceChildren();
  const spans=repSpanList();
  for (const span of spans) {
    const asset=state.assets.find(a=>a.id===span.asset);
    const row=node("div","","rep-span-row");
    row.append(node("span",`#${span.start}–${span.end} · ${asset?.name||span.asset} · origin ${span.origin?.[0]??0},${span.origin?.[1]??0}`));
    const del=button("Remove",async()=>{
      const result=await json(endpoint("/representatives/remove"),
        {method:"POST",data:{layer:state.layer,start:span.start,end:span.end,revision:state.shot.revision}});
      absorb(result); notify("Representative interval removed; keys unchanged.");
    },"quiet","Remove representative interval");
    row.append(del); view.append(row);
  }
  $("rep-apply").disabled=!state.layer;
}
async function applyRepSwap() {
  if (!state.layer) {notify("Choose a layer first.",true);return;}
  const asset=$("rep-asset").value;
  if (!asset) {notify("Choose a representative image.",true);return;}
  const start=Number($("rep-start").value), end=Number($("rep-end").value);
  if (!Number.isInteger(start)||!Number.isInteger(end)||end<start)
    {notify("Give a valid first and last frame.",true);return;}
  const body={layer:state.layer,start,end,asset,
    origin:[Number($("rep-ox").value||0),Number($("rep-oy").value||0)],revision:state.shot.revision};
  const result=await json(endpoint("/representatives/apply"),{method:"POST",data:body});
  absorb(result);
  if (result.adopted) notify("Representative applied to the interval; original keys retained.");
  else notify((result.reasons||["The exposed region does not match."]).join(" ")+" Original film kept.",true);
}
function renderTakes() {
  const area=$("takes"); area.replaceChildren();
  if (!state.takes.length) area.append(simple("empty-list","No slates in this shot. Upload captures and record their original frame numbers."));
  for (const take of state.takes) {
    const card=node("div","","take-card");
    card.append(node("h2",take.name),simple("",""));
    card.lastChild.textContent=`${take.setup} · ${take.frames.length} captures`;
    const actions=node("div","","actions");
    actions.append(button("Edit slate",()=>takeDialog(take)),button("Contact log",()=>chooseTool("slate-contact",{take:take.name})));
    card.append(actions);
    area.append(card);
  }
}
function renderScene() {
  const scene=state.shot?.scene;
  $("shot-title").textContent=scene?.name || "Paper animation studio";
  const sample=state.assets.some(item=>item.origin==="synthetic" && item.name==="backdrop.png");
  $("shot-detail").textContent=scene?
    `${scene.width} × ${scene.height} px  ·  ${scene.fps} fps  ·  Revision ${state.shot.revision}${sample?"  ·  Synthetic sample":""}`:
    "Load the sample or start with your own captures.";
  for (const id of ["scene-settings","upload","add-layer","show-keynotes","new-take","measure","download-kind","go-first","go-prev","go-next","play"]) $(id).disabled=!scene;
  $("download-first").value=scene?.first ?? "";
  $("download-last").value=scene?.last ?? "";
  renderShots();renderLayers();renderAssets();renderTimeline();renderPlacement();renderTakes();renderToolFields();
  refreshImage();
}
function absorb(result,initial=false) {
  state.shot=result.shot; state.assets=result.assets;
  if (result.presets !== undefined) state.presets=result.presets;
  const scene=state.shot.scene;
  if (initial || !scene.layers.some(layer=>layer.id===state.layer)) {
    state.layer=scene.layers.find(layer=>layer.role==="performer")?.id || scene.layers.at(-1)?.id || null;
  }
  if (initial || !state.assets.some(asset=>asset.id===state.asset)) {
    state.asset=state.assets.find(asset=>asset.kind==="cutout")?.id || state.assets[0]?.id || null;
  }
  if (initial || !state.frame || state.frame<scene.first || state.frame>scene.last) state.frame=scene.first;
  if (initial) {
    clearPreview();
    $("viewport-mode").value="stage";
  }
  renderScene();
}
async function open(id) {
  stopPlay();
  absorb(await json(`/api/shots/${id}`),true);
  await refreshTakes(); renderTakes();
}
async function startDemo() {
  $("demo").disabled=true; $("start-demo").disabled=true;
  try {
    absorb(await json("/api/demo",{method:"POST"}),true);
    await refreshShots(); await refreshTakes();
    renderTakes(); moveFrame(8); setTab("stage"); notify("Sample shot opened.");
  } finally {
    $("demo").disabled=false; $("start-demo").disabled=false;
  }
}
async function saveScene(draft,message) {
  stopPlay();
  const result=await json(endpoint(""),{method:"PUT",data:{revision:state.shot.revision,scene:draft}});
  clearPreview();
  absorb(result);
  await refreshShots();
  if (message) notify(message);
}
function selectLayer(id) {
  state.layer=id;
  renderLayers(); renderTimeline();renderPlacement();renderToolFields();refreshImage();
}
function moveFrame(frame) {
  if (!state.shot) return;
  state.frame=Math.max(state.shot.scene.first,Math.min(state.shot.scene.last,frame));
  clearPreview();renderTimeline(true);renderPlacement();
  if (state.tab==="inspect" && $("tool-frame")) $("tool-frame").value=state.frame;
  refreshImage();
}
function refreshImage() {
  const s=state.shot?.scene, img=$("stage-image");
  $("image-plane").classList.toggle("hidden",!s);
  $("stage-empty").classList.toggle("hidden",!!s);
  $("clear-preview").classList.toggle("hidden",!state.imagePreview);
  if (!s) return;
  if (state.imagePreview) {
    if (img.src !== state.imagePreview.data) img.src=state.imagePreview.data;
    img.alt=state.imagePreview.title;
    $("preview-name").textContent=state.imagePreview.title;
    $("stage-coordinate").textContent=`${state.imagePreview.width} × ${state.imagePreview.height} px`;
    return;
  }
  const mode=$("viewport-mode").value;
  if (mode==="source" && state.asset) {
    const source=state.assets.find(asset=>asset.id===state.asset);
    img.src=sourceURL(source.id);
    img.alt=source.name;
    $("preview-name").textContent=source.name;
    $("stage-coordinate").textContent=`${source.width} × ${source.height} source pixels`;
  } else {
    const layer=mode==="layer" && state.layer?`&layer=${encodeURIComponent(state.layer)}`:"";
    img.src=endpoint(`/frame/${state.frame}/image?revision=${state.shot.revision}${layer}`);
    img.alt=`Frame ${state.frame} of ${s.name}`;
    $("preview-name").textContent=layer?currentLayer().name:"Stage composite";
    $("stage-coordinate").textContent=`${s.width} × ${s.height} stage pixels`;
  }
}
function clearPreview() {
  state.imagePreview=null;
  $("witness-point").classList.add("hidden");
  $("witness-area").classList.add("hidden");
}
function showDialog(title,body,action,caption="Save") {
  $("dialog-title").textContent=title;
  $("dialog-body").replaceChildren(body);
  $("dialog-submit").textContent=caption;
  state.dialogAction=action;
  if (!$("dialog").open) $("dialog").showModal();
}
function inputField(title,id,{value="",type="text",choices=null,step=null,required=false}={}) {
  const label=node("label",title), control=node(choices?"select":"input");
  control.id=id;control.required=required;
  if (choices) populate(control,choices,value);
  else {
    control.type=type;control.value=value;
    if (step !== null) control.step=step;
    if (type==="checkbox") {label.classList.add("check");control.checked=!!value;label.prepend(control);return label;}
  }
  label.append(control);
  return label;
}
const fragment = (...els) => {const f=document.createDocumentFragment();f.append(...els);return f;};
const EDITABLE=["name","width","height","first","last","fps","backdrop"];
function sceneDialog(edit=false) {
  const template=edit?state.shot.scene:{name:"",width:760,height:440,first:1,last:12,fps:12,backdrop:"#202e2e"};
  const fields=fragment(inputField("Shot name","setting-name",{value:template.name,required:true}));
  const grid=node("div","","form-pair");
  const labels={width:"Stage width",height:"Stage height",first:"First frame",last:"Last frame",fps:"Frames per second"};
  for(const field of EDITABLE.slice(1,-1)) grid.append(inputField(labels[field],`setting-${field}`,{
    value:template[field],type:"number",step:field==="fps"?".1":"1",required:true,
  }));
  fields.append(grid,inputField("Studio backing color","setting-backdrop",{value:template.backdrop,type:"color"}));
  showDialog(edit?"Shot settings":"New shot",fields,async () => {
    const values=Object.fromEntries(EDITABLE.map(field=>[field,$(`setting-${field}`).value]));
    if (edit) await saveScene({...template,...values},"Shot settings saved.");
    else {
      absorb({...await json("/api/shots",{method:"POST",data:values}),presets:{}},true);
      state.takes=[];await refreshShots();renderTakes();notify("Shot created.");
    }
  },edit?"Save settings":"Create shot");
}
const roles=[["set","Backdrop"],["performer","Performer"],["prop","Prop"],["overlay","Overlay"]];
function layerDialog(layer=null) {
  const select=state.shot.scene.layers;
  const fields=fragment(
    inputField("Layer name","edit-layer-name",{value:layer?.name || "",required:true}),
    inputField("Layer role","edit-layer-role",{value:layer?.role || "performer",choices:roles}));
  if (layer) {
    fields.append(inputField("Stack position (1 is back)","edit-layer-order",{type:"number",value:select.findIndex(i=>i.id===layer.id)+1,required:true}),
      inputField("Lock placement keys","edit-layer-lock",{type:"checkbox",value:layer.locked}));
    if (!layer.keys.length && !state.shot.scene.notes.some(note=>note.layer===layer.id)) {
      fields.append(button("Remove empty layer",async () => {
        const draft=structuredClone(state.shot.scene);draft.layers=draft.layers.filter(item=>item.id!==layer.id);
        await saveScene(draft,"Empty layer removed.");$("dialog").close();
      }));
    }
  }
  showDialog(layer?"Layer settings":"Add layer",fields,async () => {
    const draft=structuredClone(state.shot.scene);
    const data={name:$("edit-layer-name").value,role:$("edit-layer-role").value};
    if (layer) {
      const existing=draft.layers.splice(draft.layers.findIndex(item=>item.id===layer.id),1)[0];
      const order=Math.min(draft.layers.length,Math.max(0,Number($("edit-layer-order").value)-1));
      draft.layers.splice(order,0,{...existing,...data,locked:$("edit-layer-lock").checked});
      state.layer=existing.id;
    } else {
      state.layer=`layer_${crypto.randomUUID().replaceAll("-","")}`;
      draft.layers.push({id:state.layer,...data,visible:true,locked:false,keys:[]});
    }
    await saveScene(draft,"Layer saved.");
  });
}
function noteDialog() {
  const fields=fragment(...state.shot.scene.notes.map(note=>simple("panel-note",
    `#${note.start}–${note.end} · ${note.disposition} · ${note.reason}`)),
    inputField("First frame","note-start",{type:"number",value:state.frame}),
    inputField("Last frame","note-stop",{type:"number",value:state.frame}),
    inputField("Layer","note-layer",{value:state.layer,choices:[["","Entire shot"],...state.shot.scene.layers.map(layer=>[layer.id,layer.name])]}),
    inputField("Disposition","note-disposition",{value:"review",choices:[["review","Review"],["reshoot","Reshoot"],["cleared","Cleared"]]}),
    inputField("Crew note","note-reason",{required:true}));
  showDialog("Retake notes",fields,async () => {
    const row={start:Number($("note-start").value),end:Number($("note-stop").value),
      layer:$("note-layer").value||null,disposition:$("note-disposition").value,reason:$("note-reason").value};
    const draft=structuredClone(state.shot.scene); draft.notes.push(row);
    await saveScene(draft,"Retake note saved.");
  },"Add note");
}
function uploadDialog() {
  const field=inputField("Source file","upload-file",{type:"file",required:true});
  field.lastChild.accept="image/png,image/jpeg,image/webp,image/tiff";
  const choices=[["cutout","Cutout"],["backdrop","Backdrop"],["capture","Slate capture"],["reference","Reference"]];
  showDialog("Import source image",fragment(field,inputField("Source role","upload-role",{choices,value:"cutout"})),async () => {
    const form=new FormData();
    form.append("file",$("upload-file").files[0]);
    form.append("kind",$("upload-role").value);
    const result=await json(endpoint("/assets"),{method:"POST",body:form});
    state.assets.push(result.asset);state.asset=result.asset.id;
    renderAssets();renderPlacement();renderToolFields();
    await refreshShots();notify("Source image imported.");
  },"Import");
}
function takeDialog(take=null) {
  if (!state.assets.length) {notify("Import a capture before opening a slate.",true);return;}
  const frameRows=node("div","","take-card");
  const appendRow = (entry={original_frame:"",asset:"",note:"",proof:false}) => {
    const row=node("fieldset","","take-card");
    const top=node("div","","form-pair");
    const built=()=> `entry-${crypto.randomUUID()}`;
    top.append(inputField("Original frame",built(),{type:"number",value:entry.original_frame,required:true}),
      inputField("Capture",built(),{choices:[["","Choose image"],...state.assets.filter(asset=>asset.origin!=="derived").map(asset=>[asset.id,asset.name])],value:entry.asset,required:true}));
    row.append(top,inputField("Capture note",built(),{value:entry.note || ""}),
      inputField("Timestamp with offset",built(),{value:entry.time || ""}),
      inputField("Verified on set",built(),{type:"checkbox",value:entry.proof}),
      button("Remove row",()=>{if(frameRows.children.length>1)row.remove();}));
    frameRows.append(row);
  };
  if (take) take.frames.forEach(appendRow); else appendRow();
  const fields=fragment(inputField("Take name","take-name",{value:take?.name || "",required:true}),
    inputField("Camera setup","take-setup",{value:take?.setup || ""}),frameRows,button("Add capture",()=>appendRow()));
  showDialog(take?"Edit capture slate":"New capture slate",fields,async () => {
    const frames=[...frameRows.children].map(row=>{
      const [frame,asset,note,time,proof]=row.querySelectorAll("input,select");
      return {original_frame:frame.value,asset:asset.value,note:note.value,time:time.value,proof:proof.checked};
    });
    const data={name:$("take-name").value,setup:$("take-setup").value,frames};
    await json(endpoint("/takes"),{method:"POST",data});
    await refreshTakes();renderTakes();notify("Capture slate saved.");
  });
}

function archiveDialog() {
  const field=inputField("StageSplice source bundle","archive-file",{type:"file",required:true});
  field.lastChild.accept=".zip,application/zip";
  const fields=fragment(field,inputField("Name for the imported copy","archive-name"));
  showDialog("Import shot ZIP",fields,async () => {
    const body=new FormData();
    body.append("file",$("archive-file").files[0]);
    body.append("name",$("archive-name").value);
    const result=await json("/api/archive",{method:"POST",body});
    absorb({...result,presets:{}},true);
    await refreshShots();
    await refreshTakes();
    renderTakes();
    notify("Shot imported as a new copy.");
  },"Import shot");
}
const captions={frame:"Stage frame",other:"Other stage frame",asset:"Source image",other_asset:"Other source",
  area:"Witness area",other_area:"Second witness area",take:"Capture slate",first_take:"Reference slate",
  second_take:"Moving slate",a:"Reference original frame",b:"Moving original frame",threshold:"Alpha floor",
  layer:"Layer",other_layer:"Other layer",back:"Back layer",front:"Front layer",pair:"Paired points",
  first_anchor:"First source fractions × 9999",second_anchor:"Second source fractions × 9999",
  measure_start:"First measurement point",measure_end:"Last measurement point",width_mm:"Print width in mm",height_mm:"Print height in mm"};
const choicesByTool={
  mode:{ "pair-match":[["shift","Translation"],["rigid","Rigid"],["similarity","Similarity"]],
    "frame-change":[["overlay","Overlay"],["difference","Difference"],["wipe","Wipe"]],
    stability:[["luma","Luma"],["max_rgb","Max RGB"]] },
  show:{"retake-board":[["all","All actions"],["open","Open actions"],["shoot","Shoot"],["review","Review"],["ready","Ready"]]},
  axis:{grain:[["both","Both axes"],["x","Horizontal"],["y","Vertical"]],profile:[["x","Horizontal"],["y","Vertical"]]},
  paper:{"print-layout":[["a4","A4"],["a3","A3"],["letter","Letter"],["tabloid","Tabloid"]]},
  kernel:{reshape:[["lanczos","Lanczos"],["nearest","Nearest"]]},
  coverage:{"disk-mask":[["erase","Erase inside"],["keep","Keep inside"]]},
  evidence:{"slate-witness":[["everything","All captures"],["verified","Only verified captures"]]},
  operation:{choke:[["choke","Choke"],["soften","Soften"]]},
  display:{"light-match":[["difference","Difference"],["corrected","Gain preview"]]},
  connectivity:{"alpha-islands":[["4","4 neighbors"],["8","8 neighbors"]]},
  basis:{"representatives":[["auto","Auto (alpha support)"],["support","Matte support only"],["rectangle","Whole framed rectangle"]],
         "stencils":[["support","Matte support only"],["rectangle","Whole framed rectangle"],["auto","Auto"]]},
};
const switchFields=new Set(["include_props","trim","protect_edge","mirror","smooth","landscape"]);
const coloredFields=new Map([["background","#47a055"],["backing","#f2ebd8"],["dark","#242928"],["light","#ebecdd"],["ink","#34332c"],["paper_tone","#e9dcbb"]]);
const pointFields=new Set(["point","sample","start","end","pivot","first_anchor","second_anchor","measure_start","measure_end"]);
const jsonFields=new Set(["spots","pairs","circles","regions"]);
const proofDownloads={"print-layout":"print-proof","slate-gallery":"slate-proof"};
const titleFor=key=>captions[key]||key.replaceAll("_"," ").replace(/^./, a=>a.toUpperCase());
function toolByKey(){return state.tools.find(item=>item.key===state.tool);}
function listOptions(field) {
  if (field==="asset" || field==="other_asset") return state.assets.map(item=>[item.id,item.name]);
  if (field==="layer" || field==="other_layer" || field==="front" || field==="back") {
    return state.shot?.scene.layers.map(layer=>[layer.id,layer.name]) || [];
  }
  if (["take","first_take","second_take"].includes(field)) return state.takes.map(item=>[item.name,item.name]);
  return null;
}
function groupField(name, keys, values) {
  const set=node("fieldset");set.dataset.group=name;
  set.append(node("legend",titleFor(name)));
  const grid=node("div","","coordinate-fields"+(keys.length===2?" two":""));
  keys.forEach((key,index) => grid.append(inputField(key,`tool-${name}-${index}`,{
    type:"number",step:name==="pivot"?".01":"any",value:values[index]??"",
  })));
  set.append(grid);
  return set;
}
function renderCopiesEditor(initial) {
  if (Array.isArray(initial)) {
    state.repCopies=initial.map(c=>({asset:c.asset||c.id||"",
      ox:c.origin?.[0]??c.ox??c.dx??0, oy:c.origin?.[1]??c.oy??c.dy??0}));
  } else {
    state.repCopies=[];
  }
  const set=node("fieldset","","copies-editor");
  set.append(node("legend","Translated crops and origin offsets"));
  const rows=node("div","","copies-rows");
  function drawRows() {
    rows.replaceChildren();
    state.repCopies.forEach((crop,i)=>{
      const row=node("div","","copy-row");
      const sel=document.createElement("select");
      populate(sel,state.assets.map(a=>[a.id,a.name]),crop.asset,"Choose image");
      sel.addEventListener("change",()=>{crop.asset=sel.value;});
      const ox=inputField("Origin X",`copy-ox-${i}`,{type:"number",step:"1",value:crop.ox});
      const oy=inputField("Origin Y",`copy-oy-${i}`,{type:"number",step:"1",value:crop.oy});
      ox.querySelector("input").addEventListener("input",e=>crop.ox=e.target.value);
      oy.querySelector("input").addEventListener("input",e=>crop.oy=e.target.value);
      row.append(sel,ox,oy,button("×",()=>{state.repCopies.splice(i,1);drawRows();},"quiet","Remove crop"));
      rows.append(row);
    });
  }
  drawRows();
  const add=button("Add translated crop",()=>{
    state.repCopies.push({asset:state.asset||state.assets.find(a=>a.kind==="cutout")?.id||state.assets[0]?.id||"",ox:0,oy:0});
    drawRows();
  },"quiet");
  set.append(rows,add);
  return set;
}
function renderToolFields(vals={}) {
  const tool=toolByKey();const root=$("tool-fields");
  root.replaceChildren();
  $("tool-detail").textContent=tool?.details || "";
  $("derive").classList.toggle("hidden",!tool?.derived);
  $("tool-download").classList.toggle("hidden",!proofDownloads[tool?.key]);
  if (!tool || !state.shot) return;
  $("preset").disabled=!state.presets[tool.key];
  const defaults={frame:state.frame,other:state.frame===state.shot.scene.first?state.shot.scene.last:state.shot.scene.first};
  if (tool.crop_basis==="asset") defaults.asset=state.asset;
  const actual={...defaults,...vals};
  for (const field of tool.fields) {
    let value=actual[field];
    if (field==="copies") { root.append(renderCopiesEditor(value)); continue; }
    const names=field==="area"||field==="other_area"?["X","Y","Width","Height"]:field==="span"?["First","Last"]:pointFields.has(field)?["X","Y"]:null;
    if (names) {
      const ordered=Array.isArray(value)?value:(value?[value.x,value.y,value.width,value.height]:[]);
      root.append(groupField(field,names,ordered));continue;
    }
    if (jsonFields.has(field)) {
      const wrap=node("label",titleFor(field));
      const box=node("textarea");box.id=`tool-${field}`;box.value=value?JSON.stringify(value):"";
      box.placeholder=field==="spots"?"[[120, 80], [182, 96]]":field==="circles"?'[{"point":[30,45],"radius":10}]':'[{"reference":[120,80],"moving":[119,80]}]';
      wrap.append(box);root.append(wrap);continue;
    }
    const select=listOptions(field)||choicesByTool[field]?.[tool.key];
    if (select) {
      if (listOptions(field)) root.append(inputField(titleFor(field),`tool-${field}`,{choices:[["","Choose"],...select],value:value??""}));
      else root.append(inputField(titleFor(field),`tool-${field}`,{choices:select,value:value??select[0][0]}));
      continue;
    }
    const type=switchFields.has(field)?"checkbox":coloredFields.has(field)?"color":"number";
    root.append(inputField(titleFor(field),`tool-${field}`,{type,step:"any",value:value??(coloredFields.get(field)??(["protect_edge","smooth"].includes(field)?true:""))}));
  }
  if (tool.key==="stencils") {
    root.append(renderCopiesEditor(actual.copies));
    const options=node("div","","form-pair");
    options.append(inputField("Color difference limit","rep-color-limit",{type:"number",step:"any",value:actual.color_limit??""}));
    options.append(inputField("Source count cap","rep-source-limit",{type:"number",step:"1",value:actual.source_limit??2}));
    root.append(options);
  }
}
function collectTool() {
  const tool=toolByKey();const values={};
  for (const field of tool.fields) {
    if (field==="copies") continue;
    const group=$("tool-fields").querySelector(`[data-group="${field}"]`);
    if (group) {
      const parts=[...group.querySelectorAll("input")].map(control=>control.value);
      if (parts.every(value=>value==="")) continue;
      if (parts.some(value=>value==="")) throw new Error(`Fill all ${titleFor(field).toLowerCase()} values.`);
      const v=parts.map(Number);
      values[field]=field==="area"||field==="other_area"?{x:v[0],y:v[1],width:v[2],height:v[3]}:v;
      continue;
    }
    const control=$(`tool-${field}`);
    if (control.type==="checkbox") values[field]=control.checked;
    else if (control.value === "") continue;
    else if (jsonFields.has(field)) {
      try {values[field]=JSON.parse(control.value);} catch {throw new Error(`Check the ${titleFor(field).toLowerCase()} coordinates.`);}
    } else if (control.type==="number") values[field]=Number(control.value);
    else values[field]=control.value;
  }
  if (tool && (tool.key==="representatives" || tool.key==="stencils")) {
    const copies=state.repCopies.filter(copy=>copy.asset).map(copy=>
      ({asset:copy.asset,origin:[Number(copy.ox)||0,Number(copy.oy)||0]}));
    if (copies.length) {
      values.copies=copies;
      if (tool.key==="stencils") {
        const colorLimit=$("rep-color-limit")?.value;
        if (colorLimit!=="" && colorLimit!=null) values.color_limit=Number(colorLimit);
        const cap=$("rep-source-limit")?.value;
        if (cap!=="" && cap!=null) values.source_limit=Number(cap);
        if (!values.basis) values.basis="support";
      }
    }
  }
  return values;
}
function chooseTool(key, values=null) {
  state.tool=key;$("tool").value=key;setTab("inspect");clearPreview();refreshImage();
  $("tool-results").replaceChildren();
  renderToolFields(values || state.presets[key] || {});
}
function installTools() {
  const select=$("tool");select.replaceChildren();
  const groups=new Map();
  for(const tool of state.tools) {
    if (!groups.has(tool.group)) {const group=node("optgroup");group.label=tool.group;select.append(group);groups.set(tool.group,group);}
    groups.get(tool.group).append(option(tool.key,tool.title,state.tool===tool.key));
  }
}
function formatValue(raw) {
  if (raw === null || raw === undefined) return "—";
  if (Array.isArray(raw)) return raw.length?raw.map(formatValue).join(" · "):"—";
  if (typeof raw==="boolean") return raw?"Yes":"No";
  if (typeof raw==="object") return Object.values(raw).map(formatValue).join(" × ");
  return String(raw);
}
function showResult(result, title) {
  const root=$("tool-results");root.replaceChildren();
  const metrics=node("div","","result-summary");
  for (const [name,value] of Object.entries(result.summary)) {
    const metric=node("div","","metric");metric.append(node("span",titleFor(name)),node("strong",formatValue(value)));
    metrics.append(metric);
  }
  root.append(metrics); 
  if (result.rows.length) {
    const wrap=node("div","","inspector-table"), table=node("table"), tr=node("tr");
    const header=node("thead"), body=node("tbody");
    tr.append(...result.columns.map(column=>node("th",titleFor(column))));header.append(tr);
    for (const one of result.rows) {
      const row=node("tr");row.append(...result.columns.map(column=>node("td",formatValue(one[column]))));
      body.append(row);
    }
    table.append(header,body);wrap.append(table);root.append(wrap);
  }
  if (result.preview) {
    state.imagePreview={data:result.preview,title,width:result.original_dimensions[0],height:result.original_dimensions[1]};
    refreshImage();
  }
  if (result.plans) root.append(renderPlanCards(result.plans));
}
function chooseRepAssignment(assignment) {
  if (!assignment?.asset) {notify("That plan has no eligible representative for this region.",true);return;}
  state.repPlan={assignment};
  setTab("stage");
  if (!state.layer && state.shot) state.layer=state.shot.scene.layers[0]?.id || null;
  renderLayers();renderTimeline();renderPlacement();
  $("rep-start").value=state.frame; $("rep-end").value=state.frame;
  notify("Representative loaded. Choose the short frame interval in Frame placement.");
}
function renderPlanCards(plans) {
  const wrap=node("div","","plan-cards");
  const descriptions={fewest:"Fewest source images","color":"Best color within source cap"};
  for (const key of ["fewest","color"]) {
    const plan=plans[key]; if (!plan) continue;
    const card=node("div","","plan-card");
    card.append(node("h3",descriptions[key]||key));
    card.append(simple("plan-metric",
      `${plan.source_count} source${plan.source_count===1?"":"s"} · color drift ${plan.total_color_difference??"—"} · ${plan.feasible?"covers all regions":"does not cover every region"}`));
    for (const assignment of plan.assignments||[]) {
      if (!assignment) continue;
      const line=node("div","","plan-assignment");
      line.append(node("span",`${assignment.name||assignment.asset} · origin ${assignment.origin?.[0]??0},${assignment.origin?.[1]??0} · Δ ${assignment.color_difference??"—"}`));
      line.append(button("Use in Frame placement",()=>chooseRepAssignment(assignment),"quiet","Use this representative in Frame placement"));
      card.append(line);
    }
    const first=(plan.assignments||[]).find(Boolean);
    if (first) card.append(button("Adopt this set",()=>chooseRepAssignment(first),"primary"));
    wrap.append(card);
  }
  return wrap;
}
function cropPoint(event) {
  if (state.imagePreview || !state.shot) return null;
  const box=$("stage-image").getBoundingClientRect();
  const mode=$("viewport-mode").value;
  const source=mode==="source"?state.assets.find(asset=>asset.id===state.asset):state.shot.scene;
  if (!source || !box.width || !box.height) return null;
  const fx=Math.max(0,Math.min(.999999,(event.clientX-box.left)/box.width));
  const fy=Math.max(0,Math.min(.999999,(event.clientY-box.top)/box.height));
  return {fx,fy,x:Math.floor(source.width*fx),y:Math.floor(source.height*fy)};
}
function putSelection(name, values) {
  values.forEach((value,i)=>{const input=$(`tool-${name}-${i}`);if(input) input.value=value;});
}
function showDrag(a,b) {
  const overlay=$("witness-area");
  overlay.classList.remove("hidden");
  overlay.style.left=`${100*Math.min(a.fx,b.fx)}%`;
  overlay.style.top=`${100*Math.min(a.fy,b.fy)}%`;
  overlay.style.width=`${100*Math.abs(a.fx-b.fx)}%`;
  overlay.style.height=`${100*Math.abs(a.fy-b.fy)}%`;
}

document.querySelectorAll("[data-tab]").forEach(control => control.addEventListener("click",()=>setTab(control.dataset.tab)));
for (const id of ["demo","start-demo"]) $(id).addEventListener("click",run(startDemo));
$("new-shot").addEventListener("click",()=>sceneDialog());
$("restore").addEventListener("click",archiveDialog);
$("refresh").addEventListener("click",run(refreshShots));
$("scene-settings").addEventListener("click",()=>sceneDialog(true));
$("add-layer").addEventListener("click",()=>layerDialog());
$("upload").addEventListener("click",uploadDialog);
$("show-keynotes").addEventListener("click",noteDialog);
$("new-take").addEventListener("click",()=>takeDialog());
$("dialog-close").addEventListener("click",()=>$("dialog").close());
$("dialog-form").addEventListener("submit",run(async event=>{
  event.preventDefault();
  const action=state.dialogAction;
  if (action) {await action();$("dialog").close();}
}));
$("placement").addEventListener("submit",run(async event=>{
  event.preventDefault();const draft=structuredClone(state.shot.scene);
  const layer=draft.layers.find(item=>item.id===state.layer);
  const pose=Object.fromEntries(["x","y","angle","scale","opacity"].map(name=>[name,$(`pose-${name}`).value]));
  pose.flip=$("pose-flip").checked;
  const key={frame:state.frame,asset:$("placement-asset").value||null,pose,inbetween:$("pose-interpolation").value,
    evidence:$("placement-kind").value,note:$("key-note").value};
  layer.keys=layer.keys.filter(item=>item.frame!==state.frame);layer.keys.push(key);
  await saveScene(draft,"Frame placement saved.");
}));
$("delete-key").addEventListener("click",run(async ()=>{
  const draft=structuredClone(state.shot.scene);
  const layer=draft.layers.find(item=>item.id===state.layer);layer.keys=layer.keys.filter(key=>key.frame!==state.frame);
  await saveScene(draft,"Placement key removed.");
}));
$("rep-apply").addEventListener("click",run(applyRepSwap));
$("viewport-mode").addEventListener("change",()=>{clearPreview();refreshImage();});
$("clear-preview").addEventListener("click",()=>{clearPreview();refreshImage();});
$("go-first").addEventListener("click",()=>moveFrame(state.shot.scene.first));
$("go-prev").addEventListener("click",()=>moveFrame(state.frame-1));
$("go-next").addEventListener("click",()=>moveFrame(state.frame+1));
$("play").addEventListener("click",()=>{
  if (state.playing){stopPlay();return;}
  $("play").textContent="❚❚";$("play").setAttribute("aria-label","Pause timeline");
  state.playing=setInterval(()=>moveFrame(state.frame===state.shot.scene.last?state.shot.scene.first:state.frame+1),
    Math.max(125,1000/state.shot.scene.fps));
});
$("tool").addEventListener("change",()=>chooseTool($("tool").value));
$("preset").addEventListener("click",()=>renderToolFields(state.presets[state.tool]||{}));
$("tool-form").addEventListener("submit",run(async event=>{
  event.preventDefault();const tool=toolByKey();
  const reply=await json(endpoint(`/inspect/${tool.key}`),{method:"POST",data:collectTool()});
  if(state.tool===tool.key)showResult(reply,tool.title);
}));
$("derive").addEventListener("click",run(async ()=>{
  const tool=toolByKey();
  const result=await json(endpoint(`/working-copy/${tool.derived}`),{method:"POST",data:collectTool()});
  state.assets.push(result.asset);renderAssets();renderPlacement();notify("Working copy saved as a separate source.");
}));
$("tool-download").addEventListener("click",run(async ()=>{
  const file=proofDownloads[state.tool];
  if (file) await captureDownload(file,collectTool());
}));
async function captureDownload(kind,data) {
  const response=await fetchData(endpoint(`/download/${kind}`),{method:"POST",data});
  const anchor=node("a");
  const url=URL.createObjectURL(await response.blob());
  anchor.href=url;
  anchor.download=(response.headers.get("Content-Disposition")||"").match(/filename="?([^";]+)/)?.[1]||"stage-export";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
  notify("Export ready.");
}
$("download-form").addEventListener("submit",run(async event=>{
  event.preventDefault();
  if (!state.shot) return;
  const kind=$("download-kind").value;
  const data={frame:state.frame,span:[Number($("download-first").value),Number($("download-last").value)]};
  if (kind==="contact") data.style=$("download-contact-png").checked?"png":"pdf";
  if (kind==="frame" || kind==="frames") data.style=$("download-background").checked?"studio":"alpha";
  if (kind==="source") data.all_sources=$("download-all-sources").checked;
  await captureDownload(kind,data);
}));
$("image-plane").addEventListener("pointerdown",event=>{
  if(state.tab!=="inspect")return;
  const start=cropPoint(event);if(!start)return;
  state.pointer=start;$("image-plane").setPointerCapture(event.pointerId);
});
$("image-plane").addEventListener("pointermove",event=>{
  if(!state.pointer)return;
  const current=cropPoint(event);if(current&&toolByKey()?.fields.includes("area"))showDrag(state.pointer,current);
});
$("image-plane").addEventListener("pointerup",event=>{
  const first=state.pointer;state.pointer=null;if(!first)return;
  const last=cropPoint(event);if(!last)return;
  const tool=toolByKey();
  if(tool?.fields.includes("area") && (Math.abs(last.x-first.x)>3 || Math.abs(last.y-first.y)>3)) {
    putSelection("area",[Math.min(first.x,last.x),Math.min(first.y,last.y),Math.abs(first.x-last.x)+1,Math.abs(first.y-last.y)+1]);
    showDrag(first,last);return;
  }
  const target=tool?.fields.includes("point")?"point":tool?.fields.includes("sample")?"sample":null;
  if (!target) return;
  putSelection(target,[last.x,last.y]);const marker=$("witness-point");
  marker.style.left=`${100*last.fx}%`;marker.style.top=`${100*last.fy}%`;marker.classList.remove("hidden");
});
$("image-plane").addEventListener("pointercancel",()=>{state.pointer=null;});
run(async () => {
  state.tools=(await json("/api/tools")).tools;
  installTools(); await refreshShots();
  if (state.shots.length) await open(state.shots[0].id);else renderScene();
})();
