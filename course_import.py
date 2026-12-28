"""Server-owned CSV previews and idempotent, atomic per-semester commits."""
from contextlib import closing
from datetime import date
import hashlib
from io import BytesIO
import json
import re
import time
import uuid
from zipfile import ZIP_DEFLATED,ZipFile
from xml.sax.saxutils import escape

import attachments
from attachments import FileError
import semesters
import storage
from validation import default_state,validate_state

HEADERS=['课程名称','星期','开始时间','结束时间','开始周','结束周','单双周','教师','教室']
FIELDS=('name','day','start','end','from','to','parity','teacher','room')
DAYS={key:number for number,day in enumerate('日一二三四五六') for key in (f'周{day}',f'星期{day}')}
PARITY={'每周':'all','单周':'odd','双周':'even'}


def xlsx_template(example=False):
    """Create a small, formula-free Excel template using inline text cells."""
    data=[HEADERS]
    if example:data.append(['示例课程','周一','08:00','09:30','1','18','每周','示例教师','示例教室'])
    def column(index):
        result=''
        while index:
            index,remainder=divmod(index-1,26);result=chr(65+remainder)+result
        return result
    row_xml=[]
    for row_number,row in enumerate(data,1):
        cells=[]
        for index,value in enumerate(row,1):
            ref=f'{column(index)}{row_number}'
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>')
        row_xml.append(f'<row r="{row_number}">'+''.join(cells)+'</row>')
    workbook='''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="课程表" sheetId="1" r:id="rId1"/></sheets></workbook>'''.encode('utf-8')
    content_types=b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>'''
    root_rels=b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'''
    book_rels=b'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'''
    sheet=('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'+''.join(row_xml)+'</sheetData></worksheet>').encode('utf-8')
    result=BytesIO()
    with ZipFile(result,'w',ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml',content_types)
        archive.writestr('_rels/.rels',root_rels)
        archive.writestr('xl/workbook.xml',workbook)
        archive.writestr('xl/_rels/workbook.xml.rels',book_rels)
        archive.writestr('xl/worksheets/sheet1.xml',sheet)
    return result.getvalue()


def initialize():
    with closing(storage.connect()) as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS course_import_batches (
                id TEXT PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                semester_id TEXT NOT NULL,file_id TEXT NOT NULL,file_hash TEXT NOT NULL,
                revision INTEGER NOT NULL,report_json TEXT NOT NULL,plan_json TEXT,
                status TEXT NOT NULL,expires_at INTEGER NOT NULL,result_json TEXT
            );
            CREATE TABLE IF NOT EXISTS course_import_sources (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                semester_id TEXT NOT NULL,signature TEXT NOT NULL,course_id TEXT NOT NULL,
                original_json TEXT NOT NULL,PRIMARY KEY(user_id,semester_id,signature)
            );
        ''')
        with db:
            db.execute("DELETE FROM course_import_batches WHERE status<>'committed' AND expires_at<?",(int(time.time()),))


def signature(course):
    content=json.dumps({key:course[key] for key in FIELDS},ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return hashlib.sha256(content.encode()).hexdigest()


def overlaps(a,b):
    return (a['day']==b['day'] and a['start']<b['end'] and b['start']<a['end'] and
            any((a['parity']=='all' or (w%2==1)==(a['parity']=='odd')) and
                (b['parity']=='all' or (w%2==1)==(b['parity']=='odd'))
                for w in range(max(a['from'],b['from']),min(a['to'],b['to'])+1)))


def parse_records(records,encoding,term):
    header=[field.strip() for field in records[0][1]]
    if len(header)!=len(HEADERS) or set(header)!=set(HEADERS):
        raise FileError('第 1 行表头不匹配，请使用下载的九列课程模板')
    rows=[]
    if len(records)>1001:
        raise FileError('一次最多导入 1000 行课程',413)
    for line,values in records[1:]:
        if not any(value.strip() for value in values):
            continue
        errors=[]
        if len(values)!=len(header):
            rows.append({'line':line,'errors':[{'field':'整行','reason':'列数与表头不一致'}]})
            continue
        raw=dict(zip(header,[value.strip() for value in values]))
        course={'id':uuid.uuid4().hex,'name':raw['课程名称'],'teacher':raw['教师'],'room':raw['教室'],
                'day':DAYS.get(raw['星期'],-1),'start':raw['开始时间'],'end':raw['结束时间'],
                'parity':PARITY.get(raw['单双周'])}
        for field,label in [('name','课程名称'),('teacher','教师'),('room','教室')]:
            if (field=='name' and not course[field]) or len(course[field])>100 or any(ord(c)<32 for c in course[field]):
                errors.append({'field':label,'reason':'不能为空（教师、教室可空），最长 100 字且不能含换行或控制字符'})
        if course['day']==-1:errors.append({'field':'星期','reason':'请填写周一至周日'})
        if course['parity'] is None:errors.append({'field':'单双周','reason':'请填写每周、单周或双周'})
        for field,label in [('start','开始时间'),('end','结束时间')]:
            if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',course[field]):
                errors.append({'field':label,'reason':'请使用 HH:MM，例如 08:00；不能用节次代替时间'})
        for field,label in [('from','开始周'),('to','结束周')]:
            value=raw[label]
            if not re.fullmatch('[0-9]{1,2}',value) or not 1<=int(value)<=term['weeks']:
                errors.append({'field':label,'reason':f'必须是 1 至 {term["weeks"]} 的整数'})
                course[field]=0
            else:course[field]=int(value)
        if not errors:
            if course['from']>course['to']:errors.append({'field':'结束周','reason':'结束周不能早于开始周'})
            if course['start']>=course['end']:errors.append({'field':'结束时间','reason':'必须晚于开始时间'})
        rows.append({'line':line,'course':course,'errors':errors})
    if not rows:raise FileError('文件没有课程行')
    return rows,encoding


def parse_csv(data,term):
    records,encoding=attachments.csv_rows(data)
    return parse_records(records,encoding,term)


def parse_xlsx(data,term):
    records,encoding=attachments.xlsx_rows(data)
    rows,encoding=parse_records(records,encoding,term)
    return rows,encoding


def preview(user_id,data):
    item,path=attachments.owned_file(user_id,data.get('file_id'))
    extension=item['name'].lower().rsplit('.',1)[-1]
    if extension not in ('csv','xlsx'):
        raise FileError('请选择 CSV 或 Excel XLSX 文件')
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        state=storage.read_state(user_id)
        semesters.check_revision(db,user_id,data.get('revision'))
        semesters.sync_current(db,user_id,state)
        target=semesters.get(db,user_id,data.get('semester_id'))
        if not target['semester']['start']:raise FileError('请先设置目标学期的首周日期')
        raw=path.read_bytes()
        rows,encoding=parse_xlsx(raw,target['semester']) if extension=='xlsx' else parse_csv(raw,target['semester'])
        current=target['courses']
        by_id={course['id']:course for course in current}
        seen={signature(course):course for course in current}
        accepted=[]
        for row in rows:
            if row['errors']:
                row.update(default_action='invalid',conflicts=[])
                continue
            course=row['course']; sig=signature(course); row['signature']=sig
            if sig in seen:
                row.update(default_action='duplicate',conflicts=[],duplicate_of=seen[sig]['id'])
                continue
            old=db.execute('SELECT * FROM course_import_sources WHERE user_id=? AND semester_id=? AND signature=?',
                           (user_id,target['id'],sig)).fetchone()
            conflicts=[{'course':other,'reason':'上课时间在有效周次重叠'} for other in current if overlaps(course,other)]
            if old and old['course_id'] in by_id and signature(by_id[old['course_id']])!=sig:
                modified=by_id[old['course_id']]
                if not any(c['course']['id']==modified['id'] for c in conflicts):
                    conflicts.append({'course':modified,'reason':'此前导入的课程已被手动修改'})
            for prior in accepted:
                if overlaps(course,prior['course']):
                    conflicts.append({'course':prior['course'],'reason':f'与文件第 {prior["line"]} 行重叠','import_line':prior['line']})
            row.update(conflicts=conflicts,default_action='skip' if conflicts else 'add')
            seen[sig]=course
            if not conflicts:accepted.append(row)
        report={'rows':rows,'encoding':encoding,'semester':target['semester'],'semester_id':target['id'],
                'revision':state['revision'],'has_errors':any(row['errors'] for row in rows)}
        identifier=uuid.uuid4().hex
        db.execute('INSERT INTO course_import_batches VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (identifier,user_id,target['id'],item['id'],item['sha256'],state['revision'],
                    json.dumps(report,ensure_ascii=False),None,'preview',int(time.time())+1800,None))
    return {'preview_id':identifier,**report}


def batch(db,user_id,identifier):
    row=db.execute('SELECT * FROM course_import_batches WHERE id=? AND user_id=?',(identifier,user_id)).fetchone()
    if not row:raise FileError('导入预览不存在或无权访问',404)
    if row['status']!='committed' and row['expires_at']<=int(time.time()):
        raise FileError('导入预览已过期，请重新预览',409)
    return row


def check_file(row,user_id):
    item,path=attachments.owned_file(user_id,row['file_id'])
    if item['sha256']!=row['file_hash'] or hashlib.sha256(path.read_bytes()).hexdigest()!=row['file_hash']:
        raise FileError('源文件已变化，请重新上传预览',409)


def affected_events(term,courses,events):
    found=[]
    for event in events:
        if event['done']:continue
        value=date.fromisoformat(event['date']);week=(value-date.fromisoformat(term['start'])).days//7+1
        for course in courses:
            if (course['from']<=week<=course['to'] and (course['parity']=='all' or (week%2==1)==(course['parity']=='odd'))
                    and (value.weekday()+1)%7==course['day'] and event['start']<course['end'] and course['start']<event['end']):
                found.append({'name':event['name'],'date':event['date'],'start':event['start'],'end':event['end'],'course':course['name']})
    return found


def plan(user_id,data):
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=batch(db,user_id,data.get('preview_id'))
        if row['status']=='committed':raise FileError('该导入已经完成',409)
        semesters.check_revision(db,user_id,row['revision'])
        check_file(row,user_id)
        report=json.loads(row['report_json'])
        if report['has_errors']:raise FileError('请先修正所有错误行后重新上传，不会导入半份课表')
        target=semesters.get(db,user_id,row['semester_id'])
        courses=list(target['courses']); changes=[]; skipped=[]; source_links=[]
        choices=data.get('choices',{})
        if not isinstance(choices,dict) or set(choices)-{str(r['line']) for r in report['rows']}:
            raise FileError('导入选择无效')
        removed_ids=set()
        for entry in report['rows']:
            choice=choices.get(str(entry['line']),{'action':entry['default_action']})
            if not isinstance(choice,dict):raise FileError('导入选择无效')
            action=choice.get('action')
            if entry['default_action']=='duplicate':
                if action not in ('duplicate','skip'):raise FileError('重复课程不能再次添加')
                skipped.append(entry['line']);continue
            if action=='skip':skipped.append(entry['line']);continue
            if action not in ('add','replace'):raise FileError('请选择添加、跳过或明确替换')
            course=dict(entry['course']);removed=[]
            if action=='replace':
                ids=choice.get('replace_ids',[])
                allowed={c['course']['id'] for c in entry['conflicts'] if 'import_line' not in c}
                if not isinstance(ids,list) or not ids or any(not isinstance(i,str) for i in ids) or not set(ids)<=allowed:
                    raise FileError(f'第 {entry["line"]} 行替换对象无效')
                if set(ids)&removed_ids:raise FileError('同一门已有课程不能被多行重复替换')
                removed=[c for c in courses if c['id'] in ids]
                if len(removed)!=len(set(ids)):raise FileError('待替换课程已变化，请重新预览',409)
                removed_ids.update(ids)
                courses=[c for c in courses if c['id'] not in ids]
                if len(ids)==1:course['id']=ids[0]
            if any(signature(course)==signature(c) for c in courses):
                skipped.append(entry['line']);continue
            conflict=next((c for c in courses if overlaps(course,c)),None)
            if conflict:raise FileError(f'第 {entry["line"]} 行仍与「{conflict["name"]}」重叠，请跳过或明确选择替换')
            courses.append(course)
            changes.append({'line':entry['line'],'action':action,'course':course,'removed':removed})
            source_links.append({'signature':entry['signature'],'course':course})
        semesters.validate_term(target['semester'],courses)
        events=affected_events(target['semester'],[c['course'] for c in changes],storage.read_state(user_id)['events'])
        result={'courses':courses,'changes':changes,'skipped_lines':skipped,'source_links':source_links,
                'event_conflicts':events,'semester':target['semester'],'requires_replacement_confirmation':any(c['removed'] for c in changes)}
        # Each plan is immutable; another tab planning the same preview cannot alter it.
        plan_id=uuid.uuid4().hex
        db.execute('INSERT INTO course_import_batches VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (plan_id,user_id,row['semester_id'],row['file_id'],row['file_hash'],row['revision'],row['report_json'],
                    json.dumps(result,ensure_ascii=False),'planned',row['expires_at'],None))
    return {'plan_id':plan_id,**result}


def confirm(user_id,data):
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=batch(db,user_id,data.get('plan_id'))
        if row['status']=='committed':return json.loads(row['result_json'])
        if row['status']!='planned':raise FileError('请先生成最终变更预览')
        semesters.check_revision(db,user_id,row['revision'])
        check_file(row,user_id)
        result=json.loads(row['plan_json'])
        if result['requires_replacement_confirmation'] and data.get('confirm_replace') is not True:
            raise FileError('替换已有课程需要单独勾选确认')
        if result['event_conflicts'] and data.get('confirm_event_conflicts') is not True:
            raise FileError('请确认已看到受影响的个人日程')
        target=semesters.get(db,user_id,row['semester_id'])
        semesters.validate_term(target['semester'],result['courses'])
        if result['changes']:
            if semesters.current_id(db,user_id)==target['id']:
                state=storage.read_state(user_id);state['courses']=result['courses']
                storage.write_state_in_transaction(state,user_id,db)
            else:
                db.execute('UPDATE user_semesters SET courses_json=? WHERE id=? AND user_id=?',
                           (json.dumps(result['courses'],ensure_ascii=False),target['id'],user_id))
                db.execute('UPDATE app_settings SET revision=revision+1 WHERE user_id=?',(user_id,))
            for item in result['source_links']:
                db.execute('INSERT INTO course_import_sources VALUES (?,?,?,?,?) ON CONFLICT(user_id,semester_id,signature) DO UPDATE SET course_id=excluded.course_id,original_json=excluded.original_json',
                           (user_id,target['id'],item['signature'],item['course']['id'],json.dumps(item['course'],ensure_ascii=False)))
        receipt={'ok':True,'changed':len(result['changes']),'skipped':len(result['skipped_lines']),
                 'semester_id':target['id'],'revision':db.execute('SELECT revision FROM app_settings WHERE user_id=?',(user_id,)).fetchone()[0]}
        db.execute("UPDATE course_import_batches SET status='committed',result_json=? WHERE id=? AND user_id=?",
                   (json.dumps(receipt),row['id'],user_id))
    return receipt


def cancel(user_id,identifier):
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=batch(db,user_id,identifier)
        if row['status']=='committed':raise FileError('已完成的导入不能通过取消预览撤销',409)
        db.execute('DELETE FROM course_import_batches WHERE id=? AND user_id=?',(identifier,user_id))
    return {'ok':True}
