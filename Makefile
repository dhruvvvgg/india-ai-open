.PHONY: setup test eval build-web run verify

PYTHON ?= python3
PORT ?= 8000

setup:
	$(PYTHON) -m pip install -r backend/requirements.txt pytest
	cd web && npm install

test:
	$(PYTHON) -m pytest -v

eval:
	$(PYTHON) eval/run_eval.py --mode deterministic

build-web:
	cd web && npm run build

run:
	PYTHONPATH=backend $(PYTHON) -m uvicorn app.main:app --host 0.0.0.0 --port $(PORT) --reload

verify:
	$(PYTHON) -m pytest -v
	$(PYTHON) eval/run_eval.py --mode deterministic
	@if [ -d web/tests ] && [ -f web/package.json ]; then \
		bash -euo pipefail -c ' \
			if [ ! -d web/out ]; then (cd web && npm run build); fi; \
			PUBLIC_IP_RATE_LIMIT_PER_MIN=120 OPS_ADMIN_TOKEN=$${OPS_ADMIN_TOKEN:-e2e-local-admin-token} PYTHONPATH=backend $(PYTHON) -m uvicorn app.main:app --host 127.0.0.1 --port 8765 >/tmp/iao_verify_uvicorn.log 2>&1 & \
			SERVER_PID=$$!; \
			trap "kill $$SERVER_PID 2>/dev/null || true; wait $$SERVER_PID 2>/dev/null || true" EXIT; \
			for i in $$(seq 1 40); do \
				if curl -sf http://127.0.0.1:8765/api/health >/dev/null 2>&1; then break; fi; \
				sleep 0.25; \
			done; \
			curl -sf http://127.0.0.1:8765/api/health >/dev/null; \
			cd web && PLAYWRIGHT_BASE_URL=http://127.0.0.1:8765 E2E_OPS_ADMIN_TOKEN=$${OPS_ADMIN_TOKEN:-e2e-local-admin-token} CHROMIUM_PATH=$${CHROMIUM_PATH:-/usr/bin/google-chrome} npm run test:e2e; \
		'; \
	else \
		echo "Skipping playwright (web/tests not present yet)"; \
	fi
	@if [ -f scripts/audit_numbers.py ]; then \
		$(PYTHON) scripts/audit_numbers.py; \
	else \
		echo "Skipping audit_numbers.py (not present yet)"; \
	fi
