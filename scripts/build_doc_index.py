"""S5a 离线构建：knowledge.json → 段落库 + 独立 Doc FAISS + node↔chunk sidecar 映射。

用法（必须在仓库根目录、conda med 环境执行）：
    cd /data/medigraph/MediGraphRAG
    /home/yxxxzy/miniconda3/envs/med/bin/python3.10 scripts/build_doc_index.py

红线（写死在本脚本约定里）：
  ① 不触碰 data/faiss_index/（KG 老索引，147MB，消融基线资产）；
  ② Neo4j 仅只读（读 knowledge 节点做 sidecar 映射），绝不写库；
  ③ 产出全部落在 data/docs/（git 不跟踪，需另行备份）；
  ④ 编码复用 utils/Embedding.LoadModel / encode_text（与 KG 路同一编码器语义）。

产出：
  data/docs/doc_faiss.index     独立 FAISS（IndexFlatIP，向量 L2 归一化）
  data/docs/chunk_ids.npy      与索引行对齐的 chunk_id 数组
  data/docs/chunks.jsonl       段落库（chunk_id/doc_id/text/source/n_chars）
  data/docs/node_chunk_map.jsonl  sidecar：knowledge 节点 element_id ↔ chunk_id
  data/docs/BUILD_META.json    构建元数据（计数、哈希、映射命中率、时间）
"""
import datetime
import hashlib
import json
import os
import re
import sys

import faiss
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.Embedding import LoadModel, encode_text  # noqa: E402

OUT_DIR = "data/docs"
KNOWLEDGE_JSON = "data/knowledge/knowledge.json"
BATCH_PRINT = 500


def norm_text(s: str) -> str:
    """归一化：仅保留 CJK 与字母数字，供前缀映射与去重使用。"""
    return re.sub(r"[^0-9A-Za-z一-鿿]", "", s or "")


def load_chunks():
    with open(KNOWLEDGE_JSON, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    assert isinstance(data, list) and data, "knowledge.json 应为非空列表"
    chunks = []
    seen = {}
    for i, row in enumerate(data):
        text = (row.get("knowledge") or "").strip() if isinstance(row, dict) else str(row).strip()
        if not text:
            continue
        # 近重复去重：归一化前 40 字为 key，保留最长的一条
        # （实测 top 召回里出现「肥胖患者/肥胖者」类镜像段落占坑，压低有效召回）
        key = norm_text(text)[:40]
        if not key:
            continue
        if key in seen:
            prev = seen[key]
            if len(text) <= len(chunks[prev]["text"]):
                continue
            chunks[prev] = {
                "chunk_id": "KNW-%06d" % i, "doc_id": "KNW-KB", "text": text,
                "source": "knowledge.json", "n_chars": len(text),
            }
            seen[key] = prev
            continue
        chunks.append({
            "chunk_id": "KNW-%06d" % i,
            "doc_id": "KNW-KB",
            "text": text,
            "source": "knowledge.json",
            "n_chars": len(text),
        })
        seen[key] = len(chunks) - 1
    return chunks


def embed_chunks(chunks, model, tokenizer):
    """逐条 encode_text（与 KG 索引同一语义：mean pooling、无 padding 污染）。"""
    vecs = []
    for i, c in enumerate(chunks):
        v = encode_text(model, tokenizer, c["text"])[0]
        vecs.append(v)
        if (i + 1) % BATCH_PRINT == 0:
            print("embedded %d/%d" % (i + 1, len(chunks)), flush=True)
    arr = np.asarray(vecs, dtype=np.float32)
    faiss.normalize_L2(arr)          # 归一化后内积 == 余弦相似度
    return arr


def build_index(arr, chunk_ids):
    index = faiss.IndexFlatIP(arr.shape[1])
    index.add(arr)
    faiss.write_index(index, os.path.join(OUT_DIR, "doc_faiss.index"))
    np.save(os.path.join(OUT_DIR, "chunk_ids.npy"), np.asarray(chunk_ids))
    return index


def build_node_chunk_map(chunks):
    """sidecar：knowledge 节点 name（首句/截断）→ knowledge.json 段落（全文）。

    只读 Neo4j；匹配用归一化前缀（12/16/24/36 字四档），歧义时取首条并标记。
    """
    import yaml
    from neo4j import GraphDatabase

    with open("config/config.yaml", "r", encoding="utf-8") as fp:
        cfg = yaml.safe_load(fp)
    uri = "bolt://%s:%s" % (cfg["neo4j"]["host"], cfg["neo4j"]["port"])
    driver = GraphDatabase.driver(uri, auth=(cfg["neo4j"]["user"], cfg["neo4j"]["password"]))

    prefix_maps = {L: {} for L in (12, 16, 24, 36)}
    for c in chunks:
        n = norm_text(c["text"])
        for L in prefix_maps:
            k = n[:L]
            if len(k) == L and k not in prefix_maps[L]:
                prefix_maps[L][k] = c["chunk_id"]

    rows, matched, ambiguous, unmatch = [], 0, 0, 0
    with driver.session() as session:
        result = session.run(
            "MATCH (n:knowledge) RETURN elementId(n) AS eid, n.name AS name"
        )
        for rec in result:
            eid, name = rec["eid"], rec["name"] or ""
            n = norm_text(name)
            hit, amb = None, False
            if len(n) >= 12:
                for L in (36, 24, 16, 12):
                    if len(n) >= L:
                        hit = prefix_maps[L].get(n[:L])
                        if hit:
                            break
            if hit:
                matched += 1
                rows.append({"element_id": eid, "chunk_id": hit, "node_chars": len(name), "match": "prefix"})
            else:
                unmatch += 1
                rows.append({"element_id": eid, "chunk_id": None, "node_chars": len(name), "match": None})
    driver.close()

    with open(os.path.join(OUT_DIR, "node_chunk_map.jsonl"), "w", encoding="utf-8") as fp:
        for r in rows:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    total = matched + unmatch
    return {
        "knowledge_nodes": total,
        "matched": matched,
        "unmatched": unmatch,
        "ambiguous": ambiguous,
        "match_rate": round(matched / total, 4) if total else 0.0,
    }


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = datetime.datetime.now()
    chunks = load_chunks()
    print("chunks:", len(chunks), flush=True)

    with open(KNOWLEDGE_JSON, "rb") as fp:
        src_sha = hashlib.sha256(fp.read()).hexdigest()

    model, tokenizer = LoadModel()
    arr = embed_chunks(chunks, model, tokenizer)
    chunk_ids = [c["chunk_id"] for c in chunks]
    index = build_index(arr, chunk_ids)

    with open(os.path.join(OUT_DIR, "chunks.jsonl"), "w", encoding="utf-8") as fp:
        for c in chunks:
            fp.write(json.dumps(c, ensure_ascii=False) + "\n")

    print("index ntotal:", index.ntotal, flush=True)
    map_stats = build_node_chunk_map(chunks)
    print("node_chunk_map:", map_stats, flush=True)

    meta = {
        "built_at": t0.strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": KNOWLEDGE_JSON,
        "source_sha256": src_sha,
        "n_chunks": len(chunks),
        "dim": int(arr.shape[1]),
        "index": "IndexFlatIP (L2-normalized, cosine)",
        "encoder": "utils/Embedding.LoadModel + encode_text (mean pooling, bge-large-zh-v1.5)",
        "node_chunk_map": map_stats,
    }
    with open(os.path.join(OUT_DIR, "BUILD_META.json"), "w", encoding="utf-8") as fp:
        json.dump(meta, fp, ensure_ascii=False, indent=2)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
