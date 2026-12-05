namespace PurBridge
{
    /// <summary>The replay viewer page (generated from viewer.html).</summary>
    internal static class ReplayViewer
    {
        public const string Html = @"<!DOCTYPE html>
<html lang='ru'><head><meta charset='utf-8'><title>Пур — реплеи Tricky Towers</title>
<style>
:root{--bg:#14161c;--panel:#1d2029;--line:#2c3040;--text:#e6e8ef;--dim:#8b90a3;--acc:#7cc4ff;--pur:#c99bff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:13px/1.4 system-ui,Segoe UI,sans-serif;display:flex;flex-direction:column;height:100vh}
header{display:flex;gap:8px;align-items:center;padding:8px 10px;background:var(--panel);border-bottom:1px solid var(--line);flex-wrap:wrap}
header select,header button,header input[type=file]{background:#272b38;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font:inherit}
header button:hover{border-color:var(--acc)}#time{font-variant-numeric:tabular-nums;min-width:110px;color:var(--dim)}
#slider{flex:1;min-width:200px;accent-color:var(--acc)}
main{flex:1;display:flex;min-height:0}#view{flex:1;position:relative;min-width:0}canvas{width:100%;height:100%;display:block}
aside{width:380px;background:var(--panel);border-left:1px solid var(--line);overflow:auto;padding:10px}
h3{margin:12px 0 6px;font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--dim)}
.ev{padding:2px 0;color:var(--dim)}.ev.pur{color:var(--pur)}.ev.now{color:var(--text)}
table{border-collapse:collapse;width:100%;font-size:12px;font-variant-numeric:tabular-nums}td,th{padding:2px 4px;border-bottom:1px solid var(--line);text-align:right}th{color:var(--dim);font-weight:500}td:first-child,th:first-child{text-align:left}
tr.chosen td{color:var(--pur)}.kv{display:grid;grid-template-columns:auto 1fr;gap:2px 10px}.kv span:nth-child(odd){color:var(--dim)}
#ticks{position:relative;height:6px;margin:0 10px}.tick{position:absolute;top:0;width:2px;height:6px;background:var(--pur);opacity:.6}
.hint{color:var(--dim);font-size:12px}
</style></head><body>
<header>
  <select id='files'><option value=''>— реплей —</option></select>
  <input type='file' id='local' accept='.jsonl,.txt'>
  <button id='play' title='пробел'>▶</button>
  <button id='back' title='←'>◀ кадр</button><button id='fwd' title='→'>кадр ▶</button>
  <button id='prevd' title='['>⟨ решение</button><button id='nextd' title=']'>решение ⟩</button>
  <select id='speed'><option>0.25</option><option>0.5</option><option selected>1</option><option>2</option><option>4</option></select>
  <label class='hint'><input type='checkbox' id='whole'> вся высота</label>
  <input type='range' id='slider' min='0' max='0' value='0'>
  <span id='time'>—</span>
</header>
<div id='ticks'></div>
<main><div id='view'><canvas id='cv'></canvas></div>
<aside><div id='info' class='hint'>Выбери реплей из списка или открой файл <b>pur_replays/*.jsonl</b>.<br><br>Пробел — пуск/пауза, ←/→ — кадр, [ / ] — решения Пур.</div></aside></main>
<script>
const COLORS={BRICK_I:'#4fc3f7',BRICK_O:'#ffd54f',BRICK_T:'#ba68c8',BRICK_L:'#ff9800',BRICK_J:'#5c6bc0',BRICK_S:'#66bb6a',BRICK_Z:'#ef5350'};
let R=null, idx=0, playing=false, lastTs=0, simT=0, cache=null;
const $=s=>document.querySelector(s), cv=$('#cv'), ctx=cv.getContext('2d');

function parse(text){
  const r={start:null,shapes:{},frames:[],events:[],decisions:[]};
  for(const line of text.split('\n')){
    if(!line.trim())continue; let o; try{o=JSON.parse(line)}catch(e){continue}
    if(o.k==='start')r.start=o; else if(o.k==='shape')r.shapes[o.id]=o; else if(o.k==='f')r.frames.push(o);
    else if(o.k==='e')r.events.push(o); else if(o.k==='d')r.decisions.push(o);
  }
  // world extents per game for the full-height view
  r.ext={};
  for(const f of r.frames)for(const g of f.g){
    const e=r.ext[g.id]||(r.ext[g.id]={x0:1e9,x1:-1e9,y0:1e9,y1:-1e9});
    for(const p of g.p){e.x0=Math.min(e.x0,p[1]);e.x1=Math.max(e.x1,p[1]);e.y0=Math.min(e.y0,p[2]);e.y1=Math.max(e.y1,p[2]);}
  }
  return r;
}
function load(text,name){
  R=parse(text); idx=0; cache=null; simT=R.frames.length?R.frames[0].t:0;
  $('#slider').max=Math.max(0,R.frames.length-1); $('#slider').value=0;
  const tk=$('#ticks'); tk.innerHTML=''; const T=R.frames.length?R.frames[R.frames.length-1].t:1;
  for(const d of R.decisions){const e=document.createElement('div');e.className='tick';e.style.left=(100*d.t/T)+'%';tk.appendChild(e);}
  document.title='Пур — '+name; draw();
}
// state at frame i: start from the nearest keyframe before it and apply the changes
function stateAt(i){
  if(cache&&cache.i<=i&&i-cache.i<200){for(let k=cache.i+1;k<=i;k++)apply(cache.s,R.frames[k]);cache.i=i;return cache.s;}
  let k=i; while(k>0&&!R.frames[k].kf)k--;
  const s={}; for(let m=k;m<=i;m++)apply(s,R.frames[m]); cache={i,s}; return s;
}
function apply(s,f){
  for(const g of f.g){
    let G=s[g.id]; if(!G||f.kf){const parts=f.kf?{}:(G?G.parts:{});G=s[g.id]={parts};}
    for(const p of g.p)G.parts[p[0]]=p;
    if(g.x)for(const id of g.x)delete G.parts[id];
    G.c=g.c; G.roof=g.roof; G.laser=g.laser; G.fin=g.fin; G.h=g.h; G.done=g.done;
  }
  s._b=f.b; s._o=f.o; s._t=f.t;
}
function polysOf(p){
  const sh=R.shapes[p[0]]; if(!sh)return [];
  const a=p[3]*Math.PI/180, c=Math.cos(a), si=Math.sin(a), sc=p[4]||1;
  return sh.polys.map(poly=>poly.map(([x,y])=>[p[1]+(c*x-si*y)*sc,p[2]+(si*x+c*y)*sc]));
}
function draw(){
  const W=cv.clientWidth,H=cv.clientHeight; cv.width=W*devicePixelRatio; cv.height=H*devicePixelRatio; ctx.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0);
  ctx.fillStyle='#14161c'; ctx.fillRect(0,0,W,H);
  if(!R||!R.frames.length)return;
  const f=R.frames[idx], s=stateAt(idx), ids=Object.keys(s).filter(k=>k[0]!=='_').sort();
  const pur=R.start&&R.start.pur, pw=W/Math.max(1,ids.length);
  ids.forEach((gid,gi)=>{
    const G=s[gid], parts=Object.values(G.parts);
    // view: around the floor in x; follow the tower in y
    const floor=parts.find(p=>R.shapes[p[0]]&&/Floor/.test(R.shapes[p[0]].r))||parts[0]; if(!floor)return;
    const cx=floor[1]; let y0,y1; const top=(G.h||0);
    if($('#whole').checked){const e=R.ext[gid];y0=e.y0-3;y1=Math.max(e.y1,top)+6;} else {y1=Math.max(top+8,14);y0=Math.max(y1-30,(R.ext[gid].y0)-3);}
    const scale=Math.min((pw-20)/24,(H-30)/(y1-y0)); const ox=gi*pw+pw/2, oy=H-10;
    const X=x=>ox+(x-cx)*scale, Y=y=>oy-(y-y0)*scale;
    ctx.save(); ctx.beginPath(); ctx.rect(gi*pw,0,pw,H); ctx.clip();
    ctx.fillStyle=gid===pur?'#c99bff':'#8b90a3'; ctx.font='600 13px system-ui'; ctx.fillText(gid+(gid===pur?' — Пур':'')+(G.done?' (финиш)':''),gi*pw+10,18);
    // grid
    ctx.strokeStyle='#1f2230'; ctx.lineWidth=1;
    for(let gx=Math.floor(cx-12);gx<=cx+12;gx++){ctx.beginPath();ctx.moveTo(X(gx),0);ctx.lineTo(X(gx),H);ctx.stroke();}
    for(const p of parts){
      const sh=R.shapes[p[0]]; if(!sh)continue; const isFloor=/Floor/.test(sh.r), isCur=p[0]===G.c, isRoof=p[0]===G.roof||/ROOF/.test(sh.r);
      ctx.fillStyle=isFloor?'#3a3f52':isRoof?'#d4a94a':(COLORS[sh.r]||'#9e9e9e'); ctx.globalAlpha=isCur?0.95:0.85;
      for(const poly of polysOf(p)){ctx.beginPath();poly.forEach(([x,y],k)=>k?ctx.lineTo(X(x),Y(y)):ctx.moveTo(X(x),Y(y)));ctx.closePath();ctx.fill();
        ctx.globalAlpha=1;ctx.strokeStyle=isCur?'#fff':'#0008';ctx.lineWidth=isCur?2:1;ctx.stroke();}
    }
    ctx.globalAlpha=1;
    if(G.laser!=null){ctx.strokeStyle='#ff5252';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(gi*pw,Y(G.laser));ctx.lineTo(gi*pw+pw,Y(G.laser));ctx.stroke();}
    if(G.fin!=null){ctx.strokeStyle='#69f0ae';ctx.setLineDash([8,6]);ctx.beginPath();ctx.moveTo(gi*pw,Y(G.fin));ctx.lineTo(gi*pw+pw,Y(G.fin));ctx.stroke();ctx.setLineDash([]);}
    const b=s._b;
    if(b&&b.game===gid&&b.plan){ctx.strokeStyle='#fff';ctx.setLineDash([5,4]);ctx.lineWidth=1.5;
      for(const q of b.plan){ctx.strokeRect(X(q[0]),Y(q[3]),(q[2]-q[0])*scale,(q[3]-q[1])*scale);} ctx.setLineDash([]);
      if(b.tuckY!=null){ctx.fillStyle='#c99bff';ctx.beginPath();ctx.arc(X(b.dropX),Y(b.tuckY),4,0,7);ctx.fill();}}
    if(s._o)for(const o of s._o){if(Math.abs(o[0]-cx)<12){ctx.fillStyle=o[2]?'#7e57c2':'#ff80ab';ctx.beginPath();ctx.arc(X(o[0]),Y(o[1]),6,0,7);ctx.fill();}}
    ctx.restore();
  });
  $('#time').textContent=f.t.toFixed(1)+' / '+R.frames[R.frames.length-1].t.toFixed(1)+' с';
  info(f.t,s);
}
function esc(t){return String(t==null?'':t).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
function info(t,s){
  let h='';
  if(R.start)h+=`<div class='kv'><span>режим</span><span>${esc(R.start.mode)}</span><span>версия</span><span>${esc(R.start.version)}</span><span>начало</span><span>${esc(R.start.time)}</span></div>`;
  const b=s._b; if(b)h+=`<h3>Пур сейчас</h3><div class='kv'><span>фаза</span><span>${esc(b.ph)}</span><span>мысль</span><span>${esc(b.n)}</span></div>`;
  let d=null; for(const x of R.decisions){if(x.t<=t)d=x;else break;}
  if(d){const D=d.d,c=D.chosen;
    h+=`<h3>Решение (${d.t.toFixed(1)} с)${D.replan?' — перепланирование '+D.replan:''}</h3><div class='kv'><span>блок</span><span>${esc(D.r)}</span>`;
    if(D.ctx)h+=`<span>режим</span><span>${esc(D.ctx.kind)}${D.ctx.wind?' · ветер '+D.ctx.wind:''}</span><span>цель</span><span>${D.ctx.target==null?'—':(+D.ctx.target).toFixed(2)}</span>`;
    h+='</div>';
    if(D.top){h+=`<table><tr><th>вариант</th><th>оценка</th><th>опора</th><th>касание</th><th>пустоты</th><th>struct</th></tr>`;
      const rows=D.top.slice(); if(c&&!rows.some(r=>r.x===c.x&&r.q===c.q&&r.y===c.y))rows.push(c);
      for(const r of rows){const ch=c&&r.x===c.x&&r.q===c.q&&r.y===c.y;
        h+=`<tr class='${ch?'chosen':''}'><td>${r.q*90}° x${(+r.x).toFixed(1)} y${(+r.y).toFixed(1)}${r.tuck?' толчок×'+r.nudges:''}${r.anchored?' рычаг':''}${r.fused?' лиана':''}${r.finisher?' финиш':''}</td><td>${(+r.score).toFixed(1)}</td><td>${(+r.margin).toFixed(2)}</td><td>${(+r.contact).toFixed(2)}</td><td>${(+r.holes).toFixed(2)}</td><td>${r.structTip!=null?(+r.structTip).toFixed(1)+(r.counter>0?' / +'+(+r.counter).toFixed(1):''):''}</td></tr>`;}
      h+='</table>';}
  }
  h+='<h3>События</h3>';
  const ev=R.events.filter(e=>e.t<=t).slice(-14);
  for(const e of ev){const E=e.ev;h+=`<div class='ev ${E.pur?'pur':''} ${t-e.t<1?'now':''}'>${e.t.toFixed(1)} · ${esc(E.type)} ${esc(E.who||'')} ${esc(E.detail||'')}</div>`;}
  $('#info').innerHTML=h; $('#info').className='';
}
function seek(i){if(!R)return;idx=Math.max(0,Math.min(R.frames.length-1,i));$('#slider').value=idx;simT=R.frames[idx].t;draw();}
function loop(ts){
  if(playing&&R){const dt=Math.min(0.1,(ts-lastTs)/1000)*parseFloat($('#speed').value);simT+=dt;
    let i=idx;while(i<R.frames.length-1&&R.frames[i+1].t<=simT)i++;
    if(i!==idx){idx=i;$('#slider').value=idx;draw();} if(idx>=R.frames.length-1){playing=false;$('#play').textContent='▶';}}
  lastTs=ts;requestAnimationFrame(loop);
}
requestAnimationFrame(loop);
function jumpDecision(dir){if(!R||!R.decisions.length)return;const t=R.frames[idx].t;
  const list=dir>0?R.decisions.filter(d=>d.t>t+0.01):R.decisions.filter(d=>d.t<t-0.01).reverse(); if(!list.length)return;
  const target=list[0].t; let i=0;while(i<R.frames.length-1&&R.frames[i].t<target)i++; seek(i);}
$('#play').onclick=()=>{playing=!playing;$('#play').textContent=playing?'⏸':'▶';if(R&&idx>=R.frames.length-1)seek(0);};
$('#back').onclick=()=>seek(idx-1); $('#fwd').onclick=()=>seek(idx+1);
$('#prevd').onclick=()=>jumpDecision(-1); $('#nextd').onclick=()=>jumpDecision(1);
$('#slider').oninput=e=>seek(+e.target.value); $('#whole').onchange=draw; window.onresize=draw;
document.onkeydown=e=>{if(e.target.tagName==='SELECT')return;if(e.key===' '){e.preventDefault();$('#play').click();}
  else if(e.key==='ArrowLeft')seek(idx-1);else if(e.key==='ArrowRight')seek(idx+1);else if(e.key==='[')jumpDecision(-1);else if(e.key===']')jumpDecision(1);};
$('#local').onchange=e=>{const f=e.target.files[0];if(!f)return;f.text().then(t=>load(t,f.name));};
$('#files').onchange=e=>{const n=e.target.value;if(!n)return;fetch('/replays/'+encodeURIComponent(n)).then(r=>r.text()).then(t=>load(t,n));};
fetch('/replays').then(r=>r.json()).then(list=>{for(const n of list.files.slice().reverse()){const o=document.createElement('option');o.value=o.textContent=n;$('#files').appendChild(o);}
  const q=new URLSearchParams(location.search).get('f'); if(q){$('#files').value=q;$('#files').onchange({target:{value:q}});}}).catch(()=>{});
</script></body></html>
";
    }
}
