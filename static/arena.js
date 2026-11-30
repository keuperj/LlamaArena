'use strict';
const $ = s => document.querySelector(s);
const node = (tag,text) => Object.assign(document.createElement(tag),{textContent:text});
const msg = text => { $('#message').textContent=text; };
async function api(path,method='GET',body){
  const r=await fetch(path,{method,headers:{'Content-Type':'application/json','X-Arena-UI':'1'},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});
  const data=await r.json(); if(!r.ok) throw Object.assign(new Error(data.detail||'Request failed'),{status:r.status}); return data;
}
function action(fn){return async event=>{event.preventDefault();const btn=event.submitter||event.currentTarget;btn.disabled=true;msg('');try{await fn(event)}catch(e){msg(e.message)}finally{btn.disabled=false}}}
let roster, editing=null;
function modelForm(model=null){
  editing=model;
  const f=$('#modelForm');f.reset();
  for(const k of ['name','url','model','tls_cert']) f.elements[k].value=model?model[k]:'';
  f.elements.name.readOnly=f.elements.model.readOnly=Boolean(model && roster.locked);
  f.elements.key.disabled=false;
  $('#modelHeading').textContent=model?'Edit '+model.name:'Add a model';
  $('#saveModel').textContent=model?'Save changes':'Add model';
  $('#cancelEdit').hidden=$('#keyHint').hidden=$('#clearKeyLabel').hidden=!model;
  f.hidden=!model && (roster.locked || roster.models.length>=5);
  if(model) (roster.locked?f.elements.url:f.elements.name).focus();
}
function modelRow(m){
  const path='/ui/models/'+m.id, li=node('li',`${m.name} · ${m.model}`);
  const status=node('small','');status.className='test-status';status.setAttribute('role','status');
  function button(label,handler){
    const b=node('button',label);b.type='button';b.className='secondary';b.onclick=action(handler);li.append(b);
  }
  button('Test model',async()=>{
    status.textContent='Testing saved settings…';
    try{const r=await api(path+'/test','POST');status.textContent=`Test passed · ${r.elapsed_ms} ms`}
    catch(e){status.textContent='Test failed: '+e.message}
  });
  button('Edit settings',()=>modelForm(m));
  if(!roster.locked)button('Remove',async()=>{await api(path,'DELETE');await admin()});
  li.append(status);return li;
}
async function admin(){
  let d;try{d=await api('/ui/admin')}catch(e){if(e.status!==401)throw e;$('#controls').hidden=true;$('#login').hidden=false;return}
  $('#login').hidden=true;$('#controls').hidden=false;$('#owner').textContent=`Signed in as ${d.owner} · ${d.models.length}/5 models. `+(d.locked?'Roster locked.':'The first successful round locks the roster.');
  roster=d;$('#models').replaceChildren(...d.models.map(modelRow));modelForm();await Promise.all([loadLog(),loadPreview()]);
}
let older=null;
async function loadLog(append=false){
  const form=$('#logFilter');const params=new URLSearchParams({ref:form.elements.ref.value.trim(),errors:form.elements.errors.checked});
  if(append && older)params.set('before',older);
  const d=await api('/ui/activity?'+params);const list=$('#logRows');if(!append)list.replaceChildren();
  for(const e of d.entries){const li=node('li',`${e.at} · ${e.source} · ${e.event} · ${e.detail}${e.ref?' · '+e.ref:''}`);if(e.error)li.className='error';list.append(li)}
  if(!list.children.length)list.append(node('li','No matching events.'));
  older=d.older;$('#olderLog').hidden=!older;
}
$('#logFilter').onsubmit=action(()=>loadLog());$('#olderLog').onclick=action(()=>loadLog(true));
$('#login').onsubmit=action(async e=>{const f=e.target;const body=Object.fromEntries(new FormData(f));f.reset();await api('/ui/login','POST',body);await admin()});
$('#cancelEdit').onclick=()=>modelForm();
$('#clearKey').onchange=e=>{const key=$('#modelForm').elements.key;key.disabled=e.target.checked;if(key.disabled)key.value=''};
$('#modelForm').onsubmit=action(async e=>{
  const body=Object.fromEntries(new FormData(e.target)), model=editing;
  if(model){
    if($('#clearKey').checked)body.key='';else if(!body.key)delete body.key;
    await api('/ui/models/'+model.id,'PUT',body);
  }else await api('/ui/models','POST',body);
  e.target.reset();await admin();msg(model?'Model settings saved.':'Model added.');
});
$('#logout').onclick=action(async()=>{await api('/ui/logout','POST');await admin()});
$('#refreshPreview').onclick=action(loadPreview);
$('#publish').onclick=action(async()=>{const d=await api('/ui/publish','POST');await loadPreview();msg(`Snapshot ${d.publication} published.`)});
async function liveRound(prompt){
  const r=await fetch('/ui/rounds/stream',{method:'POST',headers:{'Content-Type':'application/json','X-Arena-UI':'1'},body:JSON.stringify({prompt,share_replay:$('#shareReplay').checked})});
  if(!r.ok)throw new Error((await r.json()).detail||'Could not start comparison.');
  const reader=r.body.getReader(),decoder=new TextDecoder();let pending='';
  try{while(true){const {done,value}=await reader.read();if(done)break;pending+=decoder.decode(value,{stream:true});
    let split;while((split=pending.indexOf('\n'))>=0){const e=JSON.parse(pending.slice(0,split));pending=pending.slice(split+1);
      if(e.type==='error')throw new Error(e.detail);if(e.type==='result')return e.round;
      const states=Object.entries(e.states),finished=states.filter(([,s])=>s==='answered'||s==='failed').length;
      $('#meter').max=states.length;$('#meter').value=finished;
      $('#progressLabel').textContent=`${finished}/${states.length} finished · `+states.map(([k,s])=>`Model ${k}: ${s}`).join(' · ');
    }
  }}finally{reader.releaseLock()}
  throw new Error('Connection closed before the comparison finished.');
}
$('#promptForm').onsubmit=action(async()=>{
  const out=$('#answers');out.replaceChildren();$('#roundProgress').hidden=false;$('#meter').removeAttribute('value');$('#progressLabel').textContent='Starting comparison…';
  let d;try{d=await liveRound($('#prompt').value)}catch(e){$('#progressLabel').textContent+=' · Comparison stopped.';$('#meter').value=Number($('#meter').value);throw e}msg('Choose your preferred answer.');
  const headings={},buttons=[];for(const a of d.answers){const card=node('article','');card.className='card';const title=node('h2','Answer '+a.choice);headings[a.choice]=title;const text=renderAnswer(a);const b=node('button','Vote for '+a.choice);buttons.push(b);b.onclick=async()=>{buttons.forEach(x=>x.disabled=true);try{const v=await api(`/ui/rounds/${d.id}/vote`,'POST',{choice:a.choice,vote_token:d.vote_token});for(const [k,name] of Object.entries(v.models))headings[k].textContent=`Answer ${k} · ${name}`;msg('Vote recorded for '+v.winner+'.');b.textContent='Your choice ✓'}catch(e){msg(e.message);buttons.forEach(x=>x.disabled=false)}};card.append(title,text,b);out.append(card)}out.scrollIntoView({block:'start'});
});
for(const button of document.querySelectorAll('.examples button')){
  button.onclick=()=>{const prompt=$('#prompt');prompt.value=button.textContent;prompt.focus()};
}

