from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from pydantic import BaseModel
from typing import List, Dict, Optional
import json
import os
import yaml
import re
import datetime
import time
import hashlib
import hmac
import subprocess
import sys
import uuid
from urllib.parse import unquote
from metagpt.logs import logger
from metagpt.roles import Role  # 先加载 roles，规避 metagpt 循环导入（同 main.py，见复现记录错误22）
from metagpt.team import Team
import asyncio
from functools import lru_cache
from neo4j import GraphDatabase

from utils.generate import MedicalKnowledgeFetcher

# S1 意图中枢 / S2 编排：共享状态 + 轻量编排（见 11.14 架构设计评审）
from utils.qa_state import QAState
from utils.orchestrator import run_qa, STAGE_LABELS

# P1（S8 底座）：登录/会话/角色 + 文档库 SQLite 投影（见 data/eval/system_auth_db_design.md）
from utils import auth as authmod
from utils import library_db as libdb
from utils import chat_store as chatdb
# P3 治理：设置表/审计/备份（见同设计稿 §5-6）
from utils import governance as gov
from web.api.gov_api import router as gov_router

# 忽略 DeprecationWarning
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)

# 初始化 FastAPI 应用
app = FastAPI(title="Medical Knowledge API")

# 配置 CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# P3 治理路由：/qa/admin/*（设置/用户/审计/备份）+ /auth/change-password + /auth/avatar
# 前缀均在 vite proxy 覆盖内（'/qa'、'/auth'），vite.config.js 零改动（11.16 教训）。
app.include_router(gov_router)


@app.on_event("startup")
async def _p3_gov_startup():
    """治理表就绪 + 每日至多一次自动备份（守护线程，失败安全不拖垮主服务）。"""
    try:
        gov.ensure_gov_schema()
        gov.start_backup_scheduler()
    except Exception as e:  # noqa: BLE001
        logger.warning("P3 governance startup init failed: %s", e)

# S5d：指南 PDF 服务（引用来源行「点击跳转 PDF 对应页」用）。
# P1 改造：裸 StaticFiles → 登录后 FileResponse，根治公网无鉴权全文下载；
# 前端 http-proxy 的 /qa 前缀匹配不变、vite.config.js 零改动；浏览器 PDF 阅读器认 #page=N。
_GL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'data', 'guidelines')
# S7b：上传指南 PDF 的独立目录，与 QA 语料 data/guidelines/ 物理隔离。
_LIB_PDF_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'data', 'library', 'pdfs')


def _serve_pdf(base_dir, filename, user):
    """鉴权后返回 PDF：路径穿越拦截 + 仅 .pdf。"""
    name = os.path.basename((filename or "").replace("\\", "/"))
    if not name or not name.lower().endswith(".pdf"):
        raise HTTPException(status_code=404, detail="not found")
    path = os.path.join(base_dir, name)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type="application/pdf",
                        filename=name, content_disposition_type="inline")


@app.get("/qa/guidelines/{filename:path}")
async def guidelines_pdf(filename: str, user=Depends(authmod.require_user)):
    return _serve_pdf(_GL_DIR, filename, user)


@app.get("/qa/library/pdfs/{filename:path}")
async def library_pdf(filename: str, user=Depends(authmod.require_user)):
    return _serve_pdf(_LIB_PDF_DIR, filename, user)


# ---------------------------------------------------------------------------
# P1 登录 / 会话 / 退出（S8 底座）。Cookie: mg_sid（HttpOnly）；脚本可用 Bearer。
# P3：登录审计、session_ttl_hours 设置生效、must_change_password 透传。
# ---------------------------------------------------------------------------
def _req_ip(request: Request):
    return request.client.host if request.client else None


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/auth/login")
async def auth_login(req: LoginRequest, request: Request):
    user = authmod.authenticate(req.username, req.password)
    if user is None:
        gov.audit("auth.login_fail", target=req.username, ip=_req_ip(request))
        raise HTTPException(status_code=401, detail="invalid credentials")
    ttl = gov.get_overrides().get("session_ttl_hours", authmod.SESSION_TTL_HOURS)
    token = authmod.create_session(user["user_id"], ttl_hours=ttl)
    out = {"ok": True, "username": user["username"], "role": user["role"],
           "user_id": user["user_id"],
           "must_change_password": bool(user.get("must_change_password"))}
    gov.audit("auth.login", target=user["username"], actor=user["username"],
              ip=_req_ip(request))
    resp = JSONResponse(content=out)
    resp.set_cookie(authmod.COOKIE_NAME, token, httponly=True, samesite="lax",
                    max_age=ttl * 3600, path="/")
    return resp


