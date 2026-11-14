# 续跑脚本：仅执行 ②规范化 -> ③写入Neo4j -> ④FAISS索引
# ①抽取成果已在 data/graph/graph.json（13483 条），不再执行
import os
import yaml
from GraphBuilder import GraphNormalizer, Neo4jKnowledgeGraph, Neo4jFAISSIndexer
from Embedding import LoadModel

if __name__ == '__main__':
    with open('../config/config.yaml', 'r') as file:
        config = yaml.safe_load(file)

    base_dir = config['base']['dir']
    graph_dir = os.path.join(base_dir, config['graph']['dir'])

    # ② 图谱规范化（已打补丁：3 次重试 + 失败保留原文）
    graphNormalizer = GraphNormalizer(json_file_path=graph_dir)
    graphNormalizer.process_json_file()

    # ③ 写入 Neo4j
    uri = 'bolt://' + str(config['neo4j']['host']) + ':' + str(config['neo4j']['port'])
    user = config['neo4j']['user']
    password = config['neo4j']['password']
    graph = Neo4jKnowledgeGraph(uri, user, password, graph_dir)
    graph.execute()

    # ④ 建 FAISS 索引
    model, tokenizer = LoadModel()
    indexer = Neo4jFAISSIndexer(
        neo4j_uri=uri,
        neo4j_user=user,
        neo4j_password=password,
        model=model,
        tokenizer=tokenizer
    )
    indexer.create_faiss_index()
    print('全部完成：规范化 + Neo4j 写入 + FAISS 索引')
