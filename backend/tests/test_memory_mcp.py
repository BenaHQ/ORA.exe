import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

BACKEND = Path(__file__).resolve().parent.parent


class MemoryServer(unittest.IsolatedAsyncioTestCase):
    async def test_cli_server_reads_and_writes_the_same_files(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        note = data / "memory" / "topics" / "hardware.md"
        note.parent.mkdir(parents=True)
        note.write_text('---\nname: "hardware"\ndescription: "PC"\n---\n\n- RTX 4070 Super\n', encoding="utf-8")
        env = {**os.environ, "LUMEN_DATA": str(data), "PYTHONPATH": str(BACKEND), "PYTHONIOENCODING": "utf-8"}

        async def tools(read_only: bool):
            args = ["-m", "lumen.memory_mcp"] + (["--read-only"] if read_only else [])
            params = StdioServerParameters(command=sys.executable, args=args, env=env, cwd=str(data))
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                names = sorted(t.name for t in (await session.list_tools()).tools)
                text = (await session.call_tool("memory_read", {"path": "topics/hardware.md"})).content[0].text
                written = None
                if not read_only:
                    written = (await session.call_tool("memory_append", {"path": "topics/hardware.md",
                                                                         "text": "- 32 GB RAM"})).content[0].text
                return names, text, written

        names, text, _ = await tools(True)
        self.assertEqual(names, ["memory_guide", "memory_read", "memory_search"])
        self.assertIn("- RTX 4070 Super", text)
        names, _, written = await tools(False)
        self.assertIn("memory_write", names)
        self.assertIn("Aggiunto", written)
        self.assertIn("- RTX 4070 Super\n- 32 GB RAM", note.read_text(encoding="utf-8"))
        self.assertTrue(any((data / "memory" / ".history" / "topics" / "hardware.md").iterdir()))


if __name__ == "__main__":
    unittest.main()
