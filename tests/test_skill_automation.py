"""The skill's automation scripts against a fake ComfyUI and page: tabs, plans, runs, probing, review."""

import asyncio
import importlib
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/easy-media-multitrack-workflow/scripts"
TEMPLATE = ROOT / "skills/easy-media-multitrack-workflow/assets/templates/v1.3.0-blank-workflow.json"
TAB = "workflows/mv.json"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


submissions = _load("workflow_submission_for_skill", ROOT / "utils/workflow_submission.py")
node_settings = _load("node_settings_for_skill", ROOT / "utils/node_settings.py")


def utils_module(name: str):
    """A utils module imported as part of a stand-in package: its relative imports work, and
    utils/__init__ (which pulls in torch and ComfyUI) never runs."""
    package = "easy_media_utils_under_test"
    if package not in sys.modules:
        stub = types.ModuleType(package)
        stub.__path__ = [str(Path(__file__).resolve().parents[1] / "utils")]
        sys.modules[package] = stub
    return importlib.import_module(f"{package}.{name}")


records = utils_module("agent_records")
lora_notes = utils_module("lora_notes")
# The Project's and Editor's definitions as ComfyUI's /object_info gives them (tooltips left out).
DEFINITIONS = json.loads((ROOT / "tests/fixtures/node_definitions.json").read_text(encoding="utf-8"))


def set_widgets(node: dict, *changes: tuple[str, object]) -> None:
    """Set widgets by name as the page does; a saved workflow keeps them named and in order."""
    named = node["widgets_values_named"]
    for name, value in changes:
        named[name] = value
    node["widgets_values"] = list(named.values())


def converted_track_data() -> dict:
    """What the page returns for a two-task plan on the blank template."""
    editor = next(node for node in json.loads(TEMPLATE.read_text(encoding="utf-8"))["nodes"] if node["type"] == "easy multiTrackEditor")
    data = json.loads(editor["widgets_values"][4])
    content = {"media_type": "none", "task_mode": "default", "continuity_mode": "shot", "ref_image_size": "match", "images": []}
    data["tracks"][0]["segments"] = [
        {"id": "s01", "start_frame": 0, "end_frame": 124, "color": "", "content": {**content, "user_prompt": "One"}},
        {"id": "s02", "start_frame": 124, "end_frame": 248, "color": "", "content": {**content, "user_prompt": "Two"}},
    ]
    data["total_length"] = 248
    data["h3_native"] = {"version": 2}
    return data


CONVERSION = {"track_data": converted_track_data(), "errors": [], "warnings": [
    "Task 1: Timing adjusted to 0s–5.167s (5.167s) to fit H3's frame grid.", "Task 2: <Picture 3> has no matching image.",
    "Task 2: Timing adjusted to 5.167s–10.333s (5.167s) to fit H3's frame grid."], "tasks": [
    {"index": 1, "id": "s01", "change": "added", "seconds": 5.167, "mode": "default", "continuity": "shot", "images": 1, "videos": 0, "audios": 0,
     "labels": {"<Picture 1>": "first frame: alice.png"}},
    {"index": 2, "id": "s02", "change": "added", "seconds": 5.167, "mode": "default", "continuity": "shot", "images": 0, "videos": 0, "audios": 0},
], "tracks": []}


class FakePage:
    """A ComfyUI page with one open tab, doing what the frontend bridge does with each job."""

    def __init__(self, workflow: dict):
        self.workflow = workflow
        self.jobs: list[dict] = []
        # The LoRA node's rules after a conversion, when the Editor's Project has one.
        self.loras: dict | None = None

    def _node(self, node_type: str) -> dict:
        return next(node for node in self.workflow["nodes"] if node["type"] == node_type)

    def plan(self) -> dict:
        """The plan the tab's Editor exports (reduced to ids and prompts)."""
        data = json.loads(self._node("easy multiTrackEditor")["widgets_values"][4])
        return {"format": "easy-media-h3-plan", "version": 1, "tasks": [
            {"id": segment["id"], "prompt": segment["content"].get("user_prompt", "")} for segment in data["tracks"][0]["segments"]]}

    def answer(self, job: dict) -> dict:
        kind = job.get("kind", "workflow")
        if kind == "workflow":
            self.workflow = job["workflow"]
            return {"status": "loaded", "tab": TAB}
        if kind == "tabs":
            tabs = [{"key": TAB, "name": "mv", "active": True, "modified": False, "temporary": False}]
            if not job.get("tab"):
                return {"status": "read", "tabs": tabs}
            return {"status": "read", "tabs": tabs, "tab": {"key": TAB, "name": "mv", "workflow": json.loads(json.dumps(self.workflow)),
                                                            "plans": {"14": self.plan()}}}
        if kind == "plan":
            return {"status": "converted", "conversion": {**CONVERSION, **({"segment_loras": self.loras} if self.loras else {})}}
        if job.get("changes"):
            changes = job["changes"]
            set_widgets(self._node("easy multiTrackEditor"), *changes.get("editor", []),
                        ("track_data", json.dumps(changes["track_data"])))
            set_widgets(self._node("easy multitrackProject"), *changes["project"])
        return {"status": "queued", "prompt_id": "p1"} if job["queue"] else {"status": "applied"}

    async def serve(self, client: TestClient, jobs: int) -> None:
        body = {"client_id": "page-1", "session_id": "socket-1"}
        while len(self.jobs) < jobs:
            job = (await (await client.post("/easy-media/workflow/poll", json=body)).json())["job"]
            if job:
                self.jobs.append(job)
                await client.post(f'/easy-media/workflow/submissions/{job["request_id"]}/result',
                                  json={"claim_token": job["claim_token"], **self.answer(job)})
            await asyncio.sleep(0.01)


SAVED = "workflows/mmh3/blank.json"


