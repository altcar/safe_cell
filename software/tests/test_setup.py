import base64
import importlib.util
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("setup_script", ROOT / "scripts" / "setup.py")
setup = importlib.util.module_from_spec(spec)
sys.modules["setup_script"] = setup
spec.loader.exec_module(setup)


def jwt(claims):
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{b({'alg': 'RS256'})}.{b(claims)}.sig"


NOW = 1_000_000.0


class Token(unittest.TestCase):
    def test_good_token(self):
        i = setup.token_info(jwt({"sub": "team1", "scope": "read connect", "exp": NOW + 5 * 3600}), now=NOW)
        self.assertTrue(i["ok"])
        self.assertEqual((i["sub"], i["scopes"]), ("team1", ["read", "connect"]))
        self.assertAlmostEqual(i["hours_left"], 5.0)

    def test_expired_token_is_refused_with_a_reason(self):
        i = setup.token_info(jwt({"sub": "t", "scope": "read", "exp": NOW - 10}), now=NOW)
        self.assertFalse(i["ok"])
        self.assertIn("expired", i["why"])

    def test_missing_read_scope_is_refused(self):
        self.assertFalse(setup.token_info(jwt({"sub": "t", "scope": "connect", "exp": NOW + 99999}), now=NOW)["ok"])

    def test_garbage_is_refused_and_never_echoed(self):
        for bad in ("", "abc", "a.b", "a.b.c", "x.!!!.z", jwt([1, 2]).replace("sig", "s"), "   "):
            i = setup.token_info(bad, now=NOW)
            self.assertFalse(i["ok"], bad)
            self.assertNotIn(bad.strip() or "\0", i["why"])

    def test_token_without_exp_is_accepted_but_has_no_hours(self):
        i = setup.token_info(jwt({"sub": "t", "scope": "read"}), now=NOW)
        self.assertTrue(i["ok"])
        self.assertIsNone(i["hours_left"])


class Ollama(unittest.TestCase):
    TAGS = {"models": [{"name": "qwen3.5:35b"}, {"name": "llama3.2:3b"}, {"bad": 1}, "junk"]}

    def test_exact_and_untagged_matches(self):
        self.assertTrue(setup.model_available(self.TAGS, "qwen3.5:35b")[0])
        self.assertTrue(setup.model_available(self.TAGS, "qwen3.5")[0])
        self.assertFalse(setup.model_available(self.TAGS, "qwen3.5:9b")[0])
        self.assertFalse(setup.model_available(self.TAGS, "qwen")[0])          # a prefix of the NAME is not a match

    def test_odd_answers(self):
        for bad in (None, [], "x", {"models": None}, {}):
            self.assertEqual(setup.model_available(bad, "qwen3.5:35b")[0], False)


class Ports(unittest.TestCase):
    def test_port_detection(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0)); s.listen(1)
        port = s.getsockname()[1]
        self.addCleanup(s.close)
        self.assertTrue(setup.port_in_use(port))
        s2 = socket.socket(); s2.bind(("127.0.0.1", 0)); free = s2.getsockname()[1]; s2.close()
        self.assertFalse(setup.port_in_use(free))


