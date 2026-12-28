"""One local synthetic-only entry; both modes share the same NEW dataset."""
from contextlib import contextmanager, closing
from datetime import datetime
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import urllib.request
import webbrowser

ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
import local_test
DEFAULT_DATASET='round8-recurring-local'


def installation_id():
    return hashlib.sha256(str(ROOT.resolve()).casefold().encode()).hexdigest()[:24]


def instance(port):
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        with opener.open(f'http://127.0.0.1:{port}/api/local-instance',timeout=1) as response:
            return json.loads(response.read(2048))
    except (OSError,ValueError):return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


@contextmanager
def data_lock(target):
    """OS releases the lock on crash; do not infer stale ownership from a PID file."""
    import msvcrt
    with (target/'running.lock').open('a+b') as stream:
        stream.seek(0,2)
        if stream.tell()==0:stream.write(b'0');stream.flush()
        stream.seek(0)
        try:msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:raise ValueError('这个合成目录正在运行。请在原服务窗口按 Ctrl+C 停止后再切换模式或备份；不会结束任何进程。') from None
        try:yield
        finally:
            stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)


def start(name,agent=False,port=None,open_page=True):
    target=local_test.dataset(name,create=True)
    # Only our new marked tree is inspected. Never scan legacy instances or data.
    statefile=target/'last-instance.json'
    if statefile.exists():
        previous=json.loads(statefile.read_text(encoding='utf-8'))
        info=instance(previous.get('port',0))
        if info and info.get('installation')==installation_id() and info.get('dataset')==name:
            mode='agent' if agent else 'offline'
            if info.get('mode')!=mode:
                raise ValueError('同一数据目录已在另一模式运行。请先在原窗口按 Ctrl+C，再切换；两种模式不会复制或分开数据。')
            url=f"http://127.0.0.1:{previous['port']}"
            print('本项目相同模式已就绪，继续使用：'+url,flush=True)
            if open_page:webbrowser.open(url)
            return
    with data_lock(target):
        local_test.configure(target,agent=agent)
        local_test.validate_runtime();local_test.install_boundaries(target,agent=agent)
        import server
        sock=server.bind_socket(port)
        actual=sock.getsockname()[1]
        if port is None and actual!=server.DEFAULT_PORT:
            info=instance(server.DEFAULT_PORT)
            known=info and info.get('installation')==installation_id()
            print('默认端口被'+('本项目其他实例' if known else '其他或无法识别的程序')+f'占用；保持其运行，改用 {actual}。',flush=True)
        statefile.write_text(json.dumps({'port':actual}),encoding='utf-8')
        print('仅本机合成测试；不读取旧数据、不加载 .env、不使用云端数据库。\n数据目录：'+str(target)+
              '\n模式：'+('智能体（仅后端按需访问方舟；可能消耗现有额度）' if agent else '离线（阻止外部连接）'),flush=True)
        # Hand ownership of the already-bound socket to server.main; no bind race.
        original=server.bind_socket
        server.bind_socket=lambda *a,**kw:sock
        try:
            sys.argv=['server.py',str(actual)]+(['--open'] if open_page else [])
            server.main()
        finally:server.bind_socket=original


def backup(name):
    target=local_test.dataset(name)
    with data_lock(target):
        import backup_bundle
        output=local_test.checked_child(ROOT/'local-test-backups','bundle-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        result=backup_bundle.backup(target/'data.sqlite3',target/'attachments',output)
        (output/local_test.MARKER).write_text(json.dumps(local_test.MARKER_VALUE),encoding='utf-8')
    print(f'配套备份已校验：{output}\n附件 {result["files"]} 个。不含模型配置、会话和邮件令牌；含账号密码哈希，请私下保存。')
    return output


def restore(bundle):
    source=local_test.checked_child(ROOT/'local-test-backups',bundle)
    if not source.is_dir():raise ValueError('备份目录不存在。')
    local_test.safe_tree(source)
    if json.loads((source/local_test.MARKER).read_text())!=local_test.MARKER_VALUE:
        raise ValueError('只能恢复明确标记的合成备份；不会接管未知数据。')
    import backup_bundle
    name='restored-r10-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    target=local_test.checked_child(ROOT/'local-test-data',name)
    backup_bundle.restore(source,target)
    (target/local_test.MARKER).write_text(json.dumps(local_test.MARKER_VALUE),encoding='utf-8')
    # Select only after integrity + compatibility checks; never overwrite current data.
    import sqlite3,local_compat
    with closing(sqlite3.connect(target/'data.sqlite3')) as db:local_compat.check(db)
    print(f'已恢复到新目录：{target}\n启动恢复件：.venv\\Scripts\\python.exe -I study_launcher.py start --dataset {name}\n原目录未覆盖；恢复件需重新登录。')
    return name


def menu():
    print('学序 · 本地合成测试版\n离线与智能体共用 local-test-data/round8-recurring-local；旧轮次目录保持不动。\n'
          '1 启动离线版（推荐）\n2 启动智能体版\n3 配置已有方舟模型（不创建或修改服务商密钥）\n'
          '4 备份统一测试数据（先停止服务）\n5 恢复合成备份并打开恢复件\n0 退出')
    choice=input('输入数字后回车：').strip()
    if choice in ('1','2'):start(DEFAULT_DATASET,choice=='2')
    elif choice=='3':
        import local_ark
        local_ark.configure_window()
    elif choice=='4':backup(DEFAULT_DATASET);input('按回车返回桌面。')
    elif choice=='5':
        name=restore(input('输入 local-test-backups 下的 bundle- 文件夹名：').strip())
        start(name)
    elif choice!='0':raise ValueError('选项无效，请重新打开入口选择 0—5。')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('menu','start','backup','restore','configure'))
    parser.add_argument('--dataset',default=DEFAULT_DATASET)
    parser.add_argument('--agent',action='store_true');parser.add_argument('--port',type=int)
    parser.add_argument('--no-open',action='store_true');parser.add_argument('--bundle')
    args=parser.parse_args()
    try:
        if args.command=='menu':menu()
        elif args.command=='start':
            if args.port is not None and not 0<=args.port<=65535:raise ValueError('端口应为 0—65535。')
            start(args.dataset,args.agent,args.port,not args.no_open)
        elif args.command=='backup':backup(args.dataset)
        elif args.command=='configure':
            import local_ark
            local_ark.configure_window()
        else:restore(args.bundle or '')
    except (OSError,ValueError,KeyError) as exc:
        print('操作已停止：'+str(exc)+'\n原数据未被替换；请保留窗口并按提示处理。',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8');sys.stderr.reconfigure(encoding='utf-8')
    sys.exit(main())