class SavedPage(FakePage):
    """A page where the workflow is saved but not open; applying opens it, as the Workflows sidebar does."""

    def answer(self, job: dict) -> dict:
        result = super().answer(job)
        if job.get("kind") == "tabs":
            result = {**result, "tabs": [], "saved": [{"key": SAVED, "name": "blank"}, {"key": "workflows/old/mv.json", "name": "mv"}]}
            if "tab" in result:
                result["tab"] = {**result["tab"], "key": SAVED, "open": False}
        elif job.get("kind") == "apply":
            result = {**result, "opened": True}
        return result


class FakeComfy:
    """The routes the scripts call, recording what they receive."""

    def __init__(self, tmp_path: Path):
        self.server_files = {"C:/mv/alice.png"}
        self.uploads: list[tuple[str, str, bytes]] = []
        self.status_requests: list[dict] = []
        # The Project's check of each task's saved result; tasks not listed have none.
        self.statuses = {"s01": "saved"}
        # Tasks whose first-stage LoRA rules changed after their saved first pass.
        self.first_loras_changed: set[str] = set()
        self.records = tmp_path / "records"
        self.tmp_path = tmp_path
        self.selected: list[dict] = []
        self.versions = {"tasks": [{"number": 1, "task": "s01", "active": 2, "versions": [{"version": 2, "continued_from": None}]}],
                         "detached": []}
        self.clips = [{"id": "s01", "index": 0, "file_path": "easy_media/projects/mv/s01.mp4"},
                      {"id": "s02", "index": 1, "file_path": "easy_media/projects/mv/s02.mp4"}]
        self.lora_preview: dict = {"pending": True, "tasks": [], "rules": [], "conflicts": []}
        self.lora_requests: list[dict] = []

    def routes(self) -> web.RouteTableDef:
        routes = web.RouteTableDef()
        submissions.register_workflow_routes(routes, lambda _: True)
        records.register_record_routes(routes, lambda: self.records, lambda name: re.sub(r"[^A-Za-z0-9_-]", "_", str(name)))
        node_settings.register_settings_routes(routes, DEFINITIONS.get)
        lora_notes.register_lora_notes_routes(routes, lambda: self.records, lambda: ["mmh3\\style.safetensors", "wan\\other.safetensors"],
                                              lambda _name: None)

        @routes.post("/easy-media/plan/resolve-media")
        async def resolve(request):
            results = []
            for item in (await request.json())["items"]:
                path = item.get("file") or item.get("local")
                if path is not None:
                    if path in self.server_files and "file" in item:
                        name = Path(path).name
                        results.append({"source_type": "input", "file_path": f"easy_media/imports/feed/{name}", "file_name": name})
                    else:
                        results.append({"error": f"{path} was not found"})
                    continue
                name = Path(item["input"]).name
                probe = {"duration": 92.3} if item.get("probe") else {}
                results.append({"source_type": "input", "file_path": item["input"], "file_name": name, **probe})
            return web.json_response({"results": results})

        @routes.post("/upload/image")
        async def upload(request):
            form = await request.post()
            self.uploads.append((form["subfolder"], form["image"].filename, form["image"].file.read()))
            return web.json_response({"name": form["image"].filename, "subfolder": form["subfolder"], "type": "input"})

        @routes.post("/easy-media/project/timeline-status")
        async def timeline_status(request):
            body = await request.json()
            self.status_requests.append(body)
            tasks = body["tracks_info"]["tracks"][0]["segments"]
            return web.json_response({"project_name": body["project_name"], "tasks": [
                {"segment_id": task["id"], "index": index, "status": self.statuses.get(task["id"], "missing"),
                 **({"first_loras_changed": True} if task["id"] in self.first_loras_changed else {})}
                for index, task in enumerate(tasks)]})

        @routes.post("/easy-media/project/segment-loras-preview")
        async def segment_loras_preview(request):
            self.lora_requests.append(await request.json())
            return web.json_response(self.lora_preview)

        @routes.get("/easy-media/project/versions")
        async def versions(request):
            return web.json_response({"project_name": request.query["project_name"], **self.versions})

        @routes.patch("/easy-media/project/video")
        async def select(request):
            body = await request.json()
            self.selected.append(body)
            return web.json_response({"project_name": body["project_name"], "clips": []})

        @routes.get("/easy-media/project")
        async def project(request):
            return web.json_response({"project_name": request.query["project_name"], "clips": self.clips})

        @routes.get("/history/p1")
        async def history(_request):
            return web.json_response({"p1": {"status": {"status_str": "success", "completed": True}, "outputs": {
                "17": {"gifs": [{"filename": "mv.mp4", "subfolder": "easy_media/projects/mv", "type": "output"}]}}}})

        @routes.post("/easy-media/review/contact-sheet")
        async def contact_sheet(request):
            items = (await request.json())["items"]
            return web.json_response({"results": [
                {"filename": f"{Path(item['file_path']).stem}.jpg", "subfolder": "easy_media_review", "type": "temp"} for item in items]})

        @routes.get("/view")
        async def view(request):
            return web.Response(body=f"jpeg:{request.query['filename']}".encode())

        return routes

    def record(self, project: str, path: str) -> object:
        return json.loads((self.records / project / path).read_text(encoding="utf-8"))


async def run_script(*args: str) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()
    return process.returncode, stdout.decode("utf-8"), stderr.decode("utf-8")


def with_comfy(fake: FakeComfy, page: FakePage, jobs: int, *script: str) -> tuple[int, str, str]:
    """Run a script while the page answers the given number of jobs."""
    async def scenario():
        app = web.Application()
        app.add_routes(fake.routes())
        async with TestClient(TestServer(app)) as client:
            await client.post("/easy-media/workflow/poll", json={"client_id": "page-1", "session_id": "socket-1"})
            run = run_script(*script, "--url", str(client.make_url("")))
            if not jobs:
                return await asyncio.wait_for(run, timeout=30)
            return (await asyncio.wait_for(asyncio.gather(run, page.serve(client, jobs)), timeout=30))[0]
    return asyncio.run(scenario())


