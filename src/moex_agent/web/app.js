import {icon} from './icons.js'
import {draw,num,pct,date} from './chart.js'

const $=q=>document.querySelector(q)
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const colored=v=>'<span class="'+(v<0?'neg':'pos')+'">'+pct(v)+'</span>'
const btn=(a,t,i='',cl='',extra='')=>'<button type="button" class="'+cl+'" data-action="'+a+'" '+extra+'>'+(i?icon(i,16):'')+'<span>'+esc(t)+'</span></button>'
const agent='<div class="agent"><img src="/assets/mark.svg" width="27" alt="">MOEX Agent'
const prompt=rule=>'Проверь '+rule+' на SBER с 2024-01-01 по 2025-12-31. Капитал 1 000 000 ₽, комиссия 5 б.п.'
const sampleNames=['Пересечение EMA','Пересечение SMA','RSI 30/70']
const templates=['EMA 10/30','SMA 20/50','RSI(14) 30/70']
const tokenKey='moex-access'
let token=new URLSearchParams(location.hash.slice(1)).get('token')||sessionStorage.getItem(tokenKey)
if(location.hash) history.replaceState(null,'',location.pathname)
let info, sid, state, saved=[], cache=true, generation=0, busy=false, latest, toastTimer, interval, url, sending=false
const results=new Map()
const charts=new ResizeObserver(entries=>entries.forEach(({target})=>{
 if(target.isConnected) draw(target,results.get(target.dataset.run).result)
}))
const modal=$('#modal'), box=$('#text'), feed=$('#feed'), messages=$('#messages')
document.querySelectorAll('[data-icon]').forEach(el=>{el.innerHTML=icon(el.dataset.icon,el.dataset.icon==='down'?13:19)})
function notify(text){
 clearTimeout(toastTimer)
 const el=$('#toast');el.hidden=false;el.textContent=text
 toastTimer=setTimeout(()=>el.hidden=true,5500)
}
async function request(path,method='GET',body,file=false){
 const res=await fetch(path,{method,headers:{Authorization:'Bearer '+token,...(body?{'Content-Type':'application/json'}:{})},
   body:body?JSON.stringify(body):undefined,cache:'no-store'})
 if(!res.ok){
   const d=(await res.json().catch(()=>({}))).detail
   if(res.status===401){sessionStorage.removeItem(tokenKey);modal.close();$('#login').showModal()}
   throw Error(d?.message||d?.[0]?.msg||'Ошибка сервиса · '+res.status)
 }
 return file?await res.blob():await res.json()
}
function show(title,html,wide=false){
 $('#modalTitle').textContent=title
 $('#body').innerHTML=html
 modal.classList.toggle('wide',wide)
 if(!modal.open)modal.showModal()
 modal.scrollTop=0
}
modal.addEventListener('close',()=>{if(url)URL.revokeObjectURL(url);url=null;$('#body').replaceChildren()})
function chatName(c){
 if(c?.sample){
   const n=templates.findIndex(t=>c.title.includes(t))
   if(n>=0)return sampleNames[n]+' · SBER'
 }
 return c?.title?.slice(0,80)||'Новый диалог'
}
function sidebar(){
 const search=$('#search').value.toLowerCase()
 $('#history').innerHTML=info.chats.filter(c=>chatName(c).toLowerCase().includes(search)).map(c=>
  btn('chat',chatName(c),'chat',sid===c.id?'active':'','data-id="'+c.id+'" title="'+esc(chatName(c))+'"')).join('')||'<p class="muted">Нет диалогов</p>'
 $('#count').textContent=saved.length
 $('#title').textContent=chatName(info.chats.find(c=>c.id===sid))
 $('#dataMode span').textContent=cache?'Снимок':'Онлайн'
 $('#model').title=info.provider==='scripted'?'Автономный режим':info.model
 $('#model').innerHTML=esc(info.provider==='scripted'?'Автономный режим':info.model)+icon('down',13)
 $('#profile').textContent=info.owner==='alice'?'Алиса':'Боб'
 $('#initial').textContent=$('#profile').textContent[0]
}
async function start(){
 try{
   info=await request('/ui/chats')
   sessionStorage.setItem(tokenKey,token)
   $('#login').close()
   saved=await request('/strategies').then(v=>v.strategies)
   const prev=sessionStorage.getItem('moex-chat-'+info.owner)
   cache=info.live?sessionStorage.getItem('data-source')!=='online':true
   await openChat(info.chats.find(c=>c.id===prev)?.id||info.chats[0]?.id||null)
 }catch(e){if($('#login').open)$('#authError').textContent=e.message;else notify(e.message)}
}
$('#auth').onsubmit=e=>{e.preventDefault();token=$('#token').value.trim();$('#token').value='';start()}
const user=text=>'<div class="user"><p>'+esc(text)+'</p></div>'
function metric(name,val){return '<div><small>'+name+'</small><b>'+val+'</b></div>'}
function card(d,m){
 const r=d.result,w=r.kind==='walk',s=r.strategy,v=r.metrics,run=m.run
 const name=r.label.replace(/EMA\((\d+)\) \+ EMA\((\d+)\)/,'EMA $1/$2')
 const logo=s.ticker==='SBER'?'<svg aria-hidden="true" width="30" height="30" viewBox="0 0 32 32" fill="none" stroke="white" stroke-width="2.7"><path d="M27 13a11.5 11.5 0 1 1-5-7M6 10l10 7L28 7"/></svg>':esc(s.ticker[0])
 return '<section class="card" data-run="'+run+'"><div class="cardhead"><div class="stock">'+logo+'</div><div class="grow"><strong>'+esc(s.ticker+' · '+(w?'Walk-Forward':name))+'</strong><small>'+
 date(r.series[0][0])+' — '+date(r.series.at(-1)[0])+' · '+num(v.initial_capital_rub,0)+' ₽</small></div>'+
 (!w?btn('save','Сохранить','bookmark','outline','data-version="'+m.version+'" title="Сохранить версию"'):'')+'</div>'+
 '<div class="metrics">'+metric('Доходность',colored(v.total_return_pct))+metric('Купить и держать',pct(r.benchmark.total_return_pct))+
 metric('Макс. просадка',colored(v.max_drawdown_pct))+metric('Сделки',v.closed_trades)+'</div>'+
 '<div class="chartnav"><div class="switch">'+btn('equity','Капитал','','selected')+btn('risk','Просадка')+'</div><div class="period">'+
 [[3,'3М'],[6,'6М'],[12,'1Г'],[0,'Всё']].filter(([n])=>!n||r.series.length>n*20).map(([n,t])=>btn('period',t,'',n?'':'selected','data-span="'+n+'"')).join('')+'</div></div>'+
 '<div class="chart" id="c'+run+'" data-run="'+run+'"></div><div class="legend"><span><i></i>'+(w?'Walk-Forward':'Стратегия')+'</span><span><i class="bench"></i>Купить и держать</span>'+(w?'<span><i class="base"></i>Без подбора</span>':'')+'</div>'+
 '<div class="foot">'+btn('trades','Сделки','trades')+(w?btn('folds','Окна','sliders'):btn('news','Новости','news'))+
 btn('answer','Анализ','chart')+btn('report','Отчёт','expand')+'</div></section>'
}
function reply(m){
 const d=results.get(m.run),r=d?.result
 const source=r?.source==='moex_iss'?'MOEX ISS':r?.source==='iss_cache'?'Снимок':'Резервные данные'
 return '<div class="reply" data-run="'+(m.run||'')+'">'+agent+
 (r?'<span class="label">'+icon('check',13)+(r.kind==='walk'?'Walk-Forward':r.check==='PASS'?'Сверка пройдена':'Бэктест')+'</span><small>'+(m.version?'Версия '+m.version+' · ':'')+(m.sample?'Пример':source)+'</small>':'')+'</div>'+
 (r?card(d,m):'<div class="replyText">'+esc(m.text)+'</div>')+
 (d?.trace?'<div class="meta">'+btn('trace','Трассировка','activity')+'<span class="dot">·</span>'+num(d.duration/1000,1)+' с<span class="dot">·</span>'+num(d.usage.total_tokens,0)+' токенов<span class="dot">·</span>'+num(d.usage.cost_rub, d.usage.cost_rub?6:0)+' ₽</div>':'')+'</div>'
}
function pending(){
 const p=state?.pending
 if(!p)return ''
 return '<div class="pending item"><strong>'+esc(p.name)+'</strong><p>Записать эту версию в личный каталог? Подтвердите до '+new Date(p.expires_at).toLocaleTimeString('ru-RU')+'.</p><details><summary>Параметры</summary><pre>'+esc(JSON.stringify(p.strategy,null,2))+'</pre></details>'+btn('confirm','Подтвердить','check','primary')+btn('cancel','Отмена','','outline')+'</div>'
}
function controls(){
 $('#trace').disabled=!latest
 $('#send').disabled=busy||sending
 $('#suggestions').innerHTML=busy?'':state?.versions?.length?
 btn('wfa','Подобрать параметры','tune')+btn('builder','Изменить стратегию','sliders')+btn('compare','Сравнить версии','compare'):
 btn('builder','Собрать стратегию','sliders')+btn('guide','Примеры запросов','help')
}
function bottom(){feed.scrollTop=feed.scrollHeight}
function empty(){
 return '<div class="empty"><img src="/assets/mark.svg" width="60" alt=""><h1>Какую стратегию проверим?</h1><p>Опишите правила входа и выхода или начните с примера.</p><div class="grid">'+
 templates.map((s,i)=>btn('example',s+' · SBER','chart','item','data-i="'+i+'"')).join('')+btn('builder','Свои параметры','sliders','item')+'</div></div>'
}
async function openChat(id,keep=false){
 const g=++generation
 clearInterval(interval);charts.disconnect()
 document.body.classList.remove('showSide')
 sid=id;latest=null;busy=false;state=null
 if(id)sessionStorage.setItem('moex-chat-'+info.owner,id)
 if(!keep){box.value='';box.oninput();messages.innerHTML='<div class="loading">Загрузка…</div>'}
 sidebar();controls()
 if(!id){sessionStorage.removeItem('moex-chat-'+info.owner);messages.innerHTML=empty();return}
 const chat=await request('/ui/chats/'+id)
 if(g!==generation)return
 await Promise.all(chat.messages.filter(m=>m.run&&!results.has(m.run)).map(async m=>{
   try{results.set(m.run,await request('/ui/runs/'+m.run+'/result'))}catch(e){notify(e.message)}
 }))
 if(g!==generation)return
 state=chat
 latest=chat.messages.filter(m=>results.get(m.run)?.trace).at(-1)?.run
 messages.innerHTML=(chat.messages.map(m=>m.role==='user'?user(m.text):reply(m)).join('')||empty())+pending()
 if(chat.status==='failed'&&chat.error?.type==='interrupted')messages.innerHTML+='<p>'+esc(chat.error.message)+'</p>'
 document.querySelectorAll('.chart').forEach(el=>charts.observe(el))
 if(chat.status==='running')progress(id)
 controls()
 if(keep||chat.messages.length>2)bottom();else feed.scrollTop=0
}
const stages={formalize_strategy:'Проверка правил',backtest_moex_strategy:'Бэктест',link_price_moves_to_news:'Новости',compare_strategies:'Сравнение версий',get_strategy_history:'История',walk_forward:'Walk-Forward',plan:'Планирование',replan:'Изменение плана',news_review:'Проверка новостей'}
function progress(id){
 clearInterval(interval);busy=true;controls()
 messages.insertAdjacentHTML('beforeend','<div id="progress">'+agent+'<i class="spin"></i></div><p>Подготовка запроса…</p></div>')
 bottom()
 let polling=false
 interval=setInterval(async()=>{
   if(polling)return
   polling=true
   try{
     const p=await request('/ui/chats/'+id+'/progress')
     if(sid!==id||!$('#progress'))return
     if(!p.running&&!sending){await openChat(id,true);return}
     const tools=p.events.filter(e=>e.event==='dispatch')
     const last=p.events.at(-1)
     const current=stages[last?.tool||last?.purpose]||'Обработка запроса'
     $('#progress p').innerHTML=tools.map(e=>'<span class="label">'+(p.events.some(t=>t.event==='tool_result'&&t.step===e.step)?icon('check',12):'')+esc(stages[e.tool]||e.tool)+'</span> ').join('')+
      '<br>'+esc(current)+' · '+p.events.reduce((s,e)=>s+(e.tokens||0),0)+' токенов'
     if(feed.scrollHeight-feed.scrollTop-feed.clientHeight<130)bottom()
   }catch(e){notify(e.message)}finally{polling=false}
 },650)
}
async function send(text){
 text=text.trim()
 if(!text||busy||sending)return
 sending=true;controls()
 let id=sid
 try{
   if(!id){
     const newChat=await request('/sessions','POST')
     id=sid=newChat.session_id
     messages.replaceChildren()
   }
   box.value='';box.oninput()
   messages.querySelector('.empty')?.remove()
   messages.insertAdjacentHTML('beforeend',user(text))
   progress(id)
   await request('/sessions/'+id+'/messages','POST',{text,cache_only:cache})
 }catch(e){notify(e.message)}
 finally{
   sending=false
   if(id&&id===sid){
     clearInterval(interval);busy=false
     info=await request('/ui/chats')
     await openChat(id,true)
   }else controls()
 }
}
function fill(text){modal.close();box.value=text;box.oninput();box.focus()}
box.oninput=()=>{box.style.height='auto';box.style.height=box.scrollHeight+'px'}
box.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send(box.value).catch(e=>notify(e.message))}}
$('#composer').onsubmit=e=>{e.preventDefault();send(box.value).catch(e=>notify(e.message))}
$('#search').oninput=sidebar
function table(headers,rows){
 return '<div class="scroll"><table><thead><tr>'+headers.map(s=>'<th>'+esc(s)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(cols=>'<tr>'+cols.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>'
}
function compare(){
 const versions=state?.versions||[]
 if(!versions.length)return show('Сравнение версий','<p>Запустите бэктест и измените параметры в том же диалоге.</p>'+btn('builder','Собрать стратегию','plus','primary'))
 show('Версии стратегии',table(['Версия','Стратегия','Период','Доходность','Просадка','Сделки',''],versions.map(v=>[
  '№ '+v.version,esc(v.strategy.ticker+' · '+v.label),date(v.strategy.date_from)+' — '+date(v.strategy.date_to),
  colored(v.total_return_pct),colored(v.max_drawdown_pct),v.closed_trades,
  btn('save','Сохранить','bookmark','outline','data-version="'+v.version+'"')]))+
  (versions.length>1?'<p>При разных периодах доходность версий напрямую несопоставима.</p>'+btn('askCompare','Сравнить последние две в чате','compare','primary'):
  '<p>Создайте вторую версию в этом диалоге, чтобы сравнить результаты.</p>'+btn('builder','Изменить параметры','sliders','primary')),true)
}
function builder(){
 const s=state?.versions?.at(-1)?.strategy
 const rules=s?.rules
 const entry=rules?.long_entry||rules?.short_entry||''
 const pair=entry.match(/^(SMA|EMA)\((\d+)\) [<>] (?:SMA|EMA)\((\d+)\)$/)
 const rsi=(rules?.long_entry||rules?.short_exit||'').match(/^RSI\((\d+)\) < (\d+)$/)
 const high=(rules?.long_exit||rules?.short_entry||'').match(/^RSI\(\d+\) > (\d+)$/)
 const input=(key,title,value,extra='')=>'<label>'+title+'<input name="'+key+'" value="'+esc(value)+'" required '+extra+'></label>'
 show('Параметры стратегии','<form id="build"><div class="grid">'+
 input('ticker','Тикер',s?.ticker||'SBER','maxlength="12" pattern="[A-Za-z0-9.]{1,12}"')+
 '<label>Индикатор<select name="indicator"><option>SMA</option><option>EMA</option><option>RSI</option></select></label>'+
 input('start','Начало',s?.date_from||'2024-01-01','type="date"')+input('end','Конец',s?.date_to||'2025-12-31','type="date"')+
 input('first','Быстрое окно',pair?.[2]||s?.fast_window||10,'type="number" min="2" max="100"')+
 input('second','Медленное окно',pair?.[3]||s?.slow_window||30,'type="number" min="3" max="250"')+
 input('rsiPeriod','Период RSI',rsi?.[1]||14,'type="number" min="2" max="250"')+
 input('low','Нижний уровень',rsi?.[2]||30,'type="number" min="0" max="99"')+
 input('high','Верхний уровень',high?.[1]||70,'type="number" min="1" max="100"')+
 input('money','Капитал, ₽',s?.initial_capital_rub||1000000,'type="number" min="1"')+input('fee','Комиссия, б.п.',s?.fee_bps??5,'type="number" step="any" min="0" max="100"')+
 '</div><label>Направление<select name="direction"><option>только лонг</option><option>только шорт</option><option>лонг и шорт</option></select></label><p>'+(cache?'В комплекте есть снимок SBER за 01.01.2024 — 31.12.2025. Для других бумаг включите онлайн-данные.':'Котировки и новости будут запрошены по сети.')+'</p><button class="primary">Вставить в чат</button></form>')
 const form=$('#build'),f=form.elements
 f.indicator.value=rsi?'RSI':pair?.[1]||'SMA'
 f.direction.selectedIndex=rules?.short_entry?(rules.long_entry?2:1):0
 if(rules&&!pair&&!rsi)form.insertAdjacentHTML('afterbegin','<p>Конструктор заменит составное правило простым. Для изменения одного условия напишите его в чате.</p>')
 f.indicator.onchange=()=>{
   const level=f.indicator.value==='RSI'
   for(const el of [f.first,f.second])el.disabled=el.parentElement.hidden=level
   for(const el of [f.rsiPeriod,f.low,f.high])el.disabled=el.parentElement.hidden=!level
 }
 f.indicator.onchange()
 form.oninput=()=>{for(const el of [f.end,f.second,f.high])el.setCustomValidity('')}
 form.onsubmit=e=>{
   e.preventDefault()
   if(f.start.value>=f.end.value){f.end.setCustomValidity('Укажите более позднюю дату');f.end.reportValidity();return}
   if(!f.first.disabled&&+f.first.value>=+f.second.value){f.second.setCustomValidity('Медленное окно должно быть больше быстрого');f.second.reportValidity();return}
   if(!f.high.disabled&&+f.low.value>=+f.high.value){f.high.setCustomValidity('Верхний уровень должен быть больше нижнего');f.high.reportValidity();return}
   const indicator=f.indicator.value==='RSI'?'RSI('+f.rsiPeriod.value+') '+f.low.value+'/'+f.high.value:f.indicator.value+' '+f.first.value+'/'+f.second.value
   const rule=indicator+(f.direction.selectedIndex===0?'':', '+f.direction.value)
   fill('Проверь тикер '+f.ticker.value.toUpperCase()+' с '+f.start.value+' по '+f.end.value+'. '+rule+'. Капитал '+f.money.value+' ₽, комиссия '+f.fee.value+' б.п.')
 }
}
function guide(){
 show('Как пользоваться','<p>Опишите стратегию в чате. Enter отправляет сообщение, Shift + Enter добавляет строку. Кнопка с ползунками открывает конструктор.</p><div class="list">'+
 templates.map((s,i)=>btn('example',prompt(s),'chart','item','data-i="'+i+'"')).join('')+'</div><p>Для нового тикера начните новый диалог. В текущем чате можно изменить окна, комиссию или капитал и сравнить версии. Примеры рассчитаны без модели на локальном снимке.</p><p>Сохранение записывает стратегию в личный каталог только после подтверждения. Реальные сделки не совершаются.</p><a href="/docs" target="_blank" rel="noopener">Документация API ↗</a>')
}
function settings(){
 show('Параметры агента','<div class="item"><strong>'+esc(info.model)+'</strong><p>'+(info.provider==='scripted'?'Автономные правила без LLM. Для GigaChat перезапустите сервер с ключом.':'Для анализа агент передаёт запрос и контекст диалога провайдеру модели. Ключ хранится на сервере.')+'</p></div><p>Источник котировок и новостей задаётся отдельно. Выбор применяется к следующему запросу.</p>'+btn('mode',cache?'Снимок данных':'Онлайн-данные','database','outline')+'<hr>'+btn('logout','Выйти из профиля','logout'))
}
function mode(){
 show('Котировки и новости','<div class="list">'+btn('snapshot','Снимок · SBER, 2024–2025','database','item '+(cache?'active':''))+
 btn('online','Онлайн · MOEX ISS и RSS','activity','item '+(!cache?'active':''),info.live?'':'disabled')+'</div><p>'+
 (info.live?'Онлайн-режим запрашивает актуальные источники. Наличие исторических публикаций не гарантировано.':'Сетевые источники отключены настройками сервера.')+
 '</p><p>Выбор данных не меняет модель. Текущая модель — '+esc(info.model)+'.</p>')
}
async function documentView(run,part){
 const blob=await request('/ui/runs/'+run+'/'+part+'.html','GET',null,true)
 const trace=part==='trace'?await request('/ui/runs/'+run+'/trace.json'):null
 if(url)URL.revokeObjectURL(url)
 url=URL.createObjectURL(blob)
 show(part==='trace'?'Трассировка решений':'Отчёт по стратегии','<iframe sandbox="" title="Документ"></iframe><a id="download" download="'+part+'.html">Скачать HTML ↓</a>',true)
 $('#download').href=url
 if(trace){
   const rows=trace.steps.map(step=>{
     const list=step.events.map(e=>{
       if(e.event==='dispatch')return esc(e.tool)+' · '+esc(({server:'сервер',forced:'вызов по имени',auto:'выбор модели',scripted:'автономный режим'})[e.origin])
       if(e.event==='tool_error')return '<span class="neg">'+esc(e.error.message)+(e.will_retry?' · повтор':'')+'</span>'
       if(e.event==='tool_result')return '<span class="pos">Выполнено</span> · '+num(e.duration_ms,0)+' мс'
       if(['rejected_call','tool_fallback','plan_fallback','injected_fault'].includes(e.event))return esc(e.decision_reason)
       if(e.event==='plan'&&e.valid)return esc(e.steps.join(' → '))
       return ''
     }).filter(Boolean)
     return '<section class="item"><small>ШАГ '+step.step+' · '+num(step.duration_ms,0)+' мс · '+(step.tokens??'—')+' токенов · '+(step.cost_rub??'—')+' ₽</small><h3>'+esc(step.goal)+'</h3><p>'+esc(step.decision_reason)+'</p>'+list.join('<br>')+
       '<details><summary>Аргументы и события</summary><pre>'+esc(JSON.stringify(step.events,null,2))+'</pre></details></section>'
   })
   $('iframe').outerHTML='<div class="list"><p>'+esc(trace.model)+' · '+num(trace.duration_ms/1000,2)+' с · '+num(trace.usage.total_tokens,0)+' токенов · '+trace.usage.cost_rub+' ₽</p>'+rows.join('')+'</div>'
 }else $('iframe').srcdoc=await blob.text()
}
function news(r){
 const n=r.news
 const items=(n.matches||[]).flatMap(m=>m.news.map(x=>'<div class="item"><small>'+date(m.move.date)+' · '+pct(m.move.return_pct)+' · '+esc(x.source)+'</small>'+
 (/^https?:\/\//i.test(x.url)?'<a href="'+esc(x.url)+'" target="_blank" rel="noreferrer noopener">'+esc(x.title)+'</a>':esc(x.title))+'</div>'))
 show('Новости и движения цены','<p>Проверено публикаций — '+(n.rss_items_checked||0)+'. Совпадение по времени не доказывает причинную связь.</p><div class="list">'+(items.join('')||'<p>Совпадений нет.</p>')+'</div><p>'+esc(n.warning)+'</p>')
}
function trades(r,run){
 show('Сделки',table(['Вход','Выход','Позиция','Количество','Результат','Доходность'],r.trades.map(t=>[date(t.entry_date),date(t.exit_date),t.side==='short'?'Шорт':'Лонг',esc(t.quantity),num(t.net_pnl_rub)+' ₽',colored(+t.return_pct)]))+
 (r.trades.length?'':'<p>Закрытых сделок нет.</p>')+(r.kind==='test'?btn('csv','Скачать CSV','download','outline','data-run="'+run+'"'):''),true)
}
function toggle(){document.body.classList.toggle(matchMedia('(max-width:850px)').matches?'showSide':'hiddenSide')}
$('#shade').onclick=toggle
document.onkeydown=e=>{
 if(!busy&&!sending&&(e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'&&!modal.open&&!$('#login').open){e.preventDefault();openChat(null);box.focus()}
 if(e.key==='Escape')document.body.classList.remove('showSide')
}
document.addEventListener('click',async e=>{
 const b=e.target.closest('button[data-action]')
 if(!b||b.disabled)return
 const action=b.dataset.action, run=b.closest('[data-run]')?.dataset.run||latest
 const r=results.get(run)?.result
 if((busy||sending)&&['new','chat','savedChat','save','confirm','cancel'].includes(action)){
   if(modal.open)modal.close()
   notify('Дождитесь завершения расчёта');return
 }
 try{
  switch(action){
   case 'close':modal.close();break
   case 'menu':toggle();break
   case 'new':await openChat(null);box.focus();break
   case 'chat':await openChat(b.dataset.id);break
   case 'search':{
     const s=$('#search');s.hidden=!s.hidden;s.value='';s.focus();sidebar();break
   }
   case 'example':fill(prompt(templates[+b.dataset.i]));break
   case 'builder':builder();break
   case 'compare':compare();break
   case 'askCompare':{
     const n=state.versions.length
     fill('Сравни версии '+(n-1)+' и '+n+' по доходности и просадке.');break
   }
   case 'guide':guide();break
   case 'settings':settings();break
   case 'mode':mode();break
   case 'snapshot':case 'online':cache=action==='snapshot';sessionStorage.setItem('data-source',action);modal.close();sidebar();break
   case 'logout':sessionStorage.removeItem(tokenKey);location.reload();break
   case 'library':{
     saved=(await request('/strategies')).strategies
     show('Сохранённые стратегии','<div class="list">'+(saved.map(v=>'<div class="item"><b>'+esc(v.name)+'</b><small>'+date(v.strategy.date_from)+' — '+date(v.strategy.date_to)+' · '+num(v.strategy.initial_capital_rub,0)+' ₽</small><details><summary>Параметры</summary><pre>'+esc(JSON.stringify(v.strategy,null,2))+'</pre></details>'+btn('savedChat','Открыть диалог','chat','outline','data-id="'+v.session_id+'"')+'</div>').join('')||'<p>Каталог пуст. Нажмите «Сохранить» на карточке бэктеста и подтвердите действие.</p>')+'</div>');break
   }
   case 'savedChat':modal.close();await openChat(b.dataset.id);break
   case 'save':{
     modal.close()
     if(state.pending){bottom();notify('Сначала подтвердите или отмените текущее сохранение');break}
     await send('Сохрани версию '+b.dataset.version);break
   }
   case 'cancel':case 'confirm':{
     const id=sid,aid=state.pending.action_id
     b.disabled=true
     try{
       if(action==='confirm'){
         await request('/sessions/'+id+'/confirm','POST',{action_id:aid})
         saved=(await request('/strategies')).strategies;notify('Стратегия сохранена')
       }else{await request('/ui/chats/'+id+'/pending/'+aid,'DELETE');notify('Сохранение отменено')}
     }finally{if(sid===id)await openChat(id,true)}
     break
   }
   case 'wfa':fill('Подбери параметры версии '+state.versions.length+' методом Walk-Forward по доходности. Обучение 252, тест 63.');break
   case 'equity':case 'risk':case 'period':{
     const el=b.closest('.card').querySelector('.chart')
     b.parentElement.querySelector('.selected')?.classList.remove('selected');b.classList.add('selected')
     if(action==='period')el.dataset.span=b.dataset.span;else el.dataset.mode=action
     draw(el,r);break
   }
   case 'trades':trades(r,run);break
   case 'news':news(r);break
   case 'folds':show('Проверочные окна',table(['Начало','Конец','Сессии','Параметры'],r.folds.map(f=>[date(f.test_from),date(f.test_to),f.sessions,esc(Object.entries(f.params).map(([k,v])=>k+' → '+v).join(', '))])),true);break
   case 'trace':case 'report':await documentView(run,action);break
   case 'answer':show('Анализ стратегии','<p class="replyText">'+esc(state.messages.find(m=>m.run===run).text)+'</p><p>Котировки · '+esc(r.source)+'<br>Модель · '+esc(results.get(run).model)+'</p>');break
   case 'csv':{
     const link=document.createElement('a')
     link.href=URL.createObjectURL(await request('/ui/runs/'+run+'/trades.csv','GET',null,true))
     link.download='trades.csv';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);break
   }
  }
 }catch(err){if(modal.open)modal.close();notify(err.message)}
})
if(token)start();else $('#login').showModal()
