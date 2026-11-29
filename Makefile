.PHONY: up down install start stop restart check fonts dev-api dev-worker dev-web migrate migration test lint build-web gen-api regression prod-config

PROD_COMPOSE = docker compose --env-file deploy/.env.production -f deploy/docker-compose.prod.yml
PYTHON ?= python3
BACKEND_PYTHON = backend/.venv/bin/python

up:
	$(BACKEND_PYTHON) scripts/local_backend.py check-infra

down: stop

install:
	cd backend && uv sync
	cd tools/diagram-engine && npm ci --no-audit --no-fund
	cd frontend && npm ci

start:
	$(PYTHON) scripts/dev.py start

stop:
	$(PYTHON) scripts/dev.py stop

restart:
	$(PYTHON) scripts/dev.py restart

check:
	$(PYTHON) scripts/check.py

prod-config:
	$(PROD_COMPOSE) config --quiet

# 文字溢出度量字体：本地下载，不进仓库。已存在则跳过。
fonts:
	cd backend && uv run python scripts/fetch_fonts.py

dev-api:
	$(BACKEND_PYTHON) scripts/local_backend.py api

dev-worker:
	$(BACKEND_PYTHON) scripts/local_backend.py worker

dev-web:
	cd frontend && npm run dev

migrate:
	$(BACKEND_PYTHON) scripts/local_backend.py migrate

# 用法：make migration m="描述"
# autogenerate 产出的代码不满足行宽约束，顺手格式化，免得每次手动收拾
migration:
	cd backend && uv run alembic revision --autogenerate -m "$(m)" \
		&& uv run ruff format alembic/versions \
		&& uv run ruff check --fix alembic/versions

# 前端接口类型由后端 OpenAPI 生成，两端类型不会各写一份而分叉。
# 直接从应用对象导出 schema，因此不需要先把服务跑起来。
gen-api:
	cd backend && uv run python scripts/export_openapi.py --output ../.local/reports/openapi.json
	cd frontend && npx openapi-typescript ../.local/reports/openapi.json -o src/api/schema.d.ts

test:
	$(BACKEND_PYTHON) scripts/test_local.py

build-web:
	cd frontend && npm run build

# 固定回归集：语料 × 3 主题，可编辑性 100% 且溢出槽位比例 < 5%。
regression:
	cd backend && uv run python scripts/run_regression.py

lint:
	cd backend && uv run ruff check .
	cd backend && uv run ruff check ../scripts --config pyproject.toml

# 桌面应用仅连接现有服务，不创建或停止中间件。
.PHONY: desktop desktop-dev desktop-package test-desktop

desktop:
	cd desktop && npm start

desktop-dev:
	cd desktop && npm run dev

desktop-package:
	cd desktop && npm run make

test-desktop:
	cd desktop && npm test
	$(BACKEND_PYTHON) -m pytest desktop/tests/test_host.py -q --confcutdir=desktop/tests