def template_page() -> FakePage:
    return FakePage(json.loads(TEMPLATE.read_text(encoding="utf-8")))


def write_plan(tmp_path: Path, plan: dict) -> Path:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    return path


def test_apply_converts_on_the_page_and_sets_the_tab_from_the_first_task_to_run(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    song = tmp_path / "song.wav"
    song.write_bytes(b"wav-bytes")
    plan_path = write_plan(tmp_path, {"format": "easy-media-h3-plan", "version": 1, "tasks": [
        {"id": "s01", "seconds": 5, "images": ["C:/mv/alice.png"]},
        {"id": "s02", "seconds": 5},
    ], "tracks": [{"type": "audio", "audio_locked": True, "clips": [{"file": str(song), "at": 1}]}]})

    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv-alice")
    assert code == 0, stderr
    report = json.loads(stdout)
    read, convert, apply = page.jobs
    assert read["kind"] == "tabs" and read["tab"] == TAB
    # The server could read alice.png itself; song.wav only exists where the agent runs.
    sent = convert["plan"]
    assert sent["tasks"][0]["images"] == [{"input": "easy_media/imports/feed/alice.png"}]
    [(subfolder, name, data)] = fake.uploads
    assert subfolder.startswith("easy_media/imports/") and name == "song.wav" and data == b"wav-bytes"
    assert sent["tracks"][0]["clips"] == [{"input": f"{subfolder}/song.wav", "at": 1}]
    assert report["uploaded"] == [str(song)]
    # s01's saved result matches it, so the run starts at task 2 and runs the rest.
    assert report["run"] == {"start": 2, "count": -1}
    assert [task["status"] for task in report["tasks"]] == ["saved", "missing"]
    # Frame-grid alignment folds into one line so other warnings stand out.
    assert report["warnings"] == ["Tasks 1, 2 were aligned to H3's frame grid; tasks[].seconds are the aligned lengths.",
                                  "Task 2: <Picture 3> has no matching image."]
    assert [task["labels"] for task in report["tasks"]] == [{"<Picture 1>": "first frame: alice.png"}, {}]
    assert fake.status_requests[0]["project_name"] == "mv-alice"
    assert fake.status_requests[0]["project_snapshot"]["recipe"] == {"sampling_mode": "single"}
    # The tab changed only where the agent writes; no workflow file or record was written.
    assert apply["kind"] == "apply" and apply["queue"] is False
    assert apply["changes"]["project"] == [["project_name", "mv-alice"], ["segment_start_number", 2], ["segment_count", -1]]
    assert "editor" not in apply["changes"] and "settings" not in report
    assert [task["id"] for task in apply["changes"]["track_data"]["tracks"][0]["segments"]] == ["s01", "s02"]
    assert not list(tmp_path.glob("*.workflow.json")) and not fake.records.exists()


def test_apply_runs_the_range_the_agent_sets_and_warns_about_tasks_left_out(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    fake.statuses = {"s01": "edited", "s02": "parent_changed"}
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}, {"id": "s02", "seconds": 5}]})

    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv-alice", "--start", "1", "--count", "1")
    assert code == 0, stderr
    report = json.loads(stdout)
    assert report["run"] == {"start": 1, "count": 1}
    assert [task["status"] for task in report["tasks"]] == ["edited", "parent_changed"]
    assert report["warnings"][-1] == "Tasks 2 do not match their saved results but are outside the run range."
    assert page.jobs[-1]["changes"]["project"] == [["project_name", "mv-alice"], ["segment_start_number", 1], ["segment_count", 1]]


def test_read_reports_the_tab_and_writes_its_plan(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    page._node("easy multiTrackEditor")["widgets_values"][4] = json.dumps(converted_track_data())
    out = tmp_path / "current.json"
    code, stdout, stderr = with_comfy(fake, page, 1, str(SCRIPTS / "plan_workflow.py"), "read", "--tab", TAB, "-o", str(out))
    assert code == 0, stderr
    report = json.loads(stdout)
    # Every setting by the name --set takes; sockets and the track data are not settings.
    assert report["project"]["settings"] == {
        "project_name": "", "project_save": "override", "segment_start_number": 1, "segment_count": -1,
        "seed": page._node("easy multitrackProject")["widgets_values_named"]["seed"], "control_after_generate": "randomize",
        "sampling_plan": "medium", "sampling_mode": "single"}
    assert report["editor"] == {"id": 14, "frame_rate": 24, "settings": {
        "resolution": "width x height (megapixels)", "resolution.aspect_ratio": "16:9 (Widescreen)",
        "resolution.megapixels": 0.8, "format": "MiniMax"}}
    # Whether each task's saved result still matches the tab, as the Project checks it.
    assert [(task["id"], task["status"]) for task in report["tasks"]] == [("s01", "saved"), ("s02", "missing")]
    assert fake.status_requests[0]["tracks_info"] == converted_track_data()
    assert json.loads(out.read_text(encoding="utf-8")) == page.plan()
    # What the plan does not carry: that the template only previews its video.
    assert report["tracks"] == []
    assert report["outputs"] == [{"id": 25, "output_mode": "preview_only", "temp": True}]


def test_a_saved_workflow_is_listed_read_without_opening_and_opened_to_apply(tmp_path):
    fake = FakeComfy(tmp_path)
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    # Saved workflows are only counted unless asked for, then found by the words of their key.
    code, stdout, stderr = with_comfy(fake, SavedPage(template), 1, str(SCRIPTS / "plan_workflow.py"), "tabs")
    assert code == 0, stderr
    page_report = json.loads(stdout)["pages"][0]
    assert page_report["saved_count"] == 2 and "saved" not in page_report
    code, stdout, stderr = with_comfy(fake, SavedPage(template), 1, str(SCRIPTS / "plan_workflow.py"), "tabs", "--saved", "BLANK mmh3")
    assert code == 0, stderr
    assert json.loads(stdout)["pages"][0]["saved"] == [{"key": SAVED, "name": "blank"}]
    code, stdout, stderr = with_comfy(fake, SavedPage(template), 1, str(SCRIPTS / "plan_workflow.py"), "tabs", "--saved")
    assert code == 0, stderr
    assert len(json.loads(stdout)["pages"][0]["saved"]) == 2

    code, stdout, stderr = with_comfy(fake, SavedPage(template), 1, str(SCRIPTS / "plan_workflow.py"), "read", "--tab", "blank")
    assert code == 0, stderr
    report = json.loads(stdout)
    assert (report["tab"], report["open"]) == (SAVED, False)

    page = SavedPage(template)
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}]})
    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", "blank", "--project-name", "mv-alice")
    assert code == 0, stderr
    report = json.loads(stdout)
    # The name resolves to the workflow's key, and the report says the page opened it.
    assert (report["tab"], report["opened"]) == (SAVED, True)
    assert page.jobs[-1]["tab"] == SAVED


