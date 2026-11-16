#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 离线构建：data/library/chunks.jsonl 的 LB 段 → data/docs_gl_ext/ 扩展索引。

用法（仓库根目录、conda med 环境）：
    /home/yxxxzy/miniconda3/envs/med/bin/python3.10 scripts/build_library_index.py

红线（与 utils/library_index.py 同约定）：
  ① 不触碰 data/docs_gl/ 五文件（976 基准只读断言用）；
  ② 只收 LB 命名空间段，排序键 (doc_id, pdf_page, chunk_id)，两次构建产物一致；
  ③ 编码复用 utils/Embedding（与 GL 索引同一编码器语义），向量入库 embeddings 表；
  ④ 不写 Neo4j、不重启服务、不动 library_ingest.py 的切段口径。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.library_index import rebuild  # noqa: E402


def main():
    result = rebuild(progress=lambda s: print(s, flush=True))
    print("BUILD_OK", result, flush=True)


if __name__ == "__main__":
    main()
