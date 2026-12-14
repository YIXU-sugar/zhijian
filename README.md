# 纸间 ZhiJian — 本地论文翻译与对照阅读

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.141-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PyMuPDF](https://img.shields.io/badge/PyMuPDF-1.28-7B2D26)](https://pymupdf.readthedocs.io/)
[![BabelDOC](https://img.shields.io/badge/BabelDOC-0.6.4-4B5563)](https://github.com/funstory-ai/BabelDOC)
[![DeepSeek](https://img.shields.io/badge/DeepSeek-Flash-4D6BFE)](https://platform.deepseek.com/)
[![License](https://img.shields.io/badge/License-AGPL--3.0%20(BabelDOC)-orange)](#7-许可与来源注意)

**PDF 阅读器 + 翻页查词 + 双语对照稿 + 论文问答**，全程本机运行、数据不出本机。

单人本地论文工具：把英文论文变成中文对照稿，原文/译文并排阅读，随手问问题、查联网资料。无账号、无云端上传，全部在本机运行，数据保存在 `data/private`。

## 目录结构

```
zhijian/
├── pyproject.toml        依赖与入口（zhijian-web / zhijian-worker）
├── uv.lock               锁定依赖版本
├── README.md
├── .env.example          环境变量模板
├── .gitignore
├── .run/                 PyCharm 共享运行配置（Web / Worker / Tests）
├── src/zhijian/          Python 包
│   ├── app.py            FastAPI 应用
│   ├── cli.py            命令行入口
│   ├── __main__.py       python -m zhijian web|worker
│   ├── web/              前端静态资源（HTML/CSS/JS）
│   └── bilingual/        双语对照稿（版面解析/翻译/渲染/评测）
├── tests/                离线回归测试（不调用真实模型）
├── scripts/
│   ├── start.ps1         一键启动 Web + Worker
│   └── check_environment.py
├── docs/                 操作、迁移、审计与归档说明
└── （本地运行目录，不提交）：
    .venv/ .python/ .babeldoc-home/ data/ .idea/
```

## 功能

- **BabelDOC 中文译版**：上传 PDF → 后台 worker 调用 BabelDOC 0.6.4 + DeepSeek-Flash，生成保留版式的中文 PDF。
- **双语对照稿（v4 段落级）**：`/bilingual` 页面按段落并排「原文 / 译文」，公式与行内公式以图片保留，标题、图表题注、参考文献单独识别；后台解析 PDF 版面、抽术语表、8 线程并发翻译、校验公式占位符，可下载 Markdown。
- **问答与联网检索**：基于论文的问答；联网检索用智谱独立搜索 API，按次计费。
- **任务与状态**：SQLite + 独立 worker 保存任务，页面轮询进度；服务重启会把残留的 queued/running 标记为「已中断」，不自动续跑，需在页面点「恢复翻译」；正在运行的任务不允许删除（返回 409）。

## 快速开始（PyCharm）

1. PyCharm → **Open**，选择项目根目录（例如 `~/zhijian`；不要只打开 `src`）。
2. Settings → Project → Python Interpreter → 选择 `.venv/Scripts/python.exe`。
3. 项目自带 `.run/` 共享运行配置，右上角直接选：
   - **Web**：`python -m zhijian web`，页面 http://127.0.0.1:8002
   - **Worker**：`python -m zhijian worker`
   - **Tests**：`pytest -q`
4. 两个进程都要能读到环境变量 `DEEPSEEK_API_KEY`（问答/翻译）与 `GLM_API_KEY`（OCR），在运行配置的 Environment 里配置，或提前设到 Windows 用户变量。`.env.example` 仅作说明，程序不会自动加载 `.env`。

命令行：

```powershell
.venv/Scripts/python.exe -m zhijian web
.venv/Scripts/python.exe -m zhijian worker
.venv/Scripts/python.exe -m pytest -q
```

重新安装依赖后还可直接用控制台脚本：`.venv/Scripts/zhijian-web.exe`、`.venv/Scripts/zhijian-worker.exe`。

一键启动（自动设 PAPER_DATA_DIR、后台起 Web + Worker，幂等）：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

健康检查：`GET /healthz`（数据库可读 + 数据目录可写，失败返回 503）。

## 换电脑重建环境

安装 uv 后，在项目根目录：

```powershell
uv venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -e ".[translation,dev]"
```

然后按上一节配置解释器与环境变量；把备份的 `data/private` 拷回项目根目录即可保留论文、聊天、OCR 缓存与译文。

## 双语对照稿：接口与产物

- 接口：`GET /api/bilingual`（列表）、`GET /api/bilingual/{id}`（状态/进度/metrics）、`POST /api/bilingual/{id}/retry`（失败或中断后重试，命中缓存只补未完成段落）、`GET /api/bilingual/{id}/html`（对照阅读片段）、`GET /api/bilingual/{id}/markdown`（下载）、`GET /api/bilingual/{id}/image/EQ1.png`（公式图）、`DELETE /api/bilingual/{id}`。
- 产物目录：`data/private/bilingual/<id>/{source.pdf, state.json, blocks.json, translations.json, metrics.json, formulas/, <stem>_译文_v4.md}`；翻译缓存 `data/private/bilingual/.cache/cache.json`（key 含 PROMPT_VERSION+SYSTEM+上下文，改提示词即失效）。
- 可靠性：PDF 控制字符（`\x01`–`\x1f`）解析时清掉；整段公式占位符过多、连续三轮对不上时自动按句拆译再拼回并整体校验；仍失败的个别段落回退原文，计入 `metrics.failed`。

## 配置

统一路径配置在 `src/zhijian/config.py`：

- `PAPER_DATA_DIR`：数据目录，默认 `data/private`；
- `BABEL_PYTHON`：BabelDOC 使用的解释器，默认当前解释器。

路径与工作目录无关；Web 与 Worker 都需带 `DEEPSEEK_API_KEY`。

## 排查：`unable to open database file`（babel-output/engine.log）

BabelDOC 导入时会在 `~/.cache/babeldoc/cache.v1.db` 建翻译缓存库。若 worker 在受限账户/沙箱里启动、主目录不可写，会抛 `sqlite3.OperationalError: unable to open database file`（表现为「OCR 或翻译未完成」）。

`babel_worker.py` 已有自动回退：探测 `~/.cache/babeldoc` 不可写时，把 `HOME/USERPROFILE` 指到项目内 `.babeldoc-home/`；旧缓存（fonts/models/tiktoken）拷过去即可复用。换机器或删缓存后第一次跑会重新下载字体/分词模型。

## 当前分工和限制

- BabelDOC 0.6.4 + DeepSeek-Flash 翻译；文字问答与检索也用 Flash；GLM-5.3-Flash 处理扫描 OCR、图片与公式。
- 扫描 OCR 最大 3 页并发，跨任务缓存成功页；OCR 坐标为模型估计，需核对公式和图。
- 原文使用浏览器 PDF 阅读器，已取消选字及图片点击提问；引用可跳转页码，未实现精确段落高亮。
- 聊天按论文保存，支持通用问答、论文问答和联网搜索。
- SQLite + 单独 worker 保存任务；异常重领可能重复外部调用，不保证恰好一次。仅用于本机，未做生产环境部署。
- 翻译日志、timings.json、stage-timings.json 保存在各任务 `babel-output` 内；阶段可能重复，不应直接相加。
- 测试：普通终端 `.venv/Scripts/python.exe -m pytest -q` 为 11 passed；受限沙箱内 8 passed / 3 个用例因临时目录权限失败（与代码无关）。
- 备份时停止 Web 和 Worker，复制 `data/private`；迁移前后记录数见 `docs/migration-check.json`。数据含私人论文，不应提交到公开仓库。BabelDOC 采用 AGPL-3.0，公开部署前需核对许可。

## 归档

- 归档时间：2026-12-13；当前为收尾版本，目录结构已按 src-layout 整理。
- 归档压缩包（不含 `.venv`、`.python`、`data`、`.babeldoc-home`）：项目根目录下的 `zhijian-archive-YYYY-MM-DD.zip`。
- 说明见 `docs/ARCHIVE-2026-12-13.md`。
