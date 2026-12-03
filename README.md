# MediGraphRAG

基于医疗知识图谱与双路检索（图谱路 + 原文路）的医学问答与试题生成系统，面向临床诊疗指南场景，强调**可溯源**：回答可回链到原文逐字证据与页码。

## 数据来源

本仓库的**知识图谱与知识语料数据**来源于 [Lin-A1/MediGraphRAG](https://github.com/Lin-A1/MediGraphRAG) 原作者（知识句 `knowledge.json` 与图谱抽取产物 `graph.json`）。指南 PDF 为公开发表的临床诊疗指南，仅随仓库附 2–3 篇样例（`data/guidelines_samples/`）用于链路验证；完整指南请自行获取后放入 `data/guidelines/`。

## 系统架构

```
浏览器 (:18084)
   └─ vite dev server (:5173)          web/frontend（Vue 3）
        └─ FastAPI (:8000)             web/api/main.py
             ├─ 意图路由               utils/intent.py + config/intent_routing.yaml
             ├─ 工具层                 utils/orchestrator.py（prompts.py 为提示词唯一合成入口）
             ├─ 图谱路检索             utils/generate.py → utils/Neo4jEntityFetcher.py → Neo4j
             ├─ 原文路检索             utils/doc_retrieval.py → FAISS + BGE（utils/Embedding.py / Rerank.py）
             ├─ 审核闭环               utils/review.py（grounding 溯源校验，默认关）
             └─ 持久化                 utils/chat_store.py / auth.py / library_db.py（SQLite）
```

- **意图路由**：`config/intent_routing.yaml` 定义意图分类关键词与路由策略（YAML 热更新，改后生效无需重启）。
- **双路检索**：图谱路从 Neo4j 子图检索带实体关系的证据；原文路 FAISS 向量检索指南语义单元，返回逐字原文与页码。
- **审核闭环**：`utils/review.py` 的 grounding 校验对照原文核验生成内容（纯规则、默认关闭，settings 面板可开）。
- **角色隔离**：管理员/普通用户/访客权限在后端裁剪字段，前端仅作展示。

## 环境与服务依赖

| 依赖 | 版本/说明 | 用途 |
|---|---|---|
| Python | 3.10（conda 环境，下文以 `med` 为例） | 后端与脚本 |
| Neo4j | Community 5.x，bolt://localhost:7687 | 知识图谱存储 |
| Ollama | 本地模型服务，http://127.0.0.1:11434 | 意图分类 / LLM 生成（qwen2.5:14b 等） |
| Node.js | 18+（npm） | 前端 vite dev server |
| GPU | 可选（faiss-gpu / torch） | 向量检索加速；无 GPU 装 faiss-cpu |

Python 包：`pip install -r requirements.txt`

## 配置修改

**所有真实配置在 `config/` 目录，该目录已被 `.gitignore` 排除，不会入库。** 拉取仓库后自行创建：

1. **`config/config.yaml`**（Neo4j 与模型连接，参照下表字段自行创建）
   ```yaml
   neo4j:
     host: localhost
     port: 7687
     user: neo4j
     password: <你的 Neo4j 口令>
   ```
   **改 Neo4j 密码就改这里**（`neo4j.password`）。`start_all.sh` 与 `scripts/neo4j_import.py` 都从本文件读取口令，改一处即可。

2. **管理员账号**：首次部署用脚本初始化（口令不会落盘到仓库）：
   ```bash
   python3 scripts/bootstrap_admin.py --username admin --password '<口令>' --role admin
   ```
   管理员登录后可在界面强制改密；忘记密码可用 `--reset-password` 重置。

3. **Ollama 地址 / 模型名**：`config/intent_routing.yaml` 的 `settings.ollama_url`、`settings.intent_model`（该文件含路由关键词，属可跟踪配置；若本地有改动不会覆盖你的值）。

## 部署与启动

```bash
# 1. 装依赖
conda create -n med python=3.10 && conda activate med
pip install -r requirements.txt
# 前端
cd web/frontend && npm install && cd ../..

# 2. 起 Neo4j（按你的安装方式，确认 bolt://localhost:7687 可连）
# 3. 起 Ollama 并拉取模型
ollama pull qwen2.5:14b

# 4. 导入知识图谱（见下节）

# 5. 一键启动（后端 uvicorn :8000 + 前端 vite :5173）
bash start_all.sh        # 停止：bash stop_all.sh
```

- Web 入口：http://localhost:5173 （vite 代理 `/qa`、`/health`、`/graph/search`、`/auth` 等到 :8000）
- 健康检查：`curl http://localhost:8000/health`
- `start_all.sh` 含依赖体检（Neo4j 连通性、Ollama、端口占用），体检项报错按提示排查。

## 知识图谱导入

图谱抽取产物在 `data/graph/graph.json`（13,273 条记录，每条含 `knowledge` 知识句 / `entities` 实体列表 / `relation` 关系列表），导入 Neo4j：

```bash
# 先确认 Neo4j 已启动、config/config.yaml 口令正确
python3 scripts/neo4j_import.py                 # 默认导入 data/graph/graph.json
python3 scripts/neo4j_import.py --dry-run       # 只统计不写库
python3 scripts/neo4j_import.py --graph <路径>   # 指定其他抽取产物
```

导入是 **MERGE 幂等**操作，可重复执行不断档。预期规模约 8.5 万节点 / 18.5 万边。节点形态：`(:knowledge/:entity/:description/:type {name})`，实体间以 `(:entity)-[:relation {relation}]->(:entity)` 连接。

> 本体/指南语料（`data/guidelines/` PDF、`data/docs_gl/` 索引、`data/library/` 文档库）不随仓库分发；PDF 自行放入 `data/guidelines/` 后用 `scripts/build_guideline_index.py` 等脚本重建索引。

## 目录速览

```
config/                  运行配置（gitignore，自行创建；含 Neo4j 口令）
data/graph/graph.json    知识图谱抽取产物（入库源）
data/knowledge/          知识语料（graph.json 的上游抽取源）
scripts/                 运维与构建脚本（neo4j_import / bootstrap_admin / 索引构建…）
utils/                   后端核心（检索、审核、认证、持久化）
web/api/                 FastAPI 入口
web/frontend/            Vue 3 前端
start_all.sh             一键启动（含依赖体检）
```
