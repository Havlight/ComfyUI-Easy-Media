"""Internal native H3 graph boundaries: prepare, sample result, view and publish."""
from __future__ import annotations

import json
import logging
from copy import deepcopy
import tempfile
from pathlib import Path
from typing import Any

import folder_paths
import torch
from comfy_api.latest import io

from ..utils.h3_native import (
    anchor_stage_compatible, native_lead_in_media, new_native_metadata, prepare_native_canvas,
    slice_native_context, stamp_native_result, trim_native_media, validate_native_latent,
)
from ..utils.h3_native_artifacts import (
    commit_native_generation, file_checksum, load_native_latent, media_version_id, native_child_path,
    read_native_manifest, refresh_native_dependencies,
)
from ..utils.h3_native_lock import freeze_native_audio, validate_native_locked_video
from ..utils.h3_lora_preflight import preflight_project_loras, task_lora_recipe, upstream_lora_warnings
from ..utils.h3_native_sources import encode_native_seed, read_delivered_seed
from ..utils.h3_native_timing import ANCHOR_MODE, NativePlanError, NativeTaskPlan, compile_native_plan
from ..utils.h3_native_preflight import (
    generation_snapshot, native_stage_layout, parent_stage_labels, preflight_native_sources, run_source,
    validate_parent_range,
)
from ..utils.h3_project import compact_h3_task_segments, safe_h3_project_name, save_h3_audio
from ..utils.h3_previous_frame import save_tail_image
from .minimax import _h3_project_source_path, _notify_multitrack_project_refresh

TYPE_TRACKS_INFO = io.Custom(io_type="TRACKS_INFO")


def _project_directory(project_name: str) -> Path:
    return Path(folder_paths.get_output_directory()).resolve() / "easy_media" / "projects" / safe_h3_project_name(project_name)


def _native_model_adapter(model: Any) -> str:
    inner = getattr(model, "model", None)
    config = getattr(inner, "model_config", None)
    latent_format = getattr(inner, "latent_format", None)
    if type(config).__name__ != "MiniMaxH3" or type(latent_format).__name__ != "MiniMaxH3AV":
        raise NativePlanError("MODEL_ADAPTER", "Native H3 requires the verified ComfyUI MiniMaxH3 / MiniMaxH3AV adapter.")
    return "comfy-minimax-h3-av-v1"


