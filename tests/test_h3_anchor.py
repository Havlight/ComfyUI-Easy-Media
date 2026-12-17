from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import comfy.utils  # noqa: E402
from comfy.nested_tensor import NestedTensor  # noqa: E402
from modules.motion_context import anchor as anchor_core  # noqa: E402
from modules.motion_context import core  # noqa: E402
from modules.motion_context import keystone_attention  # noqa: E402
from utils.h3_anchor import (  # noqa: E402
    ANCHOR_METHOD, DEFAULT_ANCHOR_SETTINGS, anchor_drawn_from, anchor_held_frames, anchor_settings, anchor_signature,
    context_noise_ramp,
)
from utils.h3_lora_preflight import task_dependencies  # noqa: E402
from utils.h3_native_status import task_content_signature  # noqa: E402
from utils.h3_native_timing import NativePlanError, compile_native_plan  # noqa: E402

from test_h3_native_graph import _task_content, native_inputs  # noqa: E402
from test_minimax_node import _load_minimax_node  # noqa: E402


def anchor_content(**extra):
    return {"task_mode": "default", "continuity_mode": "context_anchor", **extra}


def test_settings_default_to_the_geiru_suites_default_setup():
    assert anchor_settings(anchor_content()) == DEFAULT_ANCHOR_SETTINGS
    # Context Noise at 0.8 and Keystone Attention on, as in the suite's default workflow for continuations.
    assert DEFAULT_ANCHOR_SETTINGS == (0.8, True, False)
    assert anchor_settings(anchor_content(anchor_noise=0)).noise == 0.0
    assert anchor_settings(anchor_content(anchor_attention=False)).attention is False
    assert anchor_settings({"continuity_mode": "context_drift"}) is None
    assert anchor_settings(anchor_content(task_mode="passthrough")) is None
    for field, value in (("anchor_attention", "yes"), ("anchor_attention", 1), ("anchor_restart", "yes"),
                         ("anchor_noise", 0.5), ("anchor_noise", True), ("anchor_noise", "0.8")):
        with pytest.raises(NativePlanError, match="ANCHOR_VALUE"):
            anchor_settings(anchor_content(**{field: value}))


def test_every_anchor_task_carries_its_settings_and_method_in_the_saved_result_signature():
    plain = task_content_signature(anchor_content())
    # Results saved by an earlier method carry its version, so they are stale.
    assert ANCHOR_METHOD == 3 and plain["anchor"] == [3, 0.8, True, False]
    assert task_content_signature(anchor_content(anchor_attention=True)) == plain
    assert task_content_signature(anchor_content(anchor_attention=False))["anchor"] == [3, 0.8, False, False]
    assert task_content_signature(anchor_content(anchor_noise=0))["anchor"][1] == 0.0
    assert anchor_signature({"continuity_mode": "context"}) is None
    assert "anchor" not in task_content_signature({"task_mode": "default", "continuity_mode": "context_drift"})
    # A task that restarts the anchor has no keystone for the attention to favor.
    assert (anchor_signature(anchor_content(anchor_restart=True, anchor_attention=False))
            == anchor_signature(anchor_content(anchor_restart=True)))


def _timeline(*tasks, markers=()):
    segments, start = [], 0
    for index, (continuity, extra) in enumerate(tasks):
        length = 124 if index == 0 or continuity == "shot" else 119
        segments.append({"id": f"s{index + 1}", "start_frame": start, "end_frame": start + length,
                         "content": {"task_mode": "default", "continuity_mode": continuity, **extra}})
        start += length
    return {"h3_native": {"version": 2}, "frame_rate": 24, "format": "MiniMax", "task_markers": list(markers),
            "tracks": [{"id": "tasks", "type": "task", "segments": segments}]}


