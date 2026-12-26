# 部署指南（Docker 一键部署 · 4GB/40GB 云服务器 · 模型与 API 配置）

## 0. 一句话流程

- **本地**：`bash deploy/up.sh`（Windows：`powershell -ExecutionPolicy Bypass -File deploy\up.ps1`）→ 打开 `http://127.0.0.1:8080`，首次进入「管理页 → 模型与 API 配置」填 API Key 并测试连通。
- **云服务器**：补 2GB swap → 上传代码 + 最小数据/模型 → `.env` 设置强随机 `NJUPT_API_TOKEN` → `bash deploy/up.sh --no-build`（或 `--build`）→ 安全组放行端口。
- 前后端都由容器构建（`deploy/Dockerfile` 后端、`deploy/Dockerfile.web` 前端构建 + Nginx），不再要求宿主机装 Node/编译前端。

---

## 1. 本地一键部署

前置：
1. Docker Desktop / Docker Engine（Compose v2）；
2. 已构建索引 `data/index/`（`python scripts/run_data_pipeline.py` 或已有 data 包）；
3. 已下载向量模型 `models/bge-small-zh-v1.5/`（`python scripts/download_models.py embed`）；
4. 本地兜底可选：`models/Qwen3-0.6B-Q8_0.gguf`（`python scripts/download_models.py llm`）。

```bash
# Linux / macOS / Git Bash
bash deploy/up.sh

# Windows PowerShell
powershell -ExecutionPolicy Bypass -File deploy\up.ps1
```

脚本会：检查 Docker/Compose → 缺 `.env` 时从 `.env.example` 复制 → 校验索引与向量模型 → `docker compose up -d --build`。

- 前端：<http://127.0.0.1:8080>
- 后端健康：<http://127.0.0.1:8080/api/health>
- 管理页：<http://127.0.0.1:8080/admin>（「模型与 API 配置」在页面顶部）
- 更改端口：`.env` 中设 `NJUPT_WEB_PORT=80`（或 `export NJUPT_WEB_PORT=80`）

镜像说明：
- 默认 `INSTALL_LOCAL_LLM=0`：不装 `llama-cpp-python`，镜像更小、构建快，适合 API 优先；
- 需本地兜底：`INSTALL_LOCAL_LLM=1 bash deploy/up.sh`（会编译 llama-cpp-python，4GB 内存机器不建议在服务器上直接构建，建议本地构建后 `docker save` 传到服务器）。

---

## 2. 云服务器部署（40GB 磁盘 / 4GB 内存）

### 2.1 资源预算（先看再动手）

| 项目 | 磁盘占用 | 运行内存（驻留） |
| --- | ---: | ---: |
| 系统 + Docker + 日志 | ~3–5 GB | ~0.4 GB |
| 后端镜像（`INSTALL_LOCAL_LLM=0`，CPU torch） | ~1.8–2.5 GB | ~0.9–1.4 GB（索引 + bge 向量模型 + FastAPI） |
| 前端 Nginx 镜像 | ~60 MB | ~20 MB |
| `data/index` + `data/structured` + `data/eval` + `data/crawl` 配置 | ~100 MB | — |
| `models/bge-small-zh-v1.5` | ~95 MB | ~0.2 GB（常驻编码用） |
| 可选 `Qwen3-0.6B-Q8_0.gguf` | ~0.61 GB | +0.9–1.2 GB（仅本地兜底时加载） |
| 可选 `Qwen3-1.7B-Q8_0.gguf` | ~1.83 GB | +2.2–2.8 GB（4GB 机器会 OOM，不推荐） |

**结论**：40GB 磁盘足够（全部部署约 7–12GB）；**4GB 内存建议 API 优先**（`NJUPT_LLM_BACKEND=api` 或不放本地 GGUF），保留 `bge-small-zh-v1.5` 与索引；要本地兜底就保留 0.6B + 2GB swap。**不要在 4GB 服务器上执行采集/重建索引任务**（内存与 CPU 都会爆），索引在本地构建好再上传。

### 2.2 服务器准备（Ubuntu 22.04/24.04）

```bash
# 1) 2GB swap（4GB 内存强烈建议；只在本机一次性执行）
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# 2) 安装 Docker + Compose 插件
sudo apt-get update && sudo apt-get install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker
docker compose version

# 3) 防火墙（按云厂商安全组放行 8080；若改 80 则放行 80）
sudo ufw allow 8080/tcp || true
```

> 国内服务器 `get.docker.com` 慢时，可改用阿里云/腾讯云镜像源安装 Docker，或本地构建镜像后导出上传（见 2.4）。

### 2.3 上传代码与最小数据

在**本地**打包上传（不要上传 `data/raw` 583MB、`models` 里的 1.7B、`frontend/node_modules`）：

