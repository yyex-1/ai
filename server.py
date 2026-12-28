"""FastAPI backend for separate user accounts and persistent study data."""
from __future__ import annotations

import argparse
import asyncio
import errno
import hmac
import json
import logging
import os
import socket
import sqlite3
import webbrowser
from contextlib import asynccontextmanager, closing
from urllib.parse import unquote, quote

import config
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool

import accounts
import mailer
import model_config
import storage
import attachments
import semesters
import course_import
import object_store
import calendar_agent
import course_agent_import
import reminders
import task_planner
from storage import ROOT, DB_PATH, StaleStateError, initialize_database, read_state, write_state
from validation import validate_state
from proxy_security import TrustedProxyMiddleware

DEFAULT_PORT = 8765
MAX_BODY = 1_000_000
PRODUCTION = os.getenv("APP_ENV") == "production"
COOKIE_NAME = "__Host-xuexu_session" if PRODUCTION else "xuexu_session"


@asynccontextmanager
async def lifespan(app):
    if os.getenv('LOCAL_TEST_ONLY') == 'true':
        import local_test
        local_test.validate_runtime()
    config.validate_runtime()
    issue = mailer.configuration_issue() if config.email_auth_enabled() else None
    if issue:
        logging.warning('邮件功能不可用：%s', issue)
    initialize_database()
    attachments.initialize()
    semesters.initialize()
    course_import.initialize()
    calendar_agent.initialize()
    course_agent_import.initialize()
    reminders.initialize()
    task_planner.initialize()
    if os.getenv('STORAGE_BACKEND') == 'postgres':
        import pg_backend
        pg_backend.lock_down()
    yield