@app.post("/auth/logout")
async def auth_logout(request: Request):
    user = authmod.get_session_user(authmod.get_request_token(request))
    if user:
        gov.audit("auth.logout", target=user["username"], actor=user["username"],
                  ip=_req_ip(request))
    authmod.destroy_session(authmod.get_request_token(request))
    resp = JSONResponse(content={"ok": True})
    resp.delete_cookie(authmod.COOKIE_NAME, path="/")
    return resp


@app.get("/auth/me")
async def auth_me(request: Request):
    """S8-P6：匿名态感知——allow_anonymous 开时返回匿名标记，前端据此放行 QA 页。"""
    user = authmod.get_session_user(authmod.get_request_token(request))
    if user is not None:
        out = authmod.sanitize(user)
        out["ok"] = True
        out["avatar_url"] = ("/auth/avatar/%d" % user["user_id"]) if user.get("avatar_path") else None
        return out
    # 未登录：检查匿名模式
    try:
        from utils import governance as gov
        if gov.get_overrides().get("allow_anonymous"):
            return {"ok": True, "anonymous": True, "allow_anonymous": True}
    except Exception:  # noqa: BLE001
        pass
    raise HTTPException(status_code=401, detail="Not authenticated")

# 初始化知识获取器
fetcher = MedicalKnowledgeFetcher()

# Neo4j配置
# 【改造·配置归一化】Neo4j 凭证统一从 config/config.yaml 读取（根治双轨配置，见错误25）
_cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'config', 'config.yaml')
with open(_cfg_path, 'r', encoding='utf-8') as _cfgf:
    _cfg = yaml.safe_load(_cfgf)
NEO4J_URI = f"bolt://{_cfg['neo4j']['host']}:{_cfg['neo4j']['port']}"
NEO4J_USER = _cfg['neo4j']['user']
NEO4J_PASSWORD = _cfg['neo4j']['password']

# 定义请求和响应模型
class KeywordRequest(BaseModel):
    keyword: str

class KeywordResponse(BaseModel):
    keywords: List[str]

class GraphSearchRequest(BaseModel):
    keyword: str

class Node(BaseModel):
    name: str
    category: str
    value: Optional[int] = 1
    symbolSize: Optional[int] = 50
    color: Optional[str] = None
    isBaseNode: bool = False

class Link(BaseModel):
    source: str
    target: str
    label: Optional[str] = None

class GraphResponse(BaseModel):
    nodes: List[Node]
    links: List[Link]

# 从知识清洗结果中提取结构化的知识点列表
def extract_knowledge_list(raw_knowledge_text):
    if raw_knowledge_text is None:
        logger.warning("清洗结果为 None，按空文本处理（改造B-3容错）")
        raw_knowledge_text = ""
    logger.info("开始提取知识点列表...")
    # 正则表达式匹配 JSON 格式的知识点
    pattern = r'```json(.*?)```'
    matches = re.findall(pattern, raw_knowledge_text, re.DOTALL)
    
    if matches:
        logger.info(f"找到 {len(matches)} 个JSON块")
        # 第一个智能体（知识清洗）的输出通常在第一个JSON块
        try:
            knowledge_data = json.loads(matches[0].strip())
            if isinstance(knowledge_data, dict) and "knowledge" in knowledge_data:
                knowledge_list = knowledge_data["knowledge"]
                if isinstance(knowledge_list, list):
                    logger.info("成功提取知识点列表")
                    return knowledge_list
                else:
                    logger.warning("knowledge字段不是列表类型，转换为列表")
                    return [str(knowledge_list)]
        except json.JSONDecodeError as e:
            logger.error(f"知识点JSON解析错误: {e}")
    
    logger.warning("未找到结构化的知识点数据，将原始文本转换为列表")
    return [raw_knowledge_text]

# 从智能体输出中提取试题JSON
def extract_question_from_output(output_text):
    if output_text is None:
        logger.warning("出题输出为 None，按空文本处理（改造B-3容错）")
        output_text = ""
    logger.info("开始提取试题JSON...")
    # 尝试匹配独立的JSON块（特别是在输出最后部分）
    json_pattern = r'```json\s*(.*?)\s*```'
    matches = re.findall(json_pattern, output_text, re.DOTALL)
    
    if matches:
        logger.info(f"找到 {len(matches)} 个JSON块")
        # 第二个智能体（试题生成）的输出通常在最后一个JSON块
        last_json = matches[-1].strip()
        try:
            question_data = json.loads(last_json)
            # 检查是否是试题格式
            if isinstance(question_data, dict):
                # 处理嵌套的questions数组格式
                if 'questions' in question_data and isinstance(question_data['questions'], list) and len(question_data['questions']) > 0:
                    logger.info("找到嵌套的questions数组，提取第一个问题")
                    first_question = question_data['questions'][0]
                    # 合并topic和question
                    if 'topic' in question_data:
                        first_question['topic'] = question_data['topic'] + '\n' + first_question.get('question', '')
                    return first_question
                # 处理直接试题格式
                elif ('topic' in question_data or 'question' in question_data) and 'options' in question_data:
                    logger.info("找到直接试题格式")
                    return question_data
                else:
                    logger.warning(f"JSON块格式不符合预期: {question_data.keys()}")
        except json.JSONDecodeError as e:
            logger.error(f"试题JSON解析失败: {e}")
    
    # 如果上述方法失败，尝试使用更宽松的正则表达式查找
    try:
        # 查找包含试题特征的JSON对象
        json_like = re.search(r'\{\s*"topic".*?\}|\{\s*"question".*?\}', output_text, re.DOTALL)
        if json_like:
            question_data = json.loads(json_like.group(0))
            if isinstance(question_data, dict) and (
                    'topic' in question_data or 
                    'question' in question_data
                ) and 'options' in question_data:
                logger.info("使用宽松模式成功提取到试题")
                return question_data
    except (json.JSONDecodeError, AttributeError) as e:
        logger.error(f"宽松模式提取失败: {e}")
    
    logger.error("未能从输出中提取有效的试题JSON")
    return None

