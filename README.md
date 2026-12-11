# 知迹

知迹是面向单人、单机使用的 Windows 离线资料和日记应用。开发范围见 [开发执行方案](知迹-开发执行方案.md)，组件与打包取舍见 [阶段 0 选型记录](docs/阶段-0-开源调研与选型记录.md)。

## 条目工作区

- 打开知迹后选择「新建条目」，可以用同一个 Markdown 编辑器写笔记和日记，切换源码与预览。可设置分类、标签和私密标记，日记的事件日期默认今天，可单独修改。
- 「导入文本」支持 `.md`、`.markdown` 和 `.txt` 格式的 UTF-8 文本，一次最多选择 100 个文件，每个文件最多 10 MiB，正文最多 500 万字符。知迹保留原件字节，按内容识别重复文件，并逐项显示导入结果。重复原件对应的条目在废纸篓中时，可以恢复原条目。
- 「移至废纸篓」后可恢复条目。若保存时条目已被其他写入更新，编辑器会保留当前草稿，并由用户决定是否重新加载。
- 「导出资料库」将活动条目写入所选位置的 ZIP。包内 `entries/` 存放 Markdown 正文，`originals/` 存放原件，`manifest.json` 记录版本、事件日期、分类、标签、私密标记及文件对应关系。有私密条目时需确认后才会写出未加密的 ZIP。

## 桌面启动与打包

Windows x64 构建环境需要 Node.js 22.12 或更新版本、64 位 Python 3.12、Rust 的 `x86_64-pc-windows-msvc` 工具链、MSVC C++ Build Tools 和 Windows SDK。开发机运行桌面窗口还需要 WebView2。

```powershell
Set-Location apps/desktop
npm ci
npm run tauri dev
```

安装包与 Rust 自检从同一目录执行。

```powershell
npm run tauri build -- --target x86_64-pc-windows-msvc
cargo test --manifest-path src-tauri/Cargo.toml --locked
pwsh -File scripts/smoke-desktop.ps1 -DesktopExe src-tauri/target/x86_64-pc-windows-msvc/release/zhiji.exe
```

NSIS 安装包位于 `apps/desktop/src-tauri/target/x86_64-pc-windows-msvc/release/bundle/nsis/`。构建命令会封装本地 API 并构建前端。安装包嵌入 WebView2 离线安装程序，安装机无需单独安装 Python。启动时可在知迹窗口查看本地服务状态，关闭窗口会回收后端。

## 本地 API 启动切片

在 Windows x64 上使用 Python 3.12，从项目根目录运行以下命令构建 sidecar。

```powershell
Push-Location services/local-api
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m PyInstaller --onedir --name zhiji-local-api main.py
.\.venv\Scripts\python.exe smoke_test.py --packaged .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe workspace_test.py
.\.venv\Scripts\python.exe workspace_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
Pop-Location
```

构建产物位于 `services/local-api/dist/zhiji-local-api/`，分发时需保留整个目录。开发时以 `python main.py --data-dir <目录>` 启动，打包后以 `zhiji-local-api.exe --data-dir <目录>` 启动。父进程通过标准输入发送 32 个随机字节的小写十六进制文本和换行。后端就绪后回报一行包含 `event`、`protocol` 和 `port` 的 JSON。

后端仅监听动态分配的 `127.0.0.1` 端口。`GET /health` 需要 `Authorization: Bearer <令牌>`。父进程通过标准输入发送 `stop` 并换行来关闭后端。自检通过临时目录验证监听范围、令牌、版本和目录互斥、重启及进程退出。

条目工作区自检使用临时资料库，覆盖初始数据库迁移和备份、并发保存冲突、原件写出后条目事务失败的重试、重复导入、废纸篓恢复、私密导出确认，以及导出包中的正文、元数据和原件校验和。

0.2.0 已在本机 Windows x64 验证真实桌面窗口的日记编辑、冲突后保留草稿、中文和空格路径批量导入、废纸篓恢复，以及私密导出取消和保存流程。NSIS 安装包已通过临时目录安装、启动、关闭后进程与端口回收、重启和卸载测试。全新 Windows 断网安装及 WebView2 补装仍待验收。
