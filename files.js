'use strict';
window.StudyFiles=(()=>{
  let catalog=null,owner=null,mount=0;
  const q=s=>document.querySelector(s);
  const e=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const mb=n=>n>0&&n<10000?(n/1000).toFixed(1)+' KB':(n/1000000).toFixed(n%1000000?2:0)+' MB';
  async function loadTerms(){
    if(location.protocol==='file:')return;
    const value=await Account.request('/api/semesters');
    catalog=value;owner=Account.currentUser?.id;
  }
  function reset(){catalog=null;owner=null;mount++;}
  function allTerms(){
    if(!catalog || owner!==Account.currentUser?.id)return [];
    return catalog.semesters.map(term=>term.id===catalog.current_id?{...term,semester:state.semester,courses:state.courses}:term);
  }
  function calendarCourses(date){
    if(!catalog || owner!==Account.currentUser?.id)return null;
    const value=parseDate(date);
    return allTerms().flatMap(term=>{
      if(!term.semester.start)return [];
      const week=Math.floor((value-parseDate(term.semester.start))/(7*86400000))+1;
      return term.courses.filter(c=>c.day===value.getDay()&&week>=c.from&&week<=c.to&&
        (c.parity==='all'||(week%2===1)===(c.parity==='odd'))).map(c=>({...c,id:`course:${term.id}:${c.id}`,
          type:'course',date,done:false,semesterId:term.id,semesterName:term.semester.name}));
    });
  }
  function page(tab){
    if(tab==='files')return `<section class="file-section"><div class="file-heading"><label class="button primary file-picker">＋ 上传文件<input id="file-upload" type="file" accept=".jpg,.jpeg,.png,.webp,.pdf,.csv,.xlsx"></label></div><p class="inline-info">JPG/JPEG、PNG、WebP、PDF、CSV、Excel XLSX · 单文件 5 MB · 每人 10 MB · 全站 300 MB。达到上限会停止新增，不会删除旧文件。课程表文件上传后可点击“导入课程”；PDF 仅作附件保存。</p><p id="file-feedback" class="file-feedback" role="status" aria-live="polite"></p><div id="file-list">正在读取文件…</div></section>`;
    if(tab==='terms')return `<section class="file-section"><div class="file-heading"><button class="button primary" id="new-semester">＋ 新增学期</button></div><p id="term-feedback" class="file-feedback" role="status"></p><div id="term-list">正在读取学期…</div></section>`;
    return '';
  }
  async function refreshState(){
    const value=await Account.request('/api/state');
    state=value;lastSaved=structuredClone(value);
    try { await loadTerms(); termWarning=''; }
    catch(error) { termWarning='变更已保存，历史学期暂时无法刷新：'+error.message; }
    render();
  }
  function courseLabel(c){return `${c.name} · ${weekdays[c.day]} ${c.start}—${c.end} · 第 ${c.from}—${c.to} 周${c.parity==='all'?'':c.parity==='odd'?'（单周）':'（双周）'} · ${c.teacher||'未填教师'} / ${c.room||'未填教室'}`;}
  async function bind(tab){
    const turn=++mount;
    if(tab==='files'){
      const host=q('#file-list'),feedback=q('#file-feedback');
      q('#file-upload').onchange=async event=>{
        const file=event.target.files[0];if(!file)return;
        const input=event.target;input.disabled=true;feedback.textContent='正在上传，请稍候…';
        try{
          await Account.request('/api/files',file);
          if(turn!==mount)return;
          feedback.textContent='已上传，文件只保存在当前账号。';
          await fillFiles(host,turn);
        }catch(error){if(turn===mount)feedback.textContent=error.message;}
        finally{input.disabled=false;input.value='';}
      };
      try{await fillFiles(host,turn);}catch(error){if(turn===mount)feedback.textContent=error.message;}
    }
    if(tab==='terms'){
      q('#new-semester').onclick=()=>termDialog();
      try{await loadTerms();if(turn!==mount||!q('#term-list'))return;renderTerms();}
      catch(error){if(turn===mount&&q('#term-feedback'))q('#term-feedback').textContent=error.message;}
    }
  }
  async function fillFiles(host,turn){
    const result=await Account.request('/api/files');
    if(turn!==mount||q('#file-list')!==host)return;
    host.innerHTML=`<p class="file-quota">已用 ${mb(result.quota.used)} / ${mb(result.quota.limit)}</p>`+
      (result.files.map(file=>`<article class="file-card"><div><strong>${e(file.name)}</strong><small>${mb(file.size)}</small></div><div class="file-actions">${file.mime.startsWith('image/')||file.mime.startsWith('text/csv')?`<button class="button secondary" data-preview-file="${e(file.id)}">预览</button>`:''}<a class="button secondary" href="/api/files/${e(file.id)}/download">下载</a>${file.name.toLowerCase().endsWith('.csv')||file.name.toLowerCase().endsWith('.xlsx')?`<button class="button secondary" data-import-file="${e(file.id)}">导入课程</button>`:''}<button class="text-button" data-delete-file="${e(file.id)}">删除</button></div></article>`).join('')||'<p class="empty-note">还没有文件，上传一份资料试试。</p>');
    host.querySelectorAll('[data-delete-file]').forEach(button=>button.onclick=async()=>{
      const file=result.files.find(item=>item.id===button.dataset.deleteFile);
      if(!confirm(`删除「${file.name}」？已经导入的课程不会被删除。`))return;
      button.disabled=true;
      try{await Account.request('/api/files/'+file.id,{},'DELETE');await fillFiles(host,turn);}
      catch(error){if(turn===mount&&q('#file-list')===host)q('#file-feedback').textContent=error.message;button.disabled=false;}
    });
    host.querySelectorAll('[data-preview-file]').forEach(button=>button.onclick=()=>previewFile(result.files.find(item=>item.id===button.dataset.previewFile)));
    host.querySelectorAll('[data-import-file]').forEach(button=>button.onclick=()=>importDialog(result.files.find(item=>item.id===button.dataset.importFile)));
  }
  async function previewFile(file){
    try{
      if(file.mime.startsWith('image/'))openDialog(file.name,`<img class="file-image-preview" alt="${e(file.name)}" src="/api/files/${e(file.id)}/preview">`,()=>{},'关闭');
      else {
        const result=await Account.request('/api/files/'+file.id+'/preview');
        openDialog(file.name,`<p>${e(result.encoding)} · 共 ${result.total_rows} 行，预览前 40 行</p><div class="file-table-scroll"><table class="file-table">${result.rows.map(row=>`<tr>${row.map(cell=>`<td>${e(cell)}</td>`).join('')}</tr>`).join('')}</table></div>`,()=>{},'关闭');
      }
    }catch(error){toast(error.message);}
  }
  function renderTerms(){
    const host=q('#term-list');if(!host)return;
    host.innerHTML=allTerms().sort((a,b)=>b.semester.start.localeCompare(a.semester.start)).map(term=>`<article class="term-card"><div><strong>${e(term.semester.name||'尚未设置的学期')}</strong> ${term.id===catalog.current_id?'<span class="pill">当前编辑</span>':''}<p>${e(term.semester.start||'未设置首周')} · ${term.semester.weeks} 周 · ${term.courses.length} 门课程</p></div><div class="file-actions"><button class="button secondary" data-view-term="${e(term.id)}">查看课表</button><button class="button secondary" data-edit-term="${e(term.id)}">编辑学期</button>${term.id!==catalog.current_id?`<button class="button secondary" data-select-term="${e(term.id)}">设为当前</button><button class="text-button" data-delete-term="${e(term.id)}">删除学期</button>`:''}</div></article>`).join('');
    host.querySelectorAll('[data-view-term]').forEach(button=>button.onclick=()=>{
      const term=allTerms().find(t=>t.id===button.dataset.viewTerm);
      openDialog(term.semester.name||'课程表',`<div class="file-review-list">${term.courses.map(c=>`<p>${e(courseLabel(c))}</p>`).join('')||'<p>此学期尚无课程。</p>'}</div>`,()=>{},'关闭');
    });
    host.querySelectorAll('[data-edit-term]').forEach(button=>button.onclick=()=>termDialog(allTerms().find(t=>t.id===button.dataset.editTerm)));
    host.querySelectorAll('[data-select-term]').forEach(button=>button.onclick=async()=>{
      if(!confirm('切换当前编辑的学期？原课表和个人日程都会保留。'))return;
      button.disabled=true;
      try{await Account.request(`/api/semesters/${button.dataset.selectTerm}/select`,{revision:state.revision,confirm:true});await refreshState();}
      catch(error){const feedback=q('#term-feedback');if(feedback)feedback.textContent=error.message;button.disabled=false;}
    });
    host.querySelectorAll('[data-delete-term]').forEach(button=>button.onclick=async()=>{
      const term=allTerms().find(t=>t.id===button.dataset.deleteTerm);
      if(!confirm(`删除学期「${term.semester.name}」及其全部课程？个人日程不会删除。此操作不可撤销。`))return;
      button.disabled=true;
      try{await Account.request(`/api/semesters/${term.id}`,{revision:state.revision,confirm:true},'DELETE');await refreshState();}
      catch(error){const feedback=q('#term-feedback');if(feedback)feedback.textContent=error.message;button.disabled=false;}
    });
  }
  function termDialog(term){
    const s=term?.semester||{name:'',start:'',weeks:18};
    let pending=null;
    openDialog(term?'编辑学期':'新增学期',`<div class="form-grid">${field('学期名称','name',s.name,'text','required maxlength="100"')}${field('首周周一','start',s.start,'date','required')}${field('总周数','weeks',s.weeks,'number','min="1" max="52" required')}</div><p id="term-dialog-feedback" role="status"></p>`,async data=>{
      if(!pending){pending={name:data.get('name'),start:data.get('start'),weeks:Number(data.get('weeks'))};
        if(parseDate(pending.start).getDay()!==1){pending=null;q('#term-dialog-feedback').textContent='第一教学周必须从周一开始';return false;}
        q('#dialog-body').innerHTML=`<p>${term?'修改':'新增'}：${e(pending.name)}<br>${e(pending.start)} 起，共 ${pending.weeks} 周。</p><p>现有个人日程不移动。${term?'本学期课程将按新设置显示。':'已有课表保留，新学期初始为空。'}</p><p id="term-dialog-feedback" role="status"></p>`;q('#dialog-form button[type=submit]').textContent='确认保存';return false;
      }
      const button=q('#dialog-form button[type=submit]');button.disabled=true;
      try{await Account.request('/api/semesters'+(term?'/'+term.id:''),{semester:pending,revision:state.revision,confirm:true},term?'PATCH':'POST');await refreshState();}
      catch(error){q('#term-dialog-feedback').textContent=error.message;return false;}
      finally{button.disabled=false;}
    },'预览变更');
  }
  async function importDialog(file){
    try{await loadTerms();}catch(error){toast(error.message);return;}
    let phase='select',preview=null,plan=null,cancelled=false,committing=false,committed=false;
    const options=allTerms().filter(t=>t.semester.start).map(term=>`<option value="${e(term.id)}" ${term.id===catalog.current_id?'selected':''}>${e(term.semester.name||term.semester.start)}</option>`).join('');
    if(!options){toast('请先在学期档案或学期设置中保存一个学期');return;}
    const excel=file.name.toLowerCase().endsWith('.xlsx');
    openDialog(excel?'Excel 课程表导入':'CSV 课程表导入',`<p>${e(file.name)}</p><label class="field">导入到哪个学期<select name="semester_id" required>${options}</select></label><p>源文件保存在“文件管理”。确认预览后才会写入课程；取消只保留源文件，不改动课程。</p><p id="import-feedback" class="file-feedback" role="status"></p>`,async data=>{
      const button=q('#dialog-form button[type=submit]');button.disabled=true;
      try{
        if(phase==='select'){
          preview=await Account.request('/api/courses/import/preview',{file_id:file.id,semester_id:data.get('semester_id'),revision:state.revision});
          if(cancelled){Account.request('/api/courses/import/'+preview.preview_id,{},'DELETE').catch(()=>{});return false;}
          phase='review';q('#dialog-body').innerHTML=reviewHTML(preview);button.textContent='生成最终变更预览';return false;
        }
        if(phase==='review'){
          const choices={};
          q('#dialog-body').querySelectorAll('[data-choice-line]').forEach(select=>{
            const entry=preview.rows.find(r=>r.line===Number(select.dataset.choiceLine));
            choices[select.dataset.choiceLine]={action:select.value};
            if(select.value==='replace')choices[select.dataset.choiceLine].replace_ids=entry.conflicts.filter(c=>!c.import_line).map(c=>c.course.id);
          });
          plan=await Account.request('/api/courses/import/plan',{preview_id:preview.preview_id,choices});
          if(cancelled){Account.request('/api/courses/import/'+plan.plan_id,{},'DELETE').catch(()=>{});return false;}
          phase='confirm';q('#dialog-body').innerHTML=planHTML(plan);button.textContent='确认全部变更';return false;
        }
        committing=true;
        q('#dialog-close').disabled=true;q('#dialog-cancel').disabled=true;
        await Account.request('/api/courses/import/confirm',{plan_id:plan.plan_id,confirm_replace:data.get('confirm_replace')==='on',confirm_event_conflicts:data.get('confirm_event_conflicts')==='on'});
        committed=true;
        await refreshState();toast('课程导入已完成，日历已同步');
      }catch(error){if(!cancelled&&q('#import-feedback'))q('#import-feedback').textContent=error.message;return false;}
      finally{button.disabled=phase==='review'&&!!preview?.has_errors;committing=false;q('#dialog-close').disabled=false;q('#dialog-cancel').disabled=false;}
    },'解析并预览');
    const dialog=q('#dialog');
    const cleanup=()=>{
      cancelled=true;
      if(preview)Account.request('/api/courses/import/'+preview.preview_id,{},'DELETE').catch(()=>{});
      if(plan&&!committed)Account.request('/api/courses/import/'+plan.plan_id,{},'DELETE').catch(()=>{});
      dialog.removeEventListener('cancel',preventCancel);
      dialog.removeEventListener('close',cleanup);
    };
    const preventCancel=event=>{if(committing)event.preventDefault();};
    dialog.addEventListener('cancel',preventCancel);
    dialog.addEventListener('close',cleanup);
  }
  function reviewHTML(preview){
    return `<p>${e(preview.semester.name)} · ${e(preview.encoding)}。预览不修改课程。</p><div class="file-review-list">${preview.rows.map(row=>{
      if(row.errors.length)return `<article class="import-row has-error"><strong>第 ${row.line} 行</strong>${row.errors.map(error=>`<p>${e(error.field)}：${e(error.reason)}</p>`).join('')}</article>`;
      const duplicate=row.default_action==='duplicate';
      return `<article class="import-row"><strong>第 ${row.line} 行</strong><p>${e(courseLabel(row.course))}</p>${row.conflicts.map(c=>`<p class="file-conflict">${e(c.reason)}：${e(courseLabel(c.course))}</p>`).join('')}${duplicate?'<p>完全重复，自动跳过。</p>':`<label class="field">本行处理<select data-choice-line="${row.line}"><option value="${row.default_action}">${row.default_action==='add'?'添加此课程':'保留原课程，跳过本行'}</option>${row.default_action==='add'?'<option value="skip">跳过本行</option>':'<option value="add">尝试添加，仍需通过冲突检查</option>'}${row.conflicts.some(c=>!c.import_line)?'<option value="replace">替换上方列出的已有冲突课程</option>':''}</select></label>`}</article>`;
    }).join('')}</div>${preview.has_errors?'<p class="file-conflict">含错误行，必须修正后重新上传，不会只导入一部分。</p>':''}<p id="import-feedback" class="file-feedback" role="status"></p>`;
  }
  function planHTML(plan){
    return `<p>即将写入「${e(plan.semester.name)}」：${plan.changes.length} 行变更，${plan.skipped_lines.length} 行跳过。</p><div class="file-review-list">${plan.changes.map(change=>`<article class="import-row">${change.removed.map(c=>`<p class="file-conflict">删除原课程：${e(courseLabel(c))}</p>`).join('')}<p>写入：${e(courseLabel(change.course))}</p></article>`).join('')||'<p>没有新变更，重复课程均已跳过。</p>'}</div>${plan.requires_replacement_confirmation?'<label class="file-check"><input type="checkbox" name="confirm_replace" required>我确认替换以上列出的原课程。</label>':''}${plan.event_conflicts.length?`<div class="file-conflict">${plan.event_conflicts.map(item=>`<p>${e(item.date)} ${e(item.start)} ${e(item.name)} 与 ${e(item.course)} 重叠</p>`).join('')}</div><label class="file-check"><input type="checkbox" name="confirm_event_conflicts" required>我已看到重叠日程，保留原时间，稍后手动调整。</label>`:''}<p>确认前不写入。其他页面修改过数据时需要重新预览。</p><p id="import-feedback" class="file-feedback" role="status"></p>`;
  }
  return {loadTerms,reset,calendarCourses,page,bind,refreshState,importFile:importDialog,currentId:()=>catalog?.current_id};
})();