def test_anchored_tasks_use_the_chain_start_until_a_task_restarts_it():
    info = _timeline(("shot", {}), ("context_anchor", {}), ("context", {}), ("context_anchor", {}),
                     ("context_anchor", {"anchor_restart": True}), ("context_anchor", {}), ("shot", {}),
                     ("context_anchor", {}))
    plans = compile_native_plan(info)
    assert [plan.anchor_segment_id for plan in plans] == [None, "s1", None, "s1", None, "s5", None, "s7"]
    # An anchored task depends on its anchor as on its parent.
    dependencies = task_dependencies(info)
    assert dependencies[3] == {2, 0} and dependencies[5] == {4} and dependencies[4] == {3}


def test_only_a_tasks_first_part_restarts_the_anchor():
    info = _timeline(("shot", {}), ("context", {}), ("context_anchor", {"anchor_restart": True}))
    info["tracks"][0]["segments"][2]["end_frame"] += 119
    info["task_markers"] = [{"id": "m", "frame": info["tracks"][0]["segments"][2]["start_frame"] + 119}]
    plans = compile_native_plan(info)
    assert [plan.segment_id for plan in plans][-2:] == ["s3", "s3:marker:m"]
    assert plans[-2].anchor_segment_id is None and plans[-1].anchor_segment_id == "s3"


def _av(video_steps, value=0.0, audio_ticks=None, size=(2, 2)):
    video = torch.full((1, 24, video_steps, *size), float(value))
    ticks = audio_ticks or round(core._pixel_frames(video_steps) * core.FRAME_RESCALE)
    return {"samples": NestedTensor((video, torch.full((1, 32, 2, ticks), float(value))))}


def _streams(latent, key="samples"):
    return list(latent[key].unbind())


def _numbered_context():
    """A 39-frame overlap (two 17-frame blocks and 5 frames, 12 latents) whose latent k holds k + 1."""
    context = _av(12, 3.0)
    context["samples"].unbind()[0][:] = torch.arange(1, 13, dtype=torch.float32).view(1, 1, 12, 1, 1)
    return context


def test_hold_keeps_the_first_22_overlap_frames_and_lets_the_task_draw_the_last_17():
    target = _av(22)
    held, held_steps, originals = anchor_core.anchor_hold_latent(target, _numbered_context(), 39, 22)
    video, audio = _streams(held)
    video_mask, audio_mask = _streams(held, "noise_mask")
    # 22 frames are a 17-frame block and 5 frames: latents 0-6, the overlap's first seven.
    assert held_steps == 7 and originals == {}
    assert video[0, 0, :7, 0, 0].tolist() == [1, 2, 3, 4, 5, 6, 7] and torch.all(video[:, :, 7:] == 0)
    assert torch.all(video_mask[:, :, :7] == 0) and torch.all(video_mask[:, :, 7:] == 1)
    # The audio is held for the whole overlap (39 * 5 / 3 = 65 ticks), so the redrawn frames fit the
    # previous task's sound. Its last 12 ticks are let go gradually, after the held frames end (tick 37).
    assert torch.all(audio[..., :65] == 3) and torch.all(audio[..., 65:] == 0)
    assert torch.all(audio_mask[..., :53] == 0) and torch.all(audio_mask[..., 65:] == 1)
    assert ([round(float(value), 4) for value in audio_mask[0, 0, 0, 53:65]]
            == [round((index + 1) / 13, 4) for index in range(12)])
    # Holding the whole overlap leaves no room after the held frames, so the sound switches at once.
    _, whole = _streams(anchor_core.anchor_hold_latent(target, _numbered_context(), 39, 39)[0], "noise_mask")
    assert torch.all(whole[..., :65] == 0) and torch.all(whole[..., 65:] == 1)
    _, frozen = _streams(anchor_core.anchor_hold_latent(target, _numbered_context(), 39, 22, freeze_audio=True)[0], "noise_mask")
    assert torch.all(frozen == 0)
    with pytest.raises(ValueError, match="do not end on a latent"):
        anchor_core.anchor_hold_latent(target, _numbered_context(), 39, 20)