function plotScores(target,scores,channel){
  const sorted=[...scores].sort((a,b)=>b[channel]-a[channel] || a.name.localeCompare(b.name));
  const max=Math.max(1,...sorted.map(score=>score[channel]));
  target.replaceChildren(...sorted.map(score=>{
    const row=node('li',''),caption=node('div',''),track=node('div','');
    caption.className='score-caption';caption.append(node('strong',score.name),node('span',channel==='total'?
      `${score.total} total · ${score.human} human · ${score.agent} agent`:`${score[channel]} ${channel} votes`));
    track.className='score-track';track.setAttribute('aria-hidden','true');
    for(const key of channel==='total'?['human','agent']:[channel]){
      const segment=node('span','');segment.className='bar-'+key;segment.style.width=`${100*score[key]/max}%`;track.append(segment);
    }
    row.append(caption,track);return row;
  }));
}

async function loadPreview(){
  const {scores}=await api('/ui/results-preview');plotScores($('#previewChart'),scores,'total');
  const count=scores.reduce((n,s)=>n+s.total,0);
  $('#previewSummary').textContent=count?`${count} collected vote${count===1?'':'s'} as of this refresh.`:'No votes collected yet.';
}

function renderScores(scores,channel){
  plotScores($('#scores'),scores,channel);
  const count=scores.reduce((sum,score)=>sum+score[channel],0);
  $('#vote-summary').textContent=`${count} ${channel==='total'?'':channel+' '}vote${count===1?'':'s'} in this snapshot.`;
}

