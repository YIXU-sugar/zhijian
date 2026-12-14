# 环境准备与开发路线

## 当前电脑情况

2026-10-29 已通过只读检查确认：Windows，物理内存约 15.8 GB，检测到 NVIDIA GeForce GTX 1650 与 Intel UHD Graphics 630。没有核实显存容量、CUDA 或驱动兼容性，不以显卡型号承诺本地模型速度。

| 工具 | 已发现位置 | 结论 |
| --- | --- | --- |
| Python | 本机已安装（anaconda 3.11.11） | 已验证；仍建议建立项目独立环境 |
| uv | 本机已安装（0.11.23） | 已验证，可用于创建独立项目环境 |
| Git | 本机已安装 | 已验证 2.54.0.windows.1 |
| Node.js | 本机已安装 | 已验证 v24.15.0；npm 命令也在 PATH 中 |
| Docker | PATH 未发现 docker 命令 | 不等同于确定未安装；后台任务阶段再检查 |

最初提供的工作目录尚不存在，现已创建并保存准备包（临时目录后来已清理，路径略）。同级已有的 `traslation` 目录没有被修改。

环境检查脚本已成功运行：准备文件齐全，7 条评测模板均为有效 JSON。当前解释器已安装 FastAPI、Pydantic、httpx、python-docx、pypdf；尚未发现 Docling 和 sentence-transformers。此检查只确认存在性，不确认应用依赖兼容性或实际解析效果。完整结果保存于 `environment-report.json`。

## 现在需要与以后再需要的东西

现在需要已有的 Python、uv、Git、DeepSeek API Key，以及一篇允许用于测试的英文 PDF 和一份基础 DOCX。编辑器可以继续用当前工具。先验证 API 连通、文档块和问答证据，暂不购买服务器或额外视觉服务。

开始网页时再使用 Node.js、React、TypeScript、Vite、PDF.js 和 KaTeX。第一轮无需把所有前端技术同时学完；先掌握组件、请求和状态展示即可。

准备多人内测时再引入 PostgreSQL/pgvector、Redis、Linux Celery worker、身份认证、私有存储和 HTTPS。Windows 上 Celery 官方不提供支持，因此 worker 使用 WSL2 或 Linux 容器/服务器运行，不依赖原生 Windows 偶然可用的行为。[Celery FAQ](https://docs.celeryq.dev/en/stable/faq.html#windows)

## 环境隔离建议

使用 uv 创建独立 Python 3.11 环境，不直接把全部包安装到 Anaconda base。第一次安装解析器及模型时可能需要联网并下载较大文件；先核对空间与网络，再固定可用依赖。

核心应用准备安装的包为 FastAPI、uvicorn、Pydantic、httpx、python-multipart；文档验证加入 Docling、python-docx、pypdf。检索阶段再引入 sentence-transformers 与对应模型。暂不生成带假版本号的锁文件，实际安装并通过样本后提交 uv.lock。

下面是未来启动实现时可执行的示例，本轮未自动执行，不是现成应用的启动命令：

```powershell
uv venv --python 3.11 .venv
uv pip install --python .venv/Scripts/python.exe fastapi uvicorn pydantic httpx python-multipart
uv pip install --python .venv/Scripts/python.exe docling python-docx pypdf
```

如尚无 Python 3.11，uv 可能需要下载解释器。解析器模型缓存应固定位置并记录版本，部署时验证网络受限场景。

在本准备包中可直接运行：

```powershell
python scripts/check_environment.py --output environment-report.json
```

脚本仅检查本机环境和准备文件；不会联网、不会打印环境变量，也不会调用模型。`.env.example` 暂不复制为带真实密钥的文件；开始实现后再在本地私有 `.env` 中配置。

## 建议的后续代码布局

```text
paper-agent/
  backend/
    app/api/           上传 聊天 文档 任务接口
    app/parsers/       PDF 与 DOCX 解析适配器
    app/models/        文本 视觉 向量模型适配器
    app/translation/   术语与分段翻译
    app/retrieval/     文档过滤 编号匹配 混合检索
    app/qa/            证据组织 回答 引用校验
    app/jobs/          队列 检查点 重试
    app/storage/       私有文件与数据库
    app/budget/        费用预留与实际结算
  frontend/            阅读与聊天界面
  evaluation/          固定样本问题与评测结果
  infra/               内测环境配置
```

这是目录设计，并未创建这些空模块或声称已有实现。

## 分阶段开发与学习

| 阶段 | 实际产出 | 顺带学习 | 进入下一步的条件 |
| --- | --- | --- | --- |
| 0 接通模型 | 一个短文本请求与一个小图片请求的结果、usage 和错误处理 | Python 函数、环境变量、HTTP、JSON | 密钥不泄露，能解释费用与失败原因 |
| 1 文档解析 | PDF 和 DOCX 的结构化 JSON 与原图定位 | 文件、列表与字典、异常 | 人工核对顺序、公式与图片链接 |
| 2 翻译 | 摘要/章节对照译文、术语表、已完成块缓存 | 模块拆分、数据验证、缓存 | 数字和公式标识未被破坏 |
| 3 问答 | 正文、公式、图表三类答案与可点击证据 | 检索、上下文、提示词 | 固定题能区分事实、推断与未知 |
| 4 网页 | 上传、进度、原文与译文、聊天、来源跳转 | React 组件、API 请求、状态 | 重启和失败不丢失已有成果 |
| 5 在线内测 | 登录、文档隔离、持久任务、预算拦截和删除 | 数据库、权限、容器与部署 | 产品范围文档中的发布门槛通过 |

对刚入门的个人开发者，建议按每次 1–2 小时的小任务推进。核心流程可以先按 1–2 周安排探索，完整在线内测通常需要数周；具体取决于投入时间和论文复杂度，不把这些当作交付承诺。

## 第一次实现会话的具体任务

准备一篇 5–15 页、能选中文字且含至少一张图和一个公式的英文 PDF。先解析第一页与摘要并查看原始输出，然后核对某个公式及其前后文，最后翻译摘要和完成三类问答。DOCX 在同一流程跑通后加入验证，避免同时排查多个输入路径。

每一步保留可检查结果。若解析就已错列，不通过更换问答提示词掩盖；若证据正确但回答错误，再检查模型与上下文。优先定位问题发生的阶段。
