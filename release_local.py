"""Explicit file allowlist: never recursively package the working directory."""
from pathlib import Path
import hashlib
import json
import zipfile

ROOT=Path(__file__).resolve().parent
FILES=(
 'start-study.cmd','study_setup.py','study_launcher.py','configure-local-agent.cmd',
 'local_test.py','local_compat.py','local_ark.py','backup_bundle.py',
 'server.py','config.py','accounts.py','storage.py','validation.py','proxy_security.py',
 'attachments.py','object_store.py','mailer.py','model_config.py','semesters.py',
 'course_import.py','course_agent_import.py','calendar_agent.py','task_planner.py','reminders.py','local_ocr_windows.ps1',
 'index.html','app.js','styles.css','calendar.css','auth.js','auth.css','files.js','files.css',
 'agent.js','tasks.js','tasks.css','reminders.js','reminders.css','course-import-template.csv','course-import-example.csv',
 'requirements.txt','requirements.lock.txt','本地版使用说明.md',
)


def build():
    manifest={'release':'round8-recurring-local-2','scope':'synthetic-only','files':[]}
    payloads={}
    for name in FILES:
        path=ROOT/name
        if path.is_symlink() or path.is_junction() or not path.is_file() or path.stat().st_nlink!=1:
            raise ValueError('发布白名单文件缺失或不安全：'+name)
        data=path.read_bytes();payloads[name]=data
        manifest['files'].append({'name':name,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    output=ROOT/'dist'/'xuexu-local-round8.zip'
    if output.parent.is_symlink() or output.parent.is_junction():raise ValueError('dist 不能是链接')
    output.parent.mkdir(exist_ok=True)
    if output.exists():raise ValueError('交付包已存在，拒绝覆盖；请人工保留上一份后使用新的发布名。')
    with zipfile.ZipFile(output,'x',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,data in payloads.items():archive.writestr(name,data)
        archive.writestr('RELEASE-MANIFEST.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    print(json.dumps({'package':str(output),'files':len(FILES),'bytes':output.stat().st_size,
                      'sha256':hashlib.sha256(output.read_bytes()).hexdigest()},ensure_ascii=True))
    return output


if __name__=='__main__':build()
