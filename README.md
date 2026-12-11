# 知迹

知迹是面向单人、单机使用的 Windows 离线资料和日记应用。开发范围见 [开发执行方案](知迹-开发执行方案.md)，组件与打包取舍见 [阶段 0 选型记录](docs/阶段-0-开源调研与选型记录.md)。

## 条目工作区

- 左侧资料库可按笔记或日记浏览，窗口较窄时可用左上角的条目列表按钮打开。在「新建」菜单中选择笔记或日记，也可用 `Ctrl+N` 或 `Ctrl+Shift+N`。在标题中按 Enter 可进入正文，`Ctrl+S` 保存。
- 正文区可切换「编辑」和「预览」。日期显示在标题下方，类型、事件日期、分类、标签和私密标记可在「属性」中修改。新日记的事件日期默认是今天。
- 在「文件」菜单中选择「导入文本」。支持 `.md`、`.markdown` 和 `.txt` 格式的 UTF-8 文本，一次最多选择 100 个文件，每个文件最多 10 MiB，正文最多 500 万字符。知迹保留原件字节，按内容识别重复文件，并逐项显示导入结果。
- 在「文件」菜单中选择「移至废纸篓」后，可以在左侧打开废纸篓并恢复条目。若保存时条目已被其他写入更新，编辑器会保留当前草稿，并由用户决定是否重新加载。
- 「文件」菜单中的「导出资料库」将活动内容写入所选位置的 ZIP。包内 `entries/` 存放 Markdown 正文，`originals/` 存放原件，`manifest.json` 记录条目元数据、活动实体、关系与来源。包含私密内容时需确认后才会写出未加密的 ZIP。

## 中文检索

