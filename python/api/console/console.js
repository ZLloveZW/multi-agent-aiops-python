'use strict';
const $ = id => document.getElementById(id);
const api = '/api/v1/incidents';
const names = {
  collecting:'收集中', investigating:'调查中', pending_approval:'待审批', manual_review:'人工排查',
  recovered:'自行恢复', resolved:'已解决', rejected:'已拒绝', rolled_back:'已撤销',
  stale:'方案失效', circuit_open:'熔断中', blocked:'已阻止', verification_failed:'验证失败', failed:'失败'
};
const stages = {aggregate:'告警聚合', recovered:'指标恢复', rca:'根因分析', plan:'风险评估',
  dry_run:'沙箱预演', dry_run_failed:'预演失败', approval_requested:'申请审批', approved:'批准',
  rejected:'拒绝', execution:'执行变更', verification:'恢复验证', rollback:'撤销变更', manual_review:'转人工'};
const tabs = {evidence:'诊断证据', investigation:'调查过程', audit:'处置记录'};
const titles = {cases:'事件中心', map:'服务拓扑', review:'待审批'};
const riskNames = {impact:'影响范围', operation:'操作风险', criticality:'服务关键度', time:'操作时段', history:'历史失败率'};
let page='cases', selected='', tab='evidence', focused='', items=[], config={}, topology={services:[],dependencies:[]};
let current, decision, loading=false, sending=false;

// All data from services, logs and models enters the DOM as plain text.
function el(tag, text, cls) {
  const n=document.createElement(tag);
  if(text!==undefined) n.textContent=String(text);
  if(cls) n.className=cls;
  return n;
}
function box(cls,...children) {
  const n=el('div',undefined,cls);
  n.append(...children);
  return n;
}
function button(label, action, cls) {
  const b=el('button',label,cls);
  b.type='button';
  b.onclick=action;
  return b;
}
const pill = (s,cls='') => el('span',s,'pill '+cls);
const pct = x => Number.isFinite(x) ? (100*x).toFixed(1).replace(/\.0$/,'')+'%' : '—';
const when = t => t ? new Date(t).toLocaleTimeString('zh-CN',{hour12:false}) : '—';
const fullDate = t => t ? new Date(t).toLocaleString('zh-CN',{hour12:false}) : '—';
const title = x => x.rca?.target_service || x.alert?.service || '未定位服务';
const count = x => x.alerts.reduce((sum,a)=>sum+a.occurrences,0);
const statePill = s => pill(names[s] || s, ['pending_approval','manual_review'].includes(s) ? 'warn' :
  ['resolved','recovered'].includes(s) ? 'good' : ['collecting','investigating'].includes(s) ? '' : 'bad');
