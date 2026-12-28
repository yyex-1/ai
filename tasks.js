'use strict';
window.StudyTasks=(()=>{
  const e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const q=s=>document.querySelector(s);
  let data=null,busy=false,epoch=0,loadedAt=0,formDraft=null,parseNote='';
  const status={pending:'待安排',scheduled:'已安排',done:'已完成',cancelled:'已取消'};
  function reset(){epoch++;data=null;busy=false;loadedAt=0;formDraft=null;parseNote='';}
  function field(label,name,value,type='text',attrs=''){return `<label class="field">${label}<input type="${type}" name="${name}" value="${e(value)}" ${attrs}></label>`;}
  function form(){
    const d=formDraft||{title:'',frequency:'weekly',weekdays:[1,3,5],start_date:(data?.now||'').slice(0,10),duration:30,priority:3};
    return `<form id="task-form" class="task-form"><div class="form-grid">${field('任务名称','title',d.title,'text','required maxlength="100"')}
    <label class="field">重复规则<select name="frequency">${[['','请选择重复规则'],['weekly','每周指定星期'],['daily','每天'],['once','单次待办']].map(([v,t])=>`<option value="${v}" ${d.frequency===v?'selected':''}>${t}</option>`).join('')}</select></label>
    ${field('开始日期','start_date',d.start_date,'date','required')}${field('结束日期（可留空）','end_date',d.end_date||'','date')}
    ${field('或重复次数（可留空）','count',d.count||'','number','min="1" max="370"')}
    ${field('每次时长（分钟）','duration',d.duration??'','number','required min="5" max="720"')}
    ${field('优先级（5最高）','priority',d.priority||3,'number','required min="1" max="5"')}
    ${field('固定开始时间（可留空）','start_time',d.start_time||'','time')}
    ${field('当次截止时间','deadline_time',d.deadline_time||'23:59','time','required')}
    ${field('单次待办的截止日期（重复任务留空）','deadline_date',d.deadline_date||'','date')}
    ${field('提前提醒分钟（留空不提醒）','reminder',d.reminder??'','number','min="0" max="10080"')}</div>
    <fieldset class="task-weekdays"><legend>每周的星期（每天或单次时忽略）</legend>${[1,2,3,4,5,6,7].map((v,i)=>`<label><input type="checkbox" name="weekday" value="${v}" ${d.weekdays?.includes(v)?'checked':''}>周${'一二三四五六日'[i]}</label>`).join('')}</fieldset>
    <p class="hint">未填结束日期和次数时，首次只生成28天；可在临近时预览扩展。任务与日程关联，不会另建一份互不关联的日历。固定时间也须满足学习偏好。</p>
    <div class="task-actions"><button class="button secondary" type="submit" name="strategy" value="tasks">预览：只保存任务</button><button class="button primary" type="submit" name="strategy" value="schedule">预览：同时采用排程</button></div></form>`;
  }
  function preview(p){
    if(!p||p.status!=='pending')return '';
    return `<section class="white-card task-preview" aria-label="任务变更预览"><h2>${e(p.description)} · 等待确认</h2><p>${e(p.timezone)} · 预览有效期30分钟</p><p>${e(p.impact||'')}</p>
    ${p.rule?`<p><strong>${e(p.rule.title)}</strong> · ${e({daily:'每天',weekly:'每周 '+p.rule.weekdays.map(x=>'一二三四五六日'[x-1]).join('、'),once:'单次'}[p.rule.frequency])} · ${e(p.rule.start_date)} 至 ${e(p.rule.end_date|| (p.rule.count?'共'+p.rule.count+'次':'不设结束日期，滚动28天'))} · 每次${p.rule.duration}分钟 · 本次生成${p.estimated_count}次${p.rule.deadline_date?' · 截止'+e(p.rule.deadline_date)+' '+e(p.rule.deadline_time):''}</p>`:''}
    ${p.affected_count?`<p>影响${p.affected_count}次：${p.affected_dates.map(e).join('、')}；范围：${p.scope==='one'?'仅本次':'本次及以后'}</p>`:''}
    <p>保留 ${p.kept} 条已有日程，变更 ${p.changes.length} 条；未安排 ${p.unscheduled.length} 次。</p>
    <div class="task-change-list">${p.changes.map(c=>`<article><strong>${e((c.after||c.before).name)}</strong>${c.before?`<p>原：${e(c.before.date)} ${e(c.before.start)}—${e(c.before.end)}${c.before.done?' · 已完成':''}</p>`:''}${c.after?`<p>新：${e(c.after.date)} ${e(c.after.start)}—${e(c.after.end)}${c.after.done?' · 已完成':''}</p>`:'<p>移出日历，释放空位。</p>'}<small>${e(c.reason)}</small></article>`).join('')}</div>
    ${p.unscheduled.length?`<div class="task-warning"><strong>未安排任务仍保存为待完成，截止日期不变</strong>${p.unscheduled.map(x=>`<p>${e(x.title)} · ${e(x.date)}：${e(x.reason)}</p>`).join('')}</div>`:''}
    ${p.dates?.length?`<details><summary>发生日期（${p.dates.length}次）</summary><p>${p.dates.map(e).join('、')}</p></details>`:''}
    <div class="task-actions"><button class="button primary" data-task-confirm="${e(p.id)}">明确确认并保存</button><button class="button secondary" data-task-cancel="${e(p.id)}">取消，不改变任务或日历</button></div><p class="hint">修正表单并重新生成预览后，旧方案将失效。请先看清全部影响，删除也只在此处确认后执行。</p></section>`;
  }
  function itemHTML(item){
    return `<article class="task-item" data-item-id="${e(item.id)}"><div><strong>${e(item.title)}</strong><span class="pill">${e(status[item.status])}</span><p>${e(item.date)} · ${item.duration}分钟 · 优先级${item.priority} · 截止${e(item.deadline.replace('T',' '))}</p><p>${item.scheduled?'日历：'+e(item.scheduled.date)+' '+e(item.scheduled.start)+'—'+e(item.scheduled.end):'尚无日历时段'}</p></div>
    ${!['done','cancelled'].includes(item.status)?`<div class="task-actions"><button class="text-button" data-task-edit="${e(item.id)}">修改/取消本次或后续</button><button class="text-button" data-task-done="${e(item.id)}">完成本次（预览）</button></div>`:''}</article>`;
  }
  function html(){
    const p=data?.plans?.find(x=>x.status==='pending');
    return `<div class="tasks-page"><header class="white-card"><h1>任务与排程</h1><p>先记录待完成任务，再安排到日历；每次任务独立完成、取消和提醒。所有变更先预览，确认后才保存。</p><p>${e(data?.timezone||'正在读取本机时间…')}</p><p class="hint">本机规则排程，不调用AI；保留所有已有日程（包括锁定、已完成和过去日程），优先使用空闲时段。本版不自动移动其他任务或个人日程。</p><button class="text-button" id="tasks-reload">重新读取任务与日历</button></header>
    <div role="status" id="tasks-status">${busy?'处理中…':parseNote?e(parseNote):''}</div>
    ${preview(p)}
    <div class="tasks-columns"><section class="white-card"><h2>创建任务 / 重复任务</h2><form id="task-parse"><label class="field">本机自然语言识别<textarea id="task-language" maxlength="500" placeholder="从下周开始，每周一三五复习英语半小时，持续四周" required></textarea></label><button class="button secondary">识别并填写下方表单</button></form><p class="hint">信息不足会集中提示；识别只填写表单，不保存任务。可直接修改表单。</p>${form()}</section>
    <section class="white-card"><h2>待完成与已安排</h2><p>按学习偏好、课程、现有安排、休息、时长、截止和优先级排程；不够用时列出原因，未安排的保留待办。</p><button class="button primary" id="task-schedule">预览待完成任务的排程</button>
    <label class="field">筛选发生日期（留空显示最近150次）<input id="task-filter" type="date"></label><div id="task-items">${(data?.items||[]).slice().sort((a,b)=>a.date.localeCompare(b.date)).slice(0,150).map(itemHTML).join('')||'<p class="empty-note">还没有任务。</p>'}</div>
    <h3>重复规则</h3>${(data?.tasks||[]).map(t=>`<div class="task-rule"><strong>${e(t.title)}</strong><p>生成至 ${e(t.generated_until)}${t.stop_after?' · 规则停止于 '+e(t.stop_after):''}</p>${t.rolling&&!t.stop_after?`<button class="text-button" data-task-extend="${e(t.id)}">预览扩展后续28天</button>`:''}</div>`).join('')}
    <h3>最近操作</h3><p class="hint">仅在之后没有业务修改时允许安全撤销；先生成撤销预览，再明确确认。为保护后续编辑，无法撤销时请手动调整。</p>
    ${(data?.plans||[]).filter(x=>x.status==='confirmed'&&!x.undo_of).map(p=>`<p>${e(p.description)} · ${e(p.created)} <button class="text-button" data-task-undo="${e(p.id)}">预览安全撤销</button></p>`).join('')||'<p>暂无已确认操作。</p>'}</section></div></div>`;
  }
  function remember(){
    const f=q('#task-form');if(!f||!data)return;
    const d=Object.fromEntries(new FormData(f));
    d.weekdays=[...f.querySelectorAll('[name=weekday]:checked')].map(x=>Number(x.value));
    for(const k of ['duration','priority'])d[k]=Number(d[k]);
    d.count=d.count?Number(d.count):null;d.reminder=d.reminder===''?null:Number(d.reminder);
    formDraft=d;return d;
  }
  function invalidate(){
    const plans=(data?.plans||[]).filter(p=>p.status==='pending');
    for(const p of plans){
      p.status='superseded';
      const b=q('[data-task-confirm]');if(b)b.disabled=true;
      const panel=q('.task-preview');if(panel&&!panel.querySelector('.task-invalidated')){
        const note=document.createElement('p');note.className='task-invalidated task-warning';note.textContent='表单已修改，旧方案失效；请重新生成预览。';panel.append(note);
      }
      const token=epoch;
      Account.request('/api/tasks/cancel',{id:p.id}).catch(error=>{if(token===epoch&&!error.staleAccount)toast('旧预览撤销结果未确认，请重新读取并生成新预览。');});
    }
  }
  async function run(action,message){
    if(busy||previewMode)return;
    remember();const token=epoch,owner=Account.currentUser?.id;
    busy=true;render();
    try{
      const value=await action();
      if(token!==epoch||owner!==Account.currentUser?.id||Account.isAuthScreen)return;
      const nextData=await Account.request('/api/tasks');
      const fresh=await Account.request('/api/state');
      if(token!==epoch||owner!==Account.currentUser?.id||Account.isAuthScreen)return;
      data=nextData;state=fresh;lastSaved=structuredClone(fresh);loadedAt=Date.now();
      if(message)toast(message);return value;
    }catch(error){if(token===epoch)loadedAt=Date.now();if(token===epoch&&!error.staleAccount)toast('任务操作未完成：'+error.message+'；请重新读取实际状态，不会自动重试写入。');}
    finally{if(token===epoch){busy=false;render();}}
  }
  async function edit(id,done=false){
    const item=data.items.find(x=>x.id===id);if(!item)return;
    if(done){await run(()=>Account.request('/api/tasks/change-preview',{task_id:item.task_id,occurrence_date:item.date,scope:'one',action:'complete'}),'完成预览已生成，确认前未改变。');return;}
    const dialog=q('#dialog'),body=q('#dialog-body');
    q('#dialog-title').textContent='任务范围变更';
    body.innerHTML=`<p>${e(item.title)} · 本次 ${e(item.date)}。所有改动先预览。</p><div class="form-grid"><label class="field">影响范围<select name="scope"><option value="one">仅本次</option><option value="future">本次及以后（包括后续滚动规则）</option></select></label>
    <label class="field">操作<select name="action"><option value="update">修改</option><option value="delete">取消任务及关联日程</option></select></label>
    ${field('名称','title',item.title,'text','required')}${field('时长（分钟）','duration',item.duration,'number','required min="5" max="720"')}
    ${field('固定开始时间（可留空）','start_time',item.start_time||'','time')}
    ${field('当次截止时间','deadline_time',item.deadline.slice(11),'time','required')}
    ${field('优先级','priority',item.priority,'number','min="1" max="5" required')}
    ${field('提前提醒（留空关闭）','reminder',item.reminder??'','number','min="0" max="10080"')}</div>
    <label class="field">关联日历的处理<select name="strategy"><option value="tasks">只执行任务变更（保持原时段）</option><option value="schedule">同时采用所选次数的计划调整</option></select></label><p class="hint">修改已安排任务的时间或时长时必须允许调整其关联日程；其余任务不会移动。无法全部安排则拒绝整批变更。</p>`;
    q('#dialog-form').onsubmit=async event=>{
      event.preventDefault();const f=Object.fromEntries(new FormData(event.target));
      const patch={title:f.title,duration:Number(f.duration),priority:Number(f.priority),start_time:f.start_time||null,deadline_time:f.deadline_time,reminder:f.reminder===''?null:Number(f.reminder)};
      dialog.close();
      await run(()=>Account.request('/api/tasks/change-preview',{task_id:item.task_id,occurrence_date:item.date,scope:f.scope,action:f.action,strategy:f.strategy,patch:f.action==='update'?patch:{}}),'范围变更预览已生成，请检查后确认。');
    };
    q('#dialog-close').onclick=q('#dialog-cancel').onclick=()=>dialog.close();
    dialog.showModal();
  }
  function bind(){
    if(!data&&!busy&&!previewMode&&!loadedAt){run(()=>Promise.resolve(),'');return;}
    q('#tasks-reload').onclick=()=>run(()=>Promise.resolve(),'已读取当前账号的实际数据');
    q('#task-form').oninput=()=>{remember();invalidate();};
    q('#task-form').onsubmit=event=>{event.preventDefault();const d=remember();run(()=>Account.request('/api/tasks/preview',{...d,strategy:event.submitter?.value||'tasks'}),'预览已生成，尚未保存。');};
    q('#task-parse').onsubmit=async event=>{
      event.preventDefault();invalidate();const text=q('#task-language').value;let result;
      await run(async()=>{result=await Account.request('/api/tasks/parse',{message:text});formDraft={...result.task,start_date:result.task.start_date||''};parseNote=result.questions?.length?'需要补充：'+result.questions.join(' '):'已在本机识别，请检查表单、选择仅任务或同时排程。';},'');
    };
    q('#task-schedule').onclick=()=>run(()=>Account.request('/api/schedule/preview',{}),'排程预览已生成，尚未保存。');
    q('#task-filter').oninput=event=>{q('#task-items').innerHTML=(data.items||[]).filter(x=>!event.target.value||x.date===event.target.value).sort((a,b)=>a.date.localeCompare(b.date)).slice(0,150).map(itemHTML).join('')||'<p>该日期没有任务。</p>';bindItems();};
    document.querySelectorAll('[data-task-confirm]').forEach(b=>b.onclick=()=>run(()=>Account.request('/api/tasks/confirm',{id:b.dataset.taskConfirm,confirm:true}),'已整批保存；日历与任务已经关联。'));
    document.querySelectorAll('[data-task-cancel]').forEach(b=>b.onclick=()=>run(()=>Account.request('/api/tasks/cancel',{id:b.dataset.taskCancel}),'已取消，任务和日历未变。'));
    document.querySelectorAll('[data-task-extend]').forEach(b=>b.onclick=()=>run(()=>Account.request('/api/tasks/extend-preview',{task_id:b.dataset.taskExtend}),'滚动扩展预览已生成。'));
    document.querySelectorAll('[data-task-undo]').forEach(b=>b.onclick=()=>run(()=>Account.request('/api/tasks/undo-preview',{id:b.dataset.taskUndo}),'安全撤销预览已生成，尚未执行。'));
    bindItems();
    if(busy)document.querySelectorAll('.tasks-page button,.tasks-page input,.tasks-page select,.tasks-page textarea').forEach(b=>b.disabled=true);
  }
  function bindItems(){
    document.querySelectorAll('[data-task-edit]').forEach(b=>b.onclick=()=>edit(b.dataset.taskEdit));
    document.querySelectorAll('[data-task-done]').forEach(b=>b.onclick=()=>edit(b.dataset.taskDone,true));
  }
  async function fromText(text){
    if(busy)return;
    await run(async()=>{
      const result=await Account.request('/api/tasks/parse',{message:text});
      formDraft={...result.task,start_date:result.task.start_date||''};
      parseNote=result.questions?.length?'需要补充：'+result.questions.join(' '):'已在本机识别，请检查后生成预览。';
      location.hash='tasks';
    },'');
  }
  window.addEventListener('hashchange',()=>{if(location.hash==='#tasks'){data=null;loadedAt=0;}});
  return {html,bind,reset,fromText};
})();
