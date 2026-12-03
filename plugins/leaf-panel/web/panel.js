"use strict";
const $ = id => document.getElementById(id);
const reader = $("reader"), stream = $("stream");
const following = new URLSearchParams(location.search).get("follow") === "1";
const key = item => JSON.stringify([item.project, item.feature, item.session]);
const basename = path => path.split(/[\\/]/).pop();
const time = stamp => new Date(stamp * 1000).toLocaleString("zh-CN", {hour12:false});
function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

let journal = {items:[], activity:{}}, scope = "", choice = "", choiceTitle = "";
let turns = [], current = null, candidates = [], contextTitle = "", detailItem = null;
let followScroll = localStorage.getItem("leaf-follow-scroll") !== "off";
let lastPayload = "", lastAnchor = "", marked = null, lastTarget = null;
let navigation = 0, revision = 0, busy = false, refreshPending = false;
const sections = new Map(), patches = new Map(), positions = new Map();
let near = new Set(), pendingLoads = 0;
const observer = new IntersectionObserver(entries => {
  for (const entry of entries) {
    const patch = patches.get(entry.target.dataset.patch);
    if (!patch || patch.node !== entry.target) continue;
    if (entry.isIntersecting) near.add(patch);
    else near.delete(patch);
  }
  drain();
}, {root:reader, rootMargin:"480px 0px"});
function drain() {
  for (const patch of near) {
    if (pendingLoads >= 3) break;
    if (patch.state !== "idle") continue;
    pendingLoads++;
    loadPatch(patch).finally(() => { pendingLoads--; drain(); });
  }
}
function activeAt(y) {
  let left = 0, right = turns.length;
  while (left < right) {
    const mid = (left + right) >>> 1;
    if (turns[mid].node.getBoundingClientRect().top <= y) left = mid + 1;
    else right = mid;
  }
  return turns[Math.max(0,left - 1)];
}
function capture() {
  if (!turns.length) return null;
  const bounds = reader.getBoundingClientRect(), y = bounds.top + Math.min(48,bounds.height/4);
  const turn = activeAt(y);
  const hit = document.elementFromPoint(bounds.left + Math.min(110,bounds.width/4), y);
  const row = hit?.closest(".diffRow"), patchNode = hit?.closest(".patch");
  const target = row || patchNode || turn.node;
  return {turn:turn.id, lastAnchor, lastTarget, patch:patchNode?.dataset.patch, row:row?.dataset.index,
    offset:target.getBoundingClientRect().top - bounds.top};
}
function align(node, offset) {
  reader.scrollTop += node.getBoundingClientRect().top - reader.getBoundingClientRect().top - offset;
}
function restore(position) {
  if (!position) return;
  const turn = sections.get(position.turn);
  if (!turn) return;
  const patch = patches.get(position.patch);
  revealSharedPatch(patch);
  const row = findRow(patch,"index",position.row);
  align(row || patch?.node || turn.node,position.offset);
}
function remember() {
  const position = capture();
  if (scope && position) {
    positions.set(scope,position);
    sessionStorage.setItem("leaf-reader:"+scope,JSON.stringify(position));
  }
}
function storedPosition() {
  try { return positions.get(scope) || JSON.parse(sessionStorage.getItem("leaf-reader:"+scope)); }
  catch { return null; }
}
function setCurrent(turn) {
  if (!turn || turn === current) return;
  current?.tick.removeAttribute("aria-current");
  current = turn;
  syncDetailSwitch();
  turn.tick.setAttribute("aria-current","true");
  const rail = $("ticks"), offset = turn.tick.getBoundingClientRect().top - rail.getBoundingClientRect().top;
  if (offset < 0 || offset + turn.tick.offsetHeight > rail.clientHeight)
    rail.scrollTop += offset - rail.clientHeight/2;
}
let scrollFrame = 0;
reader.addEventListener("scroll", () => {
  if (!scrollFrame) scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0;
    setCurrent(activeAt(reader.getBoundingClientRect().top + 48));
  });
});
window.addEventListener("pagehide",remember);
function cancelJump() { navigation++; }
reader.addEventListener("wheel",cancelJump,{passive:true});
reader.addEventListener("pointerdown",cancelJump);
reader.addEventListener("keydown",cancelJump);
function hideTip() { $("tip").hidden = true; }
function preview(turn) {
  const tip = $("tip"), rect = turn.tick.getBoundingClientRect();
  tip.textContent = turn.tick.getAttribute("aria-label") + (turn.item.note !== turn.item.title && turn.item.note ? "\n"+turn.item.note.slice(0,100) : "");
  tip.hidden = false;
  tip.style.top = Math.max(4,Math.min(window.innerHeight-tip.offsetHeight-4,rect.top-8))+"px";
}
function setFollow(value) {
  navigation++;
  followScroll = value;
  localStorage.setItem("leaf-follow-scroll",value?"on":"off");
  $("sync").setAttribute("aria-pressed",String(value));
  lastAnchor = ""; lastTarget = null;
  marked?.classList.remove("target"); marked = null;
  $("syncStatus").textContent = following ? (value?"等待对应内容":"联动已暂停") : "";
}
$("sync").hidden = !following;
$("sync").setAttribute("aria-pressed",String(followScroll));
$("sync").onclick = () => setFollow(!followScroll);
function jumpTurn(turn) {
  if (following) setFollow(false);
  align(turn.node,8); setCurrent(turn); hideTip();
}
function newTurn(item) {
  const id = key(item), node = element("article","","turn"), tick = element("button","","tick");
  const head = element("header","","turnHead"), titleBlock = element("div");
  const index = element("div","","turnIndex"), title = element("h2"), detail = element("button","记录详情 ↗");
  const note = element("p","","turnNote"), files = element("div");
  const operations=element("div","","operations");
  titleBlock.append(index,title); head.append(titleBlock,detail); node.append(head,note,operations,files);
  const turn = {id,item,node,tick,index,title,note,files,operations,operationRows:new Map(),fileGroups:new Map()};
  detail.onclick = () => {
    detailItem = turn.item;
    $("recordDetails").showModal();
    updateDetails();
  };
  tick.onclick = () => jumpTurn(turn);
  tick.onmouseenter = tick.onfocus = () => preview(turn);
  tick.onmouseleave = tick.onblur = hideTip;
  return turn;
}
function questionButton(className){
  const button=element("button","",className+" askNote");
  button.type="button";
  button.title="就这段注释提问";
  button.setAttribute("aria-haspopup","dialog");
  return button;
}
function renderOperations(turn, operations) {
  turn.operations.hidden=!operations.length;
  if(!operations.length)return;
  if(!turn.opGroup){
    const header=element("div","","operationSummary");
    const toggle=element("button","","operationDisclosure");
    const title=element("strong"),status=element("span","","opState");
    const note=element("div","","summaryNote"),list=element("div","","operationList");
    toggle.type="button";list.hidden=true;list.id="operations-"+(++nextFoldId);
    toggle.setAttribute("aria-controls",list.id);toggle.setAttribute("aria-expanded","false");
    toggle.append(title,status);header.append(toggle,note);turn.operations.append(header,list);
    turn.opGroup={toggle,title,status,note,list};
    toggle.onclick=()=>{
      list.hidden=!list.hidden;toggle.setAttribute("aria-expanded",String(!list.hidden));
      if(!list.hidden)renderOperationRows(turn,turn.item.operations);
    };
  }
  const {title,status,note,list}=turn.opGroup;
  title.textContent="本轮操作 · "+operations.length+" 步";
  const running=operations.some(op=>op.state==="执行中"),failed=operations.filter(op=>op.state==="失败").length;
  status.textContent=[running?"执行中":"",failed?failed+" 次失败":""].filter(Boolean).join(" · ");
  status.dataset.running=String(running);
  // Journal operations arrive newest first. Only authored text is used for explanations.
  const authored=operations.filter(op=>op.purpose && ["执行目的","复核补注"].includes(op.source));
  const marker=/^本轮小结[：:]\s*/;
  const summary=authored.find(op=>marker.test(op.purpose));
  const op=summary || authored.at(-1);
  const version=JSON.stringify(op?[op.id,op.purpose]:[]);
  if(note.dataset.version!==version){
    note.dataset.version=version;note.replaceChildren();
    if(op){
      const button=questionButton("summaryQuote");
      button.textContent=op.purpose.replace(marker,"");
      button.onclick=()=>openQuestion("operation/"+op.id,{kind:"purpose",text:op.purpose},summary?"本轮小结":"当时的操作目的",op.session);
      note.append(button);
    }
  }
  if(!list.hidden)renderOperationRows(turn,operations);
}
function renderOperationRows(turn, operations) {
  let previous="";
  operations.forEach((op,index)=>{
    let row=turn.operationRows.get(op.id);
    if(!row){
      const node=element("section","","operation");
      const meta=element("header","","operationMeta"),right=element("div","","operationNotes");
      const state=element("span","","opState");
      meta.append(element("strong",op.tool+" · "+time(op.started)),state);
      const purpose=questionButton("opPurpose"),detail=questionButton("opDetail");
      right.append(purpose,detail);
      let lines=op.preview.split("\n"), complete=!op.more, loading=null;
      function loadFull(){
        if(!complete && !loading){
          loading=fetch("/api/operations/"+op.id).then(async response=>{
            if(!response.ok)throw Error();
            lines=(await response.json()).code.split("\n");complete=true;
            code.refresh();
          }).catch(()=>{
            if(code.open()){
              const retry=element("button","重试读取完整命令");
              retry.onclick=e=>{e.stopPropagation();retry.remove();loadFull();};
              code.node.querySelector(".segmentBody").append(retry);
            }
          }).finally(()=>{loading=null;});
        }
      }
      const code=segment("命令",(body,open,count)=>{
        const visible=open?lines:lines.slice(0,count);
        body.replaceChildren(...visible.map(line=>element("code",line,"commandLine")));
        return {total:lines.length,partial:!complete,loadFull};
      });
      node.append(meta,code.node,right);
      code.watch(right);
      row={node,state,purpose,detail};turn.operationRows.set(op.id,row);
    }
    const reviewed=op.source==="复核补注";
    const authored=op.source==="执行目的" || reviewed;
    const extra=detailsEnabled(turn.item.session) && authored ? (op.detail || "") : "";
    const identity=authored?JSON.stringify([op.purpose,extra]):"";
    const repeat=identity===previous;
    row.purpose.textContent=authored && !repeat?op.purpose:"";
    row.purpose.hidden=!row.purpose.textContent;
    row.purpose.title=reviewed?"就这段复核说明提问":"就这段注释提问";
    row.detail.textContent=repeat?"":extra;
    row.detail.hidden=!row.detail.textContent;
    for(const kind of ["purpose","detail"]){
      const button=row[kind],note=button.textContent;
      button.onclick=()=>openQuestion("operation/"+op.id,{kind,text:note},op.tool+" · "+(reviewed?"复核补注":kind==="purpose"?"操作目的":"详细讲解"),op.session);
    }
    previous=identity;
    row.state.textContent=op.state;row.state.dataset.running=String(op.state==="执行中");
    place(turn.opGroup.list,row.node,index);
  });
}
function newPatch(file) {
  const id = String(file.id), node = element("section","","patch");
  const header = element("header","","patchHead"), path = element("strong","","filePath");
  path.append(element("bdi",file.path));
  path.firstChild.dir="ltr";
  path.title=file.path;
  const action = ({add:"新增",delete:"删除",update:"修改"})[file.kind] || "变更";
  const analyze=element("button","模型解读","readButton"), info=element("span","","modelState");
  info.setAttribute("role","status");
  analyze.hidden=true;
  header.append(path,element("span",action+" · "+time(file.stamp),"patchMeta"),analyze);
  const note = element("p","等待载入改动…","patchNote"), body = element("div","","diff");
  node.append(header,info,note,body); node.dataset.patch = id;
  node.style.minHeight = "145px";
  const patch={id,file,node,note,body,info,analyze,state:"idle",promise:null,workNote:"",readings:new Map()};
  analyze.onclick=()=>analyzePatch(patch);
  return patch;
}
const levels={none:"无",minimal:"极低",low:"低",medium:"中等",high:"高",xhigh:"很高",max:"最大",ultra:"超高"};
let modelList={}, selection={model:"gpt-6.2-sol",effort:"medium"};
const modelKey="leaf-reader-model";
const readingSwitch=$("readingSwitch");
const savingDetails=new Map();
function detailsEnabled(session){
  return savingDetails.get(session) ?? (journal.detailSessions || []).includes(session);
}
function detailSession(){return following?scope:current?.item.session;}
function syncDetailSwitch(){
  const session=detailSession();
  readingSwitch.checked=!!session && detailsEnabled(session);
  readingSwitch.disabled=!session || savingDetails.has(session);
  $("personaButton").disabled=!session;
  if($("personaDialog").open && $("personaDialog").dataset.session!==session)$("personaDialog").close();
}
syncDetailSwitch();
const personaDialog=$("personaDialog");
let personaRevision=0;
function personaStatus(message){
  $("personaStatus").textContent=message;
  $("personaStatus").hidden=!message;
}
function personaBusy(busy){
  for(const id of ["personaRole","personaManner","personaEnabled","savePersona"])$(id).disabled=busy;
}
$("closePersona").onclick=()=>personaDialog.close();
personaDialog.onclose=()=>{personaRevision++;};
$("personaButton").onclick=async()=>{
  const session=detailSession();
  if(!session)return;
  const version=++personaRevision;
  personaDialog.dataset.session=session;
  $("personaForm").reset();personaBusy(true);personaStatus("正在读取…");personaDialog.showModal();
  try{
    const res=await fetch("/api/persona?"+new URLSearchParams({session}),{cache:"no-store"});
    if(!res.ok)throw Error();
    const card=await res.json();
    if(version!==personaRevision || !personaDialog.open)return;
    $("personaRole").value=card.role;$("personaManner").value=card.manner;$("personaEnabled").checked=card.enabled;
    personaBusy(false);personaStatus("");$("personaRole").focus();
  }catch{if(version===personaRevision)personaStatus("读取失败，请关闭后重新打开。");}
};
$("personaForm").onsubmit=async event=>{
  event.preventDefault();
  const session=personaDialog.dataset.session,version=personaRevision;
  if(!session || session!==detailSession() || $("savePersona").disabled)return;
  const body={session,role:$("personaRole").value,manner:$("personaManner").value,enabled:$("personaEnabled").checked};
  personaBusy(true);personaStatus("正在保存…");
  try{
    const res=await fetch("/api/persona",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    if(!res.ok)throw Error();
    if(version===personaRevision){personaDialog.close();$("syncStatus").textContent="人设卡已保存";}
  }catch{if(version===personaRevision){personaBusy(false);personaStatus("保存失败，请重试。");}}
};
let independentReading=localStorage.getItem("leaf-independent-reading")==="on";
const readingKey=pick=>JSON.stringify([pick.model,pick.effort]);
function updateReading(patch){
  if(!patch.data?.patch)return;
  patch.analyze.hidden=!independentReading;
  const notes=independentReading && patch.readings.get(readingKey(selection));
  if(notes){showReading(patch,notes,selection);return;}
  if(patch.info.childNodes.length){
    drawDiff(patch.data,patch.body,patch.file.path);
    patch.info.replaceChildren();
  }
}
function updateReadings(){
  const pos=capture();
  for(const patch of patches.values())updateReading(patch);
  restore(pos);
}
readingSwitch.onchange=async()=>{
  const session=detailSession(),enabled=readingSwitch.checked;
  if(!session || savingDetails.has(session))return;
  savingDetails.set(session,enabled);syncDetailSwitch();
  const pos=capture();
  for(const turn of turns)if(turn.item.session===session)renderOperations(turn,turn.item.operations || []);
  restore(pos);
  try{
    const response=await fetch("/api/detail-setting",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({session,enabled})});
    if(!response.ok)throw Error();
    const saved=new Set(journal.detailSessions);
    if(enabled)saved.add(session);else saved.delete(session);
    journal.detailSessions=[...saved];
  }catch{$("syncStatus").textContent="讲解开关保存失败，请重试。";}
  finally{
    savingDetails.delete(session);syncDetailSwitch();
    revision++;lastPayload="";refresh();
  }
};
let dragStart=null, dragValue=null;
readingSwitch.onpointerdown=e=>{
  if(!e.isPrimary || e.button!==0)return;
  dragStart=e.clientX;dragValue=null;
  readingSwitch.setPointerCapture(e.pointerId);
};
readingSwitch.onpointerup=e=>{
  if(dragStart!==null && Math.abs(e.clientX-dragStart)>6)dragValue=e.clientX>dragStart;
  dragStart=null;
};
readingSwitch.onpointercancel=()=>{dragStart=null;dragValue=null;};
readingSwitch.onclick=e=>{
  if(e.detail && dragValue!==null)readingSwitch.checked=dragValue;
  dragValue=null;
};
const modelLabel=pick=>(modelList[pick.model]?.label || pick.model)+" · "+(levels[pick.effort] || pick.effort);
async function initModels(){
  const response=await fetch("/api/models");
  if(!response.ok)throw Error();
  const catalog=await response.json();
  modelList=catalog.models;
  let saved=null;
  try{saved=JSON.parse(localStorage.getItem(modelKey));}catch{}
  if(modelList[saved?.model]?.levels.includes(saved.effort))selection=saved;
  else {
    const [preferred,effort]=catalog.default;
    const model=modelList[preferred]?preferred:Object.keys(modelList)[0];
    selection={model,effort:modelList[model].levels.includes(effort)?effort:modelList[model].levels[0]};
  }
  $("modelButton").title=modelLabel(selection);
  $("modelName").replaceChildren(...Object.entries(modelList).map(([id,m])=>new Option(m.label,id)));
}
function pickLevels(preferred){
  const available=modelList[$("modelName").value].levels;
  $("modelEffort").replaceChildren(...available.map(id=>new Option(levels[id] || id,id)));
  $("modelEffort").value=available.includes(preferred)?preferred:available.includes("medium")?"medium":available[0];
}
$("modelButton").onclick=async()=>{
  try{
    if(!Object.keys(modelList).length)await initModels();
    $("independentReading").checked=independentReading;
    $("modelName").value=selection.model;pickLevels(selection.effort);$("modelDialog").showModal();
  }catch{$("syncStatus").textContent="模型列表读取失败，请重试。";}
};
$("modelName").onchange=()=>pickLevels($("modelEffort").value);
$("closeModel").onclick=()=>$("modelDialog").close();
$("saveModel").onclick=()=>{
  selection={model:$("modelName").value,effort:$("modelEffort").value};
  localStorage.setItem(modelKey,JSON.stringify(selection));
  independentReading=$("independentReading").checked;
  localStorage.setItem("leaf-independent-reading",independentReading?"on":"off");
  $("modelButton").title=modelLabel(selection);$("modelDialog").close();
  updateReadings();
};
function showReading(patch,notes,pick){
  const original=patch.data.annotations || [];
  const extra=original.filter(a=>!notes.some(n=>n.start<=a.end && a.start<=n.end));
  drawDiff({...patch.data,annotations:[...extra,...notes.map(note=>({...note,...pick}))]},patch.body,patch.file.path);
  patch.info.textContent="本段解读 · "+modelLabel(pick);
  const originalButton=element("button","看原说明");
  originalButton.onclick=()=>{drawDiff(patch.data,patch.body,patch.file.path);patch.info.replaceChildren();};
  patch.info.append(originalButton);
}
async function analyzePatch(patch){
  if(!independentReading || !patch.data || patch.analyze.disabled)return;
  const pick={...selection};
  patch.analyze.disabled=true;patch.info.textContent=modelLabel(pick)+" 正在解读…";
  try{
    const res=await fetch("/api/analysis/"+patch.id,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(pick)});
    const result=await res.json();
    if(!res.ok)throw Error(result.error || "解读失败，请重试。");
    if(patches.get(patch.id)===patch){
      patch.readings.set(readingKey(pick),result.notes);
      updateReading(patch);
    }
  }catch(e){
    if(independentReading && readingKey(pick)===readingKey(selection))
      patch.info.textContent=e.message || "解读失败，请重试。";
  }
  finally{patch.analyze.disabled=false;}
}
const foldedGroups = new WeakMap();
let nextFoldId=0;
function segment(label,render) {
  const node=element("div","","sourceLines segment"),body=element("div","","segmentBody");
  const template=$(label==="命令"?"terminal-light-16":"pencil-light-16");
  const icon=template.content.firstElementChild.cloneNode(true);
  const toggle=element("button","","segmentToggle");
  toggle.type="button";
  body.id="leaf-segment-"+(++nextFoldId);
  toggle.setAttribute("aria-controls",body.id);
  node.append(icon,body,toggle);
  let expanded=false, budget=1, note=null, lastWidth=-1;
  function refresh(){
    const connected=node.isConnected && node.clientWidth>0;
    const lineHeight=parseFloat(getComputedStyle(node).getPropertyValue("--reader-line")) || 20;
    budget=Math.max(1,Math.round((note?.getBoundingClientRect().height || 0)/lineHeight));
    node.classList.toggle("expanded",expanded);
    node.classList.remove("hasArrow");
    const info=render(body,expanded,budget);
    if(!connected)return;
    const rows=Array.from(body.children);
    function fit(){
      let remaining=budget,clipped=false,hidden=info.total>rows.length;
      for(const row of rows){
        row.hidden=remaining<=0;
        if(row.hidden){hidden=true;continue;}
        const text=row.matches("code")?row:row.querySelector("code");
        text.style.removeProperty("--clamp");
        const used=Math.max(1,Math.round(row.offsetHeight/lineHeight));
        if(used>remaining){
          text.style.setProperty("--clamp",remaining);
          clipped=true;
        }
        remaining-=used;
      }
      return {clipped,hidden};
    }
    const preview=expanded?{clipped:false,hidden:false}:fit();
    const canOpen=expanded || preview.clipped || preview.hidden || info.partial || info.context;
    const arrow=info.total>1 && (expanded || preview.hidden || preview.clipped || info.partial);
    node.classList.toggle("hasArrow",Boolean(arrow));
    if(arrow && !expanded)fit();
    node.classList.toggle("interactive",Boolean(canOpen));
    toggle.hidden=!canOpen;
    toggle.setAttribute("aria-expanded",String(expanded));
    toggle.title=(expanded?"收起":"展开")+label;
    toggle.setAttribute("aria-label",toggle.title);
    if(info.partial && (expanded || (!preview.clipped && !preview.hidden)))info.loadFull();
  }
  function flip(){
    const offset=node.getBoundingClientRect().top-reader.getBoundingClientRect().top;
    expanded=!expanded;refresh();align(node,offset);
  }
  toggle.onclick=e=>{e.stopPropagation();flip();};
  node.onclick=()=>{if(!toggle.hidden && !window.getSelection()?.toString())flip();};
  toggle.hidden=true;
  const observer=new ResizeObserver(()=>{
    const width=node.clientWidth;
    const lineHeight=parseFloat(getComputedStyle(node).getPropertyValue("--reader-line")) || 20;
    const count=Math.max(1,Math.round((note?.getBoundingClientRect().height || 0)/lineHeight));
    if(width>0 && (width!==lastWidth || count!==budget)){
      lastWidth=width;refresh();
    }
  });
  observer.observe(node);
  return {node,open:()=>expanded,expand:()=>{expanded=true;refresh();},refresh,
    watch(element){note=element;observer.observe(element);},disconnect:()=>observer.disconnect()};
}
function sourceRow(data) {
  const {index,line,old,new:added}=data, row=element("div","","diffRow");
  if(data.kind)row.dataset.kind=data.kind;
  row.dataset.index=String(index);
  if(old)row.dataset.old=String(old);
  if(added)row.dataset.new=String(added);
  if(added && line[0]==="+")row.classList.add("added");
  if(old && line[0]==="-")row.classList.add("removed");
  row.append(element("span",old),element("span",added),element("code",line));
  return row;
}
let draftQuestion=null;
async function openQuestion(change,target,location,session){
  draftQuestion={change,target,request:crypto.randomUUID()};
  $("askCode").textContent=target.text;
  $("askText").value="当时为什么这么改？";
  $("askText").disabled=false;$("sendAsk").disabled=false;
  $("askFeedback").textContent="";
  $("askDialog").showModal();$("askText").focus();$("askText").select();
  const draft=draftQuestion;
  const destination=session?"原聊天 · "+session.slice(-8):"原聊天";
  $("askLocation").textContent=location+" → "+destination;
  if(session){
    try{
      const response=await fetch("/api/chat-name/"+encodeURIComponent(session),{cache:"no-store"});
      if(response.ok){
        const {name}=await response.json();
        if(draft===draftQuestion && name)$("askLocation").textContent=location+" → 原聊天「"+name+"」";
      }
    }catch{}
  }
}
$("closeAsk").onclick=()=>$("askDialog").close();
$("askText").oninput=()=>{$("sendAsk").disabled=!$("askText").value.trim();};
$("sendAsk").onclick=async()=>{
  const draft=draftQuestion,question=$("askText").value.trim();
  if(!draft || !question || $("sendAsk").disabled)return;
  $("sendAsk").disabled=true;$("askText").disabled=true;
  $("askFeedback").textContent="正在发回原聊天…";
  try{
    const res=await fetch("/api/ask/"+draft.change,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({request:draft.request,target:draft.target,question})});
    const result=await res.json();
    if(draft!==draftQuestion)return;
    if(!res.ok)throw Error(result.error || "发送失败，请重试。");
    $("askFeedback").textContent=result.state==="queued"?"已加入原聊天队列。请在原聊天查看回答。":
      "投递状态尚未确认，请先查看原聊天。";
  }catch(e){
    if(draft!==draftQuestion)return;
    $("askFeedback").textContent=e.message || "连接中断，请重试。";
    $("sendAsk").disabled=false;
  }
};
function findRow(patch,side,value) {
  if(!patch || value==null || !["index","old","new"].includes(side))return null;
  const number=String(Number(value));
  const visible=patch.body.querySelector('[data-'+side+'="'+number+'"]');
  if(visible && !visible.hidden)return visible;
  const group=foldedGroups.get(patch.body)?.find(group=>group.rows.some(record=>String(record[side])===number));
  return (group?.owner || group)?.code?.node;
}
function drawDiff(data, root, path) {
  let before=null, after=null, active=null, tone=0, plain=[];
  const braceSyntax=/\.(?:cs|js|jsx|mjs|cjs|ts|tsx|css|scss|java|c|h|cpp|hpp|go|rs|json)$/i.test(path);
  const starts=new Map();
  let range=null;
  for(const span of [...(data.annotations || [])].sort((a,b)=>a.start-b.start)){
    if(range && range.end+1===span.start && range.note.text===span.text &&
        range.note.model===span.model && range.note.effort===span.effort){
      range.end=span.end;
    }else{
      range={note:span,end:span.end};
      starts.set(span.start,range);
    }
  }
  const fragment = document.createDocumentFragment(), groups=[], kinds=new Set();
  const previous=foldedGroups.get(root) || [];
  const openRows=new Set(previous.filter(group=>group.code?.open()).map(group=>group.rows[0].index));
  for(const group of previous)group.code?.disconnect();
  function flush() {
    if(!plain.length)return;
    const rows=plain, group=element("div","","codePair");
    const entry={rows,group,context:[]};
    groups.push(entry);
    const edits=rows.filter(row=>row.kind==="pending" || row.kind==="structure");
    group.dataset.kind=active?"explained":edits.some(row=>row.kind==="pending")?"pending":edits.length?"structure":"context";
    fragment.append(group);plain=[];
    if(group.dataset.kind==="context"){
      group.hidden=true;
      return;
    }
    const preview=active?rows:edits;
    const code=segment("代码段",(body,open,count)=>{
      body.replaceChildren(...(open?rows:preview.slice(0,count)).map(sourceRow));
      for(const context of entry.context){
        if(context.group.hidden===open)showContext(context,open);
      }
      return {total:preview.length,context:entry.context.length>0 || rows.length>preview.length};
    });
    entry.code=code;
    group.append(code.node);
    if(active) {
      group.dataset.tone=String(tone++ % 5);
      const selected={kind:"annotation",...active.note};
      const annotation=questionButton("annotation");
      annotation.append(element("span",selected.text));
      const first=rows[0],last=rows[selected.end-selected.start],side=first.line[0]==="-"?"old":"new";
      const range=(side==="old"?"删除前":"新增后")+"第 "+first[side]+(first===last?"":"–"+last[side])+" 行";
      annotation.onclick=()=>{
        const id=root.closest(".patch").dataset.patch;
        openQuestion(id,selected,basename(path)+" · "+range,patches.get(id)?.file.session);
      };
      group.append(annotation);
      code.watch(annotation.firstElementChild);
    }
  }
  function showContext(entry,show){
    entry.group.hidden=!show;
    entry.group.replaceChildren();
    if(show){
      const source=element("div","","sourceLines");
      source.append(...entry.rows.map(sourceRow));
      entry.group.append(source);
    }
  }
  for (const [index,line] of data.patch.split("\n").entries()) {
    const span=starts.get(index) || (active && index<=active.end?active:null);
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    const record={index,line,old:"",new:""};
    if (hunk) {before=Number(hunk[1]);after=Number(hunk[2]);}
    else if(before!==null && /^[ +\-]/.test(line)) {
      if(line[0]!=="+")record.old=String(before++);
      if(line[0]!=="-")record.new=String(after++);
    }
    const edited=(record.old || record.new) && /^[+-]/.test(line);
    if(span!==active)flush();
    active=span;
    if(!span && edited) {
      const body=line.slice(1).trim();
      record.kind=(!body || (braceSyntax && /^[{}];?$/.test(body)))?"structure":"pending";
    }else if(!span)record.kind="context";
    if(!span)kinds.add(record.kind || "context");
    plain.push(record);
  }
  flush();
  let owner=groups.find(entry=>entry.code);
  for(const entry of groups){
    if(entry.code)owner=entry;
    else if(owner){
      entry.owner=owner;
      owner.context.push(entry);
    }else showContext(entry,true);
  }
  for(const entry of groups){
    if(entry.code && openRows.has(entry.rows[0].index))entry.code.expand();
  }
  foldedGroups.set(root,groups);
  const labels = element("div","","pairHead");
  labels.append(element("strong","对应代码"),element("strong","中文注释"));
  const legend=element("div","","diffLegend");
  for(const [kind,label] of [["context","原文定位"],["structure","空行与括号"],["pending","改动行"]]){
    if(!kinds.has(kind))continue;
    const item=element("span",label);item.dataset.kind=kind;legend.append(item);
  }
  root.replaceChildren(...(legend.childElementCount?[legend]:[]),labels,fragment);
}

