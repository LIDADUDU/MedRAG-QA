import os
import math
import time
import faiss
import numpy as np
import yaml
from types import SimpleNamespace
from langchain_community.llms import Ollama
from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from .Rerank import Reranker
from .Embedding import LoadModel, encode_text
from .Neo4jEntityFetcher import Neo4jEntityFetcher
# S2：双受众模板与 Prompt 合成抽到独立工具模块（文本与 P1/S1 逐字一致）
from .prompts import SYSTEM_PROMPTS as _PROMPTS, build_system_prompt
# S2.5：focus → FAISS 候选深度与上限迁入 config/intent_routing.yaml
from .routing_config import get_settings


class MedicalKnowledgeFetcher:
    # 保留类属性，兼容外部对 MedicalKnowledgeFetcher.SYSTEM_PROMPTS 的引用
    SYSTEM_PROMPTS = _PROMPTS

    # S2.5：候选深度不再硬编码，改由 retrieve() 从配置读取（支持不重启热更新）。

    def __init__(self, config_path='config/config.yaml', faiss_index_path=None, metadata_path=None):
        # 加载配置文件
        with open(config_path, 'r') as file:
            self.config = yaml.safe_load(file)

        # 解析配置文件中的路径
        self.base_dir = self.config['base']['dir']
        self.faiss_index_path = faiss_index_path or os.path.join(self.base_dir,
                                                                 self.config['faiss']['faiss_index_path'])
        self.metadata_path = metadata_path or os.path.join(self.base_dir, self.config['faiss']['metadata_path'])

        # 加载FAISS索引和ID
        self.loaded_index = faiss.read_index(self.faiss_index_path)
        self.loaded_ids = np.load(self.metadata_path)

        neo4j_uri = 'bolt://' + str(self.config['neo4j']['host']) + ':' + str(self.config['neo4j']['port'])
        neo4j_user = self.config['neo4j']['user']
        neo4j_password = self.config['neo4j']['password']

        # 初始化Neo4j连接
        self.fetcher = Neo4jEntityFetcher(uri=neo4j_uri, user=neo4j_user, password=neo4j_password)

        # 初始化模型
        self.model, self.tokenizer = LoadModel()
        self.reranker = Reranker()  # 缓存 reranker，避免每次查询重复加载（性能优化）

    def query_knowledge(self, query_text, top_k=3):
        """原检索实现（P1/S1 路径），保留给根目录 main.py 的图谱检索入口。

        S2 起线上 /qa 改走 retrieve()，本函数不动，便于消融复现。
        """
        query_vector = encode_text(self.model, self.tokenizer, query_text)

        # 执行FAISS查询
        D, I = self.loaded_index.search(np.array(query_vector, dtype=np.float32), k=30)

        knowledges = []
        for i in I[0]:
            entity_id = self.loaded_ids[i]
            entity = self.fetcher.get_entity_by_id(entity_id)
            knowledge = self._extract_entity_knowledge(entity)
            knowledges.append(knowledge)
        reranker = self.reranker  # 使用缓存实例（性能优化）
        knowledges = reranker.rerank(query_text, knowledges, top_k)
        knowledges = [item[0] for item in knowledges]
        return knowledges[::-1]

    def _extract_entity_knowledge(self, entity):
        knowledge = ''
        knowledge += entity[0]['properties']['name'] + '\n\n'
        if entity[0]['labels'][0] == 'entity':
            ent = self.fetcher.get_entities_by_entities_id(entity[0]['id'])
            if len(ent) > 0:
                key = ent[0]['key']
            else:
                key = ''
            type, description, know, relation = '', '', [], []
            for e in ent:
                if e['relationship']['type'] == 'type' and type == '':
                    type = e['properties']
                if e['relationship']['type'] == 'description' and description == '':
                    description = e['properties']
                if e['relationship']['type'] == 'knowledge':
                    know.append(e['properties'])
                if e['relationship']['type'] == 'relation':
                    relation.append((e['key'], e['relationship']['properties']['relation'], e['properties']))
            knowledge += f'\n{key, type, description},\n相关知识点：{know},\n相关实体：{relation}\n'

        if entity[0]['labels'][0] == 'knowledge':
            entities = self.fetcher.get_entities_by_knowledge_id(entity[0]['id'])
            types, descriptions = [], []
            for i in entities:
                ent = self.fetcher.get_entities_by_entities_id(i['id'])
                type, description = '', ''
                key = ent[0]['key']
                for e in ent:
                    if e['relationship']['type'] == 'type' and type == '':
                        type = e['properties']
                    if e['relationship']['type'] == 'description' and description == '':
                        description = e['properties']
                knowledge += f'{(key, description, type)}'
        return knowledge

    # 出题调用已移除

    # ------------------------------------------------------------------
    # S2：工具层拆成 retrieve() / generate_answer()，由 Agent 层按 plan 编排。
    #     四个此前只写在 RetrievalPlan 里、从未生效的维度在此真正落地：
    #       focus / candidate_k / expand_graph / rerank_threshold
    # ------------------------------------------------------------------
    @staticmethod
    def _plan_value(plan, name, default):
        """兼容 RetrievalPlan dataclass / dict / None，避免工具层依赖状态层类型。"""
        if plan is None:
            return default
        if isinstance(plan, dict):
            return plan.get(name, default)
        return getattr(plan, name, default)

    def _render_evidence(self, entity, focus, expand_graph):
        """按 focus 渲染证据文本；expand_graph=False 时不查 Neo4j 关系。"""
        head = entity[0]
        name = (head.get('properties') or {}).get('name', '') or ''
        label = (head.get('labels') or [''])[0]
        if not expand_graph:
            return f"{name}\n\n（S2：expand_graph=False，仅取节点名称，不做图扩展）"

        if label == 'entity':
            ents = self.fetcher.get_entities_by_entities_id(head['id']) or []
            type_, desc, know, relation = '', '', [], []
            for e in ents:
                rel = e.get('relationship', {})
                rt = rel.get('type')
                if rt == 'type' and not type_:
                    type_ = e.get('properties', '')
                elif rt == 'description' and not desc:
                    desc = e.get('properties', '')
                elif rt == 'knowledge':
                    know.append(e.get('properties', ''))
                elif rt == 'relation':
                    relation.append((
                        e.get('key'),
                        rel.get('properties', {}).get('relation', ''),
                        e.get('properties', ''),
                    ))
            key = ents[0].get('key', '') if ents else ''
            base = f"{name}\n\n{key, type_, desc},"
            if focus == 'entity':
                return base                       # 定义类：实体名 / 类型 / 描述
            if focus == 'knowledge':
                return f"{base}\n相关知识点：{know}"
            return f"{base}\n相关知识点：{know},\n相关实体：{relation}"

        if label == 'knowledge':
            entities = self.fetcher.get_entities_by_knowledge_id(head['id']) or []
            parts = []
            for i in entities:
                ent = self.fetcher.get_entities_by_entities_id(i['id']) or []
                if not ent:
                    continue
                key = ent[0].get('key', '')
                type_, desc = '', ''
                for e in ent:
                    rt = e.get('relationship', {}).get('type')
                    if rt == 'type' and not type_:
                        type_ = e.get('properties', '')
                    elif rt == 'description' and not desc:
                        desc = e.get('properties', '')
                parts.append(f'{key, desc, type_}')
            return f"{name}\n\n" + ''.join(parts)

        return f"{name}\n\n{head.get('properties', {})}"

    def retrieve(self, query_text, plan=None):
        """S2 KG-RAG 工具：按 RetrievalPlan 检索，返回 (evidences, meta)。

        rerank 分数经 sigmoid 归一化后再与阈值比较；若阈值过滤后不足 top_k，
        自动回退为按分数取满并在 meta 标记 threshold_relaxed —— 绝不返回 0 依据
        （0 依据会让生成端直接声明「无法回答」，属于线上回归）。
        """
        focus = str(self._plan_value(plan, 'focus', 'entity') or 'entity')
        top_k = max(1, min(int(self._plan_value(plan, 'top_k', 3) or 3), 30))
        # S8-P6：面板「参考依据条数」覆盖 per-intent top_k（1~10）
        try:
            from .doc_retrieval import effective_settings
            _ref = effective_settings().get("doc_ref_count")
            if _ref:
                top_k = max(1, min(int(_ref), 10))
        except Exception:  # noqa: BLE001
            pass
        expand_graph = bool(self._plan_value(plan, 'expand_graph', True))
        threshold = self._plan_value(plan, 'rerank_threshold', None)
        cfg = get_settings()
        focus_k = cfg['focus_candidate_k']
        candidate_k = min(int(focus_k.get(focus, focus_k.get('knowledge', 30))),
                          int(cfg['max_candidate_k']))
        candidate_k = max(top_k, candidate_k)

        meta = {
            'focus': focus, 'top_k': top_k, 'candidate_k': candidate_k,
            'routing_config_version': cfg.get('version'),
            'expand_graph': expand_graph, 'rerank_threshold': threshold,
            'n_candidates': 0, 'label_mix': {}, 'n_passages': 0,
            'n_kept': 0, 'threshold_relaxed': False,
            'score_min': None, 'score_max': None,
        }
        if focus == 'none' or candidate_k <= 0:
            return [], meta

        query_vector = encode_text(self.model, self.tokenizer, query_text)
        k = max(1, min(candidate_k, self.loaded_index.ntotal))
        D, I = self.loaded_index.search(np.array(query_vector, dtype=np.float32), k=k)

        candidates, label_mix = [], {}
        for i in I[0]:
            if i < 0:
                continue
            entity = self.fetcher.get_entity_by_id(self.loaded_ids[i])
            if not entity:
                continue
            label = (entity[0].get('labels') or ['unknown'])[0]
            label_mix[label] = label_mix.get(label, 0) + 1
            candidates.append((label, entity))
        meta['n_candidates'] = len(candidates)
        meta['label_mix'] = label_mix

        # 稳定排序：同类内保持 FAISS 距离序；relation 不做类型偏好（两类都要）
        if focus == 'entity':
            candidates.sort(key=lambda x: 0 if x[0] == 'entity' else 1)
        elif focus == 'knowledge':
            candidates.sort(key=lambda x: 0 if x[0] == 'knowledge' else 1)

        passages = []
        for label, entity in candidates:
            text = self._render_evidence(entity, focus, expand_graph)
            if text and text.strip():
                passages.append(text)
        meta['n_passages'] = len(passages)
        if not passages:
            return [], meta

        scored = self.reranker.rerank(query_text, passages, len(passages))
        normed = []
        for text, score in scored:
            s = max(-30.0, min(30.0, float(score)))
            normed.append((text, 1.0 / (1.0 + math.exp(-s))))

        if threshold is not None:
            kept = [x for x in normed if x[1] >= float(threshold)]
        else:
            kept = list(normed)
        want = min(top_k, len(normed))
        if len(kept) < want:
            kept = normed[:want]
            meta['threshold_relaxed'] = True
        selected = [t for t, _ in kept[:want]]
        meta['n_kept'] = len(selected)
        if normed:
            scores = [s for _, s in normed]
            meta['score_min'] = round(min(scores), 3)
            meta['score_max'] = round(max(scores), 3)
        return selected[::-1], meta   # 与 query_knowledge 一致：最高分置于末尾

    def generate_answer(self, question, knowledges, user_level='doctor',
                        profile=None, intent_label=None):
        """S2 生成执行器（工具层）。S3 将在此之上叠加 ComposerAgent 结构化 CoT。"""
        t0 = time.time()
        system_content, prompt_meta = build_system_prompt(user_level, profile, intent_label)
        prompt_template = ChatPromptTemplate.from_messages(
            [("system", system_content), ("user", "{question}")]
        )
        model = Ollama(model="qwen2.5", temperature=0.0)
        chain = prompt_template | model | StrOutputParser()
        response = chain.invoke({
            "knowledge": "\n\n".join(knowledges),
            "question": question,
        })
        generation_s = time.time() - t0
        steps = [
            f"④ 生成：受众={prompt_meta['level']}，按「{prompt_meta['skeleton']}」骨架，"
            "严格依据所提供知识作答，知识不足时声明无法回答，不引入外部知识；",
        ]
        return response, steps, {
            'generation_s': round(generation_s, 2),
            'n_knowledges': len(knowledges),
            'prompt_profile': prompt_meta,
        }

    def answer_question(self, question, user_level="doctor", top_k=3,
                        intent=None, intent_label=None, intent_bias=None,
                        return_meta=False):
        """兼容封装：P1/S1 的签名与返回结构完全不变。

        S2 起线上 /qa 改走 utils.orchestrator.run_qa → retrieve() + generate_answer()；
        本方法沿用旧检索实现（query_knowledge），供遗留脚本与消融复现使用。
        """
        t0 = time.time()
        top_k = max(1, min(int(top_k or 3), 30))
        knowledges = self.query_knowledge(question, top_k=top_k)
        t1 = time.time()
        profile = SimpleNamespace(
            answer_skeleton=intent_label or "按依据组织",
            bias=intent_bias or "",
        )
        answer, steps, gmeta = self.generate_answer(
            question, knowledges, user_level=user_level,
            profile=profile, intent_label=intent_label,
        )
        t2 = time.time()
        evidence = " | ".join(
            (k.strip().splitlines() or [""])[0][:32] for k in knowledges
        ) or "（无命中依据）"
        all_steps = [
            f"③ 检索：方向={intent_label or intent or '通用'}（top_k={top_k}），"
            f"FAISS top30 → Neo4j 图扩展 → rerank，命中 {len(knowledges)} 条依据：{evidence}；",
        ] + steps
        meta = {
            "retrieval_s": round(t1 - t0, 2),
            "generation_s": gmeta['generation_s'],
            "total_s": round(t2 - t0, 2),
            "n_knowledges": len(knowledges),
            # P1 冻结的扩展字段（语义不变）
            "reasoning": " ".join(all_steps),
            "intent": intent,
            "user_level": gmeta['prompt_profile']['level'],
            "confidence": None,          # S4 审核闭环填充
            "traceability": None,        # S5 双路 RAG / 节点溯源填充
            # S1 新增
            "steps": all_steps,
            "top_k": top_k,
            # S2 新增
            "prompt_profile": gmeta['prompt_profile'],
        }
        if return_meta:
            return answer, knowledges, meta
        return answer, knowledges


if __name__ == "__main__":
    fetcher = MedicalKnowledgeFetcher()

    # 查询糖尿病相关知识
    knowledges = fetcher.query_knowledge("尿毒症")

    knowlist = []

    # 生成知识描述并基于描述生成选择题
    for knowledge in knowledges:
        print("检索到的知识:", knowledge[:80])
