"""Scheduled task execution, failure receipts, and legacy task migration."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from particraft_agent.agent import Agent, RpcError
from particraft_agent.model import ModelError, ModelTurn
from particraft_agent.schedules import ScheduleService
from particraft_agent.store import SessionStore


class TestModel:
    __test__ = False
    replay_scope = None
    name = "scheduler-mock"

    def __init__(self):
        self.prompts = []
        self.failure = None
        self.began = asyncio.Event()
        self.resume = asyncio.Event()
        self.resume.set()

    async def complete(self, messages, tools, emit, *, replay):
        self.prompts.append(messages[-1]["content"])
        self.began.set()
        await self.resume.wait()
        if self.failure:
            raise self.failure
        await emit("Scheduled report ready.")
        return ModelTurn("Scheduled report ready.", [], "stop")


class Extensions:
    def __init__(self):
        self.model = TestModel()

    def model_for(self, session):
        return self.model


class ScheduleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / "independent"
        self.store = SessionStore(self.state)
        self.extensions = Extensions()
        self.agent = Agent(None, lambda _: None, store=self.store)
        self.service = self.new_service()

    def new_service(self, legacy_dir=None):
        service = ScheduleService(self.state, self.store, self.extensions, False, legacy_dir=legacy_dir)
        self.addAsyncCleanup(service.close)
        return service

    async def run_rpc(self, method, **kwargs):
        return await self.service.dispatch(self.agent, f"schedules/{method}", kwargs)

    async def create(self, job="job", cron="0 0 0 1 JAN *"):
        await self.run_rpc("create", id=job, cron=cron, recipe={"title": "Report", "prompt": "Generate a report"})

    async def job(self, id="job"):
        return next(job for job in (await self.run_rpc("list"))["jobs"] if job["id"] == id)

    @staticmethod
    def once_after(seconds):
        return f"@once {(datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()}"

    async def test_manual_run_and_failure_keep_separate_readable_history(self):
        await self.create()
        self.extensions.model.failure = ModelError("Model access refused")
        with self.assertRaisesRegex(RpcError, "Model access refused"):
            await self.run_rpc("run-now", scheduleId="job")
        failed = await self.job()
        self.assertFalse(failed["currentlyRunning"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["lastError"], "Model access refused")
        failure_history, = (await self.run_rpc("sessions/list", scheduleId="job"))["sessions"]
        record = self.store.read(failure_history["sessionId"])[1]
        self.assertEqual(record["history"][-1]["content"]["text"], "Model access refused")

        self.extensions.model.failure = None
        reopened = self.new_service()
        self.assertEqual(reopened.items["job"]["status"], "failed")
        result = await reopened.dispatch(self.agent, "schedules/run-now", {"scheduleId": "job"})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["tool_calls_count"], 0)
        self.assertEqual(result["failed_tool_calls_count"], 0)
        self.assertEqual(result["outcome_warning"], "no_successful_tool_calls")
        self.assertEqual(reopened.items["job"]["outcome_warning"], result["outcome_warning"])
        self.assertEqual(self.store.read(result["sessionId"])[1]["messages"][-1]["content"], "Scheduled report ready.")
        history = await reopened.dispatch(self.agent, "schedules/sessions/list", {"scheduleId": "job"})
        self.assertEqual(history["sessions"][0]["_meta"]["outcome_warning"], result["outcome_warning"])
        self.assertEqual([s["sessionId"] for s in history["sessions"]],
                         [result["sessionId"], failure_history["sessionId"]])

    async def test_stop_before_start_and_during_model_call(self):
        await self.create()
        waiting = self.service._begin(self.service.items["job"])
        await self.run_rpc("running-job/kill", jobId="job")
        self.assertEqual(await waiting, {"status": "cancelled"})
        self.assertEqual(self.extensions.model.prompts, [])
        self.assertFalse((await self.run_rpc("running-job/inspect", jobId="job"))["running"])

        self.extensions.model.resume.clear()
        running = asyncio.create_task(self.run_rpc("run-now", scheduleId="job"))
        await asyncio.wait_for(self.extensions.model.began.wait(), 3)
        inspection = await self.run_rpc("running-job/inspect", jobId="job")
        self.assertTrue(inspection["running"])
        await self.run_rpc("running-job/kill", jobId="job")
        self.assertEqual(await running, {"status": "cancelled", "sessionId": inspection["sessionId"]})
        self.assertEqual((await self.job())["status"], "cancelled")
        self.assertFalse(self.service.running)

    async def test_timer_runs_one_time_schedule_once(self):
        self.service.start()
        await self.create(cron=self.once_after(0.8))
        async with asyncio.timeout(4):
            while (await self.job()).get("status") != "completed":
                await asyncio.sleep(0.04)
        with self.assertRaisesRegex(RpcError, "already run"):
            await self.run_rpc("run-now", scheduleId="job")
        self.assertEqual(self.extensions.model.prompts, ["Generate a report"])

    async def test_restart_recovers_interrupted_and_preserves_missed_one_time_tasks(self):
        await self.create("interrupted", cron=self.once_after(45))
        await self.create("missed", cron=self.once_after(45))
        interrupted = self.service.items["interrupted"]
        interrupted.update(status="running", currentlyRunning=True, jobStartTime=datetime.now(timezone.utc).isoformat(),
                           currentSessionId="stale-session")
        self.service.items["missed"]["cron"] = self.once_after(-10)
        self.service.save()

        self.service = self.new_service()
        self.assertEqual((await self.job("interrupted"))["status"], "interrupted")
        self.assertNotIn("currentSessionId", await self.job("interrupted"))
        self.assertEqual((await self.job("missed"))["status"], "missed")
        self.service.start()
        await asyncio.sleep(0.6)
        self.assertEqual(self.extensions.model.prompts, [])
        with self.assertRaisesRegex(RpcError, "already run"):
            await self.run_rpc("run-now", scheduleId="interrupted")
        self.assertEqual((await self.run_rpc("run-now", scheduleId="missed"))["status"], "completed")

    async def test_legacy_managed_plain_tasks_and_transcript_schedule_ids(self):
        original = self.root / "historical"
        recipes = original / "scheduled_recipes"
        recipes.mkdir(parents=True)
        previous = original / "sessions.db"
        with closing(sqlite3.connect(previous)) as database, database:
            database.execute("CREATE TABLE sessions (id, name, working_dir, created_at, updated_at, project_id, "
                             "user_set_name, schedule_id)")
            database.execute("CREATE TABLE messages (id, message_id, role, content_json, metadata_json, "
                             "session_id, created_timestamp)")
            now = datetime.now(timezone.utc).isoformat()
            database.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             ("previous-run", "Report", str(self.root), now, now, None, 1, "old task"))
        self.assertEqual(self.store.import_text_history(previous), 1)

        # Simulate a store that imported V11 transcript text before schedules were available.
        with closing(sqlite3.connect(self.store.path)) as database, database:
            database.execute("DELETE FROM migrated_sources WHERE source LIKE '%#schedule-id'")
            database.execute("UPDATE conversations SET payload = json_remove(payload, '$.metadata.scheduleId')")
        self.assertEqual(self.store.import_text_history(previous), 0)
        self.assertEqual(self.store.read("previous-run")[1]["metadata"]["scheduleId"], "old task")

        contents = ("version: 1.0.0\ntitle: ON\ndescription: Scheduled report\nprompt: |-\n"
                    "  Read the model\n  and prepare a report\nauthor:\n  metadata: particraft.plain-scheduled-task/1\n")
        managed = recipes / "old task.yaml"
        outside = self.root / "outside.yaml"
        complex_recipe = recipes / "complex.yaml"
        for path in (managed, outside, complex_recipe):
            path.write_text(contents + ("extensions: []\n" if path == complex_recipe else ""), "utf-8")
        source = original / "schedule.json"
        source.write_text(json.dumps([{"id": id, "source": str(recipe), "cron": self.once_after(-3),
                                      "paused": True, "last_run": now, "currently_running": True}
                                     for id, recipe in (("old task", managed), ("outside", outside),
                                                        ("complex", complex_recipe))]), "utf-8")
        original_data = source.read_bytes()
        self.service = self.new_service(original)
        only, = (await self.run_rpc("list"))["jobs"]
        self.assertEqual(only["id"], "old task")
        self.assertEqual(only["title"], "ON")
        self.assertEqual(only["prompt"], "Read the model\nand prepare a report")
        self.assertEqual(only["status"], "interrupted")
        self.assertTrue(only["paused"])
        self.assertEqual(source.read_bytes(), original_data)
        listed, = (await self.run_rpc("sessions/list", scheduleId="old task"))["sessions"]
        self.assertEqual(listed["sessionId"], "previous-run")
        await self.run_rpc("delete", scheduleId="old task")
        self.assertEqual(self.new_service(original).items, {})