# 标准化试题格式
def standardize_question_format(question_data):
    logger.info("开始标准化试题格式...")
    if not isinstance(question_data, dict):
        logger.error(f"试题数据格式不符合预期: {type(question_data)}")
        return None
    
    # 检查必要字段
    required_fields = {
        'topic': question_data.get('topic', question_data.get('question', '')),
        'options': question_data.get('options', {}),
        'answer': question_data.get('answer', ''),
        'parse': question_data.get('parse', question_data.get('analysis', 
                 question_data.get('explanation', '')))
    }
    
    # 验证必要字段
    if not required_fields['topic'] or not required_fields['options'] or not required_fields['answer']:
        logger.error(f"试题缺少必要字段: {required_fields}")
        return None
    
    logger.info("试题格式标准化成功")
    return required_fields

# 获取知识点和生成试题（一站式接口）
def _get_fetcher():
    """返回全局知识获取器实例（重建于出题剔除时误删，原带 lru_cache）"""
    return fetcher

# ---- S5-UI：/qa 与 /qa/stream 共用的日志 / 响应构造（字段口径逐字不变）----
def _qa_log_rec(state, question, level, t0):
    """构造 qa_log.jsonl 的单条记录。两端点共用，保证 24 字段与消融取数一致。"""
    answer = state.final
    knowledges = state.evidences
    rec = {
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "question": question,
        "user_level": level,
        "knowledges": knowledges,
        "answer": answer,
        "retrieval_s": round(state.retrieval_s, 2),
        "generation_s": round(state.generation_s, 2),
        "total_s": round(time.time() - t0, 2),
        "n_knowledges": len(knowledges),
        # P1 冻结的扩展字段（语义不变；S1 起 reasoning 为完整可审计轨迹）
        "reasoning": state.reasoning,
        "intent": None,          # 由 state.to_log_fields() 覆盖为真值
        "confidence": None,      # 由 state.to_log_fields() 覆盖为 S4 审核值
        "traceability": state.traceability,  # S5a：Doc 路启用时为等长溯源列表，否则 None
    }
    rec.update(state.to_log_fields())   # S1/S2/S3/S4 的可观测补充字段
    return rec


def _write_qa_log(rec):
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'logs', 'qa_log.jsonl')
    with open(log_path, 'a', encoding='utf-8') as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + '\n')


def _qa_response(state):
    """与 S4 的 /qa 返回结构逐字一致；/qa/stream 的 done 事件复用它。

    S5a：Doc 路启用时追加 traceability（响应 14 键）；默认关闭时不追加，
    与 S4 的 13 键响应逐字节一致——消融基线保护。
    """
    resp = {
        "answer": state.final,
        "knowledges": state.evidences,
        "reasoning": state.reasoning,
        "intent": state.intent,
        "intent_label": state.intent_label,
        "intent_confidence": state.intent_result.confidence,
        "trace_id": state.trace_id,
        # ---- S2 新增：前端意图 / 检索策略可视化 ----
        "short_circuit": state.short_circuit,
        "retrieval_meta": state.retrieval_meta or None,
        "prompt_profile": state.prompt_profile or None,
        # ---- S3 新增：结构化 CoT，前端推理链面板消费 ----
        "reasoning_chain": state.reasoning_chain or None,
        # ---- S4 新增：审核结论与可解释置信度 ----
        "confidence": state.confidence,
        "review": state.review or None,
    }
    if state.traceability is not None:
        resp["traceability"] = state.traceability
    return resp


def _sse(obj):
    """单 JSON 行 SSE 帧（前端用 fetch + ReadableStream 自行解析）。"""
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


class QARequest(BaseModel):
    question: str
    user_level: str = "doctor"  # doctor=专业模式 / patient=通俗模式（P1 已启用，后端消费）

