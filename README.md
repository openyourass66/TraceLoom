# TraceLoom · 知迹

TraceLoom（中文名“知迹”）是一款面向 Windows 的本地优先个人日记与知识管理桌面应用。它把日记、知识资料、附件、本地检索以及有来源的 AI 问答、每周回顾与事件时间线放在同一套隐私边界内，帮助用户记录生活、整理知识，并从过去的记录中重新发现脉络。

数据默认保存在本机。断网时仍可记录、整理、搜索与回看；只有用户明确配置并确认发送后，普通资料才会交给所选模型服务，私密内容始终留在本地。

## 主要能力

- **日记与日历**：按日期记录、补写、自动保存草稿、崩溃恢复、历史版本对比与恢复。
- **个人知识库**：自己写笔记，导入图片、文档、音视频、网页和聊天记录，或关联已有目录持续监控。资料可直接浏览，支持全部资料、收藏、私密视图和拖拽整理，也可使用标签、批量管理、回收站和附件。
- **本地检索**：中文全文检索、短词字面匹配、日期/分类/标签筛选与本地语义检索。
- **AI 功能（三项）**：
  - **问答助手（「问问知迹」）**：右栏支持库内问答、多轮对话、相对时间范围检索与原文引用跳转。
  - **每周回顾**：每隔一周自动汇总普通日记（也可按周/月/自定义时段手动生成），长期保存在「回望 › 回顾」。
  - **事件时间线**：每周自动从普通日记原文增量抽取事件节点，归并到已有事件脉络或新建脉络，保存在「回望 › 时间线」，每个节点可跳回原日记，支持编辑与删除。
- **隐私保护**：日记与知识库统一区分「普通 / 私密」两档隐私（私密内容不发送云端），支持发送预览与发送前敏感信息脱敏。
- **本地数据管理**：自动备份、标准 ZIP 备份、密码加密备份（`.zjb`）、异地回读校验、恢复与明文资料导出，保留 Markdown 投影与原始附件。
- **统一桌面界面**：全局首页、日记、知识库三个主场景，精简的 3 分区设置中心（通用、AI 与模型、数据与备份）；每周回顾与事件时间线整合到「日记 › 回望」；问答统一通过右栏「问问知迹」进入。

## 信息架构

```text
全局首页
├── 日记
│   ├── 日历与最近记录
│   ├── 纸张式正文、附件、来源和历史
│   └── 回望
│       ├── 回顾（每周日记总结）
│       └── 时间线（自动归纳的多条事件脉络）
├── 知识库
│   ├── 添加资料与新建笔记
│   ├── 分类、标签、资料源与批量管理
│   ├── 图片/PDF/音视频/文档查看器
│   └── 来源与附件
├── 设置中心
│   ├── 通用（外观、当前资料库、版本更新）
│   ├── AI 与模型（模型服务、默认模型、问答偏好）
│   └── 数据与备份（自动备份、备份资料库、恢复备份、导出资料）
└── 右栏「问问知迹」卡片
    ├── 当前内容
    ├── 全部日记
    ├── 知识库
    └── 仅对话
```

## 技术架构

```text
Vue 3 + TypeScript frontend
          │
          │ restricted Tauri IPC
          ▼
Rust / Tauri desktop shell
          │
          │ random loopback port + per-launch token
          ▼
Python FastAPI sidecar
          │
          ├── SQLite / FTS5
          ├── Markdown projection
          ├── encrypted attachments and backups
          └── optional model provider APIs
```

- **Vue 3 + TypeScript**：桌面界面、编辑器、主题、日记/知识库/AI 交互。
- **Tauri v2 + Rust**：窗口生命周期、受限 IPC、sidecar 启动与关闭、Windows 本机能力。
- **Python FastAPI sidecar**：资料库、检索、每周回顾、事件时间线、AI 发送检查和备份的唯一写入者。
- **SQLite / FTS5**：业务数据、历史和检索索引的权威来源。
- **Markdown 与原件目录**：提供可独立读取的正文和不可变附件。
- **本地 ONNX 模型**：语义检索和部分本地能力，默认无需云端服务。

## 构建要求

Windows x64 开发环境需要：

- Node.js 22.12 或更新版本
- 64 位 Python 3.12
- Rust `x86_64-pc-windows-msvc`
- Visual Studio C++ Build Tools
- Windows SDK
- Microsoft Edge WebView2 Runtime

安装包会封装 Python sidecar 和 WebView2 离线安装器，最终用户不需要单独安装 Python。

## 开发运行

```powershell
Set-Location apps/desktop
npm ci
npm run tauri dev
```

`tauri dev` 会：

1. 创建或复用 Python sidecar 构建环境。
2. 获取并校验本地语义模型。
3. 打包 FastAPI sidecar。
4. 构建 Vue 前端。
5. 启动 Tauri 桌面窗口和本地后端。

## 生产构建

```powershell
Set-Location apps/desktop
npm run tauri build -- --target x86_64-pc-windows-msvc
```

