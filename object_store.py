"""Private server-mediated object storage; no signed public URLs or local fallback."""
import hashlib
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


class StoreUnavailable(RuntimeError):
    pass


def enabled():
    return os.getenv('FILE_BACKEND', 'local') == 'supabase'


def settings():
    base = os.getenv('SUPABASE_URL', '').rstrip('/')
    bucket = os.getenv('SUPABASE_STORAGE_BUCKET', '')
    key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '')
    prefix = os.getenv('OBJECT_PREFIX', '')
    if (os.getenv('DATA_SCOPE') != 'synthetic' or not re.fullmatch(r'xuexu-synthetic-[a-z0-9-]{1,48}', prefix)
            or urlsplit(base).scheme != 'https' or not (urlsplit(base).hostname or '').endswith('.supabase.co')
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}', bucket) or not key):
        raise StoreUnavailable('缺少独立合成私有存储配置；不会回退到本地目录')
    return base, bucket, key, prefix


def request(method, path, body=None, mime=None, missing_ok=False):
    base, _bucket, key, _prefix = settings()
    headers = {'Authorization': 'Bearer ' + key, 'apikey': key}
    if mime:
        headers['Content-Type'] = mime
    try:
        with urlopen(Request(base + '/storage/v1/' + path, data=body, headers=headers, method=method), timeout=20) as response:
            return response.read(5_000_001)
    except HTTPError as exc:
        if missing_ok and exc.code == 404:
            exc.close()
            return b''
        exc.close()
        raise StoreUnavailable('私有存储操作未确认成功，请刷新核对后重试') from None
    except (URLError, TimeoutError, OSError):
        raise StoreUnavailable('私有存储暂不可用；不会假装文件已保存或删除') from None


def check_private():
    _, bucket, _, _ = settings()
    if json.loads(request('GET', 'bucket/' + quote(bucket, safe=''))).get('public') is not False:
        raise StoreUnavailable('附件桶必须保持private，当前配置不允许继续')


def object_key(identifier):
    if not re.fullmatch('[a-f0-9]{32}', identifier or ''):
        raise StoreUnavailable('无效的系统文件标识')
    return settings()[3] + '/' + identifier


def put(identifier, data, mime):
    _, bucket, _, _ = settings()
    request('POST', 'object/' + quote(bucket, safe='') + '/' + object_key(identifier), data, mime)


def get(identifier, size, sha256):
    _, bucket, _, _ = settings()
    data = request('GET', 'object/' + quote(bucket, safe='') + '/' + object_key(identifier))
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise StoreUnavailable('附件内容与数据库校验不一致，请联系维护者')
    return data


def delete(identifier):
    _, bucket, _, _ = settings()
    request('DELETE', 'object/' + quote(bucket, safe=''),
            json.dumps({'prefixes': [object_key(identifier)]}).encode(), 'application/json', missing_ok=True)
