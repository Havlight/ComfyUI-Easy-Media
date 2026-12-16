#!/usr/bin/env python3
"""Work on the workflow tabs open in ComfyUI with H3 plan files, or read the length of media files.

tabs:   the open workflow tabs of each ComfyUI page, and how many saved workflows are not open;
        --saved WORDS lists those whose key has every word (--saved alone lists them all).
read:   one tab's Project and Editor settings, tracks, segment LoRA rules, outputs and plan,
        unsaved edits included, and whether each task's saved result still matches it. A saved
        workflow is read without opening it.
apply:  PLAN.json -> the tab's Editor, Project and segment LoRA node. Files the plan names are
        copied into ComfyUI (uploaded when the server cannot read them), the page converts the
        plan with the Editor's own importer, and the Project starts at the first task whose saved
        result does not match.
        The tab changes like a person's edit (one undo step); nothing is saved to disk or queued.
        A saved workflow that is not open is opened first, as the Workflows sidebar opens it.
        --from-run N applies the plan a recorded run used instead, to restore a tab.
        --sampling single|dual|upscale also sets the Project's sampling: upscale is Dual from each
        task's saved first pass, and needs --start.
        --set project.NAME=VALUE / editor.NAME=VALUE also sets other settings, by the names read
        lists; ComfyUI checks them against the nodes before anything changes.
project: each task's saved versions: which is active, how each was made, what it continued from.
select: make one saved version the one a task uses for continuing, combining and upscaling.
record: keep a note (README.md) in the project's agent records folder.
loras:  the LoRA notes every project shares (output/easy_media/loras.md): the text, the
        LoRAs it names and whether they are installed, with what LoRA Manager keeps for them;
        --find WORDS lists installed LoRAs whose name has every word; --write FILE replaces it.
probe:  the length of video and audio files, to plan tasks around a song or clip.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# ComfyUI's embedded Python does not put a script's own folder on the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from patch_workflow import (  # noqa: E402
    WorkflowError,
    choose_editor,
    choose_project,
    load_object,
    track_data_widget,
    utf8_output,
    write_json_atomic,
)
from submit_workflow import (  # noqa: E402
    SettingsError,
    get_record,
    node_settings,
    open_workflow,
    page_job,
    put_record,
    read_tab,
    request_json,
    resolve_comfyui_url,
)

IMPORT_SUBFOLDER = "easy_media/imports"
# What apply --sampling means in Project settings.
SAMPLING_WIDGETS = {
    "single": {"sampling_mode": "single"},
    "dual": {"sampling_mode": "dual", "sampling_mode.use_saved_1st_pass": False},
    "upscale": {"sampling_mode": "dual", "sampling_mode.use_saved_1st_pass": True},
}
# Project settings apply sets from its own options: the project, and the range the run starts from.
RUN_SETTINGS = ("project_name", "segment_start_number", "segment_count")
MEDIA_FIELDS = (("images", "image"), ("videos", "video"), ("audios", "audio"))
EXTENSIONS = {
    "video": {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"},
    "audio": {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"},
}
# Copying or downloading large files happens inside one request.
RESOLVE_TIMEOUT = 900
CHUNK_SIZE = 1024 * 1024


class PlanError(ValueError):
    """A plan that cannot become a workflow; the message says what to fix."""


def media_type_of(path: str) -> str:
    extension = Path(path.split("?")[0]).suffix.lower()
    for media_type, extensions in EXTENSIONS.items():
        if extension in extensions:
            return media_type
    raise PlanError(f"{path}: unknown media type; use a video, audio or image file")


# ---------------------------------------------------------------------------
# Files the plan names
# ---------------------------------------------------------------------------

def file_references(plan: dict[str, Any]) -> list[tuple[Any, Any, str, str]]:
    """(holder, key, media type, where) for every `file` reference in the plan."""
    refs: list[tuple[Any, Any, str, str]] = []
    for number, task in enumerate(plan.get("tasks") or [], 1):
        if not isinstance(task, dict):
            continue
        for field, media_type in MEDIA_FIELDS:
            items = task.get(field)
            for index, item in enumerate(items if isinstance(items, list) else []):
                if isinstance(item, str) and item and item != "previous_frame":
                    refs.append((items, index, media_type, f"task {number} {field}"))
                elif isinstance(item, dict) and isinstance(item.get("file"), str):
                    refs.append((item, "file", media_type, f"task {number} {field}"))
    for number, track in enumerate(plan.get("tracks") or [], 1):
        if not isinstance(track, dict) or track.get("type") not in ("video", "audio"):
            continue
        for clip_number, clip in enumerate(track.get("clips") or [], 1):
            if isinstance(clip, dict) and isinstance(clip.get("file"), str):
                refs.append((clip, "file", track["type"], f"track {number} clip {clip_number}"))
    return refs


def _value(holder: Any, key: Any) -> str:
    return holder[key] if isinstance(holder, list) else holder["file"]


def _set_input(holder: Any, key: Any, path: str) -> None:
    if isinstance(holder, list):
        holder[key] = {"input": path}
    else:
        del holder["file"]
        holder["input"] = path


def _upload(base_url: str, source: Path, subfolder: str) -> str:
    """Upload one file to ComfyUI's input folder; return its input path."""
    boundary = uuid.uuid4().hex
    filename = source.name.replace('"', "_").replace("\r", "_").replace("\n", "_")
    fields = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="type"\r\n\r\ninput\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="subfolder"\r\n\r\n{subfolder}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\nfalse\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    closing = f"\r\n--{boundary}--\r\n".encode()

    def body():
        yield fields
        with source.open("rb") as handle:
            yield from iter(lambda: handle.read(CHUNK_SIZE), b"")
        yield closing

    request = Request(base_url + "/upload/image", data=body(), method="POST", headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(fields) + source.stat().st_size + len(closing)),
    })
    try:
        with urlopen(request, timeout=RESOLVE_TIMEOUT) as response:
            result = json.load(response)
    except HTTPError as error:
        raise PlanError(f"Uploading {source} failed: HTTP {error.code}: {error.read().decode('utf-8', 'replace')}") from error
    except (URLError, TimeoutError) as error:
        raise PlanError(f"Uploading {source} failed: {error}") from error
    return f"{result.get('subfolder') or subfolder}/{result['name']}"


