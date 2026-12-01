#!/usr/bin/env python3
"""Set up and check a Safe Cell machine. Standard library only (Python 3.8+), so it runs before anything is installed.

    python3 scripts/setup.py init                       # keys, .env, MDP token (asks for it, hidden)
    python3 scripts/setup.py init --token-file t.txt    # non-interactive
    python3 scripts/setup.py doctor                     # checks Docker, keys, token, ports, station, Ollama, services

Run from the software/ folder (or anywhere: paths are relative to this file). Secrets are never printed.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # software/
SECRETS = ROOT / "secrets"
ENV_FILE = ROOT / ".env"
ENV_EXAMPLE = ROOT / ".env.example"
# Used if .env.example is missing, so init can never crash on a fresh checkout. Keep in sync with .env.example.
ENV_DEFAULTS = """# Settings (no secrets: keys live in software/secrets/)
STATION_WEB=https://mdp-station-1.tail1f333f.ts.net
MDP_URL=https://mdp-station-1.tail1f333f.ts.net:8443/mcp
RULEBOOK_TEAM=Team 102
RULEBOOK_SUBMIT_MODE=review
GUARD_ACTUATION=on
CONSOLE_POLL_SECONDS=8
CHAT_URL=http://backend-qwen:8000/api/chat
CHAT_KEY_FILE=/run/secrets/api_key_qwen
OLLAMA_URL=http://host.docker.internal:11434
OLLAMA_MODEL=qwen3.5:35b
"""

REQUIRED_SECRETS = ["mdp_token", "guard_clients", "guard_approvers", "collector_ingest", "collector_viewer",
                    "client_console", "client_signaler", "client_claude_mcp", "client_backend_qwen", "api_key_qwen", "viewer_token", "ingest_guard", "ingest_console"]
DEFAULT_PORTS = {"GUARD_HOST_PORT": 9010, "COLLECTOR_HOST_PORT": 9200, "CONSOLE_HOST_PORT": 9300, "QWEN_HOST_PORT": 8001}
PY_IMAGE = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"

OK, WARN, FAIL, INFO = "ok", "warn", "FAIL", "info"


# ----------------------------------------------------------------------------- pure helpers (unit tested)

def token_info(token: str, now: float | None = None) -> dict:
    """Decode (NOT verify) an MDP bearer token and say whether it is usable. Never returns the token."""
    now = time.time() if now is None else now
    parts = token.strip().split(".")
    if len(parts) != 3:
        return {"ok": False, "why": "this does not look like a token (expected three dot-separated parts)"}
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, json.JSONDecodeError):
        return {"ok": False, "why": "the token's payload cannot be read"}
    if not isinstance(claims, dict):
        return {"ok": False, "why": "the token's payload is not an object"}
    scopes = str(claims.get("scope", "")).split()
    exp = claims.get("exp")
    hours = None if not isinstance(exp, (int, float)) else (exp - now) / 3600
    info = {"ok": True, "sub": str(claims.get("sub", "?")), "scopes": scopes, "hours_left": hours}
    if hours is not None and hours <= 0:
        return {**info, "ok": False, "why": "the token has expired: ask the MDP desk for a new one"}
    if "read" not in scopes:
        return {**info, "ok": False, "why": "the token has no 'read' scope"}
    return info


def model_available(tags: object, wanted: str) -> tuple[bool, list[str]]:
    """Is the wanted model (e.g. 'qwen3.5:35b' or 'qwen3.5') in Ollama's /api/tags answer?"""
    models = tags.get("models") if isinstance(tags, dict) else None
    names = [m.get("name", "") for m in (models if isinstance(models, list) else []) if isinstance(m, dict)]
    if ":" in wanted:
        return wanted in names, names
    return any(n == wanted or n.startswith(wanted + ":") for n in names), names


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return out


def effective(env: dict[str, str], key: str, default: str) -> str:
    return os.environ.get(key) or env.get(key) or default


# ----------------------------------------------------------------------------- init

def write_secret(name: str, value: str) -> None:
    SECRETS.mkdir(exist_ok=True)
    try:
        SECRETS.chmod(0o700)
    except OSError:
        pass
    p = SECRETS / name
    p.write_text(value)
    try:
        p.chmod(0o644)      # readable by the non-root container user; the folder is private
    except OSError:
        pass