def test_a_task_holds_22_frames_of_a_sampled_predecessor_and_the_whole_overlap_of_others():
    # The composed video plays the redrawn 17 over a sampled predecessor's end only; an imported or
    # rebuilt one plays its own end, so the task holds all of it and the seam stays continuous.
    assert anchor_held_frames("native_sampler") == 22
    assert anchor_held_frames("imported_seed") == anchor_held_frames("rebuilt_generated") == anchor_held_frames(None) == 39
    # An anchor task's keystone comes after the frames it held: none for a chain start, all 39 for
    # versions saved before the count was recorded (they held the whole overlap).
    assert anchor_drawn_from({"context_frames": 0, "anchor_held_frames": 22}) == 0
    assert anchor_drawn_from({"context_frames": 39, "anchor_held_frames": 22}) == 22
    assert anchor_drawn_from({"context_frames": 39}) == 39


def test_context_noise_ramps_the_held_latents_after_the_first_down_to_the_join():
    # Geiru Context Noise at 0.8 on seven held latents: 0.8, 0.64, 0.48, 0.32, 0.16, then the join stays locked.
    assert context_noise_ramp(7, 0.8) == [(1, 0.8), (2, 0.64), (3, 0.48), (4, 0.32), (5, 0.16)]
    assert context_noise_ramp(7, 0.0) == [] and context_noise_ramp(1, 0.8) == []
    held, _, originals = anchor_core.anchor_hold_latent(_av(22), _numbered_context(), 39, 22, noise=0.8)
    video_mask = _streams(held, "noise_mask")[0]
    assert [round(float(value), 2) for value in video_mask[0, 0, :8, 0, 0]] == [0, 0.8, 0.64, 0.48, 0.32, 0.16, 0, 1]
    # The noised latents are the real held ones, kept to be put back after sampling.
    assert sorted(originals) == [1, 2, 3, 4, 5]
    assert all(torch.all(originals[index] == index + 1) for index in originals)
    assert _streams(held)[0][0, 0, :7, 0, 0].tolist() == [1, 2, 3, 4, 5, 6, 7]


def test_the_keystone_is_the_first_single_frame_latent_the_anchor_drew():
    source = _av(37)
    source["samples"].unbind()[0][:, :, :, 0, 0] = torch.arange(37, dtype=torch.float32)
    assert anchor_core.anchor_keystone_latent(source, 0)[0, 0, :, 0, 0].tolist() == [0]
    # A task that restarted mid-chain gives the first single frame it drew after its 22 held frames: frame 34, latent 10.
    assert anchor_core.anchor_keystone_latent(source, 22)[0, 0, :, 0, 0].tolist() == [10]
    # After 39 held frames it is frame 51, latent 15.
    assert anchor_core.anchor_keystone_latent(source, 39)[0, 0, :, 0, 0].tolist() == [15]


def test_keystone_replaces_the_held_first_latent_and_keeps_it_for_the_restore():
    held, _, _ = anchor_core.anchor_hold_latent(_av(22), _av(12, 3.0), 39, 22)
    keystone = torch.full((1, 24, 1, 2, 2), 7.0)
    grafted, originals = anchor_core.graft_keystone(held, keystone)
    video = _streams(grafted)[0]
    assert torch.all(video[:, :, 0] == 7) and torch.all(video[:, :, 1:7] == 3)
    assert torch.all(_streams(grafted, "noise_mask")[0][:, :, :7] == 0)
    assert torch.all(originals[0] == 3)
    with pytest.raises(ValueError, match="does not match"):
        anchor_core.graft_keystone(held, keystone[..., :1])
    with pytest.raises(ValueError, match="expected the keystone"):
        anchor_core.graft_keystone(held, torch.zeros(1, 24, 2, 2, 2))


def test_restore_puts_the_held_first_latent_back_into_the_output_and_the_denoised_steps():
    video, audio = torch.zeros(1, 24, 6, 2, 2), torch.zeros(1, 32, 2, 10)
    packed, shapes = comfy.utils.pack_latents([video, audio])
    seen = []

    def outer_sample(noise, latent_image, sampler, sigmas, denoise_mask=None, callback=None, *rest, **kwargs):
        # The sampler reports each step's denoised latent, which sampler nodes return as denoised_output.
        callback(0, packed.clone(), packed, 1)
        return packed.clone()

    wrapper = anchor_core._restore_wrapper({0: torch.full((1, 24, 1, 2, 2), 4.0)})
    out = wrapper(outer_sample, None, None, None, None, None, lambda step, x0, x, total: seen.append(x0),
                  latent_shapes=shapes)
    for latent in (out, seen[0]):
        restored = comfy.utils.unpack_latents(latent, shapes)[0]
        assert torch.all(restored[:, :, 0] == 4) and torch.all(restored[:, :, 1:] == 0)
    assert torch.all(packed == 0)  # The sampler's own tensors are left alone.