def _content_hash(source: Path) -> str:
    digest = hashlib.sha256()
    with source.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()[:16]


def _server_cannot_read(error: str) -> bool:
    return "was not found" in error or "is not an absolute path" in error


def place_files(base_url: str, items: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Copy each {media_type, file} into ComfyUI; upload what the server cannot read.

    Returns one result per item ({input path, uploaded} or {error}) and the uploaded files.
    """
    if not items:
        return [], []
    answers = request_json(base_url, "/easy-media/plan/resolve-media",
                           {"items": [{"media_type": item["media_type"], "file": item["file"]} for item in items]},
                           timeout=RESOLVE_TIMEOUT)["results"]
    results: list[dict[str, Any]] = []
    uploaded: list[str] = []
    for item, answer in zip(items, answers):
        if "error" not in answer:
            results.append({"input": answer["file_path"]})
            continue
        local = Path(item["file"]).expanduser()
        # The agent may run in WSL, a container or on another machine than ComfyUI.
        if not item["file"].lower().startswith(("http://", "https://")) and _server_cannot_read(answer["error"]) and local.is_file():
            results.append({"input": _upload(base_url, local, f"{IMPORT_SUBFOLDER}/{_content_hash(local)}")})
            uploaded.append(str(local))
        else:
            results.append({"error": f"{item['file']}: {answer['error']}"})
    return results, uploaded


def resolve_plan_files(base_url: str, plan: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """A copy of the plan whose `file` references point at files inside ComfyUI."""
    resolved = copy.deepcopy(plan)
    refs = file_references(resolved)
    unique: dict[tuple[str, str], dict[str, str]] = {}
    for holder, key, media_type, _where in refs:
        unique.setdefault((media_type, _value(holder, key)), {"media_type": media_type, "file": _value(holder, key)})
    results, uploaded = place_files(base_url, list(unique.values()))
    by_key = dict(zip(unique, results))
    errors = []
    for holder, key, media_type, where in refs:
        result = by_key[(media_type, _value(holder, key))]
        if "error" in result:
            errors.append(f"{where}: {result['error']}")
        else:
            _set_input(holder, key, result["input"])
    if errors:
        raise PlanError("\n".join(errors))
    return resolved, uploaded


# ---------------------------------------------------------------------------
# Conversion and saved results
# ---------------------------------------------------------------------------

def convert_on_page(base_url: str, track_data: dict, editor_format: str, plan: dict,
                    client_id: str | None, timeout: float, tab: str, editor_id: int | str) -> dict:
    """The page's import of the plan for this tab's Editor: track data and, when the Editor's
    Project has a LoRA node, its rules after the import (`segment_loras`)."""
    payload = {"track_data": track_data, "format": editor_format, "plan": plan, "tab": tab, "editor_id": editor_id}
    if client_id:
        payload["client_id"] = client_id
    result = page_job(base_url, "convert", payload, timeout)
    if result["status"] == "converted":
        return result["conversion"]
    raise PlanError(f"The ComfyUI page did not convert the plan: {result.get('error') or result['status']}")


def _link_origin(workflow: dict, node: dict, input_name: str) -> dict | None | bool:
    """The node feeding an input (through reroutes); None when unlinked, False when unreadable."""
    nodes = {item.get("id"): item for item in workflow.get("nodes", []) if isinstance(item, dict)}
    links = {link[0]: link for link in workflow.get("links", []) if isinstance(link, list) and len(link) >= 5}
    current, name, seen = node, input_name, set()
    while True:
        entry = next((item for item in current.get("inputs", []) if isinstance(item, dict) and item.get("name") == name), None)
        link_id = entry.get("link") if entry else None
        if link_id is None:
            return None if current is node else False
        origin = nodes.get(links.get(link_id, [None, None])[1])
        if origin is None or id(origin) in seen:
            return False
        if origin.get("type") != "Reroute":
            return origin
        seen.add(id(origin))
        current, name = origin, (origin.get("inputs") or [{}])[0].get("name")


# ComfyUI leaves a muted or bypassed node out of the run.
INACTIVE_MODES = {2: "muted", 4: "bypassed"}


def lora_node_inactive(workflow: dict, project: dict) -> str | None:
    """"bypassed" or "muted" when the Project's H3 Segment LoRA node is left out of the run, so
    none of its rules apply."""
    lora = _link_origin(workflow, project, "segment_loras")
    if isinstance(lora, dict) and lora.get("type") == "easy h3SegmentLoras":
        return INACTIVE_MODES.get(lora.get("mode"))
    return None


def project_snapshot(workflow: dict, project: dict, settings: dict) -> dict:
    """What the Project's saved-result check needs: its LoRA rules and the sampling the run uses
    (`settings` are the Project's, after any changes)."""
    mode = settings.get("sampling_mode")
    known = all(_link_origin(workflow, project, name) is None
                for name in ("project_name", "sampling_mode", "segment_start_number", "segment_count"))
    rules: Any = {"version": 1, "rules": []}
    lora = _link_origin(workflow, project, "segment_loras")
    if lora is False or (isinstance(lora, dict) and (lora.get("type") != "easy h3SegmentLoras" or _link_origin(workflow, lora, "rules") is not None)):
        known = False
    elif isinstance(lora, dict) and lora.get("mode") not in INACTIVE_MODES:
        raw = (lora.get("widgets_values") or [None])[0]
        try:
            rules = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            known = False
        if not isinstance(rules, dict) or rules.get("version") != 1 or not isinstance(rules.get("rules"), list):
            known, rules = False, {"version": 1, "rules": []}
    if mode not in ("single", "dual", "selflift", "passthrough"):
        known, mode = False, "single"
    # Upscaling saved first passes does not redo them, so their first-stage LoRAs may differ.
    reuse = mode == "dual" and settings.get("sampling_mode.use_saved_1st_pass") is True
    return {"known": known, "segment_loras": rules,
            "recipe": {"sampling_mode": mode, **({"use_saved_1st_pass": True} if reuse else {})}}


def saved_tasks(base_url: str, project_name: str, track_data: dict, snapshot: dict) -> tuple[list[dict], set[str]]:
    """The Project's check of each task's saved result against the timeline (saved, edited,
    parent_changed, missing, pending or legacy), and the statuses that need no run."""
    result = request_json(base_url, "/easy-media/project/timeline-status",
                          {"project_name": project_name, "tracks_info": track_data, "project_snapshot": snapshot})
    # Without the LoRA settings a saved result reports "pending"; it still matches the task.
    return result["tasks"], {"saved"} if snapshot["known"] else {"saved", "pending"}


UNUSED_LORA_REASONS = {
    "zero_strength": "its strength is 0",
    "outside_timeline": "it starts after the last segment",
    "inactive_stage": "its stage is not sampled with this sampling mode",
    "passthrough": "it only covers passthrough tasks",
}


def lora_warnings(base_url: str, track_data: dict, snapshot: dict, start: int, count: int) -> list[str]:
    """What the Project's LoRA check says about the rules: the same LoRA twice in a segment's stage
    (a run that includes that segment stops before sampling) and rules that apply nowhere.
    Disabled rules are meant. The check only advises, so its failure is a warning too."""
    try:
        result = request_json(base_url, "/easy-media/project/segment-loras-preview", {
            "tracks_info": track_data, "project_snapshot": {**snapshot, "start_segment": start, "segment_count": count}})
    except RuntimeError as error:
        return [f"The Project's LoRA check could not run: {error}"]
    if result.get("pending"):
        return []
    warnings = []
    for item in result.get("conflicts", []):
        segment = item["index"] + 1
        in_run = segment >= start and (count == -1 or segment < start + count)
        stop = "this run stops before sampling until one goes" if in_run else "fix it before running that segment"
        warnings.append(f"Segment {segment}, {item['stage']} stage: LoRA rows {item['rows'][0]} and {item['rows'][1]} "
                        f"both use {item['lora']}; {stop}.")
    warnings += [f"LoRA row {rule['row']} applies to no segment: {UNUSED_LORA_REASONS[rule['unused_reason']]}."
                 for rule in result.get("rules", []) if rule.get("unused_reason") in UNUSED_LORA_REASONS]
    return warnings


def first_pass_lora_warnings(statuses: list[dict], tasks: list[dict], start: int, count: int) -> list[str]:
    """Upscaled tasks whose first-stage LoRA rules changed after their saved first pass, which the
    upscale keeps as it is."""
    numbers = {row["id"]: row["index"] for row in tasks}
    changed = sorted({numbers[task] for item in statuses if item.get("first_loras_changed")
                      if (task := item["segment_id"].split(":marker:")[0]) in numbers})
    upscaled = [number for number in changed if number >= start and (count == -1 or number < start + count)]
    if not upscaled:
        return []
    return [f"Tasks {', '.join(map(str, upscaled))}: their first-stage LoRA rules changed after the saved first pass; "
            "upscaling keeps that first pass, and the new rules apply only to new previews."]


def first_task_to_run(statuses: list[dict], reusable: set[str]) -> int | None:
    """1-based number of the first task without a usable saved result; later tasks run too."""
    pending = [item["index"] for item in statuses if item["status"] not in reusable]
    return min(pending) + 1 if pending else None


TIMING_WARNING = re.compile(r"Task (\d+): Timing adjusted\b")


def fold_timing_warnings(warnings: list[str]) -> list[str]:
    """One line for every task aligned to the frame grid; tasks[].seconds already shows the result."""
    aligned = [match.group(1) for match in map(TIMING_WARNING.match, warnings) if match]
    rest = [warning for warning in warnings if not TIMING_WARNING.match(warning)]
    if not aligned:
        return rest
    return [f"Tasks {', '.join(aligned)} were aligned to H3's frame grid; tasks[].seconds are the aligned lengths.", *rest]


def status_by_task(statuses: list[dict], reusable: set[str]) -> dict[str, str]:
    """Each task's status; a task split by markers takes the first part that needs a run."""
    by_task: dict[str, str] = {}
    for item in statuses:
        task_id = item["segment_id"].split(":marker:")[0]
        if task_id not in by_task or (by_task[task_id] in reusable and item["status"] not in reusable):
            by_task[task_id] = item["status"]
    return by_task


def tab_parts(content: dict) -> tuple[dict, dict, dict]:
    """The tab's workflow, its Project, and the Editor that feeds it."""
    workflow = content["workflow"]
    project = choose_project(workflow)
    return workflow, project, choose_editor(workflow, project)


# Output nodes that only preview: their files go to ComfyUI's temp folder, cleared on restart.
PREVIEW_OUTPUT_MODES = {"preview_only", "hide"}


def tab_summary(workflow: dict, plan: dict | None) -> dict:
    """What a run depends on besides the plan and the settings: each media track's lock and
    sound, and whether the outputs are kept."""
    tracks = [{"number": number, "type": track.get("type"), "audio_locked": track.get("audio_locked", False),
               **({"soundtrack": track["soundtrack"]} if track.get("soundtrack") else {}),
               "muted": track.get("muted", False),
               "clips": [[clip.get("start"), clip.get("end")] for clip in track.get("clips", [])]}
              for number, track in enumerate((plan or {}).get("tracks") or [], 1)]
    outputs = []
    for node in workflow.get("nodes", []):
        # Only active Easy Media video savers; a bypassed or muted node writes nothing.
        if isinstance(node, dict) and node.get("type") == "easy saveVideo" and node.get("mode", 0) not in INACTIVE_MODES:
            values = node.get("widgets_values") or []
            mode = values[1] if len(values) > 1 and isinstance(values[1], str) else "save"
            outputs.append({"id": node.get("id"), "output_mode": mode, "temp": mode in PREVIEW_OUTPUT_MODES})
    return {"tracks": tracks, "outputs": outputs}


def tabs(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    clients = request_json(base_url, "/easy-media/workflow/clients")["clients"]
    if args.client_id:
        open_ids = [client["client_id"] for client in clients]
        clients = [client for client in clients if client["client_id"] == args.client_id]
        if not clients:
            raise PlanError(f"No browser page has client_id {args.client_id}; open pages: {', '.join(open_ids) or 'none'}")
    words = args.saved.lower().split() if args.saved is not None else None
    pages = []
    for client in clients:
        result = read_tab(base_url, None, client["client_id"], args.timeout)
        saved = result.get("saved", [])
        page = {"client_id": client["client_id"], "title": client.get("title"), "tabs": result["tabs"],
                "saved_count": len(saved)}
        # A ComfyUI install can keep hundreds of workflows; list only the ones asked for.
        if words is not None:
            page["saved"] = [item for item in saved if all(word in item["key"].lower() for word in words)]
        pages.append(page)
    print(json.dumps({"pages": pages}, ensure_ascii=False, indent=2))
    return 0


def read(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    content = read_tab(base_url, args.tab, args.client_id, args.timeout)["tab"]
    workflow, project, editor = tab_parts(content)
    try:
        settings = {"project": node_settings(base_url, project)["settings"], "editor": node_settings(base_url, editor)["settings"]}
        settings_error = None
    except SettingsError as error:
        # A workflow saved without named widget values: its plan and tracks still read.
        settings, settings_error = {"project": {}, "editor": {}}, str(error)
    plan = content["plans"].get(str(editor.get("id")))
    if args.output and plan is not None:
        write_json_atomic(args.output, plan)
    track_data = track_data_widget(editor)[1]
    statuses, reusable = saved_tasks(base_url, settings["project"].get("project_name") or "", track_data,
                                     project_snapshot(workflow, project, settings["project"]))
    by_task = status_by_task(statuses, reusable)
    summary = tab_summary(workflow, plan)
    report = {
        "tab": content["key"],
        "open": content.get("open", True),
        "project": {"id": project.get("id"), "settings": settings["project"]},
        **({"settings_error": settings_error} if settings_error else {}),
        "editor": {"id": editor.get("id"), "settings": settings["editor"], "frame_rate": track_data.get("frame_rate")},
        "tasks": [{"id": task.get("id"), "seconds": task.get("seconds"), "mode": task.get("mode", "default"),
                   "continuity": task.get("continuity", "shot"), "status": by_task.get(task.get("id"), "missing"),
                   "prompt": str(task.get("prompt") or "")[:120]}
                  for task in (plan or {}).get("tasks", [])],
        "tracks": summary["tracks"],
        # The rules of the LoRA node feeding the Project, as the plan writes them (by task), or why a
        # connected LoRA node's rules cannot be read or written through the plan.
        **({"loras": plan["loras"]} if plan and "loras" in plan else {}),
        **({"loras_unavailable": error} if (error := (content.get("lora_errors") or {}).get(str(editor.get("id")))) else {}),
        # A bypassed or muted LoRA node: its rules stay in the plan, but runs use none of them.
        **({"loras_inactive": inactive} if (inactive := lora_node_inactive(workflow, project)) else {}),
        "outputs": summary["outputs"],
    }
    if args.output:
        report["plan_file"] = str(args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def recorded_run(base_url: str, project_name: str, run: str) -> tuple[dict, dict]:
    """A recorded run (run N, or "last") and the plan it used."""
    runs = json.loads(get_record(base_url, project_name, "history.json") or "[]")
    entry = runs[-1] if runs and run == "last" else next((item for item in runs if str(item.get("run")) == run), None)
    text = get_record(base_url, project_name, entry["plan"]) if entry and entry.get("plan") else None
    if text is None:
        raise PlanError(f"The records of {project_name} have no plan for run {run}")
    plan = json.loads(text)
    if not isinstance(plan, dict):
        raise PlanError(f"The plan of run {run} is not a JSON object")
    return entry, plan


def requested_settings(args: argparse.Namespace) -> dict[str, dict[str, Any]]:
    """--sampling and the --set SECTION.NAME=VALUE options, by node; ComfyUI checks the values."""
    requested: dict[str, dict[str, Any]] = {"project": dict(SAMPLING_WIDGETS.get(args.sampling, {})), "editor": {}}
    for item in args.set or []:
        target, separator, value = item.partition("=")
        section, _dot, name = target.partition(".")
        if not separator or section not in requested or not name:
            raise PlanError(f"--set {item}: write project.NAME=VALUE or editor.NAME=VALUE")
        if section == "project" and name in RUN_SETTINGS:
            raise PlanError(f"--set {item}: {name} comes from --project-name, --start and --count")
        if section == "project" and args.sampling and name in SAMPLING_WIDGETS["upscale"]:
            raise PlanError(f"--set {item}: --sampling already sets {name}")
        if section == "editor" and name == "track_data":
            raise PlanError(f"--set {item}: the Editor's track data comes from the plan")
        requested[section][name] = value
    return requested


def settings_since(recorded: dict, current: dict) -> dict:
    """Settings a recorded run used that are different now, besides the project and run range."""
    differences = {}
    for section in ("project", "editor"):
        before, now = recorded.get(section) or {}, current[section]
        changed = {name: {"run": value, "now": now.get(name)} for name, value in before.items()
                   if name not in RUN_SETTINGS and value != now.get(name)}
        if changed:
            differences[section] = changed
    return differences


SKILL_REF_DIR = Path(__file__).resolve().parent.parent / "references"
CAMERA_MODE_RE = re.compile(r"^\d+\.\s+.*?[（(]`([^`]+)`[）)]")


def _dynamic_skill_catalog() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Dynamically load valid camera modes, modules, and optional files from references/ (SSOT)."""
    modes: dict[str, str] = {}
    camera_md = SKILL_REF_DIR / "camera.md"
    if camera_md.is_file():
        for line in camera_md.read_text(encoding="utf-8").splitlines():
            m = CAMERA_MODE_RE.match(line.strip())
            if m:
                canonical = m.group(1).strip()
                modes[canonical.lower()] = canonical

    def scan_dir(sub: str) -> dict[str, str]:
        d = SKILL_REF_DIR / sub
        if not d.is_dir():
            return {}
        return {p.stem.lower(): p.stem for p in sorted(d.glob("*.md"))}

    return modes, scan_dir("modules"), scan_dir("optional")


def validate_and_strip_brief(
    plan: dict[str, Any],
    existing_task_ids: set[str],
    is_from_run: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validate top-level `brief` against live references/ files, then strip it before Editor import."""
    brief = plan.get("brief")
    tasks = plan.get("tasks") if isinstance(plan.get("tasks"), list) else []
    has_new_tasks = (not existing_task_ids) or any(
        not isinstance(t, dict) or not t.get("id") or t.get("id") not in existing_task_ids
        for t in tasks
    )
    if brief is None:
        if is_from_run or not has_new_tasks:
            return plan, None
        raise PlanError(
            "Plan is missing top-level `brief` (camera_mode, modules, optional). "
            "Read references/craft.md, references/camera.md, references/writing.md, and scan "
            "references/modules/ & references/optional/ before applying a new plan."
        )
    if not isinstance(brief, dict):
        raise PlanError("brief must be a JSON object with keys: camera_mode, modules, optional.")

    missing = [k for k in ("camera_mode", "modules", "optional") if k not in brief]
    if missing:
        raise PlanError(f"brief is missing required key(s): {', '.join(missing)}.")

    valid_modes, valid_modules, valid_optional = _dynamic_skill_catalog()

    raw_modes = brief["camera_mode"]
    mode_list = [raw_modes] if isinstance(raw_modes, str) else raw_modes
    if not isinstance(mode_list, list) or not mode_list or not all(isinstance(x, str) and x.strip() for x in mode_list):
        raise PlanError("brief.camera_mode must be a non-empty string or list of strings (see references/camera.md).")
    bad_modes = [x for x in mode_list if x.strip().lower() not in valid_modes]
    if bad_modes:
        raise PlanError(
            f"brief.camera_mode has unrecognized value(s): {', '.join(bad_modes)}. "
            "Read references/camera.md and use the exact mode name(s) defined there."
        )

    def check_file_list(field: str, raw: Any, valid: dict[str, str], folder: str) -> list[str]:
        if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
            raise PlanError(f"brief.{field} must be a list of strings (use [] if none).")
        cleaned = []
        bad = []
        for item in raw:
            key = item.strip()
            if key.lower().endswith(".md"):
                key = key[:-3]
            if key.lower() not in valid:
                bad.append(item)
            else:
                cleaned.append(valid[key.lower()])
        if bad:
            raise PlanError(
                f"brief.{field} has unknown entry(ies): {', '.join(bad)}. "
                f"Scan {folder} and use exact filenames (or [] if none)."
            )
        return cleaned

    clean_modules = check_file_list("modules", brief["modules"], valid_modules, "references/modules/")
    clean_optional = check_file_list("optional", brief["optional"], valid_optional, "references/optional/")
    clean_modes = [valid_modes[x.strip().lower()] for x in mode_list]
    clean_brief = {
        "camera_mode": clean_modes[0] if len(clean_modes) == 1 else clean_modes,
        "modules": clean_modules,
        "optional": clean_optional,
    }
    stripped = {k: v for k, v in plan.items() if k != "brief"}
    return stripped, clean_brief


def apply(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    requested = requested_settings(args)
    run_entry, plan = (recorded_run(base_url, args.project_name, args.from_run) if args.from_run
                       else ({}, load_object(args.plan, "plan")))
    key = args.tab
    if args.file:
        key = open_workflow(base_url, load_object(args.file, "workflow"), args.project_name, args.client_id, args.timeout)
    content = read_tab(base_url, key, args.client_id, args.timeout)["tab"]
    key = content["key"]
    workflow, project, editor = tab_parts(content)
    existing_plan = (content.get("plans") or {}).get(str(editor.get("id"))) or {}
    existing_task_ids = {
        t.get("id") for t in existing_plan.get("tasks", []) if isinstance(t, dict) and t.get("id")
    }
    plan, validated_brief = validate_and_strip_brief(plan, existing_task_ids, is_from_run=bool(args.from_run))

    # A run setting fed by a link keeps the link's value; the run range follows it.
    linked_run = [name for name in RUN_SETTINGS if _link_origin(workflow, project, name) is not None]

    def run_range(start: int) -> dict:
        wanted = {"project_name": args.project_name, "segment_start_number": start, "segment_count": args.count}
        return {name: value for name, value in wanted.items() if name not in linked_run}

    # Check the settings before copying files or converting; the start is set again once known.
    checked = {"project": node_settings(base_url, project, {**run_range(1), **requested["project"]}),
               "editor": node_settings(base_url, editor, requested["editor"])}
    _track_index, track_data = track_data_widget(editor)
    resolved, uploaded = resolve_plan_files(base_url, plan)
    conversion = convert_on_page(base_url, track_data, checked["editor"]["settings"].get("format"), resolved,
                                 args.client_id, args.timeout, key, editor["id"])
    report: dict[str, Any] = {"tab": key, "errors": conversion["errors"], "warnings": fold_timing_warnings(conversion["warnings"])}
    if validated_brief is not None:
        report["brief"] = validated_brief
    if uploaded:
        report["uploaded"] = uploaded
    if conversion["errors"] or conversion["track_data"] is None:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    converted = conversion["track_data"]
    # The LoRA node's rules after the import: the plan's, or the old ones moved with their tasks.
    loras = conversion.get("segment_loras")
    # The saved-result check compares against the sampling and LoRA rules the run will use;
    # a bypassed or muted LoRA node gives none, which the report says (`loras_inactive`).
    snapshot = project_snapshot(workflow, project, checked["project"]["settings"])
    inactive = lora_node_inactive(workflow, project)
    if loras and not inactive:
        snapshot["segment_loras"] = loras["rules"]
    statuses, reusable = saved_tasks(base_url, args.project_name, converted, snapshot)
    first = first_task_to_run(statuses, reusable) if args.start == "auto" else int(args.start)
    by_task = status_by_task(statuses, reusable)
    tasks = [row for row in conversion["tasks"] if row["change"] != "removed"]
    if first:
        last = None if args.count == -1 else first + args.count - 1
        outside = [str(row["index"]) for row in tasks if by_task.get(row["id"], "missing") not in reusable
                   and (row["index"] < first or (last is not None and row["index"] > last))]
        if outside:
            report["warnings"].append(
                f"Tasks {', '.join(outside)} do not match their saved results but are outside the run range.")
    if linked_run:
        report["warnings"].append(f"{', '.join(linked_run)} come from links in the workflow, so they keep the "
                                  "values the links give; the run range above may not be the one that runs.")
    if loras and snapshot["known"] and not inactive:
        report["warnings"] += lora_warnings(base_url, converted, snapshot, first or 1, args.count)
    if checked["project"]["settings"].get("sampling_mode.use_saved_1st_pass") is True:
        report["warnings"] += first_pass_lora_warnings(statuses, tasks, first or 1, args.count)
    project_changes = node_settings(base_url, project, {**run_range(first or 1), **requested["project"]})["changes"]
    editor_changes = checked["editor"]["changes"]
    applied = page_job(base_url, "apply", {
        "tab": key, "queue": False,
        "changes": {"editor_id": editor["id"], "track_data": converted, "project_id": project["id"],
                    "project": project_changes, **({"editor": editor_changes} if editor_changes else {}),
                    **({"segment_loras": loras["rules"]} if loras and loras["changed"] else {})},
        **({"client_id": args.client_id} if args.client_id else {}),
    }, args.timeout)
    if applied["status"] != "applied":
        raise RuntimeError(f"The ComfyUI page did not change the tab: {applied.get('error') or applied['status']}")
    changed = {"project": {name: value for name, value in project_changes if name not in RUN_SETTINGS},
               "editor": dict(editor_changes)}
    recorded = run_entry.get("settings")
    since = settings_since(recorded, {section: result["settings"] for section, result in checked.items()}) if recorded else {}
    report = {
        "tab": key,
        **({"opened": True} if applied.get("opened") else {}),
        "project_name": args.project_name,
        **({"sampling": args.sampling} if args.sampling else {}),
        # Only the settings asked for; the rest stay as the tab has them.
        **({"settings": {section: values for section, values in changed.items() if values}}
           if any(changed.values()) else {}),
        **({"settings_since_run": since} if since else {}),
        # Nothing to run when every task's saved result matches it.
        "run": {"start": first, "count": args.count} if first else {"nothing_to_run": True},
        **{name: value for name, value in report.items() if name != "tab"},
        "tasks": [{"number": row["index"], "id": row["id"], "seconds": row["seconds"], "mode": row["mode"],
                   "continuity": row["continuity"], "labels": row.get("labels") or {},
                   "status": by_task.get(row["id"], "missing")} for row in tasks],
        "tracks": [{"number": row["index"], "type": row["type"], "audio_locked": row["audioLocked"],
                    **({"soundtrack": row["soundtrack"]} if row.get("soundtrack") else {}), "muted": row["muted"],
                    "clips": row["clips"]} for row in conversion["tracks"] if row["change"] != "removed"],
        # The LoRA node's rules when the plan lists them or they moved with their tasks.
        **({"loras": [lora_row(row) for row in loras["rows"]]}
           if loras and ("loras" in plan or loras["changed"]) else {}),
        # As in read: the rules are written, but runs and statuses use none of them.
        **({"loras_inactive": inactive} if inactive else {}),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def lora_row(row: dict) -> dict:
    """One rule as apply reports it: its row, what changed, and the segments it covers."""
    return {"number": row["index"], "id": row["id"], "change": row["change"], "lora": row["lora"],
            "strength": row["strength"], "stage": row["stage"], **({} if row["enabled"] else {"enabled": False}),
            "segments": [row["start"], row["end"] if row["end"] is not None else "end"]}


def project(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    result = request_json(base_url, f"/easy-media/project/versions?{urlencode({'project_name': args.name})}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def select(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    request_json(base_url, "/easy-media/project/video", {
        "project_name": args.name, "segment_index": args.task - 1, "version": args.version}, method="PATCH")
    # Later tasks that continued from another version of this task are stale now.
    result = request_json(base_url, f"/easy-media/project/versions?{urlencode({'project_name': args.name})}")
    print(json.dumps({"selected": {"task": args.task, "version": args.version}, **result}, ensure_ascii=False, indent=2))
    return 0


def record(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    # The project's one note; whatever the local file is called, it is kept as README.md.
    path = put_record(base_url, args.project, "README.md", args.file.read_text(encoding="utf-8"))
    print(json.dumps({"path": path}, ensure_ascii=False, indent=2))
    return 0


def loras(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    written = {}
    if args.write:
        written = {"written": request_json(base_url, "/easy-media/agent/loras",
                                           {"text": args.write.read_text(encoding="utf-8")})["path"]}
    query = f"?{urlencode({'find': args.find})}" if args.find is not None else ""
    print(json.dumps({**written, **request_json(base_url, f"/easy-media/agent/loras{query}")}, ensure_ascii=False, indent=2))
    return 0


def probe(args: argparse.Namespace) -> int:
    base_url = resolve_comfyui_url(args.url, args.config)
    items = [{"media_type": media_type_of(path), "file": path} for path in args.files]
    answers = []
    for item in items:
        # Read the file where it is when the server can; upload it only when it cannot.
        answer = request_json(base_url, "/easy-media/plan/resolve-media",
                              {"items": [{"media_type": item["media_type"], "local": item["file"], "probe": True}]})["results"][0]
        if "error" in answer and _server_cannot_read(answer["error"]):
            placed, _ = place_files(base_url, [item])
            if "error" in placed[0]:
                raise PlanError(placed[0]["error"])
            answer = request_json(base_url, "/easy-media/plan/resolve-media", {"items": [
                {"media_type": item["media_type"], "input": placed[0]["input"], "probe": True}]})["results"][0]
        if "error" in answer:
            raise PlanError(f"{item['file']}: {answer['error']}")
        answers.append({"file": item["file"], "media_type": item["media_type"], "seconds": answer.get("duration"),
                        **({"has_audio": answer.get("has_audio")} if item["media_type"] == "video" else {})})
    print(json.dumps(answers, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    tabs_parser = commands.add_parser("tabs", help="List the workflow tabs open in each ComfyUI page")
    tabs_parser.add_argument("--saved", nargs="?", const="", metavar="WORDS",
                             help="Also list the saved workflows not open whose key has every word (all of them without words)")
    read_parser = commands.add_parser("read", help="Read one tab's Project, Editor and plan")
    read_parser.add_argument("--tab", required=True, help="A tab or saved workflow: its key as listed by the tabs command, or a name only one has")
    read_parser.add_argument("-o", "--output", type=Path, help="Write the tab's plan here")
    apply_parser = commands.add_parser("apply", help="Apply a plan to a tab's Editor and Project")
    apply_parser.add_argument("plan", type=Path, nargs="?", help="The plan file (or use --from-run)")
    apply_parser.add_argument("--from-run", metavar="N", help='Apply the plan recorded run N (or "last") used')
    source = apply_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--tab", help="A tab or saved workflow: its key as listed by the tabs command, or a name only one has")
    source.add_argument("--file", type=Path, help="A workflow file to open as a new, unsaved copy first; use --tab for workflows saved in ComfyUI")
    apply_parser.add_argument("--project-name", required=True)
    apply_parser.add_argument("--start", default="auto",
                              help='"auto" (first task whose saved result does not match) or a 1-based task number')
    apply_parser.add_argument("--count", type=int, default=-1, help="Tasks to run from the start; -1 runs the rest")
    apply_parser.add_argument("--sampling", choices=sorted(SAMPLING_WIDGETS),
                              help="Also set the Project's sampling: single (preview), dual, or upscale "
                                   "(Dual from each task's saved first pass; needs --start)")
    apply_parser.add_argument("--set", action="append", metavar="NODE.NAME=VALUE",
                              help="Also set a Project or Editor setting by its name in `read`, such as "
                                   "project.seed=7 or editor.resolution.width=1024; repeat for more")
    project_parser = commands.add_parser("project", help="List each task's saved versions")
    project_parser.add_argument("--name", required=True, help="The project_name")
    select_parser = commands.add_parser("select", help="Make one saved version the one a task uses")
    select_parser.add_argument("--name", required=True, help="The project_name")
    select_parser.add_argument("--task", type=int, required=True, help="The task number, from 1")
    select_parser.add_argument("--version", type=int, required=True, help="The version number, as the project command lists it")
    record_parser = commands.add_parser("record", help="Replace the project's note (README.md in its agent records) with a file")
    record_parser.add_argument("file", type=Path)
    record_parser.add_argument("--project", required=True)
    loras_parser = commands.add_parser("loras", help="Read or replace the LoRA notes every project shares")
    loras_parser.add_argument("--find", nargs="?", const="", metavar="WORDS",
                              help="Also list installed LoRAs whose name has every word (all of them without words)")
    loras_parser.add_argument("--write", type=Path, metavar="FILE", help="Replace the notes with this Markdown file")
    probe_parser = commands.add_parser("probe", help="Print the length of video and audio files")
    probe_parser.add_argument("files", nargs="+")
    for sub in (tabs_parser, read_parser, apply_parser):
        sub.add_argument("--client-id", help="The ComfyUI page, when several are open")
        sub.add_argument("--timeout", type=float, default=150, help="Seconds to wait for the page")
    for sub in (tabs_parser, read_parser, apply_parser, project_parser, select_parser, record_parser, loras_parser,
                probe_parser):
        sub.allow_abbrev = False
        sub.add_argument("--url", help="Override config.yaml COMFYUI_URL (fallback: http://127.0.0.1:8188)")
        sub.add_argument("--config", type=Path, help="Path to the Easy Media config.yaml")
    return parser


def main() -> int:
    utf8_output()
    args = build_parser().parse_args()
    if args.command == "apply" and args.start != "auto" and not (args.start.isdigit() and int(args.start) >= 1):
        print('--start must be "auto" or a task number from 1', file=sys.stderr)
        return 1
    if args.command == "apply" and (args.plan is None) == (args.from_run is None):
        print("give a plan file or --from-run, not both", file=sys.stderr)
        return 1
    if args.command == "apply" and args.sampling == "upscale" and args.start == "auto":
        print("an upscale run needs --start: the first task whose saved first pass to upscale", file=sys.stderr)
        return 1
    if args.command == "select" and (args.task < 1 or args.version < 0):
        print("--task counts from 1 and --version is a listed version number", file=sys.stderr)
        return 1
    commands = {"tabs": tabs, "read": read, "apply": apply, "project": project, "select": select,
                "record": record, "loras": loras, "probe": probe}
    try:
        return commands[args.command](args)
    except (PlanError, WorkflowError, SettingsError) as error:
        # Problems to fix in the plan or tab, reported like the page's own errors.
        print(json.dumps({"errors": str(error).splitlines()}, ensure_ascii=False, indent=2))
        return 2
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
