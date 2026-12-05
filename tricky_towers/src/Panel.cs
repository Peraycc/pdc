namespace PurBridge
{
    /// <summary>Test panel served at http://127.0.0.1:port/ — Pur's bot settings, gamepad, live towers and events.</summary>
    internal static class Panel
    {
        public const string Html = @"<!DOCTYPE html>
<html lang='ru'><head><meta charset='utf-8'><title>PurBridge</title>
<meta name='viewport' content='width=device-width,initial-scale=1'>
<style>
:root{--bg:#14161a;--card:#1d2026;--line:#2c3038;--txt:#e6e6e6;--dim:#8b919c;--acc:#f2c14e;--pur:#7fd1b9}
*{box-sizing:border-box}body{margin:0;font:14px/1.4 system-ui,Segoe UI,sans-serif;background:var(--bg);color:var(--txt)}
header{padding:12px 16px;border-bottom:1px solid var(--line);display:flex;gap:16px;align-items:baseline;flex-wrap:wrap}
h1{font-size:16px;margin:0}h1 b{color:var(--acc)}#status{color:var(--dim)}
main{display:grid;grid-template-columns:minmax(300px,380px) 1fr;gap:16px;padding:16px}
@media(max-width:860px){main{grid-template-columns:1fr}}
.col{display:flex;flex-direction:column;gap:16px;min-width:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
.card h2{font-size:13px;margin:0 0 10px;color:var(--dim);font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.pad{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
button{background:#262a32;color:var(--txt);border:1px solid #363b45;border-radius:8px;padding:10px 6px;font:inherit;cursor:pointer;user-select:none;touch-action:none}
button small{display:block;color:var(--dim);font-size:11px;margin-top:2px}
button.on{background:var(--acc);color:#111;border-color:var(--acc)}button.on small{color:#333}
.row{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:8px}
.keys{color:var(--dim);font-size:12px;margin:10px 0 0}
.set{display:grid;grid-template-columns:110px 1fr;gap:8px 10px;align-items:center}
.set label{color:var(--dim)}select,input[type=range]{width:100%}
select{background:#262a32;color:var(--txt);border:1px solid #363b45;border-radius:6px;padding:5px}
.toggle{display:flex;gap:8px;align-items:center}
.big{font-size:15px;padding:12px;width:100%}
.big.onstate{background:var(--pur);color:#111;border-color:var(--pur)}
#note{color:var(--pur);margin-top:10px;min-height:20px}
canvas{width:100%;height:520px;background:#0f1114;border-radius:8px;display:block}
table{width:100%;border-collapse:collapse;margin-top:10px;font-size:12px;white-space:nowrap}td,th{padding:4px 6px;border-bottom:1px solid var(--line);text-align:left}th{color:var(--dim);font-weight:500}
tr.pur td{color:var(--pur)}
#events{font:12px/1.5 ui-monospace,Consolas,monospace;color:var(--dim);max-height:200px;overflow:auto}
#events .p{color:var(--pur)}
</style></head><body>
<header><h1><b>Пур</b> · PurBridge</h1><span id='status'>подключаюсь…</span> <a href='/replay' target='_blank' style='color:#7cc4ff;margin-left:12px'>реплеи ▸</a></header>
<main>
<div class='col'>
<section class='card'><h2>Пур играет</h2>
<button id='botToggle' class='big'>…</button>
<div class='set' style='margin-top:12px'>
<label for='skill'>Сила <span id='skillVal'></span></label><input id='skill' type='range' min='0.05' max='1' step='0.05'>
<label>Подстройка</label><span class='toggle'><input id='adaptive' type='checkbox'><span style='color:var(--dim)'>слабее, когда ведёт; сильнее, когда отстаёт</span></span>
<label for='spells'>Заклинания</label><select id='spells'><option value='auto'>сама</option><option value='manual'>по команде</option><option value='off'>не использует</option></select>
<label for='online'>Онлайн</label><select id='online'><option value='private'>с друзьями (приглашения)</option><option value='any'>везде, и с незнакомыми</option><option value='off'>не входит</option></select>
</div>
<div class='row' style='grid-template-columns:1fr 1fr'><button id='castLight'>Светлое<small>себе</small></button><button id='castDark'>Тёмное<small>сопернику</small></button></div>
<div id='note'></div>
</section>
<section class='card'><h2>Обвал на соседа</h2>
<button id='toppleToggle' class='big'>…</button>
<div class='set' style='margin-top:12px'>
<label for='toppleTarget'>Падает на</label><select id='toppleTarget'><option value='side'>соседа с той стороны</option><option value='tallest'>самую высокую башню</option><option value='random'>случайную башню</option></select>
</div>
<div class='row' style='grid-template-columns:1fr 1fr'><button id='pushPur'>Обрушить<small>башню Пур</small></button><button id='pushOther'>Обрушить<small>башню соперника</small></button></div>
<div id='toppleNote' style='color:var(--dim);margin-top:6px'></div>
</section>
<section class='card'><h2>Ульта и бочки</h2>
<div class='row' style='grid-template-columns:1fr 1fr'><button id='ultPur'>Наклон<small id='ultPurC'>башня Пур</small></button><button id='ultOther'>Наклон<small id='ultOtherC'>башня соперника</small></button></div>
<div class='row' style='grid-template-columns:1fr 1fr 1fr'><button id='barrelPur'>Бочка<small>следующим у Пур</small></button><button id='barrelOther'>Бочка<small>у соперника</small></button><button id='barrelBoom'>Взорвать<small>все бочки</small></button></div>
<div id='ultNote' style='color:var(--dim);margin-top:6px'></div>
</section>
<section class='card'><h2>Геймпад Пур (вручную)</h2>
<div class='pad'>
<button data-b='LeftTrigger'>⟲<small>поворот · Z</small></button>
<button data-b='DPadUp'>↑<small>поворот / вверх</small></button>
<button data-b='RightTrigger'>⟳<small>поворот · C</small></button>
<button data-b='DPadLeft'>←<small>влево</small></button>
<button data-b='DPadDown'>↓<small>вниз (держать)</small></button>
<button data-b='DPadRight'>→<small>вправо</small></button>
<button data-b='LeftBumper'>«<small>толкнуть · Q</small></button>
<span></span>
<button data-b='RightBumper'>»<small>толкнуть · E</small></button>
</div>
<div class='row'>
<button data-b='Action1'>A<small>ок · Enter</small></button>
<button data-b='Action2'>B<small>назад · Esc</small></button>
<button data-b='Action3'>X<small>· X</small></button>
<button data-b='Action4'>Y<small>· Y</small></button>
<button data-b='Options'>Start<small>· S</small></button>
</div>
<p class='keys'>Клавиши работают, пока активна эта вкладка. Игра продолжает работать в фоне.</p>
</section>
</div>
<div class='col'>
<section class='card'><h2>Башни</h2><canvas id='cv' width='900' height='520'></canvas>
<div style='overflow-x:auto'><table id='games'></table></div></section>
<section class='card'><h2>События</h2><div id='events'></div></section>
</div>
</main>
<script>
var KEYS={ArrowLeft:'DPadLeft',ArrowRight:'DPadRight',ArrowUp:'DPadUp',ArrowDown:'DPadDown',Enter:'Action1',Escape:'Action2',KeyX:'Action3',KeyY:'Action4',KeyS:'Options',KeyQ:'LeftBumper',KeyE:'RightBumper',KeyZ:'LeftTrigger',KeyC:'RightTrigger'};
var downAt={};
function get(u){return fetch(u).then(function(r){return r.json();});}
function send(b,on){fetch('/hold?b='+b+'&on='+(on?1:0)).catch(function(){});}
function press(b,el){if(downAt[b])return;downAt[b]=Date.now();send(b,true);if(el)el.classList.add('on');}
function release(b,el){if(!downAt[b])return;var held=Date.now()-downAt[b];delete downAt[b];setTimeout(function(){send(b,false);},Math.max(0,70-held));if(el)el.classList.remove('on');}
document.querySelectorAll('button[data-b]').forEach(function(el){var b=el.dataset.b;
el.addEventListener('pointerdown',function(e){e.preventDefault();el.setPointerCapture(e.pointerId);press(b,el);});
['pointerup','pointercancel','lostpointercapture'].forEach(function(t){el.addEventListener(t,function(){release(b,el);});});});
function btn(b){return document.querySelector('button[data-b='+b+']');}
addEventListener('keydown',function(e){if(e.target.tagName==='SELECT'||e.target.tagName==='INPUT')return;var b=KEYS[e.code];if(!b)return;e.preventDefault();if(!e.repeat)press(b,btn(b));});
addEventListener('keyup',function(e){var b=KEYS[e.code];if(!b)return;e.preventDefault();release(b,btn(b));});
addEventListener('blur',function(){Object.keys(downAt).forEach(function(b){release(b,btn(b));});});
var bot=null,editing=false;
document.getElementById('botToggle').onclick=function(){if(bot)get('/bot?on='+(bot.enabled?0:1)).then(function(b){bot=b;showBot();});};
var sk=document.getElementById('skill');
sk.oninput=function(){editing=true;document.getElementById('skillVal').textContent=Math.round(sk.value*100)+'%';};
sk.onchange=function(){get('/bot?skill='+sk.value).then(function(){editing=false;});};
document.getElementById('adaptive').onchange=function(e){get('/bot?adaptive='+(e.target.checked?1:0));};
document.getElementById('spells').onchange=function(e){get('/bot?spells='+e.target.value);};
document.getElementById('online').onchange=function(e){get('/online?join='+e.target.value);};
document.getElementById('toppleToggle').onclick=function(){if(topple)get('/topple?on='+(topple.enabled?0:1)).then(function(t){topple=t;showTopple();});};
document.getElementById('toppleTarget').onchange=function(e){get('/topple?target='+e.target.value);};
document.getElementById('pushPur').onclick=function(){get('/topple?push=pur');};
document.getElementById('pushOther').onclick=function(){get('/topple?push=other');};
document.getElementById('ultPur').onclick=function(){get('/ult?slot=pur');};
document.getElementById('ultOther').onclick=function(){get('/ult?slot=other');};
document.getElementById('barrelPur').onclick=function(){get('/barrel?next=pur');};
document.getElementById('barrelOther').onclick=function(){get('/barrel?next=other');};
document.getElementById('barrelBoom').onclick=function(){get('/barrel?boom=1');};
function showUlt(u,b,pur){if(!u)return;var ch=u.charge||{},mine=null,other=null;Object.keys(ch).forEach(function(k){if(k===pur)mine=ch[k];else if(other===null)other=ch[k];});
document.getElementById('ultPurC').textContent='башня Пур'+(mine!==null?' · '+Math.round(mine*100)+'%':'');
document.getElementById('ultOtherC').textContent='башня соперника'+(other!==null?' · '+Math.round(other*100)+'%':'');
document.getElementById('ultNote').textContent='ульта: '+u.key+' / Y, перезарядка '+u.recharge+' с'+(u.note?' · '+u.note:'')+(b?' · бочек за сессию: '+b.spawned+', взрывов: '+b.booms+(b.lastImpact?' (последний удар '+b.lastImpact.toFixed(1)+')':'')+(b.packs?' · скины: '+b.packs:'')+(b.note?' · '+b.note:''):'');}
var topple=null;
function showTopple(){if(!topple)return;var t=document.getElementById('toppleToggle');
t.textContent=topple.enabled?'Обвал включён — выключить ('+topple.key+')':'Включить обвал ('+topple.key+')';t.classList.toggle('onstate',topple.enabled);
var ts=document.getElementById('toppleTarget');if(document.activeElement!==ts)ts.value=topple.target;
document.getElementById('toppleNote').textContent=(topple.online?'по сети: '+(topple.netStatus||'—')+' · ':'')+'перелетело за матч: '+topple.match+(topple.note?' · '+topple.note:'');}
document.getElementById('castLight').onclick=function(){get('/spell?kind=light');};
document.getElementById('castDark').onclick=function(){get('/spell?kind=dark');};
function showBot(){if(!bot)return;var t=document.getElementById('botToggle');
t.textContent=bot.enabled?'Пур играет сама — выключить':'Включить: Пур играет сама';t.classList.toggle('onstate',bot.enabled);
if(!editing){sk.value=bot.skill;document.getElementById('skillVal').textContent=Math.round(bot.skill*100)+'%';}
var ad=document.getElementById('adaptive');if(document.activeElement!==ad)ad.checked=bot.adaptive;
var sp=document.getElementById('spells');if(document.activeElement!==sp)sp.value=bot.spells;
var n=bot.note||'';if(bot.enabled&&bot.effectiveSkill)n+=' · сила сейчас '+Math.round(bot.effectiveSkill*100)+'%';
document.getElementById('note').textContent=n;}
function f(n){return n==null?'—':(Math.round(n*100)/100);}
function esc(s){return String(s==null?'—':s).replace(/[&<>]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;'}[c];});}
function render(s){
var dev=s.device||{};bot=s.bot;showBot();if(s.topple){topple=s.topple;showTopple();}if(s.ult){var pid=null;(s.games||[]).forEach(function(x){if(dev.slot&&(x.controllerId===dev.slot||x.id===dev.slot))pid=x.id;});showUlt(s.ult,s.barrel,pid);}
var on=document.getElementById('online');if(s.online&&document.activeElement!==on)on.value=s.online.join;
document.getElementById('status').textContent='геймпад: '+(dev.attached?'подключён':'нет')+(dev.slot?' · слот '+dev.slot:' · без слота')+' · сцена '+(s.scene||'—')+(s.mode?' · '+s.mode.type+(s.mode.targetHeight!=null?' · линия '+f(s.mode.targetHeight):''):'')+(s.online&&s.online.inLobby?' · в онлайн-лобби':'');
var g=s.games||[];var h='<tr><th>слот</th><th>высота</th><th>блоков</th><th>сейчас</th><th>след.</th><th>заклинания</th></tr>';
g.forEach(function(x){var c=x.current;var pur=dev.slot&&x.controllerId===dev.slot;
h+='<tr class='+(pur?'pur':'')+'><td>'+esc(x.controllerId||x.type)+(pur?' (Пур)':'')+'</td><td>'+f(x.height)+'</td><td>'+(x.tower?x.tower.length:0)+'</td><td>'+(c?esc(c.r)+' '+f(c.x)+','+f(c.y)+' '+f(c.rot)+'°':'—')+'</td><td>'+esc(x.data&&x.data.next)+'</td><td>'+(x.spells?esc(x.spells.light)+' / '+esc(x.spells.dark):'—')+'</td></tr>';});
document.getElementById('games').innerHTML=g.length?h:'<tr><td>матч не идёт</td></tr>';
draw(g,dev.slot,s.mode,s.bot);}
function draw(g,slot,mode,bot){var cv=document.getElementById('cv');var w=cv.clientWidth,hh=cv.clientHeight;cv.width=w;cv.height=hh;var ctx=cv.getContext('2d');ctx.clearRect(0,0,w,hh);
if(!g.length){ctx.fillStyle='#8b919c';ctx.fillText('матч не идёт',12,20);return;}
var colW=w/g.length;
g.forEach(function(x,i){var pur=slot&&x.controllerId===slot;var polys=[];(x.tower||[]).forEach(function(p){(p.col||[]).forEach(function(q){polys.push({q:q,cur:false});});});
if(x.current)(x.current.col||[]).forEach(function(q){polys.push({q:q,cur:true});});
var active=bot&&['Off','Waiting'].indexOf(bot.phase)<0;var plan=pur&&active&&bot.plan?bot.plan.boxes:[];var floor=x.floorPart&&x.floorPart.col?x.floorPart.col:[];
var all=polys.map(function(o){return o.q;}).concat(plan).concat(floor);if(x.laserY!=null)all.push([[x.floorPart&&x.floorPart.col&&x.floorPart.col[0]?x.floorPart.col[0][0][0]:0,x.laserY]]);
var minX=1e9,maxX=-1e9,minY=1e9,maxY=-1e9;all.forEach(function(q){q.forEach(function(p){minX=Math.min(minX,p[0]);maxX=Math.max(maxX,p[0]);minY=Math.min(minY,p[1]);maxY=Math.max(maxY,p[1]);});});
if(minX>maxX){minX=-5;maxX=5;minY=0;maxY=10;}
var cx=(minX+maxX)/2;minX=Math.min(minX,cx-6);maxX=Math.max(maxX,cx+6);maxY=Math.max(maxY,minY+12);minY-=1;
var sc=Math.min((colW-20)/(maxX-minX),(hh-30)/(maxY-minY));var ox=i*colW+10+((colW-20)-(maxX-minX)*sc)/2-minX*sc,oy=hh-10+minY*sc;
function P(p){return [ox+p[0]*sc,oy-p[1]*sc];}
ctx.fillStyle=pur?'#7fd1b9':'#e6e6e6';ctx.font='12px system-ui';ctx.fillText((x.controllerId||x.type)+(pur?' · Пур':''),i*colW+10,16);
function poly(q){ctx.beginPath();q.forEach(function(p,j){var v=P(p);if(j)ctx.lineTo(v[0],v[1]);else ctx.moveTo(v[0],v[1]);});ctx.closePath();}
floor.forEach(function(q){poly(q);ctx.fillStyle='#3a3f48';ctx.fill();});
polys.forEach(function(o){poly(o.q);ctx.fillStyle=o.cur?'#f2c14e':(pur?'#7fd1b955':'#e6e6e633');ctx.fill();ctx.strokeStyle=o.cur?'#f2c14e':'#aaa';ctx.lineWidth=1;ctx.stroke();});
if(x.laserY!=null){var ly=P([0,x.laserY])[1];ctx.strokeStyle='#ff5a5a';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(i*colW+4,ly);ctx.lineTo((i+1)*colW-4,ly);ctx.stroke();}
if(plan.length){ctx.setLineDash([5,4]);ctx.strokeStyle='#7fd1b9';ctx.lineWidth=2;plan.forEach(function(q){poly(q);ctx.stroke();});ctx.setLineDash([]);}
});}
var lastEv=0,evLines=[];
function pollEvents(){get('/events?since='+lastEv).then(function(r){lastEv=r.last;(r.events||[]).forEach(function(e){var names={topple:'обвал',topple_push:'обрушил башню',topple_mode:'обвал на соседа',ult:'ульта',barrel:'бочка',barrel_boom:'взрыв бочки',place:'поставил',lose:'уронил',spell:'заклинание',finish:'финиш',mode:'режим',lobby_join:'вошёл',lobby_leave:'вышел',spell_ready:'есть заклинание',online_lobby:'онлайн',online_joined:'в онлайн-лобби'};
evLines.push('<div class='+(e.pur?'p':'')+'>'+esc((e.pur?'Пур':(e.who||'')))+' — '+esc(names[e.type]||e.type)+(e.detail?' '+esc(e.detail):'')+'</div>');});
if(evLines.length>60)evLines=evLines.slice(-60);var el=document.getElementById('events');el.innerHTML=evLines.slice().reverse().join('');}).catch(function(){});}
var busy=false;
function poll(){if(busy)return;busy=true;get('/state').then(render).catch(function(){document.getElementById('status').textContent='нет связи с игрой — игра запущена?';}).then(function(){busy=false;});}
setInterval(poll,250);poll();setInterval(pollEvents,700);pollEvents();
</script></body></html>";
    }
}
