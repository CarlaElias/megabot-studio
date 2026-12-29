/* MegaBot: monitoreo gratuito por comparación de capturas verificadas.
   No scrapea WhatsApp ni anuncia vigilancia automática sin conexión aprobada. */
'use strict';
(() => {
  const el=id=>document.getElementById(id);
  const esc=v=>String(v??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;','\'':'&#39;'}[ch]));
  const bs=v=>v==null?'Sin precio':'Bs '+Number(v).toFixed(2);
  const date=v=>{
    if(!v)return 'Sin importación';
    const d=new Date(v);
    return Number.isNaN(d.valueOf())?'Fecha no disponible':d.toLocaleString('es-BO',{timeZone:'America/La_Paz',dateStyle:'short',timeStyle:'short'});
  };
  const sourceDefault='https://wa.me/c/59163247283';
  const kindLabels={nuevo:'✨ Producto nuevo',repuesto:'🔄 Reapareció',retirado:'⛔ Retirado',precio:'💰 Cambio de precio',cantidad:'📦 Cambio de cantidad',titulo:'✏️ Nombre cambiado',agotado:'⛔ Agotado',precio_bajo:'💸 Bajó de precio',precio_subio:'📈 Subió de precio'};
  let snapshot=null,ownAlerts=null,loaded=false,loading=false,initialized=false,lastWatchAlert=0,lastOwnAlert=0;
  const csrf=()=>decodeURIComponent((document.cookie.match(/(?:^|; )megabot_csrf=([^;]+)/)||[])[1]||'');
  async function request(path,options={}){
    const headers={...(options.headers||{})};
    if(options.method && !['GET','HEAD'].includes(options.method)){
      headers['X-CSRF-Token']=csrf();
      headers['Content-Type']='application/json';
    }
    const response=await fetch('/api'+path,{credentials:'same-origin',cache:'no-store',...options,headers});
    if(response.status===401){location.assign('/');throw Error('Debes iniciar sesión en MegaBot')}
    const result=await response.json().catch(()=>({detail:'Respuesta no válida'}));
    if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:JSON.stringify(result.detail??'No se pudo completar'));
    return result;
  }
  function message(m){el('watch-status').textContent=m}
  function announce(text){
    const toast=el('toast');
    if(toast){toast.textContent=text;toast.classList.remove('hidden');clearTimeout(window.watchToastTimer);window.watchToastTimer=setTimeout(()=>toast.classList.add('hidden'),4500)}
    if('Notification' in window&&Notification.permission==='granted'&&document.hidden){
      try{new Notification('MegaBot · Novedades de importadora',{body:text})}catch(_){}
    }
  }
  async function load(){
    if(loading)return;
    loading=true;message('Actualizando alertas guardadas en MegaBot…');
    try{
      const [data,own]=await Promise.all([request('/supplier/watch'),request('/supplier/alerts')]);
      const maxWatch=Math.max(0,...data.alerts.map(a=>a.id));
      const maxOwn=Math.max(0,...own.items.map(a=>a.id));
      if(initialized){
        const freshWatch=data.alerts.filter(a=>a.id>lastWatchAlert).length;
        const freshOwn=own.items.filter(a=>a.id>lastOwnAlert).length;
        if(freshWatch+freshOwn)announce('Hay '+(freshWatch+freshOwn)+' novedades de proveedor registradas en MegaBot.');
      }
      lastWatchAlert=Math.max(lastWatchAlert,maxWatch);
      lastOwnAlert=Math.max(lastOwnAlert,maxOwn);
      initialized=true;snapshot=data;ownAlerts=own;loaded=true;
      render();
      message('Último listado recibido: '+date(data.last_imported_at)+'. Revisión local: '+date(new Date().toISOString())+'.');
    }catch(err){message('Error al consultar novedades: '+err.message)}
    finally{loading=false}
  }
  function render(){
    if(!snapshot||!ownAlerts)return;
    el('watch-open-source').href=snapshot.source_url===sourceDefault?snapshot.source_url:sourceDefault;
    el('watch-connection').textContent=snapshot.automatic_connection?'Conectado':'Pendiente: catálogo externo no conectado automáticamente';
    const countUnreviewed=snapshot.alerts.filter(a=>!a.reviewed_at).length;
    const countNew=snapshot.alerts.filter(a=>a.kind==='nuevo'&&!a.reviewed_at).length;
    el('watch-counters').innerHTML=[
      ['Productos observados',snapshot.items.filter(i=>i.listed).length],
      ['Nuevos por revisar',countNew],
      ['Cambios por revisar',snapshot.pending_count],
      ['Alertas de mis productos',ownAlerts.pending_count]
    ].map(([label,value])=>'<div class="bot-kpi"><span>'+esc(label)+'</span><strong>'+value+'</strong></div>').join('');
    renderWatchAlerts();
    renderProducts();
    renderOwnAlerts();
  }
  function renderWatchAlerts(){
    if(!snapshot)return;
    const filter=el('watch-filter').value;
    const list=snapshot.alerts.filter(a=>filter==='all'||(filter==='pending'?!a.reviewed_at:a.kind===filter)).slice(0,60);
    el('watch-alert-list').innerHTML=list.length?list.map(a=>{
      const price=a.old_base_price!==null||a.new_base_price!==null?'Precio: '+bs(a.old_base_price)+' → '+bs(a.new_base_price):'';
      const qty=a.old_available_units!==null||a.new_available_units!==null?'Unidades: '+(a.old_available_units??'—')+' → '+(a.new_available_units??'—'):'';
      return '<article class="watch-alert'+(a.reviewed_at?' watch-reviewed':'')+'"><div class="watch-alert-head"><strong>'+esc(a.title)+'</strong><span>'+esc(kindLabels[a.kind]||a.kind)+'</span></div>'+
        '<div class="bot-note">'+esc([price,qty].filter(Boolean).join(' · '))+'</div>'+
        '<div class="watch-alert-footer"><small>'+esc(date(a.created_at))+'</small>'+
        '<button type="button" data-watch-review="'+a.id+'" data-review-to="'+(a.reviewed_at?'false':'true')+'">'+(a.reviewed_at?'Volver a pendiente':'✓ Marcar revisada')+'</button></div></article>';
    }).join(''):'<p class="bot-empty">'+(snapshot.items.length?'No hay alertas de este tipo.':'Primero importa una lista verificada del proveedor. La primera lista será la base de comparación.')+'</p>';
  }
  function renderProducts(){
    if(!snapshot)return;
    const term=el('watch-search').value.toLocaleLowerCase('es').trim();
    const found=snapshot.items.filter(p=>(p.title+' '+p.external_id).toLocaleLowerCase('es').includes(term));
    el('watch-product-list').innerHTML=found.length?found.slice(0,80).map(p=>
      '<article class="watch-product"><span class="watch-product-icon">📦</span><div><strong>'+esc(p.title)+'</strong><small>'+esc(p.external_id)+(p.listed?' · En último listado':' · Retirado del último listado')+'</small></div><span>'+esc(bs(p.base_price))+'</span></article>'
    ).join('')+(found.length>80?'<p class="bot-note">Mostrando 80 de '+found.length+' resultados. Usa el buscador.</p>':''):
      '<p class="bot-empty">'+(snapshot.items.length?'Sin coincidencias.':'Aún no hay productos importados del catálogo externo.')+'</p>';
  }
  function renderOwnAlerts(){
    const pending=ownAlerts.items.filter(a=>!a.reviewed_at);
    el('watch-internal-alerts').innerHTML=pending.length?pending.slice(0,15).map(a=>{
      const price=a.old_supplier_unit_price!=null||a.new_supplier_unit_price!=null?'Precio proveedor: '+bs(a.old_supplier_unit_price)+' → '+bs(a.new_supplier_unit_price):'';
      const stock=a.old_supplier_stock!=null||a.new_supplier_stock!=null?'Unidades proveedor: '+(a.old_supplier_stock??'—')+' → '+(a.new_supplier_stock??'—'):'';
      return '<article class="watch-alert"><div class="watch-alert-head"><strong>'+esc(a.product_name)+'</strong><span>'+esc(kindLabels[a.kind]||a.kind)+'</span></div>'+
        '<div class="bot-note">'+esc(a.sku)+' · '+esc([price,stock].filter(Boolean).join(' · '))+'</div>'+
        '<div class="watch-alert-footer"><small>'+esc(date(a.created_at))+'</small><button data-own-review="'+a.id+'">✓ Revisada</button></div></article>';
    }).join('')+'<p class="bot-note">Mostrando hasta 15 de '+pending.length+' alertas. Para verlas todas, entra a «Alertas importadora» en el menú principal.</p>':
      '<p class="bot-empty">Sin alertas pendientes de productos de tu inventario.</p>';
  }
  function detectDelimiter(line){
    if(line.includes(';'))return ';';
    if(line.includes('\t'))return '\t';
    return ',';
  }
  function parseLine(line,sep){
    const result=[];let cell='',quote=false;
    for(let i=0;i<line.length;i++){
      const c=line[i];
      if(c==='"'){if(quote&&line[i+1]==='"'){cell+='"';i++}else quote=!quote}
      else if(c===sep&&!quote){result.push(cell.trim());cell=''}
      else cell+=c;
    }
    if(quote)throw Error('Hay comillas sin cerrar en una fila del listado');
    result.push(cell.trim());
    return result;
  }
  function cleanNumber(raw,label,lineIndex,integer){
    const x=String(raw||'').trim();
    if(!x)return null;
    const normalized=x.replace(/^Bs\.?\s*/i,'').replace(/\s/g,'').replace(',', '.');
    const rx=integer?/^\d+$/:/^\d+(\.\d{1,2})?$/;
    if(!rx.test(normalized))throw Error('Fila '+lineIndex+': '+label+' inválido ('+x+').');
    const n=Number(normalized);
    if(!Number.isFinite(n)||n<0||(integer?n>1000000:n>9999999999.99))throw Error('Fila '+lineIndex+': '+label+' fuera de rango.');
    return integer?n:normalized;
  }
  function parseRows(raw){
    const lines=raw.replace(/^\uFEFF/,'').split(/\r?\n/).filter(l=>l.trim()&&!l.trim().startsWith('#'));
    if(!lines.length)throw Error('Pega una lista de productos o selecciona un archivo CSV.');
    const sep=detectDelimiter(lines[0]);const items=[],keys=new Set();
    for(let i=0;i<lines.length;i++){
      const fields=parseLine(lines[i],sep);
      if(i===0&&/^(?:c[oó]digo|sku|id|external_id)\s*$/i.test(fields[0]))continue;
      if(fields.length<2||fields.length>4)throw Error('Fila '+(i+1)+': usa código;nombre;precio;cantidad.');
      const [external_id,title,price='',quantity='']=fields.map(x=>x.trim());
      if(!external_id||!title||external_id.length>180||title.length>240)throw Error('Fila '+(i+1)+': falta código o nombre válido.');
      if(keys.has(external_id))throw Error('Código repetido '+external_id+' en la fila '+(i+1)+'.');
      keys.add(external_id);
      items.push({external_id,title,base_price:cleanNumber(price,'precio',i+1,false),available_units:cleanNumber(quantity,'cantidad',i+1,true)});
      if(items.length>1500)throw Error('Máximo 1500 productos por comparación.');
    }
    if(!items.length)throw Error('No se encontraron filas válidas.');
    return items;
  }
  async function doImport(){
    const btn=el('watch-import');if(btn.disabled)return;
    let rows;try{rows=parseRows(el('watch-import-text').value)}catch(e){el('watch-import-result').textContent=e.message;return}
    const complete=el('watch-complete').checked;
    if(complete&&!confirm('Marcaste que revisaste TODO el catálogo. Los productos ausentes se considerarán retirados. ¿Continuar?'))return;
    btn.disabled=true;el('watch-import-result').textContent='Comparando '+rows.length+' productos con la lista anterior…';
    try{
      const data=await request('/supplier/watch/snapshot',{method:'POST',body:JSON.stringify({items:rows,complete})});
      const total=Object.values(data.changes).reduce((s,n)=>s+Number(n),0);
      const state=data.baseline?'Se guardó el primer listado como punto de partida.':('Comparación completada: '+total+' cambios detectados.');
      el('watch-import-result').textContent=state+' '+rows.length+' productos revisados.';
      el('watch-complete').checked=false;
      await load();
      if(total)el('watch-import-result').textContent += ' Revisa las alertas creadas arriba.';
    }catch(e){el('watch-import-result').textContent='No se guardó el listado: '+e.message}
    finally{btn.disabled=false}
  }
  async function reviewAlert(id,reviewed,isOwn){
    const path=isOwn?'/supplier/alerts/'+id+'/review':'/supplier/watch/alerts/'+id+'/review';
    try{
      await request(path,{method:'POST',body:JSON.stringify({reviewed})});
      await load();
    }catch(e){announce('No se actualizó la alerta: '+e.message)}
  }
  async function enableNotifications(){
    if(!('Notification' in window)){announce('El navegador no admite notificaciones locales.');return}
    if(Notification.permission==='denied'){announce('Permite las notificaciones de MegaBot desde los ajustes del navegador.');return}
    const granted=Notification.permission==='granted'?'granted':await Notification.requestPermission();
    el('watch-notifications').textContent=granted==='granted'?'🔔 Avisos activados':'🔕 Sin permiso de notificaciones';
    announce(granted==='granted'?'Avisos activados mientras MegaBot esté abierto.':'El permiso de notificaciones no fue concedido.');
  }
  function init(){
    el('watch-refresh').addEventListener('click',load);
    el('watch-filter').addEventListener('change',renderWatchAlerts);
    el('watch-search').addEventListener('input',renderProducts);
    el('watch-import').addEventListener('click',doImport);
    el('watch-notifications').addEventListener('click',enableNotifications);
    el('watch-import-file').addEventListener('change',async ev=>{
      const f=ev.target.files?.[0];if(!f)return;
      if(f.size>1500000){el('watch-import-result').textContent='Archivo demasiado grande (máximo 1,5 MB).';return}
      el('watch-import-text').value=await f.text();
      el('watch-import-result').textContent='Archivo cargado. Revisa la lista y presiona «Comparar y guardar listado».';
    });
    el('watch-alert-list').addEventListener('click',e=>{
      const b=e.target.closest('[data-watch-review]');if(b)reviewAlert(Number(b.dataset.watchReview),b.dataset.reviewTo==='true',false);
    });
    el('watch-internal-alerts').addEventListener('click',e=>{
      const b=e.target.closest('[data-own-review]');if(b)reviewAlert(Number(b.dataset.ownReview),true,true);
    });
    window.addEventListener('office:view',e=>{if(e.detail==='importadora'&&!loaded)load()});
    if(location.hash==='#importadora')load();
    // Consulta mientras el bot permanezca abierto, incluso si el usuario cambia de pestaña.
    // El navegador puede limitar la frecuencia si la pestaña está en segundo plano.
    setInterval(()=>{if(location.hash==='#importadora'&&loaded)load()},120000);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);else init();
})();