const empty = (title,explain='') => box('empty',el('h3',title),el('p',explain));
function table(headers,rows) {
  const table=el('table'), tr=el('tr');
  for(const h of headers) tr.append(el('th',h));
  table.createTHead().append(tr);
  const body=table.createTBody();
  for(const row of rows) {
    const line=body.insertRow();
    for(const field of row) line.insertCell().append(field instanceof Node ? field : String(field));
  }
  return table;
}
function step(name,text) {
  return box('step',el('small',name),el('div',text));
}
function evidence(x,body) {
  const r=x.rca;
  body.append(el('h3','根因判断'),el('p',r?.root_cause || '正在收集指标和诊断证据。'));
  if(r?.metadata.reason) body.append(el('code',r.metadata.reason));
  for(const ev of r?.evidence||[]) if(ev.quote) {
    body.append(box('quote',el('code',ev.tool+' · '+ev.tool_call_id),el('div',ev.quote)));
  }
  body.append(el('h3','关联告警'),table(['服务','指标','观测值','次数'],x.alerts.map(a=>[
    a.target_service,a.metric_name || a.alert_name,a.metadata.latest ?? a.metric_value ?? '—',a.occurrences
  ])));
}
function investigation(x,body) {
  const m=x.rca?.metadata;
  body.append(el('h3','告警聚合'),el('p',count(x)+' 次告警，涉及 '+x.related_services.length+' 个服务。'));
  for(const a of x.alerts) {
    const votes=Object.entries(a.votes).map(([k,v])=>k+(v?' 异常':' 正常'));
    body.append(step(a.target_service, votes.join(' · ') || a.source));
  }
  if(!m) return;
  body.append(el('h3','候选根因 · 可覆盖的告警服务数'),
    box('tags',...(m.candidates || []).map(c=>pill(c.service+' · '+c.coverage))));
  body.append(el('h3','工具调用'));
  if(!m.tool_steps?.length) body.append(el('p','本次事件没有记录工具调用。'));
  for(const c of m.tool_steps||[]) body.append(step(c.success?'返回成功':'未成功',c.name));
  body.append(el('h3','证据核验'),el('p',m.status==='confirmed'?'已确认 · '+title(x):m.reason || '需要人工复核'));
  if(x.heal) {
    body.append(el('h3','风险因子 · 加权前'));
    for(const [k,v] of Object.entries(x.heal.risk_factors)) body.append(step(riskNames[k] || k,pct(v)));
  }
}
function audit(x,body) {
  if(!x.audit.length) body.append(empty('暂无处置记录'));
  for(const a of x.audit) {
    const detail=[a.actor,a.action,a.reason,a.result,a.level,a.passed===true?'通过':a.passed===false?'未通过':''].filter(Boolean);
    body.append(step(when(a.time),[stages[a.stage] || a.stage,...detail].join(' · ')));
  }
  if(x.heal?.plan_digest) body.append(el('h3','方案摘要'),el('code',x.heal.plan_digest));
}
function showDecision(x,approved) {
  // Bind the confirmation to the exact plan visible when the dialog opened.
  decision={id:x.incident_id,approved,digest:x.heal.plan_digest};
  $('decision-title').textContent=approved?'批准沙箱变更':'拒绝沙箱变更';
  $('plan').textContent=x.heal.target_service+' · '+changeText(x.heal)+' · '+decision.digest.slice(0,12);
  $('feedback').hidden=true;
  $('approval').reset();
  $('confirm').textContent=approved?'确认批准':'确认拒绝';
  $('decision').showModal();
}
function changeText(h) {
  const p=h.action_params;
  return h.estimated_impact+(p.field?' · '+p.field+' '+p.before+' → '+p.after:'');
}
function renderDetail(x) {
  const root=$('detail');
  if(!x) return root.replaceChildren(empty('暂无可显示的事件','通过监控接入指标，或查看服务拓扑。'));
  const r=x.rca,h=x.heal;
  const flags=box('tags',statePill(x.status),el('code','#'+x.incident_id.slice(0,8)));
  if(x.replay) flags.append(pill('演示回放'));
  const head=box('head',box('row',flags,el('small',fullDate(x.created_at))),
    el('h2',title(x)+' · '+(x.alert?.metric || x.alert?.name || '事件调查')),
    el('small','首发服务　'+(x.alert?.service || '—')+'　　 事件 ID　'+x.incident_id));
  const kpis=box('kpis');
  for(const [k,v] of [['原始告警',count(x)],['关联服务',x.related_services.length],
    ['诊断置信度',pct(r?.confidence)],['变更风险',h?h.level+' · '+pct(h.risk_score):'—']]) {
    kpis.append(box('',el('small',k),el('b',v)));
  }
  const line=box('tabs');
  for(const [id,label] of Object.entries(tabs)) {
    const b=button(label,()=>{tab=id;renderDetail(x)});
    b.setAttribute('aria-pressed',id===tab);
    line.append(b);
  }
  const body=box('body');
  ({evidence,investigation,audit})[tab](x,body);
  root.replaceChildren(head,kpis,line,body);
  if(!h) return;
  const text=box('',el('h3',changeText(h)),
    el('p','影响 '+pct(h.blast_radius)+' · '+h.impacted_services.join('、')),
    el('p',h.result?'执行结果　'+h.result:h.dry_run==='sandbox_preview_passed'?'沙箱预演通过':h.dry_run || '等待人工处置'));
  const actions=box('tools',button('查看拓扑',()=>{focused=h.target_service;go('map')}));
  if(x.status==='pending_approval' && config.approval_configured) {
    actions.append(button('拒绝',()=>showDecision(x,false),'reject'),button('批准方案',()=>showDecision(x,true),'primary'));
  } else if(x.status==='pending_approval') {
    text.append(el('p','请设置 AIOPS_APPROVAL_TOKEN 并重启服务以开启审批。'));
  }
  root.append(box('action row',text,actions));
}
function renderList() {
  const term=$('query').value.toLowerCase().trim();
  const status=page==='review'?'pending_approval':$('status').value;
  const visible=items.filter(x=>(!status || x.status===status) &&
    [x.incident_id,x.alert?.metric,title(x),...x.related_services].join(' ').toLowerCase().includes(term));
  current=visible.find(x=>x.incident_id===selected) || visible[0];
  selected=current?.incident_id || '';
  $('list').replaceChildren();
  if(!visible.length) $('list').append(empty('没有匹配的事件'));
  for(const x of visible) {
    const b=button('',()=>{selected=x.incident_id;tab='evidence';renderList()},'ticket');
    b.setAttribute('aria-pressed',selected===x.incident_id);
    b.append(box('row',el('strong',title(x)),statePill(x.status)),
      el('span',x.alert?.metric || x.alert?.name || '事件调查','mono'),
      box('row',el('small','#'+x.incident_id.slice(0,8)+' · '+count(x)+' 次告警'),el('small',when(x.created_at))));
    $('list').append(b);
  }
  renderDetail(current);
}
function svg(tag,attrs,text) {
  const n=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [k,v] of Object.entries(attrs)) n.setAttribute(k,v);
  if(text!==undefined) n.textContent=text;
  return n;
}
function renderGraph() {
  const {services,dependencies}=topology;
  if(!services.includes(focused)) focused=services.includes('order-service')?'order-service':services[0];
  $('focus').replaceChildren(...services.map(s=>new Option(s,s,false,s===focused)));
  const edges=dependencies.filter(e=>e.source===focused || e.target===focused);
  const up=edges.filter(e=>e.target===focused), down=edges.filter(e=>e.source===focused);
  const height=Math.max(245,Math.min(8,Math.max(up.length,down.length))*57+88);
  const chart=svg('svg',{viewBox:'0 0 930 '+height,role:'img','aria-label':'当前服务及直接调用方和下游依赖'});
  const center=height/2+14;
  function node(s,x,y,active=false) {
    const g=svg('g',{});
    g.append(svg('title',{},s),svg('rect',{x:x-111,y:y-21,width:222,height:42,rx:9,fill:active?'#087967':'#fff',stroke:active?'#087967':'#abc2ce'}),
      svg('text',{x,y:y+5,'text-anchor':'middle',class:active?'active':''},s.length>26?s.slice(0,23)+'…':s));
    chart.append(g);
  }
  for(const [x,label] of [[136,'上游调用方'],[465,'当前服务'],[794,'下游依赖']]) chart.append(svg('text',{x,y:27,'text-anchor':'middle'},label));
  for(const [rows,left] of [[up,true],[down,false]]) {
    const subset=rows.slice(0,8);
    subset.forEach((e,i)=>{
      const y=center+(i-(subset.length-1)/2)*57;
      const x1=left?247:576,y1=left?y:center,x2=x1+107,y2=left?center:y;
      const color=e.state==='suspect'?'#ce8a33':'#5a9b94';
      chart.append(svg('path',{d:'M'+x1+' '+y1+' C'+(x1+50)+' '+y1+' '+(x2-50)+' '+y2+' '+x2+' '+y2,stroke:color,fill:'none','stroke-width':1.7}),
        svg('path',{d:'M'+x2+' '+y2+' l-8 -4 v8 z',fill:color}));
      node(left?e.source:e.target,left?136:794,y);
    });
  }
  if(focused) node(focused,465,center,true);
  $('graph').replaceChildren(chart);
  const jump=s=>button(s,()=>{focused=s;renderGraph()});
  $('edges').replaceChildren(el('h3','直接依赖 · '+edges.length+' 条'),
    el('p','箭头由调用方指向下游。图中每侧最多 8 个节点，点击表中服务名切换视角。','note'),
    table(['调用方','被调用方','来源','状态'],edges.map(e=>[jump(e.source),jump(e.target),e.origin,
      e.state==='suspect'?pill('疑似过期','warn'):pill('有效','good')])));
}
function render() {
  const pending=items.filter(x=>x.status==='pending_approval').length;
  $('heading').textContent=titles[page];
  $('badge').textContent=pending;
  $('work').hidden=page==='map';
  $('map').hidden=page!=='map';
  $('status').hidden=page==='review';
  $('summary').textContent=page==='map' ? topology.services.length+' 个服务 · '+topology.dependencies.length+' 条依赖' :
    '当前列表 '+items.length+' 起事件 · '+pending+' 项待审批 · '+(config.prometheus_polling?'定时采集已启用':'手动接入');
  if(page==='map') renderGraph(); else renderList();
}
function go(to) {
  page=to;
  $('query').value='';
  $('status').value='';
  for(const b of document.querySelectorAll('nav button')) {
    if(b.dataset.page===page) b.setAttribute('aria-current','page'); else b.removeAttribute('aria-current');
  }
  render();
  window.scrollTo(0,0);
}
async function get(path) {
  const response=await fetch(path,{cache:'no-store',signal:AbortSignal.timeout(12000)});
  if(!response.ok) throw Error('HTTP '+response.status);
  return response.json();
}
async function refresh() {
  if(loading || $('decision').open) return;
  loading=true;
  $('refresh').disabled=true;
  try {
    const [info,data,map]=await Promise.all([get('/'),get(api),get('/api/v1/topology')]);
    config=info;
    items=data.incidents.sort((a,b)=>b.created_at.localeCompare(a.created_at));
    topology=map;
    $('error').hidden=true;
    $('sync').classList.remove('offline');
    $('sync').textContent=when(Date.now())+' 同步';
    render();
  } catch {
    $('sync').classList.add('offline');
    $('sync').textContent='同步失败';
    $('error').textContent='无法读取最新数据，请检查服务后刷新。';
    $('error').hidden=false;
  } finally {
    loading=false;
    $('refresh').disabled=false;
  }
}
$('approval').onsubmit=async event=>{
  event.preventDefault();
  if(sending) return;
  if(!$('reason').value.trim()) {
    $('feedback').textContent='请填写审批理由';
    $('feedback').hidden=false;
    return;
  }
  const {id,digest,approved}=decision;
  sending=true;
  $('confirm').disabled=$('cancel').disabled=true;
  $('feedback').hidden=true;
  try {
    const request=fetch(api+'/'+encodeURIComponent(id)+'/approval',{
      method:'POST',headers:{'Content-Type':'application/json', Authorization:'Bearer '+$('secret').value},
      body:JSON.stringify({approved,digest,reason:$('reason').value.trim()}),signal:AbortSignal.timeout(30000)
    });
    $('secret').value='';
    const response=await request;
    if(!response.ok) {
      const msg={403:'审批口令错误',409:'方案已变化或已有决定，请关闭后刷新',503:'服务未配置审批口令'};
      $('feedback').textContent=msg[response.status] || '审批未完成，请核对输入。';
      $('feedback').hidden=false;
      return;
    }
    $('decision').close();
    tab='audit';selected=id;go('cases');await refresh();
  } catch {
    $('feedback').textContent='提交结果未知，请先刷新确认事件状态。';
    $('feedback').hidden=false;
  } finally {
    sending=false;
    $('secret').value='';
    $('confirm').disabled=$('cancel').disabled=false;
  }
};
$('decision').oncancel=e=>{if(sending)e.preventDefault()};
$('decision').onclose=()=>{$('approval').reset();decision=null};
$('cancel').onclick=()=>$('decision').close();
$('refresh').onclick=refresh;
$('query').oninput=renderList;
$('status').onchange=renderList;
$('focus').onchange=e=>{focused=e.target.value;renderGraph()};
for(const b of document.querySelectorAll('nav button')) b.onclick=()=>go(b.dataset.page);
for(const [id,label] of Object.entries(names)) $('status').append(new Option(label,id));
refresh();
setInterval(()=>{if(!document.hidden && !document.activeElement.matches('input,select,textarea'))refresh()},15000);