class EasyH3NativePreflight(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativePreflight", display_name="H3 Run Preflight",
            category="EasyUse/H3/dev", is_dev_only=True, not_idempotent=True,
            inputs=[TYPE_TRACKS_INFO.Input("tracks_info"), io.String.Input("project_name"),
                    io.String.Input("config_json"), io.Model.Input("model"), io.Model.Input("second_model", optional=True),
                    io.Sigmas.Input("sigmas", optional=True), io.Sigmas.Input("second_sigmas", optional=True),
                    io.Sigmas.Input("context_second_sigmas", optional=True), io.Vae.Input("vae"), io.Vae.Input("audio_vae"),
                    io.AnyType.Input("project_static", optional=True)],
            outputs=[io.AnyType.Output("run_state")])

    @classmethod
    def execute(cls, tracks_info: dict[str, Any], project_name: str, config_json: str,
                model: Any, vae: Any, audio_vae: Any, second_model: Any = None,
                sigmas: torch.Tensor | None = None, second_sigmas: torch.Tensor | None = None,
                context_second_sigmas: torch.Tensor | None = None, project_static: Any = None) -> io.NodeOutput:
        from ..utils.h3_project import h3_task_entries, h3_task_is_passthrough, h3_task_type, h3_generation_mode, h3_locked_video_track
        from ..utils.h3_previous_frame import previous_frame_position
        from .project import EasyH3ProjectStaticPrepare
        from .basic import MultiTrackTaskOutput

        config = json.loads(config_json)
        recipe = config['recipe']
        selected = config['selected']
        plans = compile_native_plan(tracks_info)
        entries = h3_task_entries(tracks_info)
        contents = [entry.get('task', {}).get('content', {}) for entry in entries]
        passthrough = {i for i in selected if recipe['sampling_mode'] == 'passthrough' or h3_task_is_passthrough(entries[i])}
        previous_frames = {i for i in selected if i not in passthrough and previous_frame_position(contents[i]) is not None}
        _native_model_adapter(model)
        if second_model is not None:
            _native_model_adapter(second_model)
        if vae is None or audio_vae is None:
            raise NativePlanError('VAE_COMPONENT', 'The first loader must provide video and audio VAEs.')
        if int(getattr(audio_vae, 'audio_sample_rate', 32000)) % 40:
            raise NativePlanError('LOCK_ADAPTER', 'The audio VAE must use an integer number of samples per latent tick.')
        if recipe['sampling_mode'] == 'selflift' and not (0.25 <= recipe['lowres_scale'] <= 1 and 0 < recipe['transition_ratio'] < 1):
            raise NativePlanError('SELFLIFT_CONFIG', 'SelfLift needs lowres_scale between 0.25 and 1, and transition_ratio between 0 and 1.')
        if any(i not in passthrough for i in selected):
            for name, schedule, required in (
                ('first', sigmas, not recipe.get('use_saved_1st_pass')),
                ('second', second_sigmas, config['run_second_pass']),
                ('context second', context_second_sigmas, config['has_context_second_pass']),
            ):
                if not required and schedule is None:
                    continue
                if (not isinstance(schedule, torch.Tensor) or schedule.ndim != 1 or schedule.numel() < 2
                        or not torch.isfinite(schedule).all() or torch.any(schedule < 0)
                        or torch.any(schedule[1:] > schedule[:-1]) or not schedule[0] > schedule[-1]):
                    raise NativePlanError('SCHEDULE', f'The {name} schedule must be finite, nonnegative and descending.')
            if (config['run_second_pass'] or recipe['sampling_mode'] == 'selflift') and recipe['upscale_model'] != 'None':
                if not folder_paths.get_full_path('latent_upscale_models', recipe['upscale_model']):
                    raise NativePlanError('UPSCALER_MISSING', 'The selected latent upscaler is unavailable.')
        directory = _project_directory(project_name)
        manifest = read_native_manifest(directory)
        from ..utils.h3_native_status import native_timeline_status
        loras = preflight_project_loras(tracks_info, config.get('segment_loras'), recipe,
                                       selected, model, second_model if second_model is not None else model)
        status = {item['segment_id']: item['status'] for item in native_timeline_status(
            tracks_info, manifest, loras['effects'], bool(recipe.get('use_saved_1st_pass')))}
        if recipe.get('use_saved_1st_pass'):
            from ..utils.h3_native_status import saved_first_pass_edits, saved_first_pass_lora_changes
            upscaled = [i for i in selected if i not in passthrough]
            edits = saved_first_pass_edits(tracks_info, manifest, upscaled)
            if edits:
                raise NativePlanError('SAVED_FIRST_PASS_EDITED', '\n' + '\n'.join(edits))
            changed = saved_first_pass_lora_changes(tracks_info, manifest, upscaled, loras['effects'])
            if changed:
                logging.warning('H3 native: the first-stage segment LoRAs of task(s) %s changed after their saved '
                                'first pass; upscaling keeps that first pass, and the new rules apply to the next '
                                'preview.', ', '.join(map(str, changed)))
        selected_ids = {plans[i].segment_id for i in selected}
        # A continuation reads its predecessor's saved latent, so content, source and
        # LoRA edits to unselected ancestors do not block it; include a task to redo it.
        # Range, stage, size and stale-version mismatches still fail in the source preflight.
        reused = [index + 1 for index in loras['required']
                  if plans[index].segment_id not in selected_ids
                  and status.get(plans[index].segment_id) in {'edited', 'parent_changed'}]
        if reused:
            logging.warning('H3 native: reusing saved task(s) %s although their timeline settings changed; '
                            'include them in the run to regenerate them.', ', '.join(map(str, reused)))
        state = preflight_native_sources(directory, manifest, plans, selected,
                                         recipe, previous_frames, contents, passthrough)
        # Resolve every task's references before the first sampler. Reuse the
        # static preparation cache when each task executes later.
        errors = []
        if project_static is not None:
            for index in selected:
                try:
                    plan = plans[index]
                    prepared = EasyH3ProjectStaticPrepare.execute(project_static=project_static,
                        task_index=index, task_start_frame=plan.start_frame,
                        task_duration_frames=plan.end_frame-plan.start_frame, fps=24,
                        generation_mode='reference' if index in passthrough else h3_generation_mode(h3_task_type(entries[index], tracks_info)))
                    task_info = prepared.result[1]
                    output = MultiTrackTaskOutput.execute(tracks_info=task_info, task_index=index, prompt_format='default').result
                    from .minimax import MAX_REF_IMAGES, MAX_REF_VIDEOS, MAX_REF_AUDIOS
                    for label, values, limit in (('image', output[4], MAX_REF_IMAGES),
                                                 ('audio', output[5], MAX_REF_AUDIOS), ('video', output[6], MAX_REF_VIDEOS)):
                        count = len(values) + int(label == 'image' and index in previous_frames)
                        if count > limit and (h3_generation_mode(h3_task_type(entries[index], tracks_info)) == 'reference' or output[5] or output[6] or index in previous_frames):
                            raise NativePlanError('REFERENCE_LIMIT', f'Too many {label} references: {count}; maximum {limit}.')
                    locked_video = h3_locked_video_track(entries[index], tracks_info)
                    if locked_video is not None and index not in passthrough:
                        raw_info = EasyH3NativeLockedVideoInfo.execute(task_info, json.dumps(plan.as_dict()), locked_video['id']).result[0]
                        raw_videos = MultiTrackTaskOutput.execute(tracks_info=raw_info, task_index=0, prompt_format='default').result[6]
                        if not raw_videos:
                            raise NativePlanError('LOCK_VIDEO_SOURCE', 'The locked video has no readable source.')
                        for video in raw_videos:
                            validate_native_locked_video(video, plan.raw_frames)
                except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
                    errors.append(f'Task {index + 1}: {error}')
        if errors:
            raise NativePlanError('PREFLIGHT_MEDIA', '\n' + '\n'.join(errors))
        state['segment_loras'] = loras
        loras['warnings'] = upstream_lora_warnings(loras, config.get('upstream_loras', {}))
        for warning in loras['warnings']:
            logging.warning('Segment LoRA %s, %s stage, tasks %s is also present upstream; strengths are additional.',
                            warning['lora'], warning['stage'], warning['tasks'])
        try:
            from server import PromptServer
            PromptServer.instance.send_sync('easy_media_segment_loras_resolved', {
                'project_name': project_name, 'project_node_id': config.get('project_node_id', ''),
                'tasks': loras['tasks'], 'rules': loras['rules'], 'conflicts': loras['conflicts'],
                'warnings': loras['warnings'],
            })
        except (ImportError, AttributeError, RuntimeError) as error:
            logging.warning('Unable to publish segment LoRA summary: %s', error)
        return io.NodeOutput(state)


