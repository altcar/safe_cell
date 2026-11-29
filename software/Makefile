PY ?= backend/.venv/bin/python
C  := docker compose

.PHONY: secrets build up up-claude up-qwen down ps logs test rotate

secrets:            ## create any missing keys (never overwrites)
	$(PY) scripts/make_secrets.py
rotate:             ## replace every generated key, then restart
	$(PY) scripts/make_secrets.py --rotate
build:
	$(C) build
up: secrets         ## guard + collector
	$(C) up -d --build guard collector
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
