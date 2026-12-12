import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from lumen import app_identity, browser, browser_policy, main


class Identity(unittest.TestCase):
    def test_proof_without_sending_token(self):
        nonce = "ab" * 16
        reply = TestClient(main.app).get(f"/api/app/identity?nonce={nonce}").json()
        self.assertEqual(reply["pid"], os.getpid())
        self.assertEqual(reply["proof"], app_identity.sign("identity", nonce))
        self.assertNotIn(app_identity._token, json.dumps(reply))
        self.assertEqual(TestClient(main.app).get("/api/app/identity?nonce=xyz").status_code, 400)

    def test_shutdown_needs_fresh_signed_nonce(self):
        client = TestClient(main.app)
        nonce = client.get("/api/app/shutdown-nonce").json()["nonce"]
        self.assertEqual(client.post("/api/app/shutdown", json={"nonce": nonce, "proof": "0" * 64}).status_code, 403)
        # il nonce vale una volta sola, anche dopo un tentativo sbagliato
        good = app_identity.sign("shutdown", nonce)
        self.assertEqual(client.post("/api/app/shutdown", json={"nonce": nonce, "proof": good}).status_code, 403)
        nonce = client.get("/api/app/shutdown-nonce").json()["nonce"]

        class Srv:
            should_exit = False
        # AppStatus.should_exit è globale: va ripristinato o chiude gli stream SSE degli altri test
        with patch.object(main, "_server", Srv()), patch.object(main.AppStatus, "should_exit", False):
            ok = client.post("/api/app/shutdown", json={"nonce": nonce, "proof": app_identity.sign("shutdown", nonce)})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(main._server.should_exit)

    def test_run_file_removed_only_by_owner(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "backend.json"
            app_identity.write_run_file(9123, path)
            data = json.loads(path.read_text())
            self.assertEqual((data["pid"], data["port"]), (os.getpid(), 9123))
            path.write_text(json.dumps({**data, "pid": 1}))
            app_identity.remove_run_file(path)
            self.assertTrue(path.exists())

    def test_port_override(self):
        self.assertEqual(main._port(["x", "--port", "9555"]), 9555)
        with patch.dict(os.environ, {"LUMEN_PORT": "9556"}):
            self.assertEqual(main._port(["x"]), 9556)


class TestOrigin(unittest.TestCase):
    def test_only_exact_origin(self):
        with patch.object(browser_policy, "TEST_ORIGIN", "http://127.0.0.1:8765"):
            self.assertIsNone(browser_policy.navigable("http://127.0.0.1:8765/challenge-form.html"))
            self.assertIsNotNone(browser_policy.navigable("http://127.0.0.1:8890/api/settings"))
            self.assertIsNotNone(browser_policy.navigable("http://localhost:8765/"))
            self.assertIsNotNone(browser_policy.navigable("https://127.0.0.1:8765/"))
        self.assertIsNotNone(browser_policy.navigable("http://127.0.0.1:8765/"))


class ChallengeConfirmation(unittest.TestCase):
    def setUp(self):
        self.b = browser.Browser()
        self.events = []
        self.b._emit = self.events.append

    def states(self):
        return [e["state"] for e in self.events]

    def test_alarm_needs_two_readings_calm_is_immediate(self):
        self.b._observe_challenge({"state": "blocking"})
        self.assertEqual(self.states(), [])
        self.b._observe_challenge({"state": "widget"})   # si è risolto da solo: nessun avviso
        self.assertEqual(self.states(), ["widget"])
        self.b._observe_challenge({"state": "blocking"})
        self.b._observe_challenge({"state": "blocking"})
        self.assertEqual(self.states(), ["widget", "blocking"])
        self.b._observe_challenge({"state": "none"})
        self.assertEqual(self.states(), ["widget", "blocking", "none"])


if __name__ == "__main__":
    unittest.main()