@app.post("/qa")
async def qa_endpoint(request: QARequest, user=Depends(authmod.require_read)):
    """QA 问答接口（S4 编排）。

    流程：意图中枢 →（非医学短路 | RetrievalAgent → 生成执行器 → ComposerAgent）
          → ReviewAgent 审核闭环（最多 1 次否决回环）→ 落盘。
    意图仍是流程第一个节点、唯一决策点；检索策略由 RetrievalPlan 全量驱动
    （focus / candidate_k / expand_graph / rerank_threshold / top_k）。
    S3 的 reasoning_chain 为「证据 → 推论 → 结论」结构化推理链；S4 的
    confidence 由规则化审核层可解释扣分计算，审核不改写回答文本。
    详版日志：提问 / 依据知识 / 回答 / 推理链 / 审核结果 / 分阶段耗时
              / 意图与检索轨迹 -> logs/qa_log.jsonl
    """
    import json as _json, datetime as _dt, time as _time
    try:
        t0 = _time.time()
        level = request.user_level if request.user_level in ("doctor", "patient") else "doctor"
        state = QAState(question=request.question, user_level=level)
        run_qa(state, _get_fetcher())   # ① → ② → ③ → ④ 组织 → ⑤ 审核闭环（可回环 1 次）

        rec = _qa_log_rec(state, request.question, level, t0)
        _write_qa_log(rec)
        # S8-P4：登录用户对话持久化（匿名不存；欢迎语由前端自理）
        if user:
            chatdb.append_message(user["user_id"], "user", request.question)
            chatdb.append_message(user["user_id"], "assistant", state.final,
                                  meta=_qa_response(state))
        logger.info(
            f"QA完成: 问题='{request.question[:30]}' 意图={state.intent}"
            f"({state.intent_label}/{state.intent_result.method}) 短路={state.short_circuit}"
            f" focus={state.retrieval_meta.get('focus') if state.retrieval_meta else None}"
            f" 依据{len(state.evidences)}条"
            f" 审核={(state.review or {}).get('verdict')}/conf={state.confidence}"
            f"/回环={(state.review or {}).get('retries', 0)} 总{rec['total_s']}s"
        )
        return _qa_response(state)
    except Exception as e:
        logger.error(f"QA 问答出错: {str(e)}")
        raise HTTPException(status_code=500, detail=f"QA 失败: {str(e)}")


@app.post("/qa/stream")
async def qa_stream_endpoint(request: QARequest, user=Depends(authmod.require_read)):
    """S5-UI：阶段级 SSE 问答流（①~⑤ 逐阶段点亮，不做 token 级流式）。

    与 /qa 共用同一个 run_qa(state, fetcher)：Agent 调用顺序、prompt、
    检索与生成层零改动，差别仅在额外传入 on_stage 事件回调。因此 /qa
    仍是消融 / 回归评测的唯一基线入口，两者答案文本口径一致。

    结束时复用 _qa_log_rec / _qa_response 落同一条 24 字段日志，保证 UI
    上的真实提问不断档、S6 评测取数口径不变。同步编排放在线程池，避免
    SSE 长连接持续占用事件循环。
    """
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    level = request.user_level if request.user_level in ("doctor", "patient") else "doctor"
    state = QAState(question=request.question, user_level=level)
    t0 = time.time()

    def _push(item):
        # worker 在线程池里执行，必须经 call_soon_threadsafe 回到事件循环
        loop.call_soon_threadsafe(queue.put_nowait, item)

    def on_stage(payload):
        _push({"event": "stage", "data": payload})

    def worker():
        try:
            run_qa(state, _get_fetcher(), on_stage=on_stage)
            rec = _qa_log_rec(state, request.question, level, t0)
            _write_qa_log(rec)
            # S8-P4：登录用户对话持久化（与 /qa 同口径）
            if user:
                chatdb.append_message(user["user_id"], "user", request.question)
                chatdb.append_message(user["user_id"], "assistant", state.final,
                                      meta=_qa_response(state))
            logger.info(
                f"QA流完成: 问题='{request.question[:30]}' 意图={state.intent}"
                f" 审核={(state.review or {}).get('verdict')}/conf={state.confidence}"
                f"/回环={(state.review or {}).get('retries', 0)} 总{rec['total_s']}s"
            )
            _push({"event": "done", "data": _qa_response(state)})
        except Exception as e:
            logger.error(f"QA 流问答出错: {str(e)}")
            _push({"event": "error", "data": {"message": str(e)}})
        finally:
            _push(None)

    loop.run_in_executor(None, worker)

    async def gen():
        yield _sse({"event": "start", "data": {
            "trace_id": state.trace_id,
            "stages": [{"stage": i, "label": STAGE_LABELS[i]} for i in range(1, 6)],
        }})
        while True:
            item = await queue.get()
            if item is None:
                break
            yield _sse(item)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def get_node_color(category):
    """根据节点类别返回颜色"""
    color_map = {
        "知识点": "#1976d2",
        "疾病": "#ef4444",
        "症状": "#22c55e",
        "药物": "#f59e0b",
        "entity": "#1976d2",
        "knowledge": "#8b5cf6",
    }
    return color_map.get(category, "#64748b")