def test_apply_restores_the_plan_a_recorded_run_used(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    recorded = {"format": "easy-media-h3-plan", "version": 1, "tasks": [{"id": "s01", "seconds": 5}, {"id": "s02", "seconds": 5}]}
    folder = fake.records / "mv-alice"
    (folder / "plans").mkdir(parents=True)
    (folder / "plans/run-002.json").write_text(json.dumps(recorded), encoding="utf-8")
    # The run used other settings than the tab has now; restoring the plan leaves them as they are.
    used = {"project": {"project_name": "mv-alice", "project_save": "new", "sampling_plan": "medium", "sampling_mode": "single"},
            "editor": {"resolution": "width x height (megapixels)", "resolution.aspect_ratio": "16:9 (Widescreen)",
                       "resolution.megapixels": 0.5, "format": "MiniMax"}}
    (folder / "history.json").write_text(json.dumps([{"run": 1, "plan": "plans/run-001.json"},
                                                      {"run": 2, "plan": "plans/run-002.json", "settings": used}]), encoding="utf-8")

    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", "--from-run", "last",
                                      "--tab", TAB, "--project-name", "mv-alice")
    assert code == 0, stderr
    since = json.loads(stdout)["settings_since_run"]
    assert since == {"project": {"project_save": {"run": "new", "now": "override"}},
                     "editor": {"resolution.megapixels": {"run": 0.5, "now": 0.8}}}
    _read, convert, _apply = page.jobs
    assert convert["plan"] == recorded


def test_project_lists_each_tasks_saved_versions(tmp_path):
    fake = FakeComfy(tmp_path)
    code, stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "plan_workflow.py"), "project", "--name", "mv")
    assert code == 0, stderr
    assert json.loads(stdout)["tasks"] == [{"number": 1, "task": "s01", "active": 2, "versions": [{"version": 2, "continued_from": None}]}]


def test_select_makes_a_version_active_and_lists_the_versions(tmp_path):
    fake = FakeComfy(tmp_path)
    code, stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "plan_workflow.py"), "select",
                                      "--name", "mv", "--task", "1", "--version", "2")
    assert code == 0, stderr
    assert fake.selected == [{"project_name": "mv", "segment_index": 0, "version": 2}]
    report = json.loads(stdout)
    assert report["selected"] == {"task": 1, "version": 2} and report["tasks"] == fake.versions["tasks"]
    code, _stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "plan_workflow.py"), "select",
                                       "--name", "mv", "--task", "0", "--version", "2")
    assert code == 1 and "--task counts from 1" in stderr


def test_apply_sets_the_sampling_and_an_upscale_needs_a_start(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}, {"id": "s02", "seconds": 5}]})
    code, _stdout, stderr = with_comfy(fake, page, 0, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                       "--tab", TAB, "--project-name", "mv", "--sampling", "upscale")
    assert code == 1 and "needs --start" in stderr and not page.jobs

    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv", "--sampling", "upscale", "--start", "1")
    assert code == 0, stderr
    report = json.loads(stdout)
    assert report["sampling"] == "upscale"
    assert report["settings"] == {"project": {"sampling_mode": "dual", "sampling_mode.use_saved_1st_pass": True}}
    # A combo before its options, so the page has created them when they are set.
    assert page.jobs[-1]["changes"]["project"] == [
        ["project_name", "mv"], ["segment_start_number", 1], ["segment_count", -1],
        ["sampling_mode", "dual"], ["sampling_mode.use_saved_1st_pass", True]]
    # The saved-result check compares against the sampling the run will use, which upscales saved first passes.
    assert fake.status_requests[-1]["project_snapshot"]["recipe"] == {"sampling_mode": "dual", "use_saved_1st_pass": True}
    assert not any("first-stage LoRA" in warning for warning in report["warnings"])

    # An upscale keeps each saved first pass, whatever first-stage LoRA rules came after it.
    fake.first_loras_changed = {"s02"}
    code, stdout, stderr = with_comfy(fake, template_page(), 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv", "--sampling", "upscale", "--start", "1")
    assert code == 0, stderr
    assert json.loads(stdout)["warnings"][-1] == (
        "Tasks 2: their first-stage LoRA rules changed after the saved first pass; upscaling keeps that first pass, "
        "and the new rules apply only to new previews.")
    # A preview samples a new first pass with them, so it says nothing.
    code, stdout, stderr = with_comfy(fake, template_page(), 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv", "--sampling", "single", "--start", "1")
    assert code == 0, stderr
    assert not any("first-stage LoRA" in warning for warning in json.loads(stdout)["warnings"])


def test_apply_sets_project_and_editor_settings_by_the_names_read_lists(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}]})
    code, stdout, stderr = with_comfy(
        fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path), "--tab", TAB, "--project-name", "mv",
        "--sampling", "dual", "--set", "project.sampling_mode.upscale_by=1.5", "--set", "project.seed=7",
        "--set", "project.sampling_mode.enabled_tiling=true", "--set", "project.sampling_mode.enabled_tiling.tile_count=4",
        "--set", "editor.resolution=width x height (custom)", "--set", "editor.resolution.width=1024")
    assert code == 0, stderr
    report = json.loads(stdout)
    # Values become the widget's own type; options follow the combo that has them.
    assert report["settings"] == {
        "project": {"seed": 7, "sampling_mode": "dual", "sampling_mode.use_saved_1st_pass": False,
                    "sampling_mode.upscale_by": 1.5, "sampling_mode.enabled_tiling": "true",
                    "sampling_mode.enabled_tiling.tile_count": 4},
        "editor": {"resolution": "width x height (custom)", "resolution.width": 1024}}
    changes = page.jobs[-1]["changes"]
    assert changes["editor"] == [["resolution", "width x height (custom)"], ["resolution.width", 1024]]
    assert [name for name, _value in changes["project"]][3:] == [
        "sampling_mode", "seed", "sampling_mode.use_saved_1st_pass", "sampling_mode.upscale_by",
        "sampling_mode.enabled_tiling", "sampling_mode.enabled_tiling.tile_count"]