class EasyH3NativePrepare(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativePrepare", display_name="H3 Native Prepare",
                         category="EasyUse/H3/dev", is_dev_only=True, not_idempotent=True,
                         inputs=[io.Latent.Input("latent"), io.Model.Input("model"),
                                 io.Model.Input("second_model", optional=True), io.String.Input("project_name"),
                                 io.String.Input("plan_json"), io.String.Input("recipe_json"),
                                 io.Sigmas.Input("sigmas", optional=True), io.Sigmas.Input("second_sigmas", optional=True),
                                 io.Vae.Input("vae", optional=True), io.Vae.Input("audio_vae", optional=True),
                                 io.String.Input("previous_frame_source", optional=True),
                                 io.AnyType.Input("previous", optional=True), io.AnyType.Input("run_state", optional=True)],
                         outputs=[io.Latent.Output("latent"), io.Latent.Output("high_context"),
                                  io.Latent.Output("low_context"), io.AnyType.Output("native_state"),
                                  io.Latent.Output("high_anchor"), io.Latent.Output("low_anchor")])

    @classmethod
    def execute(cls, latent: dict[str, Any], model: Any, project_name: str, plan_json: str,
                recipe_json: str, second_model: Any = None, previous: Any = None,
                sigmas: torch.Tensor | None = None, second_sigmas: torch.Tensor | None = None,
                vae: Any = None, audio_vae: Any = None, previous_frame_source: str | None = None, run_state: dict[str, Any] | None = None) -> io.NodeOutput:
        del previous
        adapter = _native_model_adapter(model)
        if second_model is not None:
            _native_model_adapter(second_model)
        plan = NativeTaskPlan(**json.loads(plan_json))
        recipe = {**json.loads(recipe_json), "adapter": adapter}
        if run_state is not None and 'segment_loras' in run_state:
            task = next(item for item in run_state['segment_loras']['tasks'] if item['segment_id'] == plan.segment_id)
            recipe.update(task_lora_recipe(task))
        first_pass = None
        if recipe.get("use_saved_1st_pass"):
            first_pass = (run_state or {}).get("first_pass", {}).get(plan.segment_id)
            if first_pass is None:
                raise NativePlanError("SAVED_FIRST_PASS", "The run preflight selected no saved first pass for this task.", plan.segment_id)
            # The second pass keeps the first pass's seed, and the version records which first pass it upscaled.
            recipe.update(seed=first_pass["seed"], first_pass_generation=first_pass["generation"])
            # It also records the LoRAs that first pass was sampled with; this run's first-stage rules
            # apply to the next first pass, not to the saved one.
            for key in ("segment_loras", "segment_lora_files"):
                stages = {stage: rules for stage, rules in recipe.get(key, {}).items() if stage != "first"}
                if first_pass.get("loras", {}).get(key):
                    stages = {"first": first_pass["loras"][key], **stages}
                if stages or key in recipe:
                    recipe[key] = stages
        recipe["model_patch_revision"] = str(getattr(model, "patches_uuid", "unavailable"))
        recipe["second_model_patch_revision"] = str(getattr(second_model, "patches_uuid", "unavailable"))
        for key, schedule in (("sigmas", sigmas), ("second_sigmas", second_sigmas)):
            if schedule is not None:
                if schedule.ndim != 1 or schedule.numel() < 2 or not torch.isfinite(schedule).all():
                    raise NativePlanError("SCHEDULE", "Sampling schedules must be finite one-dimensional sigma sequences.")
                recipe[key] = schedule.detach().cpu().tolist()
        mode = recipe["sampling_mode"]
        layout = native_stage_layout(recipe)
        high_stage, high_size = layout["high"]
        low_stage = layout.get("low", (None, None))[0]
        high_source = low_source = None
        high_parent = low_parent = None
        if plan.parent_segment_id:
            directory = _project_directory(project_name)
            manifest = read_native_manifest(directory)
            refresh_native_dependencies(manifest)
            source = (run_source(run_state, plan.parent_segment_id) if run_state is not None
                      else generation_snapshot(manifest, plan.parent_segment_id))
            generation_id, generation = source["generation"], source["record"]
            descriptors = generation.get("native", {})
            seed_window = None
            imported_parent = False

            def load_stage(label: str, stage: str, size: tuple[int, int]) -> dict[str, Any]:
                nonlocal seed_window, imported_parent
                mismatch = None
                for source_label in parent_stage_labels(recipe, label):
                    if source_label not in descriptors:
                        continue
                    saved = load_native_latent(directory, descriptors[source_label])
                    if recipe.get("parent_plan"):
                        validate_parent_range(validate_native_latent(saved), NativeTaskPlan(**recipe["parent_plan"]))
                    if source_label == label == "high":
                        imported_parent = validate_native_latent(saved)["source_kind"] == "imported_seed"
                    try:
                        sliced = slice_native_context(saved, plan, stage, size)
                        if label == "low" and high_source is not None and sliced["h3_native_slice"]["audio_origin_units"] != high_source["h3_native_slice"]["audio_origin_units"]:
                            raise NativePlanError("STAGE_CLOCK", "The saved low stage uses a different audio clock from the selected high source.")
                        return saved
                    except NativePlanError as error:
                        if error.code not in {"STAGE_MISMATCH", "SIZE_MISMATCH", "STAGE_CLOCK"}:
                            raise
                        mismatch = error
                if mismatch is not None and not imported_parent and not recipe.get("allow_vae_fallback"):
                    raise mismatch
                kind = "imported_seed" if imported_parent else "rebuilt_generated"
                if kind == "rebuilt_generated" and not recipe.get("allow_vae_fallback"):
                    raise NativePlanError("VAE_FALLBACK_REQUIRED", f"The predecessor has no {label} native source. Regenerate it or allow VAE fallback.", plan.segment_id)
                if vae is None or audio_vae is None or "parent_plan" not in recipe:
                    raise NativePlanError("SOURCE_ADAPTER", "A delivered source rebuild needs the declared predecessor plan and first loader's VAEs.")
                if not generation.get("video"):
                    raise NativePlanError("SOURCE_ADAPTER", "This saved version has no completed delivered video to rebuild; regenerate it.")
                source_plan = NativeTaskPlan(**recipe["parent_plan"])
                path = native_child_path(directory, generation["video"])
                if source.get("video_sha256") and file_checksum(path) != source["video_sha256"]:
                    raise NativePlanError("SOURCE_CHANGED", "The delivered source changed after preflight.", plan.segment_id)
                if seed_window is None:
                    seed_window = read_delivered_seed(path, source_plan.end_frame - source_plan.start_frame)
                seed_recipe = {**recipe, "source_file": path.name, "source_sha256": file_checksum(path), "source_generation": generation_id}
                return encode_native_seed(*seed_window, vae, audio_vae, source_plan,
                    "imported_seed" if imported_parent else stage, seed_recipe,
                    size[1] * 16, size[0] * 16, kind, bool(recipe.get("allow_vae_fallback")),
                    dependency_id=media_version_id(plan.parent_segment_id, generation_id, generation),
                    native_audio_context=high_source if label == "low" else None)

            full_high = load_stage("high", high_stage, high_size)
            high_parent = validate_native_latent(full_high)
            imported_parent = high_parent["source_kind"] == "imported_seed"
            expected_parent = recipe.get("parent_plan", {})
            if (high_parent["end_frame"] != plan.start_frame
                    or (expected_parent and any(high_parent[key] != expected_parent[key] for key in ("start_frame", "end_frame")))):
                raise NativePlanError("PARENT_RANGE", "The predecessor's delivered range changed; regenerate it before continuing.", plan.segment_id)
            high_source = slice_native_context(full_high, plan, high_stage, high_size)
            if low_stage and first_pass is None:
                low_size = layout["low"][1]
                full_low = load_stage("low", low_stage, low_size)
                low_parent = validate_native_latent(full_low)
                low_source = slice_native_context(full_low, plan, low_stage, low_size)
            else:
                low_source = high_source
        high_anchor = low_anchor = None
        anchor_ids: dict[str, str] = {}
        if plan.anchor_segment_id:
            from ..modules.motion_context.anchor import anchor_keystone_latent
            from ..utils.h3_anchor import anchor_drawn_from

            directory = _project_directory(project_name)
            source = (run_source(run_state, plan.anchor_segment_id) if run_state is not None
                      else generation_snapshot(read_native_manifest(directory), plan.anchor_segment_id))
            anchor_descriptors = source["record"].get("native", {})

            def load_anchor(label: str, stage: str, size: tuple[int, int]) -> dict[str, Any]:
                for source_label in parent_stage_labels(recipe, label):
                    if source_label not in anchor_descriptors:
                        continue
                    saved = load_native_latent(directory, anchor_descriptors[source_label])
                    meta = validate_native_latent(saved)
                    if anchor_stage_compatible(meta["stage"], stage) and tuple(saved["samples"].unbind()[0].shape[-2:]) == size:
                        anchor_ids[label] = meta["artifact_id"]
                        return {"samples": anchor_keystone_latent(saved, anchor_drawn_from(meta))}
                raise NativePlanError("ANCHOR_SOURCE", "The anchor task has no version of this stage at this size; "
                                      "run it in this sampling mode first.", plan.segment_id)

            high_anchor = load_anchor("high", high_stage, high_size)
            if low_stage and first_pass is None:
                low_anchor = load_anchor("low", low_stage, layout["low"][1])
        reasons = tuple(recipe.get("fallback_reasons", []))
        high_meta = new_native_metadata(plan, high_stage, recipe, high_parent, reasons)
        if first_pass is not None:
            # The saved first pass keeps its identity, so tasks continued from it stay valid.
            low_meta = deepcopy(first_pass["meta"])
            if (low_meta["audio_origin_units"], low_meta["audio_ticks"]) != (high_meta["audio_origin_units"], high_meta["audio_ticks"]):
                raise NativePlanError("STAGE_CLOCK", "The saved first pass and the second pass use different audio clocks; run this task with single again.", plan.segment_id)
            for item in low_meta.get("fallback_history", []):
                if item not in high_meta["fallback_history"]:
                    high_meta["fallback_history"].append(item)
        else:
            low_meta = new_native_metadata(plan, low_stage, recipe, low_parent, reasons) if low_stage else None
        if low_meta is not None and low_parent is not None:
            if low_meta["audio_origin_units"] != high_meta["audio_origin_units"] or low_meta["audio_ticks"] != high_meta["audio_ticks"]:
                raise NativePlanError("STAGE_CLOCK", "The two stages use different audio clocks; regenerate their shared predecessor.")
            high_meta["reference_artifact_ids"] = [low_parent["artifact_id"]]
            for item in low_parent.get("fallback_history", []):
                if item not in high_meta["fallback_history"]:
                    high_meta["fallback_history"].append(item)
        # A version made with an anchor depends on the anchor's version, like on its parent.
        for label, metadata in (("high", high_meta), ("low", low_meta if first_pass is None else None)):
            if metadata is not None and label in anchor_ids:
                metadata.setdefault("reference_artifact_ids", []).append(anchor_ids[label])
        if plan.continuity_mode == ANCHOR_MODE and plan.context_frames:
            from ..utils.h3_anchor import anchor_held_frames

            # The Anchor stage holds as much of the overlap as its predecessor allows (see
            # anchor_held_frames); a task anchored to this one takes its keystone after those frames.
            for metadata, parent in ((high_meta, high_parent), (low_meta if first_pass is None else None, low_parent)):
                if metadata is not None and parent is not None:
                    metadata["anchor_held_frames"] = anchor_held_frames(parent["source_kind"])
        state = {"high": high_meta, "low": low_meta}
        if previous_frame_source:
            identity = json.loads(previous_frame_source)
            manifest = read_native_manifest(_project_directory(project_name))
            segment = next((item for item in manifest.get("segments", {}).values()
                            if identity.get("segment_id") and item.get("segment_id") == identity["segment_id"]),
                           manifest.get("segments", {}).get(str(identity["segment_index"]), {}))
            record = segment.get("generations", {}).get(str(identity["generation"]), {})
            if record.get("video") != identity["video"]:
                raise NativePlanError("REFERENCE_VERSION", "The previous-frame version changed during preparation.")
            dependency = media_version_id(segment.get("segment_id", recipe["previous_segment_id"]), identity["generation"], record)
            for metadata in (high_meta, low_meta):
                if metadata is not None:
                    metadata.setdefault("reference_artifact_ids", []).append(dependency)
                    metadata["previous_frame_source"] = identity
                    for ancestor in record.get("fallback_history", []):
                        if ancestor not in metadata["fallback_history"]:
                            metadata["fallback_history"].append(ancestor)
        return io.NodeOutput(prepare_native_canvas(latent, high_meta), high_source, low_source, state,
                             high_anchor, low_anchor)


