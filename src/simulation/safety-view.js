// Incident view uses only streamed measurements, including in the offline replay.
const labels={local:'Local sensing',warning:'Driver warning',cooperative:'V2X + auto brake'};
let focusCar=1,outcomes={},markers=[],comparing=false;
const displayTime=t=>t==null?'—':t.toFixed(3)+' s';
const tag=i=>String(i+1).padStart(2,'0');
const tint=car=>car.impact_s!=null?'#ff725d':car.state==='Stopped'?'#4bc2a4':
    car.state.includes('brake')?'#f89748':car.state==='V2X slowing'?'#e4b135':'#52a9ed';
function configureInputs(){
 const enabled=$('scenario').value==='accident';
 $('safetyControls').hidden=!enabled;
 for(const el of $('safetyControls').querySelectorAll('input,select'))el.disabled=!enabled;
}
$('scenario').onchange=configureInputs;
configureInputs();
function setupView(data){
 const active=data.settings.scenario==='accident';
 $('safetyPanel').hidden=!active;
 $(active?'controlsSlot':'navHome').appendChild($('playback'));
 if(!active)return;
 focusCar=1;
 outcomes=data.comparison||{};
 set('modeName',labels[data.settings.response]+'  ·  '+data.fleet.length+' cars');
 set('studyNote',data.comparison?'Completed runs':'Same starting conditions');
 renderOutcomes();
}
function renderOutcomes(){
 const rows=Object.entries(labels).map(([mode,label])=>{
   const r=outcomes[mode];
   return '<tr><td>'+label+'</td><td>'+(r?r.secondary:'—')+'</td><td>'+(r?r.max_secondary_kmh.toFixed(1):'—')+'</td><td>'+(r?r.stopped:'—')+'</td></tr>';
 });
 $('outcomes').innerHTML='<table><tr><th>Mode</th><th>Secondary</th><th>Max km/h¹</th><th>Stopped</th></tr>'+rows.join('')+'</table><div class="line"><small>¹ Highest speed at a secondary impact. Stopped counts followers at rest without contact.</small></div>';
}
function saveOutcome(f){
 outcomes[meta.settings.response]=f.safety.stats;
 renderOutcomes();
}
$('study').onclick=async()=>{
 if(loading||comparing||!meta||meta.settings.scenario!=='accident')return;
 for(const key of ['vehicles','duration','seed','share','speed','spacing','impact','gateway','interference']){
  const value=['gateway','interference'].includes(key)?$(key).value==='On':+$(key).value;
  if(value!==meta.settings[key]){set('status','Run changed settings first');return}
 }
 comparing=true;$('study').disabled=$('run').disabled=true;
 try{
  for(const mode of Object.keys(labels)){
   if(outcomes[mode])continue;
   set('studyNote','Running '+labels[mode]);set('study','Comparing…');
   const res=await fetch('/run',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...meta.settings,response:mode})});
   if(!res.ok)throw Error('Run unavailable');
   const reader=res.body.pipeThrough(new TextDecoderStream()).getReader();
   let partial='';
   while(true){
    const {value,done}=await reader.read();if(done)break;
    const lines=(partial+value).split('\n');partial=lines.pop();
    for(const raw of lines){
     const row=JSON.parse(raw);
     if(row.done)outcomes[mode]=row.safety.stats;
    }
   }
   if(!outcomes[mode])throw Error('Missing results');
   renderOutcomes();
  }
  meta.comparison=outcomes;
  set('studyNote','Completed runs · seed '+meta.settings.seed);
 }catch(error){set('studyNote',error.message)}
 finally{comparing=false;$('study').disabled=$('run').disabled=false;set('study','Compare 3 modes')}
};
$('jump').onclick=()=>{
 at=Math.min(frames.at(-1).time,Math.max(0,meta.settings.impact-1.25));
 playing=true;idx=-1;
};
function choose(i){
 if(i<0)return;
 focusCar=i;idx=-1;
}
$('roster').onpointerdown=e=>{const row=e.target.closest('[data-car]');if(row)choose(+row.dataset.car)};
$('traffic').onclick=e=>choose(markers.findIndex(([x,y])=>Math.abs(x-e.offsetX)<18&&Math.abs(y-e.offsetY)<24));
function traffic(f,cars){
 const [c,w,h]=canvas('traffic'),y=h*.53;
 const opts=meta.settings,first=frames[0].positions,site=first[0][0]+opts.speed/3.6*opts.impact;
 const lo=Math.max(first.at(-1)[0]-32,f.positions.at(-1)[0]-Math.max(40,opts.spacing*.7));
 const hi=Math.max(site+36,lo+100);
 const screen=x=>25+(w-50)*(x-lo)/(hi-lo);
 const hit=f.safety.location!=null;
 c.fillStyle='#112b3c';c.fillRect(0,0,w,h);
 for(let x=0;x<w;x+=24)for(let j=0;j<h;j+=24){c.fillStyle='#1d394c';c.fillRect(x,j,1.6,1.6)}
 c.fillStyle='#34485b';c.fillRect(0,y-39,w,78);
 for(let dy of [-36,36])line(c,[[0,y+dy],[w,y+dy]],'#9bafbd',1.6);
 c.setLineDash([15,12]);line(c,[[0,y+23],[w,y+23]],'#7890a1');c.setLineDash([]);
 c.font='12px Segoe UI';c.fillStyle='#b4c9db';c.fillText('Travel direction  →',14,22);
 const incidentX=screen(site);
 if(hit){
  c.fillStyle='#ff715927';c.fillRect(incidentX-17,y-53,34,106);
  c.setLineDash([3,3]);line(c,[[incidentX,32],[incidentX,y+46]],'#fe826b',1.5);c.setLineDash([]);
  c.textAlign='right';c.fillStyle='#ff9b87';c.fillText('Impact · '+f.safety.location.toFixed(0)+' m',w-14,22);
 }
 const icon=Math.max(6,Math.min(32,(w-60)/cars.length*.8));
 // Spread the icons slightly at standstill so stopped cars remain distinguishable.
 markers=f.positions.map(([x])=>[screen(x),y]);
 for(let i=1;i<markers.length;i++)markers[i][0]=Math.min(markers[i][0],markers[i-1][0]-icon-6);
 const active=markers[focusCar];
 if(hit&&cars[focusCar].first_warning_s!=null&&f.time-cars[focusCar].first_warning_s<1.5){
  c.strokeStyle='#64edce';c.lineWidth=2;c.beginPath();c.moveTo(incidentX,y-16);
  c.quadraticCurveTo((incidentX+active[0])/2,y-124,active[0],y-16);c.stroke();
 }
 markers.forEach(([x,y],i)=>{
  const car=cars[i],col=tint(car);
  c.save();c.translate(x,y);c.scale(icon/32,icon/32);
  if(i===focusCar){c.strokeStyle='#fff';c.lineWidth=2;c.beginPath();c.roundRect(-19,-13,38,26,7);c.stroke()}
  c.fillStyle=col;c.beginPath();c.roundRect(-16,-9,32,18,5);c.fill();
  c.fillStyle='#1b3449';c.fillRect(-10,-6,4,12);c.fillRect(5,-6,5,12);
  c.fillStyle='#fff';c.fillRect(13,-6,2,4);c.fillRect(13,2,2,4);
  if(car.first_brake_s!==null){c.fillStyle='#ff4636';c.fillRect(-16,-8,3,5);c.fillRect(-16,3,3,5)}
  if(car.impact_s!==null){line(c,[[-6,-6],[6,6]],'#fff',2);line(c,[[-6,6],[6,-6]],'#fff',2)}
  c.restore();c.textAlign='center';
  if(i===focusCar||icon>21){c.font='bold 12px Segoe UI';c.fillStyle='#fff';c.fillText(tag(i),x,y-21);c.fillStyle=col;c.fillText(Math.round(car.speed_kmh),x,y+58)}
 });
 c.textAlign='left';c.font='12px Segoe UI';c.fillStyle='#b5d1df';
 c.fillText('Speed in km/h  ·  Icon spacing expanded near stops',14,h-12);
}
function historyChart(f,i,cars){
 const [c,w,h]=canvas('speedChart'),cfg=meta.settings;
 const px=t=>43+(w-63)*t/cfg.duration,py=s=>h-28-(h-48)*s/cfg.speed;
 c.font='11px Segoe UI';c.fillStyle='#62758b';
 for(const ratio of [0,.25,.5,.75,1]){
  const speed=cfg.speed*ratio,y=py(speed);line(c,[[43,y],[w-20,y]],'#e2e9ee');
  c.fillText(Math.round(speed),12,y+4);c.fillText((cfg.duration*ratio).toFixed(0)+'s',px(cfg.duration*ratio)-8,h-9)
 }
 if(f.time>=cfg.impact){c.setLineDash([4,3]);line(c,[[px(cfg.impact),15],[px(cfg.impact),h-28]],'#db644c',1.5);c.setLineDash([])}
 for(const j of [...cars.keys()].sort((a,b)=>(a===focusCar)-(b===focusCar))){
  const color=j===focusCar?'#087663':j===0?'#dc6b52':'#b4c6d4';
  line(c,frames.slice(0,i+1).map(row=>[px(Math.min(cfg.duration,row.time)),py(row.safety.cars[j].speed_kmh)]),color,j===focusCar?3:1.3)
 }
}
function showSafety(f,i){
 const {cars,stats,location}=f.safety,car=cars[focusCar];
 const impact=meta.settings.impact;
 set('incident',location==null?'Impact in '+Math.max(0,impact-f.time).toFixed(1)+' s':'Crash at '+impact.toFixed(1)+' s');
 $('incident').classList.toggle('hit',location!=null);
 set('counts',stats.warned+' warned  ·  '+stats.stopped+' stopped  ·  '+stats.secondary+' secondary impacts');
 const scroll=$('roster').scrollTop;
 $('roster').innerHTML=cars.map((v,j)=>'<button data-car="'+j+'" class="car '+(j===focusCar?'active':'')+'"><span>'+tag(j)+'<small>'+v.radio+'</small></span><span>'+v.state+'<em><i style="background:'+tint(v)+';width:'+Math.min(100,100*v.speed_kmh/meta.settings.speed)+'%"></i></em></span><b>'+v.speed_kmh.toFixed(0)+'</b></button>').join('');
 $('roster').scrollTop=scroll;
 set('focus','Car '+tag(focusCar)+'  ·  '+car.state+'  ·  '+car.speed_kmh.toFixed(1)+' km/h  ·  '+car.neighbors+' fresh tracks');
 set('chartTitle','Car '+tag(focusCar)+'  ·  speed over time');
 set('trace','First alert '+displayTime(car.first_warning_s)+(car.route?' via '+car.route.toLowerCase():'')+'   ·   First brake '+displayTime(car.first_brake_s)+(car.cause?' ('+car.cause+')':'')+'   ·   Minimum gap '+(car.min_gap_m==null?'—':car.min_gap_m.toFixed(1)+' m'));
 traffic(f,cars);historyChart(f,i,cars);
}