@pytest.mark.parametrize(("option", "error"), [
    ("project.steps=4", "has no setting steps"),
    ("project.sampling_mode.upscale_by=2", "is a setting of sampling_mode dual"),
    ("editor.resolution.width=1000", "is a setting of resolution width x height (custom)"),
    ("project.project_save=keep", "project_save must be one of: new, override"),
    ("project.segment_count=2", "comes from --project-name, --start and --count"),
    ("editor.track_data={}", "the Editor's track data comes from the plan"),
    ("seed=7", "write project.NAME=VALUE or editor.NAME=VALUE"),
])
def test_apply_refuses_settings_the_nodes_do_not_take_before_changing_anything(tmp_path, option, error):
    fake, page = FakeComfy(tmp_path), template_page()
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}]})
    jobs = 0 if option.startswith(("seed", "project.segment", "editor.track")) else 1
    code, stdout, stderr = with_comfy(fake, page, jobs, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv", "--set", option)
    assert code == 2, stderr
    assert error in json.loads(stdout)["errors"][0]
    assert [job["kind"] for job in page.jobs] == ["tabs"] * jobs


def test_apply_writes_the_plans_lora_rules_and_reports_what_the_project_says(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    rules = {"version": 1, "rules": [{"id": "r1", "enabled": True, "lora": "mmh3/a.safetensors", "start_segment": 2,
                                      "segment_count": -1, "strength": 0.7, "stage": "all"}]}
    page.loras = {"rules": rules, "changed": True, "rows": [
        {"id": "r1", "index": 1, "change": "added", "lora": "mmh3/a.safetensors", "strength": 0.7, "stage": "all",
         "enabled": True, "start": 2, "end": None}]}
    fake.lora_preview = {"pending": False, "tasks": [], "conflicts": [
        {"index": 1, "stage": "first", "rows": [1, 2], "lora": "mmh3/a.safetensors"}], "rules": [
        {"id": "r1", "row": 1, "unused_reason": None, "start": 2, "end": 2, "incomplete": False},
        {"id": "r2", "row": 2, "unused_reason": "zero_strength", "start": 1, "end": 2, "incomplete": False}]}
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}, {"id": "s02", "seconds": 5}],
                                      "loras": [{"lora": "mmh3/a.safetensors", "strength": 0.7, "at": "s02"}]})
    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv")
    assert code == 0, stderr
    report = json.loads(stdout)
    _read, convert, apply = page.jobs
    # The page converts for this tab's Editor, whose Project's LoRA node the rules replace.
    assert (convert["tab"], convert["editor_id"]) == (TAB, 14)
    assert apply["changes"]["segment_loras"] == rules
    # Saved results are compared with the rules the run will use, and the Project checks them.
    assert fake.status_requests[-1]["project_snapshot"]["segment_loras"] == rules
    assert fake.lora_requests[-1]["project_snapshot"]["start_segment"] == 2
    assert report["loras"] == [{"number": 1, "id": "r1", "change": "added", "lora": "mmh3/a.safetensors",
                                "strength": 0.7, "stage": "all", "segments": [2, "end"]}]
    assert report["warnings"][-2:] == [
        "Segment 2, first stage: LoRA rows 1 and 2 both use mmh3/a.safetensors; this run stops before sampling until one goes.",
        "LoRA row 2 applies to no segment: its strength is 0."]

    # Rules that stay as they are need no write and no report.
    loras, page = page.loras, template_page()
    page.loras = {**loras, "changed": False}
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}, {"id": "s02", "seconds": 5}]})
    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv")
    assert code == 0, stderr
    assert "segment_loras" not in page.jobs[-1]["changes"] and "loras" not in json.loads(stdout)


def with_lora_node(page: FakePage, rules: dict, mode: int) -> None:
    """Feed the tab's Project from an H3 Segment LoRA node in the given ComfyUI mode."""
    project = page._node("easy multitrackProject")
    project["inputs"].append({"name": "segment_loras", "type": "H3_LORA_PLAN", "link": 900})
    page.workflow["links"].append([900, 99, 0, project["id"], len(project["inputs"]) - 1, "H3_LORA_PLAN"])
    page.workflow["nodes"].append({"id": 99, "type": "easy h3SegmentLoras", "mode": mode, "inputs": [],
                                   "outputs": [{"name": "segment_loras", "links": [900]}], "widgets_values": [json.dumps(rules)]})


