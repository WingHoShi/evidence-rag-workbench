<div align="center">

# Evidence Studio

**本地 RAG 知识库工作台：从回答中的引用回到原文。**

![API · FastAPI](https://img.shields.io/badge/API-FastAPI-087F73?style=flat-square)
![Vectors · Qdrant](https://img.shields.io/badge/Vectors-Qdrant-B34566?style=flat-square)
![Ranking · BM25 + RRF](https://img.shields.io/badge/Ranking-BM25%20%2B%20RRF-4257A3?style=flat-square)
![UI · React](https://img.shields.io/badge/UI-React-325B7C?style=flat-square)

**简体中文** · [English](README.en.md)

[动态演示](#动态演示) · [产品与功能](#产品与功能) · [问答示例](#问答示例) · [下载与安装](#下载与安装) · [详细使用](#详细使用) · [技术架构](#技术架构) · [评测](#评测方法) · [常见问题](#常见问题) · [使用边界](#隐私与使用边界)

</div>

## 动态演示

排课中断后，如何从检查点恢复？从回答打开引用，再从历史记录核对当时的原文。

[![观看 Evidence Studio 产品演示，时长 32 秒](docs/media/intro.webp)](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64)

[观看演示 · 32 秒 · 1080p](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64)　·　使用实际前端、示例数据和模拟接口。

## 产品与功能

Evidence Studio 将本地资料整理为可检索的知识库，以检索增强生成（RAG）回答问题，并保留回答所引用的原文快照。它适合需要追溯依据的个人学习、技术文档查询和资料整理；示例材料也可用于体验从故障处理手册查找恢复步骤的过程。

| 模块 | 输入与用途 | 结果与边界 |
| --- | --- | --- |
| 知识库 | 创建多个知识库，选择当前资料范围 | 检索和会话历史按知识库隔离 |
| 文档导入 | 批量上传 Markdown（`.md`、`.markdown`）、TXT、DOCX、带文本层的 PDF | 上传后手动启动索引；扫描件需先做 OCR |
| 索引与检索 | 文档解析、切分，本地 multilingual-e5-small 向量化 | Qdrant 向量检索与 BM25 词项检索，通过 RRF 融合排名 |
| 有依据的问答 | 问题、当前知识库及检索片段 | 生成回答和引用；证据不足时可拒答 |
| 引用与历史 | 展开回答中的引用或历史记录 | 查看当时保存的文件名、位置和片段，删除单篇文件后快照仍在 |
| 模型设置 | 自备兼容 OpenAI 的接口地址、模型名和密钥 | 保存本机配置，可主动测试连接；不提供模型额度 |
| 评测 | 受控题集或独立文档验收集 | 分别观察检索命中、实际引用和拒答行为，见[评测说明](docs/evaluation.md) |

默认单文件上限为 20 MiB，单知识库上限为 100 MiB，可在[配置模板](.env.example)中查看对应变量。同一库按文件内容去重。索引另有 [DOCX、PDF 和片段数量限制](docs/setup.md#文档导入与解析限制)。通过 API 删除整个知识库也会删除其历史，删除单篇文档会保留历史快照。

## 问答示例

| 步骤 | 内容 |
| --- | --- |
| 输入 | 「排课节点崩溃后，需要重新收集学生信息吗？」 |
| 查阅引用 | 展开回答中的 `[S1]`，查看 [checkpoint_guide.md](evaluation/controlled_docs/checkpoint_guide.md) |
| 对照原文 | 虚构的 Campus Planner 在信息收集后保存检查点；排课节点崩溃后可从上一个完成的检查点恢复，同一检查点属于同一个 `thread_id`。 |

![展开引用 S1，核对检查点恢复步骤](docs/images/citation-example.png)

另一个示例是上传 [workflow_design.md](evaluation/controlled_docs/workflow_design.md)，询问日历接口返回 5xx 和缺少课程名的处理差异：原文规定前者最多尝试三次（包括首次请求），后者应暂停并向用户确认。

## 下载与安装

**当前以源码 + Docker 方式分发，不提供预打包安装程序。** 可在 [GitHub Releases](https://github.com/WingHoShi/evidence-rag-workbench/releases) 下载源码压缩包：

- [下载 v1.0.0 源码 ZIP](https://github.com/WingHoShi/evidence-rag-workbench/releases/download/v1.0.0/evidence-rag-workbench-v1.0.0.zip)，解压后进入项目根目录。发布包只包含该版本的代码。
- 要使用主分支上的后续修复，可用 Git 克隆仓库。

```sh
git clone https://github.com/WingHoShi/evidence-rag-workbench.git
cd evidence-rag-workbench
```

**运行环境：** Docker Desktop 或 Docker Engine，Compose **2.24+**，Docker 引擎运行 Linux 容器。首次构建和下载模型需要网络。Windows 用户在项目根目录的 PowerShell 中首次执行：

```powershell
& '.\Evidence Studio.cmd' -Build
```

构建完成后，日常可双击 `Evidence Studio.cmd`。macOS / Linux 用户在项目根目录执行：

```sh
docker compose up -d --build
```

打开 **[http://127.0.0.1:8000](http://127.0.0.1:8000)**。更新代码后需要重建时，Windows 重新运行带 `-Build` 的命令；Compose 用户重新运行上面的构建命令。更多环境要求和故障排查见[运行与配置指南](docs/setup.md)。

### 第一次使用

1. 下载并解压源码，或克隆仓库；安装并启动 Docker。
2. 按上面的系统对应命令启动，在浏览器打开本机地址。
3. 新建知识库，上传示例文件 [checkpoint_guide.md](evaluation/controlled_docs/checkpoint_guide.md)，并手动开始索引。首次索引会从 ModelScope 下载 E5 模型，需要网络和等待时间。
4. 在「模型设置」填写兼容 OpenAI 聊天接口的基础地址、模型名和自己的 API Key，保存配置。基础地址不要包含完整的 `/chat/completions` 路径。
5. 提问「排课节点崩溃后，需要重新收集学生信息吗？」，展开回答中的引用，与原文核对。

> 不配置生成模型也能导入和索引文档。保存模型配置不会调用模型；测试连接和问答可能计费，项目不提供公共额度。网页保存的完整配置优先于 `.env`。

## 详细使用

### 从导入到核对

1. 在目标知识库上传文件后手动索引。「全部开始索引」会依次处理当前库所有等待索引和失败的文档，包括搜索结果之外的文件。
2. 索引完成后点击提问或按 Ctrl / ⌘ + Enter。问题最多 4000 字符。「模型设置」可选 1–5 条来源（默认 5），按候选片段计数，同一文件可能贡献多条。回答只展示实际引用的片段。
3. 在历史记录中打开会话可继续追问，选择「新提问」可开始独立会话。取消或断线后先检查历史再重试，模型请求可能已经计费。删除上传副本不会修改来源文件。
4. 重要结论仍需人工判断：引用编号有效不代表回答中的每句话都受到原文支持。

### 数据与维护

| 保存位置 | 内容 |
| --- | --- |
| Docker 命名卷 `app_data` | SQLite 业务数据和上传副本 |
| Docker 命名卷 `qdrant_storage` | 向量和来源元数据 |
| Docker 命名卷 `model_cache` | Embedding 模型缓存 |
| 宿主机 `runtime-config/` | 网页模型配置，包含明文 API Key |

备份前应确认业务库、上传资料和向量之间的对应关系，并单独保护配置目录。Compose 项目名会影响命名卷选择；迁移或改目录名前先确认卷名与备份。`docker compose down` 保留命名卷，追加 `-v` 会删除命名卷数据，不能作为普通重启命令。详见[数据与维护](docs/setup.md#数据与维护)。

<details>
<summary>查看状态与日志</summary>

```sh
docker compose ps
docker compose logs --tail 100 api
```

健康接口为 [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)；健康检查不能代替完整的上传、索引和真实问答验证。

</details>

## 技术架构

```mermaid
flowchart LR
    U[用户] --> UI[React + TypeScript]
    UI --> API[FastAPI]
    API --> P[解析与切分]
    P --> E[本地 E5 Embedding]
    E --> Q[Qdrant]
    API --> R[向量检索 + BM25]
    Q --> R
    R --> F[RRF 排名融合]
    F --> C{有可用证据}
    C -->|有| L[兼容 OpenAI 的模型服务]
    C -->|无| N[拒答]
    N -->|SSE 事件| UI
    L --> V[引用编号校验]
    V -->|SSE 事件| UI
    API --> DB[SQLite：文档、会话与引用快照]
```

| 设计 | 实现与取舍 |
| --- | --- |
| 检索 | [索引](backend/src/evidence_rag/indexing.py)分批写入本地 E5 向量。[检索](backend/src/evidence_rag/retrieval.py)只使用当前库已完成索引的文档版本，缓存最近一个库的 BM25 索引，用 RRF 合并词项和向量排名，避免直接相加不同量纲的分数。 |
| 回答 | [回答服务](backend/src/evidence_rag/answering.py)通过 SSE 实时报告进度，缓冲完整回答并校验引用编号后才发送正文。收到 `done` 才能确认已保存。 |
| 追溯 | [数据库](backend/src/evidence_rag/database.py)保存历史及引用快照，便于文件删除后回看，也意味着隐私清理必须考虑历史和备份。 |
| 配置 | [模型配置](backend/src/evidence_rag/model_config.py)保存在本机；网页已有完整配置时优先于环境配置，更换接口地址需重新输入密钥。 |

## 评测方法

检索命中与回答实际引用是不同结果。项目分别检查：

1. 受控评测的前五个检索片段是否命中预期文档。实时验收无法还原原始排名，检索命中率显示为「未观测」。
2. 实际引用是否包含预期文档；[事件解析](backend/src/evidence_rag/live_evaluation.py)依据 `done.citation_labels` 筛选。
3. 证据不足时是否拒答，以及证据充分时是否误拒。

仓库有 **40 条原创受控样例**，另有 **10 条 LangGraph 文档验收题**，两组材料和范围不同。受控脚本默认只测检索，显式加 `--with-generation` 才调用聊天模型。2026-12-26 的受控集记录只测试检索。旧脚本曾将全部候选来源计为引用，不能据此推断回答质量。历史观测、指标定义及复现条件见[评测与验证说明](docs/evaluation.md)。这些结果不保证其他资料或回答的准确率。

## 项目结构与文档

```text
backend/src/evidence_rag/   后端、索引、检索、回答和持久化
frontend/                   React + TypeScript 工作台
evaluation/                 受控资料与评测题
scripts/                    启动和评测脚本
docs/                       配置、接口和评测说明
compose.yaml                应用及 Qdrant 的 Compose 配置
Evidence Studio.cmd         Windows 启动入口
```

- [运行与配置](docs/setup.md)：安装、数据卷、备份和原生开发。
- [接口与 SSE 事件](docs/api.md)：API 请求与事件格式。
- [评测与复现](docs/evaluation.md) · [评测材料](evaluation/README.md)：实验范围、材料和指标。
- [提交问题或反馈](https://github.com/WingHoShi/evidence-rag-workbench/issues)。

## 常见问题

**页面打不开或端口被占用？** 确认 Docker 引擎和容器运行，查看 `docker compose ps` 和日志；默认只绑定本机 8000 端口。不要同时在同一端口启动另一套开发服务。

**没有 API Key 能用吗？** 可以导入和索引；生成回答需要自行配置兼容接口。检查地址、模型权限、额度和网络，测试连接可能计费。

**首次索引为什么慢？** 首次需要下载或加载 E5，CPU 索引也需要时间。查看任务状态和错误，再决定是否重试。

**PDF 为什么无法索引？** 确认文字可复制；扫描件需要先做 OCR。支持的格式和默认容量见[产品与功能](#产品与功能)。

**更新后还是旧版本？** 更新源码后重新构建：Windows 使用 `& '.\Evidence Studio.cmd' -Build`，其他系统使用 `docker compose up -d --build`。

**如何备份或重置？** 先确认并备份业务数据、向量、上传副本和单独挂载的配置；删除命名卷会造成数据丢失。操作前阅读[数据与维护](docs/setup.md#数据与维护)。

**修改了 `.env` 为什么未生效？** 网页已有配置文件时优先使用网页配置；环境配置变更还需要重新加载运行配置。不要为排查模型问题删除数据卷。

## 隐私与使用边界

- 这是面向单用户的本地应用，不要直接公开部署，也不要上传未经授权的资料。
- 默认部署在本机解析和索引文档。调用生成模型时，**问题、候选片段及对应文件名和章节、同一会话最近两次提问（每次最多 240 字）会发送给配置的模型服务商**。最终未引用的候选片段也可能已发送。
- API Key 明文保存在宿主机 `runtime-config/model.json`。配置、日志、数据卷、备份和历史快照可能包含密钥或敏感资料，分享前应检查并保护。
- 引用编号校验不是逐句事实核验；重要结论请打开原文自行判断。删除文档副本不会自动抹除历史快照或备份。