async function showResults(){
  $('#results').hidden=false;
  const d=await api('/api/results');
  if(!d.publication){$('#snapshot').textContent='No results published yet.';return}
  $('#snapshot').textContent=`Snapshot ${d.publication} · ${d.published_at.replace('T',' ').replace('Z',' UTC')}`;
  $('#scores').hidden=false;$('#channels').hidden=false;
  const render=()=>renderScores(d.scores,$('#channels input:checked').value);
  $('#channels').onchange=render;render();
}

function cacheCount(n){$('#cacheCount').textContent=`${n} cached prompt${n===1?'':'s'} available from other participants.`}
$('#replayButton').onclick=action(async()=>{
  const out=$('#replayContent');out.replaceChildren();
  let d;try{d=await api('/ui/replay')}catch(e){if(e.status===404)cacheCount(0);throw e}
  cacheCount(d.cached_prompts);
  const prompt=node('p',d.prompt);prompt.className='replay-prompt';
  out.append(node('h3',`Shared ${d.source==='agent'?'agent':'human'} prompt`),prompt);
  const status=node('p','Choose the best answer to cast a human replay vote.');status.setAttribute('role','status');out.append(status);
  const cards=[];
  function reveal(ballot){
    for(const {choice,title,button} of cards){
      title.textContent=`Answer ${choice} · ${ballot.models[choice]}`;button.disabled=true;
      if(ballot.models[choice]===ballot.winner)button.textContent='Your choice ✓';
    }
    status.textContent=`Replay vote recorded for ${ballot.winner}.`;
  }
  for(const a of d.answers){
    const card=node('article',''),title=node('h3','Answer '+a.choice),button=node('button','Vote for '+a.choice);
    card.className='card';button.type='button';cards.push({choice:a.choice,title,button});
    button.onclick=async()=>{
      cards.forEach(c=>c.button.disabled=true);
      try{reveal(await api(`/ui/replay/${d.replay_id}/vote`,'POST',{choice:a.choice}))}
      catch(e){status.textContent=e.message;if(e.status!==409)cards.forEach(c=>c.button.disabled=false)}
    };
    card.append(title,renderAnswer(a),button);out.append(card);
  }
  if(d.ballot)reveal(d.ballot);
});

async function init(){
  const path=location.pathname;
  document.querySelector(`nav a[href="${path}"]`)?.setAttribute('aria-current','page');
  if(path==='/admin'){$('#admin').hidden=false;await admin();return}
  if(path==='/results'){await showResults();return}
  $('#arena').hidden=false;
  const d=await api('/api/status');$('#count').textContent=`${d.models} / 5 models`;cacheCount(d.cached_prompts);
  if(d.models<2){$('#promptForm button[type="submit"]').disabled=true;msg('Waiting for setup: the admin must add at least two models.')}
}
init().catch(e=>msg(e.message));