@app.post("/graph/search")
async def search_graph(request: GraphSearchRequest, user=Depends(authmod.require_user)):
    try:
        print(f"开始查询关键词: {request.keyword}")
        driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
        
        with driver.session() as session:
            # 首先检查数据库中是否有数据
            check_query = "MATCH (n) RETURN count(n) as count"
            count_result = session.run(check_query)
            total_nodes = count_result.single()["count"]
            print(f"数据库中总节点数: {total_nodes}")
            
            if total_nodes == 0:
                print("数据库为空")
                return GraphResponse(nodes=[], links=[])

            # 使用更简单的查询策略，避免重复边
            base_query = """
            MATCH (n)-[r]-(m)
            WHERE n.name CONTAINS $keyword OR m.name CONTAINS $keyword
            WITH n, r, m
            ORDER BY n.name, m.name, type(r)
            WITH n, r, m, 
                 CASE WHEN n.name < m.name THEN [n.name, m.name] ELSE [m.name, n.name] END as node_pair
            WITH DISTINCT node_pair, r
            RETURN node_pair[0] as source_name, node_pair[1] as target_name, type(r) as rel_type
            """
            
            print(f"执行基础查询: {base_query}")
            base_result = session.run(base_query, keyword=request.keyword)
            base_records = list(base_result)
            print(f"基础查询返回记录数: {len(base_records)}")
            
            # 处理基本节点结果
            nodes = {}
            links = []
            
            # 首先收集所有节点
            for record in base_records:
                source_name = record["source_name"]
                target_name = record["target_name"]
                
                if source_name not in nodes:
                    nodes[source_name] = Node(
                        name=source_name,
                        category="知识点",  # 默认类别
                        color=get_node_color("知识点"),
                        isBaseNode=source_name == request.keyword,
                        symbolSize=60 if source_name == request.keyword else 50
                    )
                
                if target_name not in nodes:
                    nodes[target_name] = Node(
                        name=target_name,
                        category="知识点",  # 默认类别
                        color=get_node_color("知识点"),
                        isBaseNode=target_name == request.keyword,
                        symbolSize=60 if target_name == request.keyword else 50
                    )
            
            # 然后添加关系
            for record in base_records:
                source_name = record["source_name"]
                target_name = record["target_name"]
                rel_type = record["rel_type"]
                
                # 检查是否已存在相同的链接
                if not any(l.source == source_name and l.target == target_name and l.label == rel_type for l in links):
                    links.append(Link(
                        source=source_name,
                        target=target_name,
                        label=rel_type
                    ))
            
            print(f"最终结果: {len(nodes)} 个节点, {len(links)} 个关系")
            
            # 转换节点字典为列表
            node_list = list(nodes.values())
            
            # 打印详细的返回数据
            print("返回节点列表:")
            for node in node_list:
                print(f"- 节点: {node.name} (类型: {node.category})")
            
            print("返回关系列表:")
            for link in links:
                print(f"- 关系: {link.source} -[{link.label}]-> {link.target}")
            
            driver.close()
            
            response = GraphResponse(nodes=node_list, links=links)
            print(f"响应数据: {response.json()}")
            return response
            
    except Exception as e:
        print(f"查询出错: {str(e)}")
        import traceback
        print(f"错误堆栈: {traceback.format_exc()}")
        # 返回空结果而不是抛出错误
        return GraphResponse(nodes=[], links=[])

# ---------------------------------------------------------------------------
# S7 一期：外部知识库（指南浏览层）
# 设计约束（见 11.15 设计评估）：
#   * 只读 data/library/，与 QA 检索用的 data/docs_gl/ FAISS 索引物理隔离；
#   * 不触碰 DocRetriever、/qa 响应结构、qa_log 与任何消融基线；
#   * 全部挂 /qa/ 前缀，vite 代理零改动；
#   * 库文件带 mtime 热更新，供二期「上传新指南 → 自动分块」增量刷新。
# ---------------------------------------------------------------------------
_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'data', 'library')
_lib_cache = {"stamp": None, "catalog": None, "chunks": [], "by_doc": {}, "error": None}


