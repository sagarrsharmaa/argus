.DEFAULT_GOAL := help
.PHONY: help setup dev demo public voice test eval

help: ## List the commands
	@awk -F ':.*## ' '/^[a-z]+:.*## / {printf "  make %-7s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Install dependencies and create an empty .env if there is none
	uv sync --locked
	pnpm --dir frontend install --frozen-lockfile
	@test -f .env || cp .env.example .env

# Stops both servers when either one ends or on Ctrl-C.
dev: ## Run the API (8000) and the live-reloading screen (5173)
	@echo "Open http://127.0.0.1:5173"
	@uv run --locked python -m blackbox.api & api=$$!; \
	(cd frontend && exec ./node_modules/.bin/vite) & web=$$!; \
	trap 'kill $$api $$web 2>/dev/null; wait' EXIT; \
	trap 'exit 130' INT TERM; \
	while kill -0 $$api 2>/dev/null && kill -0 $$web 2>/dev/null; do sleep 1; done; \
	echo "A server stopped. Closing the other one."; exit 1

demo: ## Build the screen and serve everything from port 8000
	pnpm --dir frontend build
	@echo "Open http://127.0.0.1:8000"
	uv run --locked python -m blackbox.api

public: ## Build and check the public copy in frontend/dist-public. Uploads nothing
	pnpm --dir frontend install --frozen-lockfile
	pnpm --dir frontend build:public

voice: ## Connect the voice. Run it next to "make demo" or "make dev"
	uv run --locked python -m blackbox.voice

test: ## Run every Python and screen check
	uv run --locked ruff check backend
	uv run --locked ruff format --check backend
	uv run --locked pytest
	pnpm --dir frontend typecheck
	pnpm --dir frontend test

eval: ## Let the investigator work on incidents whose cause it is not told (no AI)
	uv run --locked python -m blackbox.eval_blind named
