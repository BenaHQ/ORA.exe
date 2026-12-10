import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from lumen import config, db, main


class EnginePresets(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", data / "test.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", data / "settings.json"))
        db.init()
        self.addCleanup(self.close_db)

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    async def test_save_apply_rename_and_delete(self):
        base = "/api/presets/extensa-qwen4-nvfp4"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://t") as client:
            self.assertEqual((await client.post(f"{base}?engine=extensa", json={"name": " "})).status_code, 400)
            daily = (await client.post(f"{base}?engine=extensa", json={"name": "Uso quotidiano", "params": {"ctx": "32768"}})).json()
            long = (await client.post(f"{base}?engine=extensa", json={"name": "Documenti lunghi", "params": {"ctx": "131072"}})).json()
            dup = await client.post(f"{base}?engine=extensa", json={"name": "Uso quotidiano", "params": {}})
            self.assertEqual(dup.status_code, 409)
            other = (await client.get(f"{base}?engine=llamacpp")).json()
            self.assertEqual(other, [])

            applied = await client.post(f"{base}/{long['id']}/apply")
            self.assertEqual(applied.status_code, 200)
            saved = db.row("SELECT params FROM profiles WHERE model_id=? AND engine=?", ("extensa-qwen4-nvfp4", "extensa"))
            self.assertEqual(db.jloads(saved["params"]), {"ctx": "131072"})

            listed = (await client.get(f"{base}?engine=extensa")).json()
            self.assertEqual([p["name"] for p in listed][0], "Documenti lunghi")

            renamed = (await client.put(f"{base}/{daily['id']}", json={"name": "Chat veloci"})).json()
            self.assertEqual(renamed["name"], "Chat veloci")
            self.assertEqual(renamed["params"], {"ctx": "32768"})
            clash = await client.put(f"{base}/{daily['id']}", json={"name": "Documenti lunghi"})
            self.assertEqual(clash.status_code, 409)

            self.assertEqual((await client.delete(f"{base}/{daily['id']}")).status_code, 200)
            self.assertEqual((await client.delete(f"{base}/{daily['id']}")).status_code, 404)
            self.assertEqual(len((await client.get(f"{base}?engine=extensa")).json()), 1)


if __name__ == "__main__":
    unittest.main()
