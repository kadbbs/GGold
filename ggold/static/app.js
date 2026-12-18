const $ = id => document.getElementById(id);
const localTime = ms => new Date(ms).toLocaleTimeString("zh-CN", {timeZone:"Asia/Shanghai",hour12:false});
const origins = {schedule:"定时",manual:"手动",watch:"条件触发"};
const directions = {"偏多":"up","偏空":"down"};
let state, selected=null, tab="reports", older=[], lastView, busy=false, loading=false;
function el(tag, text, cls=""){
  const node=document.createElement(tag);
  node.className=cls;
  node.textContent=text;
  return node;
}
function rich(tag, text, cls=""){
  const node=el(tag,"",cls);
  let pos=0;
  for (const m of text.matchAll(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g)){
    const link=el("a",m[1]);
    link.href=m[2];
    link.target="_blank";
    link.rel="noopener noreferrer";
    node.append(text.slice(pos,m.index),link);
    pos=m.index+m[0].length;
  }
  node.append(text.slice(pos));
  return node;
}
for(let n=0;n<36;n++){
  const path=document.createElementNS("http://www.w3.org/2000/svg","path");
  path.setAttribute("d",`M0 ${205+n*2} C180 ${228-n*3},232 ${-22+n*6},370 ${76+n*3} S520 ${162-n*5},695 ${-61+n*5}`);
  path.setAttribute("stroke","#e0c58c");path.setAttribute("opacity",".34");
  path.setAttribute("stroke-width",".8");path.setAttribute("fill","none");$("wave").append(path);
}
function details(report){
  const last=report && Date.parse(report.created.replace(" ","T")+"+08:00");
  const historical=selected || (last && Date.now()-last>state.interval*120000);
  $("title").textContent=historical?"历史建议":"最新建议";
  $("stamp").textContent=report?.created || "";
  const box=$("advice");
  box.replaceChildren();
  if(!report){
    box.append(el("p",state.running?"正在研究市场，完成后会自动显示首份建议。":"暂无分析记录","empty"));
    return;
  }
  const summary=rich("div",report.summary,"summary");
  summary.append(el("small",`初始快照 ${report.coverage.latest.slice(0,19)}  ·  ${report.coverage.priced} / ${report.coverage.total} 个合约有成交价`));
  box.append(summary);
  for(const item of report.ideas){
    const card=el("section","","idea"), title=el("h3",""), risk=el("div","","risk");
    title.append(el("span",item.direction,"tag "+(directions[item.direction]||"")),el("span",item.symbols.join(" / ")));
    if(item.status) title.append(el("span",item.status));
    risk.append(el("b","风险"),rich("span",item.risk));
    card.append(title,rich("p",item.advice),risk);
    box.append(card);
  }
}
function draw(){
  if(!state)return;
  const reports=Array.from(new Map([...state.reports,...older].map(r=>[r.id,r])).values());
  const report=selected || reports[0];
  const view=JSON.stringify([reports.length,reports[0]?.id,selected?.id,tab,state.running,state.watches]);
  if(lastView===view)return;
  lastView=view;
  details(report);
  $("reports").setAttribute("aria-selected",tab==="reports");
  $("watches").setAttribute("aria-selected",tab==="watches");
  $("list").replaceChildren();
  $("more").hidden=tab!=="reports" || !reports.length || reports.at(-1).id<=1;
  if(tab==="reports"){
    for(const entry of reports){
      const btn=el("button","",entry.id===report.id?"current":"");
      const line=el("div","","row");
      line.append(el("b",entry.created.slice(5)),el("span",entry.triggers.map(t=>origins[t]).join(" · "),"meta"));
      btn.append(line,el("p",entry.summary));
      btn.onclick=()=>{selected=entry.id===reports[0].id?null:entry; draw();};
      $("list").append(btn);
    }
    if(!reports.length)$("list").append(el("div","暂无历史记录","meta"));
  }else{
    for(const w of state.watches){
      const card=el("div",""), kind={script:"脚本",at_time:"定时",market_update:"行情"}[w.kind];
      card.append(el("b",kind+" · "+(w.error?"检查异常":w.enabled?"监测中":"已停用")),el("p",w.reason));
      const op={gt:">",ge:"≥",lt:"<",le:"≤"}[w.op];
      const desc=w.kind==="market_update"?[w.symbol,({last_price:"最新价",volume:"成交量",open_interest:"持仓量",ask_price1:"卖一",bid_price1:"买一"})[w.field],op,w.threshold].join(" "):w.at||w.script;
      card.append(el("p",desc,"meta"));
      $("list").append(card);
    }
    if(!state.watches.length)$("list").append(el("div","暂无额外关注条件","meta"));
  }
}
function error(msg){
  $("error").hidden=!msg;
  $("error").textContent=msg || "";
}
function update(){
  const m=state.market;
  $("feed").textContent=state.market_error?"行情未连接":m.active?(m.valid?"行情在线":"行情延迟"):"已休市";
  $("feed").parentNode.classList.toggle("online",!!(m.valid&&m.active));
  $("total").textContent=m.total??"—";
  $("priced").textContent=m.priced??"—";
  $("latest").textContent=m.latest?.slice(11,19)||"—";
  $("day").textContent=(m.trading_day||"")+"  ·  每 "+state.interval+" 分钟";
  $("next").textContent=state.next_run?localTime(state.next_run*1000):"—";
  $("refresh").disabled=busy||state.running||!m.valid;
  $("refresh").classList.toggle("busy",!!state.running);
  $("refresh").querySelector("span").textContent=state.running?state.status:"立即分析";
  error(state.market_error||state.error||(!m.valid?"行情暂不可用，以下为过往记录。":""));
  draw();
}
async function load(){
  if(loading)return;
  loading=true;
  try{
    const res=await fetch("/api/status",{cache:"no-store",signal:AbortSignal.timeout(6000)});
    if(!res.ok)throw Error();
    const latest=await res.json();
    if(older.length && state)older=[...state.reports,...older].filter(r=>r.id<latest.reports.at(-1)?.id);
    state=latest;update();
  }catch{
    error("本地服务连接中断，页面保留上次数据。");
    $("feed").textContent="连接中断";
    $("feed").parentNode.classList.remove("online");
    $("refresh").disabled=true;
  }finally{loading=false;}
}
$("refresh").onclick=async()=>{
  busy=true;$("refresh").disabled=true;
  try{
    const r=await fetch("/api/analyse",{method:"POST",headers:{"X-GGold":"manual"}});
    if(!r.ok)throw Error();
    selected=null;setTimeout(load,400);
  }catch{error("未能启动分析，请检查服务状态。");}
  finally{busy=false;}
};
$("more").onclick=async()=>{
  $("more").disabled=true;
  try{
    const cursor=(older.at(-1)||state.reports.at(-1)).id;
    const r=await fetch("/api/reports?before="+cursor);
    older.push(...await r.json());draw();
  }catch{error("历史记录读取失败。");}
  finally{$("more").disabled=false;}
};
for(const key of ["reports","watches"])$(key).onclick=()=>{tab=key;draw();};
function clock(){$("clock").textContent=localTime(Date.now());}
clock();setInterval(clock,1000);load();setInterval(load,3000);
