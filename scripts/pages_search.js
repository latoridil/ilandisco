'use strict';
const normalize=value=>String(value).replace(/İ/g,'i').replace(/I/g,'ı').toLowerCase().replace(/ı/g,'i').normalize('NFKD').replace(/[\u0300-\u036f]/g,'');
function findResults(index,keyword=''){
  const range={start:index.start,end:index.end};
  const terms=normalize(keyword).match(/[\p{L}\p{N}_]+/gu)||[];
  if(keyword.trim()&&!terms.length)throw Error('Bir keyword yaz.');
  const seen=new Set(),hits=[];
  const documents=[...index.documents].sort((a,b)=>b.date.localeCompare(a.date)||a.title.localeCompare(b.title,'tr')||a.page-b.page);
  for(const doc of documents){
    if(doc.date<range.start||doc.date>range.end||seen.has(doc.url))continue;
    const text=doc.text.replace(/\s+/g,' ').trim(),haystack=normalize(doc.title+' '+text);
    if(!terms.every(term=>haystack.includes(term)))continue;
    const positions=terms.map(t=>normalize(text).indexOf(t)).filter(p=>p>=0);
    const position=positions.length?Math.min(...positions):0;
    const offset=Math.max(0,position-80),excerpt=text.slice(offset,offset+280);
    let source;try{source=new URL(doc.url);}catch{continue;}
    if(source.protocol!=='https:'||source.hostname!=='www.resmigazete.gov.tr')continue;
    source.hash='page='+doc.page;
    hits.push({title:doc.title,date:doc.date,preview:(offset?'…':'')+excerpt+(offset+280<text.length?'…':''),source:source.href});
    seen.add(doc.url);
  }
  let incomplete=0;
  for(let d=new Date(range.start+'T12:00:00Z');d.toISOString().slice(0,10)<=range.end;d.setUTCDate(d.getUTCDate()+1)){
    const day=d.toISOString().slice(0,10);
    if(!index.coverage.some(c=>c.date===day&&c.status==='ok'))incomplete++;
  }
  return {hits,incomplete,range};
}
if(typeof module!=='undefined')module.exports={normalize,findResults};
if(typeof document!=='undefined'){
  const $=id=>document.getElementById(id);
  const escape=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt=d=>d.split('-').reverse().join('.');
  let archive;
  async function load(){
    if(!archive)archive=fetch('index.json',{cache:'no-cache'}).then(r=>{if(!r.ok)throw Error('Arşive şu an ulaşılamıyor.');return r.json();}).catch(e=>{archive=null;throw e;});
    return archive;
  }
  async function run(){
    $('submit').disabled=true;$('status').textContent='Aranıyor…';
    try{
      const index=await load(),result=findResults(index,$('keyword').value.trim());
      $('results').innerHTML=result.hits.map(h=>`<article class="result"><time datetime="${escape(h.date)}">${fmt(h.date)}</time><div><h2>${escape(h.title.replace(/:\s*$/,''))}</h2><p>${escape(h.preview)}</p><a href="${escape(h.source)}" target="_blank" rel="noopener noreferrer">İlana git ↗</a></div></article>`).join('')||'<div class="empty">Mevcut kayıtlarda eşleşme bulunamadı.</div>';
      const updated=index.fetched_at?new Intl.DateTimeFormat('tr-TR',{timeZone:'Europe/Istanbul',day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'}).format(new Date(index.fetched_at)):'henüz veri çekilmedi';
      const partial=result.incomplete?` · ${result.incomplete} günde eksik kayıt var.`:'';
      $('status').textContent=`${fmt(result.range.start)} — ${fmt(result.range.end)} · ${result.hits.length} sonuç · Son veri çekimi: ${updated}${partial}`;
    }catch(e){$('status').textContent=e.message;}finally{$('submit').disabled=false;}
  }
  $('search-form').addEventListener('submit',event=>{event.preventDefault();run();});
  run();
}