app = FastAPI(title="学序 API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
allowed_hosts = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost,testserver").split(",") if h.strip()]
app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
app.add_middleware(TrustedProxyMiddleware, networks=config.trusted_proxies())

if os.getenv('STORAGE_BACKEND') == 'postgres':
    import pg_backend

    @app.exception_handler(pg_backend.BackendUnavailable)
    async def postgres_error(request, exc):
        return JSONResponse({'error':str(exc)},status_code=503)


@app.exception_handler(object_store.StoreUnavailable)
async def object_storage_error(request,exc):
    return JSONResponse({'error':str(exc)},status_code=503)


@app.exception_handler(accounts.AccountError)
async def account_error(request, exc):
    headers = {'Retry-After':'600'} if exc.status == 429 else None
    return JSONResponse({"error":str(exc)}, status_code=exc.status, headers=headers)


@app.exception_handler(attachments.FileError)
async def file_error(request,exc):
    return JSONResponse({'error':str(exc)},status_code=exc.status)


@app.exception_handler(model_config.ModelConfigError)
async def model_config_error(request, exc):
    return JSONResponse({"error":str(exc)}, status_code=exc.status)


@app.exception_handler(calendar_agent.AgentError)
async def agent_error(request,exc):
    return JSONResponse({'error':str(exc)},status_code=exc.status)


@app.exception_handler(StaleStateError)
async def stale_error(request, exc):
    return JSONResponse({"error":"其他页面已保存更新，请刷新后再修改"}, status_code=409)


@app.exception_handler(ValueError)
async def validation_error(request, exc):
    return JSONResponse({"error":str(exc)}, status_code=400)


@app.exception_handler(sqlite3.Error)
async def database_error(request, exc):
    logging.error("Database request failed: %s", type(exc).__name__)
    return JSONResponse({"error":"数据操作失败，请稍后重试"}, status_code=500)


@app.middleware("http")
async def boundaries(request: Request, call_next):
    if request.method in ("POST","PUT","PATCH","DELETE"):
        origin = request.headers.get("origin")
        expected = (os.getenv("PUBLIC_BASE_URL") or str(request.base_url)).rstrip("/")
        if (origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"error":"请求来源不正确"}, status_code=403)
        if request.headers.get("x-xuexu-request") != "1":
            return JSONResponse({"error":"缺少请求校验"}, status_code=403)
        is_upload=request.method=='POST' and request.url.path in ('/api/files','/api/agent/courses/upload')
        expected_type='application/octet-stream' if is_upload else 'application/json'
        if request.headers.get("content-type", "").split(";")[0].strip() != expected_type:
            return JSONResponse({"error":"上传请使用文件二进制流" if is_upload else "请求须使用 JSON 格式"}, status_code=415)
        try:
            declared = int(request.headers.get("content-length","0"))
        except ValueError:
            return JSONResponse({"error":"请求长度无效"}, status_code=400)
        body_limit=attachments.policy().single if is_upload else MAX_BODY
        if declared < 0 or declared > body_limit:
            return JSONResponse({"error":"文件超过单文件大小上限" if is_upload else "请求超过 1 MB"}, status_code=413)
        if is_upload:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > body_limit:
                    return JSONResponse({"error":"文件超过单文件大小上限"}, status_code=413)
            request.state.body = bytes(body)
            # Keep Starlette's downstream request.stream() readable for /api/files,
            # whose atomic staging handler consumes the body itself.
            request._body = request.state.body
        else:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body)>MAX_BODY:
                    return JSONResponse({"error":"请求超过 1 MB"}, status_code=413)
            request.state.body = bytes(body)
    if os.getenv('LOCAL_TEST_ONLY') == 'true':
        path = request.url.path
        if path.startswith('/api/model/') or path.startswith('/api/agent/'):
            try:
                current_session(request)
            except accounts.AccountError as exc:
                return JSONResponse({'error': str(exc)}, status_code=exc.status, headers={'Cache-Control': 'no-store'})
            import local_ark
            agent_enabled = local_ark.enabled()
            course_import_local = (
                (request.method == 'GET' and path == '/api/agent/courses/history') or
                (request.method == 'POST' and path in {
                    '/api/agent/courses/upload','/api/agent/courses/preview',
                    '/api/agent/courses/plan','/api/agent/courses/confirm'}) or
                (request.method == 'POST' and len(path.split('/')) == 6 and
                 path.split('/')[1:4] == ['api','agent','courses'] and
                 len(path.split('/')[4]) == 32 and
                 all(c in '0123456789abcdef' for c in path.split('/')[4]) and
                 path.split('/')[5] in {'cancel','undo'})
            )
            if agent_enabled and path.startswith('/api/model/'):
                if request.method == 'GET' and path == '/api/model/config':
                    return JSONResponse(local_ark.status(), headers={'Cache-Control': 'no-store'})
                return JSONResponse({'error': '本机配置仅由后端读取。网页不能写入、测试或删除密钥；请使用本机配置工具。'}, status_code=403)
            if not agent_enabled and request.method == 'GET' and path == '/api/model/config':
                return JSONResponse({'configured': False, 'model_name': '', 'local_only': True,
                                     'message': '本轮本地版未启用模型，不需要填写密钥。'})
            if not agent_enabled and request.method == 'GET' and path == '/api/agent/history':
                return JSONResponse({'turns': [], 'model_configured': False, 'local_only': True})
            if not agent_enabled and not course_import_local:
                return JSONResponse({'error': '本轮本地版未启用智能体或模型配置，不会调用外部服务。'}, status_code=503)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    embed = os.getenv('MODELSCOPE_EMBED') == 'true' and os.getenv('DATA_SCOPE') == 'synthetic'
    ancestors = 'https://modelscope.cn https://www.modelscope.cn' if embed else "'none'"
    if not embed:
        response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = f"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors {ancestors}; base-uri 'self'; form-action 'self'"
    response.headers['X-Xuexu-Version'] = 'local-round8-recurring-2'
    if PRODUCTION:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


