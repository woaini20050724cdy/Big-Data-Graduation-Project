# 后端镜像：FastAPI + 检索/生成依赖（CPU 版）
# 构建上下文为项目根目录：docker build -f deploy/Dockerfile -t njupt-rag-api .
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/app

# faiss / sentence-transformers 需要 gcc 编译少量扩展（含 numpy 头文件）
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY config.py ./
COPY app ./app
COPY src ./src
COPY scripts ./scripts
COPY tests ./tests

# 数据与模型通过卷挂载（体积大，不入镜像）
ENV NJUPT_INDEX_DIR=/srv/app/data/index \
    NJUPT_DB_PATH=/srv/app/runtime/conversations.db \
    NJUPT_METRICS_PATH=/srv/app/dev/reports/latency.jsonl

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
