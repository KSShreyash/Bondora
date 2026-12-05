IMAGE ?= bondora

.PHONY: run build test bench serve local-test local-run

run: build            ## build and run end-to-end: tests, pricing, benchmark
	docker run --rm $(IMAGE)

build:
	docker build -t $(IMAGE) .

test: build
	docker run --rm $(IMAGE) test

bench: build
	docker run --rm $(IMAGE) bench --quick

serve: build          ## web UI + API on http://localhost:8000
	docker run --rm -p 8000:8000 $(IMAGE) serve

local-test:           ## without Docker (Python 3.11): pip install --no-deps -r requirements.lock
	PYTHONPATH=src python -m pytest -q

local-run:
	PYTHONPATH=src python -m bondora run --data data --out out
