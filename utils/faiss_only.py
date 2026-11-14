# 仅补跑 ④ FAISS 索引。③ 已完成（85889 节点/185484 边），严禁重跑 ③！
import yaml
from GraphBuilder import Neo4jFAISSIndexer
from Embedding import LoadModel

if __name__ == '__main__':
    with open('../config/config.yaml', 'r') as file:
        config = yaml.safe_load(file)

    uri = 'bolt://' + str(config['neo4j']['host']) + ':' + str(config['neo4j']['port'])
    user = config['neo4j']['user']
    password = config['neo4j']['password']

    model, tokenizer = LoadModel()
    indexer = Neo4jFAISSIndexer(
        neo4j_uri=uri,
        neo4j_user=user,
        neo4j_password=password,
        model=model,
        tokenizer=tokenizer
    )
    indexer.create_faiss_index()
    print('FAISS 索引完成')
