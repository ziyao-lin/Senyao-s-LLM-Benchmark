# Senyao's LLM Benchmark

一个面向真实工作流的大模型评测平台。它不追求构建通用学术排行榜，而是用于评估模型在中文复杂指令、反直觉推理、代码开发、工具调用、Agent 行为和个人知识工作流中的实际可用性。

## 当前形态

- FastAPI 后端
- React + TypeScript 前端
- SQLite 数据库
- OpenAI-compatible 模型与裁判模型
- Docker 单容器部署
- 题库以 YAML 文件维护，网页端暂不编辑题目
- 后端提供内部接口给 Agent 在用户同意后导入/同步题库

## 快速启动（开发）

```bash
uv sync --extra dev
cd frontend && npm install && npm run build
cd ..
uv run python -m uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

项目建议使用 Python 3.11；仓库内的 `.python-version` 用于让 `uv`、pyenv 等工具选择与 Docker 运行时一致的解释器。

## Docker

```bash
cp .env.example .env
# 修改 APP_SECRET_KEY
docker compose up -d --build
```

SQLite 数据位于 `./data/benchmark.db`，题库挂载为 `./tasks:/app/tasks`。

当前默认数据库是 SQLite，不需要 MySQL。若部署到 Unraid/Yggdrasil 这类单机 Docker 环境，建议保持 `DATABASE_URL=sqlite:////app/data/benchmark.db` 并将 `./data` 映射到持久化目录。只有在确实需要多实例并发写入或集中数据库管理时，才考虑切换到 MySQL/PostgreSQL；切换前还需要补充相应 Python driver、迁移策略和连接池配置。

### Yggdrasil 单容器提案（未执行）

应用本身不依赖 Compose：前端在构建阶段编译进 FastAPI 镜像，SQLite 是文件数据库，后台 benchmark/speed 任务也由同一个 Uvicorn 进程处理。因此可以在 Yggdrasil 上用一个普通容器运行；Compose 只负责把构建、卷、健康检查和重启策略写成声明式配置。

等价的 `docker run` 形式如下，宿主机目录应先创建并放入迁移后的数据库和原有 `.env`。不要重新生成 `APP_SECRET_KEY`，否则数据库中的加密 Provider 密钥无法解密：

```bash
docker build -t senyao-llm-benchmark:staged .
docker run -d \
  --name senyao-llm-benchmark \
  --restart unless-stopped \
  --env-file /mnt/user/appdata/senyao-llm-benchmark/.env \
  -p 127.0.0.1:18087:8000 \
  -v /mnt/user/appdata/senyao-llm-benchmark/data:/app/data \
  -v /mnt/user/appdata/senyao-llm-benchmark/tasks:/app/tasks:ro \
  senyao-llm-benchmark:staged
```

`tasks` 卷是可选的；不挂载时会使用镜像内随源码打包的题库。建议保留 `data` 卷，并把 `DATABASE_URL` 固定为 `sqlite:////app/data/benchmark.db`。由于 Yggdrasil 上的 `cloudflared` 使用 host network，目标拓扑可以是：

```text
Cloudflare Access
  -> cloudflared (Yggdrasil, host network)
  -> 127.0.0.1:18087
  -> senyao-llm-benchmark:8000
  -> /mnt/user/appdata/senyao-llm-benchmark/data/benchmark.db
```

迁移时应先保持隧道指向旧 OpenClawVM，在 Yggdrasil 本机完成镜像、数据库完整性、Provider 密钥解密和页面/API 验证，再单独切换 Tunnel origin；旧服务和备份应保留到观察期结束。当前文档只记录方案，不执行容器启动、数据复制、Tunnel 修改或旧服务停机。

## 海龟汤多轮历史污染专项

`benchmarks/situation_puzzle_causal_history_pollution.yaml` 定义了因果方向、强制污染、动态重放和语义等价改写场景。专项 runner 直接加载 Situation-Puzzle 的生产 `backend/app/llm.py`，复用 `AI_HOST_SYSTEM_PROMPT`、`host_messages()` 和流式 JSON 请求结构：

```bash
DEEPSEEK_API_KEY=... uv run python scripts/run_situation_puzzle_history_benchmark.py \
  --situation-puzzle-root /path/to/Situation-Puzzle \
  --provider-name "DeepSeek API" \
  --api-base https://api.deepseek.com/v1 \
  --api-key-env DEEPSEEK_API_KEY \
  --models deepseek-v4-flash \
  --temperatures 0.1 \
  --max-tokens 256 \
  --reasoning disabled \
  --repeats 30
```

运行结果写入被 Git 忽略的 `benchmark-results/`，包括逐请求原始 JSONL、机器可读汇总和 Markdown 报告。


## 图标与 Docker UI

Web 页签、侧栏品牌标识与 Web Manifest 使用 `frontend/public/benchmark-logo.svg`。
该 SVG 基于 Tabler Icons 的 gauge 图形语言二次定制；Tabler Icons 为 MIT License，Copyright (c) 2020-2026 Paweł Kuna。迁移到 Yggdrasil / Docker UI 时，可直接使用同一个 SVG 作为应用图标：

```text
/app/frontend/dist/benchmark-logo.svg
```

若 Docker UI 需要外部 URL，部署后使用：

```text
https://<your-domain>/benchmark-logo.svg
```
