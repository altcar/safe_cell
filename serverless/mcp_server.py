"""Standalone MCP (streamable HTTP) server wrapping the mock MDP tools."""
from __future__ import annotations

from fastapi import FastAPI

from mdp_server import app as mdp_app

app = FastAPI(title="Safe Cell Mock MCP", version="1.0.0")
# Reuse all MDP routes and the /mcp JSON-RPC shim
for route in mdp_app.routes:
    app.routes.append(route)

@app.get("/health")
def health():
    return {"status": "ok", "service": "mock-mcp"}
