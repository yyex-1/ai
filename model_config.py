"""Per-account Volcengine Ark API settings with authenticated encryption at rest."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from contextlib import closing

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import storage
import local_ark
from contextlib import nullcontext

ARK_CHAT_URL = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
MODEL_NAME = re.compile(r"[A-Za-z0-9._/-]{1,100}\Z")


class ModelConfigError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def encryption_key() -> bytes:
    raw = os.environ.get("MODEL_CONFIG_ENCRYPTION_KEY", "")
    try:
        key = bytes.fromhex(raw)
    except ValueError as exc:
        raise ModelConfigError("服务端尚未配置模型密钥加密用的 64 位十六进制密钥", 503) from exc
    if len(key) != 32:
        raise ModelConfigError("服务端尚未配置模型密钥加密用的 64 位十六进制密钥", 503)
    return key


def encrypt(api_key: str, user_id: int) -> bytes:
    import secrets
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(encryption_key()).encrypt(nonce, api_key.encode("utf-8"), f"user:{user_id}:ark".encode())


def decrypt(blob: bytes, user_id: int) -> str:
    try:
        return AESGCM(encryption_key()).decrypt(blob[:12], blob[12:], f"user:{user_id}:ark".encode()).decode("utf-8")
    except ModelConfigError:
        raise
    except Exception as exc:
        raise ModelConfigError("无法解密已保存的模型密钥，请检查服务端加密密钥是否与保存时一致", 503) from exc


def get_config(user_id: int) -> dict:
    if local_ark.enabled():
        return local_ark.status()
    with closing(storage.connect()) as db:
        row = db.execute("SELECT model_name,api_key_ciphertext FROM model_configs WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {"provider": "volcengine", "base_url": ARK_CHAT_URL, "model_name": "", "configured": False, "masked_key": ""}
    return {"provider": "volcengine", "base_url": ARK_CHAT_URL, "model_name": row["model_name"],
            "configured": True, "masked_key": "••••"}


def save_config(user_id: int, model_name: str, api_key: str | None) -> dict:
    if not isinstance(model_name, str) or not MODEL_NAME.fullmatch(model_name.strip()):
        raise ModelConfigError("请填写有效的火山方舟模型名称或推理接入点 ID")
    model_name = model_name.strip()
    if api_key is not None and (not isinstance(api_key, str) or len(api_key) > 4096):
        raise ModelConfigError("API 密钥格式无效")
    with closing(storage.connect()) as db, db:
        existing = db.execute("SELECT api_key_ciphertext FROM model_configs WHERE user_id=?", (user_id,)).fetchone()
        if not api_key:
            if not existing:
                raise ModelConfigError("请先填写 API 密钥")
            ciphertext = existing["api_key_ciphertext"]
        else:
            ciphertext = encrypt(api_key, user_id)
        db.execute("INSERT INTO model_configs(user_id,model_name,api_key_ciphertext) VALUES (?,?,?) "
                   "ON CONFLICT(user_id) DO UPDATE SET model_name=excluded.model_name,api_key_ciphertext=excluded.api_key_ciphertext",
                   (user_id, model_name, ciphertext))
    return get_config(user_id)


def delete_config(user_id: int) -> None:
    with closing(storage.connect()) as db, db:
        db.execute("DELETE FROM model_configs WHERE user_id=?", (user_id,))


def call_calendar_tool(user_id, messages, tool):
    """Fixed HTTPS Ark endpoint, one bounded call, no arbitrary URL or tool execution."""
    if local_ark.enabled():
        try:
            model_name, secret = local_ark.credentials()
        except ValueError as exc:
            raise ModelConfigError(str(exc), 503) from None
    else:
        with closing(storage.connect()) as db:
            row=db.execute('SELECT model_name,api_key_ciphertext FROM model_configs WHERE user_id=?',(user_id,)).fetchone()
        if not row:
            raise ModelConfigError('尚未配置火山方舟，请在个人中心的模型设置中填写；手动日历仍可使用',503)
        secret=decrypt(bytes(row['api_key_ciphertext']),user_id)
        model_name = row['model_name']
    body=json.dumps({'model':model_name,'messages':messages,'stream':False,
        'tools':[{'type':'function','function':tool}],
        'tool_choice':{'type':'function','function':{'name':tool['name']}},
        'max_tokens':1600},ensure_ascii=False).encode('utf8')
    request=urllib.request.Request(ARK_CHAT_URL,data=body,method='POST',headers={
        'Authorization':'Bearer '+secret,'Content-Type':'application/json','Accept':'application/json'})
    # Reject redirects instead of forwarding a credential to a different origin.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):return None
    try:
        # Ignore system proxies so credentials only travel to the fixed TLS host.
        with local_ark.transport_scope() if local_ark.enabled() else nullcontext():
            with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(request,timeout=30) as response:
                raw=response.read(200001)
        if len(raw)>200000:raise ModelConfigError('模型返回内容过大，未执行日历操作',502)
        result=json.loads(raw)
        calls=result['choices'][0]['message'].get('tool_calls',[])
        if len(calls)!=1 or calls[0].get('type')!='function' or calls[0]['function']['name']!=tool['name']:
            raise ModelConfigError('模型没有返回唯一的日历提案，未执行操作，请换一种说法',502)
        arguments=json.loads(calls[0]['function']['arguments'])
        if not isinstance(arguments,dict):raise ValueError
        if secret in json.dumps(arguments, ensure_ascii=False):
            raise ModelConfigError('模型返回了不应出现的私密信息，已拒绝保存或执行',502)
        return arguments
    except urllib.error.HTTPError as exc:
        code=exc.code;exc.close()
        if code in (401,403):message='方舟拒绝了密钥或模型权限，请检查模型设置'
        elif code==429:message='方舟调用频率或额度受限，请检查服务余额与限制'
        elif code==400:message='该模型未接受日历工具调用参数，请检查是否支持 Function Calling'
        else:message=f'方舟服务请求失败（HTTP {code}），日历未变更'
        raise ModelConfigError(message,502) from None
    except (TimeoutError,urllib.error.URLError,OSError):
        raise ModelConfigError('方舟请求超时或网络不可达，未生成可确认操作；不自动重试',504) from None
    except ModelConfigError:
        raise
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,UnicodeDecodeError):
        raise ModelConfigError('方舟返回的日历提案格式无效，未执行操作',502) from None


def test_connection(user_id: int) -> dict:
    with closing(storage.connect()) as db:
        row = db.execute("SELECT model_name,api_key_ciphertext FROM model_configs WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        raise ModelConfigError("请先保存火山方舟模型配置")
    api_key = decrypt(row["api_key_ciphertext"], user_id)
    body = json.dumps({"model": row["model_name"], "messages": [{"role": "user", "content": "Reply with OK."}],
                       "max_tokens": 8, "stream": False}).encode("utf-8")
    request = urllib.request.Request(ARK_CHAT_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            result = json.loads(response.read(200_000))
        if not isinstance(result, dict) or not result.get("choices"):
            raise ModelConfigError("服务已响应，但返回内容不符合预期")
        return {"ok": True, "message": "连接成功。此测试只发送了一句不含个人日程的测试消息。"}
    except urllib.error.HTTPError as exc:
        # Do not relay raw provider responses: they may contain request details.
        if exc.code in (401, 403):
            raise ModelConfigError("方舟拒绝了密钥或该模型的访问权限，请核对 API 密钥和接入点", 502) from exc
        if exc.code == 429:
            raise ModelConfigError("方舟调用频率或额度受限，请稍后检查服务状态", 502) from exc
        raise ModelConfigError(f"方舟请求失败（HTTP {exc.code}），请检查模型名称和服务状态", 502) from exc
    except urllib.error.URLError as exc:
        raise ModelConfigError("无法连接火山方舟，请检查服务器网络后重试", 502) from exc
    except TimeoutError as exc:
        raise ModelConfigError("连接火山方舟超过 12 秒，已停止本次请求", 504) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ModelConfigError("方舟返回的数据无法识别", 502) from exc