def cmd_init(args) -> int:
    print("1. generating a private key for each container...", flush=True)
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_secrets.py")], text=True)
    if r.returncode:
        return r.returncode

    print("2. settings file...")
    if ENV_FILE.exists():
        print(f"   {ENV_FILE.name} already exists: left as it is")
    else:
        text = ENV_EXAMPLE.read_text(encoding="utf-8") if ENV_EXAMPLE.exists() else ENV_DEFAULTS
        for key, val in (("OLLAMA_MODEL", args.model), ("OLLAMA_URL", args.ollama_url)):
            if val:
                text = "\n".join(f"{key}={val}" if l.startswith(key + "=") else l for l in text.splitlines()) + "\n"
        ENV_FILE.write_text(text, encoding="utf-8")
        print(f"   created {ENV_FILE.name} from .env.example (no secrets in it)")

    print("3. MDP token (from the MDP desk)...")
    current = (SECRETS / "mdp_token").read_text().strip() if (SECRETS / "mdp_token").exists() else ""
    token = ""
    if args.token_file:
        token = Path(args.token_file).read_text().strip()
    elif os.environ.get("MDP_TOKEN"):
        token = os.environ["MDP_TOKEN"].strip()
    elif current and token_info(current)["ok"] and not args.replace_token:
        print("   a valid token is already in secrets/mdp_token: kept (use --replace-token to change it)")
    elif sys.stdin.isatty() and not args.non_interactive:
        token = getpass.getpass("   paste the token (hidden, nothing is shown): ").strip()
    if token:
        info = token_info(token)
        if not info["ok"]:
            print(f"   REFUSED: {info['why']}")
            return 1
        write_secret("mdp_token", token)
        hrs = info["hours_left"]
        print(f"   saved. identity {info['sub']}, scopes {' '.join(info['scopes'])}"
              + (f", valid for about {hrs:.1f} h" if hrs is not None else ""))
    elif not current:
        print("   no token yet. Put it in secrets/mdp_token (or rerun init). The stack starts without it, but cannot reach the station.")
    print("\nNext:  python3 scripts/setup.py doctor      then      make up-qwen   (or the docker compose lines in README)")
    return 0


# ----------------------------------------------------------------------------- doctor

def _run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=ROOT)


