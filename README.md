# 知迹

知迹是面向单人、单机使用的 Windows 离线资料和日记应用。开发范围见 [开发执行方案](知迹-开发执行方案.md)，组件与打包取舍见 [阶段 0 选型记录](docs/阶段-0-开源调研与选型记录.md)。

## 本地 API 启动切片

在 Windows x64 上使用 Python 3.12，从项目根目录运行以下命令构建 sidecar。

```powershell
Push-Location services/local-api
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m PyInstaller --onedir --name zhiji-local-api main.py
.\.venv\Scripts\python.exe smoke_test.py --packaged .\dist\zhiji-local-api\zhiji-local-api.exe
Pop-Location
```

构建产物位于 `services/local-api/dist/zhiji-local-api/`，分发时需保留整个目录。开发时以 `python main.py --data-dir <目录>` 启动，打包后以 `zhiji-local-api.exe --data-dir <目录>` 启动。父进程通过标准输入发送 32 个随机字节的小写十六进制文本和换行。后端就绪后回报一行包含 `event`、`protocol` 和 `port` 的 JSON。

后端仅监听动态分配的 `127.0.0.1` 端口。`GET /health` 需要 `Authorization: Bearer <令牌>`。父进程通过标准输入发送 `stop` 并换行来关闭后端。自检通过临时目录验证监听范围、令牌、版本和目录互斥、重启及进程退出。
