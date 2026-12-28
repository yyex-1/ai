"""Small, explicit environment-file loader. Never print configuration values."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent


def email_auth_enabled() -> bool:
    """Email is opt-in; stale SMTP credentials never enable it implicitly."""
    return os.getenv('EMAIL_AUTH_ENABLED', 'false') == 'true'


def load_environment(path: Path | None = None) -> bool:
    """Process environment wins. STUDY_ENV_FILE='' disables file loading in tests."""
    selected = os.environ.get('STUDY_ENV_FILE')
    if path is None and selected == '':
        return False
    path = path or (Path(selected) if selected else ROOT / '.env')
    if not path.exists():
        if selected:
            raise ValueError('指定的配置文件不存在；请检查 STUDY_ENV_FILE')
        return False
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, separator, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if not separator or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            raise ValueError(f'配置文件第 {number} 行格式错误，应为 NAME=value')
        if value.startswith(('"', "'")):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f'配置文件第 {number} 行引号不完整')
            value = value[1:-1]
        elif ' #' in value:
            value = value.split(' #', 1)[0].rstrip()
        if '\x00' in value:
            raise ValueError(f'配置文件第 {number} 行包含无效字符')
        os.environ.setdefault(key, value)
    return True


def trusted_proxies() -> tuple:
    networks = []
    for item in os.getenv('TRUSTED_PROXY_IPS', '').split(','):
        item = item.strip()
        if not item:
            continue
        try:
            network = ipaddress.ip_network(item, strict=False)
        except ValueError as exc:
            raise ValueError('TRUSTED_PROXY_IPS 必须填写明确的代理 IP 或网段') from exc
        if network.prefixlen == 0:
            raise ValueError('不能将整个互联网设置为可信代理')
        networks.append(network)
    return tuple(networks)


def validate_runtime() -> None:
    if os.getenv('APP_ENV', 'development') not in ('development', 'production'):
        raise ValueError('APP_ENV 只能是 development 或 production')
    trusted_proxies()
    if os.getenv('APP_ENV') == 'production':
        from hosting_preflight import wal_version_safe
        if os.getenv('STORAGE_BACKEND', 'sqlite') == 'sqlite' and not wal_version_safe():
            raise ValueError('正式环境的 SQLite 缺少 WAL 并发修复；请使用 SQLite 3.51.3 及以上或官方修复分支 3.50.7/3.44.6')
        parsed = urlsplit(os.getenv('PUBLIC_BASE_URL', ''))
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or
                parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
            raise ValueError('正式环境需要有效的 HTTPS PUBLIC_BASE_URL，且不含路径或凭据')
        if not os.getenv('ALLOWED_HOSTS') or '*' in os.getenv('ALLOWED_HOSTS', ''):
            raise ValueError('正式环境请明确配置 ALLOWED_HOSTS，不允许使用通配符')
    if os.getenv('REGISTRATION_OPEN', 'true') not in ('true', 'false'):
        raise ValueError('REGISTRATION_OPEN 只能是 true 或 false')
    if os.getenv('EMAIL_AUTH_ENABLED', 'false') not in ('true', 'false'):
        raise ValueError('EMAIL_AUTH_ENABLED 只能是 true 或 false')
    if os.getenv('STORAGE_BACKEND', 'sqlite') == 'postgres':
        import pg_backend
        pg_backend.schema_name()
        if email_auth_enabled() or os.getenv('REGISTRATION_OPEN') != 'false':
            raise ValueError('云端合成版必须关闭邮箱和注册')
        if os.getenv('FILE_BACKEND') != 'supabase':
            raise ValueError('云端合成版必须明确使用私有对象存储，不允许本地持久化回退')


load_environment()