def _anchor_nodes(graph):
    return {key: node for key, node in graph.items() if node["class_type"] == "easy h3NativeAnchor"}


@pytest.mark.parametrize("mode,options,stages", [("single", {}, 1), ("dual", {"upscale_by": [1.25], "upscale_model": ["learned.safetensors"]}, 2)])
def test_project_anchors_every_pass_with_the_matching_stage(monkeypatch, mode, options, stages):
    module = _load_minimax_node(monkeypatch)
    inputs = native_inputs(mode, **options)
    _task_content(inputs)["continuity_mode"] = "context_anchor"
    graph = module.EasyMultiTrackProject.execute(**inputs).expand
    nodes = _anchor_nodes(graph)
    assert len(nodes) == stages
    assert "easy MiniMaxH3MotionContextHard" not in {n["class_type"] for n in graph.values()}
    prepare = next(key for key, node in graph.items() if node["class_type"] == "easy h3NativePrepare"
                   and json.loads(node["inputs"]["plan_json"])["segment_id"] == "b")
    assert json.loads(graph[prepare]["inputs"]["plan_json"])["anchor_segment_id"] == "a"
    first = nodes[next(k for k in nodes if "first_pass" in k)]["inputs"]
    assert first["anchor"][1] == (5 if mode == "dual" else 4) and first["attention"] is True and first["freeze_audio"] is False
    assert first["noise"] == 0.8
    if mode == "dual":
        # The refine locks the hi-res keystone with Keystone Attention too and gets no Context Noise.
        second = nodes[next(k for k in nodes if "second_pass" in k)]["inputs"]
        assert second["anchor"][1] == 4 and second["attention"] is True and second["noise"] == 0.0 and second["freeze_audio"] is True
    # The continuation saves the overlap it drew, for the composed video to play over its predecessor's end.
    lead_ins = [node for node in graph.values() if node["class_type"] == "easy h3NativeLeadIn"]
    saved = [node["inputs"] for node in graph.values()
             if node["class_type"] == "easy h3NativeArtifact" and "lead_in_path" in node["inputs"]]
    assert len(lead_ins) == 1 and len(saved) == 1 and saved[0]["segment_index"] == 1
    assert graph[saved[0]["lead_in_path"][0]]["inputs"]["filename_prefix"].endswith("/.staging_lead_in_1")


def test_selflift_anchors_both_stages(monkeypatch):
    module = _load_minimax_node(monkeypatch)
    inputs = native_inputs("selflift", lowres_scale=[0.6])
    _task_content(inputs)["continuity_mode"] = "context_anchor"
    graph = module.EasyMultiTrackProject.execute(**inputs).expand
    anchors = _anchor_nodes(graph)
    assert len(anchors) == 1
    sampler = next(node["inputs"] for node in graph.values()
                   if node["class_type"] == "easy minimaxH3SelfLiftSampler" and "low_context_latent" in node["inputs"])
    first = next(iter(anchors))
    # One Anchor stage prepares the target-size latent and patches both models: low-res balances
    # attention only, high-res balances attention and restores the held latents after sampling.
    assert sampler["model"] == [first, 0] and sampler["latent_image"] == [first, 1]
    assert sampler["highres_model"] == [first, 2]
    assert "second_model" in anchors[first]["inputs"]
    assert anchors[first]["inputs"]["anchor"][1] == 4 and anchors[first]["inputs"]["noise"] == 0.8
    # The low-resolution stage holds the low-resolution tail, with the low-resolution keystone and clean originals.
    low = graph[sampler["low_context_latent"][0]]
    assert low["class_type"] == "easy h3NativeAnchorLowContext" and low["inputs"]["anchor"][1] == 5
    assert low["inputs"]["context_latent"][1] == 2 and low["inputs"]["noise"] == 0.8


