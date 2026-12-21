.DEFAULT_GOAL := help

.PHONY: help lint test

help:
	@echo "lint       Check the checkout with Ruff"
	@echo "test       Run the checkout suite (optional RESULT_FILE=path)"

lint:
	ruff check --no-cache .

export RESULT_FILE
test:
	./osa-k self-test $${RESULT_FILE:+--result-file="$$RESULT_FILE"}
