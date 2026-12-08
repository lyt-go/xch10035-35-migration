.PHONY: install backend frontend

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm ci

backend:
	cd backend && ./run.sh

frontend:
	cd frontend && npm run dev

plaque-test:
	cd backend && .venv/bin/python -m pytest tests/test_plaque_migration.py -q

plaque-scenario:
	cd backend && .venv/bin/python scripts/plaque_scenario.py --temp

.PHONY: install backend frontend plaque-test plaque-scenario
