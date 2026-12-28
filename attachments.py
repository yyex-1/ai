"""Private immutable local attachments, quota reservations and crash recovery."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import csv
import hashlib
import io
import logging
import os
from pathlib import Path
import re
import time
import uuid
import warnings
import tempfile
import posixpath
import zipfile
import xml.etree.ElementTree as ET

import storage
import object_store


class FileError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Policy:
    single: int
    user: int
    site: int


def policy():
    values = []
    for key, default in [('FILE_MAX_BYTES',5_000_000),('USER_FILE_QUOTA_BYTES',10_000_000),
                         ('SITE_FILE_QUOTA_BYTES',300_000_000)]:
        try:
            value = int(os.getenv(key,str(default)))
        except ValueError as exc:
            raise FileError(f'{key} 必须是正整数',503) from exc
        if not 0 < value <= 2_000_000_000:
            raise FileError(f'{key} 超出允许范围',503)
        values.append(value)
    return Policy(*values)


def root():
    if object_store.enabled():
        return Path(os.getenv('UPLOAD_STAGING_ROOT', str(Path(tempfile.gettempdir())/'xuexu-upload-staging'))).resolve()
    return Path(os.getenv('FILE_STORAGE_ROOT',str(storage.DB_PATH.parent/'attachments'))).resolve()


def path_for(identifier, temporary=False):
    if not isinstance(identifier,str) or not re.fullmatch('[0-9a-f]{32}',identifier):
        raise FileError('文件不存在',404)
    if object_store.enabled() and not temporary:
        raise FileError('云端附件只保存在私有对象存储，不使用本地文件回退',503)
    return root()/('pending' if temporary else 'objects')/identifier


def initialize():
    policy()
    if object_store.enabled():
        object_store.check_private()
    for part in (('pending',) if object_store.enabled() else ('objects','pending')):
        (root()/part).mkdir(parents=True,exist_ok=True)
    with closing(storage.connect()) as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL, mime TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL CHECK(size>=0), sha256 TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL CHECK(status IN ('pending','ready','deleting')),
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS attachment_owner ON attachments(user_id,status);
        ''')
    recover()


def filename(value):
    if (not isinstance(value,str) or not value or len(value)>180 or value!=value.strip()
            or value in ('.','..') or value.endswith('.')
            or any(ord(c)<32 or ord(c)==127 or 0xD800<=ord(c)<=0xDFFF for c in value)
            or re.search(r'[/\\:<>|?*\u202a-\u202e\u2066-\u2069]',value)):
        raise FileError('文件名无效：不能含路径、控制字符或特殊方向字符')
    if Path(value).suffix.lower() not in {'.jpg','.jpeg','.png','.webp','.pdf','.csv','.xlsx'}:
        raise FileError('仅支持 JPG/JPEG、PNG、WebP、PDF、CSV 和 Excel XLSX',415)
    return value


def usage(db,user_id):
    personal=db.execute('SELECT COALESCE(SUM(size),0) FROM attachments WHERE user_id=?',(user_id,)).fetchone()[0]
    total=db.execute('SELECT COALESCE(SUM(size),0) FROM attachments').fetchone()[0]
    return personal,total


def begin_upload(user_id,name,length=None):
    name=filename(name)
    limits=policy()
    if length is not None and (isinstance(length,bool) or not isinstance(length,int) or length<=0):
        raise FileError('文件不能为空，上传长度必须是正整数')
    reserved=limits.single if length is None else length
    if reserved>limits.single:
        raise FileError('文件超过单文件大小上限',413)
    identifier=uuid.uuid4().hex
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        personal,total=usage(db,user_id)
        if personal+reserved>limits.user:
            raise FileError('个人文件容量不足，请自行删除不再需要的文件',413)
        if total+reserved>limits.site:
            raise FileError('全站文件容量已满，请联系维护者；不会自动删除旧文件',413)
        db.execute('INSERT INTO attachments(id,user_id,name,size,status,created_at) VALUES (?,?,?,?,?,?)',
                   (identifier,user_id,name,reserved,'pending',int(time.time())))
    return identifier,reserved


def decode_csv(data):
    for encoding in ('utf-8-sig','gb18030'):
        try:
            text=data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if any(ord(c)<32 and c not in '\r\n\t' for c in text):
            raise FileError('CSV 含二进制或控制字符，请导出为文本 CSV',415)
        return text,('UTF-8' if encoding=='utf-8-sig' else 'GB18030')
    raise FileError('CSV 编码不支持，请使用 UTF-8、UTF-8 BOM 或 GB18030',415)


def csv_rows(data):
    text,encoding=decode_csv(data)
    try:
        rows=[]
        reader=csv.reader(io.StringIO(text,newline=''),strict=True)
        for row in reader:
            if reader.line_num>25_000 or len(row)>200 or any(len(cell)>20_000 for cell in row):
                raise FileError('CSV 行数、列数或单元格过大',413)
            rows.append((reader.line_num,row))
        if not rows:
            raise FileError('CSV 不能为空')
        return rows,encoding
    except csv.Error as exc:
        raise FileError('CSV 语法错误，请检查引号和逗号') from exc


def xlsx_rows(data,max_columns=9,expand_merged=False):
    """Read one visible, formula-free .xlsx sheet without extracting files."""
    main='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    office_rel='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    package_rel='http://schemas.openxmlformats.org/package/2006/relationships'
    ns={'m':main,'r':office_rel,'p':package_rel}
    def xml_member(archive,name,limit=5_000_000):
        try:raw=archive.read(name)
        except KeyError as exc:raise FileError('Excel 文件缺少工作簿内容，请另存为 .xlsx 后重试',415) from exc
        if len(raw)>limit or b'\x00' in raw or b'<!doctype' in raw.lower() or b'<!entity' in raw.lower():
            raise FileError('Excel 文件结构过大或不安全，无法导入',415)
        try:return ET.fromstring(raw)
        except ET.ParseError as exc:raise FileError('Excel 文件结构损坏，请在表格软件中修复后重试',415) from exc
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos=archive.infolist();names=[item.filename for item in infos]
            if len(infos)>128 or len(names)!=len(set(names)) or sum(item.file_size for item in infos)>20_000_000:
                raise FileError('Excel 文件包含过多或过大的内容',413)
            if any(name.startswith('/') or '..' in name.split('/') or '\\' in name or
                   name.startswith('xl/externalLinks/') or name.endswith('vbaProject.bin') or name=='xl/connections.xml'
                   for name in names):
                raise FileError('Excel 文件包含不支持的外部链接或宏内容',415)
            workbook=xml_member(archive,'xl/workbook.xml')
            relationships=xml_member(archive,'xl/_rels/workbook.xml.rels')
            if any(item.attrib.get('TargetMode')=='External' for item in relationships):
                raise FileError('Excel 文件包含不支持的外部链接',415)
            rels={item.attrib.get('Id'):item.attrib.get('Target','') for item in relationships.findall('p:Relationship',ns)}
            sheets=workbook.findall('m:sheets/m:sheet',ns)
            visible=[sheet for sheet in sheets if sheet.attrib.get('state','visible')=='visible']
            if len(visible)!=1:
                raise FileError('每个 Excel 文件请只保留一个可见工作表，其他表格请另存为单独文件')
            rel_id=visible[0].attrib.get('{'+office_rel+'}id');target=rels.get(rel_id,'')
            if not target or '\\' in target or '..' in target.split('/'):
                raise FileError('Excel 工作表路径无效',415)
            sheet_path=posixpath.normpath(target.lstrip('/') if target.startswith('/') else posixpath.join('xl',target))
            if not sheet_path.startswith('xl/worksheets/') or not sheet_path.endswith('.xml'):
                raise FileError('Excel 工作表路径无效',415)
            shared=[]
            if 'xl/sharedStrings.xml' in names:
                strings=xml_member(archive,'xl/sharedStrings.xml',8_000_000)
                shared=[''.join((node.text or '') for node in item.iter('{'+main+'}t')) for item in strings.findall('m:si',ns)]
            root=xml_member(archive,sheet_path,8_000_000)
            rows=[];previous_row=0
            for row in root.findall('.//m:sheetData/m:row',ns):
                row_number=int(row.attrib.get('r',len(rows)+1))
                if row_number<=previous_row:raise FileError('Excel 行号无效或重复',415)
                previous_row=row_number
                if row_number>1001:raise FileError('一次最多导入 1000 行课程',413)
                cells=[];seen_columns=set()
                for cell in row.findall('m:c',ns):
                    ref=cell.attrib.get('r','');match=re.fullmatch(r'([A-Z]{1,3})[0-9]+',ref)
                    if not match or int(ref[len(match.group(1)):])!=row_number:raise FileError('Excel 单元格位置无效',415)
                    column=0
                    for char in match.group(1):column=column*26+ord(char)-64
                    if column>max_columns:raise FileError(f'第 {row_number} 行超过允许的 {max_columns} 列')
                    if column in seen_columns:raise FileError(f'第 {row_number} 行单元格重复',415)
                    seen_columns.add(column)
                    while len(cells)<column:cells.append('')
                    if cell.find('m:f',ns) is not None:raise FileError(f'第 {row_number} 行含公式，请复制为数值后再导入')
                    kind=cell.attrib.get('t','n');value_node=cell.find('m:v',ns)
                    if kind=='inlineStr':value=''.join(node.text or '' for node in cell.findall('.//m:t',ns))
                    elif value_node is None:value=''
                    elif kind=='s':
                        try:
                            index=int(value_node.text)
                            if index<0:raise ValueError
                            value=shared[index]
                        except (ValueError,IndexError,TypeError) as exc:raise FileError(f'第 {row_number} 行共享字符串索引无效',415) from exc
                    elif kind in ('str','e'):value=value_node.text or ''
                    elif kind=='b':value='TRUE' if value_node.text=='1' else 'FALSE'
                    else:
                        value=value_node.text or ''
                        if rows and rows[0][1][column-1].strip() in ('开始时间','结束时间') and value:
                            try:number=float(value)
                            except ValueError:pass
                            else:
                                if 0<=number<1:
                                    minutes=round(number*1440);value=f'{minutes//60:02d}:{minutes%60:02d}'
                    if len(value)>20_000:raise FileError(f'第 {row_number} 行单元格内容过长',413)
                    cells[column-1]=value
                if len(rows)>=1001:raise FileError('一次最多导入 1000 行课程',413)
                rows.append((row_number,cells+['']*(max_columns-len(cells))))
            if expand_merged:
                row_map={number:values for number,values in rows}
                merges=root.find('m:mergeCells',ns)
                if merges is not None and len(merges)>5000:raise FileError('Excel 合并区域过多，无法安全解析',413)
                def cell_position(ref):
                    match=re.fullmatch(r'([A-Z]{1,3})([0-9]+)',ref or '')
                    if not match:raise FileError('Excel 合并区域坐标无效',415)
                    col=0
                    for char in match.group(1):col=col*26+ord(char)-64
                    return int(match.group(2)),col-1
                if merges is not None:
                    for merged in merges:
                        parts=merged.attrib.get('ref','').split(':')
                        if len(parts)!=2:raise FileError('Excel 合并区域无效',415)
                        (r1,c1),(r2,c2)=map(cell_position,parts)
                        if r2>1001 or c2>=max_columns or r2<r1 or c2<c1 or (r2-r1+1)*(c2-c1+1)>2000:
                            raise FileError('Excel 合并区域超出支持范围',415)
                        anchor=row_map.get(r1,['']*max_columns)[c1]
                        if anchor:
                            for rr in range(r1,r2+1):
                                values=row_map.setdefault(rr,['']*max_columns)
                                for cc in range(c1,c2+1):
                                    if not values[cc]:values[cc]=anchor
                rows=sorted(row_map.items())
            if not rows:raise FileError('Excel 工作表为空')
            return rows,'Excel (.xlsx)'
    except FileError:raise
    except (zipfile.BadZipFile,zipfile.LargeZipFile,OSError,ValueError,ET.ParseError) as exc:
        raise FileError('Excel 文件无效或已损坏，请另存为 .xlsx 后重试',415) from exc


def validate_contents(path,name):
    ext=Path(name).suffix.lower()
    if ext=='.csv':
        csv_rows(path.read_bytes())
        return 'text/csv; charset=utf-8'
    if ext=='.xlsx':
        xlsx_rows(path.read_bytes())
        return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    if ext=='.pdf':
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise FileError('PDF 校验组件尚未安装，请联系维护者完成依赖安装',503) from exc
        logging.getLogger('pypdf').setLevel(logging.ERROR)
        try:
            with path.open('rb') as stream:
                if not re.fullmatch(rb'%PDF-(?:1\.[0-7]|2\.0)',stream.read(8)):
                    raise ValueError
                stream.seek(0)
                reader=PdfReader(stream,strict=True)
                if not reader.is_encrypted and not 1<=len(reader.pages)<=2000:
                    raise ValueError
        except Exception as exc:
            raise FileError('文件不是可识别的 PDF，或 PDF 已损坏',415) from exc
        return 'application/pdf'
    try:
        from PIL import Image,UnidentifiedImageError
    except ImportError as exc:
        raise FileError('图片校验组件尚未安装，请联系维护者完成依赖安装',503) from exc
    expected={'.jpg':'JPEG','.jpeg':'JPEG','.png':'PNG','.webp':'WEBP'}[ext]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(path) as image:
                if image.format!=expected or image.width*image.height>20_000_000:
                    raise ValueError
                image.verify()
            with Image.open(path) as image:
                frames=getattr(image,'n_frames',1)
                if frames>100 or frames*image.width*image.height>40_000_000:
                    raise ValueError
                for frame in range(frames):
                    image.seek(frame)
                    image.load()
    except (ValueError,OSError,UnidentifiedImageError,Image.DecompressionBombError,Image.DecompressionBombWarning) as exc:
        raise FileError('图片类型与后缀不一致、文件损坏或解码尺寸过大',415) from exc
    return {'JPEG':'image/jpeg','PNG':'image/png','WEBP':'image/webp'}[expected]


def public(row):
    return {key:row[key] for key in ('id','name','mime','size','sha256','created_at')}


def finish_upload(identifier,user_id,actual_size):
    temporary=path_for(identifier,True)
    with closing(storage.connect()) as db:
        row=db.execute('SELECT * FROM attachments WHERE id=? AND user_id=? AND status=?',
                       (identifier,user_id,'pending')).fetchone()
    if row is None:
        raise FileError('上传已失效，请重新上传',409)
    if not 0<actual_size<=row['size'] or temporary.stat().st_size!=actual_size:
        raise FileError('上传内容长度不符，文件未保存')
    mime=validate_contents(temporary,row['name'])
    digest=hashlib.sha256(temporary.read_bytes()).hexdigest()
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        current=db.execute('SELECT status FROM attachments WHERE id=? AND user_id=?',(identifier,user_id)).fetchone()
        if not current or current['status']!='pending':
            raise FileError('上传状态已改变，请重新上传',409)
        if object_store.enabled():
            # Advisory transaction lock also coordinates paired backups/deletes.
            object_store.put(identifier,temporary.read_bytes(),mime)
        else:
            os.replace(temporary,path_for(identifier))
        db.execute("UPDATE attachments SET mime=?,size=?,sha256=?,status='ready' WHERE id=? AND user_id=?",
                   (mime,actual_size,digest,identifier,user_id))
        result=public(db.execute('SELECT * FROM attachments WHERE id=?',(identifier,)).fetchone())
    if object_store.enabled():
        temporary.unlink(missing_ok=True)
    return result


def abort_upload(identifier,user_id):
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT status FROM attachments WHERE id=? AND user_id=?',(identifier,user_id)).fetchone()
        if not row or row['status']!='pending':
            return
        if object_store.enabled():
            # A timed-out put may have reached storage. Retain reservation if
            # compensating deletion cannot be confirmed; recover() retries later.
            object_store.delete(identifier)
            path_for(identifier,True).unlink(missing_ok=True)
        else:
            for temporary in (True,False):
                path_for(identifier,temporary).unlink(missing_ok=True)
        db.execute('DELETE FROM attachments WHERE id=? AND user_id=?',(identifier,user_id))


def list_files(user_id):
    with closing(storage.connect()) as db:
        rows=db.execute("SELECT * FROM attachments WHERE user_id=? AND status='ready' ORDER BY created_at DESC,id",(user_id,)).fetchall()
        personal,_=usage(db,user_id)
    limits=policy()
    return {'files':[public(row) for row in rows],
            'quota':{'used':personal,'limit':limits.user,'single':limits.single,'site_limit':limits.site}}


def owned_file(user_id,identifier):
    if not isinstance(identifier,str) or not re.fullmatch('[0-9a-f]{32}',identifier):
        raise FileError('文件不存在或无权访问',404)
    with closing(storage.connect()) as db:
        row=db.execute("SELECT * FROM attachments WHERE id=? AND user_id=? AND status='ready'",(identifier,user_id)).fetchone()
    if row is None:
        raise FileError('文件不存在或无权访问',404)
    if object_store.enabled():
        return public(row),RemoteFile(row)
    path=path_for(identifier)
    if path.is_symlink() or not path.is_file():
        raise FileError('文件内容暂时不可用，请联系维护者',503)
    return public(row),path


class RemoteFile:
    """Permission checked before construction. No local copy retained on read."""
    def __init__(self,row):
        self.identifier,self.size,self.sha256=row['id'],row['size'],row['sha256']

    def read_bytes(self):
        return object_store.get(self.identifier,self.size,self.sha256)


def delete_file(user_id,identifier):
    if not isinstance(identifier,str) or not re.fullmatch('[0-9a-f]{32}',identifier):
        raise FileError('文件不存在或无权访问',404)
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT status FROM attachments WHERE id=? AND user_id=?',(identifier,user_id)).fetchone()
        if row is None:
            raise FileError('文件不存在或无权访问',404)
        if row['status']=='pending':
            raise FileError('该文件仍在上传，请稍后再试',409)
        db.execute("UPDATE attachments SET status='deleting' WHERE id=? AND user_id=?",(identifier,user_id))
    # Keep the reservation until unlink succeeds. A crash is recovered on startup.
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        try:
            if object_store.enabled():
                object_store.delete(identifier)
            else:
                path_for(identifier).unlink(missing_ok=True)
        except OSError as exc:
            raise FileError('文件删除暂未完成，容量仍保留，请稍后重试',503) from exc
        db.execute("DELETE FROM attachments WHERE id=? AND user_id=? AND status='deleting'",(identifier,user_id))
    return {'ok':True}


def recover():
    """Remove failed uploads, never ready user files; safe with other workers."""
    with closing(storage.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute("SELECT id,user_id,status FROM attachments WHERE status='deleting' OR (status='pending' AND created_at<?)",
                        (int(time.time())-3600,)).fetchall()
        for row in rows:
            try:
                if object_store.enabled():
                    object_store.delete(row['id'])
                else:
                    path_for(row['id']).unlink(missing_ok=True)
                path_for(row['id'],True).unlink(missing_ok=True)
            except (OSError,object_store.StoreUnavailable):
                continue
            db.execute('DELETE FROM attachments WHERE id=?',(row['id'],))
