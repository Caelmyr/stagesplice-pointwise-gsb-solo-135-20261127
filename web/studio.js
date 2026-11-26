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
  playing:null, dialogAction:null, notice:null,
  holdDraft:null, holdResult:null, holdChoice:"keep", holdPlan:null};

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
  const marked=parseFrameText($("gif-inspect-frames")?.value);
  for (let frame=s.first; frame<=s.last; frame++) {
    const key=currentLayer()?.keys.find(item=>item.frame===frame);
    const control=button("",()=>moveFrame(frame),
      "frame-button"+(key?" key":"")+(key?.evidence==="reference"?" reference":"")+(state.frame===frame?" selected":"")+(marked.includes(frame)?" inspect-mark":""),
      `Frame ${frame}${marked.includes(frame)?" marked for inspection":""}`);
    if (marked.includes(frame)) control.setAttribute("data-inspect","1");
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
  gifOptionsVisible(); syncGifPlanStatus();
  renderShots();renderLayers();renderAssets();renderTimeline();renderPlacement();renderTakes();renderToolFields();
  refreshImage();
}
function absorb(result,initial=false) {
  state.shot=result.shot; state.assets=result.assets;
  if (result.presets !== undefined) state.presets=result.presets;
  if (initial) { state.holdDraft=null; state.holdResult=null; state.holdPlan=null; state.holdChoice="keep"; }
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
};
const switchFields=new Set(["include_props","trim","protect_edge","mirror","smooth","landscape"]);
const coloredFields=new Map([["background","#47a055"],["backing","#f2ebd8"],["dark","#242928"],["light","#ebecdd"],["ink","#34332c"],["paper_tone","#e9dcbb"]]);
const pointFields=new Set(["point","sample","start","end","pivot","first_anchor","second_anchor","measure_start","measure_end"]);
const jsonFields=new Set(["spots","pairs","circles"]);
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
  if (tool.key==="hold-plan") {
    $("measure").classList.remove("hidden");
    $("measure").textContent="Compare plans";
    mountHoldPlanner(root, vals);
    return;
  }
  $("measure").classList.remove("hidden");
  $("measure").textContent="Run inspection";
  for (const field of tool.fields) {
    let value=actual[field];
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
  if (tool.key==="holds") mountHoldPlanner(root, vals);
}
function collectTool() {
  const tool=toolByKey();const values={};
  for (const field of tool.fields) {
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
    if (!control) continue;
    if (control.type==="checkbox") values[field]=control.checked;
    else if (control.value === "") continue;
    else if (jsonFields.has(field)) {
      try {values[field]=JSON.parse(control.value);} catch {throw new Error(`Check the ${titleFor(field).toLowerCase()} coordinates.`);}
    } else if (control.type==="number") values[field]=Number(control.value);
    else values[field]=control.value;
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
}

// ---------------------------------------------------------------------------
// Exposure-hold planner (segment totals, beats, two optimization plans)
// ---------------------------------------------------------------------------

function parseFrameText(text) {
  return String(text ?? "").split(/[\s,;]+/)
    .map(part=>part.trim()===""?NaN:Number(part))
    .filter(n=>Number.isInteger(n) && n>=1);
}
function holdNum(value) {
  if (value==="" || value===null || value===undefined) return undefined;
  const n=Number(value);
  return Number.isFinite(n) ? n : undefined;
}
function defaultHoldDraft() {
  const s=state.shot.scene;
  const perf=s.layers.find(l=>l.role==="performer") || s.layers[0];
  const other=s.layers.find(l=>l.id!==perf?.id && l.role!=="set") || s.layers[1] || perf;
  const natural=(a,b)=>Math.round((b-a+1)/s.fps*100)/100;
  const a0=s.first, a1=Math.min(s.first+6,s.last);
  const b0=Math.min(s.first+4,s.last), b1=Math.min(s.first+10,s.last);
  return {
    segments:[
      {layer:perf?.id||"",start:a0,end:a1,seconds:natural(a0,a1)},
      {layer:other?.id||"",start:b0,end:b1,seconds:natural(b0,b1)},
    ],
    beats:[],
    minimum_seconds:0.05, total_seconds:Math.round((s.last-s.first+1)/s.fps*100)/100,
    beat_tolerance_seconds:0.02, total_tolerance_seconds:0.02,
  };
}
function ensureHoldDraft(vals={}) {
  if (state.holdDraft) return state.holdDraft;
  const preset=state.presets["hold-plan"] || {};
  const source=(vals && (vals.segments || vals.beats)) ? vals
    : (preset.segments || preset.beats || preset.total_seconds!==undefined) ? preset : {};
  if (source.segments || source.beats || source.total_seconds!==undefined) {
    state.holdDraft={
      segments:(source.segments||[]).map(row=>({layer:row.layer||"",start:row.start??"",end:row.end??"",seconds:row.seconds??row.total_seconds??""})),
      beats:(source.beats||[]).map(row=>({frame:row.frame??"",seconds:row.seconds??row.time??""})),
      minimum_seconds:source.minimum_seconds??0.05,
      total_seconds:source.total_seconds??"",
      beat_tolerance_seconds:source.beat_tolerance_seconds??0.02,
      total_tolerance_seconds:source.total_tolerance_seconds??0.02,
    };
  } else state.holdDraft=defaultHoldDraft();
  return state.holdDraft;
}
function hpNumber(labelText, key, value, step=".01") {
  const label=node("label",labelText);
  const input=node("input"); input.type="number"; input.step=step; input.value=value??"";
  input.addEventListener("input",()=>{ state.holdDraft[key]=input.value; });
  label.append(input); return label;
}
function mountHoldPlanner(root, vals={}) {
  ensureHoldDraft(vals);
  const draft=state.holdDraft;
  const box=node("fieldset","","hold-planner");
  box.append(node("legend","Hold timing planner · 停长规划"));
  box.append(simple("panel-note",
    "Fill each action segment's first/last frame and wanted total dwell. Overlapping segments share one actual duration per frame. Compare the two plans, then choose one for the Motion preview GIF."));

  const segWrap=node("div","","hp-rows");
  draft.segments.forEach((seg,index)=>segWrap.append(holdSegmentRow(seg,index,()=>{draft.segments.splice(index,1);mountHoldPlanner(root);})));
  const addSeg=button("＋ Add action segment",()=>{
    draft.segments.push({layer:state.layer||state.shot.scene.layers[0]?.id||"",
      start:state.shot.scene.first,end:state.frame,seconds:""});
    mountHoldPlanner(root);
  },"quiet hp-add");
  box.append(segWrap,addSeg);

  const beatWrap=node("div","","hp-rows hp-beats");
  const beatHead=node("div","","hp-row hp-head");
  ["Beat frame","Time s",""].forEach(t=>beatHead.append(node("span",t)));
  beatWrap.append(beatHead);
  draft.beats.forEach((beat,index)=>beatWrap.append(holdBeatRow(beat,index,()=>{draft.beats.splice(index,1);mountHoldPlanner(root);})));
  const beatActions=node("div","","hp-inline-actions");
  beatActions.append(button("＋ Add beat point",()=>{
    draft.beats.push({frame:state.frame,seconds:""});mountHoldPlanner(root);
  },"quiet hp-add"));
  box.append(beatWrap,beatActions);

  const grid=node("div","","form-pair hp-grid");
  grid.append(hpNumber("Min frame hold s","minimum_seconds",draft.minimum_seconds,".01"),
              hpNumber("Whole passage s","total_seconds",draft.total_seconds,".01"),
              hpNumber("Beat tolerance s","beat_tolerance_seconds",draft.beat_tolerance_seconds,".01"),
              hpNumber("Total tolerance s","total_tolerance_seconds",draft.total_tolerance_seconds,".01"));
  box.append(grid);

  const actions=node("div","","actions");
  const compare=button("Compare two plans",compareHoldPlan,"primary","Compare minimal-change and smoothest hold plans");
  compare.id="hp-compare";
  actions.append(compare);
  box.append(actions);
  box.append(node("div","","hp-message"));
  const results=node("div","","hp-results");
  if (state.holdResult) renderHoldResultsInto(results);
  box.append(results);
  root.append(box);
}
function holdSegmentRow(seg, index, onRemove) {
  const card=node("div","","hp-segment");
  const top=node("div","","hp-segment-top");
  const select=node("select");
  select.append(option("","Layer…",!seg.layer));
  state.shot.scene.layers.forEach(l=>select.append(option(l.id,l.name,seg.layer===l.id)));
  select.setAttribute("aria-label",`Segment ${index+1} layer`);
  select.addEventListener("change",()=>{seg.layer=select.value;});
  const del=button("×",onRemove,"icon hp-remove",`Remove segment ${index+1}`);
  top.append(select,del);
  const fields=node("div","","hp-segment-fields");
  const mini=(caption,key,value,step)=>{
    const label=node("label",caption);
    const input=node("input"); input.type="number"; input.step=step||"1"; input.value=value??"";
    input.setAttribute("aria-label",`Segment ${index+1} ${caption.toLowerCase()}`);
    input.addEventListener("input",()=>{seg[key]=input.value;});
    label.append(input); return label;
  };
  fields.append(mini("First",  "start",   seg.start),
                mini("Last",   "end",     seg.end),
                mini("Total s","seconds", seg.seconds, ".01"));
  card.append(top,fields);
  return card;
}
function holdBeatRow(beat, index, onRemove) {
  const row=node("div","","hp-row hp-beat-row");
  const frame=node("input"); frame.type="number"; frame.value=beat.frame??""; frame.setAttribute("aria-label",`Beat ${index+1} frame`);
  frame.addEventListener("input",()=>{beat.frame=frame.value;});
  const time=node("input"); time.type="number"; time.step=".01"; time.value=beat.seconds??""; time.setAttribute("aria-label",`Beat ${index+1} time seconds`);
  time.addEventListener("input",()=>{beat.seconds=time.value;});
  const del=button("×",onRemove,"icon hp-remove",`Remove beat ${index+1}`);
  row.append(frame,time,del);
  return row;
}
function holdConstraintsPayload() {
  const d=state.holdDraft || {};
  const segments=(d.segments||[])
    .filter(s=>holdNum(s.start)!==undefined && holdNum(s.end)!==undefined)
    .map(s=>{
      const row={layer:s.layer||undefined,start:Number(s.start),end:Number(s.end)};
      const seconds=holdNum(s.seconds); if (seconds!==undefined) row.seconds=seconds;
      return row;
    });
  const beats=(d.beats||[])
    .filter(b=>holdNum(b.frame)!==undefined && holdNum(b.seconds)!==undefined)
    .map(b=>({frame:Number(b.frame),seconds:Number(b.seconds)}));
  const payload={segments,beats,objective:"both"};
  for (const [key,field] of [["minimum_seconds","minimum_seconds"],["total_seconds","total_seconds"],
      ["beat_tolerance_seconds","beat_tolerance_seconds"],["total_tolerance_seconds","total_tolerance_seconds"]]) {
    const value=holdNum(d[field]); if (value!==undefined) payload[key]=value;
  }
  return payload;
}
async function compareHoldPlan() {
  const message=document.querySelector(".hp-message");
  const results=document.querySelector(".hp-results");
  try {
    const payload=holdConstraintsPayload();
    const reply=await json(endpoint("/inspect/hold-plan"),{method:"POST",data:payload});
    state.holdResult=reply; state.holdChoice=reply.selected || "keep";
    state.holdPlan={choice:state.holdChoice,frames:reply.frames,
      durations_ms:reply.plans[state.holdChoice].durations_ms,
      durations_cs:reply.plans[state.holdChoice].durations_cs,
      constraints:payload};
    if (message) { message.className="hp-message ok"; message.textContent="Two feasible plans compared."; }
    if (results) renderHoldResultsInto(results);
    syncGifPlanStatus();
    const use=$("gif-use-plan"); if (use) use.checked=true;
    notify("Hold plans compared — choose one to feed Motion preview GIF.");
  } catch (error) {
    state.holdResult=null; state.holdPlan=null; syncGifPlanStatus();
    if (message) { message.className="hp-message error"; message.textContent=error.message; }
    if (results) results.replaceChildren();
    notify(error.message,true);
  }
}
function renderHoldResultsInto(root) {
  const result=state.holdResult; if (!result) return;
  root.replaceChildren();
  const cards=node("div","","hp-plans");
  const descriptions={keep:["Minimal changes","尽量少改已有停长"],smooth:["Smoothest neighbours","相邻格停长变化总和最小"]};
  for (const key of ["keep","smooth"]) {
    const plan=result.plans[key]; if (!plan) continue;
    const chosen=state.holdChoice===key;
    const card=node("div","","hp-plan"+(chosen?" chosen":""));
    card.append(node("h3",descriptions[key][0]));
    card.append(simple("hp-sub",descriptions[key][1]));
    const metrics=node("div","","hp-metrics");
    metrics.append(metric("Changed total",`${(plan.change_ms/1000).toFixed(2)} s`));
    metrics.append(metric("Adjacent variation",`${(plan.variation_ms/1000).toFixed(2)} s`));
    metrics.append(metric("Biggest step",`${plan.max_step_ms} ms`));
    card.append(metrics);
    const pick=button(chosen?"✓ Chosen plan":"Choose this plan",()=>chooseHoldPlan(key),
      chosen?"primary":"quiet",`Choose the ${descriptions[key][0]} plan`);
    card.append(pick);
    cards.append(card);
  }
  root.append(cards);

  const gif=result.gif;
  if (gif) {
    const note=simple("panel-note", gif.feasible
      ? `GIF centisecond schedule: ${gif.total_cs} cs = ${gif.total_seconds} s total; residual placed on unlocked frames only.`
      : `GIF schedule blocked: ${gif.blocked?.message || "see constraints"}`);
    if (!gif.feasible) note.classList.add("error-text");
    root.append(note);
  }
  const tableWrap=node("div","","inspector-table hp-table");
  const table=node("table"), thead=node("thead"), trh=node("tr");
  ["Frame","Hold s","ms","GIF cs","Δ ms","Onset s","Inspect","Lock"].forEach(h=>trh.append(node("th",h)));
  thead.append(trh); table.append(thead);
  const tbody=node("tbody");
  const plan=result.plans[state.holdChoice];
  plan.rows.forEach(row=>{
    const tr=node("tr");
    [row.frame,row.seconds,row.ms,row.cs,row.adjacent_delta_ms,row.onset_seconds]
      .forEach(v=>tr.append(node("td",String(v))));
    const inspectTd=node("td"); inspectTd.append(frameToggle("gif-inspect-frames",row.frame,"Mark frame for frame-by-frame inspection"));
    const lockTd=node("td"); lockTd.append(frameToggle("gif-locked-frames",row.frame,"Lock this GIF duration against residual changes"));
    tr.append(inspectTd,lockTd);
    tbody.append(tr);
  });
  table.append(tbody); tableWrap.append(table); root.append(tableWrap);
}
function frameToggle(inputId, frame, label) {
  const box=node("input"); box.type="checkbox"; box.setAttribute("aria-label",`${label} ${frame}`);
  const input=$(inputId);
  const current=input ? parseFrameText(input.value) : [];
  box.checked=current.includes(frame);
  box.addEventListener("change",()=>{
    let frames=input ? parseFrameText(input.value) : [];
    frames=box.checked ? [...new Set([...frames,frame])] : frames.filter(f=>f!==frame);
    if (input) { input.value=frames.join(", "); input.dispatchEvent(new Event("input",{bubbles:true})); }
  });
  return box;
}
function metric(label,value) {
  const item=node("div","","metric");
  item.append(node("span",label),node("strong",value)); return item;
}
function chooseHoldPlan(key) {
  if (!state.holdResult?.plans?.[key]) return;
  state.holdChoice=key;
  const plan=state.holdResult.plans[key];
  state.holdPlan={choice:key,frames:state.holdResult.frames,
    durations_ms:plan.durations_ms,durations_cs:plan.durations_cs,
    constraints:state.holdPlan?.constraints || holdConstraintsPayload()};
  document.querySelectorAll(".hp-results").forEach(root=>renderHoldResultsInto(root));
  syncGifPlanStatus();
  const use=$("gif-use-plan"); if (use) use.checked=true;
  notify(`Chose the ${key==="keep"?"minimal-change":"smoothest"} hold plan.`);
}
function syncGifPlanStatus() {
  const status=$("gif-plan-status"), check=$("gif-use-plan");
  if (!status) return;
  if (state.holdPlan) {
    const p=state.holdResult?.plans?.[state.holdPlan.choice];
    status.textContent=`Using ${state.holdPlan.choice==="keep"?"minimal-change":"smoothest"} plan · `+
      `${state.holdPlan.frames.length} frames · variation ${p?(p.variation_ms/1000).toFixed(2):"?"} s.`;
    status.classList.remove("error-text");
    if (check) check.disabled=false;
  } else {
    status.textContent="No hold plan chosen yet — GIF will use the frame-rate durations.";
    if (check) { check.checked=false; check.disabled=true; }
  }
}
function gifOptionsVisible() {
  const box=$("gif-options");
  if (box) box.hidden=$("download-kind").value!=="animation";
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
$("preset").addEventListener("click",()=>{
  if (state.tool==="holds" || state.tool==="hold-plan") state.holdDraft=null;
  renderToolFields(state.presets[state.tool]||{});
});
$("tool-form").addEventListener("submit",run(async event=>{
  event.preventDefault();const tool=toolByKey();
  if (tool.key==="hold-plan") { await compareHoldPlan(); return; }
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
  if (kind==="animation") {
    const inspectText=$("gif-inspect-frames")?.value || "";
    const lockedText=$("gif-locked-frames")?.value || "";
    if (inspectText.trim()) data.inspect_frames=parseFrameText(inspectText);
    if (lockedText.trim()) data.locked_frames=parseFrameText(lockedText);
    const inspectHold=holdNum($("gif-inspect-hold")?.value);
    if (inspectHold!==undefined) data.inspect_seconds=inspectHold;
    const minHold=holdNum($("gif-min")?.value);
    if (minHold!==undefined) data.minimum_seconds=minHold;
    if ($("gif-use-plan")?.checked && state.holdPlan) {
      const c=state.holdPlan.constraints || {};
      Object.assign(data,{
        durations_ms:state.holdPlan.durations_ms,
        beats:c.beats, total_seconds:c.total_seconds,
        beat_tolerance_seconds:c.beat_tolerance_seconds,
        total_tolerance_seconds:c.total_tolerance_seconds,
        minimum_seconds:minHold!==undefined?minHold:c.minimum_seconds,
      });
      data.selected_plan=state.holdPlan.choice;
    }
  }
  await captureDownload(kind,data);
}));
$("download-kind").addEventListener("change",gifOptionsVisible);
$("gif-inspect-frames").addEventListener("input",()=>renderTimeline());
$("gif-locked-frames").addEventListener("input",()=>{ /* parsed at export */ });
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
