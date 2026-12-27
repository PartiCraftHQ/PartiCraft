"""Persist and execute PartiCraft's local scheduled conversation jobs."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from .agent import Agent, RpcError
from .model import ModelError
from .store import StoreConflict, timestamp
from .tools import ToolError


RANGES = ((0, 59), (0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
MONTHS = dict(zip("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), range(1, 13), strict=True))
DAYS = dict(zip("SUN MON TUE WED THU FRI SAT".split(), range(7), strict=True))
IDENTITY = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_ -]{0,100}\Z")
PLAIN_TASK = "particraft.plain-scheduled-task/1"
PROJECT_TOOLS = {
    "get_precision_cad_capabilities", "list_precision_cad_documents", "get_precision_cad_document",
    "create_precision_cad_plate", "create_precision_cad_model", "append_precision_cad_feature",
    "export_precision_cad_geometry", "discretize_precision_cad_geometry", "mesh_precision_cad_geometry",
}
_RUN_FIELDS = ("tool_calls_count", "failed_tool_calls_count", "outcome_warning")


def _tool_outcome(history):
    """Count ACP dispatch IDs once, including denied calls and unfinished operations."""
    names, statuses = {}, {}
    for event in history:
        identity = event.get("toolCallId")
        if not identity or event.get("sessionUpdate") not in ("tool_call", "tool_call_update"):
            continue
        if event.get("name") or event.get("title"):
            names[identity] = event.get("name") or event["title"]
        if event.get("status"):
            statuses[identity] = event["status"]
    result = dict(tool_calls_count=len(statuses),
                  failed_tool_calls_count=sum(v == "failed" for v in statuses.values()))
    writes = [v for key, v in statuses.items()
              if names.get(key) in PROJECT_TOOLS and not names[key].startswith(("get_", "list_"))]
    if writes and all(v == "failed" for v in writes):
        result["outcome_warning"] = "all_write_tools_failed"
    elif "completed" not in statuses.values():
        result["outcome_warning"] = "no_successful_tool_calls"
    return result


def cron_field(value, bounds, names):
    bottom, top = bounds
    def number(text):
        if text in names:
            return names[text]
        if not text.isascii() or not text.isdigit() or len(text) > 2:
            raise ValueError("Expected a cron number.")
        return int(text)
    result = set()
    for term in value.upper().split(","):
        span, slash, step_text = term.partition("/")
        step = number(step_text) if slash else 1
        if step < 1:
            raise ValueError("Cron steps must be positive.")
        if span == "*":
            start, end = bottom, top
        elif "-" in span:
            left, right = span.split("-", 1)
            start, end = number(left), number(right)
        else:
            start = number(span)
            end = top if slash else start
        if not bottom <= start <= end <= top:
            raise ValueError("A cron field falls outside its supported range.")
        result.update(range(start, end + 1, step))
    return result


def schedule_expression(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 150:
        raise ValueError("Choose a schedule time.")
    value = value.strip()
    if value.startswith("@once "):
        at = datetime.fromisoformat(value[6:].replace("Z", "+00:00"))
        if at.tzinfo is None:
            raise ValueError("A one-time schedule requires a timezone.")
        return at.astimezone(timezone.utc)
    fields = value.split()
    if len(fields) == 5:
        fields.insert(0, "0")
    if len(fields) != 6:
        raise ValueError("Use a five- or six-field cron expression.")
    groups = [cron_field(field, limits, names) for field, limits, names in zip(
        fields, RANGES, ({}, {}, {}, {}, MONTHS, DAYS), strict=True)]
    return fields, groups


def due(expression, now, last_run, last_slot):
    if isinstance(expression, datetime):
        return last_run is None and now >= expression
    fields, groups = expression
    local = now.astimezone()
    value = (local.second, local.minute, local.hour, local.day, local.month)
    if any(item not in choices for item, choices in zip(value[:3], groups[:3], strict=True)) or value[4] not in groups[4]:
        return False
    weekday = local.isoweekday() % 7
    week_match = weekday in groups[5] or (weekday == 0 and 7 in groups[5])
    day_match = local.day in groups[3]
    if fields[3] == "*" or fields[5] == "*":
        calendar_match = day_match and week_match
    else:
        calendar_match = day_match or week_match
    return calendar_match and int(now.timestamp()) != last_slot


class ScheduledAgent(Agent):
    _READ_ONLY_TOOLS = frozenset({"read_session_evidence"})

    def _tool_enabled(self, session, tool):
        # A scheduled prompt operates in its own workspace. Only project tools with
        # an explicitly bounded interface and read-only session evidence inspection
        # can run while the approver is unavailable.
        name = tool if isinstance(tool, str) else tool.name
        return name in PROJECT_TOOLS or name in self._READ_ONLY_TOOLS


@dataclass
class RunningJob:
    task: asyncio.Task | None = None
    cancellable: bool = False
    stop_requested: bool = False

    def stop(self):
        if self.cancellable and not self.stop_requested:
            self.task.cancel()
        self.stop_requested = True
        return self.task


def read_bounded(path: Path, limit: int) -> str:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Saved task data is too large.")
    return data.decode("utf-8-sig")


DEFAULT_SCHEDULE_SYSTEM_PROMPT = (
    "You are PartiCraft running an automated scheduled task in a dedicated local workspace. "
    "Complete the user's scheduled request concisely and accurately using available bounded project tools when needed, "
    "and summarize any outputs or files produced."
)


def _try_acquire_scheduler_lock(lock_path: Path):
    """Best-effort non-blocking cross-process lock to prevent multi-window duplicate schedule runs."""
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+b")
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        try:
            handle.close()  # type: ignore[name-defined]
        except Exception:
            pass
        return None


def _release_scheduler_lock(handle) -> None:
    if handle is None:
        return
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        with suppress(OSError):
            handle.close()


class ScheduleService:
    def __init__(self, state_dir: Path, store, extensions, studio_mcp: bool, *, legacy_dir: Path | None = None):
        self.path = state_dir / "schedules-v1.json"
        self.lock_path = state_dir / "schedules.lock"
        self.work = state_dir / "schedule-work"
        self.store = store
        self.extensions = extensions
        self.studio_mcp = studio_mcp
        self.items = self.load(legacy_dir)
        self.running = {}
        self.timer = None
        self.recover()

    def load(self, legacy_dir):
        try:
            payload = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            self.items = self.migrate(legacy_dir) if legacy_dir else {}
            if self.items:
                self.save()
            return self.items
        except (OSError, ValueError):
            with suppress(OSError):
                backup = self.path.with_suffix(f".corrupt-{int(datetime.now(timezone.utc).timestamp())}.json")
                self.path.replace(backup)
            return {}
        if not isinstance(payload, dict) or payload.get("format") != 1 or not isinstance(payload.get("jobs"), dict):
            with suppress(OSError):
                backup = self.path.with_suffix(f".corrupt-{int(datetime.now(timezone.utc).timestamp())}.json")
                self.path.replace(backup)
            return {}
        return payload["jobs"]

    def migrate(self, directory: Path):
        try:
            directory = directory.resolve(strict=True)
            source = directory / "schedule.json"
            if source.resolve(strict=True) != source or not source.is_file():
                return {}
            records = json.loads(read_bounded(source, 4 * 1024 * 1024))
            managed = directory / "scheduled_recipes"
            if managed.resolve(strict=True) != managed:
                return {}
        except (OSError, ValueError):
            return {}
        if not isinstance(records, list):
            return {}
        from yaml import BaseLoader, YAMLError, load

        imported = {}
        for record in records:
            if not isinstance(record, dict) or record.get("parameters") not in (None, []):
                continue
            try:
                source = Path(record["source"]).resolve(strict=True)
                if not source.is_relative_to(managed) or not source.is_file():
                    continue
                recipe = load(read_bounded(source, 1024 * 1024), Loader=BaseLoader)
                if not isinstance(recipe, dict) or not isinstance(recipe.get("author"), dict):
                    continue
                if (recipe["author"].get("metadata") != PLAIN_TASK
                        or recipe.keys() - {"version", "title", "description", "prompt", "author"}):
                    continue
                id, cron = record["id"], record["cron"]
                prompt, title = self.validate(id, cron, recipe)
                last_run = record.get("last_run")
                if record.get("currently_running") is True:
                    last_run = last_run or record.get("process_start_time") or timestamp()
                item = {"id": id, "source": "particraft", "cron": cron, "title": title, "prompt": prompt,
                        "paused": record.get("paused") is True, "currentlyRunning": False, "sessionIds": []}
                if last_run:
                    at = datetime.fromisoformat(last_run)
                    if at.tzinfo is None:
                        continue
                    item.update(lastRun=at.isoformat(), lastSlot=int(at.timestamp()))
                if record.get("currently_running") is True:
                    item["status"] = "interrupted"
                imported.setdefault(id, item)
            except (KeyError, OSError, OverflowError, RpcError, TypeError, ValueError, YAMLError):
                continue
        return imported

    def save(self):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"format": 1, "jobs": self.items}, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def recover(self):
        changed = False
        now = datetime.now(timezone.utc)
        for item in self.items.values():
            if item["currentlyRunning"]:
                if not item.get("lastRun"):
                    item["lastRun"] = item.get("jobStartTime") or timestamp()
                item["currentlyRunning"] = False
                item["status"] = "interrupted"
                item.pop("currentSessionId", None)
                item.pop("jobStartTime", None)
                changed = True
            changed |= self.mark_missed(item, now)
        if changed:
            self.save()

    @staticmethod
    def mark_missed(item, now):
        expression = schedule_expression(item["cron"])
        if (isinstance(expression, datetime) and now >= expression and not item.get("lastRun")
                and item.get("status") != "missed"):
            item["status"] = "missed"
            return True
        return False

    def start(self):
        self.timer = asyncio.create_task(self._tick())

    async def close(self):
        if self.timer:
            self.timer.cancel()
            await asyncio.gather(self.timer, return_exceptions=True)
        active = [run.stop() for run in self.running.values()]
        await asyncio.gather(*active, return_exceptions=True)

    async def _tick(self):
        while True:
            try:
                now = datetime.now(timezone.utc)
                lock_handle = _try_acquire_scheduler_lock(self.lock_path)
                if lock_handle is not None:
                    try:
                        changed = False
                        for item in tuple(self.items.values()):
                            if item.get("paused") or item["id"] in self.running or item.get("status") == "missed":
                                continue
                            try:
                                expr = schedule_expression(item["cron"])
                            except ValueError:
                                continue
                            # After OS sleep/wake, do not fire stale @once jobs that are overdue by > 120s.
                            if isinstance(expr, datetime) and item.get("lastRun") is None and (now - expr).total_seconds() > 120:
                                item["status"] = "missed"
                                changed = True
                                continue
                            if due(expr, now, item.get("lastRun"), item.get("lastSlot")):
                                with suppress(RpcError):
                                    self._begin(item, int(now.timestamp()))
                        if changed:
                            with suppress(OSError):
                                self.save()
                    finally:
                        _release_scheduler_lock(lock_handle)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(0.5)

    @staticmethod
    def handle(item):
        return {name: value for name, value in item.items()
                if name not in {"lastSlot", "sessionIds"}}

    def _begin(self, item, slot=None):
        previous = item.copy()
        started = timestamp()
        item.update(currentlyRunning=True, jobStartTime=started, lastRun=started, lastSlot=slot, status="running")
        item.pop("lastError", None)
        item.pop("lastErrorData", None)
        for key in _RUN_FIELDS:
            item.pop(key, None)
        try:
            self.save()
        except OSError:
            item.clear()
            item.update(previous)
            raise RpcError(-32603, "The scheduled run could not be saved.") from None
        run = RunningJob()
        run.task = asyncio.create_task(self._execute(item, run))
        self.running[item["id"]] = run
        return run.task

    async def _execute(self, item, run):
        if run.stop_requested:
            return self._finish(item, None, "cancelled", None)
        session = None
        agent = None
        status = "cancelled"
        error = None
        error_data = None
        run.cancellable = True
        try:
            agent = ScheduledAgent(None, lambda _: None, store=self.store, studio_mcp=self.studio_mcp,
                                   extensions=self.extensions)
            self.work.mkdir(parents=True, exist_ok=True)
            work_root = self.work.resolve()
            folder = (work_root / item["id"]).resolve()
            if not folder.is_relative_to(work_root) or folder == work_root:
                raise RpcError(-32000, "The scheduled working directory must be local to this job.")
            folder.mkdir(parents=True, exist_ok=True)
            session = await agent._new_session({"cwd": str(folder), "mcpServers": []})
            item["sessionIds"].append(session.id)
            item["currentSessionId"] = session.id
            item["sessionIds"] = item["sessionIds"][-100:]
            session.title = item["title"]
            session.metadata["scheduleId"] = item["id"]
            session.system_prompts["schedule"] = DEFAULT_SCHEDULE_SYSTEM_PROMPT
            self.save()
            agent.save(session)
            reason = await agent._prompt(session, [{"type": "text", "text": item["prompt"]}])
            if reason != "end_turn":
                raise RpcError(-32000, f"The proposed scheduled task ended with {reason}.")
            status = "completed"
        except asyncio.CancelledError:
            pass
        except (ModelError, RpcError, ToolError, StoreConflict) as failure:
            status = "failed"
            error = str(failure)
            if isinstance(failure, ToolError):
                error_data = failure.data
        except Exception:
            status = "failed"
            error = "The scheduled task could not be completed."
        finally:
            run.cancellable = False
        if session and status != "cancelled":
            outcome = _tool_outcome(session.history)
            item.update(outcome)
            session.metadata.update(outcome)
            with suppress(sqlite3.Error, StoreConflict, OSError):
                agent.save(session)
        if agent:
            try:
                await agent.shutdown()
            except Exception:
                status = "failed"
                error = error or "The scheduled session could not be closed."
            if error and session:
                with suppress(sqlite3.Error, StoreConflict):
                    agent.update(session, "agent_message_chunk", checkpoint=True, messageId=f"{session.id}-error",
                                 content={"type": "text", "text": error})
        return self._finish(item, session, status, error, error_data=error_data)

    def _finish(self, item, session, status, error, *, error_data=None):
        item.update(currentlyRunning=False, status=status)
        item.pop("currentSessionId", None)
        item.pop("jobStartTime", None)
        self.running.pop(item["id"], None)
        if error:
            item["lastError"] = error
        if error_data:
            item["lastErrorData"] = error_data
        try:
            self.save()
        except OSError:
            status = item["status"] = "failed"
            error = item["lastError"] = "The scheduled run result could not be saved."
            item.pop("lastErrorData", None)
            error_data = None
        return {"status": status, **{key: item[key] for key in _RUN_FIELDS if key in item},
                **({"error": error} if error else {}),
                **({"errorData": error_data} if error_data else {}),
                **({"sessionId": session.id} if session else {})}

    @staticmethod
    def validate(id, cron, recipe):
        if not isinstance(id, str) or id != id.strip() or not IDENTITY.fullmatch(id):
            raise RpcError(-32602, "Invalid schedule identity")
        try:
            schedule_expression(cron)
        except ValueError as failure:
            raise RpcError(-32602, str(failure)) from None
        if not isinstance(recipe, dict):
            raise RpcError(-32602, "Enter the task prompt")
        prompt, title = recipe.get("prompt"), recipe.get("title")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 30_000:
            raise RpcError(-32602, "Enter a nonempty scheduled task prompt")
        if not isinstance(title, str) or not title.strip() or len(title) > 300:
            raise RpcError(-32602, "Enter a valid scheduled task title")
        return prompt, title

    async def dispatch(self, agent, method, params):
        if method == "schedules/list":
            return {"jobs": [self.handle(item) for item in self.items.values()]}
        if method == "schedules/create":
            id, cron, recipe = (params.get(field) for field in ("id", "cron", "recipe"))
            prompt, title = self.validate(id, cron, recipe)
            self.validate_new_time(cron)
            if id in self.items:
                raise RpcError(-32602, "The schedule already exists")
            item = {"id": id, "source": "particraft", "cron": cron, "title": title, "prompt": prompt,
                    "paused": False, "currentlyRunning": False, "sessionIds": []}
            self.items[id] = item
            self.save()
            return {"job": self.handle(item)}
        id = params.get("scheduleId", params.get("jobId"))
        item = self.items.get(id) if isinstance(id, str) else None
        if item is None:
            raise RpcError(-32000, "The scheduled task does not exist")
        if method == "schedules/sessions/list":
            limit = params.get("limit", 20)
            if type(limit) is not int or not 1 <= limit <= 100:
                raise RpcError(-32602, "Invalid session history limit")
            records = self.store.scheduled_sessions(id, limit)
            return {"sessions": [agent.session_info(record) for record in records]}
        if method == "schedules/running-job/inspect":
            if not item["currentlyRunning"]:
                return {"running": False}
            seconds = (datetime.now(timezone.utc) - datetime.fromisoformat(item["jobStartTime"])).total_seconds()
            return {"running": True, "jobStartTime": item["jobStartTime"], "runningDurationSeconds": int(seconds),
                    **({"sessionId": item["currentSessionId"]} if item.get("currentSessionId") else {})}
        if method == "schedules/running-job/kill":
            if run := self.running.get(id):
                await asyncio.shield(run.stop())
            return {"message": "Scheduled task stopped"}
        if method in {"schedules/pause", "schedules/unpause"}:
            if method == "schedules/unpause" and item["paused"]:
                self.mark_missed(item, datetime.now(timezone.utc))
            item["paused"] = method == "schedules/pause"
            self.save()
            return {}
        if id in self.running:
            raise RpcError(-32000, "The scheduled task is running")
        if method == "schedules/delete":
            del self.items[id]
            self.save()
            return {}
        if method == "schedules/update":
            cron = params.get("cron")
            prompt, title = self.validate(id, cron, params.get("recipe", item))
            if cron != item["cron"]:
                self.validate_new_time(cron)
                item.pop("lastRun", None)
                item.pop("lastSlot", None)
                item.pop("status", None)
                item.pop("lastError", None)
                item.pop("lastErrorData", None)
                for key in _RUN_FIELDS:
                    item.pop(key, None)
            item.update(cron=cron, title=title, prompt=prompt)
            self.save()
            return {"job": self.handle(item)}
        if method == "schedules/run-now":
            if isinstance(schedule_expression(item["cron"]), datetime) and item.get("lastRun"):
                raise RpcError(-32000, "This one-time task has already run. Choose a new execution time.")
            result = await asyncio.shield(self._begin(item, int(datetime.now().timestamp())))
            if result["status"] == "failed":
                raise RpcError(-32000, result["error"], data=result.get("errorData"))
            return result
        raise RpcError(-32601, "Unknown schedule operation")

    @staticmethod
    def validate_new_time(cron):
        expression = schedule_expression(cron)
        if isinstance(expression, datetime) and expression <= datetime.now(timezone.utc):
            raise RpcError(-32602, "The execution time must be in the future.")
