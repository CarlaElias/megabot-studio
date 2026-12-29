'use strict';
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let items = [];
let selectedId = null;
let selectedAd = null;
const currency = n => 'Bs ' + Number(n || 0).toFixed(2);
function csrf(){return decodeURIComponent((document.cookie.match(/(?:^|; )megabot_csrf=([^;]+)/)||[])[1]||'')}
async function getJson(path, options = {}){
  const headers = options.headers || {};
  if(options.method === 'POST'){
    headers['X-CSRF-Token'] = csrf();
    headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch('/api/office' + path, {...options, headers, credentials:'same-origin'});
  if(resp.status === 401){location.assign('/');throw Error('Inicia sesión en MegaBot primero')}
  const data = await resp.json().catch(()=>({detail:'No se pudo contactar con MegaBot'}));
  if(!resp.ok){let d=data.detail;throw Error(typeof d === 'object'?(d.message || JSON.stringify(d)):d || 'Error de MegaBot')}
  return data;
}
function notice(message){
  const n=$('#toast');
  n.textContent=message;n.classList.remove('hidden');
  clearTimeout(window.officeNotice);window.officeNotice=setTimeout(()=>n.classList.add('hidden'),3500);
}
async function copyText(value){
  if(!value.trim())return notice('No hay contenido para copiar');
  try{
    await navigator.clipboard.writeText(value);
    notice('Texto copiado. Listo para revisar y pegar.');
  }catch{
    notice('No se pudo copiar automáticamente. Selecciona el texto.');
  }
}
function render(){
  const word=$('#search').value.trim().toLocaleLowerCase('es');
  const filter=$('#filter').value;
  const matches=items.filter(p=>{
    if(filter==='ready'&&!p.ready)return false;
    if(filter==='draftable'&&!p.draftable)return false;
    if(filter==='pending'&&p.ready)return false;
    if(filter==='unpublished'&&p.published)return false;
    if(filter==='published'&&!p.published)return false;
    return !word||(p.name+' '+p.sku+' '+p.category).toLocaleLowerCase('es').includes(word);
  });
  $('#list-status').textContent=matches.length+' productos encontrados. Solo la preparación de borradores está habilitada.';
  $('#product-list').innerHTML=matches.length?matches.map(p=>{
    const name=esc(p.name),sku=esc(p.sku);
    return '<button type="button" class="item '+(selectedId===p.id?'selected':'')+'" data-id="'+p.id+'">'+
      (p.photo_url?'<img loading="lazy" src="'+esc(p.photo_url)+'" alt="'+name+'">':'<span class="no-photo">Sin foto</span>')+
      '<span class="item-body"><span class="item-name">'+name+'</span>'+
      '<span class="item-meta">'+sku+' · '+(p.published?'Publicado en catálogo web':'Sin publicar en catálogo web')+'</span>'+
      '<span class="item-price">'+currency(p.price)+'</span></span>'+
      '<span class="indicator '+(p.draftable?'':'bad')+'">'+(p.ready?'Con foto':p.draftable?'Texto posible':'Revisar')+'</span></button>';
  }).join(''):'<p class="muted">No hay productos con este filtro.</p>';
}
function selectItem(id){
  const item=items.find(p=>p.id===id);if(!item)return;
  selectedId=id;selectedAd=null;render();
  $('#selected').classList.add('hidden');$('#editor').classList.remove('hidden');
  $('#ad-title').value='';$('#ad-text').value='';
  $('#copy-ad').disabled=true;
  $('#question').value='Hola, ¿sigue disponible? ¿Cuánto cuesta y dónde entregan?';
  $('#reply-text').value='';$('#copy-reply').disabled=true;
  $('#selected-alert').classList.toggle('warning',!item.ready);
  $('#selected-alert').textContent=item.name+' · '+item.sku+'\n'+
    (item.ready?'Ficha con foto y precio. Revisa el borrador antes de usarlo.':item.draftable?'Puedes preparar el texto, pero primero sube la fotografía para publicar.':'Por revisar: '+item.blockers.join('; ')+'.')+
    (item.published?'\nIMPORTANTE: conservar el precio previamente publicado. No publicar otra copia sin verificar.':'');
  document.querySelector('.editor-panel').scrollIntoView({block:'start',behavior:'smooth'});
  if(!item.draftable)return;
  getJson('/ad/'+id).then(ad=>{
    if(selectedId!==id)return;
    selectedAd=ad;
    $('#ad-title').value=ad.title;
    $('#ad-text').value=ad.description;
    $('#copy-ad').disabled=false;
  }).catch(e=>notice(e.message));
}
$('#product-list').addEventListener('click',ev=>{
  const button=ev.target.closest('[data-id]');
  if(button)selectItem(Number(button.dataset.id));
});
$('#search').addEventListener('input',render);
$('#filter').addEventListener('change',render);
$$('[data-tab]').forEach(button=>button.addEventListener('click',()=>{
  const tab=button.dataset.tab;
  $$('[data-tab]').forEach(t=>{t.classList.toggle('active',t===button);t.setAttribute('aria-selected',t===button?'true':'false')});
  $('#tab-ad').classList.toggle('hidden',tab!=='ad');
  $('#tab-reply').classList.toggle('hidden',tab!=='reply');
}));
$('#copy-ad').addEventListener('click',()=>copyText($('#ad-title').value+'\n\n'+$('#ad-text').value));
$('#copy-reply').addEventListener('click',()=>copyText($('#reply-text').value));
$('#preview-reply').addEventListener('click',async()=>{
  if(!selectedId)return notice('Selecciona un producto');
  const question=$('#question').value.trim();
  if(!question)return notice('Escribe una pregunta');
  const btn=$('#preview-reply');btn.disabled=true;btn.textContent='Preparando…';
  try{
    const data=await getJson('/reply-preview',{method:'POST',body:JSON.stringify({product_id:selectedId,question})});
    $('#reply-text').value=data.response;
    $('#copy-reply').disabled=false;
    notice('Respuesta de prueba lista. No se envió nada.');
  }catch(err){notice(err.message)}
  finally{btn.disabled=false;btn.textContent='Preparar respuesta'}
});
let loadingItems=false;
async function start(){
  if(loadingItems)return;
  loadingItems=true;
  try{
    const data=await getJson('/items');
    items=data.items;
    for(const [name,key] of [['total','total'],['ready','draftable'],['review','needs_review'],['published','published']]){
      $('#count-'+name).textContent=data.summary[key];
    }
    render();
    if(data.summary.draftable===0){
      $('#list-status').textContent='Todavía no hay fichas listas para anunciar. Completa fotografías y disponibilidad.';
    }
  }catch(e){
    $('#list-status').textContent='Error cargando el catálogo: '+e.message;
  }finally{loadingItems=false}
}
// Evita descargar todo el inventario cuando solo se consulta estadísticas o entregas.
if(!location.hash || location.hash==='#publicaciones')start();
window.addEventListener('office:view',event=>{
  if(event.detail==='publicaciones' && !items.length)start();
});
