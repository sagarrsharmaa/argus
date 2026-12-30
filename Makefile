.DEFAULT_GOAL := help
.PHONY: help setup dev test eval demo public

help: ## List the commands
	@awk -F ':.*## ' '/^[a-z]+:.*## / {printf "  make %-7s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Install dependencies and create an empty .env if there is none
	uv sync --locked
	pnpm --dir frontend install --frozen-lockfile
	@test -f .env || cp .env.example .env

# Stops both servers when either one ends or on Ctrl-C.
dev: ## Run the API (8000) and the live-reloading dashboard (5173)
	@echo "Open http://127.0.0.1:5173"
	@uv run --locked python -m argus.api & api=$$!; \
	(cd frontend && exec ./node_modules/.bin/vite) & web=$$!; \
	trap 'kill $$api $$web 2>/dev/null; wait' EXIT; \
	trap 'exit 130' INT TERM; \
	while kill -0 $$api 2>/dev/null && kill -0 $$web 2>/dev/null; do sleep 1; done; \
	echo "A server stopped. Closing the other one."; exit 1

test: ## Run every Python and dashboard check
	uv run --locked ruff check backend
	uv run --locked pytest
	pnpm --dir frontend typecheck
	pnpm --dir frontend test

eval: ## Measure detection and manipulation, and write reports/
	uv run --locked python -m argus.eval_all

demo: ## Build the dashboard and serve everything from one address
	pnpm --dir frontend build
	@echo "Open http://127.0.0.1:8000"
	uv run --locked python -m argus.api

public: ## Build the recorded demo for a static host, and scan it for leaks
	pnpm --dir frontend build:public