def payload(request):
    try:
        value = json.loads(request.state.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise accounts.AccountError("请求内容不是有效 JSON") from exc
    if not isinstance(value,dict):
        raise accounts.AccountError("请求内容必须是对象")
    return value


def current_session(request):
    session = accounts.session_for(request.cookies.get(COOKIE_NAME))
    if request.method != "GET" and not hmac.compare_digest(request.headers.get("x-csrf-token",""),session["csrf_token"]):
        raise accounts.AccountError("登录校验失效，请刷新页面",403)
    return session


def limit(request, action, identifier="", maximum=10):
    ip = request.client.host if request.client else "unknown"
    accounts.throttle(f"{action}:ip:{ip}",maximum)
    if isinstance(identifier,str) and identifier:
        accounts.throttle(f"{action}:id:{identifier.strip().lower()}",maximum)


def account_limit(request, action, identifier='', per_identifier=10, per_ip=100):
    """NAT-aware IP ceiling plus a much narrower account/recipient limit."""
    ip = request.client.host if request.client else 'unknown'
    accounts.throttle(f'{action}:ip:{ip}', per_ip)
    if isinstance(identifier, str) and identifier.strip():
        accounts.throttle(f'{action}:id:{identifier.strip().lower()}', per_identifier)


def login_response(request, user_id):
    accounts.revoke_session(request.cookies.get(COOKIE_NAME))
    token, csrf = accounts.new_session(user_id)
    response = JSONResponse({"user":accounts.public_user(user_id),"csrf_token":csrf,**auth_config()})
    embed = PRODUCTION and os.getenv('MODELSCOPE_EMBED') == 'true' and os.getenv('DATA_SCOPE') == 'synthetic'
    response.set_cookie(COOKIE_NAME,token,max_age=7*86400,httponly=True,secure=PRODUCTION,samesite="none" if embed else "lax",path="/")
    if embed:
        # CHIPS binds this cross-site embed cookie to the top-level site. CSRF
        # token + Origin + request marker checks remain mandatory.
        response.headers['set-cookie'] += '; Partitioned'
    return response


def deliver(user_id, email, purpose):
    require_email_auth()
    if not mailer.configured():
        raise accounts.AccountError("邮件服务尚未配置，暂时无法发送邮件",503)
    token = accounts.make_email_token(user_id,purpose,email,replace=False)
    try:
        mailer.send_token(email,purpose,token)
    except Exception as exc:
        with closing(storage.connect()) as db, db:
            db.execute("DELETE FROM account_tokens WHERE token_hash=?",(accounts.digest(token),))
        logging.error("Mail delivery failed: %s",type(exc).__name__)
        raise accounts.AccountError("邮件暂时发送失败，请稍后重试",503) from exc
    with closing(storage.connect()) as db, db:
        db.execute('DELETE FROM account_tokens WHERE user_id=? AND purpose=? AND token_hash<>?',
                   (user_id,purpose,accounts.digest(token)))


@app.get("/api/health")
def health():
    with closing(storage.connect()) as db:
        db.execute("SELECT 1").fetchone()
    return {"ok":True,"service":"xuexu","accounts":True}


@app.get("/api/auth/config")
def auth_config():
    return {"email_auth_enabled":config.email_auth_enabled(),"mail_configured":mailer.configured(),
            "registration_open":os.getenv('REGISTRATION_OPEN','true') == 'true'}


def require_email_auth():
    if not config.email_auth_enabled():
        raise accounts.AccountError('邮箱功能已停用，请使用用户名和密码登录；当前不支持自助找回密码',403)


@app.post("/api/auth/register")
def register(request: Request):
    if os.getenv('REGISTRATION_OPEN','true') != 'true':
        raise accounts.AccountError('当前为封闭测试，暂未开放注册',403)
    data = payload(request)
    email_enabled = config.email_auth_enabled()
    account_limit(request,'register',data.get('email') if email_enabled else data.get('username'),per_identifier=5,per_ip=75)
    ip = request.client.host if request.client else 'unknown'
    accounts.throttle(f'register:hour:{ip}',120,3600)
    accounts.throttle('register:global:hour',300,3600)
    if email_enabled and not data.get("email"):
        raise accounts.AccountError("注册时请填写邮箱")
    if not email_enabled and data.get('email') not in (None, ''):
        raise accounts.AccountError('当前注册无需邮箱，请移除邮箱后重试')
    user_id = accounts.create_user(data.get("username"),data.get("password"),
                                   data.get("email") if email_enabled else None,data.get("role", "student"))
    return login_response(request,user_id)


@app.post("/api/auth/login")
def login(request: Request):
    data=payload(request)
    account_limit(request,"login",data.get("identifier"),per_identifier=10,per_ip=120)
    return login_response(request,accounts.authenticate(data.get("identifier"),data.get("password")))


@app.get("/api/auth/me")
def me(request: Request):
    session=current_session(request)
    return {"user":accounts.public_user(session["user_id"]),"csrf_token":session["csrf_token"],**auth_config()}


@app.post("/api/auth/logout")
def logout(request: Request):
    current_session(request)
    accounts.revoke_session(request.cookies.get(COOKIE_NAME))
    response=JSONResponse({"ok":True})
    embed = PRODUCTION and os.getenv('MODELSCOPE_EMBED') == 'true' and os.getenv('DATA_SCOPE') == 'synthetic'
    response.delete_cookie(COOKIE_NAME,path="/",secure=PRODUCTION,httponly=True,samesite="none" if embed else "lax")
    if embed:
        response.headers['set-cookie'] += '; Partitioned'
    return response


@app.post("/api/auth/change-password")
def change_password(request: Request):
    session=current_session(request)
    limit(request,"password",str(session["user_id"]))
    data=payload(request)
    accounts.change_password(session["user_id"],data.get("current_password"),data.get("new_password"))
    return {"ok":True,"message":"密码已修改，请重新登录"}


@app.post("/api/auth/verify-email/request")
def request_verification(request: Request):
    require_email_auth()
    session=current_session(request)
    account_limit(request,"verify",str(session["user_id"]),per_identifier=5,per_ip=100)
    data=payload(request)
    user=accounts.public_user(session["user_id"])
    email=accounts.normalize_email(data.get("email") or user["email"])
    accounts.throttle(f'mail:recipient:{email}',5)
    if email != user["email"]:
        with closing(storage.connect()) as db:
            row=db.execute("SELECT password_hash FROM users WHERE id=?",(user["id"],)).fetchone()
        if not accounts.check_password(data.get("current_password"),row["password_hash"]):
            raise accounts.AccountError("绑定或更换邮箱需要正确的当前密码",403)
    deliver(user["id"],email,"verify")
    return {"ok":True,"message":"验证邮件已提交发信服务，请查看收件箱或垃圾邮件并打开验证链接"}


@app.post("/api/auth/verify-email")
def verify_email(request: Request):
    require_email_auth()
    account_limit(request,"verify-consume",payload(request).get('token'),per_identifier=10,per_ip=120)
    accounts.consume_email_token(payload(request).get("token"),"verify")
    return {"ok":True,"message":"邮箱验证成功，可以用邮箱登录和找回密码"}


@app.post("/api/auth/forgot-password")
def forgot_password(request: Request):
    require_email_auth()
    data=payload(request)
    email=accounts.normalize_email(data.get("email"))
    account_limit(request,"forgot",email,per_identifier=3,per_ip=100)
    accounts.throttle(f'mail:recipient:{email}',5)
    if not mailer.configured():
        raise accounts.AccountError("邮件服务尚未配置，暂时无法找回密码",503)
    with closing(storage.connect()) as db:
        user=db.execute("SELECT id FROM users WHERE email=? AND email_verified=1",(email,)).fetchone()
    # Send a real message for either case. A transport failure can be reported
    # honestly without its public status revealing whether an account exists.
    if user:
        deliver(user['id'],email,'reset')
    else:
        try:
            mailer.send_reset_notice(email)
        except Exception as exc:
            logging.error('Mail delivery failed: %s',type(exc).__name__)
            raise accounts.AccountError('邮件暂时发送失败，请稍后重试',503) from exc
    return {"ok":True,"message":"请求已处理，邮件已提交发信服务。请查看邮箱提示；只有已注册并验证的邮箱会收到有效重置链接。"}


@app.post("/api/auth/reset-password")
def reset_password(request: Request):
    require_email_auth()
    account_limit(request,"reset",payload(request).get('token'),per_identifier=5,per_ip=120)
    data=payload(request)
    accounts.consume_email_token(data.get("token"),"reset",data.get("new_password"))
    return {"ok":True,"message":"密码已重置，请重新登录"}


@app.get("/api/state")
def get_state(request: Request):
    return read_state(current_session(request)["user_id"])


@app.get('/api/reminders')
def reminder_inbox(request: Request):
    return reminders.inbox(current_session(request)['user_id'])


@app.post('/api/reminders/poll')
def reminder_poll(request: Request):
    return reminders.inbox(current_session(request)['user_id'], claim=True)


@app.post('/api/reminders/action')
def reminder_action(request: Request):
    return reminders.action(current_session(request)['user_id'], payload(request))


@app.post('/api/reminders/settings')
def reminder_settings(request: Request):
    return reminders.settings(current_session(request)['user_id'], payload(request))


@app.get('/api/tasks')
def task_list(request:Request):
    return task_planner.listing(current_session(request)['user_id'])


@app.post('/api/tasks/parse')
def task_parse(request:Request):
    user=current_session(request)['user_id']
    task_planner.invalidate_previews(user)
    return task_planner.parse_text(payload(request).get('message'))


@app.post('/api/tasks/preview')
def task_create_preview(request:Request):
    return task_planner.create_preview(current_session(request)['user_id'],payload(request))


@app.post('/api/tasks/change-preview')
def task_change_preview(request:Request):
    return task_planner.change_preview(current_session(request)['user_id'],payload(request))


@app.post('/api/tasks/extend-preview')
def task_extend_preview(request:Request):
    return task_planner.extend_preview(current_session(request)['user_id'],payload(request))


@app.post('/api/schedule/preview')
def schedule_preview(request:Request):
    return task_planner.schedule_preview(current_session(request)['user_id'],payload(request))


@app.post('/api/tasks/confirm')
def task_confirm(request:Request):
    return task_planner.confirm(current_session(request)['user_id'],payload(request))


@app.post('/api/tasks/cancel')
def task_cancel(request:Request):
    return task_planner.cancel(current_session(request)['user_id'],payload(request))


@app.post('/api/tasks/undo-preview')
def task_undo_preview(request:Request):
    return task_planner.undo_preview(current_session(request)['user_id'],payload(request))


@app.get('/api/files')
def get_files(request:Request):
    return attachments.list_files(current_session(request)['user_id'])


@app.post('/api/files')
async def upload_file(request:Request):
    user_id=current_session(request)['user_id']
    account_limit(request,'upload',str(user_id),per_identifier=40,per_ip=300)
    header=request.headers.get('x-file-name','')
    if len(header)>2200:
        raise attachments.FileError('文件名过长')
    try:
        name=unquote(header,encoding='utf-8',errors='strict')
    except UnicodeDecodeError as exc:
        raise attachments.FileError('文件名编码无效') from exc
    length=int(request.headers['content-length']) if 'content-length' in request.headers else None
    identifier,reserved=await run_in_threadpool(attachments.begin_upload,user_id,name,length)
    finished=False
    try:
        received=0
        async with asyncio.timeout(60):
            with attachments.path_for(identifier,True).open('xb') as stream:
                async for chunk in request.stream():
                    received+=len(chunk)
                    if received>reserved:
                        raise attachments.FileError('文件超过声明长度或单文件限制',413)
                    stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            if length is not None and received!=length:
                raise attachments.FileError('上传中断或内容长度不符')
            result=await run_in_threadpool(attachments.finish_upload,identifier,user_id,received)
            finished=True
            return {'ok':True,'file':result}
    except TimeoutError as exc:
        raise attachments.FileError('上传超时，请检查网络后重试',408) from exc
    finally:
        if not finished:
            await run_in_threadpool(attachments.abort_upload,identifier,user_id)


@app.get('/api/files/{identifier}/download')
def download_file(identifier:str,request:Request):
    item,path=attachments.owned_file(current_session(request)['user_id'],identifier)
    if object_store.enabled():
        return Response(path.read_bytes(),media_type='application/octet-stream',headers={
            'Content-Disposition':"attachment; filename*=UTF-8''"+quote(item['name'],safe='')})
    return FileResponse(path,filename=item['name'],media_type='application/octet-stream',content_disposition_type='attachment')


@app.get('/api/files/{identifier}/preview')
def preview_file(identifier:str,request:Request):
    item,path=attachments.owned_file(current_session(request)['user_id'],identifier)
    if item['mime'].startswith('image/'):
        if object_store.enabled():
            return Response(path.read_bytes(),media_type=item['mime'],headers={'Content-Disposition':'inline'})
        return FileResponse(path,media_type=item['mime'],content_disposition_type='inline')
    if item['mime'].startswith('text/csv'):
        rows,encoding=attachments.csv_rows(path.read_bytes())
        return {'encoding':encoding,'rows':[row for _,row in rows[:40]],'total_rows':len(rows)}
    raise attachments.FileError('该格式仅提供下载，请在你信任的阅读器中打开',415)


@app.delete('/api/files/{identifier}')
def delete_file(identifier:str,request:Request):
    return attachments.delete_file(current_session(request)['user_id'],identifier)


@app.get('/api/semesters')
def get_semesters(request:Request):
    return semesters.list_terms(current_session(request)['user_id'])


@app.post('/api/semesters')
def add_semester(request:Request):
    return semesters.create(current_session(request)['user_id'],payload(request))


@app.post('/api/semesters/{identifier}/select')
def select_semester(identifier:str,request:Request):
    return semesters.select(current_session(request)['user_id'],identifier,payload(request))


@app.patch('/api/semesters/{identifier}')
def edit_semester(identifier:str,request:Request):
    return semesters.edit(current_session(request)['user_id'],identifier,payload(request))


@app.delete('/api/semesters/{identifier}')
def delete_semester(identifier:str,request:Request):
    return semesters.delete(current_session(request)['user_id'],identifier,payload(request))


@app.get('/api/courses/import/template')
def course_template(request:Request,example:bool=False,format:str='csv'):
    current_session(request)
    if format=='xlsx':
        filename='course-import-example.xlsx' if example else 'course-import-template.xlsx'
        raw=course_import.xlsx_template(example)
        media='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    elif format=='csv':
        filename='course-import-example.csv' if example else 'course-import-template.csv'
        raw=b'\xef\xbb\xbf'+(ROOT/filename).read_bytes()
        media='text/csv; charset=utf-8'
    else:
        raise attachments.FileError('模板格式仅支持 CSV 或 XLSX')
    return Response(raw,media_type=media,
                    headers={'Content-Disposition':f'attachment; filename="{filename}"'})


@app.post('/api/courses/import/preview')
def preview_courses(request:Request):
    user_id=current_session(request)['user_id']
    account_limit(request,'course-preview',str(user_id),per_identifier=40,per_ip=300)
    return course_import.preview(user_id,payload(request))


@app.post('/api/courses/import/plan')
def plan_courses(request:Request):
    user_id=current_session(request)['user_id']
    account_limit(request,'course-plan',str(user_id),per_identifier=80,per_ip=600)
    return course_import.plan(user_id,payload(request))


@app.post('/api/courses/import/confirm')
def confirm_courses(request:Request):
    return course_import.confirm(current_session(request)['user_id'],payload(request))


@app.delete('/api/courses/import/{identifier}')
def cancel_course_import(identifier:str,request:Request):
    return course_import.cancel(current_session(request)['user_id'],identifier)


@app.put("/api/state")
def put_state(request: Request):
    session=current_session(request)
    return {"ok":True,"state":write_state(payload(request),session["user_id"])}


@app.get("/api/model/config")
def get_model_config(request: Request):
    return model_config.get_config(current_session(request)["user_id"])


@app.get('/api/agent/history')
def agent_history(request:Request):
    return calendar_agent.history(current_session(request)['user_id'])


@app.post('/api/agent/chat')
def agent_chat(request:Request):
    user_id=current_session(request)['user_id']
    accounts.throttle('agent-parse:'+str(user_id),12,600)
    return calendar_agent.propose(user_id,payload(request))


@app.post('/api/agent/confirm')
def agent_confirm(request:Request):
    return calendar_agent.confirm(current_session(request)['user_id'],payload(request))


@app.post('/api/agent/cancel')
def agent_cancel(request:Request):
    return calendar_agent.cancel(current_session(request)['user_id'],payload(request))


@app.post('/api/agent/reset')
def agent_reset(request:Request):
    current=current_session(request)['user_id']
    return calendar_agent.reset(current)


@app.get('/api/agent/courses/history')
def agent_course_history(request:Request):
    return course_agent_import.history(current_session(request)['user_id'])


@app.post('/api/agent/courses/upload')
def agent_course_upload(request:Request):
    user_id=current_session(request)['user_id']
    account_limit(request,'course-agent-upload',str(user_id),per_identifier=12,per_ip=120)
    header=request.headers.get('x-file-name','')
    if len(header)>800:raise attachments.FileError('课表文件名过长')
    try:name=unquote(header,encoding='utf-8',errors='strict')
    except UnicodeDecodeError as exc:raise attachments.FileError('课表文件名编码无效') from exc
    return course_agent_import.upload(user_id,name,request.state.body or b'')


@app.post('/api/agent/courses/preview')
def agent_course_preview(request:Request):
    user_id=current_session(request)['user_id']
    account_limit(request,'course-agent-preview',str(user_id),per_identifier=40,per_ip=240)
    return course_agent_import.preview(user_id,payload(request))


@app.post('/api/agent/courses/revise')
def agent_course_revise(request:Request):
    user_id=current_session(request)['user_id']
    accounts.throttle('course-agent-revise:'+str(user_id),12,600)
    return course_agent_import.revise(user_id,payload(request))


@app.post('/api/agent/courses/plan')
def agent_course_plan(request:Request):
    return course_agent_import.plan(current_session(request)['user_id'],payload(request))


@app.post('/api/agent/courses/confirm')
def agent_course_confirm(request:Request):
    return course_agent_import.confirm(current_session(request)['user_id'],payload(request))


@app.post('/api/agent/courses/{identifier}/cancel')
def agent_course_cancel(identifier:str,request:Request):
    return course_agent_import.cancel(current_session(request)['user_id'],identifier)


@app.post('/api/agent/courses/{identifier}/undo')
def agent_course_undo(identifier:str,request:Request):
    return course_agent_import.undo(current_session(request)['user_id'],identifier)


@app.put("/api/model/config")
def put_model_config(request: Request):
    user_id=current_session(request)["user_id"]
    limit(request,"model-config",str(user_id),maximum=12)
    data=payload(request)
    if data.get("provider", "volcengine") != "volcengine":
        raise model_config.ModelConfigError("当前仅支持火山方舟")
    return model_config.save_config(user_id,data.get("model_name"),data.get("api_key"))


@app.post("/api/model/test")
def test_model_config(request: Request):
    user_id=current_session(request)["user_id"]
    limit(request,"model-test",str(user_id),maximum=5)
    return model_config.test_connection(user_id)


@app.delete("/api/model/config")
def delete_model_config(request: Request):
    user_id=current_session(request)["user_id"]
    model_config.delete_config(user_id)
    return {"ok":True}


@app.get("/")
def index():
    return FileResponse(ROOT/"index.html")


@app.get('/api/local-instance')
def local_instance():
    if os.getenv('LOCAL_TEST_ONLY') != 'true':
        return JSONResponse({'error':'页面不存在'},status_code=404)
    import study_launcher
    return JSONResponse({'product':'xuexu-local-synthetic','installation':study_launcher.installation_id(),
                         'dataset':os.environ['LOCAL_TEST_DATASET'],
                         'mode':'agent' if os.getenv('LOCAL_AGENT_ENABLED')=='true' else 'offline'},
                        headers={'Cache-Control':'no-store'})


@app.get("/{filename}")
def static_file(filename: str):
    if filename not in {"index.html","styles.css","calendar.css","app.js","auth.js","auth.css","files.js","files.css","agent.js","reminders.js","reminders.css","tasks.js","tasks.css"}:
        return JSONResponse({"error":"页面不存在"},status_code=404)
    return FileResponse(ROOT/filename)


def bind_socket(port=None, host="127.0.0.1"):
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    try:
        try:
            sock.bind((host,DEFAULT_PORT if port is None else port))
        except OSError as exc:
            if port is not None or exc.errno not in (errno.EADDRINUSE,errno.EACCES):
                raise
            sock.bind((host,0))
        sock.listen(128)
        return sock
    except BaseException:
        sock.close()
        raise


def main():
    parser=argparse.ArgumentParser(description="学序后端")
    parser.add_argument("port",nargs="?",type=int)
    parser.add_argument("--host",default="127.0.0.1")
    parser.add_argument("--open",action="store_true")
    args=parser.parse_args()
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error("端口必须在 0—65535 之间")
    try:
        sock=bind_socket(args.port,args.host)
    except OSError as exc:
        parser.exit(1,f"端口无法使用：{exc}。省略端口参数可自动选择。\n")
    url=f"http://127.0.0.1:{sock.getsockname()[1]}"
    server_config=uvicorn.Config(app,log_level="warning",access_log=False,proxy_headers=False)
    class ReadyServer(uvicorn.Server):
        async def startup(self,sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                print(f"学序已就绪：{url}\n保持此窗口开启；按 Ctrl+C 安全停止。",flush=True)
                if args.open:
                    webbrowser.open(url)
    try:
        ReadyServer(server_config).run(sockets=[sock])
    finally:
        sock.close()


if __name__ == "__main__":
    main()
