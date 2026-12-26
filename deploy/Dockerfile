# syntax=docker/dockerfile:1
# 后端镜像（FastAPI + 检索 + 可选本地推理，纯 CPU）
# 构建上下文 = 项目根目录：docker build -f deploy/Dockerfile -t njupt-rag-api .
#
# 云端 4GB 内存建议 INSTALL_LOCAL_LLM=0（默认，只用 API，镜像更小、构建更快）；
# 需要本地兜底时：docker build --build-arg INSTALL_LOCAL_LLM=1 ...
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/srv/app/vendor:/srv/app

ARG INSTALL_LOCAL_LLM=0

WORKDIR /srv/app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && if [ "$INSTALL_LOCAL_LLM" = "1" ]; then \
         apt-get install -y --no-install-recommends build-essential cmake; \
       fi \
    && rm -rf /var/lib/apt/lists/*

# 先装 CPU 版 torch（避免默认 PyPI 版带入数 GB CUDA 依赖，40GB 小盘友好）
COPY requirements.txt /tmp/requirements.txt
RUN if [ "$INSTALL_LOCAL_LLM" = "1" ]; then \
      cp /tmp/requirements.txt /tmp/req.docker.txt; \
    else \
      grep -vi "llama-cpp-python" /tmp/requirements.txt > /tmp/req.docker.txt; \
    fi \
    && (pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
        || pip install --no-cache-dir torch) \
    && pip install --no-cache-dir -r /tmp/req.docker.txt \
    && rm -f /tmp/requirements.txt /tmp/req.docker.txt

COPY config.py ./
COPY app ./app
COPY src ./src
COPY scripts ./scripts
COPY tests ./tests
COPY vendor ./vendor

# 数据与模型通过卷挂载（体积大，不入镜像）
ENV NJUPT_HOST=0.0.0.0 \
    NJUPT_PORT=8000 \
    NJUPT_INDEX_DIR=/srv/app/data/index \
    NJUPT_DB_PATH=/srv/app/runtime/conversations.db \
    NJUPT_METRICS_PATH=/srv/app/dev/reports/latency.jsonl

RUN mkdir -p /srv/app/data /srv/app/runtime /srv/app/dev/reports /srv/app/models

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--workers", "1"]
