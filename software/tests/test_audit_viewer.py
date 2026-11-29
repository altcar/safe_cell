import base64
import sys
import unittest
import urllib.error
from pathlib import Path

from starlette.testclient import TestClient

import importlib.util


def _load(name, path):
    """Load a service's server.py under a unique module name (several services share the file name)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod

ROOT = Path(__file__).resolve().parents[1]
viewer = _load("viewer_server", ROOT / "audit_viewer" / "server.py")

TOKEN = "t" * 32


def basic(password, user="admin"):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def fetch(path):
            self.calls.append(path)
            if path.startswith("/events"):
                return {"events": [{"client": "guard", "tool": "x", "args": {}, "status": "ok", "detail": "<b>hi</b>", "hash": "h", "ts": 1}]}
            if path == "/status":
                return {"station_reachable": True, "chain": {"ok": True, "entries": 1}}
            if path == "/verify":
                return {"ok": True, "entries": 1}
            raise AssertionError(path)

        self.fetch = fetch
        self.c = TestClient(viewer.build_app(TOKEN, fetch))

    def test_everything_but_healthz_requires_the_password(self):
        for p in ("/", "/app.js", "/app.css", "/api/events", "/api/status"):
            r = self.c.get(p)
            self.assertEqual(r.status_code, 401, p)
            self.assertIn("Basic", r.headers["www-authenticate"])
            self.assertEqual(self.c.get(p, headers=basic("wrong" * 8)).status_code, 401, p)
        self.assertEqual(self.c.get("/healthz").json(), {"ok": True})
        self.assertEqual(self.calls, [])  # nothing reached the collector unauthenticated

    def test_username_must_be_admin(self):
        for user in ("anyone", "root", "Admin", ""):
            self.assertEqual(self.c.get("/", headers=basic(TOKEN, user)).status_code, 401, repr(user))
        self.assertEqual(self.c.get("/", headers=basic(TOKEN, "admin")).status_code, 200)
        self.assertEqual(self.c.get("/", headers=basic("wrong" * 8, "admin")).status_code, 401)

    def test_malformed_auth_headers_are_rejected(self):
        for h in ("Basic !!!notbase64", "Basic ", "Bearer " + TOKEN, "Basic " + base64.b64encode(b"nocolon").decode()):
            self.assertEqual(self.c.get("/", headers={"Authorization": h}).status_code, 401, h)

    def test_page_and_assets_with_security_headers(self):
        r = self.c.get("/", headers=basic(TOKEN))
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r.headers["content-type"])
        self.assertIn("script-src 'self'", r.headers["content-security-policy"])
        self.assertNotIn("unsafe-inline", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.c.get("/app.js", headers=basic(TOKEN)).status_code, 200)
        self.assertNotIn(TOKEN, r.text)

    def test_page_never_uses_innerhtml(self):
        for name in ("app.js", "live.js", "run.js"):
            js = (ROOT / "audit_viewer" / "static" / name).read_text()
            for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
                self.assertNotIn(bad, js, f"{name} uses {bad}")
            self.assertEqual(self.c.get("/" + name, headers=basic(TOKEN)).status_code, 200)

    def test_events_proxy_clamps_and_validates(self):
        h = basic(TOKEN)
        self.assertEqual(self.c.get("/api/events?limit=99999", headers=h).status_code, 200)
        self.assertEqual(self.calls[-1], "/events?limit=500")
        self.c.get("/api/events?limit=abc", headers=h)
        self.assertEqual(self.calls[-1], "/events?limit=200")
        self.c.get("/api/events?limit=0", headers=h)
        self.assertEqual(self.calls[-1], "/events?limit=1")
        self.c.get("/api/events?source=guard", headers=h)
        self.assertEqual(self.calls[-1], "/events?limit=200&source=guard")
        n = len(self.calls)
        for bad in ("x;rm", "a b", "../etc", "a" * 50):
            self.assertEqual(self.c.get("/api/events", params={"source": bad}, headers=h).status_code, 422, bad)
        self.assertEqual(len(self.calls), n)  # rejected before reaching the collector

    def test_status_combines_status_and_verify(self):
        d = self.c.get("/api/status", headers=basic(TOKEN)).json()
        self.assertTrue(d["station_reachable"] and d["verify"]["ok"])

    def test_read_only_methods_and_unknown_paths(self):
        h = basic(TOKEN)
        self.assertEqual(self.c.post("/api/events", headers=h).status_code, 405)
        self.assertEqual(self.c.delete("/", headers=h).status_code, 405)
        self.assertEqual(self.c.get("/admin", headers=h).status_code, 404)
        self.assertEqual(self.c.get("/../../etc/passwd", headers=h).status_code, 404)

    def test_collector_down_gives_clean_502(self):
        def down(path):
            raise urllib.error.URLError("refused")
        c = TestClient(viewer.build_app(TOKEN, down))
        r = c.get("/api/events", headers=basic(TOKEN))
        self.assertEqual((r.status_code, r.json()), (502, {"error": "collector unreachable"}))


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.guard_calls = []

        def guard_call(tool, args):
            self.guard_calls.append((tool, args))
            if tool == "simulate_invocation":
                return {"status": "simulated", "would": "refuse", "error": "range_violation", "sent": False}
            if tool == "get_audit_trail":
                raise RuntimeError("MDP error: unknown id")
            return {"status": "ok"}

        class FakeTel:
            def snapshot(self_inner):
                return {"zone": {"state": "CLEAR"}, "readings": {}, "devices": []}

        self.c = TestClient(viewer.build_app(TOKEN, lambda p: {}, FakeTel(), guard_call))
        self.h = basic(TOKEN)
        self.post_h = {**self.h, "X-Requested-With": "console", "Content-Type": "application/json"}

    def call(self, body, headers=None):
        import json as _j
        return self.c.post("/api/call", headers=headers or self.post_h, content=_j.dumps(body))

    def test_runner_tool_set_is_exactly_read_and_dry_run(self):
        self.assertEqual(set(viewer.RUNNER_TOOLS), {
            "list_connected_devices", "get_device_contract", "list_device_capabilities", "simulate_invocation",
            "get_audit_trail", "list_input_rules", "get_rule_schema", "list_adapters"})

    def test_live_and_tools_need_login(self):
        for p in ("/api/live", "/api/tools"):
            self.assertEqual(self.c.get(p).status_code, 401)
        self.assertEqual(self.c.get("/api/live", headers=self.h).json()["zone"]["state"], "CLEAR")
        names = [t["name"] for t in self.c.get("/api/tools", headers=self.h).json()["tools"]]
        self.assertIn("simulate_invocation", names)
        self.assertNotIn("invoke_direct", names)

    def test_call_needs_login_and_csrf_header(self):
        self.assertEqual(self.call({"tool": "list_adapters"}, headers={"Content-Type": "application/json"}).status_code, 401)
        no_xrw = {**self.h, "Content-Type": "application/json"}
        self.assertEqual(self.call({"tool": "list_adapters"}, headers=no_xrw).status_code, 403)
        form = {**self.h, "X-Requested-With": "console", "Content-Type": "text/plain"}
        self.assertEqual(self.call({"tool": "list_adapters"}, headers=form).status_code, 403)
        self.assertEqual(self.guard_calls, [])

    def test_dangerous_or_unknown_tools_are_refused_before_the_guard(self):
        for tool in ("invoke_direct", "connect_device", "scan", "pull_telemetry", "rulebook_propose",
                     "disconnect_device", "stop_running_rule", "", None, 5):
            self.assertEqual(self.call({"tool": tool, "arguments": {}}).status_code, 422, tool)
        self.assertEqual(self.guard_calls, [])

    def test_arguments_are_validated(self):
        bad = [
            {"tool": "simulate_invocation", "arguments": {"invocation": "press_cell.usb_serial.press_set:30; rm"}},
            {"tool": "simulate_invocation", "arguments": {"invocation": "../../etc"}},
            {"tool": "simulate_invocation", "arguments": {}},
            {"tool": "simulate_invocation", "arguments": {"invocation": "a.b.c", "approval": "digest"}},
            {"tool": "get_device_contract", "arguments": {"device_id": "x y"}},
            {"tool": "list_adapters", "arguments": {"x": "1"}},
            {"tool": "get_audit_trail", "arguments": {"correlation_id": "a b"}},
        ]
        for b in bad:
            self.assertEqual(self.call(b).status_code, 422, b)
        self.assertEqual(self.guard_calls, [])

    def test_good_calls_reach_the_guard(self):
        r = self.call({"tool": "simulate_invocation", "arguments": {"invocation": "press_cell.usb_serial.press_set:150"}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["result"]["would"], "refuse")
        self.assertEqual(self.guard_calls[-1], ("simulate_invocation", {"invocation": "press_cell.usb_serial.press_set:150"}))
        self.assertTrue(self.call({"tool": "list_adapters"}).json()["ok"])

    def test_guard_errors_are_reported_cleanly(self):
        r = self.call({"tool": "get_audit_trail", "arguments": {"correlation_id": "abc123"}})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["ok"])
        self.assertIn("unknown id", r.json()["error"])

    def test_bad_bodies(self):
        self.assertEqual(self.c.post("/api/call", headers=self.post_h, content="not json").status_code, 400)
        self.assertEqual(self.c.post("/api/call", headers=self.post_h, content="x" * 5000).status_code, 413)
        self.assertEqual(self.call(["list"]).status_code, 422)

    def test_other_posts_stay_forbidden(self):
        for p in ("/", "/api/events", "/api/live", "/api/tools", "/rulebook/approve"):
            self.assertEqual(self.c.post(p, headers=self.post_h, content="{}").status_code, 405, p)

    def test_live_without_telemetry_is_503(self):
        c = TestClient(viewer.build_app(TOKEN, lambda p: {}))
        self.assertEqual(c.get("/api/live", headers=self.h).status_code, 503)
        self.assertEqual(c.post("/api/call", headers=self.post_h, content="{}").status_code, 503)


if __name__ == "__main__":
    unittest.main()
