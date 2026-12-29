/* MegaBot · Oficina virtual animada.
 * Los personajes son decorativos. Los reportes muestran estados REALES
 * del backend: sin automatización ficticia de WhatsApp o Facebook.
 */
'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const botProfiles = [
    {id:'publicaciones',room:'01',icon:'📢',name:'Boti Publicaciones',role:'Catálogo y anuncios',
      activityIcon:'📝',short:'Publicaciones'},
    {id:'estadisticas',room:'02',icon:'📊',name:'Métrica',role:'Ventas y resultados',
      activityIcon:'📊',short:'Estadísticas'},
    {id:'entregas',room:'03',icon:'📅',name:'Ruta',role:'Agenda de entregas',
      activityIcon:'📦',short:'Entregas'},
    {id:'importadora',room:'04',icon:'🔔',name:'Radar',role:'Novedades del proveedor',
      activityIcon:'🔎',short:'Importadora'}
  ];
  const localTime = new Intl.DateTimeFormat('es-BO',{
    timeZone:'America/La_Paz',day:'2-digit',month:'2-digit',year:'numeric',
    hour:'2-digit',minute:'2-digit',hour12:false
  });
  let report=null, selected='publicaciones', pending=false, lastLoaded=0, initialized=false;
  const keyFor=action => {
    if(/^(delivery|sale\.delivery)/.test(action))return 'entregas';
    if(/^(supplier|catalog\.supplier)/.test(action))return 'importadora';
    if(/^(sale|payment)/.test(action))return 'estadisticas';
    if(/^(image|images|product|catalog|photo|ads|publication)/.test(action))return 'publicaciones';
    return 'sistema';
  };
  const labelFor=action => {
    const names={
      'delivery.create':'Nueva entrega registrada',
      'delivery.update':'Entrega modificada',
      'delivery.status':'Estado de entrega actualizado',
      'sale.create':'Venta registrada',
      'sale.cancel':'Venta cancelada',
      'sale.payment':'Pago de venta registrado',
      'supplier.watch.snapshot':'Listado del proveedor comparado',
      'supplier.watch.review':'Alerta de proveedor revisada',
      'supplier.alert.review':'Alerta de importadora revisada',
      'product.create':'Nuevo producto registrado',
      'product.update':'Ficha de producto editada',
      'image.approve':'Imagen revisada',
      'images.start':'Preparación de imágenes iniciada',
      'supplier.status':'Disponibilidad de proveedor actualizada'
    };
    return names[action] || 'Actividad del sistema · '+action.replace(/[^a-zA-Z0-9_. -]/g,'').slice(0,40);
  };
  function safeDate(value){
    if(!value)return 'Sin registro';
    try{
      const iso=String(value);
      const normalized = /(?:Z|[+-]\d\d:\d\d)$/i.test(iso)?iso:iso+'Z';
      const dt=new Date(normalized);
      if(Number.isNaN(dt.valueOf()))return iso.replace('T',' ').slice(0,16);
      return localTime.format(dt);
    }catch(_){return String(value)}
  }
  function displayValue(metric){
    if(metric.value===null||metric.value===undefined||metric.value==='')return '—';
    const val=metric.value;
    if(typeof val==='number')return val.toLocaleString('es-BO',{maximumFractionDigits:2});
    if(/^\d{4}-\d{2}-\d{2}T/.test(String(val))){
      if(/próxima entrega/i.test(metric.label)){
        // La agenda original se guarda como hora local de La Paz.
        return String(val).replace('T',' · ').slice(0,18)+' (La Paz)';
      }
      return safeDate(val);
    }
    return String(val);
  }
  function markSyncing(syncing){
    $('virtual-refresh').disabled=syncing;
    $('virtual-refresh').textContent=syncing?'↻ Consultando datos…':'↻ Actualizar informes';
    if(syncing){
      $('virtual-sync-state').textContent='Actualizando registros…';
      $('virtual-connection-light').className='virtual-connection-light';
    }
  }
  function stateFor(info){
    if(!info)return {type:'unavailable',label:'Sin consultar'};
    if(info.has_background_task)return {type:'active',label:'Proceso registrado'};
    if(info.attention>0)return {type:'attention',label:'Requiere atención'};
    return {type:'idle',label:'Sin tareas activas'};
  }
  function botMarkup(p){
    return '<button type="button" class="virtual-room" data-bot="'+p.id+'" data-status="unavailable" aria-label="Consultar informe de '+escapeHTML(p.name)+'">'+
      '<div class="virtual-room-bar"><span class="virtual-room-name">'+escapeHTML(p.icon+' '+p.name)+'</span><span class="virtual-room-number">OFICINA '+p.room+'</span></div>'+
      '<div class="virtual-room-art" aria-hidden="true"><div class="virtual-window"></div>'+
        '<div class="virtual-poster">'+p.activityIcon+'</div><div class="virtual-room-floor"></div>'+
        '<div class="virtual-lamp"></div><div class="virtual-desk"><div class="virtual-monitor"></div></div>'+
        '<div class="virtual-avatar-wrap"><div class="virtual-avatar"><div class="virtual-antenna"></div>'+
          '<div class="virtual-robot-head"><div class="virtual-robot-eyes"></div><div class="virtual-robot-mouth"></div></div>'+
          '<div class="virtual-robot-arm virtual-arm-l"></div><div class="virtual-robot-arm virtual-arm-r"></div>'+
          '<div class="virtual-robot-body"></div><div class="virtual-robot-leg virtual-leg-l"></div><div class="virtual-robot-leg virtual-leg-r"></div>'+
        '</div></div>'+
      '</div><div class="virtual-room-status"><div><strong data-bot-headline="'+p.id+'">Consultando registros…</strong>'+
      '<small data-bot-subtitle="'+p.id+'">'+escapeHTML(p.role)+' · Reporte disponible</small></div><span class="virtual-status-dot"></span></div></button>';
  }
  function renderRooms(){
    for(const p of botProfiles){
      const room=document.querySelector('.virtual-room[data-bot="'+p.id+'"]');
      const data=report?.bots[p.id];
      const state=stateFor(data);
      if(!room)continue;
      room.dataset.status=state.type;
      room.classList.toggle('is-selected',selected===p.id);
      room.setAttribute('aria-pressed',String(selected===p.id));
      room.querySelector('[data-bot-headline]').textContent=data?.headline||'Aún sin informe';
      room.querySelector('[data-bot-subtitle]').textContent=state.label+' · '+p.role;
    }
  }
  function renderSelected(){
    const profile=botProfiles.find(b=>b.id===selected)||botProfiles[0];
    const data=report?.bots[selected];
    $('virtual-report-title').textContent=profile.icon+' '+profile.name;
    $('virtual-report-description').textContent=data?.description||'El informe aparecerá cuando MegaBot termine la consulta.';
    $('virtual-report-status').textContent=stateFor(data).label;
    $('virtual-report-metrics').innerHTML=data?
      data.numbers.map(m=>'<div class="virtual-report-metric"><span>'+escapeHTML(m.label)+'</span>'+
        '<strong>'+escapeHTML(displayValue(m))+'</strong></div>').join(''):
      '<p class="virtual-muted">Aún no hay datos recibidos. Comprueba la conexión.</p>';
    const recent=(report?.audit||[]).filter(a=>keyFor(a.action)===selected).slice(0,3);
    $('virtual-report-actions').innerHTML=recent.length?recent.map(a=>
      '<div class="virtual-report-action-item"><span>✓ '+escapeHTML(labelFor(a.action))+'</span>'+
      '<small>'+escapeHTML(safeDate(a.created_at))+'</small></div>'
    ).join(''):'<p class="virtual-muted">No aparecen acciones recientes de este departamento en los últimos registros consultados.</p>';
    $('virtual-report-time').textContent=report?
      'Informe obtenido el '+safeDate(report.generated_at)+' · Datos de MegaBot, no simulados.':
      'Los reportes se generan al consultar los registros del sistema.';
    for(const id of ['virtual-download','virtual-print','virtual-enter'])$(id).disabled=!data;
    renderRooms();
  }
  function renderFeed(){
    const logs=report?.audit||[];
    $('virtual-activity-feed').innerHTML=logs.length?logs.map(log=>{
      const id=keyFor(log.action);
      const bot=botProfiles.find(p=>p.id===id);
      return '<div class="virtual-activity"><span class="virtual-activity-icon">'+(bot?.icon||'⚙️')+
        '</span><div class="virtual-activity-body"><strong>'+escapeHTML(labelFor(log.action))+'</strong>'+
        '<small>'+escapeHTML(safeDate(log.created_at))+' · '+escapeHTML(bot?.short||'MegaBot')+
        '</small></div></div>';
    }).join(''):'<p class="virtual-muted">Todavía no hay operaciones registradas para mostrar.</p>';
  }
  function choose(id,scroll=true){
    if(!botProfiles.some(p=>p.id===id))return;
    selected=id;renderSelected();
    if(scroll && window.matchMedia('(max-width: 800px)').matches){
      document.querySelector('.virtual-report-panel')?.scrollIntoView({behavior:'smooth',block:'start'});
    }
  }
  async function reload(){
    if(pending)return;
    pending=true;markSyncing(true);
    try{
      const response=await fetch('/api/office/live-report',{
        credentials:'same-origin',cache:'no-store'
      });
      if(response.status===401){location.href='/';return}
      if(!response.ok)throw Error('El servidor respondió HTTP '+response.status);
      const data=await response.json();
      if(!data.bots || !data.generated_at)throw Error('Respuesta de informe incompleta');
      report=data;lastLoaded=Date.now();
      $('virtual-connection-light').className='virtual-connection-light online';
      $('virtual-sync-state').textContent='Conectado · Registro consultado';
      $('virtual-last-checked').textContent='Consulta: '+safeDate(data.generated_at);
      renderSelected();renderFeed();
    }catch(error){
      $('virtual-connection-light').className='virtual-connection-light error';
      $('virtual-sync-state').textContent='No se pudo consultar el servidor';
      $('virtual-last-checked').textContent='Última actualización no disponible';
      if(!report)$('virtual-report-description').textContent=error.message;
    }finally{pending=false;markSyncing(false)}
  }
  function csvEscape(value){
    let s=String(value==null?'':value);
    // Proteger archivos CSV abiertos en Excel de fórmulas provenientes de nombres.
    if(/^[\s]*[=+\-@\t\r]/.test(s))s="'"+s;
    return '"'+s.replace(/"/g,'""')+'"';
  }
  function downloadReport(){
    if(!report)return;
    const profile=botProfiles.find(b=>b.id===selected);
    const data=report.bots[selected];
    const lines=[
      ['MEGABOT AI OFFICE · INFORME DEL DEPARTAMENTO',''],
      ['Bot',profile.name],
      ['Estado',stateFor(data).label],
      ['Generado UTC',report.generated_at],
      ['Descripción',data.description],
      ...data.numbers.map(m=>[m.label,displayValue(m)]),
      ...report.audit.filter(a=>keyFor(a.action)===selected).map(a=>['Acción registrada: '+labelFor(a.action),safeDate(a.created_at)]),
      ['Nota','Las animaciones son decorativas. Fuente: registros de MegaBot.']
    ];
    const csv='\uFEFF'+lines.map(line=>line.map(csvEscape).join(';')).join('\r\n');
    const blob=new Blob([csv],{type:'text/csv;charset=utf-8'});
    const url=URL.createObjectURL(blob);
    const link=document.createElement('a');link.href=url;
    link.download='MegaBot_Reporte_'+selected+'_'+new Date().toISOString().slice(0,10)+'.csv';
    document.body.appendChild(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  }
  function enterOffice(){
    const tab=document.querySelector('[data-office-view="'+selected+'"]');
    if(tab)tab.click();
  }
  function init(){
    if(initialized)return;initialized=true;
    $('virtual-rooms').innerHTML=botProfiles.map(botMarkup).join('');
    $('virtual-rooms').addEventListener('click',event=>{
      const bot=event.target.closest('[data-bot]');if(bot)choose(bot.dataset.bot);
    });
    $('virtual-refresh').addEventListener('click',reload);
    $('virtual-download').addEventListener('click',downloadReport);
    $('virtual-print').addEventListener('click',()=>{if(report)window.print()});
    $('virtual-enter').addEventListener('click',enterOffice);
    window.addEventListener('office:view',event=>{
      if(event.detail==='central'&&Date.now()-lastLoaded>60000)reload();
    });
    // Solo se consulta mientras la oficina virtual esté a la vista.
    setInterval(()=>{
      if(location.hash==='#central'&&!document.hidden&&Date.now()-lastLoaded>=90000)reload();
    },30000);
    if(!location.hash||location.hash==='#central')reload();
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);
  else init();
})();
