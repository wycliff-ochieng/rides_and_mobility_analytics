# ---------------------------------------------------------------------------
# RideWave developer commands. `make help` lists everything.
# ---------------------------------------------------------------------------
SHELL := /bin/bash
COMPOSE := docker compose
PG_SERVICE := postgres
PY := .venv/bin/python
PIP := .venv/bin/pip
ALEMBIC := .venv/bin/alembic
PYTEST := .venv/bin/pytest
DBT := .venv/bin/dbt

.DEFAULT_GOAL := help

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

.env:
	@cp .env.example .env && echo "created .env from .env.example"

.venv:
	python3.12 -m venv .venv || python3 -m venv .venv
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements-dev.txt

.PHONY: install
install: .venv .env ## Create venv, install dependencies, create .env

.PHONY: up
up: .env ## Start Postgres and wait for health
	$(COMPOSE) up -d $(PG_SERVICE)
	@until $(COMPOSE) exec -T $(PG_SERVICE) pg_isready -U $${POSTGRES_USER:-ridewave} >/dev/null 2>&1; do sleep 1; done
	@echo "postgres is ready"

.PHONY: down
down: ## Stop the stack (keeps the data volume)
	$(COMPOSE) down

.PHONY: nuke
nuke: ## Stop the stack and delete the Postgres volume
	$(COMPOSE) down -v

.PHONY: migrate
migrate: up ## Apply Alembic migrations
	$(ALEMBIC) upgrade head

.PHONY: revision
revision: ## Autogenerate a migration: make revision m="message"
	$(ALEMBIC) revision --autogenerate -m "$(m)"

.PHONY: api
api: ## Run the API with autoreload on :8000
	$(PY) -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

.PHONY: testdb
testdb: up ## Create the test database if missing
	@$(COMPOSE) exec -T $(PG_SERVICE) psql -U $${POSTGRES_USER:-ridewave} -d postgres -tAc \
		"SELECT 1 FROM pg_database WHERE datname='ridewave_test'" | grep -q 1 || \
		$(COMPOSE) exec -T $(PG_SERVICE) createdb -U $${POSTGRES_USER:-ridewave} ridewave_test

.PHONY: test
test: testdb ## Run the test suite
	$(PYTEST)

.PHONY: seed
seed: ## Seed riders/drivers/vehicles/locations only
	$(PY) -m simulator seed

.PHONY: backfill
backfill: ## Generate historical activity: make backfill months=12 riders=5000 drivers=1000
	$(PY) -m simulator backfill --months $(or $(months),12) --riders $(or $(riders),5000) --drivers $(or $(drivers),1000)

.PHONY: live
live: ## Run the live simulator against the API
	$(PY) -m simulator live

.PHONY: reset
reset: ## Truncate all data and re-seed
	$(PY) -m simulator reset

.PHONY: psql
psql: ## Open a psql shell on the OLTP database
	$(COMPOSE) exec $(PG_SERVICE) psql -U $${POSTGRES_USER:-ridewave} -d $${POSTGRES_DB:-ridewave}

.PHONY: logs
logs: ## Tail container logs
	$(COMPOSE) logs -f --tail=100

.PHONY: infra
infra: ## Provision the local AWS resources in Floci (idempotent)
	$(PY) infra/provision.py

.PHONY: infra-verify
infra-verify: ## Inventory the provisioned AWS resources and re-test the S3 COPY
	$(PY) infra/provision.py --verify-only

.PHONY: pipeline
pipeline: ## Extract Postgres to S3 bronze and COPY it into Redshift staging
	$(PY) -m pipeline run

.PHONY: pipeline-status
pipeline-status: ## Show extraction watermarks and staging row counts
	$(PY) -m pipeline status

.PHONY: dbt
dbt: ## Build the silver views and gold marts in the warehouse
	@eval "$$($(PY) -m pipeline dbt-env)" && $(DBT) build --project-dir dbt --profiles-dir dbt

.PHONY: dbt-docs
dbt-docs: ## Generate the dbt documentation site
	@eval "$$($(PY) -m pipeline dbt-env)" && $(DBT) docs generate --project-dir dbt --profiles-dir dbt

.PHONY: metabase
metabase: ## Start Metabase, connect the warehouse and build the operations dashboard
	$(PY) scripts/metabase.py

.PHONY: fmt
fmt: ## Format and lint
	.venv/bin/ruff format app simulator pipeline tests && .venv/bin/ruff check --fix app simulator pipeline tests
