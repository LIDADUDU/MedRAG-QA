import os
import faiss
import numpy as np
import yaml
from langchain_community.llms import Ollama
from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from .Rerank import Reranker
from .Embedding import LoadModel, encode_text
from .Neo4jEntityFetcher import Neo4jEntityFetcher


class MedicalKnowledgeFetcher:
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

    def answer_question(self, question, return_meta=False):
        """QA 问答：GraphRAG 检索 + LLM 严格依据检索知识作答（改造 QA 新增）
        返回 (答案文本, 依据知识列表)"""
        import time as _time
        _t0 = _time.time()
        knowledges = self.query_knowledge(question)
        _t1 = _time.time()
        knowledge_text = "\n\n".join(knowledges)

        system_content = """
        你是医学领域的专业教授，请严格依据我提供的知识内容回答用户的问题。

        **回答要求:**
        - 仅依据提供的知识内容作答，不得添加知识之外的内容
        - 若提供的知识不足以回答问题，请明确说明"根据现有知识无法回答"，绝不编造
        - 使用严谨的科学表述，适当标注依据（如"根据知识点…"）

        **知识内容:**
        {knowledge}
        """

        prompt_template = ChatPromptTemplate.from_messages(
            [("system", system_content), ("user", "{question}")]
        )
        model = Ollama(model="qwen2.5", temperature=0.0)
        parser = StrOutputParser()
        chain = prompt_template | model | parser
        response = chain.invoke({"knowledge": knowledge_text, "question": question})
        _t2 = _time.time()
        meta = {
            "retrieval_s": round(_t1-_t0,2), "generation_s": round(_t2-_t1,2),
            "total_s": round(_t2-_t0,2), "n_knowledges": len(knowledges),
            # ---- 以下为可扩展字段，当前为空，框架预留 ----
            "reasoning": None,       # CoT 思维链（将来填）
            "intent": None,          # 意图判断（将来填）
            "user_level": None,      # 医生/患者表达级别（将来填）
            "confidence": None,      # 置信度（将来填）
            "traceability": None,    # 文档溯源（将来填）
        }
        if return_meta:
            return response, knowledges, meta
        return response, knowledges


if __name__ == "__main__":
    fetcher = MedicalKnowledgeFetcher()

    # 查询糖尿病相关知识
    knowledges = fetcher.query_knowledge("尿毒症")

    knowlist = []

    # 生成知识描述并基于描述生成选择题
    for knowledge in knowledges:
        print("检索到的知识:", knowledge[:80])
