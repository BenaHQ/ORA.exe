import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from lumen import browser as browser_mod
from lumen import browser_policy, chat, config, db, main, native_engine, rag, skills, tools, workspace

SUBMIT = {"n": 3, "tag": "button", "type": "submit", "label": "Invia ordine", "href": "", "submit": True,
          "form": True, "sensitive": False}
LINK = {"n": 4, "tag": "a", "type": "", "label": "Notizie", "href": "https://blocked.example.org/a", "submit": False,
        "form": False, "sensitive": False}
SNAP = {"title": "Pagina", "url": "https://example.com/", "elements": "[3] button", "text": "Ciao"}


class BrowserPolicy(unittest.TestCase):
    CFG = {"sites": {"default": "allow", "exceptions": {"blocked.example.org": "block", "ask.example.org": "ask"}},
           "actions": "ask", "downloads": "ask", "unlabelled_clicks": "ask", "history": "never", "scripts": "ask"}

    def test_private_and_non_http_targets_are_refused(self):
        for url in ("http://127.0.0.1:8890", "http://localhost/", "file:///C:/Windows/win.ini", "about:config",
                    "http://192.168.1.1/", "javascript:alert(1)"):
            self.assertEqual(browser_policy.evaluate("browser_open", {"url": url}, cfg=self.CFG)[0], "deny", url)

    def test_site_exceptions_most_specific_wins(self):
        self.assertEqual(browser_policy.evaluate("browser_open", {"url": "https://news.blocked.example.org"}, cfg=self.CFG)[0], "deny")
        self.assertEqual(browser_policy.evaluate("browser_open", {"url": "ask.example.org"}, cfg=self.CFG)[0], "ask")
        self.assertEqual(browser_policy.evaluate("browser_open", {"url": "https://example.com"}, cfg=self.CFG)[0], "allow")
        self.assertEqual(browser_policy.evaluate("browser_click", {"ref": 4}, LINK, cfg=self.CFG)[0], "deny")

    def test_sensitive_actions_and_full_mode(self):
        self.assertEqual(browser_policy.evaluate("browser_click", {"ref": 3}, SUBMIT, cfg=self.CFG)[0], "ask")
        self.assertEqual(browser_policy.evaluate("browser_click", {"ref": 3}, SUBMIT, "full", self.CFG)[0], "allow")
        self.assertEqual(browser_policy.evaluate("browser_type", {"ref": 1, "text": "x", "submit": True}, cfg=self.CFG)[0], "ask")
        # Gli script chiedono sempre, anche con accesso completo; la cronologia "never" resta negata.
        self.assertEqual(browser_policy.evaluate("browser_run_script", {"code": "1"}, None, "full", self.CFG)[0], "ask")
        self.assertEqual(browser_policy.evaluate("browser_history", {}, None, "full", self.CFG)[0], "deny")
        self.assertEqual(browser_policy.evaluate("browser_type", {"ref": 1, "text": "x"}, {"sensitive": True}, "full", self.CFG)[0], "deny")

    def test_clean_patch_validates(self):
        out = browser_policy.clean_patch({"sites": {"default": "ask", "exceptions": {"https://www.Esempio.it/x": "block"}}})
        self.assertEqual(out["sites"]["exceptions"], {"esempio.it": "block"})
        with self.assertRaises(ValueError):
            browser_policy.clean_patch({"downloads": "forse"})


class BotChecks(unittest.TestCase):
    def test_challenge_pages_are_recognised(self):
        from lumen import web_tools
        page = lambda status, body: web_tools.Download(status, "text/html", body)
        self.assertTrue(web_tools.bot_check(page(403, b"<title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/x'>")))
        self.assertTrue(web_tools.bot_check(page(429, b"<html>Our systems have detected unusual traffic</html>")))
        self.assertTrue(web_tools.bot_check(page(200, b"<form id='challenge-form' action='/cdn-cgi/l/chk_jschl?__cf_chl_tk=1'>")))
        # Un modulo di contatto con reCAPTCHA in una pagina normale non e' una verifica.
        self.assertFalse(web_tools.bot_check(page(200, b"<html><div class='g-recaptcha'></div>Contatti</html>")))
        self.assertFalse(web_tools.bot_check(page(404, b"<html>Not found</html>")))