```bash
# 本地执行：代码
rsync -avz --exclude '.git' --exclude 'data/raw' --exclude 'data/processed' \
  --exclude 'frontend/node_modules' --exclude 'frontend/dist' --exclude 'dev' --exclude 'runtime' \
  ./ user@SERVER:/opt/njupt-rag/

# 本地执行：运行必需的数据与向量模型（约 200MB；有 0.6B 本地兜底则再加 0.61GB）
rsync -avz data/index data/structured data/eval data/crawl/keywords.json data/crawl/profiles.json \
  user@SERVER:/opt/njupt-rag/data/
rsync -avz models/bge-small-zh-v1.5 user@SERVER:/opt/njupt-rag/models/
# 可选本地兜底：
# rsync -avz models/Qwen3-0.6B-Q8_0.gguf user@SERVER:/opt/njupt-rag/models/
```

### 2.4 构建镜像：两种方式

**方式 A（推荐，4GB 内存服务器）**：本地构建（Mac/Windows 用 `--platform linux/amd64`），导出后上传：

```bash
# 本地
docker build --platform linux/amd64 -f deploy/Dockerfile -t njupt-rag-api:latest .
docker build --platform linux/amd64 -f deploy/Dockerfile.web -t njupt-rag-web:latest .
docker save njupt-rag-api:latest njupt-rag-web:latest | gzip > njupt-rag-images.tgz
scp njupt-rag-images.tgz user@SERVER:/opt/njupt-rag/

# 服务器
gunzip -c njupt-rag-images.tgz | docker load
```

> 镜像名已固定为 `njupt-rag-api:latest` / `njupt-rag-web:latest`：`docker load` 后在服务器执行 `bash deploy/up.sh --no-build` 会直接使用已加载镜像，不会重新构建。

**方式 B（服务器直接构建）**：已加 2GB swap 且网络可达 PyPI/PyTorch 源时，直接：

```bash
cd /opt/njupt-rag && bash deploy/up.sh
```

### 2.5 配置 `.env` 并启动

```bash
cd /opt/njupt-rag
cp .env.example .env
# 生成强随机访问令牌（公网必须设置！）
sed -i "s/^NJUPT_API_TOKEN=.*/NJUPT_API_TOKEN=$(openssl rand -hex 24)/" .env
# 4GB 机器建议 API 优先：
sed -i 's/^NJUPT_LLM_BACKEND=.*/NJUPT_LLM_BACKEND=auto/' .env
sed -i 's/^NJUPT_API_CHAIN=.*/NJUPT_API_CHAIN=bailian,openrouter,custom,local/' .env
# 查看并记下 Token
grep NJUPT_API_TOKEN .env
# 启动
bash deploy/up.sh --no-build     # 方式 A；方式 B 用 bash deploy/up.sh
```

启动后：
1. 浏览器打开 `http://<服务器公网IP>:8080`；
2. 首次请求会提示输入 API Token（填上一步的 `NJUPT_API_TOKEN`）；
3. 进入「管理页 → 模型与 API 配置」，填你的 API Key / 模型（可点「测试连通」），保存即热切换，无需重启容器；
4. 验证：`curl http://127.0.0.1:8080/api/health` 应 `status=ok`，`backend.backend` 为你的 API 档位。

### 2.6 HTTPS（公网建议）

Nginx 容器已占 8080，最省事是在宿主机用 Caddy 自动申请证书反代到 80：域名解析到服务器后：

```bash
sudo apt-get install -y caddy
sudo tee /etc/caddy/Caddyfile >/dev/null <<'EOF'
your.domain.com {
    reverse_proxy 127.0.0.1:8080
}
EOF
sudo systemctl reload caddy
```

云安全组只需放行 80/443（8080 可只允许本机/内网访问）。

### 2.7 运维常用

```bash
cd /opt/njupt-rag
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs -f api
bash deploy/up.sh --no-build          # 更新代码/镜像后重启
docker stats --no-stream              # 看内存占用
# 备份（不含 raw 与模型）
tar czf backup_$(date +%F).tgz data/index data/structured data/crawl/keywords.json data/crawl/profiles.json runtime
```

---

## 3. 模型与 API Key 管理（免改 .env）

### 3.1 管理页操作

「管理页 → 模型与 API 配置」：
- **生成模式**：`auto`（API 优先，本地兜底）/ `api`（仅 API）/ `local`（仅本地）；
- **降级链**：`bailian,openrouter,custom,local` 按序尝试，缺 Key/额度耗尽自动跳过；
- **发送内容**：`context` = 问题 + 检索片段；`question_only` = 只发问题；
- **供应商档位**：阿里云百炼 / OpenRouter / DeepSeek / 自定义（任意 OpenAI 兼容端点，如 Moonshot Kimi、智谱、硅基流动、自建网关）；
- **API Key**：输入框密码态，**留空 = 保持不变**；保存后只回显掩码（如 `sk-****abcd`）；可勾选「清除 Key」；可「测试连通」；可「恢复 .env 配置」；
- **保存并应用**：重建生成后端并清空答案缓存，即时生效（不重启容器）。