def _http_json(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def check_docker() -> tuple[str, str, str]:
    if not shutil.which("docker"):
        return FAIL, "docker is not installed", "install Docker Desktop (Mac/Windows), or Docker Engine / Colima"
    r = _run(["docker", "info", "--format", "{{.ServerVersion}}"], 30)
    if r.returncode:
        return FAIL, "docker is installed but the engine is not running", "start Docker Desktop, or `colima start`"
    c = _run(["docker", "compose", "version", "--short"], 30)
    if c.returncode:
        return FAIL, f"docker engine {r.stdout.strip()} but no `docker compose` (v2)", "update Docker or install the compose plugin"
    return OK, f"docker engine {r.stdout.strip()}, compose {c.stdout.strip()}", ""


def check_secrets() -> list[tuple[str, str, str]]:
    out = []
    missing = [n for n in REQUIRED_SECRETS if not (SECRETS / n).exists()]
    if missing:
        return [(FAIL, "missing keys: " + ", ".join(missing), "run: python3 scripts/setup.py init")]
    empty = [n for n in REQUIRED_SECRETS if not (SECRETS / n).read_text().strip()]
    if "mdp_token" in empty:
        out.append((FAIL, "secrets/mdp_token is empty", "get a token from the MDP desk, then: python3 scripts/setup.py init --replace-token"))
        empty.remove("mdp_token")
    if empty:
        out.append((FAIL, "empty key files: " + ", ".join(empty), "run: python3 scripts/make_secrets.py --rotate"))
    if not out:
        out.append((OK, f"{len(REQUIRED_SECRETS)} keys present", ""))
    return out


def check_token() -> tuple[str, str, str]:
    p = SECRETS / "mdp_token"
    if not p.exists() or not p.read_text().strip():
        return FAIL, "no MDP token", "get one from the MDP desk and run: python3 scripts/setup.py init"
    i = token_info(p.read_text())
    if not i["ok"]:
        return FAIL, i["why"], "ask the MDP desk for a new token, then: python3 scripts/setup.py init --replace-token"
    hrs = i["hours_left"]
    if hrs is not None and hrs < 2:
        return WARN, f"token for {i['sub']} expires in {hrs:.1f} h", "ask the desk for a fresh one before the demo"
    return OK, f"token for {i['sub']}, scopes: {' '.join(i['scopes'])}" + (f", {hrs:.0f} h left" if hrs is not None else ""), ""


def check_compose() -> tuple[str, str, str]:
    r = _run(["docker", "compose", "--profile", "qwen", "--profile", "claude", "config", "-q"], 60)
    if r.returncode:
        return FAIL, "docker-compose.yml does not validate: " + r.stderr.strip().splitlines()[-1][:140] if r.stderr.strip() else "does not validate", "run init first (it creates the key files compose needs)"
    return OK, "docker-compose.yml is valid", ""


def check_ports(env: dict[str, str], stack_running: bool) -> list[tuple[str, str, str]]:
    out = []
    for key, default in DEFAULT_PORTS.items():
        port = int(effective(env, key, str(default)))
        if port_in_use(port):
            if stack_running:
                out.append((INFO, f"port {port} ({key}) is in use: probably this stack", ""))
            else:
                out.append((WARN, f"port {port} ({key}) is already used by another program", f"set {key}=<free port> in software/.env"))
        else:
            out.append((OK, f"port {port} ({key}) is free", ""))
    return out


def _container_python(code: str, image: str, extra: list[str] | None = None, timeout: int = 90) -> subprocess.CompletedProcess:
    return _run(["docker", "run", "--rm", *(extra or []), "--entrypoint", "python", image, "-c", code], timeout)


def pick_image() -> str:
    return "safe-cell:dev" if _run(["docker", "image", "inspect", "safe-cell:dev"], 20).returncode == 0 else PY_IMAGE


def check_station(env: dict[str, str]) -> tuple[str, str, str]:
    web = effective(env, "STATION_WEB", "https://mdp-station-1.tail1f333f.ts.net").rstrip("/")
    code = f"import urllib.request;print(urllib.request.urlopen('{web}/api/devices',timeout=10).status)"
    r = _container_python(code, pick_image())
    if r.returncode == 0 and r.stdout.strip() == "200":
        return OK, f"a container can reach the station ({web})", ""
    return FAIL, f"a container cannot reach {web}", "join the team's Tailscale network on this computer (containers use the host's route), then check Docker's network"


def check_ollama(env: dict[str, str]) -> list[tuple[str, str, str]]:
    url = effective(env, "OLLAMA_URL", "http://host.docker.internal:11434")
    model = effective(env, "OLLAMA_MODEL", "qwen3.5:35b")
    if url.startswith("http://ollama:"):
        return [(INFO, "using the Ollama container (docker-compose.ollama.yml): check it with `docker compose ... exec ollama ollama list`", "")]
    code = f"import urllib.request;print(urllib.request.urlopen('{url.rstrip('/')}/api/tags',timeout=20).read().decode())"
    r, took = None, 0.0
    for _ in range(2):                         # container-to-host traffic can be intermittently slow (seen with Colima)
        t0 = time.time()
        r = _container_python(code, pick_image(), ["--add-host", "host.docker.internal:host-gateway"], timeout=120)
        took = time.time() - t0
        if r.returncode == 0:
            break
    if r.returncode:
        return [(FAIL, f"the Qwen backend cannot reach Ollama at {url} (tried twice)",
                 "install Ollama and run it (`ollama serve`), or set OLLAMA_URL to the machine that runs it, or use docker-compose.ollama.yml")]
    try:
        found, names = model_available(json.loads(r.stdout), model)
    except json.JSONDecodeError:
        return [(WARN, f"{url} answered but not like Ollama", "check OLLAMA_URL")]
    if not found:
        return [(FAIL, f"Ollama is running but model '{model}' is not installed (installed: {', '.join(names) or 'none'})",
                 f"run: ollama pull {model}    (or set OLLAMA_MODEL to a model you have)")]
    if took > 12:
        return [(WARN, f"Ollama is reachable from a container but slow to answer ({took:.0f} s) and model '{model}' is installed",
                 "container-to-host networking is slow on this setup; if chat times out, run Ollama in Docker (docker-compose.ollama.yml) or on another machine")]
    return [(OK, f"Ollama reachable from a container, model '{model}' is installed", "")]


def classify_container(state: str) -> str:
    """'ok' only for a running container that is healthy (or has no health check); 'stopped'; else 'bad'.
    Careful: 'unhealthy' also ends with 'healthy', so compare whole words."""
    words = state.split()
    status = words[0] if words else ""
    health = words[1] if len(words) > 1 else ""
    if status != "running":
        return "stopped"
    return "ok" if health in ("", "healthy") else "bad"


def check_claude_key(env: dict[str, str]) -> tuple[str, str, str]:
    """Only matters if the chat is pointed at the Claude backend."""
    if "backend-claude" not in effective(env, "CHAT_URL", ""):
        return INFO, "chat uses the Qwen backend: no Anthropic key needed", ""
    p = SECRETS / "anthropic_key"
    key = p.read_text().strip() if p.exists() else ""
    if not key:
        return FAIL, "chat is set to the Claude backend but secrets/anthropic_key is empty", "put your Anthropic API key in secrets/anthropic_key (console.anthropic.com), then: make up-claude"
    if not key.startswith("sk-ant-"):
        return WARN, "secrets/anthropic_key does not look like an Anthropic key (expected sk-ant-...)", "check you pasted the whole key and nothing else"
    return OK, "Anthropic key present", ""


def check_services() -> list[tuple[str, str, str]]:
    out = []
    for name in ("guard", "collector", "audit-viewer", "backend-qwen", "backend-claude"):
        project = os.environ.get("COMPOSE_PROJECT_NAME", "safe-cell")
        r = _run(["docker", "inspect", "-f", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", f"{project}-{name}-1"], 20)
        if r.returncode:
            out.append((INFO, f"{name}: not created yet", ""))
            continue
        state = r.stdout.strip()
        kind = classify_container(state)
        if kind == "ok":
            out.append((OK, f"{name}: {state}", ""))
        elif kind == "stopped":
            out.append((INFO, f"{name}: {state} (not running)", "" if name != "backend-qwen" else "start it with: make up-qwen"))
        else:
            out.append((WARN, f"{name}: {state}", f"see: docker compose logs {name}"))
    return out


def cmd_doctor(args) -> int:
    env = read_env(ENV_FILE)
    rows: list[tuple[str, str, str]] = [(INFO, f"python {sys.version.split()[0]}, {sys.platform}", "")]
    d = check_docker()
    rows.append(d)
    if d[0] == OK:
        rows += check_secrets()
        rows.append(check_token())
        rows.append(check_compose())
        running = _run(["docker", "compose", "ps", "-q"], 30).stdout.strip() != ""
        rows += check_ports(env, running)
        if not args.no_network:
            rows.append(check_station(env))
            rows += check_ollama(env) if "backend-qwen" in effective(env, "CHAT_URL", "http://backend-qwen:8000/api/chat") else []
        rows.append(check_claude_key(env))
        rows += check_services()
    width = max(len(r[1]) for r in rows)
    bad = 0
    for status, msg, hint in rows:
        mark = {OK: "  ok  ", WARN: " warn ", FAIL: " FAIL ", INFO: " info "}[status]
        print(f"[{mark}] {msg}")
        if hint:
            print(f"         -> {hint}")
        bad += status == FAIL
    print(f"\n{'ALL GOOD' if not bad else str(bad) + ' problem(s) to fix'}: "
          + ("open the console at http://127.0.0.1:%s" % effective(env, "CONSOLE_HOST_PORT", "9300") if not bad else "fix the FAIL lines above, then run doctor again"))
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="create keys, .env and store the MDP token")
    i.add_argument("--token-file", help="read the MDP token from this file")
    i.add_argument("--replace-token", action="store_true", help="ask for a new token even if a valid one exists")
    i.add_argument("--non-interactive", action="store_true", help="never prompt")
    i.add_argument("--model", help="Ollama model tag to put in .env (default from .env.example)")
    i.add_argument("--ollama-url", help="where Ollama runs, as seen from the containers")
    i.set_defaults(fn=cmd_init)
    d = sub.add_parser("doctor", help="check this machine")
    d.add_argument("--no-network", action="store_true", help="skip the station and Ollama checks")
    d.set_defaults(fn=cmd_doctor)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
