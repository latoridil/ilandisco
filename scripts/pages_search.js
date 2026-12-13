'use strict';
const normalize = value => String(value).replace(/İ/g,'i').replace(/I/g,'ı').toLowerCase().replace(/ı/g,'i').normalize('NFKD').replace(/[\u0300-\u036f]/g,'');
function dateRange(days, instant=new Date()) {
  if (![1,3,7,15].includes(days)) throw Error('Geçersiz tarih aralığı.');
  const parts = new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Istanbul',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(instant);
  const part = type => parts.find(p=>p.type===type).value;
  const end = `${part('year')}-${part('month')}-${part('day')}`;
  const start = new Date(end+'T12:00:00Z');start.setUTCDate(start.getUTCDate()-days+1);
  return {start:start.toISOString().slice(0,10),end};
}
function findResults(index, keyword, days, instant=new Date()) {
  const range=dateRange(days,instant), terms=normalize(keyword).match(/[\p{L}\p{N}_]+/gu)||[];
  if (!terms.length) throw Error('Bir keyword yaz.');
  const seen=new Set(),hits=[];
  for (const doc of index.documents) {
    if (doc.date<range.start||doc.date>range.end||seen.has(doc.url)) continue;
    const text=doc.text.replace(/\s+/g,' ').trim(),haystack=normalize(doc.title+' '+text);
    if (!terms.every(term=>haystack.includes(term))) continue;
    const positions=terms.map(t=>normalize(text).indexOf(t)).filter(p=>p>=0);
    const position=positions.length?Math.min(...positions):0;
    const offset=Math.max(0,position-80),excerpt=text.slice(offset,offset+280);
    let source;
    try{source=new URL(doc.url);}catch{continue;}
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
if (typeof module!=='undefined')module.exports={normalize,dateRange,findResults};
if (typeof document!=='undefined') {
  const $=id=>document.getElementById(id);
  const escape=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt=d=>d.split('-').reverse().join('.');
  let archive;
  async function load(){
    if(!archive)archive=fetch('index.json',{cache:'no-cache'}).then(r=>{if(!r.ok)throw Error('Arşive şu an ulaşılamıyor.');return r.json();}).catch(e=>{archive=null;throw e;});
    return archive;
  }
  $('search-form').addEventListener('submit',async event=>{
    event.preventDefault();const keyword=$('keyword').value.trim();if(!keyword)return;
    $('submit').disabled=true;$('status').textContent='Aranıyor…';
    try{
      const index=await load(),result=findResults(index,keyword,Number($('days').value));
      $('results').innerHTML=result.hits.map(h=>`<article class="result"><time datetime="${escape(h.date)}">${fmt(h.date)}</time><div><h2>${escape(h.title.replace(/:\s*$/,''))}</h2><p>${escape(h.preview)}</p><a href="${escape(h.source)}" target="_blank" rel="noopener noreferrer">İlana git ↗</a></div></article>`).join('')||`<div class="empty">${result.incomplete?'Mevcut kayıtlarda eşleşme bulunamadı.':'Eşleşme bulunamadı.'}</div>`;
      const partial=result.incomplete?` · ${result.incomplete} günün taraması eksik.`:'';
      $('status').textContent=`${result.hits.length} sonuç · ${fmt(result.range.start)} — ${fmt(result.range.end)}${partial}`;
      const updated=new Intl.DateTimeFormat('tr-TR',{timeZone:'Europe/Istanbul',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}).format(new Date(index.generated_at));
      document.querySelector('.scope').textContent=`Çeşitli ilanlar · Son güncelleme ${updated}`;
    }catch(e){$('status').textContent=e.message;}finally{$('submit').disabled=false;}
  });
}
