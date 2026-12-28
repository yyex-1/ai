# 学序 · 课程交付版

闫雅欣 / 1025007563 / 数字经济2501 / 经济学院

本包整理自现有学序项目。包含网页、Python 后端、SQLite 存储、任务排程、日历工具调用、提醒和隔离测试。演示数据均为构造数据。没有附带私人数据库、模型密钥、会话或私人附件。

## 在 Windows 上运行

需要 Python 3.12（64 位，包含 pip 和 Tcl/Tk）。首次安装依赖需要访问官方 PyPI。解压到可写目录，在项目目录执行：

```powershell
py -3.12 study_setup.py
.\.venv\Scripts\python.exe study_launcher.py menu
```

菜单可选择离线版或智能体版。也可直接执行：

```powershell
.\.venv\Scripts\python.exe study_launcher.py start --dataset course-review --port 8765
.\.venv\Scripts\python.exe study_launcher.py configure --dataset course-review
.\.venv\Scripts\python.exe study_launcher.py start --dataset course-review --agent --port 8765
```

配置命令打开本机私密输入窗口，使用运行者自己的授权模型配置。不要把密钥放到聊天、README 或截图中。配置与当前 Windows 用户环境有关，其他电脑需要重新配置。

浏览器打开启动窗口打印的 http://127.0.0.1:8765，按网页注册并登录新的演示账号。若端口占用，应按启动提示选择其他端口。8765 是本机入口，不是远程部署。模型没有配置时仍可使用离线表单及本机规则功能。

## 两条复现路径

1. 对话中输入“在2027年1月6日下午五点到六点添加演示复习讨论”。先核对待确认卡片，再确认；查询当天日程，然后把该讨论延期到1月7日下午五点至六点。上述日期用于本次录屏；日期已过去时可换成未来日期，并说明变化。
2. 先设置学习时间和演示课程，再在任务页输入“从下周开始，每周一三五复习英语半小时，持续四周”。检查12次任务预览、避让课程的时间与确认前状态。确认后取消一次，再预览撤销并确认恢复。依赖当前日期，重新运行的具体日期会变化。

## 执行测试

```powershell
.\.venv\Scripts\python.exe .validation/round8_rules.py
.\.venv\Scripts\python.exe .validation/round5_tests.py
.\.venv\Scripts\python.exe .validation/round9_verify.py
```

脚本使用新建的合成目录，不读取原私人数据。当前证据为15个排程测试、29个模拟模型测试和88个提醒检查点，三种口径分开统计。实际模型5类交互见随包测试材料。系统级桌面通知尚未实测，不能用接口检查代替。

## 模块与材料

- calendar_agent.py：模型意图与待确认操作；task_planner.py：重复规则、候选时段搜索、确认与安全撤销。
- server.py、storage.py、accounts.py：HTTP、存储和账号边界；reminders.py：提醒状态。
- index.html 与 *.js/*.css：网页；prompts/：从代码提取的真实提示词和工具结构。
- evidence/：本轮脱敏结果、交互记录和测试说明；requirements.lock.txt：精确依赖。

排程采用5分钟候选扫描与优先级贪心选择，不保证全局最优。没有训练模型、构建RAG或实现多智能体。

## Git 与开发过程

项目仓库：https://github.com/yyex-1/ai 。项目此前持续在本地开发，现存报告、源码快照与本轮复核覆盖2026年12月9日至12月28日，开发过程超过两周，详见 [本地开发过程材料](history/README.md)。GitHub仓库于12月28日开始上传，提交日期保持真实。课程规定不少于6次有效commit且跨度不少于2周；本地材料是否可用于补证，由教师认定。GitHub是否属于指定学院平台仍待确认。

## AI 辅助说明

本次使用 OpenAI Codex 辅助阅读既有代码、运行测试、整理文字和排版。报告按实际代码与结果说明能力；学生仍需阅读、修改并准备答辩。没有把AI整理的材料声称为全部手写。
