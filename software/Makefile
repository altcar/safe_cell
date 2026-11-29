PY ?= $(if $(wildcard backend/.venv/bin/python),backend/.venv/bin/python,python3)   # dev tools use the venv if there is one
C  := docker compose
PYTHON ?= python3
BUILD := $(C) build guard   # all services share ONE image: build it once, never five in parallel

.PHONY: setup doctor secrets build up up-all up-claude up-qwen up-qwen-ollama pull-model down ps logs test rotate hw-build hw-shell check

secrets:            ## create any missing keys (never overwrites)
	$(PYTHON) scripts/make_secrets.py
rotate:             ## replace every generated key, then restart
	$(PYTHON) scripts/make_secrets.py --rotate
build:
	$(C) build
setup:              ## first run on a new machine: keys, .env, MDP token (asks for it, hidden)
	$(PYTHON) scripts/setup.py init
doctor:             ## check this machine: Docker, keys, token, ports, station, Ollama, services
	$(PYTHON) scripts/setup.py doctor
up: secrets         ## guard + collector
	$(BUILD)
	$(C) up -d guard collector
up-all: secrets     ## guard + collector + console (http://127.0.0.1:9300)
	$(BUILD)
	$(C) up -d guard collector audit-viewer
up-claude: secrets  ## everything + Claude backend (needs secrets/anthropic_key)
	@test -s secrets/anthropic_key || { echo "secrets/anthropic_key is empty. Put your Anthropic API key in it (see README), then run make up-claude again."; exit 1; }
	$(BUILD)
	$(C) --profile claude up -d
up-qwen: secrets    ## everything + Qwen backend (Ollama running on this machine or at OLLAMA_URL)
	$(BUILD)
	$(C) --profile qwen up -d
up-qwen-ollama: secrets  ## everything + Qwen backend + Ollama in Docker (Linux/NVIDIA: add -f docker-compose.gpu.yml)
	$(BUILD)
	$(C) -f docker-compose.yml -f docker-compose.ollama.yml --profile qwen up -d
pull-model:         ## download the model into the Ollama container (OLLAMA_MODEL from .env, default qwen3.5:35b)
	$(C) -f docker-compose.yml -f docker-compose.ollama.yml exec ollama ollama pull $${OLLAMA_MODEL:-qwen3.5:35b}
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
