.PHONY: check check-hooks-installed check-backend check-frontend check-infra format install-hooks

check: check-hooks-installed check-backend check-frontend check-infra

check-hooks-installed:
	@if [ "$$(git config --get core.hooksPath 2>/dev/null || true)" != ".githooks" ]; then \
		echo "WARNING: Git local hooks are not enabled. Run 'make install-hooks' to activate pre-commit/pre-push gates."; \
	fi

check-backend:
	@echo "==> [Backend] ruff check + ruff format --check + pyright + pytest"
	cd backend && .venv/bin/ruff check src tests
	cd backend && .venv/bin/ruff format --check src tests
	cd backend && .venv/bin/pyright
	cd backend && .venv/bin/pytest -v

check-frontend:
	@echo "==> [Frontend] biome check (src + electron) + node --check + tsc + vitest + vite build"
	cd frontend && pnpm lint
	cd frontend && node --check electron/main.cjs && node --check electron/preload.cjs
	cd frontend && pnpm typecheck
	cd frontend && pnpm test
	cd frontend && pnpm build

check-infra:
	@echo "==> [Infra] docker compose config + githooks syntax"
	@if command -v docker >/dev/null 2>&1; then \
		docker compose config --quiet && docker compose --profile mock config --quiet; \
	else \
		echo "WARNING: docker not found, skipping docker compose config check"; \
	fi
	bash -n .githooks/pre-commit .githooks/pre-push

format:
	cd backend && .venv/bin/ruff format src tests && .venv/bin/ruff check --fix src tests
	cd frontend && pnpm format

install-hooks:
	chmod +x .githooks/pre-commit .githooks/pre-push
	git config core.hooksPath .githooks
	@echo "==> Local Git hooks enabled (.githooks/pre-commit & pre-push)"
