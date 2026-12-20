.DEFAULT_GOAL := help

.PHONY: help lint self-test

help:
	@echo "lint       Check the checkout with Ruff"
	@echo "self-test  Run the OSA-K test suite"

lint:
	ruff check --no-cache .

self-test:
	./osa-k self-test
