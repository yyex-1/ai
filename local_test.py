"""Local synthetic-only launcher and paired backup/restore. No .env is loaded."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # -I excludes inherited PYTHONPATH and the working directory.
MARKER = 'SYNTHETIC_TEST_ONLY.json'
MARKER_VALUE = {'format': 1, 'scope': 'xuexu-local-synthetic-only'}
NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,79}\Z')


def checked_child(parent, name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('测试目录名称无效；只允许小写字母、数字和短横线。')
    target = parent / name
    for path in (parent, target):
        if path.is_symlink() or path.is_junction():
            raise ValueError('测试目录不能是符号链接或目录联接；已停止，不会打开数据库。')
    if target.resolve().parent != parent.resolve() or parent.resolve().parent != ROOT.resolve():
        raise ValueError('测试目录必须位于本项目专用目录内；已停止。')
    return target


def safe_tree(directory):
    """Inspect only the explicitly marked synthetic tree, never follow links."""
    for current, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs + files:
            path = Path(current) / name
            if path.is_symlink() or path.is_junction():
                raise ValueError('测试目录中有链接，无法保证隔离；已停止。')
            if path.is_file() and path.stat().st_nlink != 1:
                raise ValueError('测试文件有硬链接，无法保证隔离；已停止。')


def dataset(name='round4-active', create=False):
    target = checked_child(ROOT / 'local-test-data', name)
    marker = target / MARKER
    if target.exists():
        if not target.is_dir() or marker.is_symlink() or not marker.is_file():
            raise ValueError('已有目录缺少合成测试标记；不会读取、接管或升级其中的数据。')
        if json.loads(marker.read_text(encoding='utf-8')) != MARKER_VALUE:
            raise ValueError('合成测试标记不匹配；已停止。')
        safe_tree(target)
    elif create:
        target.mkdir(parents=True, exist_ok=False)
        marker.write_text(json.dumps(MARKER_VALUE), encoding='utf-8')
    else:
        raise ValueError('测试数据尚不存在，请先启动本地测试版并注册合成账号。')
    return target.resolve()


def configure(target, agent=False):
    # Explicit OS allowlist: inherited database, cloud, SMTP, proxy and model values
    # (including Python injection variables) never reach the application.
    keep = {'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATH', 'PATHEXT',
            'TEMP', 'TMP', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'PROGRAMFILES',
            'PROGRAMFILES(X86)', 'PROGRAMDATA', 'NUMBER_OF_PROCESSORS'}
    environment = {key: value for key, value in os.environ.items() if key.upper() in keep}
    environment.update({
        'STUDY_ENV_FILE': '', 'STORAGE_BACKEND': 'sqlite', 'FILE_BACKEND': 'local',
        'STUDY_DB_PATH': str(target / 'data.sqlite3'),
        'FILE_STORAGE_ROOT': str(target / 'attachments'),
        'LOCAL_TEST_ONLY': 'true', 'LOCAL_TEST_DATASET': target.name,
        'APP_ENV': 'development', 'ALLOWED_HOSTS': '127.0.0.1,localhost',
        'PUBLIC_BASE_URL': '', 'TRUSTED_PROXY_IPS': '',
        'REGISTRATION_OPEN': 'true', 'EMAIL_AUTH_ENABLED': 'false',
        'MODELSCOPE_EMBED': 'false', 'DATA_SCOPE': 'synthetic',
        'FILE_MAX_BYTES': '5000000', 'USER_FILE_QUOTA_BYTES': '10000000',
        'SITE_FILE_QUOTA_BYTES': '300000000', 'PYTHONIOENCODING': 'utf-8',
        'LOCAL_AGENT_ENABLED': 'true' if agent else 'false',
    })
    os.environ.clear()
    os.environ.update(environment)


def validate_runtime():
    target = dataset(os.environ.get('LOCAL_TEST_DATASET', ''))
    expected = {'STUDY_ENV_FILE': '', 'STORAGE_BACKEND': 'sqlite', 'FILE_BACKEND': 'local',
        'STUDY_DB_PATH': str(target / 'data.sqlite3'), 'FILE_STORAGE_ROOT': str(target / 'attachments'),
        'EMAIL_AUTH_ENABLED': 'false', 'APP_ENV': 'development',
        'ALLOWED_HOSTS': '127.0.0.1,localhost', 'TRUSTED_PROXY_IPS': '', 'PUBLIC_BASE_URL': ''}
    if any(os.environ.get(key) != value for key, value in expected.items()):
        raise ValueError('本地测试配置不匹配；不会启动或打开任何数据库。')
    if any(key.startswith(('SMTP_', 'SUPABASE_', 'ARK_', 'DATABASE_', 'MODEL_CONFIG_')) for key in os.environ):
        raise ValueError('本地测试进程不允许继承外部服务或密钥配置。')
    return target


def install_boundaries(target, agent=False):
    def loopback(address):
        return address in ('127.0.0.1', '::1', 'localhost')
    def audit(event, args):
        # Windows asyncio creates an internal loopback socket pair. Permit that
        # while rejecting non-loopback connections before DNS/network activity.
        if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr'):
            address=args[1][0] if event=='socket.connect' and isinstance(args[1],tuple) else args[0]
            allowed = False
            if agent:
                import local_ark
                allowed = local_ark.network_allowed(event, args)
            if not loopback(address) and not allowed:raise OSError('本轮本地测试禁止未授权的对外连接。')
        if event == 'socket.bind' and not loopback(args[1][0]):
            raise OSError('本地测试只能监听 127.0.0.1。')
        if event == 'sqlite3.connect':
            candidate = Path(args[0])
            if candidate.is_symlink() or candidate.is_junction() or candidate.resolve().parent != target:
                raise OSError('已阻止访问专用合成测试目录之外的数据库。')
    sys.addaudithook(audit)


def restored_name():
    checked_child(ROOT / 'local-test-data', 'selection-check')
    pointer = ROOT / 'local-test-data' / 'restored-selection.json'
    if pointer.is_symlink() or not pointer.is_file():
        raise ValueError('尚未恢复过备份，请先运行 restore-local-test.cmd。')
    name = json.loads(pointer.read_text(encoding='utf-8'))['dataset']
    dataset(name)
    return name


def main():
    parser = argparse.ArgumentParser(description='学序独立本地测试版：不加载 .env，不使用 instance 或云端数据。')
    parser.add_argument('command', choices=('run', 'backup', 'restore', 'check'))
    parser.add_argument('--dataset', default='round4-active')
    parser.add_argument('--restored', action='store_true')
    parser.add_argument('--port', type=int, default=None)
    parser.add_argument('--open', action='store_true')
    parser.add_argument('--agent', action='store_true', help='启用日历智能体；仅允许后端固定方舟 HTTPS 调用')
    parser.add_argument('--bundle', help='local-test-backups 下的备份目录名；不接受任意路径')
    args = parser.parse_args()
    try:
        name = restored_name() if args.restored else args.dataset
        if args.command == 'run':
            # None lets the server choose a free port if the default is occupied.
            target = dataset(name, create=True)
            configure(target, agent=args.agent); validate_runtime(); install_boundaries(target, agent=args.agent)
            import server
            mode = '日历智能体已启用；仅后端可按需请求方舟，调用可能计费。' if args.agent else '邮件、模型配置和外部连接已关闭。'
            print(f'LOCAL SYNTHETIC ONLY: {target}\n仅本机访问；{mode}', flush=True)
            sys.argv = ['server.py'] + ([] if args.port is None else [str(args.port)]) + (['--open'] if args.open else [])
            server.main()
        elif args.command == 'check':
            target = checked_child(ROOT / 'local-test-data', name)
            print(json.dumps({'scope': 'synthetic-only', 'database': str(target / 'data.sqlite3'),
                'attachments': str(target / 'attachments'), 'bind': '127.0.0.1',
                'env_file_loaded': False, 'cloud_enabled': False, 'agent_enabled': False}, ensure_ascii=False))
        elif args.command == 'backup':
            target = dataset(name)
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            output = checked_child(ROOT / 'local-test-backups', 'bundle-' + stamp)
            import backup_bundle
            result = backup_bundle.backup(target / 'data.sqlite3', target / 'attachments', output)
            (output / MARKER).write_text(json.dumps(MARKER_VALUE), encoding='utf-8')
            print(f'备份完成：{output}\n附件数：{result["files"]}。数据库和附件已一起校验。')
        else:
            bundle_name = args.bundle or input('输入 local-test-backups 中要恢复的备份文件夹名（bundle- 开头）：').strip()
            source = checked_child(ROOT / 'local-test-backups', bundle_name)
            if not source.is_dir():
                raise ValueError('备份目录不存在。')
            safe_tree(source)
            if json.loads((source / MARKER).read_text(encoding='utf-8')) != MARKER_VALUE:
                raise ValueError('备份缺少本地合成标记，不会恢复未知来源的数据。')
            checked_child(ROOT / 'local-test-data', 'selection-check')
            pointer = ROOT / 'local-test-data' / 'restored-selection.json'
            if pointer.is_symlink() or pointer.is_junction() or (pointer.exists() and pointer.stat().st_nlink != 1):
                raise ValueError('恢复选择文件不能是链接。')
            output_name = 'restored-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            output = checked_child(ROOT / 'local-test-data', output_name)
            import backup_bundle
            result = backup_bundle.restore(source, output)
            import sqlite3
            with sqlite3.connect(output / 'data.sqlite3') as db:
                db.execute('DELETE FROM sessions')
                db.execute('DELETE FROM account_tokens')
            (output / MARKER).write_text(json.dumps(MARKER_VALUE), encoding='utf-8')
            pointer.write_text(json.dumps({'dataset': output_name}), encoding='utf-8')
            print(f'恢复完成：{output}\n附件数：{result["files"]}。原测试数据未覆盖。\n双击 start-local-restored-test.cmd 检查恢复件。')
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f'本地测试操作已停止：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
