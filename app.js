'use strict';
const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => [...r.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const dateKey = (d=new Date()) => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
const today = dateKey();
const parseDate = s => new Date(`${s}T12:00:00`);
const shiftDate = (s,n) => {const d=parseDate(s);d.setDate(d.getDate()+n);return dateKey(d)};
const mondayOf = date => shiftDate(date, -((parseDate(date).getDay()+6)%7));
const weekdays=['周日','周一','周二','周三','周四','周五','周六'];
const uid=()=>globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
const sampleCourses=[{id:'c1',name:'人工智能原理与应用',teacher:'刘老师',room:'教学楼 A-302',day:2,start:'09:00',end:'10:30',from:1,to:18,parity:'all'},{id:'c2',name:'高等数学',teacher:'张老师',room:'教学楼 B-201',day:1,start:'08:00',end:'09:30',from:1,to:18,parity:'all'},{id:'c3',name:'大学英语',teacher:'李老师',room:'外语楼 205',day:3,start:'10:00',end:'11:30',from:1,to:18,parity:'all'},{id:'c4',name:'管理学原理',teacher:'王老师',room:'教学楼 A-208',day:4,start:'14:00',end:'15:30',from:1,to:18,parity:'all'},{id:'c5',name:'线性代数',teacher:'陈老师',room:'教学楼 B-305',day:5,start:'09:00',end:'10:30',from:1,to:18,parity:'all'}];
function seed(){const d=new Date();const monday=new Date(d);monday.setDate(d.getDate()-((d.getDay()+6)%7)-14*7);return {profile:{nickname:'林同学',major:'经济学',grade:'2024 级',school:'示例大学',className:'经济学 2401 班',studentId:''},semester:{name:'2026—2027 学年 · 第一学期',start:dateKey(monday),weeks:20},preferences:{start:'18:00',end:'22:00',limit:4,session:60,rest:10},courses:sampleCourses,events:[{id:'e1',name:'高等数学 · 习题练习',date:today,start:'14:00',end:'15:00',type:'study',done:false},{id:'e2',name:'图书馆 · 小组讨论',date:today,start:'16:00',end:'17:00',type:'personal',done:false}],messages:[],draft:null};}
const previewMode = location.protocol === 'file:';
let state;
let lastSaved;
let saving = false;
let loadGeneration = 0;
let termWarning = '';
let selectedDate=today;let calendarMonth=parseDate(today);let calendarView='week';let profileTab='info';let toastTimer;
function toast(message){$('#toast').textContent=message;$('#toast').classList.add('visible');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.remove('visible'),3500)}

async function save() {
  if (saving) return false;
  const main = $('#main');
  const form = $('#dialog-form');
  const status = $('#storage-status');
  saving = true;
  status.textContent = '正在保存…';
  main.inert = true;
  form.inert = true;
  try {
    if (previewMode) {
      localStorage.setItem('study-sequence-v1', JSON.stringify(state));
    } else {
      const result = await Account.request('/api/state', state, 'PUT');
      state = result.state;
    }
    lastSaved = structuredClone(state);
    status.textContent = previewMode ? '网页预览 · 浏览器存储' : '已保存 · 当前账号';
    return true;
  } catch (error) {
    if (error.staleAccount) return false;
    if (Account.isAuthScreen && !previewMode) {
      state = undefined;
      Account.show('login');
      return false;
    }
    state = structuredClone(lastSaved);
    if (error.uncertainWrite) {
      try {
        state = await Account.request('/api/state');
        lastSaved = structuredClone(state);
        status.textContent = '已重新读取 · 请核对保存结果';
      } catch { status.textContent = '保存结果未确认 · 请刷新核对'; }
    } else status.textContent = '保存失败 · 请重试或刷新';
    render();
    toast((error.uncertainWrite?'保存结果待核对：':'未保存：') + error.message);
    return false;
  } finally {
    saving = false;
    main.inert = false;
    form.inert = false;
  }
}