def test_a_bypassed_or_muted_lora_node_gives_runs_no_rules(tmp_path):
    rules = {"version": 1, "rules": [{"id": "r1", "enabled": True, "lora": "mmh3/a.safetensors", "start_segment": 1,
                                      "segment_count": -1, "strength": 0.7, "stage": "all"}]}
    fake = FakeComfy(tmp_path)
    for mode, inactive, used in ((0, None, rules), (2, "muted", {"version": 1, "rules": []}), (4, "bypassed", {"version": 1, "rules": []})):
        page = template_page()
        with_lora_node(page, rules, mode)
        code, stdout, stderr = with_comfy(fake, page, 1, str(SCRIPTS / "plan_workflow.py"), "read", "--tab", TAB)
        assert code == 0, stderr
        assert json.loads(stdout).get("loras_inactive") == inactive
        # Saved results are compared with the rules runs use: none from a node they leave out.
        assert fake.status_requests[-1]["project_snapshot"]["segment_loras"] == used
        assert fake.status_requests[-1]["project_snapshot"]["known"] is True

    # apply still writes the plan's rules, but checks saved results without them and skips the Project's rule check.
    page = template_page()
    with_lora_node(page, rules, 2)
    page.loras = {"rules": rules, "changed": True, "rows": []}
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"id": "s01", "seconds": 5}],
                                      "loras": [{"lora": "mmh3/a.safetensors", "strength": 0.7}]})
    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv")
    assert code == 0, stderr
    assert json.loads(stdout)["loras_inactive"] == "muted"
    assert page.jobs[-1]["changes"]["segment_loras"] == rules
    assert fake.status_requests[-1]["project_snapshot"]["segment_loras"] == {"version": 1, "rules": []}
    assert fake.status_requests[-1]["project_snapshot"]["known"] is True
    assert fake.lora_requests == []


def test_loras_reads_and_replaces_the_shared_notes(tmp_path):
    fake = FakeComfy(tmp_path)
    notes = tmp_path / "loras.md"
    notes.write_text("## mmh3/style.safetensors\n- For: painterly look, strength 0.6\n", encoding="utf-8")
    code, stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "plan_workflow.py"), "loras", "--write", str(notes))
    assert code == 0, stderr
    report = json.loads(stdout)
    assert report["written"] == str(fake.records / "loras.md")
    assert report["documented"] == [{"name": "mmh3/style.safetensors", "installed": True}]
    assert report["installed_count"] == 2 and "found" not in report
    code, stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "plan_workflow.py"), "loras", "--find", "wan")
    assert code == 0, stderr
    report = json.loads(stdout)
    assert report["text"].startswith("## mmh3/style.safetensors")
    assert report["found"] == [{"name": "wan/other.safetensors", "installed": True}]


