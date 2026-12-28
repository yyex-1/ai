"""Small standard-library bootstrap. Exact versions; no user/global pip config."""
from pathlib import Path
import importlib.metadata
import os
import subprocess
import sys

ROOT=Path(__file__).resolve().parent


def requirements():
    return [tuple(line.split('==')) for line in (ROOT/'requirements.lock.txt').read_text().splitlines()
            if line.strip() and not line.startswith('#')]


def missing():
    problems=[]
    for name,version in requirements():
        try:installed=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:installed=None
        if installed!=version:problems.append(name+'=='+version)
    return problems


def main():
    if sys.version_info[:2]!=(3,12):
        print('需要 Windows Python 3.12（64 位，含 pip 和 Tcl/Tk）。请从 python.org 安装后重新双击 start-study.cmd。')
        return 1
    if '--check' in sys.argv:
        problems=missing()
        print('依赖精确版本检查：'+('缺失或不一致：'+', '.join(problems) if problems else '通过'))
        return bool(problems)
    executable=ROOT/'.venv'/'Scripts'/'python.exe'
    if not executable.exists():
        print('首次启动：正在创建本目录独立 Python 环境。',flush=True)
        subprocess.run([sys.executable,'-I','-m','venv',str(ROOT/'.venv')],check=True)
    base=[str(executable),'-I']
    check=subprocess.run(base+[str(ROOT/'study_setup.py'),'--check'],capture_output=True)
    if check.returncode:
        print('安装锁定依赖（需要联网访问 pypi.org 和 files.pythonhosted.org）；不下载 OCR 大模型。',flush=True)
        # Isolated pip ignores proxy/index credentials from inherited pip configuration.
        command=base+['-m','pip','--isolated','--disable-pip-version-check','install','--only-binary=:all:',
                      '--index-url','https://pypi.org/simple','-r',str(ROOT/'requirements.lock.txt')]
        outcome=subprocess.run(command,capture_output=True)
        if outcome.returncode:
            print('依赖安装失败（没有启动服务）。检查网络能否访问官方 PyPI；不要改成最新版。\n'
                  '若锁定版本不可用，请保留此提示并联系维护者核对 requirements.lock.txt。')
            return 1
    for tail in ([str(ROOT/'study_setup.py'),'--check'],['-m','pip','--isolated','check']):
        if subprocess.run(base+tail).returncode:
            print('依赖检查失败，服务未启动；请重新运行本入口安装。')
            return 1
    return 0


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8');sys.stderr.reconfigure(encoding='utf-8')
    try:sys.exit(main())
    except (OSError,subprocess.SubprocessError):
        print('无法建立运行环境；请检查 Python 3.12 安装、本目录写入权限和磁盘空间。')
        sys.exit(1)