class EasyH3NativeDriftModel(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeDriftModel", display_name="H3 Native Drift Stage", category="EasyUse/H3/dev",
                         is_dev_only=True, inputs=[io.Model.Input("model"), io.Latent.Input("latent"), io.Sigmas.Input("sigmas"),
                                                   io.Int.Input("seam_taper_steps", default=4, min=0, max=12, optional=True),
                                                   io.Float.Input("seam_taper_floor", default=0.0, min=0.0, max=1.0, step=0.05,
                                                                  optional=True)],
                         outputs=[io.Model.Output("model")])

    @classmethod
    def execute(cls, model: Any, latent: dict[str, Any], sigmas: torch.Tensor, seam_taper_steps: int = 4,
                seam_taper_floor: float = 0.0) -> io.NodeOutput:
        from ..modules.motion_context.drift_control_av import install_drift_control_av_model

        return io.NodeOutput(install_drift_control_av_model(model, latent, sigmas, prefix_steps=12,
                                                            taper_steps=int(seam_taper_steps),
                                                            taper_floor=float(seam_taper_floor)))


class EasyH3NativeAnchor(io.ComfyNode):
    """Anchor continuity for one sampling pass: hold the start of the previous task's tail
    with Context Noise, lock the anchor's keystone into the first latent, favor it over the
    other held latents (Keystone Attention), and put the held latents back after sampling."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        from ..utils.h3_anchor import DEFAULT_ANCHOR_ATTENTION, DEFAULT_ANCHOR_NOISE

        return io.Schema(node_id="easy h3NativeAnchor", display_name="H3 Native Anchor Stage", category="EasyUse/H3/dev",
                         is_dev_only=True,
                         inputs=[io.Model.Input("model"), io.Latent.Input("latent"), io.Latent.Input("context_latent"),
                                 io.Latent.Input("anchor", optional=True),
                                 io.Model.Input("second_model", optional=True),
                                 io.Float.Input("noise", default=DEFAULT_ANCHOR_NOISE, min=0.0, max=1.0, step=0.05),
                                 io.Boolean.Input("attention", default=DEFAULT_ANCHOR_ATTENTION),
                                 io.Boolean.Input("freeze_audio", default=False)],
                         outputs=[io.Model.Output("model"), io.Latent.Output("latent"), io.Model.Output("second_model")])

    @classmethod
    def execute(cls, model: Any, latent: dict[str, Any], context_latent: dict[str, Any],
                anchor: dict[str, Any] | None = None, second_model: Any = None,
                noise: float = 1.0, attention: bool = True,
                freeze_audio: bool = False) -> io.NodeOutput:
        from ..modules.motion_context.anchor import anchor_hold_latent, graft_keystone, install_anchor_model
        from ..utils.h3_anchor import anchor_held_frames
        from ..utils.h3_native_timing import CONTEXT_FRAMES

        parent = context_latent.get("h3_native_source") or {}
        held, _, originals = anchor_hold_latent(latent, context_latent, CONTEXT_FRAMES,
                                                anchor_held_frames(parent.get("source_kind")),
                                                noise=float(noise), freeze_audio=bool(freeze_audio))
        if anchor is None:
            # A task that restarts the anchor holds the previous tail like Geiru Context and Context Noise alone.
            if second_model is not None:
                return io.NodeOutput(model, held, install_anchor_model(second_model, originals))
            return io.NodeOutput(install_anchor_model(model, originals), held, None)
        grafted, replaced = graft_keystone(held, anchor["samples"])
        all_originals = {**originals, **replaced}
        if second_model is not None:
            # Progressive SelfLift: the low-resolution stage keeps its in-flight trajectory for the lift
            # and only balances attention; the high-resolution stage restores the target-size held latents.
            low_model = install_anchor_model(model, {}, attention=bool(attention))
            high_model = install_anchor_model(second_model, all_originals, attention=bool(attention))
            return io.NodeOutput(low_model, grafted, high_model)
        return io.NodeOutput(install_anchor_model(model, all_originals, attention=bool(attention)), grafted, None)


class EasyH3NativeHeldKeyframes(io.ComfyNode):
    """Anchor and Drift continuations: drop the task's own picture keyframes inside the
    overlap taken from the previous task."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeHeldKeyframes", display_name="H3 Native Held Keyframes",
                         category="EasyUse/H3/dev", is_dev_only=True,
                         inputs=[io.Conditioning.Input("conditioning")],
                         outputs=[io.Conditioning.Output("conditioning")])

    @classmethod
    def execute(cls, conditioning: Any) -> io.NodeOutput:
        from ..modules.motion_context.core import drop_held_keyframes
        from ..utils.h3_native_timing import CONTEXT_FRAMES

        return io.NodeOutput(drop_held_keyframes(conditioning, CONTEXT_FRAMES))


