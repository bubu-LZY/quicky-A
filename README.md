<div align="center">
  <img src="./quicky_banner.jpg" alt="Quick小A" width="680">
</div>

# Quick小A

本地运行的批量质检工具：上传表格 → 写清提示词 → 自动并发调用大模型 → 解析为结构化结果并导出 Excel。内置 **AI 智能体**（对话式调用工具、按用户导入的技能包执行、写代码生成报告与图表）、**MCP 服务**、定时任务、模板库，支持**单模型 / 双模型质检**，并可通过局域网、Tailscale、EasyTier 等网卡访问界面。

## 功能特性

| 模块 | 说明 |
| --- | --- |
| 表格解析 | 支持 CSV / TSV / TXT / XLSX / XLS / XLSM / XLSB / ODS / HTML 表格；多编码容错、分隔符自动识别、表头自动识别（可手动指定行列） |
| 批量跑批 | 兼容 OpenAI Chat Completions 接口；并发、重试、超时、请求间隔、温度、最大输出 tokens、JSON 输出模式（不支持时自动降级） |
| 双模型质检 | 同一行数据一次同时发给两个模型，结果字段按模型名加后缀，分别统计成功 / 失败 |
| 速度统计 | 实时速度与平均速度均按「截止目前已返回记录数 ÷ 累计耗时」计算，随结果返回实时更新 |
| 结果导出 | JSONL 逐行落盘 + 外部归并排序保持原始行序；导出 Excel 含运行概览与结果明细（解析字段、原始返回、错误信息、解析方式） |
| 任务控制 | 暂停 / 继续 / 停止 / 删除；刷新或重启后自动标记中断任务 |
| 模板与快速选择 | 模板保存接口地址、密钥、模型、提示词与运行参数；新建跑批页可直接快速选择模型与模板 |
| 网络访问 | 自动识别局域网、Tailscale、EasyTier、ZeroTier 等网卡，勾选后主界面显示可访问地址，点击即复制 |
| AI 智能体 | 对话式完成取数、分析、写代码生成报告；支持历史会话、用户导入的技能包、定时任务、产物预览与 Markdown 渲染 |
| 智能体工具 | 32 个工具，覆盖跑批任务、结果读取、模板、设置、表格读写、Python 代码执行、技能包浏览与运行、定时任务（与 MCP 工具完全一致） |
| MCP 服务 | HTTP（`POST /mcp`）与 stdio 两种接入方式，外部 MCP 客户端可调用本程序全部能力 |
| 代码执行 | `run_python` 在会话独立目录中由子进程执行，带超时控制，打包后无需本机安装 Python |
| 定时任务 | 每天 / 每周固定时间，或每隔 N 分钟；到点自动新建会话执行指定指令与技能 |
| 自动更新 | 默认开启自动检查更新（每 6 小时，可在设置中关闭）；发现新版本自动后台下载并校验，退出程序时自动静默安装并重启新版本 |
| 桌面体验 | 唯一实例（已有实例运行时拒绝重复打开并切回现有界面）、自动选择空闲端口、系统托盘、防止睡眠、浅色 / 深色主题（橘黄色主色） |

## 更新日志

### v1.0.1
- **智能体空回复 / 截断不再莫名停止**：模型回复被 `max_tokens` 截断（推理模型常把 token 花在思考上、正文为空）时，自动把本回合 `max_tokens` 翻倍（至少 4096、上限 32000）并追问一次要求直接给出最终文字回答；普通空回复也会追问一次（最多 2 次），只有追问耗尽才显示兜底占位。
- **自动上下文压缩**：会话历史超过 40 条或 12 万字符时，自动把最早的一批轮次交给模型压成 ≤600 字滚动摘要并持久化到会话，之后每次请求以摘要开头，长任务不再「失忆」；摘要失败时保留完整历史并回退到原有裁剪，不影响正常回答。
- 新增 `tests/test_agent_resilience.py` 覆盖以上行为。

## 下载与安装

