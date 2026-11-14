#!/bin/bash
# ============================================================
# MediGraphRAG 全服务停止脚本（反序: web → neo4j → ollama）
# 用法: bash stop_all.sh            # 停止全部
#       bash stop_all.sh --keep-llm # 保留 ollama（省下次模型加载）
# 特性: 幂等、逐服务杀+逐服务验、汇总自检
# ============================================================
set -u
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
ok()   { echo -e "${GREEN}[OK]${NC} $1"; }
skip() { echo -e "${YELLOW}[跳过]${NC} $1"; }
fail() { echo -e "${RED}[异常]${NC} $1"; }

echo "===== MediGraphRAG 停止（反序） ====="

# ---------- ① 前端（vite + npm 包装） ----------
pkill -f "npm run dev" 2>/dev/null; sleep 1   # 先杀 npm 外壳
pkill -f "vite" 2>/dev/null; sleep 1          # 再杀 vite 本体
if ss -tlnp 2>/dev/null | grep -q ":5173"; then
  fail "前端 5173 仍在监听！强制补杀"
  fuser -k 5173/tcp 2>/dev/null; sleep 1
else
  ok "前端已停（5173 无监听）"
fi

# ---------- ② 后端（uvicorn） ----------
pkill -f "uvicorn web.api.main" 2>/dev/null; sleep 1
if ss -tlnp 2>/dev/null | grep -q ":8000"; then
  fail "后端 8000 仍在监听！强制补杀"
  fuser -k 8000/tcp 2>/dev/null; sleep 1
else
  ok "后端已停（8000 无监听）"
fi

# ---------- ③ neo4j ----------
sudo systemctl stop neo4j
if systemctl is-active --quiet neo4j; then
  fail "neo4j 仍在运行！"
else
  ok "neo4j 已停"
fi

# ---------- ④ ollama ----------
if [[ "${1:-}" == "--keep-llm" ]]; then
  skip "ollama 保留运行（--keep-llm）"
else
  sudo systemctl stop ollama
  if systemctl is-active --quiet ollama; then
    fail "ollama 仍在运行！"
  else
    ok "ollama 已停（下次启动后首搜需重新加载模型）"
  fi
fi

# ---------- ⑤ 汇总自检 ----------
sleep 2
echo ""
echo "===== 停机自检 ====="
PIDS=$(ps aux | grep -E '[u]vicorn|[v]ite|[n]pm run dev' | wc -l)
PORTS=$(ss -tlnp 2>/dev/null | grep -E ':5173|:8000' | wc -l)
NEO4J=$(systemctl is-active neo4j 2>/dev/null)
OLLAMA=$(systemctl is-active ollama 2>/dev/null)

[ "$PIDS" -eq 0 ]  && ok "Web 进程残留: 0" || fail "Web 进程残留: $PIDS"
[ "$PORTS" -eq 0 ] && ok "Web 端口残留: 0" || fail "Web 端口残留: $PORTS"
[ "$NEO4J" = "inactive" ]  && ok "neo4j: $NEO4J" || fail "neo4j: $NEO4J"
[ "$OLLAMA" = "inactive" ] && ok "ollama: $OLLAMA" || { [ "$1" = "--keep-llm" ] 2>/dev/null && skip "ollama: $OLLAMA（保留）" || fail "ollama: $OLLAMA"; }

echo ""
echo -e "${GREEN}===== 停止流程结束 =====${NC}"