- 用资料库侧栏的搜索框或 `Ctrl+F` 搜索标题与正文。结果按标题命中、更新时间排序，带原文摘要，选择条目即可打开。可配合笔记与日记筛选，并在「筛选」中设置事件日期范围或精确标签。
- 单字、双字和标点均按字面匹配，检索副本统一全角、半角与大小写。三个及以上字符的常规检索使用 SQLite FTS5 trigram，原始 Markdown 保留原样。 [SQLite FTS5 文档](https://sqlite.org/fts5.html#the_trigram_tokenizer)
- 导入和保存后索引立即更新，废纸篓中的条目在恢复后重新可搜。可通过「文件」菜单里的「重建检索索引」从现有资料重新生成派生索引。

## 长期记忆

- 通过「新建 → 新建记忆」进入编辑。在「属性」中标注信息性质，在正文上方添加至少一条可用笔记或日记作为来源。可引用整条或选中文段，直接查看选段并点击「打开原文」。来源改版或移入废纸篓后，会保留引用时的版本和已有选段，并显示来源状态。
- 已保存的记忆可打开「历史」，对比并把旧版恢复为新的当前版本。锁定状态可在属性中切换，手工编辑仍可进行。来源升级为私密时，相关记忆会继承并保留限制。
- 「移至废纸篓」保留恢复入口。「遗忘记忆」经确认后，会从列表、检索和普通导出中排除该记忆，并持久保存遗忘标记。原始资料可以照常查阅。
- 0.4.0 将资料库升级到版本 3，旧库升级前在资料目录的 `backups/` 中保存 SQLite 副本。普通导出携带活动记忆的当前内容和来源引用。

## 实体关系

- 在资料库左侧打开「实体」，按名称查找人物、项目和主题，可创建、改名、标记私密、归档及恢复。重名实体各自保存，列表和选择器显示类别及 ID 尾号用于区分。
- 已保存的笔记、日记或记忆可从工具栏打开「关系」。选择条目或实体，设置「涉及」「属于」或「相关」，也可在选择器中就地新建实体。可从关系两端查看和打开对象。
- 关系说明和来源均可选。来源可引用一条笔记或日记，支持原文选段与版本核对。实体归档或条目移至废纸篓时关系暂时隐去。恢复对象后，仍有效的关系会重新显示。
- 实体关系模块将资料库升级到版本 4。升级前在资料目录的 `backups/` 中保存旧库副本。普通导出排除涉及遗忘记忆的关系，并为私密实体或继承私密限制的关系要求确认。

## 时间线

- 在资料库左侧打开「时间线」，按日期从近到远浏览笔记、日记和记忆。条目优先按事件日期展示，未设置事件日期时显示 UTC 创建日。同一天按创建时间和条目 ID 稳定排序。
- 可以组合筛选实体、条目类型和日期范围。日期范围包含起止日，实体筛选显示与所选实体直接相连的条目。点击条目打开原文，未保存的修改会触发草稿确认。
- 时间线直接读取现有 SQLite 条目和关系。保存后的日期修改在下次读取时生效，正文修改保留原排序。版本 4 资料库可直接使用。

## 完整备份与恢复

- 在「文件 → 完整备份」选择 ZIP 的保存位置。备份包含已保存的条目、废纸篓、原件、实体、关系、记忆历史和遗忘标记。包含私密内容时需要确认，备份文件未经加密。
- 在「文件 → 从备份恢复」选择备份 ZIP 和存放位置。知迹校验备份并在所选位置下创建一个新资料库。恢复完成后可以打开新库，也可以留在当前库。
- 在「文件 → 打开资料库」选择已有知迹资料库，可回到之前的库。下次启动会打开最近成功打开的资料库。默认库位于当前用户的本地应用数据目录。
- 「导出资料库」仍生成用于阅读和迁移的 Markdown、原件和清单。需要以后恢复整库时，请使用「完整备份」。升级旧库前，知迹会在资料库的 `backups/` 目录中创建 SQLite 迁移副本，迁移失败时会回滚数据库事务。

## 摘要

- 打开一篇已保存的普通笔记或日记，点击「摘要」。DeepSeek 模式沿用当前 Windows 用户的 CC Switch 中为 Codex 保存的 DeepSeek API 配置，使用 `deepseek-flash` 和官方 Responses 接口。知迹按需读该配置，密钥保留在 CC Switch。有时效的预览会显示目标、模型、原文标题和实际使用的片段。点击确认后，知迹复查原文版本、私密标记和配置，再向 DeepSeek 发出请求。 [DeepSeek Responses API](https://api-docs.deepseek.com/guides/responses_api/)
- DeepSeek 的月度预算默认是零。设定美元上限后，每次请求按公开峰值价、模型上下文和输出上限预留费用。收到模型用量后按峰值价重新估算，余额按估算释放。费用状态不明时，预留金额继续占用预算。知迹的估算与服务商账单可能不同。 [DeepSeek 定价](https://api-docs.deepseek.com/quick_start/pricing/)
- 可切换到「本地演练」。演练产生独立的演练点，实际费用为零。两份账本均按 UTC 自然月统计，切换或恢复资料库时继续使用同一份应用账本。
- 确认生成后可选择「用作记忆草稿」。编辑器会带入摘要和原文出处，点击「保存」后才会添加到资料库。此后原文设为私密时，已保存的摘要记忆也会继承该标记。

## 资料库问答

- 在资料库左侧打开「问答」，输入问题后点击「查找资料」。知迹用本机全文索引找出候选原文。可以补填关键词来调整检索范围。
- 检查问题和原文片段，取消勾选不想发送的内容，再点击「确认并发送」。私密、删除和遗忘的条目会被排除。确认前仍可在本机查看候选片段，问答与摘要共用 DeepSeek 配置和月度美元预算。
- 云端预算账本暂时不可用时，仍可查看本机检索到的候选原文。账本恢复后，重新查找资料即可准备发送。
- 答案段落旁的编号对应本次使用的原文。点击编号即可打开条目。DeepSeek 返回的引用必须在本次发送清单中。没有足够证据时，界面会显示依据不足。

## 记忆候选

- 打开已保存的非私密笔记或日记，点击「记忆候选」。选中一段原文，点「预览选段」查看将发送的标题、片段和费用预留上限。点击「确认并生成」才会向 DeepSeek 发送，沿用摘要和问答的配置及月度美元预算。
- 有候选时，点击「用作记忆草稿」可带着原文出处进入编辑器。你可以修改、保存为新记忆，或丢弃草稿。同一原文版本中与已遗忘记忆出处重叠的片段会被拦截。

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
.\.venv\Scripts\python.exe search_test.py .\dist\zhiji-local-api\zhiji-local-api.exe --benchmark
.\.venv\Scripts\python.exe memory_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe relationship_test.py
.\.venv\Scripts\python.exe relationship_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe timeline_test.py
.\.venv\Scripts\python.exe timeline_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe backup_test.py
.\.venv\Scripts\python.exe backup_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe summary_test.py
.\.venv\Scripts\python.exe summary_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe deepseek_summary_test.py
.\.venv\Scripts\python.exe questions_test.py
.\.venv\Scripts\python.exe questions_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
.\.venv\Scripts\python.exe memory_candidates_test.py
.\.venv\Scripts\python.exe memory_candidates_test.py .\dist\zhiji-local-api\zhiji-local-api.exe
Pop-Location
```

构建产物位于 `services/local-api/dist/zhiji-local-api/`，分发时需保留整个目录。开发时以 `python main.py --data-dir <目录>` 启动，打包后以 `zhiji-local-api.exe --data-dir <目录>` 启动。父进程通过标准输入发送 32 个随机字节的小写十六进制文本和换行。后端就绪后回报一行包含 `event`、`protocol` 和 `port` 的 JSON。

后端仅监听动态分配的 `127.0.0.1` 端口。`GET /health` 需要 `Authorization: Bearer <令牌>`。父进程通过标准输入发送 `stop` 并换行来关闭后端。自检通过临时目录验证监听范围、令牌、版本和目录互斥、重启及进程退出。

条目工作区自检使用临时资料库，覆盖初始数据库迁移和备份、并发保存冲突、原件写出后条目事务失败的重试、重复导入、废纸篓恢复、私密导出确认，以及导出包中的正文、元数据和原件校验和。

检索自检使用临时库验证旧库升级、短词与长词的字面匹配、日期和标签筛选、分页、编辑与恢复的事务一致性，以及索引丢失后的重建。可选的一万条语料测试按 50 次首屏查询计算后端 P95。

长期记忆自检覆盖旧库升级时已有原件和索引的保留、多来源与 Unicode 片段、历史恢复、并发冲突和写入回滚、私密继承、普通导出，以及重启和重建索引后遗忘继续生效。

实体关系自检使用 v3 样本库，覆盖升级前备份、原件和记忆历史保留、双向查询、并发去重、来源状态、归档与恢复、遗忘、持续私密限制和 ZIP 清单。0.5.0 已在本机 Windows 桌面用独立资料库验证实体管理、笔记／日记／记忆关系导航、草稿保护、原文选段及窄窗操作。桌面启动、退出回收和长期记忆交互也已回归。0.5.0 NSIS 安装包通过了 D 盘临时目录安装、包内后端条目及关系自检和卸载检查。

时间线自检使用独立样本库，覆盖日期来源、稳定分页、组合筛选、双向直接关系去重、归档与解除、正文和日期编辑、废纸篓恢复、记忆遗忘、输入校验以及重启后的顺序。

备份恢复自检在独立资料库中执行，覆盖并发导入与备份、私密确认、原件缺失时保留已有备份、拒绝损坏备份、恢复后核对搜索和业务数据，以及旧库迁移失败后的回滚与重试。

摘要演练自检覆盖预览与输入一致、确认前原文更新或变为私密的拦截、跨库并发额度、超时预留、失败释放，以及手动保存后的来源和私密继承。使用独立账本和模拟服务。

DeepSeek 自检使用合成的 CC Switch 配置和模拟 HTTPS 响应，覆盖请求格式、配置变化、发送前隐私复查、按用量估算费用和状态不明时的预留。Windows 桌面验收用独立资料库验证了读取现有配置、预览、设置美元预算和切换本地演练。验收期间的 DeepSeek 调用次数为零。

问答自检覆盖本地检索、原文位置、私密过滤、发送范围、引用校验、额度共享和依据不足。Windows 桌面验收使用独立资料库和模拟答复，通过真实本机检索获取候选片段，并验证取消勾选和点击引用后打开原文。

记忆候选自检覆盖原文精确选段、私密拦截、预算共享、遗忘前后版本核对，以及手动保存新记忆。Windows 桌面用独立资料库和模拟响应验证了选段预览、草稿编辑、保存出处和遗忘拦截。

P1 桌面联验在 Windows 11 x64 的 Tauri 调试构建中使用同一独立资料库和同一份美元账本。摘要、问答和记忆候选均在确认后使用模拟响应，费用逐笔计入共享账本。已验证私密原文过滤、点击引用打开原文、记忆草稿经手动保存后入库、模拟服务不可达时释放预占，以及账本故障期间仍能查看问答候选和编辑笔记。账本恢复后重新查找资料即可发送，既有用量继续累计。本轮共结算四次模拟调用，实际 DeepSeek 调用为零。

在本机 Windows 桌面用原生文件对话框验证了完整备份、私密确认、新目录恢复、取消切换时保留草稿、打开失败后继续使用当前库，以及重启后打开上次选中的资料库。

已在本机 Windows 桌面用独立资料库验证时间线首屏与分页、日期来源和私密标记、实体与类型及日期的组合筛选、打开原文、取消丢弃草稿、窄窗口和 Escape 关闭。

0.4.0 在本机 Windows 桌面使用独立样本库验证了源文件选段、历史对比与恢复、锁定后的手工编辑、保存冲突保留草稿，以及从检索进入记忆和从废纸篓恢复或遗忘。NSIS 安装包在 D 盘临时目录完成了安装、包内后端自检与卸载。

0.3.0 的本机 Windows 桌面测试使用一万条中英文混合语料，每种查询预热后测量 40 次，从输入计时到 30 条结果绘制。长词「离线检索」首屏 P95 为 259 ms，双字「周岚」为 264 ms。另用实际窗口验证了中文组字、组合筛选、分页和键盘打开条目、窄窗检索及草稿保护。

NSIS 安装包通过了本机 D 盘临时目录的安装与卸载检查。包内后端通过了条目与检索自检，同一批语料的后端首屏 P95 分别为 30.5 ms 和 34.7 ms。

0.2.1 在本机 Windows x64 的实际窗口中验证了首屏正文编辑、中文文字组合输入、长文滚动、键盘菜单和长列表浏览、窄窗口导航及属性栏、冲突时保留草稿，以及重启后自动打开最近更新的条目。回归测试覆盖中文和空格路径批量导入、去重、废纸篓恢复，以及私密导出的取消、确认和 ZIP 内容校验。NSIS 安装包通过了本机临时目录安装、启动、关闭后进程与端口回收、重启和卸载的检查。

全新 Windows 断网安装及 WebView2 补装仍待验收。