前往 [Releases](https://github.com/bubu-LZY/quicky-A/releases/latest) 下载：

| 文件 | 说明 |
| --- | --- |
| `QuickXiaoA-Setup-1.0.1.exe` | 安装版：默认按当前用户安装（无需管理员权限），自动创建快捷方式；管理员运行 / 加 `/ALLUSERS` 时额外配置防火墙规则 |
| `QuickXiaoA-Portable-1.0.1.zip` | 便携版：解压即用，数据保存在同目录 `data/` 下 |
| `QuickXiaoA-1.0.1-source.zip` | 源码压缩包（不含示例外的数据） |

系统要求：Windows 10 及以上（x64），无需单独安装 Python。

数据目录位置：

- 安装版：`%LOCALAPPDATA%\QuickXiaoA`
- 便携版：`程序目录\data`
- 可用环境变量 `BATCHSTUDIO_DATA_DIR` 指定其他目录

## 快速开始

1. 启动程序后打开“设置”，填写接口地址（默认 `https://api.openai.com/v1`）、API Key、模型名称；如需让智能体使用不同模型，可在“智能体模型”中单独指定。
2. 打开“新建跑批”，上传表格；在“快速选择”里选好模型与质检模板（可选）；填写提示词，支持 `{{列名}}` 占位符引用当前行数据，并填写期望输出字段。
3. 点击“开始跑批”，在任务详情页查看实时进度、速度、结果预览与失败明细，完成后下载 Excel。

仓库自带演示数据：

- `examples/对话质检测试数据.csv`：10 条客服对话测试数据
- `examples/对话质检提示词.txt`：输出“对话摘要 / 用户意图 / 意图类别 / 情绪倾向 / 质检结论 / 风险等级”等字段的质检提示词

## 界面说明

| 页面 | 说明 |
| --- | --- |
| 新建跑批 | 快速选择模型 / 模板、上传表格、提示词与期望字段、双模型开关、开始跑批 |
| AI 智能体 | 对话窗口、顶部“历史对话”下拉切换、上传/拖拽/粘贴表格发起跑批、对话日志、技能选择、产物卡片 |
| 任务记录 | 全部任务列表与状态筛选、搜索、下载、删除 |
| 任务详情 | 进度环、成功 / 失败统计、实时速度与平均速度、结果预览、失败明细、运行信息 |
| 模板库 | 新建 / 编辑 / 应用 / 删除质检模板 |
| 设置 | 接口配置、运行参数、网络访问、配置模板、软件更新 |

侧栏底部“可访问地址”列出已勾选网卡的地址（如 `http://192.168.x.x:8788`、`http://100.x.x.x:8788`），点击即可复制，方便手机或同事在局域网 / 组网内访问。

## AI 智能体

在“AI 智能体”页面新建对话后，可以直接用自然语言下达任务，例如：

- “分析最近完成的跑批任务，生成一份 HTML 分析报告”
- “用 `examples/对话质检测试数据.csv` 发起一次双模型质检，完成后汇总合格率”
- 直接把表格拖进对话输入框，或点「上传文件」、Ctrl+V 粘贴文件 / 从 Excel 复制的表格，然后说“用这个表格发起质检”
- “/质检日报 /风险分析 汇总今日结果并生成报告”（一条消息可同时引用多个技能）
- “帮我建一个每天 9 点执行的定时任务，按我导入的「每日质检日报」技能生成报告；周五下午 6 点取消这个任务”
- “把当前结果里不合格的记录整理成 CSV 表格”

智能体工作方式：

1. **对话中上传表格/文件**：点输入框下方的「上传文件」、把文件拖到输入框，或 Ctrl+V 粘贴文件 / 从 Excel 复制的表格内容；附件会保存到当前会话的 `data/agent_files/<会话ID>/uploads/`，路径自动注入智能体上下文，可直接说“用这个表格发起跑批”，智能体会调用 `create_batch_task` 读取该附件创建任务，无需再手动填写本地路径。
2. **技能包（不内置任何技能）**：在“技能包管理”中导入你自己的 `.zip` / `.tar.gz` 技能包（包内需含 `SKILL.md`，可附带 `references/`、`scripts/`、`assets/` 等任意文件）。解包后可在界面逐个点击自由查看文件内容；也可以直接新建/编辑 `SKILL.md`。
3. **在对话中用 `/` 调用技能**：输入框下方会列出已安装技能，点击即可插入 `/技能名`；也可以直接输入 `/` 触发自动补全（↑↓ 选择、Enter/Tab 确认）。**一条消息可同时写多个 `/技能名`**，后端会把所有引用技能的 `SKILL.md` 与文件清单一起注入本次任务，智能体按全部技能协作执行，而不是右上角单选一个。没有用 `/` 引用时，智能体也会按名称/描述自动匹配技能，并通过 `read_skill` / `read_skill_file` 阅读资料、用 `run_skill_script` 运行包内脚本。
4. **调用工具**：多轮函数调用（function calling），所有工具与 MCP 工具一致，共 32 个。
5. **写代码出报告**：`run_python` 在会话工作目录 `data/agent_files/<会话ID>/` 中执行 Python 代码，返回 stdout / stderr 与本次生成的文件（artifacts）。回复中的文件会显示为可点击卡片，图片可直接预览。运行环境只保证 Python 标准库与 Pillow，不依赖 pandas / numpy / matplotlib，适合用标准库统计并手写 HTML / SVG 图表。
6. **成果保存**：每段对话的消息、工具步骤、产物都会持久化，重启后仍可在历史会话中查看。
7. **对话日志（按对话独立保存，每月自动清除）**：点击对话框右上角「日志」可查看**当前对话**的执行日志：每条用户消息、每一步的模型请求、每次工具调用的参数 / 成功或失败原因 / 耗时、模型配置与报错（如模型名无效、503 无可用账号、缺少质检提示词）、重复调用保护与结束原因；支持刷新、复制、下载，执行中自动刷新。日志只显示当前对话，不与其他对话混在一起；文件保存在 `data/agent_logs/<年-月>/<会话ID>.log`，跨月后旧月份日志自动清除。
8. **避免空转到最大步骤数**：同一工具以完全相同的参数连续调用第 2 次会在结果里提醒模型换方案，第 3 次直接提前停止并在日志 / 回复中说明原因；`create_batch_task` 缺少提示词时会明确提示模型自行补写或询问用户；模型名无效或 503 时给出中文可操作提示。

### 技能包格式示例

```text
my-skill.zip
└── my-skill/
    ├── SKILL.md              # 必需：front-matter name/description + 执行步骤
    ├── references/rules.md   # 可选：参考资料、规范、模板
    └── scripts/report.py     # 可选：可由 run_skill_script 执行的脚本
```

`SKILL.md` 示例：

```markdown
---
name: 质检日报
description: 汇总最近跑批结果并输出 HTML 日报
---
1. 调用 list_tasks 找到最近完成的跑批任务
2. 调用 get_task_results 读取结果，按 references/rules.md 的口径统计
3. 调用 run_python 生成 report.html
```

> 提示：智能体建议选用支持工具调用（function calling）的模型；可在“设置 → 智能体模型”中单独配置。

### 智能体工具列表

| 分类 | 工具 |
| --- | --- |
| 跑批任务 | `list_tasks` `get_task` `get_task_results` `get_task_errors` `create_batch_task` `wait_for_task` `pause_task` `resume_task` `stop_task` `delete_task` |
| 质检模板 | `list_templates` `get_template` `save_template` `delete_template` |
| 运行设置 | `get_settings` `update_settings` |
| 表格与文件 | `read_table` `save_table` `list_files` `read_file` |
| 代码执行 | `run_python` |
| 技能包 | `list_skills` `read_skill` `list_skill_files` `read_skill_file` `run_skill_script` `save_skill` `delete_skill` |
| 定时任务 | `list_schedules` `create_schedule` `update_schedule` `delete_schedule` |

## MCP 服务

智能体使用的同一套工具通过 MCP 协议对外开放，外部 MCP 客户端可以像操作界面一样管理本程序。

### HTTP（程序运行时）

- 地址：`POST http://<主机>:<端口>/mcp`
- 协议：JSON-RPC 2.0，支持 `initialize`、`tools/list`、`tools/call`、`ping`；通知消息返回 `202`
- `GET /mcp` 返回服务基本信息与工具数量

示例：

```bash
curl -s http://127.0.0.1:8788/mcp -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

### stdio

```bash
python -m app.mcp_server
```

打包后的程序同样支持：

```bash
QuickXiaoA.exe --mcp
```

## 目录结构

```text
.
├── app/
│   ├── main.py            # FastAPI 应用与全部 HTTP 接口
│   ├── batch.py           # 异步跑批引擎（worker、消费端、速度统计、导出）
│   ├── file_parse.py      # 表格解析（CSV / Excel / HTML / SpreadsheetML）
│   ├── result_parse.py    # 模型输出解析与 Excel 导出
│   ├── task_service.py    # 任务创建与设置校验公共逻辑
│   ├── network.py         # 网卡识别与可访问地址生成
│   ├── agent.py           # AI 智能体：工具注册、会话存储、函数调用循环
│   ├── code_runner.py     # run_python 代码执行子进程
│   ├── skills.py          # 用户技能包解包、浏览与运行支持（不内置技能）
│   ├── schedules.py       # 定时任务存储与下次执行时间计算
│   ├── scheduler.py       # 定时任务后台调度
│   ├── mcp_server.py      # MCP 服务（HTTP / stdio）
│   ├── updater.py         # 自动检查 / 下载 / 退出时静默安装更新
│   └── storage.py         # 数据目录与文件读写
├── web/                   # 前端单页（原生 JS / CSS）
├── assets/                # 图标
├── installer/             # Inno Setup 安装脚本
├── examples/              # 演示数据与提示词
├── tests/                 # 解析、导出、内存、端到端与智能体测试脚本
├── run.py                 # 桌面启动器（托盘、单实例、端口选择）
├── QuickXiaoA.spec        # PyInstaller 打包配置
├── build.bat              # 一键打包脚本
└── requirements.txt
```

## 从源码构建

需要 Python 3.10+（开发环境为 3.13）。

```bash
pip install -r requirements.txt
python run.py                 # 直接运行（自动打开浏览器）
python run.py --selftest      # 自检
```

打包 Windows 可执行文件：

```bash
python -m PyInstaller --noconfirm --clean QuickXiaoA.spec
```

生成安装程序（需安装 Inno Setup 6，脚本默认路径见 `build.bat`）：

```bash
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\QuickXiaoA.iss
```

## 自动更新与唯一实例

### 自动更新

- 设置页“软件更新”中可查看当前版本、上次检查时间与更新状态，并可点击“立即检查”。
- “自动检查更新”开关**默认开启**：程序启动约 10 秒后检查一次，之后每 6 小时检查一次；关闭后不会自动检查，但仍可手动点击“立即检查”。
- 发现比当前版本更新的 GitHub Release 时，自动在后台流式下载 Windows 安装包（`Setup*.exe` 优先），保存到数据目录 `updates/`，并校验文件大小与 GitHub 提供的 SHA-256 摘要。
- 下载完成后不会打断当前工作；**退出程序时**自动以隐藏窗口执行 `taskkill` 等待旧进程退出 → 静默运行安装包（`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS`）→ 全部安装完成后自动启动新版本，全程无需人工点击。
- 设置页也会出现“立即安装并退出”按钮，可主动立即退出并安装。
- 若 GitHub 更新接口返回限流（403/429），程序会按 `Retry-After` 自动退避并在设置页显示预计恢复时间，期间不会反复请求或弹出报错；短时间内重复启动也不会重复检查。
- 便携版（存在 `portable.flag`）同样会检查并下载更新，但不会自动安装，请在发布页下载新版便携包替换（避免便携版被静默改装到系统目录）。
- 安装程序默认按当前用户安装（`PrivilegesRequired=lowest`），因此退出后的静默升级不需要 UAC；脚本关闭了 Restart Manager 的“请关闭程序”提示，会直接结束正在运行的 `QuickXiaoA.exe`。
- 如果检测到旧版本安装在 `Program Files`（按机器安装），安装程序会自动调用旧版卸载程序静默卸载并清理旧目录（该步骤需要一次 UAC 管理员确认），随后把新版本安装到当前用户目录，不需要再手动到系统“设置 → 应用”里卸载旧版。

### 唯一实例

同一时间只允许运行一个 Quick小A 实例（Windows 下使用命名互斥体，其他系统使用本地端口锁）。已有实例运行时再次启动会被拦截，不会启动第二个服务，而是直接打开已有实例的界面并给出短暂提示后退出。

## 运行参数与测试

常用环境变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `BATCHSTUDIO_PORT` | `8788` | 监听端口（被占用时自动选择空闲端口） |
| `BATCHSTUDIO_DATA_DIR` | 见上 | 数据目录 |
| `BATCHSTUDIO_MAX_ACTIVE_TASKS` | `2` | 同时持有整表数据的跑批任务上限 |
| `BATCHSTUDIO_NO_BROWSER` | 未设置 | 设为 `1` 启动时不打开浏览器 |
| `BATCHSTUDIO_SKIP_LOCK` | 未设置 | 设为 `1` 跳过单实例检测（自动化测试用） |
| `QXA_UPDATE_API` | GitHub Releases 接口 | 覆盖更新检查地址（测试或私有镜像用） |
| `QXA_UPDATE_DISABLE` | 未设置 | 设为 `1` 关闭自动检查更新（自动化测试用） |

测试脚本（均为独立脚本，无需额外测试框架）：

```bash
python tests/test_parse.py
python tests/test_result_parse.py
python tests/test_memory.py
python tests/test_e2e.py
python tests/test_agent.py
python tests/test_update.py
python tests/test_single_instance.py
```

`tests/test_agent.py` 支持用打包后的 exe 跑全链路冒烟测试：设置环境变量 `QXIAO_TEST_EXE` 指向 `dist/QuickXiaoA.exe` 即可。

## 数据与隐私

- 所有数据（设置、上传文件、任务、结果、会话、技能、定时任务）均保存在本机数据目录，不会上传到其他服务，也没有遥测。
- API Key 仅保存在本机 `settings.json`，不写入日志与导出文件。
- 智能体执行代码时工作目录限定在对应会话的 `data/agent_files/<会话ID>/` 目录，单个脚本默认超时 60 秒、最长 300 秒。
- 仓库中的 `examples/` 为虚构演示数据，不含任何真实用户信息。
