"""Backend-only Windows DPAPI settings and narrowly scoped Ark HTTPS access.

No application database, browser storage or environment contains the API key.
Importing this module does not read configuration or contact any service.
"""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import socket
import threading

ROOT = Path(__file__).resolve().parent
HOST = 'ark.cn-beijing.volces.com'
_network = threading.local()


def enabled():
    return os.getenv('LOCAL_TEST_ONLY') == 'true' and os.getenv('LOCAL_AGENT_ENABLED') == 'true'


def crypt(data, decrypt=False):
    if os.name != 'nt':
        raise ValueError('本机私密配置目前只支持 Windows。')
    class Blob(ctypes.Structure):
        _fields_ = [('length', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_byte))]
    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    target = Blob()
    dll = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    function = dll.CryptUnprotectData if decrypt else dll.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError('无法使用当前 Windows 用户解密本机配置，请在本机重新填写已有配置。')
    try:
        return ctypes.string_at(target.data, target.length)
    finally:
        kernel.LocalFree(target.data)


def config_path():
    # Reuse the existing private synthetic configuration without rewriting it.
    for path in (ROOT / 'local-agent-config' / 'ark.dpapi',
                 ROOT / '.validation' / 'ark-trial-settings.dpapi'):
        if path.is_symlink() or path.parent.is_symlink() or path.parent.is_junction():
            raise ValueError('本机模型配置路径不能使用链接。')
        if path.exists():
            if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 20000:
                raise ValueError('本机模型配置文件无效。')
            return path
    return None


def credentials():
    path = config_path()
    if path is None:
        raise ValueError('尚未配置火山方舟。请双击 configure-local-agent.cmd，在本机窗口填写已有模型 ID 和 API Key；不要发到聊天中。')
    try:
        value = json.loads(crypt(path.read_bytes(), decrypt=True))
        name, key = value['model'], value['api_key']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9._/-]{1,100}', name):
            raise ValueError
        if not isinstance(key, str) or not 10 <= len(key) <= 4096 or any(c.isspace() for c in key):
            raise ValueError
        return name, key
    except Exception:
        raise ValueError('本机方舟配置无法读取或解密，请通过 configure-local-agent.cmd 检查已有配置。') from None


def status():
    try:
        model, _ = credentials()
        return {'configured': True, 'model_name': model, 'backend_only': True,
                'message': '已读取本机后端私密配置；网页不能查看或修改密钥。'}
    except ValueError as exc:
        return {'configured': False, 'model_name': '', 'backend_only': True, 'message': str(exc)}


def reject_secret(text):
    """Reject known API key before persistence or provider prompt construction."""
    if enabled():
        try:
            _, key = credentials()
        except ValueError:
            return
        if key in text:
            raise ValueError('请勿在对话、日程或模型回复中包含 API 密钥。')


def network_allowed(event, args):
    if not getattr(_network, 'active', False):
        return False
    if event == 'socket.getaddrinfo':
        return args[0] == HOST and args[1] == 443
    if event == 'socket.connect' and isinstance(args[1], tuple):
        return args[1][0] in getattr(_network, 'ips', ()) and args[1][1] == 443
    return False


@contextmanager
def transport_scope():
    # Only the dedicated, fixed-endpoint transport enters this scope.
    _network.active = True
    try:
        _network.ips = {info[4][0] for info in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)}
        yield
    finally:
        _network.active = False
        _network.ips = set()


def configure_window():
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.title('学序：本机方舟配置（后端私密读取）')
    root.geometry('640x340')
    tk.Label(root, text='仅填写你已有的模型 ID 和 API Key，不会新建或轮换方舟密钥。\n不发到聊天，不截图。调用费用由你的方舟服务决定。', wraplength=600).pack(pady=15)
    tk.Label(root, text='模型 ID / 推理接入点 ID').pack()
    model = tk.Entry(root, width=65); model.pack()
    tk.Label(root, text='已有 API Key（隐藏输入）').pack(pady=5)
    key = tk.Entry(root, width=65, show='*'); key.pack()
    tk.Label(root, text='使用当前 Windows 用户加密保存，只在后端解密。\n网页不能读取、输入或保存此密钥；重启智能体版后生效。', wraplength=600).pack(pady=15)
    def save():
        name, secret = model.get().strip(), key.get().strip()
        if not re.fullmatch(r'[A-Za-z0-9._/-]{1,100}', name) or not 10 <= len(secret) <= 4096 or any(c.isspace() for c in secret):
            messagebox.showerror('格式有误', '请填写完整的已有模型 ID 和 API Key，不要发到聊天。'); return
        try:
            directory = ROOT / 'local-agent-config'
            if directory.is_symlink() or directory.is_junction(): raise ValueError
            directory.mkdir(exist_ok=True)
            path = directory / 'ark.dpapi'
            if path.exists():
                messagebox.showinfo('配置已存在', '为避免覆盖，此工具不修改已保存配置。请保留原文件；需要变更时另行处理。'); return
            with path.open('xb') as handle:
                handle.write(crypt(json.dumps({'model': name, 'api_key': secret}).encode()))
            key.delete(0, tk.END)
            messagebox.showinfo('已保存', '本机配置已加密保存。请重启智能体测试版。'); root.destroy()
        except Exception:
            messagebox.showerror('未保存', '本机配置未能保存，请检查目录权限。')
    tk.Button(root, text='加密保存已有配置', command=save).pack(pady=8)
    root.mainloop()


if __name__ == '__main__':
    configure_window()