function loadPatch(patch) {
  if (patch.promise) return patch.promise;
  patch.state="loading";
  patch.promise = (async () => {
    try {
      const pick={...selection};
      const res = await fetch("/api/code/"+encodeURIComponent(patch.id)+"?"+new URLSearchParams(pick),{cache:"no-store"});
      if (!res.ok) throw Error("code");
      const data = await res.json();
      if (patches.get(patch.id) !== patch) return;
      const pos = capture();
      patch.workNote = data.workNote || "";
      patch.note.textContent = [data.notice, !data.patch?"没有可显示的代码差异":""].filter(Boolean).join(" · ");
      patch.note.hidden = !patch.note.textContent;
      if (data.patch) drawDiff(data,patch.body,patch.file.path);
      patch.data=data;
      if(data.modelNotes?.length)patch.readings.set(readingKey(pick),data.modelNotes);
      updateReading(patch);
      patch.node.style.minHeight = ""; patch.state="loaded";
      if(followScroll && lastTarget && String(lastTarget.code)===patch.id && ["new","old"].includes(lastTarget.side)) {
        marked=findRow(patch,lastTarget.side,lastTarget.line);
        marked?.classList.add("target");
      }
      restore(pos);
    } catch {
      if (patches.get(patch.id) !== patch) return;
      patch.state="error";patch.promise=null;
      patch.note.hidden=false;patch.note.textContent="改动读取失败。";
      const retry=element("button","重试");
      retry.onclick=()=>{patch.note.textContent="正在重试…";loadPatch(patch).then(()=>{if(lastTarget?.code && String(lastTarget.code)===patch.id)lastAnchor="";});};
      patch.note.append(retry);
    }
  })();
  return patch.promise;
}
function place(container,node,index) {
  if (container.children[index] !== node) container.insertBefore(node,container.children[index] || null);
}
function sharedFileGroup(file) {
  const group=element("div","","fileGroup sharedGroup");
  const pair=element("div","","codePair"),toggle=element("button","","sharedFiles"),note=questionButton("annotation");
  const list=element("div","","sharedPatches");
  list.hidden=true;
  pair.dataset.tone="0";
  toggle.setAttribute("aria-expanded","false");
  toggle.onclick=()=>{
    list.hidden=!list.hidden;
    toggle.setAttribute("aria-expanded",String(!list.hidden));
  };
  note.onclick=()=>openQuestion(file.sharedAnchor,{kind:"shared",text:note.textContent},"整组改动",file.session);
  pair.append(toggle,note);group.append(pair,list);
  return group;
}
function revealSharedPatch(patch) {
  const list=patch?.node.parentElement;
  if(list?.classList.contains("sharedPatches") && list.hidden)list.parentElement.querySelector(".sharedFiles").click();
}
function clearReader() {
  remember(); navigation++; observer.disconnect(); near.clear(); sections.clear(); patches.clear();
  turns=[];current=null;marked=null;lastAnchor="";lastTarget=null;
  stream.replaceChildren();$("ticks").replaceChildren();hideTip();reader.scrollTop=0;
  for (const dialog of ["picker","chatPicker","recordDetails"]) if ($(dialog).open) $(dialog).close();
}
function reconcile(changed) {
  const previousLast=turns.at(-1);
  const previousOp=previousLast?.item.operations?.[0]?.id;
  const watchingLatest=previousLast && current===previousLast && followScroll &&
    Math.abs(previousLast.node.getBoundingClientRect().top-reader.getBoundingClientRect().top)<100;
  const pos = changed ? storedPosition() : capture();
  if(changed && pos && followScroll) {lastAnchor=pos.lastAnchor || "";lastTarget=pos.lastTarget || null;}
  const sorted = [...journal.items].sort((a,b)=>(a.events[0]?.stamp||0)-(b.events[0]?.stamp||0) || (a.events[0]?.id||a.id)-(b.events[0]?.id||b.id));
  const canonical = new Set(sorted.filter(i=>i.feature.startsWith("auto-")).flatMap(i=>i.code.map(f=>String(f.id))));
  const seenFiles = new Set(), seenTurns = new Set();
  turns=sorted.map((item,index)=>{
    const id=key(item), turn=sections.get(id) || newTurn(item);
    sections.set(id,turn); seenTurns.add(id); turn.item=item;
    turn.index.textContent="第 "+(index+1)+" 轮 · "+time(item.events[0]?.stamp || 0);
    const label=item.requestLabel || item.title || basename(item.code[0]?.path || "工作记录");
    turn.title.textContent=label;turn.note.textContent=item.note;turn.note.hidden=!item.note || item.note===label;
    turn.tick.setAttribute("aria-label","第 "+(index+1)+" 轮 · "+label);
    place(stream,turn.node,index);place($("ticks"),turn.tick,index);
    renderOperations(turn,item.operations || []);
    const groupSizes=new Map();
    for (const file of item.code) {
      const patchId=String(file.id);
      if (seenFiles.has(patchId) || (!item.feature.startsWith("auto-") && canonical.has(patchId))) continue;
      seenFiles.add(patchId);
      let patch=patches.get(patchId);
      if (!patch || patch.file.annotationVersion !== file.annotationVersion) {
        if (patch) {observer.unobserve(patch.node);near.delete(patch);patch.node.remove();lastAnchor="";}
        patch=newPatch(file);patches.set(patchId,patch);observer.observe(patch.node);
      }
      const event=file.sharedAnchor?"shared-"+file.sharedAnchor:(file.event ?? "file-"+patchId);
      let group=turn.fileGroups.get(event);
      if(!group){
        group=file.sharedAnchor?sharedFileGroup(file):element("div","","fileGroup");
        turn.fileGroups.set(event,group);
      }
      const index=groupSizes.get(event) || 0;
      if(!index)place(turn.files,group,groupSizes.size);
      if(file.sharedAnchor){
        if(!index){
          const members=item.code.filter(f=>f.sharedAnchor===file.sharedAnchor);
          const paths=[...new Set(members.map(f=>f.path))];
          const toggle=group.querySelector(".sharedFiles");
          toggle.textContent=paths.map(basename).join(" · ");
          toggle.title=paths.join("\n");
          const note=group.querySelector(".annotation");
          note.textContent=file.sharedNote;
        }
        place(group.lastElementChild,patch.node,index);
      }else place(group,patch.node,index);
      groupSizes.set(event,index+1);
    }
    for(const [event,group] of turn.fileGroups){
      if(!groupSizes.has(event)){group.remove();turn.fileGroups.delete(event);}
    }
    return turn;
  });
  for(const [id,turn] of sections) if(!seenTurns.has(id)) {turn.node.remove();turn.tick.remove();sections.delete(id);}
  for(const [id,patch] of patches) if(!seenFiles.has(id)) {observer.unobserve(patch.node);near.delete(patch);patch.node.remove();patches.delete(id);}
  $("emptyBox").hidden=!!turns.length;
  if(pos) {
    restore(pos);
    const patch=patches.get(pos.patch);
    if(changed && patch && pos.row!=null) {
      const token=navigation;
      loadPatch(patch).then(()=>{if(token===navigation)restore(pos);});
    }
  }
  if(changed && !pos && turns.length) align(turns.at(-1).node,8);
  const latest=turns.at(-1);
  if(!changed && watchingLatest && latest?.item.operations?.length && latest.item.operations[0].id!==previousOp)
    align(latest.node,8);
  setCurrent(activeAt(reader.getBoundingClientRect().top+48));
  if($("picker").open) renderSearch();
  if($("recordDetails").open && detailItem) {
    detailItem=sections.get(key(detailItem))?.item;
    if(detailItem)updateDetails();else $("recordDetails").close();
  }
}
function updateDetails() {
  const root=element("div","","lanes"),lanes=new Map();
  detailItem.events.forEach((event,index)=>{
    let lane=lanes.get(event.actor);
    if(!lane){
      lane=element("div","","lane");lanes.set(event.actor,lane);root.append(lane);
    }
    const step=element("div","","laneStep");
    step.append(element("strong",(index+1)+" · "+event.state),element("p",event.note));
    lane.append(step);
  });
  $("chart").replaceChildren(root);
}
$("closeDetails").onclick=()=>$("recordDetails").close();

