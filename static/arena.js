'use strict';
const $ = s => document.querySelector(s);
const node = (tag,text) => Object.assign(document.createElement(tag),{textContent:text});
const msg = text => { $('#message').textContent=text; };
async function api(path,method='GET',body){
  const r=await fetch(path,{method,headers:{'Content-Type':'application/json','X-Arena-UI':'1'},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});
  const data=await r.json(); if(!r.ok) throw Object.assign(new Error(data.detail||'Request failed'),{status:r.status}); return data;
}
function action(fn){return async event=>{event.preventDefault();const btn=event.submitter||event.currentTarget;btn.disabled=true;msg('');try{await fn(event)}catch(e){msg(e.message)}finally{btn.disabled=false}}}
async function admin(){
  let d;try{d=await api('/ui/admin')}catch(e){if(e.status!==401)throw e;$('#controls').hidden=true;$('#login').hidden=false;return}
  $('#login').hidden=true;$('#controls').hidden=false;$('#owner').textContent=`Signed in as ${d.owner} · ${d.models.length}/5 models. `+(d.locked?'Roster locked.':'The first successful round locks the roster.');
  $('#models').replaceChildren();for(const m of d.models){const li=node('li',`${m.name} · ${m.model}`);if(!d.locked){const b=node('button','Remove');b.className='secondary';b.onclick=action(async()=>{await api('/ui/models/'+m.id,'DELETE');await admin()});li.append(b)}$('#models').append(li)}$('#modelForm').hidden=d.locked||d.models.length>=5;
}
$('#login').onsubmit=action(async e=>{const f=e.target;const body=Object.fromEntries(new FormData(f));f.reset();await api('/ui/login','POST',body);await admin()});
$('#modelForm').onsubmit=action(async e=>{await api('/ui/models','POST',Object.fromEntries(new FormData(e.target)));e.target.reset();await admin()});
$('#logout').onclick=action(async()=>{await api('/ui/logout','POST');await admin()});
$('#publish').onclick=action(async()=>{const d=await api('/ui/publish','POST');msg(`Snapshot ${d.publication} published.`)});
$('#promptForm').onsubmit=action(async()=>{
  const out=$('#answers');out.replaceChildren();msg('Waiting for all models…');const d=await api('/ui/rounds','POST',{prompt:$('#prompt').value});msg('Choose your preferred answer.');
  const headings={},buttons=[];for(const a of d.answers){const card=node('article','');card.className='card';const title=node('h2','Answer '+a.choice);headings[a.choice]=title;const text=node('p',a.text);text.className='reply';const b=node('button','Vote for '+a.choice);buttons.push(b);b.onclick=async()=>{buttons.forEach(x=>x.disabled=true);try{const v=await api(`/ui/rounds/${d.id}/vote`,'POST',{choice:a.choice,vote_token:d.vote_token});for(const [k,name] of Object.entries(v.models))headings[k].textContent=`Answer ${k} · ${name}`;msg('Vote recorded for '+v.winner+'.');b.textContent='Your choice ✓'}catch(e){msg(e.message);buttons.forEach(x=>x.disabled=false)}};card.append(title,text,b);out.append(card)}out.scrollIntoView({block:'start'});
});
for(const button of document.querySelectorAll('.examples button')){
  button.onclick=()=>{const prompt=$('#prompt');prompt.value=button.textContent;prompt.focus()};
}

function renderScores(scores,channel){
  const labels={name:'Model',human:'Human votes',agent:'Agent votes',total:'Total votes'};
  const columns=channel==='total'?['name','human','agent','total']:['name',channel];
  const sorted=[...scores].sort((a,b)=>b[channel]-a[channel] || a.name.localeCompare(b.name));
  $('#scores thead tr').replaceChildren(...columns.map(k=>node('th',labels[k])));
  $('#scores tbody').replaceChildren(...sorted.map(score=>{
    const row=node('tr','');row.append(...columns.map(k=>node('td',score[k])));return row;
  }));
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

async function init(){
  const path=location.pathname;
  document.querySelector(`nav a[href="${path}"]`)?.setAttribute('aria-current','page');
  if(path==='/admin'){$('#admin').hidden=false;await admin();return}
  if(path==='/results'){await showResults();return}
  $('#arena').hidden=false;
  const d=await api('/api/status');$('#count').textContent=`${d.models} / 5 models`;
  if(d.models<2){$('#promptForm button[type="submit"]').disabled=true;msg('Waiting for setup: the admin must add at least two models.')}
}
init().catch(e=>msg(e.message));
