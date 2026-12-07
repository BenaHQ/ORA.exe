import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

from lumen import terminal


@unittest.skipUnless(sys.platform == "win32", "terminale PowerShell solo su Windows")
class TerminalSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def run_command(self, session, command, timeout=30):
        start = session.seq
        session.start(command)
        lines = []
        async def collect():
            async for event in session.events(start):
                if event["type"] == "line":
                    lines.append(event)
                    if event["kind"] == "exit":
                        return
        await asyncio.wait_for(collect(), timeout)
        return lines

    async def test_output_exit_code_and_persistent_directory(self):
        session = terminal.Session(self.root)
        (self.root / "sotto").mkdir()
        lines = await self.run_command(session, "Write-Output 'ciao è'; cd sotto")
        self.assertEqual([l["kind"] for l in lines], ["command", "out", "exit"])
        self.assertEqual(lines[1]["text"], "ciao è")
        self.assertEqual(lines[-1]["text"], "0")
        self.assertEqual(session.cwd.resolve(), (self.root / "sotto").resolve())
        lines = await self.run_command(session, "(Get-Location).Path; cmd /c exit 3")
        self.assertTrue(lines[1]["text"].lower().endswith("sotto"))
        self.assertEqual(lines[-1]["text"], "3")
        self.assertFalse(session.running)

    async def test_errors_and_validation(self):
        session = terminal.Session(self.root)
        lines = await self.run_command(session, "Get-Item non-esiste-davvero")
        self.assertNotEqual(lines[-1]["text"], "0")
        with self.assertRaises(ValueError):
            session.start("   ")

    async def test_stop_kills_running_command(self):
        session = terminal.Session(self.root)
        session.start("Start-Sleep -Seconds 30")
        with self.assertRaises(RuntimeError):
            session.start("dir")
        await asyncio.sleep(1)
        self.assertTrue(await asyncio.to_thread(session.stop))
        for _ in range(100):
            if not session.running and any(l["kind"] == "exit" for l in session.lines):
                break
            await asyncio.sleep(0.1)
        self.assertFalse(session.running)
        session.clear()
        self.assertEqual([l["kind"] for l in session.lines], ["clear"])


if __name__ == "__main__":
    unittest.main()