function renderSearch() {
  const term=$("search").value.trim().toLocaleLowerCase(), nav=$("features");
  const focus=nav.contains(document.activeElement)?document.activeElement.dataset.turn:null;
  const fragment=document.createDocumentFragment();
  for(const [index,turn] of turns.entries()) {
    const item=turn.item;
    if(![item.requestLabel,item.title,item.note,item.project,...item.code.map(f=>f.path)].join(" ").toLocaleLowerCase().includes(term))continue;
    const btn=element("button","第 "+(index+1)+" 轮 · "+turn.title.textContent);
    btn.dataset.turn=turn.id;btn.setAttribute("aria-current",String(turn===current));
    btn.onclick=()=>{$("picker").close();jumpTurn(turn);};
    fragment.append(btn);
  }
  nav.replaceChildren(fragment);$("noResults").hidden=!!nav.children.length;
  if(focus)Array.from(nav.children).find(btn=>btn.dataset.turn===focus)?.focus({preventScroll:true});
}
$("search").oninput=renderSearch;
$("choose").onclick=()=>{
  $("search").value="";renderSearch();$("picker").showModal();
  $("choose").setAttribute("aria-expanded","true");$("search").focus();
};
$("dismiss").onclick=()=>$("picker").close();
$("picker").onclose=()=>$("choose").setAttribute("aria-expanded","false");
$("sameName").onclick=()=>$("chatPicker").showModal();
$("closeChats").onclick=()=>$("chatPicker").close();
function showCandidates(list,title) {
  candidates=list;
  $("sameName").hidden=list.length<2;
  const buttons=list.map(candidate=>{
    const btn=element("button",(candidate.project || title || "聊天")+" · "+candidate.id);
    btn.setAttribute("aria-current",String(candidate.id===scope));
    btn.onclick=()=>{
      navigation++;revision++;choice=candidate.id;choiceTitle=title;
      $("chatPicker").close();lastPayload="";refresh();
    };
    return btn;
  });
  $("matches").replaceChildren(...buttons);
}
async function syncView() {
  if(!following || !followScroll || !scope || document.querySelector("dialog[open]"))return;
  const token=navigation;
  const res=await fetch("/api/viewport",{cache:"no-store"});
  if(!res.ok)throw Error("viewport");
  const {session,target}=await res.json();
  if(token!==navigation || session!==scope || !target?.feature || document.querySelector("dialog[open]"))return;
  const stamp=JSON.stringify([session,target.feature,target.code,target.side,target.line,target.mode]);
  lastTarget=target;
  if(lastAnchor===stamp)return;
  const turn=turns.find(t=>t.item.session===session && t.item.feature===target.feature);
  if(!turn)return;
  const patch=patches.get(String(target.code));
  if(target.code && !patch)return;
  if(patch){revealSharedPatch(patch);await loadPatch(patch);}
  if(token!==navigation || !followScroll || document.querySelector("dialog[open]"))return;
  lastAnchor=stamp;
  let row=null;
  if(patch && target.line && ["old","new"].includes(target.side)) {
    row=findRow(patch,target.side,target.line);
  }
  marked?.classList.remove("target");marked=row;marked?.classList.add("target");
  const node=row || patch?.node || turn.node;
  align(node,row?reader.clientHeight*.32:12);
  setCurrent(activeAt(reader.getBoundingClientRect().top+48));
  $("syncStatus").textContent=row?.classList.contains("segment")?"已定位到代码段":row?"已定位到代码行":patch?"已定位到改动":"已定位到轮次";
}
function accept(next,raw) {
  const ctx=next.context || {}, list=ctx.candidates || [], title=ctx.title || "";
  if(following && !ctx.session && !list.length && (scope || candidates.length)) return false;
  const nextScope=following ? ctx.session || "" : "workbench";
  if(following && choice && ((title && title!==choiceTitle) || (ctx.session && ctx.session!==choice))) {
    choice="";choiceTitle="";
  }
  if(following && !ctx.session && scope && contextTitle===title && list.some(c=>c.id===scope)) {
    showCandidates(list,title);return false;
  }
  const changed=scope!==nextScope;
  if(changed){clearReader();scope=nextScope;}
  journal=next;lastPayload=raw;
  syncDetailSwitch();
  if(following) {
    contextTitle=title || (changed?"":contextTitle);
    $("chatName").textContent=contextTitle || (scope?"当前聊天":"等待识别聊天");
    showCandidates(list,contextTitle);
    $("empty").textContent=scope?(next.activity[scope]?.text ? "最近活动 · "+next.activity[scope].text+"。 " : "")+"这个聊天的下一次工作区操作会显示在这里。":
      list.length?"有同名聊天，请选择当前聊天。":"打开已保存的 Codex 聊天后，记录会显示在这里。";
    if(!scope && list.length>1 && !$("chatPicker").open)$("chatPicker").showModal();
    if(changed)$("syncStatus").textContent=followScroll?"等待对应内容":"联动已暂停";
  } else $("empty").textContent="工作区操作会显示在这里。";
  reconcile(changed);
  return true;
}
let timer;
async function refresh() {
  clearTimeout(timer);
  if(busy){refreshPending=true;return;}
  busy=true;
  try {
    const seq=revision;
    const path=following?"/api/journal?follow=1&choice="+encodeURIComponent(choice):"/api/journal";
    const res=await fetch(path,{cache:"no-store"});
    if(!res.ok)throw Error("journal");
    const raw=await res.text();
    if(seq!==revision)return;
    const resolved=raw===lastPayload || accept(JSON.parse(raw),raw);
    $("connection").textContent="已连接";
    if(resolved)try {await syncView();}catch{$("syncStatus").textContent="联动重连中";}
  }catch{$("connection").textContent="连接中断 · 重试中";}
  finally{
    busy=false;
    timer=setTimeout(refresh,refreshPending?0:following?800:2000);
    refreshPending=false;
  }
}
async function openReader() {
  // Keep the old capture process indexing its journal while an upgraded reader opens it.
  const marker = "leaf-live-reader-v6";
  try {
    const ping = await fetch("/api/ping?reader=1",{cache:"no-store"});
    if (await ping.text() !== marker && location.hostname === "127.0.0.1") {
      const alternate = new URL(location.href);
      alternate.port = String(Number(location.port) + 111);
      const newer = await fetch(new URL("/api/ping?reader=1",alternate),{cache:"no-store"});
      if (newer.ok && await newer.text() === marker) {
        location.replace(alternate);
        return;
      }
    }
  } catch {}
  try{await initModels();}catch{}
  refresh();
}
openReader();