class EasyH3NativeAnchorLowContext(io.ComfyNode):
    """Anchor continuity for SelfLift's low-resolution stage: the held latents of the previous
    task's low-resolution tail, with the anchor's low-resolution keystone in the first."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        from ..utils.h3_anchor import DEFAULT_ANCHOR_NOISE

        return io.Schema(node_id="easy h3NativeAnchorLowContext", display_name="H3 Native Anchor Low Context",
                         category="EasyUse/H3/dev", is_dev_only=True,
                         inputs=[io.Latent.Input("context_latent"), io.Latent.Input("anchor", optional=True),
                                 io.Float.Input("noise", default=DEFAULT_ANCHOR_NOISE, min=0.0, max=1.0, step=0.05, optional=True)],
                         outputs=[io.Latent.Output("latent")])

    @classmethod
    def execute(cls, context_latent: dict[str, Any], anchor: dict[str, Any] | None = None,
                noise: float = 0.0) -> io.NodeOutput:
        from ..modules.motion_context.anchor import anchor_low_context
        from ..utils.h3_anchor import anchor_held_frames
        from ..utils.h3_native_timing import CONTEXT_FRAMES

        parent = context_latent.get("h3_native_source") or {}
        return io.NodeOutput(anchor_low_context(context_latent, CONTEXT_FRAMES, anchor_held_frames(parent.get("source_kind")),
                                                None if anchor is None else anchor["samples"], noise=float(noise)))


class EasyH3NativeLockedVideoInfo(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeLockedVideoInfo", display_name="H3 Native Locked Video Window",
                         category="EasyUse/H3/dev", is_dev_only=True,
                         inputs=[TYPE_TRACKS_INFO.Input("tracks_info"), io.String.Input("plan_json"), io.String.Input("track_id")],
                         outputs=[TYPE_TRACKS_INFO.Output("tracks_info")])

    @classmethod
    def execute(cls, tracks_info: dict[str, Any], plan_json: str, track_id: str) -> io.NodeOutput:
        plan = NativeTaskPlan(**json.loads(plan_json))
        source = next((track for track in tracks_info.get("tracks", []) if track.get("id") == track_id), None)
        if source is None:
            raise NativePlanError("LOCK_VIDEO_SOURCE", "The locked video track was removed before execution.")
        # Reuse TaskOutput's external media resolver with an explicit raw window.
        # A terminal sentinel bounds its existing next-task crop logic.
        info = {**tracks_info, "tracks": [{"type": "task", "segments": [
            {"id": "native-reference-window", "start_frame": plan.raw_start_frame, "end_frame": plan.end_frame, "content": {}},
            {"id": "native-reference-end", "start_frame": plan.end_frame, "end_frame": plan.end_frame + 1, "content": {}},
        ]}, source], "task_markers": []}
        for key in ("h3_native", "_preloaded_media", "_easy_media_runtime_cache"):
            info.pop(key, None)
        return io.NodeOutput(info)


class EasyH3NativeAudioLock(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeAudioLock", display_name="H3 Native Audio Lock", category="EasyUse/H3/dev",
                         is_dev_only=True, inputs=[io.Latent.Input("latent"), io.AnyType.Input("native_state"),
                             io.Audio.Input("audio"), io.Vae.Input("audio_vae"), io.String.Input("intervals_json")],
                         outputs=[io.Latent.Output("latent"), io.Audio.Output("delivered_locked_audio")])

    @classmethod
    def execute(cls, latent: dict[str, Any], native_state: dict[str, Any], audio: dict[str, Any] | None,
                audio_vae: Any, intervals_json: str) -> io.NodeOutput:
        from ..utils.h3_native_lock import lock_native_audio, native_locked_audio_view

        return io.NodeOutput(lock_native_audio(latent, native_state["high"], audio, audio_vae, json.loads(intervals_json)),
                             native_locked_audio_view(native_state["high"], audio))


class EasyH3NativeSeed(io.ComfyNode):
    """Import a bounded suffix once; subsequent stages retain its provenance."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeSeed", display_name="H3 Native Seed", category="EasyUse/H3/dev",
                         is_dev_only=True, inputs=[io.String.Input("video_path"), io.String.Input("plan_json"),
                             io.String.Input("recipe_json"), io.Vae.Input("vae"), io.Vae.Input("audio_vae")],
                         outputs=[io.Latent.Output("high"), io.Latent.Output("low"), io.Audio.Output("seed_audio")])

    @classmethod
    def execute(cls, video_path: str, plan_json: str, recipe_json: str, vae: Any, audio_vae: Any) -> io.NodeOutput:
        plan = NativeTaskPlan(**json.loads(plan_json))
        recipe = json.loads(recipe_json)
        path = _h3_project_source_path(video_path, Path(folder_paths.get_output_directory()).resolve())
        images, audio = read_delivered_seed(path, plan.end_frame - plan.start_frame)
        recipe = {**recipe, "source_sha256": file_checksum(path)}
        kind = "rebuilt_generated" if recipe.get("fallback_reasons") else "imported_seed"
        high = encode_native_seed(images, audio, vae, audio_vae, plan, "imported_seed", recipe,
                                  recipe["target_width"], recipe["target_height"], kind,
                                  bool(recipe.get("allow_vae_fallback")))
        low = None
        mode = recipe.get("context_sampling_mode")
        if mode in {"dual", "selflift"}:
            if mode == "dual":
                width, height = recipe["first_width"], recipe["first_height"]
            else:
                width, height = (max(2, round(recipe[key] / 16 * recipe["lowres_scale"] / 2) * 2) * 16
                                 for key in ("target_width", "target_height"))
            low = encode_native_seed(images, audio, vae, audio_vae, plan, "imported_seed", recipe,
                                     width, height, kind, bool(recipe.get("allow_vae_fallback")))
        return io.NodeOutput(high, low, audio)


