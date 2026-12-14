const months='янв фев мар апр май июн июл авг сен окт ноя дек'.split(' ')
const short=new Intl.NumberFormat('ru-RU',{maximumFractionDigits:0})
export const num=(v,n=2)=>Number(v).toLocaleString('ru-RU',{maximumFractionDigits:n,minimumFractionDigits:n})
export const pct=v=>(v>0?'+':'')+num(v)+'%'
export const date=v=>v.split('-').reverse().join('.')
const colors=['#55dfb4','#a2a3f7','#ebbe7c']
const names=['Стратегия','Купить и держать','Без подбора']
export function draw(el,data){
  const W=el.clientWidth,H=el.clientHeight
  if(!W||!H)return
  const dd=el.dataset.mode==='risk', span=Number(el.dataset.span||0)
  const peaks=Array(3).fill(data.metrics.initial_capital_rub)
  let series=data.series.map(([day,...values])=>[day,...values.map((v,k)=>{
    peaks[k]=Math.max(peaks[k],v)
    return dd?(v/peaks[k]-1)*100:v
  })])
  if(!series.length){el.textContent='Нет данных для графика';return}
  if(span){
    const from=new Date(series.at(-1)[0])
    from.setUTCMonth(from.getUTCMonth()-span)
    series=series.filter(row=>row[0]>=from.toISOString().slice(0,10))
  }
  const values=series.flatMap(row=>row.slice(1))
  const low=Math.min(...values),high=Math.max(...values)
  const step=Math.max((high-low)/4,dd?.01:1)
  const unit=Math.pow(10,Math.floor(Math.log10(step)))
  const gap=[1,1.5,2,2.5,3,4,5,6,8,10].find(u=>u*unit>=step)*unit
  const min=Math.floor(low/gap)*gap,max=Math.max(min+gap,Math.ceil(high/gap)*gap)
  const L=4,R=W-(dd?51:W<460?62:80),T=12,B=H-24
  const x=i=>L+(R-L)*i/Math.max(1,series.length-1)
  const y=v=>B-(B-T)*(v-min)/(max-min)
  const fmt=v=>dd?num(v,Math.abs(gap)<1?2:1)+'%':short.format(v)+' ₽'
  const ticks=W<460?4:7
  let content='<defs><linearGradient id="g'+el.id+'" x1="0" x2="0" y1="0" y2="1"><stop stop-color="#35e4b0" stop-opacity=".22"/><stop offset="100%" stop-color="#35e4b0" stop-opacity=".008"/></linearGradient></defs>'
  for(let i=0;i<=Math.round((max-min)/gap);i++){
    const v=min+i*gap
    const text=dd?num(v,Number.isInteger(gap)?0:1)+'%':(W<460?num(v/1000000,2)+' млн':short.format(v))
    content+='<line x1="'+L+'" x2="'+R+'" y1="'+y(v)+'" y2="'+y(v)+'" stroke="#313742" stroke-dasharray="3 4"/><text x="'+(W-1)+'" y="'+(y(v)+4)+'" text-anchor="end">'+text+'</text>'
  }
  for(let i=0;i<ticks;i++){
    const idx=Math.round(i*(series.length-1)/(ticks-1))
    const [year,month,day]=series[idx][0].split('-')
    const label=span&&span<=3?day+' '+months[month-1]:months[month-1]+' '+year.slice(2)
    content+='<text x="'+x(idx)+'" y="'+(H-2)+'" text-anchor="'+(i===0?'start':i===ticks-1?'end':'middle')+'">'+label+'</text>'
  }
  for(let k=series[0].length-1;k>=1;k--){
    const line=series.map((row,i)=>(i?'L':'M')+x(i).toFixed(1)+' '+y(row[k]).toFixed(1)).join('')
    if(k===1) content+='<path d="'+line+'L'+x(series.length-1)+' '+B+'L'+L+' '+B+'Z" fill="url(#g'+el.id+')"/>'
    content+='<path d="'+line+'" stroke="'+colors[k-1]+'" fill="none" stroke-width="'+(k===1?'2.2':'1.65')+'" stroke-linejoin="round" '+(k===1?'':'stroke-dasharray="5 4"')+'/><circle cx="'+x(series.length-1)+'" cy="'+y(series.at(-1)[k])+'" r="3" fill="'+colors[k-1]+'"/>'
  }
  el.innerHTML='<svg fill="#96a1b4" font-size="11" role="img" aria-label="'+(dd?'Просадка в процентах':'Капитал в рублях')+'">'+content+'<g></g></svg><div class="tip" hidden></div>'
  const tip=el.lastElementChild, cursor=el.querySelector('g')
  el.onpointermove=e=>{
    const i=Math.max(0,Math.min(series.length-1,Math.round((e.clientX-el.getBoundingClientRect().left-L)/(R-L)*(series.length-1))))
    const row=series[i]
    cursor.innerHTML='<path d="M'+x(i)+' '+T+'V'+B+'" stroke="#8d98aa" stroke-dasharray="3 3"/>'+row.slice(1).map((v,k)=>'<circle cx="'+x(i)+'" cy="'+y(v)+'" r="4" fill="'+colors[k]+'"/>').join('')
    tip.hidden=false
    tip.innerHTML=date(row[0]) + row.slice(1).map((v,k)=>'<br><span style="color:'+colors[k]+'">'+names[k]+' · '+fmt(v)+'</span>').join('')
    tip.style.left=Math.max(0,Math.min(W-tip.offsetWidth,x(i)+(x(i)>W/2?-tip.offsetWidth-12:12)))+'px'
  }
  el.onpointerleave=()=>{cursor.replaceChildren();tip.hidden=true}
}