def test_low_context_is_the_held_start_of_the_low_tail_with_the_low_keystone():
    context = _numbered_context()
    low = anchor_core.anchor_low_context(context, 39, 22, torch.full((1, 24, 1, 2, 2), 9.0), noise=1.0)
    video, audio = _streams(low)
    # SelfLift writes the end of its low context over the held start, so only the seven held latents are kept.
    assert video[0, 0, :, 0, 0].tolist() == [9, 2, 3, 4, 5, 6, 7] and audio.shape == _streams(context)[1].shape
    # The clean held latents altered by the keystone and Context Noise are kept for SelfLift's saved low output.
    originals = low[anchor_core.LOW_ORIGINALS_KEY]
    assert sorted(originals) == [0, 1, 2, 3, 4, 5]
    assert [int(originals[slot][0, 0, 0, 0, 0].item()) for slot in sorted(originals)] == [1, 2, 3, 4, 5, 6]
    no_noise = anchor_core.anchor_low_context(context, 39, 22, torch.full((1, 24, 1, 2, 2), 9.0), noise=0.0)
    assert list(no_noise[anchor_core.LOW_ORIGINALS_KEY]) == [0]
    plain = anchor_core.anchor_low_context(context, 39, 22)
    assert _streams(plain)[0][0, 0, :, 0, 0].tolist() == [1, 2, 3, 4, 5, 6, 7]
    assert anchor_core.LOW_ORIGINALS_KEY not in plain
    assert _streams(anchor_core.anchor_low_context(context, 39, 39))[0].shape[2] == 12
    assert _streams(context)[0][0, 0, 0, 0, 0] == 1  # The saved context is left alone.
    with pytest.raises(ValueError, match="does not match"):
        anchor_core.anchor_low_context(context, 39, 22, torch.zeros(1, 24, 1, 4, 4))


@pytest.mark.parametrize("mode,options,passes", [
    ("single", {}, 1), ("dual", {"upscale_by": [1.25], "upscale_model": ["learned.safetensors"]}, 2),
])
@pytest.mark.parametrize("continuity", ["context_anchor", "context_drift", "context"])
def test_continuations_skip_first_frame_across_passes(monkeypatch, mode, options, passes, continuity):
    module = _load_minimax_node(monkeypatch)
    inputs = native_inputs(mode, **options)
    _task_content(inputs)["continuity_mode"] = continuity
    graph = module.EasyMultiTrackProject.execute(**inputs).expand
    # Every multi_frames continuation skips its first-frame image before Qwen3-VL / VAE conditioning,
    # while Shot tasks keep their first_frame across every pass.
    cond_nodes = {
        key: node["inputs"]
        for key, node in graph.items()
        if node["class_type"] == "easy minimaxH3ToVideo"
    }
    assert len(cond_nodes) == 2 * passes
    for key, item in cond_nodes.items():
        if key.endswith("_0"):
            assert "skip_first_frame" not in item
        else:
            assert key.endswith("_1") and item.get("skip_first_frame") is True


def test_h3_to_video_skips_first_frame_on_continuation_while_preserving_last_frame(monkeypatch):
    module = _load_minimax_node(monkeypatch)
    first_img = torch.zeros(1, 32, 32, 3)
    last_img = torch.ones(1, 32, 32, 3)
    single_graph = module.EasyMiniMaxH3ToVideo.execute(
        clip=["clip"], vae=["vae"], images=[first_img], prompt=["walk"], mode=["multi_frames"],
        width=[64], height=[64], length=[124], skip_first_frame=[True],
    ).expand
    single_inner = next(iter(single_graph.values()))["inputs"]
    assert "first_frame" not in single_inner and "last_frame" not in single_inner

    pair_graph = module.EasyMiniMaxH3ToVideo.execute(
        clip=["clip"], vae=["vae"], images=[[first_img, last_img]], prompt=["walk"], mode=["multi_frames"],
        width=[64], height=[64], length=[124], skip_first_frame=[True],
    ).expand
    pair_inner = next(iter(pair_graph.values()))["inputs"]
    assert "first_frame" not in pair_inner and torch.equal(pair_inner["last_frame"], last_img)