class EasyH3NativeSavedFirstPass(io.ComfyNode):
    """Load the saved first pass that the run preflight selected for a Dual upscale."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeSavedFirstPass", display_name="H3 Native Saved First Pass",
                         category="EasyUse/H3/dev", is_dev_only=True, not_idempotent=True,
                         inputs=[io.String.Input("project_name"), io.String.Input("plan_json"),
                                 io.AnyType.Input("run_state"), io.AnyType.Input("previous", optional=True)],
                         outputs=[io.Latent.Output("latent"), io.Int.Output("seed")])

    @classmethod
    def execute(cls, project_name: str, plan_json: str, run_state: dict[str, Any], previous: Any = None) -> io.NodeOutput:
        del previous
        plan = NativeTaskPlan(**json.loads(plan_json))
        first_pass = run_state.get("first_pass", {}).get(plan.segment_id)
        if first_pass is None:
            raise NativePlanError("SAVED_FIRST_PASS", "The run preflight selected no saved first pass for this task.", plan.segment_id)
        saved = load_native_latent(_project_directory(project_name), first_pass["descriptor"])
        return io.NodeOutput({"samples": saved["samples"]}, first_pass["seed"])


class EasyH3NativeKeepAudio(io.ComfyNode):
    """Keep the first pass's audio through the second pass."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeKeepAudio", display_name="H3 Native Keep Audio",
                         category="EasyUse/H3/dev", is_dev_only=True,
                         inputs=[io.Latent.Input("latent")], outputs=[io.Latent.Output("latent")])

    @classmethod
    def execute(cls, latent: dict[str, Any]) -> io.NodeOutput:
        return io.NodeOutput(freeze_native_audio(latent))


