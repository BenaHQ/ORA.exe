import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from lumen import chat, config, db, main, schedules, tools, turns, workspace


def local_ts(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").astimezone().timestamp()


class ScheduleMath(unittest.TestCase):
    def test_daily_picks_next_matching_weekday(self):
        rule = schedules.Schedule(kind="daily", time="09:30", days=[0, 2])  # lunedì e mercoledì
        monday = local_ts("2026-12-07 08:00")  # lunedì
        self.assertEqual(schedules.next_after(rule, monday), local_ts("2026-12-07 09:30"))
        self.assertEqual(schedules.next_after(rule, local_ts("2026-12-07 09:30")), local_ts("2026-12-09 09:30"))
        every_day = schedules.Schedule(kind="daily", time="09:30")
        self.assertEqual(schedules.next_after(every_day, local_ts("2026-12-07 10:00")), local_ts("2026-12-08 09:30"))

    def test_once_and_interval(self):
        once = schedules.Schedule(kind="once", at="2026-12-24T18:00")
        self.assertEqual(schedules.next_after(once, local_ts("2026-12-07 08:00")), local_ts("2026-12-24 18:00"))
        self.assertIsNone(schedules.next_after(once, local_ts("2026-12-25 08:00")))
        interval = schedules.Schedule(kind="interval", minutes=90)
        self.assertEqual(schedules.next_after(interval, 1000.0), 1000.0 + 5400)

    def test_rejects_incomplete_rules(self):
        for bad in ({"kind": "daily"}, {"kind": "once", "at": "domani"}, {"kind": "interval", "minutes": 1},
                    {"kind": "daily", "time": "25:00"}, {"kind": "daily", "time": "09:00", "days": [7]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                schedules.Schedule.model_validate(bad)


class ScheduledRuns(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", data / "test.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", data / "settings.json"))
        self.enterContext(patch.object(tools, "DATA_DIR", data))
        db.init()
        workspace.init()
        self.addCleanup(self.close_db)
        self.prompts = []

        async def fake_turn(cid, content, images, opts, attachments=None, *, reserved=None, plan_message_id=None):
            self.prompts.append((cid, content, opts))
            yield {"type": "token", "text": "ok"}

        self.enterContext(patch.object(chat, "run_turn", fake_turn))

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    async def settle(self):
        for task in [job.task for job in turns.JOBS.values() if job.task]:
            await asyncio.wait_for(task, timeout=3)

    async def test_api_create_run_now_and_history(self):
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://t") as client:
            refused = await client.post("/api/schedules", json={
                "name": "Rassegna", "prompt": "Riassumi le novità", "options": {"model": "local"},
                "schedule": {"kind": "daily", "time": "08:00"}})
            self.assertEqual(refused.status_code, 400)
            created = await client.post("/api/schedules", json={
                "name": "Rassegna", "prompt": "Riassumi le novità", "options": {"model": "cli:claude", "planning": True},
                "schedule": {"kind": "daily", "time": "08:00", "days": [0, 1, 2, 3, 4]}})
            self.assertEqual(created.status_code, 201, created.text)
            task = created.json()
            self.assertTrue(task["enabled"])
            self.assertNotIn("planning", task["options"])
            self.assertGreater(task["next_run"], db.now())

            run = await client.post(f"/api/schedules/{task['id']}/run")
            self.assertEqual(run.status_code, 202)
            await self.settle()
            cid = run.json()["chat_id"]
            self.assertEqual(self.prompts, [(cid, "Riassumi le novità", {"model": "cli:claude"})])
            listed = (await client.get("/api/schedules")).json()[0]
            self.assertEqual(listed["runs"][0]["chat_id"], cid)
            self.assertTrue(listed["runs"][0]["chat_title"].startswith("Rassegna · "))
            self.assertEqual(listed["runs"][0]["trigger"], "manual")
            chat_row = (await client.get(f"/api/chats/{cid}")).json()["chat"]
            self.assertEqual(chat_row["meta"]["scheduled_task"]["id"], task["id"])

            paused = await client.put(f"/api/schedules/{task['id']}", json={"enabled": False})
            self.assertIsNone(paused.json()["next_run"])
            self.assertEqual((await client.delete(f"/api/schedules/{task['id']}")).status_code, 200)
            self.assertEqual((await client.get("/api/schedules")).json(), [])

    async def test_due_tasks_fire_once_and_reschedule(self):
        later = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        once = schedules.create(schedules.TaskIn(
            name="Promemoria", prompt="Ricordami la riunione", options={"model": "cli:codex"},
            schedule=schedules.Schedule(kind="once", at=later)))
        repeating = schedules.create(schedules.TaskIn(
            name="Controllo", prompt="Controlla i log", options={"model": "cli:codex"},
            schedule=schedules.Schedule(kind="interval", minutes=30)))
        # l'app era chiusa: entrambe sono scadute da ore
        db.execute("UPDATE scheduled_tasks SET next_run=?", (db.now() - 7200,))
        fired = schedules.run_due()
        await self.settle()
        self.assertCountEqual(fired, [once["id"], repeating["id"]])
        self.assertEqual(len(self.prompts), 2)
        self.assertFalse(schedules.get(once["id"])["enabled"])
        again = schedules.get(repeating["id"])
        self.assertAlmostEqual(again["next_run"], db.now() + 1800, delta=5)
        self.assertEqual(again["runs"][0]["trigger"], "missed")
        self.assertEqual(schedules.run_due(), [])

    async def test_busy_failure_is_recorded(self):
        task = schedules.create(schedules.TaskIn(
            name="Errore", prompt="x", options={"model": "cli:codex"},
            schedule=schedules.Schedule(kind="interval", minutes=60)))
        with patch.object(turns, "submit", side_effect=ValueError("Modello non disponibile")):
            with self.assertRaises(ValueError):
                schedules.fire(task["id"])
        run = schedules.get(task["id"])["runs"][0]
        self.assertEqual((run["status"], run["error"]), ("error", "Modello non disponibile"))


if __name__ == "__main__":
    unittest.main()