安装包输出到：

```text
apps/desktop/src-tauri/target/x86_64-pc-windows-msvc/release/bundle/nsis/
```

## 测试

前端与 Rust：

```powershell
Set-Location apps/desktop
npm run build
cargo test --manifest-path src-tauri/Cargo.toml --locked
pwsh -File scripts/smoke-desktop.ps1 `
  -DesktopExe src-tauri/target/x86_64-pc-windows-msvc/release/zhiji.exe
```

后端自检：

```powershell
$env:PYTHONPATH = "services/local-api"
python services/local-api/smoke_test.py
python services/local-api/workspace_test.py
python services/local-api/search_test.py
python services/local-api/entry_history_test.py
python services/local-api/questions_test.py
python services/local-api/conversations_test.py
python services/local-api/backup_test.py
python services/local-api/attachments_test.py
python services/local-api/knowledge_test.py
```

测试使用临时资料库或隔离副本，不依赖真实个人数据。

## 数据与隐私

新安装首次启动时，资料库默认创建在应用程序同级的 `data` 目录中，例如：

```text
D:\app\TraceLoom\data
```

当前资料库选择仍由该目录中的 `active-library.json` 管理，用户在应用内选择的资料库优先于默认位置。升级后，如果新安装位置还没有资料库，而旧版 `%LOCALAPPDATA%\app.zhiji.desktop` 中已有数据，应用会继续使用旧资料库，避免打开一个空库；旧数据不会在启动或升级时被自动移动、删除或覆盖。如果安装目录不可写，应用会回退到本机应用数据目录。移动、重装或更换程序目录前，建议先确认当前资料库位置并完成备份。

收进资料库的文件、图片、音视频和备份会直接占用资料库目录空间。大文件较多时，建议在选择资料库位置时预留足够磁盘空间。“监控目录”中的外部文件保留原位置，不复制进完整备份，也不受加密资料库保护；需要统一备份时可在查看器中选择“收进资料库”。

默认资料目录主要包含：

```text
zhiji.sqlite3
markdown/
originals/
backups/
model-settings.sqlite3
report-schedule.sqlite3
```

- SQLite 是业务数据的权威来源。
- 日记和笔记同时生成 UTF-8 Markdown。
- 附件以 SHA-256 标识并保留原始字节。
- 草稿通过 Windows DPAPI 保护。
- 加密资料库和加密备份使用独立密码学实现。
- 私密内容在云端发送前会再次检查版本、隐私等级和授权。

## AI 模型

应用不会在启动时自动发送资料。「问问知迹」在点击发送时先在本机检索候选片段、检查模型配置与隐私范围，然后直接请求回答；候选普通来源按默认范围使用，检查不通过时在输入区提示并停止。

每周回顾与事件时间线均展示发送预览：列出实际发送范围、跳过私密日记数与所选模型，确认后才调用模型；每周自动整理可在对应页面中开关。所有云端回答与时间线节点都会校验引用来源。

在「设置 → AI 与模型」填写 API 地址、密钥和模型名称，也可以点击「获取模型」从服务商返回的列表中选择。点击「测试连接」会发送固定短消息，可能产生少量费用。保存后，在「默认模型」中为问答助手、每周回顾或事件时间线选择模型。未配置时不会自动使用其他应用的测试模型。

兼容服务填写基础地址（如 `https://example.com/v1`）时默认使用 Chat Completions。使用 Responses 时请填写以 `/responses` 结尾的完整地址。本机模型可填写 `http://127.0.0.1:11434/v1/responses`，无需密钥。

支持普通对话、资料库对话，以及普通对话里按次开启的联网检索：默认关闭，开启后由模型服务商自行检索公开网页，回答末尾列出其读取的页面，资料库对话不联网。模型密钥保存在 Windows 凭据管理器，不进入项目源码或普通备份。

## 目录结构

```text
apps/desktop/                 Vue 3 and Tauri desktop application
├── src/                      UI, editors, workspace and AI components
├── src-tauri/                Rust shell, IPC and sidecar lifecycle
├── scripts/                  sidecar and desktop smoke scripts
└── package.json

services/local-api/           FastAPI local service
├── main.py                   service entry point
├── entries.py                entries, history and SQLite storage
├── search.py                 FTS5 and local search
├── questions.py              grounded question workflow
├── conversations.py          multi-turn chat workflow
├── memories.py               long-term memory
├── relationships.py          entities and relations
├── workspace_backup.py       backup, restore and encryption
└── *_test.py                 isolated backend regression tests
```

## 第三方组件

主要运行时组件包括 Vue、Tauri、Cytoscape.js、CodeMirror、Milkdown、FastAPI、Cryptography 和 ONNX Runtime。相关依赖许可和署名文件会随对应源码与构建产物保留。

本项目采用 [MIT License](LICENSE)。重新分发时仍需同时遵守各第三方组件的许可和署名要求。