class EasyH3NativeResult(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeResult", display_name="H3 Native Result", category="EasyUse/H3/dev",
                         is_dev_only=True, inputs=[io.Latent.Input("latent"), io.AnyType.Input("native_state"),
                                                   io.Latent.Input("low_latent", optional=True)],
                         outputs=[io.Latent.Output("raw_high"), io.Latent.Output("raw_low"), io.AnyType.Output("native_state")])

    @classmethod
    def execute(cls, latent: dict[str, Any], native_state: dict[str, Any], low_latent: dict[str, Any] | None = None) -> io.NodeOutput:
        high = stamp_native_result(latent, native_state["high"])
        low = stamp_native_result(low_latent, native_state["low"]) if low_latent is not None and native_state["low"] else None
        return io.NodeOutput(high, low, {"high": high["h3_native"], "low": low["h3_native"] if low else None})


class EasyH3NativeMediaView(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeMediaView", display_name="H3 Native Media View", category="EasyUse/H3/dev",
                         is_dev_only=True, inputs=[io.AnyType.Input("native_state"), io.Audio.Input("audio"),
                                                   io.Image.Input("images", optional=True)],
                         outputs=[io.Image.Output("images"), io.Audio.Output("audio")])

    @classmethod
    def execute(cls, native_state: dict[str, Any], audio: dict[str, Any], images: torch.Tensor | None = None) -> io.NodeOutput:
        images, audio = trim_native_media(native_state["high"], images, audio)
        return io.NodeOutput(images, audio)


