'use strict';
window.StudyAgent=(()=>{
  let turns=[],imports=[],loaded=false,loading=false,busy=false,configured=false,consent=false,epoch=0,localOnly=false;
  const escape=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const q=s=>document.querySelector(s);
  function reset(){epoch++;turns=[];imports=[];loaded=false;loading=false;busy=false;configured=false;consent=false;localOnly=false;}
  function status(){return localOnly?'本轮本地版 · 智能体未启用':busy?'正在处理…':!loaded?'读取配置中':configured?'火山方舟 · 日历工具':'尚未配置模型';}
  function card(turn){
    const p=turn.proposal;if(!p)return '';
    const label={create:'新增',update:'修改',delete:'删除'}[p.action]||'日程';
    const event=p.after||p.before;
    const pending=['pending','blocked'].includes(turn.status),expired=Date.now()/1000>=turn.expires_at;
    const before=p.action==='update'?`<p>原安排：${escape(p.before.date)} ${escape(p.before.start)}—${escape(p.before.end)} ${escape(p.before.name)}</p>`:'';
    return `<div class="plan-card agent-card"><div class="plan-card-top"><h3>${label}：${escape(event.name)}</h3><span class="pill">${pending?(expired?'已过期':'等待确认'):escape(turn.status==='confirmed'?'已执行':turn.status==='cancelled'?'已取消':turn.status)}</span></div>${before}<div class="plan-time"><span>${escape(event.date)}</span><strong>${escape(event.start)}—${escape(event.end)}</strong></div>${event.notes?`<p>备注：${escape(event.notes)}</p>`:''}<p class="agent-defaults">${(p.defaults||[]).map(escape).join('；')}。只影响本条个人日程。</p>${pending?`<div class="plan-actions"><button class="button primary" data-agent-confirm="${escape(turn.request_id)}" ${turn.status!=='pending'||busy||expired?'disabled':''}>确认${label}</button><button class="button secondary" data-agent-revise="${escape(turn.request_id)}" ${busy?'disabled':''}>修改方案</button><button class="text-button" data-agent-cancel="${escape(turn.request_id)}" ${busy?'disabled':''}>取消</button></div>`:''}</div>`;
  }
  function messagesHTML(){
    if(localOnly)return '<p class="inline-info">本机未启用方舟日程对话；课表附件仍会在本机解析。解析文件不会发送给模型，只有请求模型修改预览时才会另行征求同意。</p>'+imports.map(courseCard).join('')+'<button class="text-button" id="agent-reload" type="button">重新读取导入结果</button>';
    if(!loaded&&!turns.length)return '<p class="empty-note">正在读取你的智能体对话…</p>';
    const configuredNotice=!configured?'<p class="inline-info">尚未配置火山方舟。请在本机运行 configure-local-agent.cmd，填写已有模型 ID 和 API Key；不要把密钥发到聊天。手动日历和文件功能仍可使用。</p>':'';
    return configuredNotice+turns.map(turn=>`<div class="message user"><div class="user-bubble">${escape(turn.message)}</div></div><div class="message assistant"><div class="assistant-name">✳ 学序 · 日历助手</div><p style="white-space:pre-wrap">${escape(turn.reply||'正在调用模型解析，尚未写入日历…')}</p>${card(turn)}</div>`).join('')+imports.map(courseCard).join('')+'<button class="text-button" id="agent-reload" type="button">重新读取对话与处理结果</button>';
  }
  function courseCard(item){
    const report=item.report,plan=item.plan,terms=item.terms||[];
    const title=`课表导入：${escape(item.source_name||'聊天附件')}`;
    if(['cancelled','undone'].includes(item.status))return `<div class="message assistant"><div class="agent-course-card"><strong>${title}</strong><p>${item.status==='undone'?'已撤销本次导入。':'已取消，课程没有改变。'}</p></div></div>`;
    if(item.status==='committed')return `<div class="message assistant"><div class="agent-course-card"><strong>${title}</strong><p>已导入 ${item.result?.changed??0} 门，跳过 ${item.result?.skipped??0} 门。</p><button class="button secondary" data-course-undo="${escape(item.id)}">撤销本次导入</button></div></div>`;
    if(item.status==='planned'&&plan){
      return `<div class="message assistant"><section class="agent-course-card"><strong>${title} · 最终检查</strong><p>学期：${escape(plan.semester.name)}。将添加 ${plan.changes.length} 门，跳过 ${plan.skipped_lines.length} 门。</p>${plan.changes.map(x=>`<p>${escape(x.course.name)} · ${escape(['日','一','二','三','四','五','六'][x.course.day])} ${escape(x.course.start)}–${escape(x.course.end)} · 第${x.course.from}–${x.course.to}周</p>`).join('')}${plan.requires_replacement_confirmation?'<label class="file-check"><input type="checkbox" data-course-replace-confirm>我已看过并确认替换列出的原课程</label>':''}${plan.event_conflicts.length?`<div class="file-conflict">${plan.event_conflicts.map(e=>`<p>${escape(e.date)} ${escape(e.name)} 与 ${escape(e.course)} 时间重叠</p>`).join('')}</div><label class="file-check"><input type="checkbox" data-course-event-confirm>我已看到这些日程冲突</label>`:''}<p>只有点击“确认导入”才会保存。</p><button class="button primary" data-course-confirm="${escape(item.id)}">确认导入</button><button class="button secondary" data-course-cancel="${escape(item.id)}">取消导入</button></section></div>`;
    }
    if(item.status==='preview'&&report){
      return `<div class="message assistant"><section class="agent-course-card"><strong>${title} · 本地解析预览</strong><p>目标学期：${escape(report.semester.name)}。当前有 ${report.rows.length} 行；确认前不会改动课程。</p>${report.rows.map(row=>`<article class="import-row"><strong>第 ${row.line} 行 · ${escape(row.course.name||'未识别课程')}</strong><p>${row.course.day==null?'星期未识别':('周'+['日','一','二','三','四','五','六'][row.course.day])} · ${escape(row.course.start||'缺开始时间')}—${escape(row.course.end||'缺结束时间')} · ${row.course.from==null?'教学周待确认':`第${row.course.from}–${row.course.to}周`} ${row.course.parity==='odd'?'单周':row.course.parity==='even'?'双周':row.course.parity==='all'?'每周':'单双周待确认'}</p>${row.course.teacher?`<p>教师：${escape(row.course.teacher)}</p>`:''}${row.course.room?`<p>教室：${escape(row.course.room)}</p>`:''}${(row.errors||[]).map(e=>`<p class="file-conflict">需要补充：${escape(e)}</p>`).join('')}${(row.uncertain||[]).map(e=>`<p class="file-conflict">请确认：${escape(e)}</p>`).join('')}${(row.conflicts||[]).map(c=>`<p class="file-conflict">${escape(c.reason)}：${escape(c.course.name)}</p>`).join('')}${row.default_action==='duplicate'?'<p>与已有课程完全重复，将跳过。</p>':!row.errors.length?`<label class="field">处理方式<select data-course-choice="${row.line}"><option value="${row.default_action}">${row.default_action==='add'?'保留原课并新增':'默认跳过冲突课程'}</option><option value="skip">跳过此行</option>${(row.conflicts||[]).some(c=>!c.source_line)?'<option value="replace">替换冲突的已有课程</option>':''}</select></label>`:''}</article>`).join('')}${report.has_errors?'<p class="file-conflict">存在未解决字段，不能部分导入。请在聊天中明确课程行和修改内容。</p>':''}<p>${localOnly?'当前离线入口未启用方舟，不能在聊天中修改预览；你仍可取消导入并在课程表页面手动编辑。':'自然语言修改预览前会再次询问；只发送解析出的课程字段和你的修改指令，不发送原文件，可能使用方舟 API 额度。'}</p><button class="button primary" data-course-plan="${escape(item.id)}" ${report.has_errors?'disabled':''}>检查最终变更</button><button class="button secondary" data-course-cancel="${escape(item.id)}">取消导入</button></section></div>`;
    }
    if(item.status==='uploaded'||item.status==='needs_info'){
      const opts=item.terms?.semesters||[],selected=item.options?.semester_id||item.terms?.current_id;
      const choices=opts.filter(t=>t.semester?.name&&t.semester?.start).map(t=>`<option value="${escape(t.id)}" ${t.id===selected?'selected':''}>${escape(t.semester.name)} · ${escape(t.semester.start)}</option>`).join('');
      const periodText=(item.options?.period_times||[]).map(p=>`第${p.period}节 ${p.start}-${p.end}`).join('\n');
      return `<div class="message assistant"><section class="agent-course-card"><strong>${title}</strong><p>已在本机解析文件结构和文字，没有把原文件发送给模型或保存到文件库。格式：${escape(item.format||'课表')}。请选学期并检查缺失信息。</p>${item.options?.needs_info?`<p class="file-conflict">${escape(item.options.needs_info)}</p>`:''}${choices?`<label class="field">导入到学期<select data-course-term="${escape(item.id)}">${choices}</select></label>`:'<p class="file-conflict">没有找到首周日期已设置的学期。请先到个人中心 → 学期设置完成设置，再上传课表。</p>'}<label class="field">若只有节次，请粘贴学校作息时间表（例：第1节 08:00-08:45；第2节 08:55-09:40）<textarea rows="3" data-period-map="${escape(item.id)}" placeholder="只在课表缺具体时间时填写">${escape(periodText)}</textarea></label><label class="file-check"><input type="checkbox" data-all-weeks="${escape(item.id)}" ${item.options?.all_weeks?'checked':''}>源文件未写教学周的课程，按整个学期每周上课</label><p class="inline-info">按节次生成时间、或按全学期每周处理缺失周次，必须由你明确提供/勾选，系统不会猜。</p><button class="button primary" data-course-preview="${escape(item.id)}" ${choices?'':'disabled'}>生成课程预览</button><button class="button secondary" data-course-cancel="${escape(item.id)}">取消</button></section></div>`;
    }
    return `<div class="message assistant"><section class="agent-course-card"><strong>${title}</strong><p>${escape(item.error||'导入已结束；可重新上传文件。')}</p></section></div>`;
  }
  async function load(){
    if(loading)return;loading=true;
    const turn=epoch;
    try{const [result,courseResult]=await Promise.all([Account.request('/api/agent/history'),Account.request('/api/agent/courses/history')]);if(turn!==epoch)return;turns=result.turns;configured=result.model_configured;localOnly=result.local_only===true;imports=courseResult.imports||[];loaded=true;}
    catch(error){if(turn!==epoch||error.staleAccount)return;loaded=true;toast('对话读取失败：'+error.message);}
    finally{if(turn===epoch){loading=false;render();}}
  }
  function upsert(value){const i=turns.findIndex(t=>t.request_id===value.request_id);if(i<0)turns.push(value);else turns[i]=value;}
  async function send(text){
    if(/\u6bcf(?:\u5929|\u65e5|\u5468)/.test(text)){
      await StudyTasks.fromText(text);
      return;
    }
    if(localOnly){toast('本轮本地版未启用智能体，请使用手动日历');return;}
    text=text.trim();if(!text||busy)return;
    if(previewMode){toast('静态预览不能调用模型，请启动后端并登录');return;}
    const coursePreview=[...imports].reverse().find(x=>x.status==='preview');
    const courseNames=coursePreview?.report?.rows?.map(x=>x.course?.name).filter(x=>typeof x==='string'&&x.length>=2)||[];
    const courseContext=/(?:课表|课程|这门课|第\s*[一二三四五六七八九十\d]+\s*[行门]|教学周|单双周|节次|作息|教师|老师|教室)/.test(text)||courseNames.some(name=>text.includes(name));
    const courseRevision=courseContext&&/(?:改|修改|调整|更正|纠正|替换|应为|应该|应当|移到|变更|写成)/.test(text);
    if(coursePreview&&/(?:导入.{0,4}课表|课表.{0,4}导入|确认导入)/.test(text)){toast('已解析的课表在下方预览卡片中；请检查后点击“检查最终变更”，确认卡片后才会写入。');return;}
    if(coursePreview&&courseRevision){
      if(!confirm('为修改课程预览，将当前整份预览的课程名称、星期、时间、教学周、单双周、教师、教室文字和这条修改指令发送给火山方舟；不发送内部编号、原文件、图片、公式或附件字节。可能消耗 API 额度。是否继续？'))return;
      busy=true;render();try{const result=await Account.request('/api/agent/courses/revise',{id:coursePreview.id,instruction:text,consent:true});const i=imports.findIndex(x=>x.id===result.id);if(i>=0)imports[i]={...imports[i],...result,status:result.status};await loadImports();toast('已按要求更新预览，请检查所有课程后再确认导入。');}
      catch(error){toast('修改预览失败：'+error.message+'；课程尚未导入。');}finally{busy=false;render();}return;
    }
    if(!consent){
      consent=confirm('将本次指令、必要的上轮澄清和最多100条个人日程的名称/日期/时间发送给你配置的火山方舟。不会发送密码、API密钥、文件或个人资料；调用可能按你的服务计费。是否继续？');
      if(!consent)return;
    }
    const latest=turns[turns.length-1];
    const parent=latest&&['clarify','pending','blocked'].includes(latest.status)?latest:null;
    const id=uid(),body={request_id:id,message:text,consent:true,...(parent?{clarification_for:parent.request_id}:{})};
    const turn=epoch;busy=true;
    if(parent)parent.status='superseded';
    upsert({request_id:id,message:text,status:'generating',reply:'正在调用火山方舟解析，确认前不会写入日历。'});render();
    try{const result=await Account.request('/api/agent/chat',body);if(turn!==epoch)return;upsert(result);loaded=true;}
    catch(error){if(turn!==epoch||error.staleAccount)return;upsert({request_id:id,message:text,status:'failed',reply:error.message+' 可点击重新读取结果；不会自动重复调用。'});}
    finally{if(turn===epoch){busy=false;render();}}
  }
  async function loadImports(){const result=await Account.request('/api/agent/courses/history');imports=result.imports||[];}
  async function uploadCourseFile(file){
    if(busy||!file)return;
    if(!/\.(csv|xlsx|xls|pdf|jpe?g|png|webp)$/i.test(file.name)){toast('支持 CSV、Excel .xlsx/.xls、文字型/扫描 PDF，以及 JPG/JPEG、PNG、WebP 图片；图片识别需本机 Windows OCR。');return;}
    if(!file.size||file.size>5000000){toast('课表文件需大于 0 且不超过 5 MB。');return;}
    busy=true;render();try{const result=await Account.request('/api/agent/courses/upload',file,'POST');const item={...result.import,terms:result.terms,format:result.format,layout:result.layout};const i=imports.findIndex(x=>x.id===item.id);if(i<0)imports.push(item);else imports[i]={...imports[i],...item};await loadImports();const loadedItem=imports.find(x=>x.id===item.id);if(loadedItem){loadedItem.terms=result.terms;loadedItem.format=result.format;loadedItem.layout=result.layout;}toast(result.duplicate_upload?'这份文件已有未完成的导入流程，已恢复原预览。':'已在本机读取课表，请核对补充问题和预览。');}
    catch(error){toast('课表读取失败：'+error.message+'；没有课程写入。');}finally{busy=false;render();}
  }
  function parsePeriodMap(text){const out=[];for(const match of text.matchAll(/(?:第\s*)?(\d{1,2})\s*节?\s*[:：]?\s*(\d{1,2}:\d{2})\s*[-~—至到]\s*(\d{1,2}:\d{2})/g))out.push({period:Number(match[1]),start:match[2],end:match[3]});return out;}
  async function previewCourse(id){const item=imports.find(x=>x.id===id);const term=document.querySelector(`[data-course-term="${id}"]`)?.value;const period_times=parsePeriodMap(document.querySelector(`[data-period-map="${id}"]`)?.value||'');const all_weeks=!!document.querySelector(`[data-all-weeks="${id}"]`)?.checked;busy=true;render();try{const result=await Account.request('/api/agent/courses/preview',{id,semester_id:term,period_times,all_weeks});await loadImports();const current=imports.find(x=>x.id===id);if(current)Object.assign(current,result,{status:result.status==='needs_info'?'uploaded':result.status,questions:result.questions});if(result.status==='needs_info')toast(result.questions.join(' '));else toast('预览已生成；检查错误、重复、冲突后再决定。');}catch(error){toast('无法生成预览：'+error.message+'；课程没有写入。');}finally{busy=false;render();}}
  async function planCourse(id){const choices={};document.querySelectorAll(`[data-course-choice]`).forEach(select=>{const line=select.dataset.courseChoice;const row=imports.find(x=>x.id===id)?.report?.rows.find(x=>String(x.line)===line);choices[line]={action:select.value};if(select.value==='replace')choices[line].replace_ids=(row?.conflicts||[]).filter(c=>!c.source_line).map(c=>c.course.id);});busy=true;render();try{const result=await Account.request('/api/agent/courses/plan',{id,choices});await loadImports();const item=imports.find(x=>x.id===id);if(item)Object.assign(item,result,{status:'planned'});toast('最终变更预览已生成，尚未写入课程。');}catch(error){toast('最终检查失败：'+error.message+'；课程没有写入。');}finally{busy=false;render();}}
  async function confirmCourse(id){const replace=!!document.querySelector('[data-course-replace-confirm]')?.checked;const events=!!document.querySelector('[data-course-event-confirm]')?.checked;const item=imports.find(x=>x.id===id);if(item?.plan?.requires_replacement_confirmation&&!replace){toast('请先单独勾选确认替换课程。');return;}if(item?.plan?.event_conflicts?.length&&!events){toast('请先确认已看到受影响的个人日程。');return;}if(!confirm('确认把预览中的全部课程变更保存到所选学期？'))return;busy=true;render();try{await Account.request('/api/agent/courses/confirm',{id,confirm:true,confirm_replace:replace,confirm_event_conflicts:events});await loadImports();await StudyFiles.refreshState();await StudyFiles.loadTerms();toast('课程表已导入。');}catch(error){toast('导入失败：'+error.message+'；如果结果不确定，请重新读取确认状态。');}finally{busy=false;render();}}
  async function cancelCourse(id){if(!confirm('取消本次导入？课程不会改变。'))return;try{await Account.request('/api/agent/courses/'+id+'/cancel',{});await loadImports();render();}catch(error){toast(error.message);}}
  async function undoCourse(id){if(!confirm('撤销本次课程导入？仅当导入后这份课表没有其他修改时才能自动恢复。'))return;try{await Account.request('/api/agent/courses/'+id+'/undo',{});await loadImports();await StudyFiles.refreshState();await StudyFiles.loadTerms();render();toast('本次导入已撤销。');}catch(error){toast('无法安全撤销：'+error.message);}}
  async function confirmTurn(id){
    if(busy)return;busy=true;const turn=epoch;render();
    try{
      const result=await Account.request('/api/agent/confirm',{request_id:id,confirm:true});
      if(turn!==epoch)return;
      state=result.state;lastSaved=structuredClone(state);
      const old=turns.find(t=>t.request_id===id);if(old){old.status='confirmed';old.reply=result.result.message;}
      const event=old?.proposal?.after||old?.proposal?.before;
      if(event){selectedDate=event.date;calendarMonth=parseDate(selectedDate);}
      q('#storage-status').textContent='已保存 · 当前账号';toast(result.replayed?'此前已执行，已读取实际日历':result.result.message);
    } catch(error){
      if(turn!==epoch||error.staleAccount)return;
      toast('未确认成功：'+error.message);
      if(error.uncertainWrite){try{state=await Account.request('/api/state');lastSaved=structuredClone(state);await load()}catch{}}
    } finally{if(turn===epoch){busy=false;render();}}
  }
  async function cancelTurn(id){
    if(busy)return;busy=true;const turn=epoch;
    try{const value=await Account.request('/api/agent/cancel',{request_id:id});if(turn===epoch)upsert(value);}
    catch(error){if(turn===epoch)toast(error.message);}
    finally{if(turn===epoch){busy=false;render();}}
  }
  async function newChat(){
    if(busy||!confirm('开始新对话？未确认提案会取消，已经保存的日程保留。'))return;
    try{await Account.request('/api/agent/reset',{});turns=[];loaded=true;render();}catch(error){toast(error.message);}
  }
  function bind(){
    if(!loaded&&!busy&&!previewMode)load();
    const form=q('#chat-form');if(form){form.onsubmit=e=>{e.preventDefault();send(q('#chat-input').value)};form.querySelector('[type=submit]').disabled=busy;q('#chat-input').disabled=busy;}
    q('#new-chat').onclick=newChat;
    q('#agent-reload')?.addEventListener('click',load);
    q('#agent-attach')?.addEventListener('click',()=>q('#agent-course-file')?.click());
    q('#agent-course-file')?.addEventListener('change',event=>{const file=event.target.files?.[0];event.target.value='';if(file)uploadCourseFile(file);});
    document.querySelectorAll('[data-course-preview]').forEach(b=>b.onclick=()=>previewCourse(b.dataset.coursePreview));
    document.querySelectorAll('[data-course-plan]').forEach(b=>b.onclick=()=>planCourse(b.dataset.coursePlan));
    document.querySelectorAll('[data-course-confirm]').forEach(b=>b.onclick=()=>confirmCourse(b.dataset.courseConfirm));
    document.querySelectorAll('[data-course-cancel]').forEach(b=>b.onclick=()=>cancelCourse(b.dataset.courseCancel));
    document.querySelectorAll('[data-course-undo]').forEach(b=>b.onclick=()=>undoCourse(b.dataset.courseUndo));
    document.querySelectorAll('[data-agent-confirm]').forEach(b=>b.onclick=()=>confirmTurn(b.dataset.agentConfirm));
    document.querySelectorAll('[data-agent-cancel]').forEach(b=>b.onclick=()=>cancelTurn(b.dataset.agentCancel));
    document.querySelectorAll('[data-agent-revise]').forEach(b=>b.onclick=()=>{q('#chat-input').value='请修改上一个方案：';q('#chat-input').focus();});
  }
  return {reset,status,messagesHTML,send,bind,newChat};
})();
