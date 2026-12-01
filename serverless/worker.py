"""Serverless worker entrypoint: one ASGI app exposing MDP + MCP + audit."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from mdp_server import app as mdp_app

app = FastAPI(title="Safe Cell Serverless Worker", version="1.0.0")
for route in mdp_app.routes:
    app.routes.append(route)

@app.get("/", response_class=HTMLResponse)
def index():
    return """<html><body style='font-family:sans-serif;background:#0a0f1c;color:#e6edf7;padding:2rem'>
    <h1>Safe Cell — serverless MDP worker</h1>
    <p>Mock MDP station + MCP shim + passkey + hash-chained audit.</p>
    <ul>
      <li><a href='/health' style='color:#38d6c5'>/health</a></li>
      <li><a href='/docs' style='color:#38d6c5'>/docs</a> (Swagger)</li>
      <li>MCP endpoint: <code>POST /mcp</code> with <code>Authorization: Bearer demo-token</code></li>
      <li>Audit verify: <code>GET /verify_audit</code></li>
    </ul></body></html>"""

@app.get("/health")
def health():
    return {"status": "ok", "service": "serverless-worker", "version": "1.0.0"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("worker:app", host="0.0.0.0", port=8000, reload=False)
