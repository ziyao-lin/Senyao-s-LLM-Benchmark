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
uv sync --frozen --extra dev
cd frontend && npm ci && npm run build
cd ..
# Generate independent random values locally; do not commit .env.
umask 077
export APP_SECRET_KEY="$(openssl rand -hex 32)"
export BENCHMARK_ADMIN_PASSWORD="$(openssl rand -hex 32)"
uv run python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

项目建议使用 Python 3.11；仓库内的 `.python-version` 用于让 `uv`、pyenv 等工具选择与 Docker 运行时一致的解释器。

## Docker

```bash
umask 077
cp .env.example .env
# Replace both blank secrets with independent openssl rand -hex 32 values.
# Keep .env private; place recoverable copies in the approved secrets store.
# Fresh Linux host only:
install -d -m 0700 data
sudo chown 10001:10001 data
docker compose config --quiet
docker compose up -d --build
```

SQLite 数据位于 `./data/benchmark.db`，题库以只读方式挂载为 `./tasks:/app/tasks`。应用仅通过宿主 loopback 18087 访问（可用 BENCHMARK_PORT 调整；同时更新 ALLOWED_WEB_ORIGINS）。通过 SSH 隧道或经批准的 HTTPS 私有入口访问，不直接公网发布。浏览器使用 HTTP Basic 登录，用户名 owner，密码为 BENCHMARK_ADMIN_PASSWORD。仅 GET /api/health 不需认证；其余 API、文档和静态页面均受保护。不要通过明文公网 HTTP 登录，也不要在 URL 或命令历史中写密码。

M0.1 安全默认值：供应商密钥只写不可读（旧 secret 接口返回 410），地址变化须重新提供密钥。ALLOWED_PROVIDER_ORIGINS 默认为空，须在明确授权后列出逗号分隔的精确可信 origin（如 https://api.openai.com，不带路径）；默认要求 HTTPS，不追随重定向、不继承环境代理。ALLOW_INSECURE_PROVIDER_HTTP 只适用于明确批准的隔离测试，不用于真实密钥。域名 allowlist 不替代生产网络层出口限制；不信任随意变更 DNS 的域名。旧数据库曾使用出现在历史文档中的加密设置，视为已公开，不复用；如需保留旧数据须单独授权恢复/轮换。备份数据库及其对应加密密钥（分别安全存放），至少验证一次停机一致性快照恢复。Compose 初始限额 1 CPU/1 GiB；实际按测试调整。

非公网 M0.1 验收不需要真实供应商、付费请求或历史数据库。空库启动时同步 YAML；后端离线测试使用 `uv run --extra dev pytest -q`，前端使用 `npm ci && npm run build`。

当前默认数据库是 SQLite，不需要 MySQL。若部署到 Unraid/Yggdrasil 这类单机 Docker 环境，建议保持 `DATABASE_URL=sqlite:////app/data/benchmark.db` 并将 `./data` 映射到持久化目录。只有在确实需要多实例并发写入或集中数据库管理时，才考虑切换到 MySQL/PostgreSQL；切换前还需要补充相应 Python driver、迁移策略和连接池配置。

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
