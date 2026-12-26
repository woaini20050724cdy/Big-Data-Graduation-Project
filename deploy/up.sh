#!/usr/bin/env bash
# 一键构建并启动（Linux / macOS / 云服务器）
# 用法：bash deploy/up.sh [--no-build] [--allow-missing]
#   --no-build       复用已有镜像，直接启动
#   --allow-missing  跳过 data/index 与 embedding 模型检查（不建议）
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
ARG_NO_BUILD=0
ARG_ALLOW_MISSING=0
for a in "$@"; do
  case "$a" in
    --no-build) ARG_NO_BUILD=1 ;;
    --allow-missing) ARG_ALLOW_MISSING=1 ;;
    *) echo "未知参数：$a"; exit 2 ;;
  esac
done

if ! command -v docker >/dev/null 2>&1; then
  echo "未检测到 docker，请先安装 Docker Engine / Docker Desktop。"; exit 1
fi
if docker compose version >/dev/null 2>&1; then
  DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  DC="docker-compose"
else
  echo "未检测到 docker compose 插件，请安装 docker-compose-plugin。"; exit 1
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[init] 已生成 .env（来自 .env.example）。"
  echo "       建议先编辑 .env 设置 NJUPT_API_TOKEN；API Key 也可启动后在管理页「模型与 API」里配置。"
fi

MISSING=0
if [ ! -f data/index/docs.jsonl ]; then
  echo "[缺少] data/index/docs.jsonl —— 请把本地构建好的 data/index 上传到服务器（或本地先跑 scripts/run_data_pipeline.py）"
  MISSING=1
fi
if [ ! -d models/bge-small-zh-v1.5 ]; then
  echo "[缺少] models/bge-small-zh-v1.5 —— 运行: python scripts/download_models.py embed（上传模型目录亦可）"
  MISSING=1
fi
if [ ! -f models/Qwen3-0.6B-Q8_0.gguf ] && [ "${INSTALL_LOCAL_LLM:-0}" = "1" ]; then
  echo "[缺少] models/Qwen3-0.6B-Q8_0.gguf —— 运行: python scripts/download_models.py llm"
  MISSING=1
fi
if [ "$MISSING" = "1" ]; then
  if [ "$ARG_ALLOW_MISSING" = "1" ]; then
    echo "[warn] 继续启动，但问答会出现 index_missing / dense 降级，请尽快补齐。"
  else
    echo "请补齐上述文件后重试（仅想先起服务可加 --allow-missing）。"; exit 1
  fi
fi

UP_ARGS="-d"
if [ "$ARG_NO_BUILD" = "0" ]; then UP_ARGS="$UP_ARGS --build"; fi
echo "[up] $DC -f deploy/docker-compose.yml up $UP_ARGS"
$DC -f deploy/docker-compose.yml up $UP_ARGS

PORT="${NJUPT_WEB_PORT:-8080}"
echo ""
echo "服务已启动："
echo "  前端页面   http://127.0.0.1:${PORT}"
echo "  后端健康   http://127.0.0.1:${PORT}/api/health"
echo "  管理页     http://127.0.0.1:${PORT}/admin  （首次进入配置模型与 API Key）"
echo "查看日志： $DC -f deploy/docker-compose.yml logs -f api"
