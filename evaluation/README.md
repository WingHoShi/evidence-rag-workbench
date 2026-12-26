# 可复现评测材料

`langgraph_sources.json` 固定了 2026-09-10 从 LangGraph 官方 `llms.txt` 发现的 41 篇 Markdown 来源，覆盖入门、State/Node/Edge、Memory、Persistence、Streaming、Human-in-the-loop、错误处理和部署基础。它不包含官方正文。

运行 `python scripts/fetch_langgraph_docs.py` 才会以至少 1 秒间隔下载 Markdown；默认目标是已被 Git 忽略的 `data/demo/langgraph/`。脚本会写出每篇内容的下载时间、字节数和 SHA-256，供后续复现。

`controlled_docs/` 均为本项目原创、明确标记的受控材料。`gold_cases.jsonl` 是 40 条金标，用于原始向量和混合检索对比；每条记录的 `expected_documents` 使用受控文档文件名。

真实运行应将每条记录写成 JSONL 后调用：

```powershell
.\.venv\Scripts\python.exe scripts\score_evaluation.py data\evaluation\hybrid-observations.jsonl --output data\evaluation\hybrid-report.json
```

记录必须包含 `case_id`、`retrieved_documents`、`cited_documents`、`outcome`、`retrieval_ms` 和可选 `generation_ms`、`total_ms`。评分器输出文档 Hit@5、平均文档召回、MRR、nDCG、引用命中、误放行/误拒答和平均/P50/P95 耗时；不生成或伪造任何指标。

`run_controlled_evaluation.py` 会分别输出纯向量和混合检索的文档 Hit@5、平均文档召回、MRR、nDCG、平均/P50/P95 检索耗时与观察记录；只有显式传入 `--with-generation` 并配置真实模型后，才会输出引用、拒答和端到端耗时。真实聊天模型请求可能计费，运行前应确认费用和资料范围。

历史本机观测保存在被 Git 忽略的 `data/evaluation/`，不随仓库分发。实验记录、指标分母与复现限制统一见[评测与验证说明](../docs/evaluation.md)；不能因为存在历史观测，就推定当前模型或部署已重新验收。