class EasyH3NativeLeadIn(io.ComfyNode):
    """The overlap an Anchor continuation drew, which the composed video plays in place of
    its predecessor's last frames."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeLeadIn", display_name="H3 Native Lead-In", category="EasyUse/H3/dev",
                         is_dev_only=True, inputs=[io.AnyType.Input("native_state"), io.Audio.Input("audio"),
                                                   io.Image.Input("images")],
                         outputs=[io.Image.Output("images"), io.Audio.Output("audio")])

    @classmethod
    def execute(cls, native_state: dict[str, Any], audio: dict[str, Any], images: torch.Tensor) -> io.NodeOutput:
        images, audio = native_lead_in_media(native_state["high"], images, audio)
        return io.NodeOutput(images, audio)


class EasyH3NativeArtifact(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(node_id="easy h3NativeArtifact", display_name="H3 Native Artifact", category="EasyUse/H3/dev",
                         is_dev_only=True, is_output_node=True, not_idempotent=True,
                         inputs=[io.String.Input("project_name"), io.Int.Input("segment_index", min=0),
                                 TYPE_TRACKS_INFO.Input("tracks_info"), io.Latent.Input("latent"),
                                 io.Latent.Input("low_latent", optional=True), io.Audio.Input("raw_audio"),
                                 io.Audio.Input("audio", optional=True), io.Audio.Input("locked_audio", optional=True), io.String.Input("video_path", default="", optional=True),
                                 io.Image.Input("last_frame", optional=True), io.AnyType.Input("previous", optional=True),
                                 io.AnyType.Input("run_state", optional=True),
                                 io.Combo.Input("project_save", options=["new", "override"], default="new", optional=True),
                                 io.String.Input("lead_in_path", default="", optional=True)],
                         outputs=[io.String.Output("project_name")])

    @classmethod
    def execute(cls, project_name: str, segment_index: int, tracks_info: dict[str, Any], latent: dict[str, Any],
                raw_audio: dict[str, Any], low_latent: dict[str, Any] | None = None,
                audio: dict[str, Any] | None = None, video_path: str = "", last_frame: torch.Tensor | None = None,
                previous: Any = None, locked_audio: dict[str, Any] | None = None,
                run_state: dict[str, Any] | None = None, project_save: str = "new",
                lead_in_path: str = "") -> io.NodeOutput:
        del previous
        if project_save not in {"new", "override"}:
            raise ValueError("project_save must be 'new' or 'override'")
        name = safe_h3_project_name(project_name)
        plans = compile_native_plan(tracks_info)
        meta = validate_native_latent(latent)
        if plans[segment_index].segment_id != meta["segment_id"]:
            raise NativePlanError("SEGMENT_ID", "The render plan changed before saving; the prior version is intact.")
        directory = _project_directory(name)
        directory.mkdir(parents=True, exist_ok=True)
        latents = {"high": latent, **({"low": low_latent} if low_latent is not None else {})}
        compact = compact_h3_task_segments(tracks_info)
        fields = {"project_name": name, "width": tracks_info["width"], "height": tracks_info["height"],
                  "fps": 24, "h3_native": tracks_info["h3_native"],
                  "task_segments": [{**compact[index], **plan.as_dict()} for index, plan in enumerate(plans)]}
        recipe = meta["recipe"]
        record = {"continuity_mode": meta["continuity_mode"], "seed": recipe.get("seed", 0),
                  "sampling_pass": "second" if recipe["sampling_mode"] == "dual" else "single",
                  "audio_locked": locked_audio is not None,
                  **({"first_pass_generation": recipe["first_pass_generation"]} if "first_pass_generation" in recipe else {}),
                  **({"keep_1st_pass_audio": bool(recipe.get("keep_1st_pass_audio"))} if recipe["sampling_mode"] == "dual" else {}),
                  "raw_audio_sample_rate": raw_audio["sample_rate"], "native_recipe": recipe,
                  **({"previous_frame_source": meta["previous_frame_source"]} if meta.get("previous_frame_source") else {}),
                  "fallback_history": meta["fallback_history"]}
        with tempfile.TemporaryDirectory(prefix=".native-media-", dir=directory) as work:
            media: dict[str, Path] = {}
            if video_path:
                media["video"] = _h3_project_source_path(video_path, Path(folder_paths.get_output_directory()).resolve())
            elif audio is not None:
                media["audio"] = Path(work) / "delivered.wav"
                save_h3_audio(audio, media["audio"], subtype="FLOAT")
            else:
                raise NativePlanError("OUTPUT_MISSING", "No delivered media was produced; the prior version is intact.")
            if locked_audio is not None:
                media["locked_audio"] = Path(work) / "locked.wav"
                save_h3_audio(locked_audio, media["locked_audio"], subtype="FLOAT")
            media["raw_audio"] = Path(work) / "raw.wav"
            save_h3_audio(raw_audio, media["raw_audio"], subtype="FLOAT")
            if last_frame is not None:
                media["last_frame"] = Path(work) / "last.png"
                save_tail_image(last_frame, media["last_frame"])
            if lead_in_path:
                media["lead_in"] = _h3_project_source_path(lead_in_path, Path(folder_paths.get_output_directory()).resolve())
            saved = commit_native_generation(directory, segment_index, fields, record, latents, media,
                                             replace=project_save == "override")
            if run_state is not None:
                published = read_native_manifest(directory)
                segment = next(item for item in published['segments'].values() if item.get('segment_id') == meta['segment_id'])
                version = next(key for key, item in segment['generations'].items()
                               if item.get('native', {}).get('high', {}).get('metadata', {}).get('artifact_id') == meta['artifact_id'])
                run_state['produced'][meta['segment_id']] = {'segment_index': segment_index, 'generation': version, 'record': saved}
            for field, prefix in (("video", ".staging_video_"), ("lead_in", ".staging_lead_in_")):
                staged_video = media.get(field)
                if (staged_video is not None and staged_video.name.startswith(prefix)
                        and staged_video.parent.resolve() == directory.resolve()):
                    try:
                        staged_video.unlink()
                    except OSError as error:
                        logging.warning("Native generation saved; could not remove temporary video %s: %s", staged_video.name, error)
        _notify_multitrack_project_refresh(name, "after_save", segment_index)
        return io.NodeOutput(name)