def _lib_load():
    # P1 双轨：.store_mode=sqlite（默认，库已建）走 SQLite 投影（软删过滤 + JSONL 增量同步）；
    # 写 "files" 回滚旧 JSONL 直读路径（软删状态丢失，仅应急）。
    if libdb.store_mode() == "sqlite":
        try:
            catalog, chunks, by_doc = libdb.load_catalog_and_chunks()
            stamp = "sqlite;%d;%d" % (len(chunks), len(catalog.get("docs", [])))
            _lib_cache.update({"stamp": stamp, "catalog": catalog, "chunks": chunks,
                               "by_doc": by_doc, "error": None})
            return True
        except Exception as e:  # noqa: BLE001 —— 文档库故障绝不影响问答链路
            _lib_cache["error"] = "%s: %s" % (type(e).__name__, e)
            return False
    catalog_path = os.path.join(_LIB_DIR, "catalog.json")
    chunks_path = os.path.join(_LIB_DIR, "chunks.jsonl")
    for p in (catalog_path, chunks_path):
        if not os.path.isfile(p):
            _lib_cache.update({"stamp": None, "catalog": None, "chunks": [],
                               "by_doc": {}, "error": "library not built"})
            return False
    stamp = "%s;%s" % (os.path.getmtime(catalog_path), os.path.getmtime(chunks_path))
    if _lib_cache["stamp"] == stamp and _lib_cache["catalog"] is not None:
        return True
    try:
        with open(catalog_path, "r", encoding="utf-8") as fp:
            catalog = json.load(fp)
        chunks = []
        with open(chunks_path, "r", encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if line:
                    chunks.append(json.loads(line))
        by_doc = {}
        for c in chunks:
            by_doc.setdefault(c.get("doc_id"), []).append(c)
        _lib_cache.update({"stamp": stamp, "catalog": catalog, "chunks": chunks,
                           "by_doc": by_doc, "error": None})
        return True
    except Exception as e:  # noqa: BLE001 —— 文档库故障绝不影响问答链路
        _lib_cache["error"] = "%s: %s" % (type(e).__name__, e)
        return False


def _lib_chunk_view(c):
    return {
        "chunk_id": c.get("chunk_id"), "doc_id": c.get("doc_id"),
        "guideline": c.get("guideline"), "pdf": c.get("pdf"),
        "pdf_page": c.get("pdf_page"), "pdf_page_end": c.get("pdf_page_end"),
        "section": c.get("section", ""), "text": c.get("text", ""),
        "n_chars": c.get("n_chars"),
        "pdf_base": c.get("pdf_base", "/qa/guidelines/"),
    }


@app.get("/qa/library/docs")
async def library_docs(include_deleted: bool = False, user=Depends(authmod.require_user)):
    if include_deleted and libdb.store_mode() == "sqlite":
        # 回收站视图：返回含 status 字段的全量 docs（active + deleted）
        try:
            catalog, _, _ = libdb.load_catalog_and_chunks(include_deleted=True)
            return {"ok": True, "n_docs": catalog.get("n_docs", 0),
                    "n_chunks": catalog.get("n_chunks", 0),
                    "built_at": catalog.get("built_at"), "docs": catalog.get("docs", [])}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e), "docs": []}
    if not _lib_load():
        return {"ok": False, "error": _lib_cache["error"] or "library unavailable", "docs": []}
    cat = _lib_cache["catalog"]
    return {"ok": True, "n_docs": cat.get("n_docs", 0), "n_chunks": cat.get("n_chunks", 0),
            "built_at": cat.get("built_at"), "docs": cat.get("docs", [])}


@app.get("/qa/library/docs/{doc_id}")
async def library_doc_detail(doc_id: str, user=Depends(authmod.require_user)):
    if not _lib_load():
        return {"ok": False, "error": _lib_cache["error"] or "library unavailable", "chunks": []}
    doc = next((d for d in _lib_cache["catalog"].get("docs", []) if d.get("doc_id") == doc_id), None)
    if doc is None:
        return {"ok": False, "error": "unknown doc_id", "doc_id": doc_id, "chunks": []}
    return {"ok": True, "doc": doc,
            "chunks": [_lib_chunk_view(c) for c in _lib_cache["by_doc"].get(doc_id, [])]}


@app.get("/qa/library/search")
async def library_search(q: str = "", limit: int = 50, user=Depends(authmod.require_user)):
    if not _lib_load():
        return {"ok": False, "error": _lib_cache["error"] or "library unavailable", "items": []}
    q = (q or "").strip()[:100]
    limit = max(1, min(int(limit or 50), 200))
    if not q:
        return {"ok": True, "q": "", "n": 0, "items": []}
    items = []
    for c in _lib_cache["chunks"]:
        hay = "%s %s %s" % (c.get("text") or "", c.get("section") or "", c.get("guideline") or "")
        if q in hay:
            items.append(_lib_chunk_view(c))
            if len(items) >= limit:
                break
    return {"ok": True, "q": q, "n": len(items), "items": items}