def test_only_anchor_continuations_save_a_lead_in(monkeypatch):
    module = _load_minimax_node(monkeypatch)
    graph = module.EasyMultiTrackProject.execute(**native_inputs()).expand
    assert _task_content(native_inputs())["continuity_mode"] != "context_anchor"
    assert not any(node["class_type"] == "easy h3NativeLeadIn" for node in graph.values())


def test_project_holds_without_an_anchor_on_a_task_that_restarts_it(monkeypatch):
    module = _load_minimax_node(monkeypatch)
    inputs = native_inputs()
    _task_content(inputs).update(continuity_mode="context_anchor", anchor_restart=True, anchor_attention=False)
    node = next(iter(_anchor_nodes(module.EasyMultiTrackProject.execute(**inputs).expand).values()))
    assert "anchor" not in node["inputs"] and node["inputs"]["noise"] == 0.8
    # Keystone Attention means nothing on a task that is not anchored, so it does not mark it edited.
    assert anchor_settings(_task_content(inputs)) == (0.8, True, True)


class _Model:
    def __init__(self):
        self.model_options = {"transformer_options": {}}
        self.wrappers = []
        self.wrapper_functions = {}

    def clone(self):
        copy = _Model()
        copy.model_options = {**self.model_options}
        copy.wrappers = list(self.wrappers)
        copy.wrapper_functions = {**self.wrapper_functions}
        return copy

    def add_wrapper_with_key(self, kind, key, wrapper):
        self.wrappers.append((kind, key))
        self.wrapper_functions[key] = wrapper


def _native_runtime(monkeypatch):
    module = _load_minimax_node(monkeypatch)
    spec = importlib.util.spec_from_file_location("easy_media.nodes.h3_native", Path(__file__).resolve().parents[1] / "nodes/h3_native.py")
    runtime = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, runtime)
    # The node imports the anchor module lazily, relative to the package the test loader names.
    monkeypatch.setitem(sys.modules, "easy_media.modules.motion_context.anchor", anchor_core)
    # The test loader stubs ComfyUI's comfy package, without the latent packing the restore uses.
    monkeypatch.setitem(sys.modules, "comfy.patcher_extension",
                        types.SimpleNamespace(WrappersMP=types.SimpleNamespace(OUTER_SAMPLE="outer_sample")))
    for name in ("pack_latents", "unpack_latents"):
        monkeypatch.setattr(sys.modules["comfy.utils"], name, getattr(comfy.utils, name), raising=False)
    spec.loader.exec_module(runtime)
    return module, runtime


def _sliced(context, source_kind="native_sampler"):
    """A context slice of a predecessor of this kind."""
    return {**context, "h3_native_source": {"source_kind": source_kind}}


