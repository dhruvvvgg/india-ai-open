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
		cd web && CHROMIUM_PATH=$${CHROMIUM_PATH:-/usr/bin/google-chrome} npm run test:e2e; \
	else \
		echo "Skipping playwright (web/tests not present yet)"; \
	fi
	@if [ -f scripts/audit_numbers.py ]; then \
		$(PYTHON) scripts/audit_numbers.py; \
	else \
		echo "Skipping audit_numbers.py (not present yet)"; \
	fi