### 3.2 接口（需要 `X-API-Token`，即 `NJUPT_API_TOKEN`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/admin/llm/config` | 当前生效配置（Key 仅掩码）+ 各档位健康/额度 |
| PUT | `/api/admin/llm/config` | 保存并热切换；请求体 `{llm_backend, api_chain, api_egress, providers:{name:{base_url,model,api_key,remove_key,rpm,rpd,free_tokens}}}` |
| POST | `/api/admin/llm/test` | 连通性测试（可用请求里的临时值，不落盘、不回显 Key） |
| DELETE | `/api/admin/llm/config` | 删除运行时覆盖，回退 `.env` 并热重载 |

```bash
export TOKEN=你的NJUPT_API_TOKEN

curl -s -H "X-API-Token: $TOKEN" http://127.0.0.1:8080/api/admin/llm/config

curl -s -X POST http://127.0.0.1:8080/api/admin/llm/test \
  -H "X-API-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"provider":"custom","base_url":"https://api.moonshot.cn/v1","model":"kimi-k2","api_key":"sk-你的key"}'

curl -s -X PUT http://127.0.0.1:8080/api/admin/llm/config \
  -H "X-API-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"llm_backend":"auto","api_chain":"bailian,openrouter,custom,local",
       "providers":{"custom":{"base_url":"https://api.moonshot.cn/v1","model":"kimi-k2","api_key":"sk-你的key"}}}'
```

### 3.3 安全性说明

- API Key 以 **Fernet 加密**存入 `runtime/llm_config.json`，加密密钥在 `runtime/.llm_secret`（权限 600，已在 `.gitignore` 中）；接口与前端永远只拿掩码；
- 运行时配置**优先于 `.env`**；删除 `runtime/llm_config.json` 即回退 `.env`；
- 管理接口受 `NJUPT_API_TOKEN` 保护：**公网部署必须设置强随机 Token**（未设置时管理接口无鉴权，界面有红色提示）；
- 务必启用 HTTPS（Caddy/证书），否则 Token 与 Key 在公网传输中存在被截获风险；
- `llm_config.json` 与 `.llm_secret` 不要打包分享/提交仓库；服务器若可能被他人登录，请定期轮换 Key；
- 当前是「单管理员共享 Key」模式，适合毕设/小团队部署。若将来要让**每个访客用自己的 Key**（BYOK）：可在浏览器本地保存 Key，通过每次请求的自定义请求头传给后端、不落库不写日志——需要额外改造（当前未实现）。

---

## 4. 本地兜底模型：Qwen3-0.6B vs 1.7B

| 项 | Qwen3-0.6B Q8_0（当前） | Qwen3-1.7B Q8_0 | Qwen3-1.7B Q4_K_M（社区量化） |
| --- | --- | --- | --- |
| 模型文件 | 0.61 GB | 1.83 GB | ~1.1 GB |
| 运行内存增量 | ~0.9–1.2 GB | ~2.2–2.8 GB | ~1.5–1.9 GB |
| 4GB 服务器 | 可勉强跑（建议配 swap） | 容易 OOM，不建议 | 需 2GB+ swap，能跑 |
| CPU 速度 | 基准 1x | 约 0.35–0.55x（更慢） | 约 0.6–0.8x |
| 回答质量 | 较差，长回答易丢约束 | 明显更好：指令跟随/中文表达/拒答更稳 | 接近 1.7B Q8，略逊 |

建议：
- **4GB 云服务器**：用 API 为主，不需要本地大模型；降级链保留 0.6B 兜底即可（或干脆不装 llama-cpp-python）。1.7B Q8 会让内存吃紧、降级时首答更慢（预填充 8k 上下文在 2–4 vCPU 上可能要数十秒）。
- **更高配置（8GB+ RAM）或本地 PC**：值得换 1.7B；建议 `NJUPT_LOCAL_MODEL_PATH=models/Qwen3-1.7B-Q8_0.gguf`，必要时把 `config.py` 的 `LLM_N_CTX` 降到 4096、`LLM_N_BATCH` 降到 256；Q8 官方来源：
  `https://modelscope.cn/models/Qwen/Qwen3-1.7B-GGUF/resolve/master/Qwen3-1.7B-Q8_0.gguf`
- 切换后验证：`/api/health` 的 `backend.chain` 中 local 档位显示新模型名；`NJUPT_LLM_BACKEND=local` 下用 `dev/tmp/review_q25.py` 对比 kimi 与本地质量/耗时。