def test_anchor_stage_node_holds_grafts_and_patches_the_model(monkeypatch):
    _, runtime = _native_runtime(monkeypatch)
    anchor = {"samples": torch.full((1, 24, 1, 2, 2), 7.0)}
    attended = []
    monkeypatch.setattr(keystone_attention, "install_keystone_attention", lambda model: attended.append(model) or model)
    model, latent, second = runtime.EasyH3NativeAnchor.execute(_Model(), _av(22), _sliced(_numbered_context()), anchor=anchor).values
    assert second is None
    assert _streams(latent)[0][0, 0, :8, 0, 0].tolist() == [7, 2, 3, 4, 5, 6, 7, 0]
    # Direct execute() defaults stay aligned with DEFAULT_ANCHOR_NOISE (0.8).
    assert _streams(latent, "noise_mask")[0][0, 0, 1, 0, 0].item() == pytest.approx(DEFAULT_ANCHOR_SETTINGS.noise)
    low_default = runtime.EasyH3NativeAnchorLowContext.execute(_sliced(_numbered_context()), anchor=anchor).values[0]
    assert sorted(low_default[anchor_core.LOW_ORIGINALS_KEY]) == [0, 1, 2, 3, 4, 5]
    # Keystone Attention goes on the model of an anchored task, with the restore.
    assert len(attended) == 1 and model.wrappers == [("outer_sample", anchor_core._RESTORE_KEY)]
    # SelfLift passes second_model: low_model gets Keystone Attention only, high_model gets attention + restore.
    attended.clear()
    low_m, _, high_m = runtime.EasyH3NativeAnchor.execute(
        _Model(), _av(22), _sliced(_numbered_context()), anchor=anchor, second_model=_Model(),
    ).values
    assert len(attended) == 2 and low_m.wrappers == [] and high_m.wrappers == [("outer_sample", anchor_core._RESTORE_KEY)]
    # The restore puts back both the first latent the keystone replaced and the ones Context Noise changed.
    packed, shapes = comfy.utils.pack_latents(_streams(latent))
    sampled = model.wrapper_functions[anchor_core._RESTORE_KEY](lambda *args, **kwargs: torch.zeros_like(packed),
                                                                None, None, None, None, None, None, latent_shapes=shapes)
    assert comfy.utils.unpack_latents(sampled, shapes)[0][0, 0, :8, 0, 0].tolist() == [1, 2, 3, 4, 5, 6, 0, 0]
    # Of an imported or rebuilt predecessor, the whole overlap is held.
    for context in (_sliced(_numbered_context(), "imported_seed"), _numbered_context()):
        _, latent, _ = runtime.EasyH3NativeAnchor.execute(_Model(), _av(22), context, anchor=anchor, noise=0.0).values
        mask = _streams(latent, "noise_mask")[0]
        assert torch.all(mask[:, :, :12] == 0) and torch.all(mask[:, :, 12:] == 1)
    # With Keystone Attention off the keystone is only locked.
    attended.clear()
    runtime.EasyH3NativeAnchor.execute(_Model(), _av(22), _sliced(_av(12, 3.0)), anchor=anchor, attention=False)
    assert attended == []
    # A task that restarts the anchor holds with Context Noise and puts the noised latents back;
    # it has no keystone, so no Keystone Attention.
    model, latent, _ = runtime.EasyH3NativeAnchor.execute(_Model(), _av(22), _sliced(_av(12, 3.0))).values
    assert model.wrappers == [("outer_sample", anchor_core._RESTORE_KEY)] and torch.all(_streams(latent)[0][:, :, 0] == 3)
    assert attended == []
    plain = _Model()
    assert runtime.EasyH3NativeAnchor.execute(plain, _av(22), _sliced(_av(12, 3.0)), noise=0.0).values[0] is plain


