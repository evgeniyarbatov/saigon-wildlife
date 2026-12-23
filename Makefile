# inaturalist-wildlife --- GPX or bounding-box area -> iNaturalist species explorer
UV      ?= uv
BUFFER  ?= 3
GPX_DIR ?=
BBOX    ?=
NAME    ?=
TAXON   ?=
QUALITY ?= research

TAXON_ARG := $(if $(TAXON),--taxon $(TAXON),)

.DEFAULT_GOAL := help

.PHONY: help setup area fetch run serve test lint fmt

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: ## Create the venv and install deps with uv
	$(UV) sync

area: setup ## Build area: make area GPX_DIR=~/gpx/trip NAME="Trip" [BUFFER=3], or BBOX="SWLAT SWLON NELAT NELON"
	@test -n "$(GPX_DIR)$(BBOX)" || { echo "Set GPX_DIR=path/to/gpx/folder or BBOX=\"SWLAT SWLON NELAT NELON\""; exit 1; }
	@test -n "$(NAME)" || { echo "Set NAME=\"Area name\""; exit 1; }
	$(UV) run python scripts/wildlife.py area $(if $(BBOX),--bbox $(BBOX),"$(GPX_DIR)") --name "$(NAME)" --buffer $(BUFFER)

fetch: setup ## Pull species for the area: make fetch [TAXON=birds] [QUALITY=research]
	$(UV) run python scripts/wildlife.py fetch --quality $(QUALITY) $(TAXON_ARG)

run: area fetch ## area + fetch in one go

serve: ## Preview the site at http://localhost:8000
	cd pages && python3 -m http.server 8000

test: setup ## Run unit tests (offline)
	$(UV) run python -m unittest discover -s tests

lint: ## Lint with ruff
	$(UV) run ruff check .

fmt: ## Format with ruff
	$(UV) run ruff format .
