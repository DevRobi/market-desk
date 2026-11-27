PY := .venv/bin/python
.PHONY: install run fetch load check report dashboard test demo-snapshot demo
install:
	python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
run:
	$(PY) -m marketdesk run
fetch load check report:
	$(PY) -m marketdesk $@
dashboard:
	.venv/bin/streamlit run dashboard/app.py --server.port 8601
test:
	$(PY) -m pytest -q
demo-snapshot:
	$(PY) scripts/export_demo_snapshot.py
DEMO_OUT ?= build/demo
demo: demo-snapshot
	$(PY) scripts/build_demo.py --out $(DEMO_OUT)