class Env(unittest.TestCase):
    def test_read_env_ignores_comments_and_blank(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text("# c\nA=1  # trailing\n\nB = two\nbroken line\nURL=http://x:1/y\n")
            self.assertEqual(setup.read_env(p), {"A": "1", "B": "two", "URL": "http://x:1/y"})
        self.assertEqual(setup.read_env(Path("/nonexistent/.env")), {})

    def test_real_environment_beats_the_file(self):
        with mock.patch.dict(os.environ, {"X_TEST_KEY": "from-env"}):
            self.assertEqual(setup.effective({"X_TEST_KEY": "from-file"}, "X_TEST_KEY", "d"), "from-env")
        self.assertEqual(setup.effective({"K": "file"}, "K", "d"), "file")
        self.assertEqual(setup.effective({}, "K", "d"), "d")


class Init(unittest.TestCase):
    """init writes only inside the folders we point it at, keeps what exists, and refuses bad tokens."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        (t / "scripts").mkdir()
        (t / "scripts" / "make_secrets.py").write_text((ROOT / "scripts" / "make_secrets.py").read_text())
        (t / ".env.example").write_text("OLLAMA_URL=http://host.docker.internal:11434\nOLLAMA_MODEL=qwen3.5:35b\nOTHER=1\n")
        self.patches = [mock.patch.object(setup, "ROOT", t), mock.patch.object(setup, "SECRETS", t / "secrets"),
                        mock.patch.object(setup, "ENV_FILE", t / ".env"), mock.patch.object(setup, "ENV_EXAMPLE", t / ".env.example")]
        for p in self.patches:
            p.start(); self.addCleanup(p.stop)
        self.t = t

    def args(self, **kw):
        base = dict(token_file=None, replace_token=False, non_interactive=True, model=None, ollama_url=None)
        base.update(kw)
        return type("A", (), base)()

    def good_token(self, hours=10):
        f = self.t / "tok.txt"
        f.write_text(jwt({"sub": "team9", "scope": "read connect", "exp": time_now() + hours * 3600}))
        return str(f)

    def test_full_init_then_idempotent(self):
        self.assertEqual(setup.cmd_init(self.args(token_file=self.good_token(), model="qwen3.5:9b")), 0)
        for name in setup.REQUIRED_SECRETS:
            self.assertTrue((self.t / "secrets" / name).read_text().strip(), name)
        env = (self.t / ".env").read_text()
        self.assertIn("OLLAMA_MODEL=qwen3.5:9b", env)
        self.assertIn("OTHER=1", env)
        self.assertEqual(json.loads((self.t / "secrets" / "guard_clients").read_text()).keys() >= {"console", "backend-qwen"}, True)
        before = {n: (self.t / "secrets" / n).read_text() for n in setup.REQUIRED_SECRETS}
        (self.t / ".env").write_text("OLLAMA_MODEL=mine\n")
        self.assertEqual(setup.cmd_init(self.args()), 0)                     # second run
        self.assertEqual({n: (self.t / "secrets" / n).read_text() for n in setup.REQUIRED_SECRETS}, before)   # keys kept
        self.assertEqual((self.t / ".env").read_text(), "OLLAMA_MODEL=mine\n")                                  # settings kept

    def test_expired_token_is_refused_and_not_saved(self):
        self.assertEqual(setup.cmd_init(self.args(token_file=self.good_token(hours=-1))), 1)
        p = self.t / "secrets" / "mdp_token"
        self.assertFalse(p.exists() and p.read_text().strip())

    def test_garbage_token_is_refused(self):
        f = self.t / "bad.txt"; f.write_text("not-a-token")
        self.assertEqual(setup.cmd_init(self.args(token_file=str(f))), 1)

    def test_init_survives_a_missing_env_example(self):
        (self.t / ".env.example").unlink()
        self.assertEqual(setup.cmd_init(self.args(model="qwen3.5:9b")), 0)
        env = (self.t / ".env").read_text()
        self.assertIn("OLLAMA_MODEL=qwen3.5:9b", env)
        self.assertIn("CHAT_URL=http://backend-qwen:8000/api/chat", env)

    def test_defaults_match_the_example_file(self):
        shipped = setup.read_env(ROOT / ".env.example")
        built_in = {k: v for k, v in (l.split("=", 1) for l in setup.ENV_DEFAULTS.splitlines() if "=" in l and not l.startswith("#"))}
        for key, val in built_in.items():
            self.assertEqual(setup.read_env(ROOT / ".env.example").get(key), val, key)
        self.assertTrue(shipped)

    def test_no_token_still_creates_everything_else(self):
        self.assertEqual(setup.cmd_init(self.args()), 0)
        self.assertTrue((self.t / "secrets" / "guard_clients").exists())

    def test_secrets_folder_is_private(self):
        setup.cmd_init(self.args(token_file=self.good_token()))
        if os.name == "posix":
            self.assertEqual(oct((self.t / "secrets").stat().st_mode & 0o777), "0o700")


class Containers(unittest.TestCase):
    def test_unhealthy_is_never_reported_as_ok(self):
        c = setup.classify_container
        self.assertEqual(c("running healthy"), "ok")
        self.assertEqual(c("running"), "ok")                    # no health check defined
        self.assertEqual(c("running unhealthy"), "bad")         # the word 'unhealthy' ends with 'healthy'
        self.assertEqual(c("running starting"), "bad")
        self.assertEqual(c("exited unhealthy"), "stopped")
        self.assertEqual(c("exited"), "stopped")
        self.assertEqual(c("created"), "stopped")
        self.assertEqual(c(""), "stopped")


class ClaudeKey(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(setup, "SECRETS", Path(self.tmp.name))
        p.start(); self.addCleanup(p.stop)
        self.claude = {"CHAT_URL": "http://backend-claude:8000/api/chat"}

    def test_not_needed_for_qwen(self):
        self.assertEqual(setup.check_claude_key({"CHAT_URL": "http://backend-qwen:8000/api/chat"})[0], setup.INFO)
        self.assertEqual(setup.check_claude_key({})[0], setup.INFO)

    def test_empty_missing_odd_and_good_keys(self):
        self.assertEqual(setup.check_claude_key(self.claude)[0], setup.FAIL)                 # no file
        (Path(self.tmp.name) / "anthropic_key").write_text("")
        self.assertEqual(setup.check_claude_key(self.claude)[0], setup.FAIL)                 # empty
        (Path(self.tmp.name) / "anthropic_key").write_text("hello\n")
        self.assertEqual(setup.check_claude_key(self.claude)[0], setup.WARN)                 # wrong shape
        (Path(self.tmp.name) / "anthropic_key").write_text("sk-ant-abc123\n")
        status, msg, _ = setup.check_claude_key(self.claude)
        self.assertEqual(status, setup.OK)
        self.assertNotIn("abc123", msg)                                                      # never echoed


def time_now():
    import time
    return time.time()


if __name__ == "__main__":
    unittest.main()
