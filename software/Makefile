PY ?= backend/.venv/bin/python
C  := docker compose

.PHONY: secrets build up up-all up-claude up-qwen down ps logs test rotate hw-build hw-shell check

secrets:            ## create any missing keys (never overwrites)
	$(PY) scripts/make_secrets.py
rotate:             ## replace every generated key, then restart
	$(PY) scripts/make_secrets.py --rotate
build:
	$(C) build
up: secrets         ## guard + collector
	$(C) up -d --build guard collector
up-all: secrets     ## guard + collector + console (http://127.0.0.1:9300)
	$(C) build guard
	$(C) up -d guard collector audit-viewer
up-claude: secrets  ## + Claude backend (needs secrets/anthropic_key)
	$(C) --profile claude up -d --build
up-qwen: secrets    ## + Qwen backend (needs Ollama on the host)
	$(C) --profile qwen up -d --build
down:
	$(C) --profile claude --profile qwen down
ps:
	$(C) --profile claude --profile qwen ps
logs:
	$(C) --profile claude --profile qwen logs -f --tail=50
test:
	$(PY) -m unittest discover -s tests -v
hw-build:           ## compile all firmware in the hardware toolchain (no USB, no privileges)
	$(C) --profile hardware run --rm hardware make build-all
hw-shell:
	$(C) --profile hardware run --rm hardware bash
check:              ## compile the Python, validate compose, run the tests
	$(PY) -m compileall -q guard collector audit_viewer mdp_client backend mcp_server
	$(C) --profile claude --profile qwen --profile hardware config -q
	$(PY) -m unittest discover -s tests
