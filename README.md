<div align="center">

# Evidence Studio

**本地 RAG 知识库 · 从回答中的引用回到原文，随时查看历史快照。**

![API · FastAPI](https://img.shields.io/badge/API-FastAPI-087F73?style=flat-square)
![Vectors · Qdrant](https://img.shields.io/badge/Vectors-Qdrant-B34566?style=flat-square)
![Ranking · BM25 + RRF](https://img.shields.io/badge/Ranking-BM25%20%2B%20RRF-4257A3?style=flat-square)
![UI · React](https://img.shields.io/badge/UI-React-325B7C?style=flat-square)

**简体中文** · [English](README.en.md)　|　[动态演示](#动态演示) · [问答示例](#问答示例) · [快速开始](#快速开始) · [技术设计](#技术设计) · [评测方法](#评测方法) · [使用边界](#使用边界)

</div>

## 动态演示

排课中断后，如何从检查点恢复？从回答打开引用，再从历史记录核对当时的原文。

[![观看 Evidence Studio 产品演示，时长 32 秒](docs/media/intro.webp)](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64)

[观看演示 · 32 秒 · 1080p](https://github.com/user-attachments/assets/a5657795-fc5c-42dc-9d2f-6aa2da293c64)　·　使用实际前端、示例数据和模拟接口。

## 问答示例

**“排课节点崩溃后，需要重新收集学生信息吗？”** 打开回答中的 `[S1]`，对照[示例手册](evaluation/controlled_docs/checkpoint_guide.md)。信息收集完成后，Campus Planner 已经保存了检查点，可以用同一个 `thread_id` 恢复排课。

<details>
<summary>查看排课工作流的引用快照</summary>

![展开引用 S1，核对 checkpoint_guide.md 中的恢复步骤](docs/images/citation-example.png)

</details>

## 快速开始

在本机安装 Docker 和 **Compose 2.24+**，启动 Linux 容器引擎。在仓库根目录运行以下命令。

```sh
docker compose up -d --build
docker compose ps
```

也可以在 Windows PowerShell 中运行 `& '.\Evidence Studio.cmd' -Build`。首次构建完成后，日常双击 `Evidence Studio.cmd` 即可。

1. 打开 <http://127.0.0.1:8000>，新建知识库。上传 [workflow_design.md](evaluation/controlled_docs/workflow_design.md) 并索引。首次索引会从 ModelScope 下载 E5 模型。
2. 在「模型设置」填入兼容 OpenAI 聊天接口的服务地址、模型名和个人 API Key。保存配置无需调用模型，测试连接和问答可能计费。
3. 试问 **“日历接口返回 5xx 和缺少课程名时，分别该怎么处理？”** 展开引用，检查回答有没有区分短暂故障和用户需要补充的信息。原文写的是**最多尝试三次**，包含首次请求。

<details>
<summary>文件格式、模型配置和日常使用</summary>

- 支持批量索引 Markdown、TXT、DOCX 和带文本层的 PDF。扫描件需要先做 OCR。检索和历史记录按知识库隔离。
- 可使用 DeepSeek 等兼容服务。以账号可用的模型为准，项目不提供公共额度。未设置生成模型时仍能导入和索引文档。
- 网页保存的完整配置优先于 `.env`。更换接口地址时要重新输入密钥。更新代码后如需重建，重新运行带 `-Build` 的启动命令。
- 安装、备份、数据卷和故障排查见[运行与配置指南](docs/setup.md)。

</details>

## 技术设计

React 和 TypeScript 负责问答界面。FastAPI 协调文档索引、检索、生成与历史记录。

| 问题 | 实现与取舍 |
| --- | --- |
| 资料里既有自然语言，也有接口名和错误码 | [索引](backend/src/evidence_rag/indexing.py)使用本地 multilingual-e5-small 和 Qdrant。[检索](backend/src/evidence_rag/retrieval.py)用 RRF 合并向量检索与 BM25 的排名，避免直接相加两种分数。 |
| 模型引用了不存在的片段 | [回答服务](backend/src/evidence_rag/answering.py)在生成前检查候选证据，缓冲完整回答并校验引用编号，再通过 SSE 返回。用户会多等一段时间，但无效引用可以在展示前被拦截。 |
| 原文件后来删了，旧回答还能核对吗？ | SQLite 保存当时引用的原文、位置和版本。移除单篇文档后仍可查看快照，删除整个知识库会连同其历史一起删除。 |

## 评测方法

**检索到了目标文档，回答就一定引用了它吗？** 可以分别检查三个环节。

1. 目标文档是否进入前五个检索结果？
2. 回答实际引用的文档里是否有目标文档？[事件解析代码](backend/src/evidence_rag/live_evaluation.py)用 `done.citation_labels` 筛选引用。
3. 证据不足时有没有拒答？证据充分时有没有误拒？

40 条受控样例与 10 条 LangGraph 文档题使用不同材料。旧脚本曾将全部候选来源计为引用，不能用那次统计推断回答质量。复现实验前请先读[评测与验证说明](docs/evaluation.md)。

## 使用边界

- 这是单用户本地应用。文档解析和向量索引在本机完成，**问题、选中的片段和同一会话最近两次提问（每次最多 240 字）会发送给配置的模型服务商**。请勿公开部署或上传未经授权的资料。
- API Key 以明文保存在本机 `runtime-config/model.json`。不要分享配置目录、日志、会话快照或数据卷。
- 校验引用编号不能证明每句话都受到原文支持。重要结论请展开引用核对。

## 详细文档

[运行与配置](docs/setup.md) · [接口与 SSE 事件](docs/api.md) · [评测与复现](docs/evaluation.md)
