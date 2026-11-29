#!/bin/bash
# ============================================================
# MediGraphRAG 全服务启动脚本（冷启动）
# 用法: bash start_all.sh
# 顺序: ollama → neo4j → web（后端8000 + 前端5173）
# 特性: 幂等、逐服务起+逐服务验、汇总自检（与 stop_all.sh 对称）
# 说明: Neo4j 凭据统一从 config/config.yaml 读取（本脚本不含明文口令）；conda 路径如变更请同步修改
# ============================================================
set -u
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
ok()   { echo -e "${GREEN}[OK]${NC} $1"; }
skip() { echo -e "${YELLOW}[跳过]${NC} $1"; }
fail() { echo -e "${RED}[失败]${NC} $1"; }

echo "===== MediGraphRAG 冷启动 ====="

# ---------- ① ollama：启动 + 即时验证 ----------
if systemctl is-active --quiet ollama; then
  skip "ollama 已在运行"
else
  sudo systemctl start ollama
  sleep 3
  systemctl is-active --quiet ollama && ok "ollama 已启动" || fail "ollama 启动失败"
fi

# ---------- ② neo4j：启动 + 即时验证 ----------
if systemctl is-active --quiet neo4j; then
  skip "neo4j 已在运行"
else
  sudo systemctl start neo4j
  sleep 5
  systemctl is-active --quiet neo4j && ok "neo4j 已启动" || fail "neo4j 启动失败"
fi

# 依赖体检需要用 med 环境的 python 读取 config.yaml（系统 python 无 yaml 模块）
# 提前激活，后续 ④ web 启动共用同一环境
source /home/yxxxzy/miniconda3/etc/profile.d/conda.sh
conda activate med

# ---------- ③ 依赖体检（ollama API + Neo4j 连接） ----------
echo "--- 依赖体检 ---"
curl -s http://localhost:11434/api/version >/dev/null && ok "ollama API 就绪" || fail "ollama API 无响应"
# Neo4j 口令只经环境变量传给 cypher-shell，不写入脚本、命令行参数或 ps 输出
NEO4J_PWD="$(python3 -c 'import yaml; print(yaml.safe_load(open("/data/medigraph/MediGraphRAG/config/config.yaml"))["neo4j"]["password"])')"
NEO4J_PASSWORD="$NEO4J_PWD" cypher-shell -a bolt://localhost:7687 -u neo4j --non-interactive "RETURN 1;" >/dev/null 2>&1 && ok "Neo4j 连接就绪" || fail "Neo4j 连接失败（查服务/密码）"
unset NEO4J_PWD

# ---------- ④ web 双服务：启动 + 分项验证 ----------
cd /data/medigraph/MediGraphRAG
if ss -tlnp 2>/dev/null | grep -q ":8000" && ss -tlnp 2>/dev/null | grep -q ":5173"; then
  skip "Web 双服务已在运行"
else
  pkill -f "uvicorn web.api.main" 2>/dev/null
  pkill -f "vite" 2>/dev/null
  pkill -f "npm run dev" 2>/dev/null
  sleep 2
  nohup bash web/run.sh > web.log 2>&1 &
  ok "Web 启动指令已下发（等待验收）"
fi

# ---------- ⑤ 验收（逐项起 + 逐项验） ----------
# 后端启动需加载 embedding 模型（约 40s~1min），轮询 /health 最多等 3 分钟
for i in $(seq 1 36); do
  curl -s -o /dev/null http://localhost:8000/health && break
  sleep 5
done
echo "--- 验收 ---"

# 后端 8000：端口 + HTTP
if ss -tlnp 2>/dev/null | grep -q ":8000"; then
  CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:8000/docs)
  [ "$CODE" = "200" ] && ok "后端 8000：端口监听 + HTTP $CODE" || fail "后端 8000：端口在但 HTTP $CODE"
else
  fail "后端 8000：端口未监听"
fi

# 前端 5173：端口 + HTTP
if ss -tlnp 2>/dev/null | grep -q ":5173"; then
  CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:5173)
  [ "$CODE" = "200" ] && ok "前端 5173：端口监听 + HTTP $CODE" || fail "前端 5173：端口在但 HTTP $CODE"
else
  fail "前端 5173：端口未监听（查 web-frontend.log）"
fi

# ---------- ⑥ 汇总自检 ----------
echo ""
echo "===== 启动自检 ====="
OLLAMA=$(systemctl is-active ollama 2>/dev/null)
NEO4J=$(systemctl is-active neo4j 2>/dev/null)
B_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:8000/docs 2>/dev/null)
F_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:5173 2>/dev/null)

[ "$OLLAMA" = "active" ] && ok "ollama: $OLLAMA" || fail "ollama: $OLLAMA"
[ "$NEO4J" = "active" ]  && ok "neo4j: $NEO4J"  || fail "neo4j: $NEO4J"
[ "$B_CODE" = "200" ] && ok "后端8000: HTTP $B_CODE" || fail "后端8000: HTTP $B_CODE"
[ "$F_CODE" = "200" ] && ok "前端5173: HTTP $F_CODE" || fail "前端5173: HTTP $F_CODE"

echo ""
echo -e "${GREEN}===== 完成，浏览器访问 http://10.111.106.65:5173 =====${NC}"
echo "提示: ollama 冷启后首次搜索需 1~2 分钟加载模型，属正常"