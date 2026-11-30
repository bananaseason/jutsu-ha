.PHONY: install test lint translations

install:        ## the HA test harness and the panel's Chromium
	uv sync --group panel
	uv run playwright install chromium

test:           ## unit, Home Assistant and panel tests
	uv run pytest -q tests/unit tests/ha
	uv run pytest -q -p no:pytest_homeassistant -p no:respx tests/panel

lint:
	uv run ruff check . && uv run ruff format --check . && uv run python script/translations.py --check

translations:   ## merge translations_src/ into translations/*.json and icons.json
	uv run python script/translations.py
