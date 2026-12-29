/* Dos bots locales: estadísticas y agenda. Sin API de IA, publicidad ni tareas pagadas. */
'use strict';
(function(){
  const root = document;
  const $x = id => root.getElementById(id);
  const safe = value => String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const money = value => 'Bs ' + Number(value || 0).toLocaleString('es-BO',{minimumFractionDigits:2,maximumFractionDigits:2});
  const num = value => Number(value || 0).toLocaleString('es-BO');
  const pad = n => String(n).padStart(2,'0');
  const dateKey = d => d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());
  const dateUTCKey = d => d.getUTCFullYear()+'-'+pad(d.getUTCMonth()+1)+'-'+pad(d.getUTCDate());
  const fmtLaPaz = new Intl.DateTimeFormat('en-US',{timeZone:'America/La_Paz',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  function boliviaNow(){
    const parts={};for(const part of fmtLaPaz.formatToParts(new Date()))parts[part.type]=part.value;
    const day=parts.year+'-'+parts.month+'-'+parts.day;
    return {day:day,minute:day+'T'+parts.hour+':'+parts.minute,year:Number(parts.year),month:Number(parts.month)-1};
  }
  const shiftDay = (key,n) => dateUTCKey(new Date(Date.parse(key+'T12:00:00Z')+n*86400000));
  const displayDate = key => {
    const [y,m,d]=key.split('-').map(Number);
    return new Date(y,m-1,d).toLocaleDateString('es-BO',{day:'numeric',month:'long',year:'numeric'});
  };
  const timeOf = value => String(value||'').slice(11,16);
  function flash(message){
    const el=$x('toast');
    if(!el){return}
    el.textContent=message;el.classList.remove('hidden');
    clearTimeout(window.officeBotToast);
    window.officeBotToast=setTimeout(()=>el.classList.add('hidden'),4200);
  }
  function getCsrf(){
    return decodeURIComponent((document.cookie.match(/(?:^|; )megabot_csrf=([^;]+)/)||[])[1]||'');
  }
  async function api(path,options={}){
    const headers={...(options.headers||{})};
    if(options.method && options.method!=='GET'){
      headers['X-CSRF-Token']=getCsrf();
      headers['Content-Type']='application/json';
    }
    const res=await fetch('/api'+path,{...options,headers:headers,credentials:'same-origin',cache:'no-store'});
    if(res.status===401){location.href='/';throw Error('Inicia sesión para usar MegaBot')}
    const data=await res.json().catch(()=>({detail:'Error consultando el sistema'}));
    if(!res.ok)throw Error(typeof data.detail==='string'?data.detail:'No se pudo completar la operación');
    return data;
  }
  function downloadCSV(name,rows){
    const escaped=rows.map(row=>row.map(v=>'"'+String(v==null?'':v).replace(/"/g,'""')+'"').join(';')).join('\r\n');
    const blob=new Blob(['\uFEFF',escaped],{type:'text/csv;charset=utf-8'});
    const url=URL.createObjectURL(blob);
    const a=document.createElement('a');a.href=url;a.download=name;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  }
  let activeView='publicaciones';
  let metrics=null, sales=[],statsLoaded=false;
  let deliveries=[],deliveryLoaded=false,selectedDate='',calYear=0,calMonth=0;
  const statuses=['Pendiente','Confirmado','En camino','Entregado','Cancelado'];
  function showView(name){
    if(!['central','publicaciones','estadisticas','entregas','importadora'].includes(name))name='central';
    activeView=name;
    for(const view of ['central','publicaciones','estadisticas','entregas','importadora']){
      $x('office-view-'+view).classList.toggle('hidden',view!==name);
    }
    document.querySelectorAll('[data-office-view]').forEach(button=>{
      const selected=button.dataset.officeView===name;
      button.classList.toggle('active',selected);
      button.setAttribute('aria-selected',String(selected));
    });
    if(location.hash!=='#'+name)history.replaceState(null,'','#'+name);
    if(name==='estadisticas' && !statsLoaded)loadStats();
    if(name==='entregas' && !deliveryLoaded)loadDeliveries();
    window.dispatchEvent(new CustomEvent('office:view',{detail:name}));
  }
  async function loadStats(){
    const status=$x('stats-bot-message');
    status.textContent='Cargando resumen ligero y fotografías…';
    try{
      metrics=await api('/office/metrics');
      statsLoaded=true;
      renderStats();
      status.textContent='Datos reales de MegaBot. Un solo resumen compacto, sin consultas innecesarias al inventario.';
    }catch(error){status.textContent='No se pudieron cargar las estadísticas: '+error.message;flash(error.message)}
  }
  function saleLPDay(sale){
    const raw=String(sale.created_at||'');
    const date=new Date(raw+(raw.endsWith('Z')||/[+-]\d\d:\d\d$/.test(raw)?'':'Z'));
    if(Number.isNaN(date.valueOf()))return '';
    const parts={};for(const item of fmtLaPaz.formatToParts(date))parts[item.type]=item.value;
    return parts.year+'-'+parts.month+'-'+parts.day;
  }
  function confirmed(){return sales.filter(s=>s.status==='Confirmada')}
  function periodSales(){
    const days=$x('stats-period').value;
    const today=boliviaNow().day;
    const since=days==='all'?'':shiftDay(today,1-Number(days));
    return confirmed().filter(s=>!since||(saleLPDay(s)>=since&&saleLPDay(s)<=today));
  }
  function sum(rows,key){return rows.reduce((acc,row)=>acc+Number(row[key]||0),0)}
  function renderStats(){
    if(!metrics)return;
    const days=$x('stats-period').value;
    const summary=metrics.periods[days];
    const stats={
      count:summary.sales_count,
      total:summary.sales_total,
      profit:summary.profit_total,
      balance:summary.pending_balance
    };
    const title=days==='all'?'Histórico completo':days==='1'?'Hoy':days==='7'?'Últimos 7 días':'Últimos 30 días';
    $x('stats-bot-cards').innerHTML=[
      ['Ventas registradas',money(stats.total),'No equivale a dinero cobrado'],
      ['Ganancia estimada',money(stats.profit),'Ventas menos costos y gastos registrados'],
      ['Pedidos vendidos',num(stats.count),'Ventas confirmadas'],
      ['Saldos por cobrar',money(stats.balance),'Ventas aún no pagadas por completo']
    ].map(x=>'<article class="bot-kpi"><span>'+safe(x[0])+'</span><strong>'+safe(x[1])+'</strong><small>'+safe(x[2])+'</small></article>').join('');
    $x('stats-bot-heading').textContent='Resumen · '+title;
    const data=metrics.daily||[];
    const largest=Math.max(...data.map(x=>x.total),1);
    $x('stats-bot-chart').innerHTML=data.map(row=>{
      const v=Math.max(3,Math.round(row.total/largest*100));
      return '<div class="bot-bar-cell" title="'+safe(displayDate(row.date)+': '+money(row.total))+'">'+
       '<span class="bot-bar-value">'+(row.total?money(row.total):'—')+'</span>'+
       '<div class="bot-bar-track"><span style="height:'+v+'%"></span></div>'+
       '<small>'+safe(row.date.slice(8))+'/'+safe(row.date.slice(5,7))+'</small></div>';
    }).join('');
    const best=summary.top_products||[];
    $x('stats-bot-top').innerHTML=best.length?best.map((p,i)=>'<li class="bot-top-product">'+
      '<span class="bot-photo-frame"><span class="bot-photo-fallback">📦</span>'+(p.photo_url?'<img class="bot-product-photo" loading="lazy" decoding="async" src="'+safe(p.photo_url)+'" alt="'+safe(p.name)+'">':'')+'</span>'+
      '<span class="bot-product-label">'+safe((i+1)+'. '+p.name)+'</span><strong>'+num(p.units)+' uds.</strong></li>').join(''):
      '<li class="bot-empty">Sin productos vendidos en este período.</li>';
    const gallery=metrics.gallery||[];
    $x('stats-bot-gallery').innerHTML=gallery.map(p=>
       '<div class="bot-gallery-item"><span class="bot-photo-frame"><span class="bot-photo-fallback">📦</span>'+
       '<img class="bot-product-photo" loading="lazy" decoding="async" src="'+safe(p.photo_url)+'" alt="'+safe(p.name)+'"></span>'+
       '<small title="'+safe(p.name)+'">'+safe(p.name)+'</small></div>'
    ).join('');
    $x('stats-bot-gallery-empty').textContent=gallery.length?
      'Estas fotografías proceden de los productos que ya tienes registrados.':
      'Todavía no hay fotografías de productos publicables para mostrar.';
    let advice='';
    if(!stats.count)advice='Todavía no se registraron ventas para este período. Cuando registres una venta, aparecerá en este panel.';
    else if(stats.profit<0)advice='Atención: la ganancia estimada es negativa. Revisa costos de venta, transporte y otros gastos registrados.';
    else if(stats.balance>0)advice='Hay '+money(stats.balance)+' pendiente de cobro. Revisa las ventas con saldo y coordina los abonos.';
    else advice='Las ventas de este período están registradas sin saldos pendientes. Puedes revisar los productos con mayor movimiento.';
    $x('stats-bot-insight').textContent=advice;
    $x('stats-bot-limit').textContent='Los totales del histórico se calculan con las ventas confirmadas registradas en MegaBot. Las fotos se cargan únicamente al mostrarse en pantalla.';
  }
  async function exportStats(){
    if(!statsLoaded)return flash('Actualiza primero las estadísticas');
    const btn=$x('stats-export');btn.disabled=true;
    try{
      // El detalle grande solo se consulta cuando se solicita la descarga.
      sales=await api('/sales');
      const rows=[['Venta','Fecha y hora UTC','Cliente','Estado','Sucursal','Total Bs','Ganancia estimada Bs','Pendiente Bs']];
      for(const sale of periodSales())rows.push([sale.id,sale.created_at,sale.client,sale.status,sale.location,Number(sale.total).toFixed(2),Number(sale.profit).toFixed(2),Number(sale.balance).toFixed(2)]);
      downloadCSV('MegaBot_estadisticas_'+boliviaNow().day+'.csv',rows);
      flash('Detalle CSV descargado. Incluye las últimas 500 ventas disponibles.');
    }catch(error){flash('No se pudo exportar: '+error.message)}
    finally{btn.disabled=false}
  }
  async function loadDeliveries(){
    const status=$x('deliveries-bot-message');
    status.textContent='Consultando la agenda de entregas…';
    try{
      deliveries=await api('/deliveries');deliveryLoaded=true;
      const current=boliviaNow();
      if(!selectedDate)selectedDate=current.day;
      if(!calYear){calYear=current.year;calMonth=current.month}
      renderDeliveries();
      status.textContent='Agenda conectada al calendario actual de MegaBot. Los recordatorios aparecen al abrir o actualizar esta página (sin notificaciones externas).';
    }catch(error){status.textContent='No se pudo cargar la agenda: '+error.message;flash(error.message)}
  }
  const pending=d=>!['Cancelado','Entregado'].includes(d.status);
  function renderDeliveries(){
    const now=boliviaNow();
    const past=deliveries.filter(d=>pending(d) && d.scheduled_at.slice(0,16)<now.minute);
    const today=deliveries.filter(d=>pending(d) && d.scheduled_at.slice(0,10)===now.day);
    const future=deliveries.filter(d=>pending(d)&&d.scheduled_at.slice(0,10)>=now.day && d.scheduled_at.slice(0,10)<=shiftDay(now.day,7));
    $x('delivery-bot-cards').innerHTML=[
      ['Para hoy',today.length],['Atrasadas',past.length],['Próximos 7 días',future.length],['Entregadas',deliveries.filter(d=>d.status==='Entregado').length]
    ].map(p=>'<article class="bot-kpi"><span>'+safe(p[0])+'</span><strong>'+num(p[1])+'</strong></article>').join('');
    const uniqueTimes=new Map();
    for(const d of deliveries.filter(pending)){
      const key=d.scheduled_at.slice(0,16);uniqueTimes.set(key,(uniqueTimes.get(key)||0)+1);
    }
    const conflicts=[...uniqueTimes.values()].filter(c=>c>1).length;
    $x('delivery-bot-alert').textContent=past.length?
      'Atención: hay '+past.length+' entregas pendientes cuya hora ya pasó. Revisa su estado y contacta a los clientes.':
      conflicts?'Hay '+conflicts+' horarios con más de una entrega pendiente. Verifica que puedas cumplirlos.':
      'Agenda al día: no se detectan entregas pendientes atrasadas.';
    $x('delivery-bot-alert').classList.toggle('bot-warning',Boolean(past.length));
    const start=new Date(calYear,calMonth,1);
    const daysInMonth=new Date(calYear,calMonth+1,0).getDate();
    const offset=(start.getDay()+6)%7;
    $x('delivery-bot-month').textContent=start.toLocaleDateString('es-BO',{month:'long',year:'numeric'});
    const total=Math.ceil((offset+daysInMonth)/7)*7;
    let html='';
    for(let i=0;i<total;i++){
      const d=new Date(calYear,calMonth,i-offset+1),key=dateKey(d);
      const count=deliveries.filter(row=>row.scheduled_at.slice(0,10)===key && row.status!=='Cancelado').length;
      html+='<button type="button" class="bot-calendar-day'+(d.getMonth()!==calMonth?' bot-outside':'')+(key===selectedDate?' bot-selected':'')+(key===now.day?' bot-today':'')+'" data-bot-day="'+safe(key)+'" aria-label="'+safe(displayDate(key)+', '+count+' entregas')+'" aria-pressed="'+(key===selectedDate)+'">'+d.getDate()+(count?'<small>'+count+'</small>':'')+'</button>';
    }
    $x('delivery-bot-grid').innerHTML=html;
    const chosen=deliveries.filter(d=>d.scheduled_at.slice(0,10)===selectedDate).sort((a,b)=>a.scheduled_at.localeCompare(b.scheduled_at));
    $x('delivery-bot-day-title').textContent='Entregas del '+displayDate(selectedDate);
    $x('delivery-bot-list').innerHTML=chosen.length?chosen.map(d=>{
      const label=d.status==='Entregado'?'✓ Entregada':(pending(d)&&d.scheduled_at.slice(0,16)<now.minute?'⚠ Atrasada':d.status);
      const opts=statuses.map(s=>'<option value="'+safe(s)+'"'+(d.status===s?' selected':'')+'>'+safe(s)+'</option>').join('');
      return '<article class="bot-delivery-item"><header><strong>'+safe(timeOf(d.scheduled_at)+' · '+d.client)+'</strong><span>'+safe(label)+'</span></header>'+
        '<p>📍 '+safe(d.location)+'</p>'+(d.product_summary?'<p>📦 '+safe(d.product_summary)+'</p>':'')+
        (d.notes?'<p class="bot-secondary">'+safe(d.notes)+'</p>':'')+
        '<div class="bot-delivery-actions"><label>Estado <select data-bot-delivery-id="'+Number(d.id)+'">'+opts+'</select></label>'+
        (d.phone?'<a href="tel:'+safe(String(d.phone).replace(/[^\d+]/g,''))+'">Llamar al cliente</a>':'')+'</div></article>';
    }).join(''):'<p class="bot-empty">No hay entregas programadas para esta fecha.</p>';
    $x('delivery-bot-upcoming').innerHTML=future.slice().sort((a,b)=>a.scheduled_at.localeCompare(b.scheduled_at)).slice(0,8).map(d=>
      '<li><strong>'+safe(d.scheduled_at.slice(5,10)+' '+timeOf(d.scheduled_at))+'</strong><span>'+safe(d.client)+' · '+safe(d.location)+'</span></li>'
    ).join('')||'<li class="bot-empty">No hay próximas entregas registradas.</li>';
  }
  async function changeStatus(target){
    const id=Number(target.dataset.botDeliveryId),status=target.value;
    target.disabled=true;
    try{
      await api('/deliveries/'+id+'/status',{method:'PATCH',body:JSON.stringify({status:status})});
      const row=deliveries.find(d=>d.id===id);
      if(row)row.status=status;
      renderDeliveries();flash('Estado actualizado en MegaBot');
    }catch(error){await loadDeliveries();flash(error.message)}
    finally{target.disabled=false}
  }
  async function newDelivery(event){
    event.preventDefault();
    const form=$x('delivery-bot-form'),submit=$x('delivery-bot-save');
    if(!form.reportValidity())return;
    const data={
      client:$x('bot-client').value.trim(),
      phone:$x('bot-phone').value.trim(),
      product_summary:$x('bot-product').value.trim(),
      location:$x('bot-location').value.trim(),
      scheduled_at:$x('bot-scheduled').value,
      notes:$x('bot-notes').value.trim()
    };
    if(!data.client||!data.location||!data.scheduled_at)return flash('Completa cliente, ubicación y fecha');
    submit.disabled=true;
    try{
      await api('/deliveries',{method:'POST',body:JSON.stringify(data)});
      form.reset();selectedDate=data.scheduled_at.slice(0,10);
      calYear=Number(selectedDate.slice(0,4));calMonth=Number(selectedDate.slice(5,7))-1;
      await loadDeliveries();flash('Nueva entrega guardada en el calendario');
    }catch(error){flash('No se guardó la entrega: '+error.message)}
    finally{submit.disabled=false}
  }
  function attach(){
    document.querySelectorAll('[data-office-view]').forEach(el=>el.addEventListener('click',()=>showView(el.dataset.officeView)));
    $x('stats-period').addEventListener('change',renderStats);
    $x('stats-refresh').addEventListener('click',loadStats);
    $x('stats-export').addEventListener('click',exportStats);
    document.addEventListener('error',ev=>{
      if(ev.target.matches?.('.bot-product-photo')){
        ev.target.classList.add('bot-photo-error');
      }
    },true);
    $x('delivery-bot-refresh').addEventListener('click',loadDeliveries);
    $x('delivery-bot-prev').addEventListener('click',()=>{const d=new Date(calYear,calMonth-1,1);calYear=d.getFullYear();calMonth=d.getMonth();renderDeliveries()});
    $x('delivery-bot-next').addEventListener('click',()=>{const d=new Date(calYear,calMonth+1,1);calYear=d.getFullYear();calMonth=d.getMonth();renderDeliveries()});
    $x('delivery-bot-today').addEventListener('click',()=>{const now=boliviaNow();calYear=now.year;calMonth=now.month;selectedDate=now.day;renderDeliveries()});
    $x('delivery-bot-grid').addEventListener('click',event=>{
      const target=event.target.closest('[data-bot-day]');
      if(target){selectedDate=target.dataset.botDay;renderDeliveries()}
    });
    $x('delivery-bot-list').addEventListener('change',event=>{
      const target=event.target.closest('[data-bot-delivery-id]');if(target)changeStatus(target);
    });
    $x('delivery-bot-form').addEventListener('submit',newDelivery);
    window.addEventListener('hashchange',()=>showView(location.hash.replace('#','')));
    const query=location.hash.replace('#','');
    showView(query);
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',attach);else attach();
})();
