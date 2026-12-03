#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Neo4j 图谱导入脚本（自 Neo4jBuilder.py 归位整理）

把 data/graph/graph.json 导入 Neo4j：
  graph.json 每条记录 {knowledge, entities, relation}
    - knowledge（知识句）  -> (:knowledge {name}) 节点
    - entities[].entity    -> (:entity {name}) 节点，挂 description / type 节点
    - relation[]           -> (:entity)-[:relation {relation}]->(:entity) 边

用法：
    python3 scripts/neo4j_import.py                        # 默认 data/graph/graph.json
    python3 scripts/neo4j_import.py --graph <path.json>    # 指定输入
    python3 scripts/neo4j_import.py --dry-run              # 只统计不写库

Neo4j 连接信息从 config/config.yaml 读取（neo4j.host / port / user / password），
命令行 --uri/--user/--password 可覆盖。MERGE 幂等，可重复执行。
"""
import argparse
import json
import sys
import time
from pathlib import Path

import yaml
from neo4j import GraphDatabase
from tqdm import tqdm

BASE = Path(__file__).resolve().parent.parent
DEFAULT_GRAPH = BASE / "data" / "graph" / "graph.json"


def load_neo4j_conf():
    """从 config/config.yaml 读 Neo4j 连接配置。"""
    cfg_path = BASE / "config" / "config.yaml"
    if not cfg_path.exists():
        sys.exit(f"缺少 {cfg_path}（含 Neo4j 口令，不入库；参考 config 模板自行创建）")
    n = yaml.safe_load(cfg_path.read_text(encoding="utf-8")).get("neo4j", {})
    return (
        f"bolt://{n.get('host', 'localhost')}:{n.get('port', 7687)}",
        n.get("user", "neo4j"),
        n["password"],
    )


class Neo4jHandler:
    def __init__(self, uri, user, password):
        self.driver = GraphDatabase.driver(uri, auth=(user, password))
        self.session = self.driver.session()

    def close(self):
        self.session.close()
        self.driver.close()

    def _run(self, query, **params):
        for _ in range(3):
            try:
                self.session.run(query, **params)
                return True
            except Exception:
                time.sleep(2)
        return False

    def create_node(self, entity_name, entity_type=None):
        if not entity_name:
            return
        if entity_type:
            query = f"MERGE (n:`{entity_type}` {{name: $name}})"
        else:
            query = "MERGE (n {name: $name})"
        self._run(query, name=entity_name)

    def create_relationship(self, entity1_name, relation_type, entity2_name, properties=None):
        if not (entity1_name and entity2_name and relation_type):
            return
        if properties:
            props = ", ".join(f"{key}: ${key}" for key in properties)
            query = (
                f"MATCH (a {{name: $entity1_name}}), (b {{name: $entity2_name}}) "
                f"MERGE (a)-[:`{relation_type}` {{{props}}}]->(b)"
            )
        else:
            query = (
                f"MATCH (a {{name: $entity1_name}}), (b {{name: $entity2_name}}) "
                f"MERGE (a)-[:`{relation_type}`]->(b)"
            )
        self._run(query, entity1_name=entity1_name, entity2_name=entity2_name, **(properties or {}))


def import_record(neo, d):
    """导入单条 {knowledge, entities, relation} 记录。"""
    knowledge = d.get("knowledge") or ""
    if knowledge:
        neo.create_node(knowledge, "knowledge")

    for entity in d.get("entities") or []:
        name = f"{entity.get('entity', '')}"
        etype = f"{entity.get('type', '')}"
        desc = f"{entity.get('description', '')}"
        neo.create_node(name, "entity")
        neo.create_node(desc, "description")
        neo.create_node(etype, "type")
        if name and desc:
            neo.create_relationship(name, "description", desc)
        if name and etype:
            neo.create_relationship(name, "type", etype)
        if knowledge and name:
            neo.create_relationship(name, "knowledge", knowledge)

    for rela in d.get("relation") or []:
        rel = rela.get("relation")
        e1_list = rela.get("entity1") if isinstance(rela.get("entity1"), list) else [rela.get("entity1")]
        e2_list = rela.get("entity2") if isinstance(rela.get("entity2"), list) else [rela.get("entity2")]
        for e1 in e1_list:
            e1 = f"{e1}" if e1 else ""
            if not e1:
                continue
            neo.create_node(e1, "entity")
            if knowledge:
                neo.create_relationship(e1, "knowledge", knowledge)
            for e2 in e2_list:
                e2 = f"{e2}" if e2 else ""
                if not e2:
                    continue
                neo.create_node(e2, "entity")
                if e1 and e2 and rel:
                    neo.create_relationship(e1, "relation", e2, properties={"relation": rel})
                if knowledge:
                    neo.create_relationship(e2, "knowledge", knowledge)


def main():
    ap = argparse.ArgumentParser(description="导入 graph.json 到 Neo4j")
    ap.add_argument("--graph", default=str(DEFAULT_GRAPH), help="graph.json 路径")
    ap.add_argument("--uri", help="bolt://host:port（默认读 config/config.yaml）")
    ap.add_argument("--user", help="Neo4j 用户名")
    ap.add_argument("--password", help="Neo4j 口令（默认读 config/config.yaml）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写库")
    args = ap.parse_args()

    graph_path = Path(args.graph)
    if not graph_path.exists():
        sys.exit(f"找不到 {graph_path}")
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    print(f"graph.json：{len(data)} 条记录")

    if args.dry_run:
        n_ent = sum(len(d.get("entities") or []) for d in data)
        n_rel = sum(len(d.get("relation") or []) for d in data)
        print(f"dry-run：实体 {n_ent} 个 / 关系 {n_rel} 条，未写库")
        return

    uri, user, password = load_neo4j_conf()
    uri = args.uri or uri
    user = args.user or user
    password = args.password or password

    neo = Neo4jHandler(uri, user, password)
    try:
        for d in tqdm(data, desc="导入"):
            import_record(neo, d)
        print("导入完成（MERGE 幂等，可重复执行）")
    finally:
        neo.close()


if __name__ == "__main__":
    main()
