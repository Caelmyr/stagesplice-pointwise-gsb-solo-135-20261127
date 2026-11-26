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
  playing:null, dialogAction:null, notice:null};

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
  measure_start:"First measurement point",measure_end:"Last measurement point",width_mm:"Print width in mm",height_mm:"Print height in mm",
  photo_fits:"Two-layer photo ledger JSON",front_ruler:"Front ruler JSON",back_ruler:"Back ruler JSON",
  front_ruler_start:"Front ruler start",front_ruler_end:"Front ruler end",front_ruler_millimeters:"Front ruler length (mm)",
  back_ruler_start:"Back ruler start",back_ruler_end:"Back ruler end",back_ruler_millimeters:"Back ruler length (mm)",
  minimum_photos:"Minimum matchable photos",minimum_points_per_layer:"Minimum points per layer",
  speed_limit:"Movement speed (mm/s; or mm per adjacent fit without times)",max_step_mm:"Hard adjacent move (mm)",
  rail_tolerance:"Rail agreement tolerance (mm)",point_tolerance:"Point fit tolerance (px)",
  rail_direction:"Rail direction",strategy:"Adopt strategy",fps:"Frame rate for frame-order times",
  handle:"Handle projection on front paper",target:"Back target point",
  handle_height:"Handle height in front (mm)",layer_distance:"Front-to-back distance (mm)",
  diameter:"Rod diameter (mm)",holes:"Certified cut-hole frames JSON"};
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
  rail_direction:{"pair-match":[["x","Horizontal rail (X)"],["y","Vertical rail (Y)"]]},
  strategy:{"pair-match":[["","Compare both plans"],["max_points","Adopt maximum marks"],["min_offset","Adopt smallest offset"]]},
};
const switchFields=new Set(["include_props","trim","protect_edge","mirror","smooth","landscape"]);
const coloredFields=new Map([["background","#47a055"],["backing","#f2ebd8"],["dark","#242928"],["light","#ebecdd"],["ink","#34332c"],["paper_tone","#e9dcbb"]]);
const pointFields=new Set(["point","sample","start","end","pivot","first_anchor","second_anchor","measure_start","measure_end","handle","target","handle_projection","target_point","front_ruler_start","front_ruler_end","back_ruler_start","back_ruler_end"]);
const jsonFields=new Set(["spots","pairs","circles","photo_fits","front_ruler","back_ruler","rulers","holes"]);
const proofDownloads={"print-layout":"print-proof","slate-gallery":"slate-proof"};
const titleFor=key=>captions[key]||key.replaceAll("_"," ").replace(/^./, a=>a.toUpperCase());
function toolByKey(){return state.tools.find(item=>item.key===state.tool);}
function renderPlanChoices(result,root) {
  const wrap=node("div","","plan-grid");
  for (const key of ["max_points","min_offset"]) {
    const plan=result.plans[key];
    if (!plan) continue;
    const card=node("article","","plan-card"+(result.adopted?.key===key?" adopted":""));
    card.append(node("h3",plan.label));
    const stats=node("div","","plan-stats");
    const entries=[
      ["Matchable photos",`${plan.matched_photos}/${result.summary.photo_count}`],
      ["Real points kept",String(plan.total_points)],
      ["Maximum offset",plan.maximum_offset_mm==null?"—":`${plan.maximum_offset_mm} mm`],
      ["Max rail shift",plan.maximum_rail_shift_mm==null?"—":`${plan.maximum_rail_shift_mm} mm`],
    ];
    for (const [name,value] of entries) {
      const metric=node("div","","metric");metric.append(node("span",name),node("strong",value));stats.append(metric);
    }
    card.append(stats);
    if (!plan.feasible) card.append(node("p",plan.reason || "This plan cannot meet the minimum photo count.","panel-note"));
    const actions=node("div","","actions");
    const adopt=button(result.adopted?.key===key?"Adopted ✓":"Adopt this result",()=>{
      const select=$("tool-strategy");
      if (select) select.value=key;
      $("tool-form").requestSubmit();
    },plan.feasible?"primary":"quiet");
    adopt.disabled=!plan.feasible;
    actions.append(adopt);card.append(actions);wrap.append(card);
  }
  root.append(wrap);
}
function renderRodStatus(result,root) {
  const s=result.summary;
  const card=node("article","","rod-card status-"+s.status);
  card.append(node("h3","Check: "+s.status.replaceAll("_"," ")));
  card.append(node("p",s.message,"panel-note"));
  const flags=node("div","","flag-row");
  const items=[
    ["Full section in certified hole",s.fits_evidenced_hole,s.fits_evidenced_hole===false],
    ["Paper contact",s.paper_contact,!!s.paper_contact],
    ["Original missed pixels",s.unphotographed_contact,!!s.unphotographed_contact],
  ];
  for (const [label,good,bad] of items) {
    const mark=good?"✓":bad?"!":"·";
    const pill=node("span",`${mark} ${label}`,"flag "+(bad?"bad":good?"good":"warn"));
    flags.append(pill);
  }
  card.append(flags);root.append(card);
}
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
  const legend=node("legend",titleFor(name));
  if (pointFields.has(name)) {
    const pick=button("Pick on image",()=>{
      state.pickField=name;
      state.dragTarget=null;
      notify(`Click the image to set ${titleFor(name).toLowerCase()}.`);
    },"quiet pick-button",`Pick ${titleFor(name)} on image`);
    legend.append(" ",pick);
  }
  set.append(legend);
  const grid=node("div","","coordinate-fields"+(keys.length===2?" two":""));
  keys.forEach((key,index) => grid.append(inputField(key,`tool-${name}-${index}`,{
    type:"number",step:name==="pivot"?".01":"any",value:values[index]??"",
  })));
  set.append(grid);
  return set;
}
function renderToolFields(vals={}) {
  const tool=toolByKey();const root=$("tool-fields");
  state.pickField=null;state.dragTarget=null;state.railPick=null;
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
    const names=field==="area"||field==="other_area"?["X","Y","Width","Height"]:field==="span"?["First","Last"]:pointFields.has(field)?["X","Y"]:null;
    if (names) {
      const ordered=Array.isArray(value)?value:(value?[value.x,value.y,value.width,value.height]:[]);
      root.append(groupField(field,names,ordered));continue;
    }
    if (jsonFields.has(field)) {
      const wrap=node("label",titleFor(field));
      const box=node("textarea");box.id=`tool-${field}`;box.value=value?JSON.stringify(value):"";
      box.placeholder=field==="spots"?"[[120, 80], [182, 96]]":field==="circles"?'[{"point":[30,45],"radius":10}]'
        :field==="holes"?'[{"x":240,"y":170,"width":34,"height":28}]'
        :field==="front_ruler"||field==="back_ruler"?'{"start":[0,0],"end":[120,0],"millimeters":100}'
        :field==="photo_fits"?'[{"id":"photo-1","take":"A","order":30,"front_points":[[12,80],[90,82]],"back_points":[[20,90],[150,92]]}]'
        :'[{"reference":[120,80],"moving":[119,80]}]';
      wrap.append(box);root.append(wrap);
      if (field==="holes") {
        const pickHole=button("Drag next hole on image",()=>{
          state.dragTarget="holes";
          notify("Drag a rectangle on the stage to append a certified hole frame.");
        },"quiet");
        pickHole.type="button";wrap.append(pickHole);
      }
      continue;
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
  if (tool.key==="pair-match") renderRailLedger(actual.photo_fits,true);
}
function pointRowsText(points) {
  return (points||[]).map(p => Array.isArray(p)?`${p[0]},${p[1]}`:`${p.x},${p.y}`).join("\n");
}
function parsePointLines(text) {
  return text.split("\n").map(line=>line.trim()).filter(Boolean).map(line=>{
    const parts=line.split(/[\s,;]+/).filter(Boolean).map(Number);
    if (parts.length<2 || !Number.isFinite(parts[0]) || !Number.isFinite(parts[1])) throw new Error("Use one x,y point per line.");
    return [parts[0],parts[1]];
  });
}
function renderRailLedger(initial,reset=false) {
  if (reset || !Array.isArray(state.railDraft)) state.railDraft=Array.isArray(initial)?structuredClone(initial):[];
  let host=$("rail-ledger");
  if (!host) {
    host=node("section","","rail-ledger");host.id="rail-ledger";
    $("tool-fields").append(host);
  }
  host.replaceChildren();
  const heading=node("div","","ledger-heading");
  heading.append(node("h3","Photo marker ledger"));
  heading.append(button("Add photo",()=>{
    state.railDraft.push({id:`photo-${state.railDraft.length+1}`,take:"",order:state.frame,
      front_points:[],back_points:[]});
    syncRailLedger();renderRailLedger();
  },"quiet"));
  host.append(heading);
  if (!state.railDraft.length) host.append(node("p","Add one entry per capture. Blank photos are allowed.","panel-note"));
  state.railDraft.forEach((photo,i)=>{
    const card=node("fieldset","","take-card rail-photo");
    const top=node("div","","form-pair");
    const idInput=inputField("Photo / frame",`rail-id-${i}`,{value:photo.id??""});
    const orderInput=inputField("Order / original frame",`rail-order-${i}`,{type:"number",value:photo.order??""});
    top.append(idInput,orderInput);card.append(top);
    const takeInput=inputField("Take / rail strip",`rail-take-${i}`,{value:photo.take??""});card.append(takeInput);
    const timeInput=inputField("Capture time (seconds, optional)",`rail-time-${i}`,{type:"number",step:"any",value:photo.time_seconds??""});card.append(timeInput);
    takeInput.querySelector("input").addEventListener("input",e=>photo.take=e.target.value);
    timeInput.querySelector("input").addEventListener("input",e=>photo.time_seconds=e.target.value===""?undefined:Number(e.target.value));
    idInput.querySelector("input").addEventListener("input",e=>photo.id=e.target.value);
    orderInput.querySelector("input").addEventListener("input",e=>photo.order=e.target.value===""?"":Number(e.target.value));
    for (const key of ["front_points","back_points"]) {
      const label=node("label",key==="front_points"?"Front layer marks (one x,y per line)":"Back layer marks (one x,y per line)");
      const area=node("textarea");area.rows=3;area.value=pointRowsText(photo[key]);
      area.addEventListener("change",()=>{try{photo[key]=parsePointLines(area.value);syncRailLedger();}catch(e){notify(e.message,true);}});
      label.append(area);
      const actions=node("div","","actions");
      const arm=button(state.railPick?.i===i && state.railPick.key===key?"Picking… click image":"Pick points",()=>{
        state.railPick={i,key};state.pickField=null;
        notify(`Click ${key.startsWith("front")?"front":"back"} marks; clicks append until you choose another field.`);
      },"quiet");
      const clear=button("Clear",()=>{photo[key]=[];syncRailLedger();renderRailLedger();},"quiet");
      actions.append(arm,clear);label.append(actions);card.append(label);
    }
    card.append(button("Remove photo",()=>{state.railDraft.splice(i,1);syncRailLedger();renderRailLedger();},"quiet"));
    host.append(card);
  });
  syncRailLedger();
}
function syncRailLedger() {
  const box=$("tool-photo_fits");
  if (box) box.value=JSON.stringify(state.railDraft,null,2);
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
  if (result.plans) renderPlanChoices(result,root);
  if (result.geometry) renderRodStatus(result,root);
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
function appendHoleFrame(rect) {
  const input=$("tool-holes");
  if (!input) return;
  let holes=[];
  if (input.value.trim()) {
    try { holes=JSON.parse(input.value); }
    catch { throw new Error("Fix the holes JSON before dragging another frame."); }
  }
  if (!Array.isArray(holes)) holes=[];
  holes.push(rect);
  input.value=JSON.stringify(holes,null,2);
  notify(`Hole ${holes.length} framed.`);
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
  const current=cropPoint(event);if(!current)return;
  const tool=toolByKey();
  if(tool?.fields.includes("area") || state.dragTarget==="holes")showDrag(state.pointer,current);
});
$("image-plane").addEventListener("pointerup",event=>{
  const first=state.pointer;state.pointer=null;if(!first)return;
  const last=cropPoint(event);if(!last)return;
  const tool=toolByKey();
  const dragged=Math.abs(last.x-first.x)>3 || Math.abs(last.y-first.y)>3;
  if (!dragged && state.railPick) {
    const {i,key}=state.railPick;
    const photo=state.railDraft?.[i];
    if (photo) {
      if (!Array.isArray(photo[key])) photo[key]=[];
      photo[key].push([last.x,last.y]);
      syncRailLedger();renderRailLedger();
    }
    return;
  }
  if (dragged && state.dragTarget==="holes") {
    try {
      appendHoleFrame({x:Math.min(first.x,last.x),y:Math.min(first.y,last.y),
        width:Math.abs(first.x-last.x)+1,height:Math.abs(first.y-last.y)+1});
    } catch (error) { notify(error.message,true); }
    state.dragTarget=null;
    $("witness-area").classList.add("hidden");
    return;
  }
  if(tool?.fields.includes("area") && dragged) {
    putSelection("area",[Math.min(first.x,last.x),Math.min(first.y,last.y),Math.abs(first.x-last.x)+1,Math.abs(first.y-last.y)+1]);
    showDrag(first,last);return;
  }
  let target=state.pickField && tool?.fields.includes(state.pickField)?state.pickField:null;
  if (!target) target=tool?.fields.includes("point")?"point":tool?.fields.includes("sample")?"sample":null;
  if (!target) return;
  putSelection(target,[last.x,last.y]);
  if (target==="handle") state.pickField="target";
  else if (target.endsWith("_start")) state.pickField=target.replace("_start","_end");
  const marker=$("witness-point");
  marker.style.left=`${100*last.fx}%`;marker.style.top=`${100*last.fy}%`;marker.classList.remove("hidden");
});
$("image-plane").addEventListener("pointercancel",()=>{state.pointer=null;});
run(async () => {
  state.tools=(await json("/api/tools")).tools;
  installTools(); await refreshShots();
  if (state.shots.length) await open(state.shots[0].id);else renderScene();
})();
