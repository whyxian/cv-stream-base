.PHONY: check check-backend check-frontend format install-hooks

check: check-backend check-frontend

check-backend:
	@echo "==> [Backend] ruff check + ruff format --check + pyright + pytest"
	cd backend && .venv/bin/ruff check src tests
	cd backend && .venv/bin/ruff format --check src tests
	cd backend && .venv/bin/pyright
	cd backend && .venv/bin/pytest -v

check-frontend:
	@echo "==> [Frontend] biome check + tsc --noEmit + vitest + vite build"
	cd frontend && pnpm lint
	cd frontend && pnpm typecheck
	cd frontend && pnpm test
	cd frontend && pnpm build

format:
	cd backend && .venv/bin/ruff format src tests && .venv/bin/ruff check --fix src tests
	cd frontend && pnpm format

install-hooks:
	chmod +x .githooks/pre-commit .githooks/pre-push
	git config core.hooksPath .githooks
	@echo "==> Local Git hooks enabled (.githooks/pre-commit & pre-push)"