class BrowserChat(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", data / "test.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", data / "settings.json"))
        self.enterContext(patch.object(tools, "DATA_DIR", data))
        self.enterContext(patch.object(skills, "SKILLS_DIR", data / "skills"))
        self.enterContext(patch.object(rag, "UPLOADS_DIR", data / "uploads"))
        skills.SKILLS_DIR.mkdir()
        db.init()
        workspace.init()
        self.addCleanup(self.close_db)
        self.cid = (await main.create_chat({}))["id"]
        # Motore Playwright con una pagina finta aperta: il bersaglio si fissa alla richiesta e si ricontrolla
        self.engine = browser_mod.legacy_browser
        self.page = MagicMock()
        self.page.is_closed.return_value = False
        self.page.evaluate = AsyncMock(return_value={"tag": "button", "disabled": False})
        self.enterContext(patch.object(self.engine, "refs", {3: SUBMIT, 4: LINK}))
        self.enterContext(patch.object(self.engine, "page", self.page))
        self.enterContext(patch.object(self.engine, "_ensure", AsyncMock(return_value=self.page)))

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    def stream(self, name, args):
        async def fake(payload, run):
            if payload["messages"][-1]["role"] != "tool" and not any(m["role"] == "tool" for m in payload["messages"]):
                yield {"choices": [{"delta": {"tool_calls": [
                    {"id": "call_1", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
            else:
                yield {"choices": [{"delta": {"content": "Fatto."}}]}
        return fake

    async def run_tool(self, name, args, mode="auto", on_approval=None):
        events = []
        with patch.object(chat, "stream_local", self.stream(name, args)), \
             patch.object(chat.manager, "state", {"status": "ready"}):
            async for ev in chat.run_turn(self.cid, "vai", [], {"model": "local", "tools": ["browser"], "permission_mode": mode}):
                events.append(ev)
                if ev["type"] == "approval" and on_approval:
                    on_approval(ev)
        tool = [m for m in chat.history(self.cid) if m["role"] == "tool"][-1]
        return events, tool

    async def test_local_address_is_refused_without_opening(self):
        with patch.object(self.engine, "open", AsyncMock(return_value=SNAP)) as opened:
            _, tool = await self.run_tool("browser_open", {"url": "http://127.0.0.1:8890/api/settings"}, mode="full")
        opened.assert_not_awaited()
        self.assertEqual(tool["meta"]["status"], "denied")
        self.assertIn("localhost", tool["content"])

    async def test_submit_click_asks_in_panel_once(self):
        seen = []

        def allow(ev):
            seen.append(ev)
            self.assertFalse(chat.resolve_approval(self.cid, ev["id"], "always"))  # niente "consenti sempre"
            self.assertTrue(chat.resolve_approval(self.cid, ev["id"], "allow"))
        with patch.object(self.engine, "click", AsyncMock(return_value=SNAP)) as clicked:
            _, tool = await self.run_tool("browser_click", {"ref": 3}, on_approval=allow)
        clicked.assert_awaited_once()
        self.assertEqual(clicked.await_args.args[0], 3)
        self.assertEqual(clicked.await_args.kwargs["target"]["ref"], 3)  # il bersaglio fissato alla richiesta
        self.assertEqual(seen[0]["surface"], "browser")
        self.assertTrue(seen[0]["single_use"])
        self.assertIn("Invia ordine", seen[0]["reason"])
        self.assertEqual(tool["meta"]["status"], "ok")

    async def test_browser_approval_expires(self):
        with patch.object(chat, "BROWSER_APPROVAL_TIMEOUT", 0.05), \
             patch.object(self.engine, "click", AsyncMock(return_value=SNAP)) as clicked:
            events, tool = await self.run_tool("browser_click", {"ref": 3})
        clicked.assert_not_awaited()
        closed = [e for e in events if e["type"] == "approval_closed"]
        self.assertEqual(closed[0].get("reason"), "timeout")
        self.assertEqual(tool["meta"]["status"], "denied")
        self.assertIn("scaduta", tool["content"])

    async def test_full_mode_still_asks_for_scripts(self):
        asked = []

        def deny(ev):
            asked.append(ev)
            chat.resolve_approval(self.cid, ev["id"], "deny")
        with patch.object(self.engine, "run_script", AsyncMock(return_value="1")) as ran:
            _, tool = await self.run_tool("browser_run_script", {"code": "return 1"}, mode="full", on_approval=deny)
        ran.assert_not_awaited()
        self.assertEqual(len(asked), 1)
        self.assertEqual(tool["meta"]["status"], "denied")

    async def test_screenshot_reaches_vision_models_only(self):
        shot = {**SNAP, "image": "data:image/jpeg;base64,/9j/AAAA"}
        with patch.object(self.engine, "screenshot", AsyncMock(return_value=shot)):
            _, tool = await self.run_tool("browser_screenshot", {})
        self.assertEqual(tool["meta"]["images"], [shot["image"]])
        self.assertNotIn("base64", tool["content"])
        msgs = chat.history(self.cid)
        with_vision = chat.to_openai(msgs, vision=True)
        images = [p for m in with_vision if m["role"] == "user" and isinstance(m["content"], list)
                  for p in m["content"] if p["type"] == "image_url"]
        self.assertEqual([p["image_url"]["url"] for p in images], [shot["image"]])
        roles = [m["role"] for m in with_vision]
        self.assertEqual(roles[roles.index("tool") + 1], "user")
        without = chat.to_openai(msgs, vision=False)
        self.assertFalse(any(isinstance(m["content"], list) for m in without))

    async def test_settings_hide_tools_and_endpoint_replaces_exceptions(self):
        config.save_settings({"browser": {"history": "never", "scripts": "never"}})
        names = {s["function"]["name"] for s in tools.available_specs(["browser"], "full")}
        self.assertNotIn("browser_history", names)
        self.assertNotIn("browser_run_script", names)
        self.assertIn("browser_screenshot", names)
        await main.browser_settings_put({"sites": {"default": "allow", "exceptions": {"a.it": "block", "b.it": "ask"}}})
        saved = await main.browser_settings_put({"sites": {"default": "allow", "exceptions": {"b.it": "ask"}}})
        self.assertEqual(saved["sites"]["exceptions"], {"b.it": "ask"})


@unittest.skipUnless(browser_mod.Browser().executable(), "Chrome o Edge non installato")
class RealBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_screencast_and_local_block(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.enterContext(patch.object(browser_mod, "DATA_DIR", data))
        (data / "browser").mkdir()
        b = browser_mod.Browser()
        try:
            page = await b._ensure()
            q = b.subscribe()
            await page.set_content("<h1>Lumen</h1><form><input name='q'><button>Cerca</button></form>"
                                   "<input type='password' name='pw'>")
            frame = None
            for _ in range(50):
                ev = await asyncio.wait_for(q.get(), timeout=5)
                if ev["type"] == "frame":
                    frame = ev
                    break
            self.assertTrue(frame and frame["data"])
            snap = await b._snapshot(page)
            pw = next(m for m in b.refs.values() if m["sensitive"])
            self.assertIn("password", snap["elements"])
            with self.assertRaises(PermissionError):
                await b.type(pw["n"], "segreto")
            # Anche una navigazione avviata dalla pagina verso localhost viene bloccata.
            with self.assertRaises(Exception):
                await page.goto("http://127.0.0.1:9/", timeout=5000)
            self.assertIn("localhost", b.blocked or "")
            with self.assertRaises(PermissionError):
                await b.open("file:///C:/Windows/win.ini")
        finally:
            await b.close()
            if b._pw:
                await b._pw.stop()


if __name__ == "__main__":
    unittest.main()


class BrowserTargetBinding(BrowserChat):
    """Fase 2: approvazione e azione valgono solo per il bersaglio fissato alla richiesta."""

    async def decays_while_pending(self, change):
        acted = []

        def meanwhile(ev):
            change()  # l'utente non risponde: nel frattempo qualcosa cambia
        with patch.object(self.page, "locator", MagicMock(side_effect=lambda *a: acted.append(a))):
            events, tool = await self.run_tool("browser_click", {"ref": 3}, on_approval=meanwhile)
        closed = [e for e in events if e["type"] == "approval_closed"]
        self.assertEqual(closed[0].get("reason"), "decaduta")
        self.assertEqual(tool["meta"]["status"], "denied")
        self.assertIn("Nessun input", tool["content"])
        self.assertEqual(acted, [])  # nessun clic inviato alla pagina
        return closed[0]["detail"]

    async def test_pending_click_decays_when_the_page_changes(self):
        detail = await self.decays_while_pending(lambda: setattr(self.engine, "_navs", self.engine._navs + 1))
        self.assertIn("pagina", detail)

    async def test_pending_click_decays_after_user_input(self):
        detail = await self.decays_while_pending(lambda: setattr(self.engine, "_inputs", self.engine._inputs + 1))
        self.assertIn("usato la pagina", detail)

    async def test_pending_click_decays_when_the_element_is_replaced(self):
        detail = await self.decays_while_pending(lambda: setattr(self.page, "evaluate", AsyncMock(return_value=None)))
        self.assertIn("non c'è più", detail)

    async def test_stop_while_pending_sends_nothing(self):
        gen = self.engine.gen
        with patch.object(self.page, "locator", MagicMock()) as loc, \
             patch.object(chat, "stream_local", self.stream("browser_click", {"ref": 3})), \
             patch.object(chat.manager, "state", {"status": "ready"}):
            async for ev in chat.run_turn(self.cid, "vai", [], {"model": "local", "tools": ["browser"], "permission_mode": "auto"}):
                if ev["type"] == "approval":
                    chat.stop(self.cid)
        loc.assert_not_called()
        self.assertEqual(self.engine.gen, gen + 1)  # anche un'azione già partita non invia più input

    async def test_change_between_approval_and_action_sends_nothing(self):
        def allow_then_navigate(ev):
            self.assertTrue(chat.resolve_approval(self.cid, ev["id"], "allow"))
            self.engine._navs += 1  # la pagina cambia subito dopo il consenso, prima dell'esecuzione
        with patch.object(self.page, "locator", MagicMock()) as loc:
            _, tool = await self.run_tool("browser_click", {"ref": 3}, on_approval=allow_then_navigate)
        loc.assert_not_called()
        self.assertEqual(tool["meta"]["status"], "denied")
        self.assertIn("Nessun input", tool["content"])

    async def test_unknown_reference_is_refused_before_asking(self):
        events, tool = await self.run_tool("browser_click", {"ref": 99})
        self.assertFalse([e for e in events if e["type"] == "approval"])
        self.assertEqual(tool["meta"]["status"], "denied")
        self.assertIn("browser_snapshot", tool["content"])


class FakeLink:
    """Canale della shell finto: scheda mostrata, documento e risposte dei controlli nel mondo isolato."""

    def __init__(self):
        self.connected = True
        self.shown, self.loader, self.check = "a", "doc1", {"ok": True, "x": 10, "y": 20}
        self.sent = []

    async def request(self, cmd, args=None, timeout=20):
        return {"shown": self.shown, "tabs": ["a", "b"]} if cmd == "tabs" else None

    async def cdp(self, tab, method, params=None, timeout=20):
        self.sent.append(method)
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "f", "loaderId": self.loader}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            expr = params["expression"]
            if "L.snap !== t.snapshot" in expr:
                return {"result": {"value": self.check}}
            return {"result": {"value": {"inputs": 0, "ready": "complete", "href": "https://x/"}}}
        return {}


class NativeTarget(unittest.IsolatedAsyncioTestCase):
    """Motore nativo: un'azione con il bersaglio non più valido non invia nessun Input.dispatch."""

    async def asyncSetUp(self):
        self.link = FakeLink()
        self.enterContext(patch.object(native_engine, "link", self.link))
        self.engine = native_engine.NativeEngine()
        self.engine.last = {"tab": "a", "doc": "doc1", "snapshot": 1, "inputs": 0,
                            "refs": {3: {**SUBMIT, "fp": "BUTTON|submit"}}}

    async def bound(self):
        return await self.engine.bind_target("browser_click", {"ref": 3})

    async def assert_no_input(self, target, words):
        with self.assertRaises(browser_policy.TargetGone) as gone:
            await self.engine.click(3, target=target)
        self.assertIn(words, str(gone.exception))
        self.assertFalse([m for m in self.link.sent if m.startswith("Input.")])

    async def test_switching_tab_voids_the_action(self):
        t = await self.bound()
        self.link.shown = "b"
        await self.assert_no_input(t, "scheda")

    async def test_new_document_voids_the_action(self):
        t = await self.bound()
        self.link.loader = "doc2"
        await self.assert_no_input(t, "pagina è cambiata")

    async def test_covered_or_changed_element_voids_the_action(self):
        t = await self.bound()
        self.link.check = {"why": "l'elemento è coperto da un altro"}
        await self.assert_no_input(t, "coperto")

    async def test_stop_voids_the_action(self):
        t = await self.bound()
        self.engine.cancel()
        await self.assert_no_input(t, "interrotta")

    async def test_valid_target_clicks_at_the_checked_position(self):
        t = await self.bound()
        with patch.object(self.engine, "_after", AsyncMock(return_value=SNAP)):
            await self.engine.click(3, target=t)
        self.assertEqual([m for m in self.link.sent if m.startswith("Input.")], ["Input.dispatchMouseEvent"] * 3)