def test_prepare_records_the_hold_and_takes_a_restarted_anchors_keystone_after_it(monkeypatch, tmp_path):
    module, runtime = _native_runtime(monkeypatch)
    monkeypatch.setattr(module.folder_paths, "get_output_directory", lambda: str(tmp_path))
    model = types.SimpleNamespace(model=types.SimpleNamespace(
        model_config=type("MiniMaxH3", (), {})(), latent_format=type("MiniMaxH3AV", (), {})()))
    info = native_inputs()["tracks_info"][0]
    info.update(width=32, height=32)
    segments = info["tracks"][0]["segments"]
    segments[0]["end_frame"] = 56
    segments[1].update(start_frame=56, end_frame=73)
    segments[1]["content"].update(continuity_mode="context_anchor", anchor_restart=True)
    segments.append({"id": "c", "start_frame": 73, "end_frame": 90,
                     "content": {**segments[1]["content"], "anchor_restart": False}})
    plans = runtime.compile_native_plan(info)
    assert [plan.anchor_segment_id for plan in plans] == [None, None, "b"]
    recipe = json.dumps({"sampling_mode": "single", "first_width": 32, "first_height": 32,
                         "target_width": 32, "target_height": 32})
    raw_audio = {"waveform": torch.zeros(1, 2, 18800), "sample_rate": 8000}
    prepared = []
    # Every task samples 56 raw frames: the first alone, the others 17 after the 39-frame overlap.
    for index, plan in enumerate(plans):
        empty, _ = module._empty_av_latent(32, 32, 56)
        canvas, _, _, state, anchor, _ = runtime.EasyH3NativePrepare.execute(
            empty, model, "test", json.dumps(plan.as_dict()), recipe).values
        prepared.append((state, anchor))
        video = canvas["samples"].unbind()[0]
        video[:] = torch.arange(video.shape[2], dtype=video.dtype).view(1, 1, -1, 1, 1)
        high, _, done = runtime.EasyH3NativeResult.execute(canvas, state).values
        _, delivered = runtime.EasyH3NativeMediaView.execute(done, raw_audio).values
        runtime.EasyH3NativeArtifact.execute("test", index, info, high, raw_audio, audio=delivered)
    assert "anchor_held_frames" not in prepared[0][0]["high"]
    # The restarting task held 22 frames of its sampled predecessor, so the task anchored to it takes
    # the first single frame it drew after them: frame 34, latent 10.
    assert prepared[1][0]["high"]["anchor_held_frames"] == 22
    assert prepared[2][1]["samples"][0, 0, :, 0, 0].tolist() == [10]


def test_anchor_source_error_explains_fallback_and_restart_and_selflift_records_pass(monkeypatch, tmp_path):
    module, runtime = _native_runtime(monkeypatch)
    monkeypatch.setattr(module.folder_paths, "get_output_directory", lambda: str(tmp_path))
    info = native_inputs()["tracks_info"][0]
    info.update(width=32, height=32)
    segments = info["tracks"][0]["segments"]
    segments[0]["end_frame"] = 56
    segments[1].update(start_frame=56, end_frame=73)
    segments[1]["content"].update(continuity_mode="context_anchor")
    plans = runtime.compile_native_plan(info)
    raw_audio = {"waveform": torch.zeros(1, 2, 18800), "sample_rate": 8000}
    video_file = tmp_path / "seed.mp4"
    video_file.write_bytes(b"video")

    recipe_32 = {
        "sampling_mode": "selflift", "first_width": 32, "first_height": 32,
        "target_width": 32, "target_height": 32, "lowres_scale": 0.5, "transition_ratio": 0.6,
        "adapter": "comfy-minimax-h3-av-v1",
    }
    model = types.SimpleNamespace(model=types.SimpleNamespace(
        model_config=type("MiniMaxH3", (), {})(), latent_format=type("MiniMaxH3AV", (), {})()))
    empty_high, empty_low, _, state_0, _, _ = runtime.EasyH3NativePrepare.execute(
        module._empty_av_latent(32, 32, 56)[0], model, "test", json.dumps(plans[0].as_dict()), json.dumps(recipe_32)
    ).values
    high_0, low_0, _ = runtime.EasyH3NativeResult.execute(empty_high, state_0, low_latent=empty_low).values
    runtime.EasyH3NativeArtifact.execute("test", 0, info, high_0, raw_audio, low_latent=low_0, video_path=str(video_file))

    from utils.h3_native_status import native_project_versions
    manifest = runtime.read_native_manifest(tmp_path / "easy_media" / "projects" / "test")
    assert native_project_versions(manifest)["tasks"][0]["versions"][0]["sampling_pass"] == "selflift"

    preflight = sys.modules["easy_media.utils.h3_native_preflight"]
    recipe_64 = {**recipe_32, "target_width": 64, "target_height": 64, "allow_vae_fallback": True}
    anchor_snap = runtime.generation_snapshot(manifest, plans[0].segment_id)
    with pytest.raises(runtime.NativePlanError, match="allow_vae_fallback does not rebuild anchor keystones.*start a new anchor"):
        preflight.anchor_sources(
            tmp_path / "easy_media" / "projects" / "test",
            plans, plans[1], preflight.native_stage_layout(recipe_64), recipe_64, False, None, anchor_snap,
        )