# ---------------------------------------------------------------------------
# S7b 二期：单文件上传 → 后台切块 → 独立库增量刷新 → 任务状态查询
#   * raw binary body + 自定义 header（服务器未装 python-multipart，零新依赖）；
#   * P1：鉴权走 admin 会话（X-Library-Token 已退役）；
#   * 全部计算交给独立子进程，uvicorn --reload 与长任务互不干扰；
#   * 只写 data/library/：不碰 data/docs_gl/、不建 FAISS、不动 /qa 与 qa_log。
# ---------------------------------------------------------------------------
_LIB_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
_LIB_JOBS_DIR = os.path.join(_LIB_DIR, "jobs")
_LIB_UPLOADS_DIR = os.path.join(_LIB_DIR, "uploads")
_LIB_MAX_BYTES = 80 * 1024 * 1024
_LIB_JOB_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _lib_job_path(job_id):
    if not _LIB_JOB_RE.match(job_id or ""):
        return None
    return os.path.join(_LIB_JOBS_DIR, job_id + ".json")


def _lib_write_json(path, obj):
    staging = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".staging")
    with open(staging, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=2)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(staging, path)


@app.post("/qa/library/upload")
async def library_upload(request: Request, user=Depends(authmod.require_admin)):
    """Body = raw PDF bytes. Headers: X-Library-Name / X-Library-Filename。
    P1：X-Library-Token 退役，改为 admin 会话鉴权（S8 拍板 11.16）。"""

    name = unquote(request.headers.get("x-library-name", "")).strip()[:120]
    raw_file = unquote(request.headers.get("x-library-filename", ""))
    filename = re.sub(r"[\x00-\x1f]", "", os.path.basename(raw_file.replace("\\", "/")))
    if filename and (len(filename) > 160 or not filename.lower().endswith(".pdf")):
        return JSONResponse(status_code=400, content={"ok": False, "error": "filename must be a .pdf"})
    if not filename:
        filename = "upload.pdf"

    body = await request.body()
    if not body:
        return JSONResponse(status_code=400, content={"ok": False, "error": "empty body"})
    # P3：upload_max_mb 进设置面板（默认 80）
    _max_mb = int(gov.get_overrides().get("upload_max_mb", 80))
    if len(body) > _max_mb * 1024 * 1024:
        return JSONResponse(status_code=413,
                            content={"ok": False, "error": "file exceeds %d MB" % _max_mb})
    if body[:5] != b"%PDF-":
        return JSONResponse(status_code=400, content={"ok": False, "error": "not a PDF (magic bytes mismatch)"})
    sha = hashlib.sha256(body).hexdigest()

    # sha256 幂等：同一 PDF 已在库中（active）就直接返回，不建任务、不重复切块。
    # 直查 DB status='active'，软删文档不触发重复（修去重竞态）。
    try:
        with libdb._db() as conn:
            dup = conn.execute(
                "SELECT doc_id FROM docs WHERE sha256=? AND status='active'",
                (sha,)).fetchone()
    except Exception:
        dup = None
    if dup is not None:
        return {"ok": True, "duplicate": True, "status": "duplicate",
                "doc_id": dup["doc_id"], "sha256": sha,
                "message": "identical PDF already in library"}

    os.makedirs(_LIB_JOBS_DIR, exist_ok=True)
    os.makedirs(_LIB_UPLOADS_DIR, exist_ok=True)
    job_id = uuid.uuid4().hex[:16]
    tmp = os.path.join(_LIB_UPLOADS_DIR, job_id + ".pdf")
    with open(tmp, "wb") as fp:
        fp.write(body)
        fp.flush()
        os.fsync(fp.fileno())

    job = {"job_id": job_id, "status": "queued", "stage": "queued",
           "filename": filename, "guideline": name, "sha256": sha,
           "bytes": len(body),
           "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    _lib_write_json(_lib_job_path(job_id), job)

    log_path = os.path.join(_LIB_JOBS_DIR, "." + job_id + ".log")
    rel_tmp = os.path.relpath(tmp, _LIB_ROOT)
    cmd = [sys.executable, "scripts/library_ingest.py",
           "--job", job_id, "--file", rel_tmp, "--name", name]
    try:
        with open(log_path, "wb") as logfp:
            subprocess.Popen(cmd, cwd=_LIB_ROOT, stdout=logfp,
                             stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as e:
        failed = dict(job, status="failed", stage="failed",
                      error="spawn failed: %s" % e)
        _lib_write_json(_lib_job_path(job_id), failed)
        return JSONResponse(status_code=500, content={"ok": False, "error": "failed to start ingest job"})

    gov.audit("library.upload", target=filename,
              detail="sha=%s bytes=%d job=%s" % (sha, len(body), job_id),
              actor=user["username"], ip=_req_ip(request))
    return {"ok": True, "job_id": job_id, "status": "queued",
            "sha256": sha, "filename": filename,
            "poll": "/qa/library/jobs/" + job_id}


@app.get("/qa/library/jobs/{job_id}")
async def library_job(job_id: str, user=Depends(authmod.require_user)):
    p = _lib_job_path(job_id)
    if not p or not os.path.isfile(p):
        return JSONResponse(status_code=404, content={"ok": False, "error": "unknown job_id"})
    try:
        with open(p, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception as e:  # noqa: BLE001 - job files are written by another process
        return JSONResponse(status_code=500, content={"ok": False, "error": "job file unreadable: %s" % e})
    data["ok"] = True
    return data


@app.delete("/qa/library/docs/{doc_id}")
async def library_doc_delete(doc_id: str, request: Request, purge: bool = False,
                             user=Depends(authmod.require_admin)):
    """P1 软删（默认）：status=deleted，浏览/检索/引用立即过滤，JSONL 保留可回滚。
    purge=true：硬删（DB 行 + JSONL 行 + PDF 文件），admin 压缩/彻底移除用。"""
    if libdb.store_mode() != "sqlite":
        return JSONResponse(status_code=503, content={
            "ok": False, "error": "delete requires sqlite store mode"})
    if purge:
        f = libdb.hard_delete_doc(doc_id)
        libdb.purge_doc_from_jsonl(doc_id)
        if f:
            p = os.path.join(_LIB_PDF_DIR, os.path.basename(f))
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        _lib_cache["stamp"] = None
        gov.audit("library.purge", target=doc_id, actor=user["username"],
                  ip=_req_ip(request))
        return {"ok": True, "doc_id": doc_id, "purged": True}
    if not libdb.soft_delete_doc(doc_id):
        return JSONResponse(status_code=404, content={
            "ok": False, "error": "unknown or already deleted doc_id"})
    _lib_cache["stamp"] = None
    gov.audit("library.delete", target=doc_id, actor=user["username"],
              ip=_req_ip(request))
    return {"ok": True, "doc_id": doc_id, "status": "deleted"}


@app.post("/qa/library/docs/{doc_id}/restore")
async def library_doc_restore(doc_id: str, request: Request,
                              user=Depends(authmod.require_admin)):
    """恢复软删文档：deleted → active，浏览/检索立即可见。"""
    if libdb.store_mode() != "sqlite":
        return JSONResponse(status_code=503, content={
            "ok": False, "error": "restore requires sqlite store mode"})
    if not libdb.restore_doc(doc_id):
        return JSONResponse(status_code=404, content={
            "ok": False, "error": "unknown or not deleted doc_id"})
    _lib_cache["stamp"] = None
    gov.audit("library.restore", target=doc_id, actor=user["username"],
              ip=_req_ip(request))
    return {"ok": True, "doc_id": doc_id, "status": "active"}


# ---------------------------------------------------------------------------
# P2 索引联动（S8）：ext 并行索引状态查询 / 手动重建（admin）
#   * 只写 data/docs_gl_ext/：docs_gl 五文件（976 基准）与 QA FAISS 永不触碰；
#   * 重建走独立子进程（与上传同模式），uvicorn --reload 与长任务互不干扰；
#   * 软删/硬删的检索侧过滤不依赖重建（active 白名单立即生效），
#     重建只负责清硬删遗留向量 + 补齐 embeddings（免重编码）。
# ---------------------------------------------------------------------------
@app.get("/qa/library/index/status")
async def library_index_status(user=Depends(authmod.require_admin)):
    try:
        if _LIB_ROOT not in sys.path:
            sys.path.insert(0, _LIB_ROOT)
        from utils import library_index as lidx
        return {"ok": True, **lidx.status()}
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={
            "ok": False, "error": "%s: %s" % (type(e).__name__, e)})


@app.post("/qa/library/index/rebuild")
async def library_index_rebuild(request: Request, user=Depends(authmod.require_admin)):
    """后台子进程全量重建 ext 索引（向量优先取库，缺失补编码）。"""
    log_path = os.path.join(_LIB_JOBS_DIR, ".index_rebuild.log")
    cmd = [sys.executable, "scripts/build_library_index.py"]
    try:
        os.makedirs(_LIB_JOBS_DIR, exist_ok=True)
        with open(log_path, "wb") as logfp:
            subprocess.Popen(cmd, cwd=_LIB_ROOT, stdout=logfp,
                             stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as e:
        return JSONResponse(status_code=500, content={
            "ok": False, "error": "failed to start rebuild: %s" % e})
    gov.audit("index.rebuild", actor=user["username"], ip=_req_ip(request))
    return {"ok": True, "started": True,
            "poll": "/qa/library/index/status",
            "message": "rebuild running; check status until built_at changes"}


# 健康检查端点
@app.get("/health")
async def health_check():
    return {"status": "ok"} 