async function initialize() {
  const turn = ++loadGeneration;
  const status = $('#storage-status');
  const main = $('#main');
  if (!previewMode && !await Account.ensure()) return;
  if (turn !== loadGeneration) return;
  termWarning = '';
  main.textContent = '正在读取你的日历和资料…';
  if (previewMode) {
    try { state = JSON.parse(localStorage.getItem('study-sequence-v1')); } catch {}
    if (!state?.profile || !Array.isArray(state.courses) || !Array.isArray(state.events)) state = seed();
    status.textContent = '网页预览 · 浏览器存储';
  } else {
    try {
      const loaded = await Account.request('/api/state');
      if (turn !== loadGeneration) return;
      state = loaded;
      status.textContent = '已读取日程 · 正在加载学期…';
    } catch (error) {
      if (error.staleAccount) return;
      if (error.status===401) { Account.show('login'); return; }
      status.textContent = '数据暂时无法读取';
      main.replaceChildren();
      const notice=document.createElement('p');notice.textContent='无法读取账号数据：'+error.message;
      const retry=document.createElement('button');retry.className='button secondary';retry.textContent='重新读取';retry.onclick=initialize;
      main.append(notice,retry);
      return;
    }
  }
  lastSaved = structuredClone(state);
  if (!previewMode) {
    try {
      const value=JSON.parse(sessionStorage.getItem('xuexu-calendar-view:'+Account.currentUser.id)||'null');
      if(value && /^\d{4}-\d{2}-\d{2}$/.test(value.date) && dateKey(parseDate(value.date))===value.date){selectedDate=value.date;calendarMonth=parseDate(value.date);}
      if(value && ['day','week','month'].includes(value.view))calendarView=value.view;
    } catch {}
  }
  render();
  if (!previewMode) {
    try {
      await StudyFiles.loadTerms();
      if(turn!==loadGeneration)return;
      status.textContent='已连接 · 当前账号';
    } catch(error) {
      if(turn!==loadGeneration||error.staleAccount)return;
      termWarning='历史学期暂时无法读取，当前学期和个人日程已显示。'+error.message;
      status.textContent='日程已读取 · 学期加载失败';
    }
    render();
  }
}
function weekNumber(date){if(!state.semester.start)return 0;return Math.floor((parseDate(date)-parseDate(state.semester.start))/(7*86400000))+1}
function courseEvents(date){const archived=StudyFiles.calendarCourses(date);if(archived!==null)return archived;const week=weekNumber(date);return state.courses.filter(c=>c.day===parseDate(date).getDay()&&week>=c.from&&week<=c.to&&(c.parity==='all'||(c.parity==='odd'?week%2===1:week%2===0))).map(c=>({...c,id:`course:${c.id}`,type:'course',date,done:false}))}
function eventsFor(date){return [...courseEvents(date),...state.events.filter(e=>e.date===date)].sort((a,b)=>a.start.localeCompare(b.start))}
function overlaps(a,b){return a.start<b.end&&b.start<a.end}
function conflictFor(event,excludeId){return eventsFor(event.date).find(e=>e.id!==excludeId&&!e.done&&overlaps(e,event))}
function render(){
  if (!state || (!previewMode && Account.isAuthScreen)) return;
  try { if(!previewMode)sessionStorage.setItem('xuexu-calendar-view:'+Account.currentUser.id,JSON.stringify({date:selectedDate,view:calendarView})); } catch {}
  const retainedTimelineScroll=$('.timeline-viewport')?.scrollTop ?? 100;
  let page=location.hash.slice(1)||'assistant';
  if(!['assistant','calendar','profile','tasks'].includes(page))page='assistant';
  $$('nav a').forEach(a=>{const active=a.dataset.page===page;a.classList.toggle('active',active);if(active)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')});
  $$('.small-avatar').forEach(a=>a.textContent=state.profile.nickname.slice(0,1)||'我');
  $('#main').innerHTML=page==='assistant'?assistantPage():page==='calendar'?calendarPage():page==='tasks'?StudyTasks.html():profilePage();
  if(termWarning){
    const warning=document.createElement('div');warning.className='data-warning';warning.setAttribute('role','status');
    const text=document.createElement('span');text.textContent=termWarning;
    const retry=document.createElement('button');retry.className='button secondary';retry.textContent='重试读取学期';
    retry.onclick=async()=>{retry.disabled=true;try{await StudyFiles.loadTerms();termWarning='';$('#storage-status').textContent='已连接 · 当前账号';render()}catch(error){text.textContent='历史学期仍无法读取：'+error.message;retry.disabled=false}};
    warning.append(text,retry);$('#main').prepend(warning);
  }
  bind(page);
  window.StudyReminders?.ensure();
  if(page==='profile'&&profileTab==='ai'){
    Account.request('/api/model/config').then(value=>{
      if(!(value.local_only||value.backend_only)||profileTab!=='ai')return;
      const panel=$('#profile-form');if(!panel)return;
      panel.querySelectorAll('input,button').forEach(element=>element.disabled=true);
      const key=panel.querySelector('[name=api_key]');if(key){key.removeAttribute('name');key.type='text';key.placeholder='密钥只由后端读取；此处不可填写';key.value='';}
      $('#model-config-state').textContent=value.backend_only?(value.message+' 缺配置时运行 configure-local-agent.cmd。'):'本轮本地版未启用模型，不需要填写或修改任何密钥。';
    }).catch(()=>{});
  }
  if(page==='profile'&&profileTab==='courses')bindCourseImport();
  if(page==='calendar')requestAnimationFrame(()=>{const vp=$('.timeline-viewport');if(vp)vp.scrollTop=retainedTimelineScroll});
  if(page==='assistant')requestAnimationFrame(()=>{const m=$('.chat-messages');if(m)m.scrollTop=m.scrollHeight});
}
function bindCourseImport(){
  const button=$('#import-courses'),input=$('#course-import-file'),feedback=$('#course-import-feedback');
  button.onclick=()=>input.click();
  input.onchange=async()=>{
    const file=input.files[0];if(!file)return;
    if(!/\.(csv|xlsx)$/i.test(file.name)){feedback.textContent='请选择 CSV 或 Excel .xlsx 文件；旧版 .xls 请先另存为 .xlsx。';input.value='';return}
    if(!file.size||file.size>5000000){feedback.textContent='文件不能为空，且不能超过 5 MB。';input.value='';return}
    if(!state.semester.start){feedback.textContent='请先在学期设置中保存学期，再导入课程表。';input.value='';return}
    const owner=Account.currentUser?.id;
    button.disabled=true;input.disabled=true;feedback.textContent='正在上传课表，随后选择学期并预览；确认前不会改动课程。';
    try{
      const result=await Account.request('/api/files',file);
      if(owner!==Account.currentUser?.id||!button.isConnected)return;
      feedback.textContent='文件已上传，确认导入后课程才会出现；取消时仅保留源文件。';
      await StudyFiles.importFile(result.file);
    }catch(error){if(button.isConnected)feedback.textContent=error.message}
    finally{button.disabled=false;input.disabled=false;input.value=''}
  };
}
// Course attachment MIME filtering is enforced again by the backend; this list only guides the chooser.
function assistantPage(){const todayEvents=eventsFor(today);const count=todayEvents.filter(e=>e.type!=='course').length;const done=todayEvents.filter(e=>e.done).length;return `<div class="workspace"><aside class="conversations"><div class="side-title">我的对话<button class="mini-button" id="new-chat">＋ 新对话</button></div><label class="search-box">⌕ <input id="chat-search" placeholder="搜索当前对话内容" aria-label="搜索当前对话内容"></label><p class="section-label">今天</p><button class="conversation selected" data-prompt="我今天下午五点开会"><span>✧</span>今天的学习安排<small>让每一件事，都有合适的时间</small></button><p class="section-label">快捷开始</p><button class="conversation" data-prompt="查看今天的日程"><span>▤</span>查看日程</button><button class="conversation" data-prompt="查看今天的日程"><span>◷</span>学习进度复盘</button><div class="sidebar-bottom"><strong>一点计划，多一点从容。</strong><br>这里是你的学习空间，<br>不必一次完成所有事情。</div></aside><section class="chat-panel"><div class="chat-top"><span class="assistant-mark">✳</span><div><strong>学序 · 你的学习协同伙伴</strong><small><i class="status-dot"></i> 为你的每一份努力，安排好时间</small></div><span class="mode-label">${esc(StudyAgent.status())}</span></div><div class="chat-messages" aria-live="polite">${welcomeMessage()}${StudyAgent.messagesHTML()}</div><div class="quick-prompts"><button data-prompt="我今天下午五点开会">✧ 今天下午五点开会</button><button data-prompt="查看今天的日程">▤ 查看日程</button><button data-prompt="查看今天的日程">◷ 今日查询</button></div><form class="composer" id="chat-form"><span style="color:#b0a7c1;padding:10px 3px">✧</span><button type="button" class="agent-attach" id="agent-attach" aria-label="上传原始课表">＋课表</button><input id="agent-course-file" type="file" accept=".csv,.xlsx,.xls,.pdf,.jpg,.jpeg,.png,.webp,text/csv,application/pdf,application/vnd.ms-excel,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,image/jpeg,image/png,image/webp" hidden><textarea id="chat-input" placeholder="告诉我，你想完成什么？" aria-label="向智能体输入消息" required></textarea><button class="send-button" aria-label="发送消息" type="submit">↑</button></form><p class="composer-note">日程对话可能调用方舟并会先征求同意；课表文件默认仅在本机解析，新增课程须确认后保存。</p></section><aside class="today-panel"><div class="today-head"><h2>今天，一目了然</h2><span>${new Date().getMonth()+1}.${String(new Date().getDate()).padStart(2,'0')}</span></div><div class="day-summary"><div><strong>${count}</strong><small>今日学习与事项</small></div><div><strong>${done}<span style="font-size:13px;color:#b4a9c4"> / ${count}</span></strong><small>已经完成</small></div></div><div class="progress-track"><span style="width:${count?done/count*100:0}%"></span></div><p class="tiny-text">每完成一点，都是向前。</p><p class="section-label" style="margin:28px 0 0">今天的时间线</p>${todayEvents.slice(0,5).map(e=>`<div class="agenda-item ${e.type==='course'?'blue-line':e.type==='personal'?'green-line':''}"><time>${esc(e.start)} — ${esc(e.end)}</time><strong>${esc(e.name)}</strong><p>${e.done?'已完成':e.type==='course'?esc(e.room):e.type==='personal'?'个人日程':'学习安排'}</p></div>`).join('')||'<p class="empty-note">今天还没有安排，给自己留一点自由。</p>'}<a href="#calendar" class="text-button">查看完整日历 ↗</a><div class="gentle-note"><strong>✧ 给专注留一点空隙</strong>学习之间，记得站起来走走。好的节奏，也包括休息。</div></aside></div>`}
function welcomeMessage(){return `<div class="message assistant"><div class="assistant-name">✳ 学序</div><p>今天想从哪件事开始？<br>把作业、复习或临时安排告诉我，我们一起找到合适的时间。</p><div class="plan-card"><div class="plan-card-top"><h3>让这周的学习，更有条理</h3><span class="pill">从这里开始</span></div><p style="font-size:11px;color:#a298ad;margin:9px 0">先完善课程表，保存日程时会检查课程冲突。</p><div class="plan-actions"><a class="button secondary" href="#profile" id="setup-courses">完善我的课表 ↗</a><button class="text-button" data-prompt="我今天下午五点开会">试试新增日程 →</button></div></div></div>`}
function messageHTML(m){return m.role==='user'?`<div class="message user"><div class="user-bubble">${esc(m.text)}</div></div>`:`<div class="message assistant"><div class="assistant-name">✳ 学序</div><p style="white-space:pre-wrap">${esc(m.text)}</p></div>`}
function minutes(t){const [h,m]=t.split(':').map(Number);return h*60+m}function timeOf(m){return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`}
async function sendMessage(text){return StudyAgent.send(text)}
function calendarPage(){
  const d = parseDate(selectedDate);
  const start = parseDate(mondayOf(selectedDate));
  const end = parseDate(shiftDate(mondayOf(selectedDate), 6));
  const dayLabel = date => `${date.getMonth()+1}月${date.getDate()}日`;
  const periodLabel = calendarView==='week' ? `${dayLabel(start)} – ${dayLabel(end)}` :
    calendarView==='month' ? `${d.getFullYear()}年${d.getMonth()+1}月` : dayLabel(d);
  const period = {day:'一天',week:'一周',month:'一个月'}[calendarView];
  const viewControls = Object.entries({day:'日',week:'周',month:'月'}).map(([id,label]) =>
    `<button data-view="${id}" class="${calendarView===id?'active':''}" aria-pressed="${calendarView===id}">${label}</button>`).join('');
return `<div class="calendar-layout"><section class="calendar-board"><div class="calendar-toolbar"><div class="toolbar-group"><button class="mini-button" id="go-today">今天</button><button class="text-button" id="prev-date" aria-label="上${period}">‹</button><button class="text-button" id="next-date" aria-label="下${period}">›</button><h2>${periodLabel} <small>${calendarView==='day'?weekdays[d.getDay()]:''}</small></h2></div><div class="segmented">${viewControls}</div><button class="button primary calendar-add" id="add-event">＋ 新建日程</button></div>${calendarView==='month'?monthBoardHTML():timelineHTML()}</section><aside class="calendar-aside"><section class="white-card">${miniCalendarHTML()}<div class="legend"><span><i class="blue"></i>课程</span><span><i></i>学习任务</span><span><i class="green"></i>个人日程</span></div></section><section class="white-card"><h3 class="aside-title">当天安排 <span class="pill">${eventsFor(selectedDate).length}</span></h3>${eventsFor(selectedDate).map(e=>`<div class="pending-task">${esc(e.name)}${e.done?' ✓':''}<small>${esc(e.start)} — ${esc(e.end)} · ${e.type==='course'?'固定课程':e.type==='study'?'学习任务':'个人日程'}</small></div>`).join('')||'<p class="empty-note">这一天还很空白。<br>安排一点学习，也留一点自由。</p>'}</section><div class="gentle-note" style="margin-top:0"><strong>✧ 计划可以灵活，目标始终清晰</strong>点击日程查看详情；课程请前往个人中心修改。</div></aside></div>`}
function timelineHTML(){
  const weekly = calendarView==='week';
  const dates = weekly
    ? Array.from({length:7}, (_,i)=>shiftDate(mondayOf(selectedDate),i))
    : [selectedDate];
  const headers = weekly ? `<div class="week-header"><span aria-hidden="true"></span>${dates.map(date=>{
    const day = parseDate(date);
    return `<button data-week-date="${date}" class="${date===today?'is-today':''}" aria-label="${date} ${weekdays[day.getDay()]}" aria-pressed="${date===selectedDate}"><span>${weekdays[day.getDay()]}</span><strong>${day.getDate()}</strong></button>`;
  }).join('')}</div>` : '';
  const labels = Array.from({length:18},(_,i)=>`<span class="time-label" style="top:${i*60}px">${String(i+6).padStart(2,'0')}:00</span>`).join('');
  const columns = dates.map(date=>`<div class="timeline-column ${date===today?'is-today':''}" data-timeline-date="${date}">${timelineEvents(date)}${nowLineHTML(date)}</div>`).join('');
  return `<div class="timeline-viewport ${weekly?'week-viewport':''}"><div class="timeline-frame">${headers}<div class="timeline"><div class="time-ruler">${labels}</div>${columns}</div></div></div>`;
}
function timelineEvents(date){
  const events = eventsFor(date);
  const lanes = [];
  const blocks = events.map(event=>{
    let lane = lanes.findIndex(end=>end<=event.start);
    if(lane===-1) lane = lanes.length;
    lanes[lane] = event.end;
    return {event,lane};
  });
  return blocks.map(({event:e,lane})=>{
    const start = Math.max(360,minutes(e.start));
    const end = Math.min(1380,minutes(e.end));
    if(end<=start) return '';
    const conflict = events.some(b=>b.id!==e.id&&!b.done&&!e.done&&overlaps(e,b));
    const type = conflict?'时间冲突':e.type==='course'?'课程':e.done?'已完成':e.type==='study'?'学习':'日程';
    return `<button class="calendar-event event-button ${e.type} ${e.done?'done':''} ${conflict?'has-conflict':''}" data-event="${esc(e.id)}" data-event-date="${date}" style="top:${start-360}px;height:${end-start}px;--lane:${lane};--lanes:${lanes.length}" title="${esc(e.name)} · ${type}"><span class="event-type">${type}</span><strong>${esc(e.name)}</strong><small>${esc(e.start)} — ${esc(e.end)}${e.room?` · ${esc(e.room)}`:''}</small></button>`;
  }).join('');
}
function nowLineHTML(date){
  const now = new Date();
  if(date!==dateKey(now)) return '';
  const minute = now.getHours()*60+now.getMinutes();
  if(minute<360||minute>1380) return '';
  return `<div class="now-line" style="top:${minute-360}px"><span>${timeOf(minute)}</span></div>`;
}
function moveCalendar(direction){
  if(calendarView==='month'){
    const date = parseDate(selectedDate);
    const month = new Date(date.getFullYear(), date.getMonth()+direction, 1);
    const days = new Date(month.getFullYear(),month.getMonth()+1,0).getDate();
    month.setDate(Math.min(date.getDate(),days));
    selectedDate = dateKey(month);
  } else {
    selectedDate = shiftDate(selectedDate, direction*(calendarView==='week'?7:1));
  }
  calendarMonth = parseDate(selectedDate);
  render();
}
function miniCalendarHTML(){const y=calendarMonth.getFullYear(),m=calendarMonth.getMonth();const offset=(new Date(y,m,1).getDay()+6)%7;const days=new Date(y,m+1,0).getDate();return `<div class="mini-calendar-head"><span>${y}年 ${m+1}月</span><div><button id="prev-month" aria-label="上个月">‹</button><button id="next-month" aria-label="下个月">›</button></div></div><div class="month-grid">${['一','二','三','四','五','六','日'].map(x=>`<span class="week-label">${x}</span>`).join('')}${'<span class="empty-day"></span>'.repeat(offset)}${Array.from({length:days},(_,i)=>{const date=`${y}-${String(m+1).padStart(2,'0')}-${String(i+1).padStart(2,'0')}`;return `<button data-date="${date}" class="${date===today?'today':''} ${date===selectedDate?'selected':''}" aria-label="${date}" ${date===selectedDate?'aria-pressed="true"':''}>${i+1}</button>`}).join('')}</div>`}
function monthBoardHTML(){const d=parseDate(selectedDate),y=d.getFullYear(),m=d.getMonth(),offset=(new Date(y,m,1).getDay()+6)%7,days=new Date(y,m+1,0).getDate();return `<div class="month-board">${['周一','周二','周三','周四','周五','周六','周日'].map(x=>`<span class="month-week">${x}</span>`).join('')}${'<div class="month-cell"></div>'.repeat(offset)}${Array.from({length:days},(_,i)=>{const date=`${y}-${String(m+1).padStart(2,'0')}-${String(i+1).padStart(2,'0')}`;return `<div class="month-cell ${date===today?'today':''}" role="button" tabindex="0" data-date="${date}" aria-label="查看${date}"><small>${i+1}</small>${eventsFor(date).slice(0,3).map(e=>`<div class="month-event">${esc(e.start)} ${esc(e.name)}</div>`).join('')}${eventsFor(date).length>3?'<small>更多…</small>':''}</div>`}).join('')}</div>`}
function profilePage(){
  const p=state.profile;
  const tabs=[['info','个人资料'],['courses','我的课程表'],['terms','学期档案'],['files','文件管理'],['semester','学期设置'],['preferences','学习偏好'],['ai','模型设置']];
  const management={
    courses:['我的课程表','查看和维护当前编辑学期的课程，课程会按日期显示在日历中。'],
    terms:['学期档案','保存多学期课表，并按日期在日历中显示对应课程。'],
    files:['文件管理','仅当前账号可以访问自己的文件；这里可预览、下载、删除或导入课程。']
  };
  const banner=`<div class="profile-cover"><div class="cover-copy">A SPACE TO GROW<strong>Small steps. Meaningful days.</strong></div></div><div class="profile-identity"><div class="avatar large-avatar">${esc(p.nickname.slice(0,1)||'我')}</div><div class="identity-text"><h1>${esc(p.nickname)}</h1><p>${[p.major,p.grade].filter(Boolean).map(esc).join(' · ')}　<span class="pill">${Account.currentUser?.role==='teacher'?'老师':'学生'}</span></p></div><button class="button secondary" id="edit-profile">✎ 编辑资料</button></div><div class="profile-tabs" role="tablist">${tabs.map(([id,label])=>`<button role="tab" aria-selected="${profileTab===id}" data-tab="${id}" class="${profileTab===id?'active':''}">${label}</button>`).join('')}</div>`;
  if(management[profileTab]){
    const [title,description]=management[profileTab];
    const body=profileTab==='courses'?coursesHTML():StudyFiles.page(profileTab);
    return `<div class="profile-wrap">${banner}<div class="profile-content"><aside class="profile-description"><h2>${title}</h2><p>${description}</p><div class="profile-tip">♧ 你的信息，由你掌握。<br>课程与资料保存在当前账号。</div></aside><section class="profile-panel">${body}</section></div></div>`;
  }
  return `<div class="profile-wrap">${banner}${profileFormHTML()}</div>`;
}
function field(label,name,value,type='text',extra=''){return `<label class="field">${label}<input name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`}
function profileFormHTML(){const descriptions={info:['个人资料','让学序更了解你。资料保存在当前账号。'],semester:['学期设置','设定学期起始日期，课程才会出现在正确的教学周。'],preferences:['学习偏好','设置可学习时间和网页打开时的提醒。提醒只在网页打开时工作。']};descriptions.ai=['模型设置','本机后端读取方舟私密配置，网页仅查看状态。'];const [title,desc]=descriptions[profileTab];let content;if(profileTab==='info'){const p=state.profile;content=[field('昵称','nickname',p.nickname,'text','required maxlength="20"'),field('专业','major',p.major),field('年级','grade',p.grade),field('学校（选填）','school',p.school),field('班级（选填）','className',p.className),field('学号（选填）','studentId',p.studentId)].join('')}else if(profileTab==='semester'){const s=state.semester;content=field('学期名称','name',s.name,'text','required')+field('第一教学周 · 周一','start',s.start,'date','required')+field('学期总周数','weeks',s.weeks,'number','min="1" max="52" required')+`<div class="field">时区<input value="Asia/Shanghai · 中国标准时间" readonly><span class="hint">原型按设备本地时间展示，请使用中国标准时间体验。</span></div>`}else if(profileTab==='ai'){content=`<div class="field">服务商<input value="火山方舟 · 后端私密配置" readonly></div><div class="field">模型 ID<input name="model_name" readonly placeholder="由后端读取"></div><p class="inline-info" id="model-config-state">正在读取本机配置状态…</p><p class="inline-info">网页不接收或保存 API 密钥。缺少配置时，在本机双击 configure-local-agent.cmd，填写已有模型 ID 与 API Key。配置使用当前 Windows 用户加密保存。</p><p class="inline-info">对话与必要日程摘要会发送给方舟；调用费用按你的服务决定。未配置或调用失败时，手动日历仍可使用。</p>`}else{const p=state.preferences;content=field('每日可学习开始时间','start',p.start,'time','required min="06:00" max="22:59"')+field('每日可学习结束时间','end',p.end,'time','required')+field('每日学习时长上限（小时）','limit',p.limit,'number','min="0.5" max="12" step="0.5" required')+field('默认单次学习时长（分钟）','session',p.session,'number','min="15" max="240" step="15" required')+field('安排间休息时间（分钟）','rest',p.rest,'number','min="0" max="60" step="5" required')+`<label class="field"><span><input type="checkbox" name="reminders_enabled" ${p.reminders_enabled?'checked':''}> 开启网页日程提醒</span><span class="hint">网页关闭、手机锁屏或浏览器限制时，提醒可能无法显示或发声。</span></label>${field('默认提前提醒（分钟）','reminder_lead',p.reminder_lead??10,'number','min="0" max="1440" required')}<p class="inline-info">浏览器支持并获得授权后可发系统通知；否则显示页面内提醒。</p>`}return `<div class="profile-content"><aside class="profile-description"><h2>${title}</h2><p>${desc}</p><div class="profile-tip">♧ 你的信息，由你掌握。<br>课程与资料保存在当前账号。</div></aside><form class="profile-form" id="profile-form"><div class="form-grid">${content}</div><div class="form-footer"><small>${previewMode?'保存到浏览器预览数据':'保存到当前账号'}</small><button type="button" class="button secondary" id="reset-form">取消修改</button><button type="submit" class="button primary">保存${profileTab==='info'?'资料':'设置'}</button></div></form></div>`}
function coursesHTML(){return `<section class="course-section"><div class="course-section-header"><div><strong style="font-size:13px;font-weight:550">${esc(state.semester.name||'尚未设置学期')}</strong><p>${state.semester.start?'共 '+state.courses.length+' 门课程':'添加课程前请先设置学期'}</p></div><div class="file-actions course-import-actions"><button class="button secondary" id="import-courses">导入课程表</button><input id="course-import-file" class="visually-hidden-input" type="file" accept=".csv,.xlsx" aria-label="选择 CSV 或 Excel XLSX 课表"><a class="button secondary" href="/api/courses/import/template">CSV 模板</a><a class="button secondary" href="/api/courses/import/template?example=true">CSV 样例</a><a class="button secondary" href="/api/courses/import/template?format=xlsx">Excel 模板</a><a class="button secondary" href="/api/courses/import/template?format=xlsx&amp;example=true">Excel 样例</a></div><button class="button primary" id="add-course">＋ 添加课程</button></div><p class="inline-info">选择 CSV 或 Excel .xlsx 课表 → 选择学期 → 检查预览 → 确认写入。请按模板填写九列；Excel 只读取一个可见工作表，不支持公式。XLS、PDF 和图片请到智能体页点“+课表”进行本机识别；无需转换原文件，识别后仍须核对预览。取消导入不改课程，源文件仍可在文件管理中删除。</p><p id="course-import-feedback" class="file-feedback" role="status" aria-live="polite"></p><div class="week-course-preview">${[1,2,3,4,5,6,0].map(day=>`<div><small>${weekdays[day]}</small>${state.courses.filter(c=>c.day===day).map(c=>`<span>${esc(c.name)}</span>`).join('')||'<span style="color:#c1b8cd">自由安排</span>'}</div>`).join('')}</div><div class="course-table-wrap"><table class="course-table"><thead><tr><th>课程名称</th><th>上课时间</th><th>教学周</th><th>教室 / 教师</th><th>操作</th></tr></thead><tbody>${state.courses.map(c=>`<tr><td>${esc(c.name)}</td><td>${weekdays[c.day]} ${esc(c.start)}—${esc(c.end)}</td><td>${c.from}—${c.to} 周${c.parity==='odd'?' · 单周':c.parity==='even'?' · 双周':''}</td><td>${esc(c.room)}<br><small style="color:#b0a6ba">${esc(c.teacher)}</small></td><td><button data-edit-course="${esc(c.id)}">编辑</button><button class="delete" data-delete-course="${esc(c.id)}">删除</button></td></tr>`).join('')||'<tr><td colspan="5">还没有课程，点击右上方添加。</td></tr>'}</tbody></table></div><p class="inline-info">课程会根据学期起始日、教学周与单双周自动显示在日历中。原型直接录入起止时间，暂不使用节次换算。课表变更后，日历会标出与学习安排的重叠；自动重排将在后续实现。</p></section>`}
function openDialog(title,body,onSubmit,button='保存'){const dialog=$('#dialog');let busy=false;$('#dialog-form button[type=submit]').disabled=false;$('#dialog-title').textContent=title;$('#dialog-body').innerHTML=body;$('#dialog-form button[type=submit]').textContent=button;$('#dialog-form').onsubmit=async e=>{e.preventDefault();if(saving||busy)return;busy=true;try{if(await onSubmit(new FormData(e.currentTarget))!==false)dialog.close()}finally{busy=false}};dialog.showModal()}
function closeDialog(){$('#dialog').close()}
function eventDialog(event=null){
  const e=event||{name:'',date:selectedDate,start:'18:00',end:'19:00',type:'personal',reminder:state.preferences.reminders_enabled?Number(state.preferences.reminder_lead):null};
  let preview=null;
  openDialog(event?'修改日程':'添加一项日程',`<div class="form-grid">${field('日程名称','name',e.name,'text','required maxlength="60"')}${field('日期','date',e.date,'date','required')}${field('开始时间','start',e.start,'time','required min="06:00" max="22:59"')}${field('结束时间','end',e.end,'time','required min="06:01" max="23:00"')}<label class="field">类型<select name="type"><option value="personal" ${e.type==='personal'?'selected':''}>个人日程</option><option value="study" ${e.type==='study'?'selected':''}>学习任务</option></select></label>${field('备注（选填）','notes',e.notes||'','text','maxlength="1000"')}<label class="field">提醒<select name="reminder"><option value="" ${e.reminder==null?'selected':''}>不提醒</option>${[[0,'开始时'],[5,'提前 5 分钟'],[10,'提前 10 分钟'],[30,'提前 30 分钟'],[60,'提前 1 小时']].map(([v,l])=>`<option value="${v}" ${e.reminder!=null&&Number(e.reminder)===v?'selected':''}>${l}</option>`).join('')}</select><span class="hint">网页提醒需要在个人中心开启；网页关闭时不会响铃。</span></label></div>`,async data=>{
    if(preview){
      if(conflictFor(preview,e.id)){toast('安排已变化并产生冲突，请重新编辑');return false}
      state.events=state.events.filter(x=>x.id!==preview.id);state.events.push(preview);
      if(!await save())return false;selectedDate=preview.date;calendarMonth=parseDate(preview.date);render();toast('已确认并保存日程');return true;
    }
    const raw=Object.fromEntries(data),next={...raw,reminder:raw.reminder===''?null:Number(raw.reminder),id:e.id||uid(),done:e.done||false};
    if(!next.name.trim()){toast('请输入日程名称');return false}if(next.start>=next.end){toast('结束时间须晚于开始时间');return false}
    const conflict=conflictFor(next,e.id);if(conflict){toast(`与「${conflict.name}」重叠，请选择其他时段`);return false}
    preview=next;$('#dialog-body').innerHTML=`<div class="dialog-description"><strong>请确认日程变更</strong><p>${event?'修改':'新增'}：${esc(next.name)}<br>${esc(next.date)} ${esc(next.start)}—${esc(next.end)}<br>${next.reminder===null?'不设置提醒':next.reminder===0?'开始时提醒':`提前 ${next.reminder} 分钟提醒`}</p><p>确认后才会写入你的账号日历。</p></div>`;$('#dialog-form button[type=submit]').textContent='确认并保存';return false;
  })
}
function courseDialog(id){if(!state.semester.start){profileTab='semester';render();toast('请先保存学期设置，再添加课程');return}const c=state.courses.find(c=>c.id===id)||{name:'',teacher:'',room:'',day:1,start:'08:00',end:'09:30',from:1,to:Math.min(18,state.semester.weeks),parity:'all'};openDialog(id?'编辑课程':'添加课程',`<div class="form-grid">${field('课程名称','name',c.name,'text','required maxlength="40"')}${field('教师（选填）','teacher',c.teacher)}${field('教室（选填）','room',c.room)}<label class="field">星期<select name="day">${[1,2,3,4,5,6,0].map(d=>`<option value="${d}" ${c.day===d?'selected':''}>${weekdays[d]}</option>`).join('')}</select></label>${field('开始时间','start',c.start,'time','required min="06:00" max="22:59"')}${field('结束时间','end',c.end,'time','required min="06:01" max="23:00"')}${field('开始周','from',c.from,'number',`required min="1" max="${state.semester.weeks}"`)}${field('结束周','to',c.to,'number',`required min="1" max="${state.semester.weeks}"`)}<label class="field">周次规则<select name="parity"><option value="all" ${c.parity==='all'?'selected':''}>每周</option><option value="odd" ${c.parity==='odd'?'selected':''}>单周</option><option value="even" ${c.parity==='even'?'selected':''}>双周</option></select></label></div>`,async data=>{const next={...Object.fromEntries(data),id:id||uid()};next.day=Number(next.day);next.from=Number(next.from);next.to=Number(next.to);if(!next.name.trim()){toast('请输入课程名称');return false}if(next.start>=next.end||next.from>next.to){toast('请检查起止时间与教学周范围');return false}const validWeek=(course,w)=>w>=course.from&&w<=course.to&&(course.parity==='all'||(course.parity==='odd'?w%2===1:w%2===0));const overlap=state.courses.find(other=>other.id!==next.id&&other.day===next.day&&overlaps(other,next)&&Array.from({length:state.semester.weeks},(_,i)=>i+1).some(w=>validWeek(other,w)&&validWeek(next,w)));if(overlap){toast(`课程与「${overlap.name}」在有效教学周内冲突`);return false}const old=state.courses;state.courses=[...old.filter(x=>x.id!==next.id),next];const conflicts=state.events.filter(e=>!e.done&&courseEvents(e.date).some(course=>overlaps(course,e)));if(conflicts.length&&!confirm(`更新课程将使 ${conflicts.length} 项已有日程与课程重叠。保存后日历将标记冲突，需手动调整。是否继续？`)){state.courses=old;return false}if(!await save())return false;render();toast('课程表已保存，日历已同步')})}
function showEvent(id,date){const event=eventsFor(date).find(e=>e.id===id);if(!event)return;if(event.type==='course'){openDialog('课程详情',`<p class="dialog-description"><strong>${esc(event.name)}</strong><br>${esc(event.date)} ${esc(event.start)}—${esc(event.end)}<br>${esc(event.room)} · ${esc(event.teacher)}<br>固定课程请前往个人中心修改。</p>`,()=>{profileTab=event.semesterId&&event.semesterId!==StudyFiles.currentId()?'terms':'courses';location.hash='profile';render()},'查看所属学期');return}openDialog('日程详情',`<p class="dialog-description"><strong>${esc(event.name)}</strong><br>${esc(event.date)} ${esc(event.start)}—${esc(event.end)}<br>状态：${event.done?'已完成':'未完成'}${event.notes?'<br>备注：'+esc(event.notes):''}</p><div style="display:flex;gap:10px"><button type="button" class="button secondary" id="detail-edit">编辑日程</button><button type="button" class="button secondary" id="detail-delete">删除</button></div>`,async()=>{event.done=!event.done;if(!await save())return false;render();toast(event.done?'又完成了一件事，做得不错。':'已恢复为未完成')},event.done?'恢复未完成':'标记完成');$('#detail-edit').onclick=()=>{closeDialog();eventDialog(event)};$('#detail-delete').onclick=async()=>{if(confirm(`确定删除「${event.name}」？`)){state.events=state.events.filter(x=>x.id!==event.id);if(!await save())return false;closeDialog();render();toast('已删除日程')}}}
function bind(page){if(page==='tasks'){StudyTasks.bind();return;}$$('[data-prompt]').forEach(b=>b.onclick=()=>sendMessage(b.dataset.prompt));if(page==='assistant'){$('#chat-form').onsubmit=e=>{e.preventDefault();sendMessage($('#chat-input').value)};$('#chat-input').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();sendMessage(e.currentTarget.value)}};StudyAgent.bind();$('#chat-search').oninput=e=>{const term=e.target.value.trim();$$('.chat-messages .message').forEach(m=>m.hidden=term&&!m.textContent.includes(term))};$('#setup-courses').onclick=()=>profileTab='courses';}if(page==='calendar'){$('#add-event').onclick=()=>eventDialog();$('#go-today').onclick=()=>{selectedDate=today;calendarMonth=parseDate(today);render()};$('#prev-date').onclick=()=>moveCalendar(-1);$('#next-date').onclick=()=>moveCalendar(1);$('#prev-month').onclick=()=>{calendarMonth=new Date(calendarMonth.getFullYear(),calendarMonth.getMonth()-1,1);render()};$('#next-month').onclick=()=>{calendarMonth=new Date(calendarMonth.getFullYear(),calendarMonth.getMonth()+1,1);render()};$$('[data-date]').forEach(b=>{const select=()=>{selectedDate=b.dataset.date;calendarMonth=parseDate(selectedDate);if(b.classList.contains('month-cell'))calendarView='day';render()};b.onclick=select;if(b.tagName!=='BUTTON')b.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select()}}});$$('[data-view]').forEach(b=>b.onclick=()=>{calendarView=b.dataset.view;render()});$$('[data-week-date]').forEach(b=>b.onclick=()=>{
  selectedDate=b.dataset.weekDate;
  calendarMonth=parseDate(selectedDate);
  render();
});
$$('[data-event]').forEach(b=>b.onclick=()=>showEvent(b.dataset.event,b.dataset.eventDate))}if(page==='profile'){if(profileTab==='ai'){const status=$('#model-config-state');Account.request('/api/model/config').then(config=>{if(profileTab!=='ai')return;const name=$('[name=model_name]');if(name)name.value=config.model_name||'';if(status)status.textContent=config.message||(config.configured?'已配置':'尚未配置');}).catch(()=>{if(status)status.textContent='配置状态读取失败；请重试。'});}$$('[data-tab]').forEach(b=>b.onclick=()=>{const form=$('#profile-form');if(form&&form.dataset.dirty==='true'&&!confirm('还有未保存的修改，确定离开？'))return;profileTab=b.dataset.tab;render()});$('#edit-profile').onclick=()=>{profileTab='info';render();$('input[name=nickname]').focus()};if(['files','terms'].includes(profileTab)){StudyFiles.bind(profileTab);return}if(profileTab==='courses'){$('#add-course').onclick=()=>courseDialog();$$('[data-edit-course]').forEach(b=>b.onclick=()=>courseDialog(b.dataset.editCourse));$$('[data-delete-course]').forEach(b=>b.onclick=async()=>{const c=state.courses.find(c=>c.id===b.dataset.deleteCourse);if(confirm(`确定删除「${c.name}」及其日历课程记录？`)){state.courses=state.courses.filter(x=>x.id!==c.id);if(!await save())return false;render();toast('已删除课程，日历已同步')}})}else{const form=$('#profile-form');form.oninput=()=>form.dataset.dirty='true';$('#reset-form').onclick=()=>render();form.onsubmit=async e=>{e.preventDefault();const data=Object.fromEntries(new FormData(form));if(profileTab==='ai'){toast('模型配置仅在本机私密窗口管理；网页不保存密钥。');return}if(profileTab==='info'){if(!data.nickname.trim()){toast('昵称不能为空');return}state.profile=data}else if(profileTab==='semester'){if(parseDate(data.start).getDay()!==1){toast('第一教学周必须从周一开始');return}const weeks=Number(data.weeks);if(state.courses.some(c=>c.to>weeks)){toast('已有课程周次超出新的总周数，请先修改课程');return}if(!confirm('学期设置将改变课程的日期范围，已有个人日程不会自动移动。确认保存？'))return;state.semester={...data,weeks}}else{if(data.start>=data.end){toast('结束时间须晚于开始时间');return}const enabled=form.elements.namedItem('reminders_enabled').checked;state.preferences={...state.preferences,...data,limit:Number(data.limit),session:Number(data.session),rest:Number(data.rest),reminders_enabled:enabled,reminder_lead:Number(data.reminder_lead)}}if(!await save())return false;render();toast('已保存')}; }} }
$('#dialog-close').onclick=closeDialog;$('#dialog-cancel').onclick=closeDialog;
window.addEventListener('hashchange',()=>{const form=$('#profile-form');if(form?.dataset.dirty==='true')toast('未保存的资料修改已放弃');render()});
window.addEventListener('beforeunload',e=>{if($('#profile-form')?.dataset.dirty==='true'){e.preventDefault();e.returnValue=''}});
setInterval(()=>{
  $$('[data-timeline-date]').forEach(column=>{
    column.querySelector('.now-line')?.remove();
  });
  const column = $(`[data-timeline-date="${dateKey()}"]`);
  column?.insertAdjacentHTML('beforeend',nowLineHTML(dateKey()));
},30000);
window.applyReminderState=value=>{
  if(!state||Account.isAuthScreen)return;
  state=value;lastSaved=structuredClone(value);
  // Do not replace a user's unsaved form or an open event editor.
  if(!$('#profile-form')?.matches('[data-dirty="true"]')&&!$('#dialog').open&&!saving)render();
};
window.openReminderPreferences=()=>{profileTab='preferences';location.hash='profile';render();};
window.openReminderEvent=async id=>{
  if($('#profile-form')?.dataset.dirty==='true'&&!confirm('还有未保存的修改，确定查看日程？'))return;
  const turn=loadGeneration,owner=Account.currentUser?.id;
  const value=await Account.request('/api/state');
  if(turn!==loadGeneration||owner!==Account.currentUser?.id||Account.isAuthScreen)return;
  state=value;lastSaved=structuredClone(value);
  const event=state.events.find(e=>e.id===id);
  if(!event){toast('日程已删除，请重新读取提醒。');return;}
  selectedDate=event.date;calendarMonth=parseDate(event.date);location.hash='calendar';render();showEvent(id,event.date);
};
window.clearStudyState=()=>{loadGeneration++;termWarning='';window.StudyReminders?.stop();StudyAgent.reset();StudyFiles.reset();window.StudyTasks?.reset();state=undefined;lastSaved=undefined;selectedDate=today;calendarMonth=parseDate(today);profileTab='info';$('#main').replaceChildren();};
window.initializeStudyApp=initialize;
if(!previewMode)fetch('/api/local-instance',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(info=>{
  const status=$('#local-mode-status');
  if(!info||!status||info.product!=='xuexu-local-synthetic')return;
  status.textContent=`仅本机合成测试 · ${info.mode==='agent'?'智能体模式（按需调用方舟）':'离线模式（不连接外部服务）'} · 数据目录：local-test-data/${info.dataset}。两种模式使用同一所选目录；此处不是正式个人数据。`;
  status.hidden=false;
}).catch(()=>{});
initialize();