def test_read_reports_the_selected_modes_options(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    project_node = page._node("easy multitrackProject")
    set_widgets(project_node, ("sampling_mode", "dual"), ("sampling_mode.use_saved_1st_pass", True),
                ("sampling_mode.upscale_by", 1.5), ("sampling_mode.upscale_model", "minimax_h3_latent_upscaler_3d_fp16.safetensors"),
                ("sampling_mode.keep_1st_pass_audio", False), ("sampling_mode.disable_2nd_noise", False),
                ("sampling_mode.enabled_tiling", "false"), ("allow_vae_fallback", False), ("easy-media-sampling-preview", ""))
    code, stdout, stderr = with_comfy(fake, page, 1, str(SCRIPTS / "plan_workflow.py"), "read", "--tab", TAB)
    assert code == 0, stderr
    settings = json.loads(stdout)["project"]["settings"]
    assert {name: value for name, value in settings.items() if name.startswith("sampling_mode")} == {
        "sampling_mode": "dual", "sampling_mode.use_saved_1st_pass": True, "sampling_mode.upscale_by": 1.5,
        "sampling_mode.upscale_model": "minimax_h3_latent_upscaler_3d_fp16.safetensors",
        "sampling_mode.keep_1st_pass_audio": False, "sampling_mode.disable_2nd_noise": False,
        "sampling_mode.enabled_tiling": "false"}
    # The frontend's own preview widget is not a setting.
    assert settings["allow_vae_fallback"] is False and "easy-media-sampling-preview" not in settings


def test_review_versions_makes_a_sheet_for_each_take(tmp_path):
    fake = FakeComfy(tmp_path)
    fake.clips = [{"id": "s01", "index": 0, "file_path": "easy_media/projects/mv/video_0_3.mp4", "video_files": [
        {"file_path": "easy_media/projects/mv/video_0_1.mp4"}, {"file_path": "easy_media/projects/mv/video_0_3.mp4"}]}]
    fake.versions = {"tasks": [{"number": 1, "task": "s01", "active": 3, "versions": [
        {"version": 1, "video": "video_0_1.mp4"}, {"version": 3, "video": "video_0_3.mp4"}]}], "detached": []}

    async def scenario():
        app = web.Application()
        app.add_routes(fake.routes())
        async with TestClient(TestServer(app)) as client:
            return await run_script(str(SCRIPTS / "review_frames.py"), "--project", "mv", "--versions", "--user-asked",
                                    "--out", str(tmp_path / "sheets"), "--url", str(client.make_url("")))

    code, stdout, stderr = asyncio.run(scenario())
    assert code == 0, stderr
    sheets = json.loads(stdout)
    assert [(sheet["version"], sheet["active"], Path(sheet["image"]).name) for sheet in sheets] == [
        (1, False, "01-s01-v1.jpg"), (3, True, "01-s01-v3.jpg")]
    assert Path(sheets[0]["image"]).read_bytes() == b"jpeg:video_0_1.jpg"


def test_apply_reports_plan_errors_without_touching_the_tab(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    plan_path = write_plan(tmp_path, {"version": 1, "tasks": [{"seconds": 5, "images": ["D:/nowhere.png"]}]})
    code, stdout, stderr = with_comfy(fake, page, 1, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv")
    assert code == 2, stderr
    assert json.loads(stdout) == {"errors": ["task 1 images: D:/nowhere.png: D:/nowhere.png was not found"]}
    assert [job["kind"] for job in page.jobs] == ["tabs"]


def test_running_a_tab_records_the_run_and_waits_for_it(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    page._node("easy multiTrackEditor")["widgets_values"][4] = json.dumps(converted_track_data())
    set_widgets(page._node("easy multitrackProject"), ("project_name", "mv-alice"), ("segment_start_number", 2))
    code, stdout, stderr = with_comfy(fake, page, 2, str(SCRIPTS / "submit_workflow.py"), "--tab", TAB, "--until-done")
    assert code == 0, stderr
    result = json.loads(stdout)
    assert result["status"] == "queued" and result["generation"]["state"] == "success"
    assert result["record"] == {"project_name": "mv-alice", "run": 1}
    read, run = page.jobs
    assert run["kind"] == "apply" and run["queue"] is True and run["changes"] is None
    [entry] = fake.record("mv-alice", "history.json")
    assert entry["run"] == 1 and entry["prompt_id"] == "p1" and "state" not in entry
    assert (entry["start"], entry["count"], entry["plan"]) == (2, -1, "plans/run-001.json")
    # The settings the plan does not carry, by the names apply --set takes.
    assert entry["settings"]["project"]["project_save"] == "override"
    assert entry["settings"]["editor"]["resolution"] == "width x height (megapixels)"
    assert fake.record("mv-alice", "plans/run-001.json") == page.plan()


def test_project_status_reads_the_last_recorded_run(tmp_path):
    fake = FakeComfy(tmp_path)
    (fake.records / "mv-alice").mkdir(parents=True)
    (fake.records / "mv-alice/history.json").write_text(json.dumps([
        {"run": 1, "queued_at": "2026-11-09T01:00:00+08:00", "request_id": "r0", "prompt_id": "p0"},
        {"run": 2, "queued_at": "2026-11-09T02:00:00+08:00", "request_id": "r1", "prompt_id": "p1"}]), encoding="utf-8")
    # The page no longer knows r1, and no --wait is given: the state is read once.
    code, stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "submit_workflow.py"), "--project", "mv-alice")
    assert code == 0, stderr
    result = json.loads(stdout)
    assert (result["run"], result["prompt_id"], result["generation"]["state"]) == (2, "p1", "success")
    assert result["generation"]["outputs"][0]["filename"] == "mv.mp4"

    code, _stdout, stderr = with_comfy(fake, template_page(), 0, str(SCRIPTS / "submit_workflow.py"), "--project", "mv-bob")
    assert code == 1 and "No run is recorded for project mv-bob" in stderr


def test_record_keeps_any_note_file_as_the_projects_readme(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    notes = tmp_path / "notes.md"
    notes.write_text("# mv\n", encoding="utf-8")
    code, _stdout, stderr = with_comfy(fake, page, 0, str(SCRIPTS / "plan_workflow.py"), "record", str(notes), "--project", "mv")
    assert code == 0, stderr
    assert (fake.records / "mv" / "README.md").read_text(encoding="utf-8") == "# mv\n"


def test_reports_print_on_a_console_whose_code_page_lacks_their_characters(tmp_path, monkeypatch):
    # cp950 (Traditional Chinese Windows) has no 条; the report must still come out, as UTF-8.
    monkeypatch.setenv("PYTHONIOENCODING", "cp950")
    code, stdout, stderr = with_comfy(FakeComfy(tmp_path), template_page(), 0, str(SCRIPTS / "plan_workflow.py"),
                                      "tabs", "--client-id", "条")
    assert code == 2, stderr
    assert json.loads(stdout) == {"errors": ["No browser page has client_id 条; open pages: page-1"]}


def test_options_are_not_abbreviated(tmp_path):
    # submit_workflow has both --client-id and --clients, so a shortened --client cannot mean
    # one of them there; it means none of them anywhere.
    for script in ("plan_workflow.py", "submit_workflow.py"):
        args = ["tabs"] if script == "plan_workflow.py" else []
        code, _stdout, stderr = asyncio.run(run_script(str(SCRIPTS / script), *args, "--client", "page-1"))
        assert code == 2 and "error: unrecognized arguments: --client" in stderr, (script, stderr)


def test_probe_reads_lengths_and_uploads_what_the_server_cannot_see(tmp_path):
    fake = FakeComfy(tmp_path)
    song = tmp_path / "song.wav"
    song.write_bytes(b"wav")

    async def scenario():
        app = web.Application()
        app.add_routes(fake.routes())
        async with TestClient(TestServer(app)) as client:
            return await run_script(str(SCRIPTS / "plan_workflow.py"), "probe", str(song), "--url", str(client.make_url("")))

    code, stdout, stderr = asyncio.run(scenario())
    assert code == 0, stderr
    assert json.loads(stdout) == [{"file": str(song), "media_type": "audio", "seconds": 92.3}]
    assert len(fake.uploads) == 1


def test_review_is_off_unless_configured_or_asked_for(tmp_path):
    fake = FakeComfy(tmp_path)
    config = tmp_path / "config.yaml"
    config.write_text("AGENT_FRAME_REVIEW: false\n", encoding="utf-8")

    async def scenario():
        app = web.Application()
        app.add_routes(fake.routes())
        async with TestClient(TestServer(app)) as client:
            url = str(client.make_url(""))
            off = await run_script(str(SCRIPTS / "review_frames.py"), "--project", "mv", "--config", str(config), "--url", url)
            asked = await run_script(str(SCRIPTS / "review_frames.py"), "--project", "mv", "--tasks", "s02", "--user-asked",
                                     "--out", str(tmp_path / "sheets"), "--config", str(config), "--url", url)
            kept = await run_script(str(SCRIPTS / "review_frames.py"), "--project", "mv", "--tasks", "s01", "--user-asked",
                                    "--config", str(config), "--url", url)
            return off, asked, kept

    (off_code, _, off_err), (code, stdout, stderr), (kept_code, kept_out, kept_err) = asyncio.run(scenario())
    assert off_code == 2 and "Frame review is off" in off_err
    assert code == 0, stderr
    [sheet] = json.loads(stdout)
    assert sheet["task"] == "s02" and sheet["number"] == 2
    assert Path(sheet["image"]).read_bytes() == b"jpeg:s02.jpg"
    # Without --out, sheets go to the project's agent records when this machine can reach them.
    assert kept_code == 0, kept_err
    assert Path(json.loads(kept_out)[0]["image"]) == fake.records / "mv/review/01-s01.jpg"


@pytest.fixture
def submit_module():
    return _load("submit_workflow_for_wait", SCRIPTS / "submit_workflow.py")


def test_wait_reports_progress_then_the_finished_outputs(submit_module, monkeypatch):
    answers = {
        "/history/p1": [{}, {}, {"p1": {"status": {"status_str": "success", "completed": True}, "outputs": {
            "9": {"gifs": [{"filename": "mv_00001.mp4", "subfolder": "mv", "type": "output"}], "text": ["done"]}}}}],
        "/queue": [{"queue_running": [[0, "p1"]], "queue_pending": []}, {"queue_running": [], "queue_pending": [[1, "x"], [2, "p1"]]}],
    }
    monkeypatch.setattr(submit_module, "request_json", lambda _base, path, *_args, **_kwargs: answers[path].pop(0))
    monkeypatch.setattr(submit_module.time, "sleep", lambda _seconds: None)

    assert submit_module.generation_state("http://comfy", "p1") == {"state": "running"}
    assert submit_module.generation_state("http://comfy", "p1") == {"state": "pending", "ahead": 1}
    assert submit_module.wait_for_generation("http://comfy", "p1", 60) == {"state": "success", "outputs": [
        {"node": "9", "kind": "gifs", "filename": "mv_00001.mp4", "subfolder": "mv", "type": "output"}]}


def test_wait_reports_the_node_that_failed(submit_module, monkeypatch):
    entry = {"p1": {"status": {"status_str": "error", "completed": False, "messages": [
        ["execution_start", {}], ["execution_error", {"node_type": "easy multitrackProject", "exception_message": "Out of memory"}]]}}}
    monkeypatch.setattr(submit_module, "request_json", lambda *_args, **_kwargs: entry)
    assert submit_module.generation_state("http://comfy", "p1") == {
        "state": "error", "node_type": "easy multitrackProject", "message": "Out of memory"}


def test_brief_validation_requires_brief_only_for_new_prompted_tasks_and_validates_files():
    plan_mod = _load("plan_workflow_for_brief", SCRIPTS / "plan_workflow.py")
    new_prompted = {"version": 1, "tasks": [{"id": "s01", "seconds": 5, "prompt": "A woman walks in."}]}

    with pytest.raises(plan_mod.PlanError, match="missing top-level `brief`.*--skip-brief"):
        plan_mod.validate_and_strip_brief(new_prompted, existing_task_ids=set())

    # Allowed without brief: no prompt, whitespace prompt, passthrough, existing task, --from-run, --skip-brief.
    for plan, existing, kwargs in (
        ({"version": 1, "tasks": [{"id": "s01", "seconds": 5}]}, set(), {}),
        ({"version": 1, "tasks": [{"id": "s01", "seconds": 5, "prompt": "   "}]}, set(), {}),
        ({"version": 1, "tasks": [{"id": "s01", "seconds": 5, "mode": "passthrough", "prompt": "kept"}]}, set(), {}),
        (new_prompted, {"s01"}, {}),
        (new_prompted, set(), {"is_from_run": True}),
        ({**new_prompted, "brief": "ignored"}, set(), {"skip_brief": True}),
    ):
        stripped, brief = plan_mod.validate_and_strip_brief(plan, existing, **kwargs)
        assert "brief" not in stripped and brief is None

    # Empty brief object {} and arbitrary camera_mode strings are accepted; modules/optional filenames are verified.
    stripped, brief = plan_mod.validate_and_strip_brief({**new_prompted, "brief": {}}, set())
    assert "brief" not in stripped and brief == {}

    stripped, brief = plan_mod.validate_and_strip_brief(
        {**new_prompted, "brief": {"camera_mode": "follow_source", "modules": ["style-2d-anime.md"], "optional": ["lighting"]}},
        set(),
    )
    assert "brief" not in stripped
    assert brief == {"camera_mode": "follow_source", "modules": ["style-2d-anime"], "optional": ["lighting"]}

    for bad_brief, pattern in (
        ("not-an-object", "JSON object"),
        ({"camera_mode": ""}, "camera_mode"),
        ({"modules": ["does-not-exist"]}, "brief.modules"),
        ({"optional": ["does-not-exist"]}, "brief.optional"),
    ):
        with pytest.raises(plan_mod.PlanError, match=pattern):
            plan_mod.validate_and_strip_brief({**new_prompted, "brief": bad_brief}, set())


def test_apply_enforces_brief_on_new_prompted_tasks_and_supports_skip_brief(tmp_path):
    fake, page = FakeComfy(tmp_path), template_page()
    base_plan = {"version": 1, "tasks": [{"id": "s01", "seconds": 5, "prompt": "A bright street."}]}
    plan_path = write_plan(tmp_path, base_plan)

    code, stdout, stderr = with_comfy(fake, page, 1, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv")
    assert code == 2, stderr
    assert "missing top-level `brief`" in json.loads(stdout)["errors"][0]

    # --skip-brief bypasses validation for copying an already-exported plan between tabs.
    page = template_page()
    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(plan_path),
                                      "--tab", TAB, "--project-name", "mv", "--skip-brief")
    assert code == 0, stderr
    assert "brief" not in json.loads(stdout)

    # A valid brief passes, appears in the report, and is stripped before Editor conversion.
    page = template_page()
    brief_plan = write_plan(tmp_path, {**base_plan, "brief": {"camera_mode": "follow_source", "modules": []}})
    code, stdout, stderr = with_comfy(fake, page, 3, str(SCRIPTS / "plan_workflow.py"), "apply", str(brief_plan),
                                      "--tab", TAB, "--project-name", "mv")
    assert code == 0, stderr
    report = json.loads(stdout)
    assert report["brief"] == {"camera_mode": "follow_source", "modules": []}
    assert "brief" not in page.jobs[1]["plan"]
