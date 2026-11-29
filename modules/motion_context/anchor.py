"""Anchor continuity for H3 tasks: hold, Context Noise, Keystone, Keystone Attention and restore.

Based on roycho87/geiru_context_suite (formerly clown_context_suite, GPL-3.0). Geiru
Context holds the start of the previous shot's tail at the start of a shot, with the
recommended drop_last of 17 frames: of the 39 overlap frames the first 22 are held and
the last 17 are drawn again, to the previous shot's sound, which is held for the whole
overlap. Geiru Context Noise (ethanfel's context noise) gives the held latents after the
first part of the current noise, fading to none at the join. Geiru Keystone locks the
anchor clip's first single-frame latent (the keystone) into the shot's first latent, and
Geiru Keystone Attention (keystone_attention.py) moves attention from the other held
latents to it. The real held latents are put back after sampling.

H3 video latents come in 17-frame blocks of (1, 4, 4, 4, 4) frames, so every fifth
latent is a single frame: the keystone is such a latent.

A task owns the whole overlap in the composed video, so the previous task's last 39
frames are replaced by this task's first 39: the held 22 copy them and the redrawn 17
continue from there.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import torch

from .core import (
    _audio_tail_from_latent,
    _merge_noise_mask,
    _noise_mask_streams,
    _official_nested_tensor,
    _steps_for_frames,
    _streams_from_latent,
    _video_tail_from_latent,
)

try:
    from ...utils.h3_anchor import context_noise_ramp
except ImportError:
    from utils.h3_anchor import context_noise_ramp

LOGGER = logging.getLogger("easy_media.h3_anchor")

BLOCK_FRAMES = 17
BLOCK_LATENTS = 5
AUDIO_TICKS_PER_FRAME = 5.0 / 3.0
# The held sound runs past the held picture to the end of the overlap, where the task's own
# sound takes over. Its last ticks are let go gradually (NikoDemon80's sound_release in
# ComfyUI-H3-Motion-Context): a hard switch pops on noisy sound like water or wind.
AUDIO_RELEASE_TICKS = 12
LOW_ORIGINALS_KEY = "h3_anchor_low_originals"
_RESTORE_KEY = "easy_media_h3_anchor_restore"


def _av_parts(latent: dict[str, Any], who: str) -> tuple[torch.Tensor, torch.Tensor]:
    parts = _streams_from_latent(latent)
    if len(parts) < 2:
        raise ValueError(f"{who}: the latent has no audio stream")
    video, audio = parts[:2]
    if video.ndim == 4:
        video = video.unsqueeze(0)
    if audio.ndim == 3:
        audio = audio.unsqueeze(0)
    if video.ndim != 5 or audio.ndim != 4:
        raise ValueError(f"{who}: expected H3 video/audio latent streams")
    return video, audio


def anchor_hold_latent(
    latent: dict[str, Any],
    context_latent: dict[str, Any],
    context_frames: int,
    held_frames: int,
    noise: float = 0.0,
    freeze_audio: bool = False,
) -> tuple[dict[str, Any], int, dict[int, torch.Tensor]]:
    """Geiru Context and Context Noise: hold the start of the previous task's tail in this task.

    The tail covers the ``context_frames`` overlap; its first ``held_frames`` are copied into the
    start of this task and locked, and the rest of the overlap is drawn again. The audio is held
    for the whole overlap, so the redrawn frames fit the previous task's sound, and released over
    its last ticks, never before the end of the held frames. ``noise`` gives the held latents
    after the first part of the current noise (``context_noise_ramp``); those latents are
    returned to be put back after sampling.
    ``freeze_audio`` keeps the incoming audio whole instead (the second pass, whose audio comes
    from the first). Returns the latent, the number of held video latents and the held latents
    to restore.
    """
    who = "easy h3 anchor hold"
    target_video, target_audio = _av_parts(latent, who)
    blocks, _, covered = _video_tail_from_latent(context_latent, int(context_frames))
    if covered != int(context_frames):
        raise RuntimeError(f"{who}: the context span changed")
    copied = torch.cat(blocks, dim=2)
    held_steps = _steps_for_frames(int(held_frames))
    if held_steps is None or int(held_frames) > int(context_frames):
        raise ValueError(f"{who}: {held_frames} held frames do not end on a latent within the overlap")
    if int(copied.shape[2]) >= int(target_video.shape[2]):
        raise ValueError(f"{who}: the overlap must be shorter than the task")
    if copied.shape[1] != target_video.shape[1] or copied.shape[3:] != target_video.shape[3:]:
        raise ValueError(f"{who}: the context and task video latents differ in shape")
    video = target_video.clone()
    video[:, :, :held_steps] = copied[:, :, :held_steps].to(device=video.device, dtype=video.dtype)
    video_mask = torch.ones_like(video[:, :1], dtype=torch.float32)
    video_mask[:, :, :held_steps] = 0.0
    ramp = context_noise_ramp(held_steps, noise)
    for index, value in ramp:
        video_mask[:, :, index] = value
    originals = {index: copied[:, :, index:index + 1].clone() for index, _ in ramp}

    audio = target_audio
    if freeze_audio:
        audio_mask = torch.zeros_like(audio[:, :1], dtype=torch.float32)
        held_ticks = int(audio.shape[-1])
    else:
        tail, tail_ticks, _ = _audio_tail_from_latent(context_latent, int(context_frames))
        held_ticks = min(tail_ticks, int(audio.shape[-1]) - 1)
        if tail.shape[:3] != audio.shape[:3]:
            raise ValueError(f"{who}: the context and task audio latents differ in shape")
        audio = audio.clone()
        audio[..., :held_ticks] = tail[..., :held_ticks].to(device=audio.device, dtype=audio.dtype)
        audio_mask = torch.ones_like(audio[:, :1], dtype=torch.float32)
        audio_mask[..., :held_ticks] = 0.0
        join = min(round(int(held_frames) * AUDIO_TICKS_PER_FRAME), held_ticks)
        release = min(AUDIO_RELEASE_TICKS, held_ticks - join)
        for index in range(release):
            audio_mask[..., held_ticks - release + index] = (index + 1.0) / (release + 1.0)

    old_video_mask, old_audio_mask = _noise_mask_streams(latent)
    output = latent.copy()
    output["samples"] = _official_nested_tensor((video, audio))
    output["noise_mask"] = _official_nested_tensor((
        _merge_noise_mask(video_mask, old_video_mask, "video"),
        _merge_noise_mask(audio_mask, old_audio_mask, "audio"),
    ))
    LOGGER.info("Anchor hold: video latents 0-%d held of %d, context noise %s, audio %s",
                held_steps - 1, int(copied.shape[2]), ", ".join(f"{index}: {value}" for index, value in ramp) or "off",
                "frozen" if freeze_audio else f"held for {held_ticks} ticks, released over the last {release}")
    return output, held_steps, originals


def anchor_low_context(context_latent: dict[str, Any], context_frames: int, held_frames: int,
                       keystone: torch.Tensor | None = None, noise: float = 0.0) -> dict[str, Any]:
    """The start SelfLift's low-resolution stage holds: the held latents of the previous task's
    low-resolution tail, with the low-resolution keystone in the first.

    SelfLift writes the end of its low context over the held start of the downsized latent, so
    the context is cut to the held latents here. The clean held latents that the keystone or
    Context Noise alters are attached under ``LOW_ORIGINALS_KEY`` so SelfLift can restore its
    saved low-resolution artifact without altering the trajectory lifted to high resolution.
    """
    who = "easy h3 anchor low context"
    blocks, _, covered = _video_tail_from_latent(context_latent, int(context_frames))
    if covered != int(context_frames):
        raise RuntimeError(f"{who}: the context span changed")
    held_steps = _steps_for_frames(int(held_frames))
    if held_steps is None or int(held_frames) > int(context_frames):
        raise ValueError(f"{who}: {held_frames} held frames do not end on a latent within the overlap")
    clean = torch.cat(blocks, dim=2)[:, :, :held_steps]
    video = clean.clone()
    originals = {index: clean[:, :, index:index + 1].clone() for index, _ in context_noise_ramp(held_steps, noise)}
    if keystone is not None:
        if keystone.ndim != 5 or keystone.shape[2] != 1:
            raise ValueError(f"{who}: expected the keystone as [B, C, 1, H, W]")
        if keystone.shape[1] != video.shape[1] or keystone.shape[3:] != video.shape[3:]:
            raise ValueError(f"{who}: the keystone {tuple(keystone.shape)} does not match the context {tuple(video.shape)}")
        originals[0] = clean[:, :, 0:1].clone()
        video[:, :, 0:1] = keystone.to(device=video.device, dtype=video.dtype)
    output = context_latent.copy()
    output["samples"] = _official_nested_tensor((video, *_streams_from_latent(context_latent)[1:]))
    if originals:
        output[LOW_ORIGINALS_KEY] = originals
    else:
        output.pop(LOW_ORIGINALS_KEY, None)
    return output


def anchor_keystone_latent(source: dict[str, Any], drawn_from_frame: int) -> torch.Tensor:
    """The keystone of an anchor task's saved latent, as [B, C, 1, H, W].

    The keystone is the first single-frame latent the task drew itself, from ``drawn_from_frame``
    on: latent 0 of a task that starts a chain, latent 10 of one that holds 22 frames. A
    passthrough task keeps only the last 39 frames of its clip, so it comes from those.
    """
    video = _streams_from_latent(source)[0]
    if video.ndim == 4:
        video = video.unsqueeze(0)
    if video.ndim != 5:
        raise ValueError("easy h3 anchor source: expected a 5-D video latent")
    last = BLOCK_LATENTS * ((int(video.shape[2]) - 1) // BLOCK_LATENTS)
    keystone = min(BLOCK_LATENTS * math.ceil(int(drawn_from_frame) / BLOCK_FRAMES), last)
    return video[:, :, keystone:keystone + 1].detach().to("cpu", copy=True).contiguous()


def graft_keystone(latent: dict[str, Any], keystone: torch.Tensor) -> tuple[dict[str, Any], dict[int, torch.Tensor]]:
    """Geiru Keystone: lock the keystone into the task's first latent.

    Returns the latent and the first latent it replaced when that latent was held, which
    the restore puts back after sampling.
    """
    who = "easy h3 anchor keystone"
    video, audio = _av_parts(latent, who)
    if keystone.ndim != 5 or keystone.shape[2] != 1:
        raise ValueError(f"{who}: expected the keystone as [B, C, 1, H, W]")
    if keystone.shape[1] != video.shape[1] or keystone.shape[3:] != video.shape[3:]:
        raise ValueError(f"{who}: the keystone {tuple(keystone.shape)} does not match the task {tuple(video.shape)}")
    old_video_mask, old_audio_mask = _noise_mask_streams(latent)
    held = old_video_mask is not None and float(old_video_mask[:, :, 0:1].max()) < 0.5
    original = video[:, :, 0:1].clone()
    video = video.clone()
    video[:, :, 0:1] = keystone.to(device=video.device, dtype=video.dtype)
    video_mask = torch.ones_like(video[:, :1], dtype=torch.float32)
    video_mask[:, :, 0:1] = 0.0
    output = latent.copy()
    output["samples"] = _official_nested_tensor((video, audio))
    audio_mask = old_audio_mask if old_audio_mask is not None else torch.ones_like(audio[:, :1], dtype=torch.float32)
    output["noise_mask"] = _official_nested_tensor((_merge_noise_mask(video_mask, old_video_mask, "video"), audio_mask))
    LOGGER.info("Anchor keystone: locked into latent 0")
    return output, ({0: original} if held else {})


def _put_back(latent: torch.Tensor, shapes: Any, originals: dict[int, torch.Tensor]) -> tuple[torch.Tensor, list[int]]:
    """A copy of a packed (or video-only) latent with the held latents in their slots again."""
    import comfy.utils

    multi = shapes is not None and len(shapes) > 1
    parts = [part.clone() for part in comfy.utils.unpack_latents(latent, shapes)] if multi else [latent.clone()]
    video = parts[0]
    done = []
    for slot, value in originals.items():
        if (video.ndim == 5 and slot < video.shape[2] and value.shape[1] == video.shape[1]
                and value.shape[3:] == video.shape[3:]):
            video[:, :, slot:slot + 1] = value.to(device=video.device, dtype=video.dtype)
            done.append(slot)
    parts[0] = video
    return (comfy.utils.pack_latents(parts)[0] if multi else parts[0]), done


def _restore_wrapper(originals: dict[int, torch.Tensor]):
    """OUTER_SAMPLE wrapper: put the held latents the keystone and Context Noise changed back
    into the output, and into the denoised latent the step callback sees, which sampler nodes
    return as their denoised output (the one a Project saves)."""
    def wrapper(executor, *args, **kwargs):
        shapes = kwargs.get("latent_shapes", None)
        args = list(args)
        # outer_sample(noise, latent_image, sampler, sigmas, denoise_mask, callback, ...)
        inner = args[5] if len(args) > 5 else kwargs.get("callback")
        if inner is not None:
            def callback(step, x0, x, total_steps):
                try:
                    x0 = _put_back(x0, shapes, originals)[0]
                except Exception as error:  # A preview or capture never stops the render.
                    LOGGER.warning("Anchor restore: could not put the held latent back into a step (%s)", error)
                return inner(step, x0, x, total_steps)
            if len(args) > 5:
                args[5] = callback
            else:
                kwargs["callback"] = callback
        out = executor(*args, **kwargs)
        try:
            out, done = _put_back(out, shapes, originals)
            if done:
                LOGGER.info("Anchor restore: put the held latent(s) %s back into the output", done)
        except Exception as error:  # A finished render is never lost over the restore.
            LOGGER.warning("Anchor restore: could not put the held latent back (%s); output left as sampled", error)
        return out
    return wrapper


def install_anchor_model(model: Any, originals: dict[int, torch.Tensor], attention: bool = False) -> Any:
    """Restore the held latents after sampling and, with ``attention``, favor the keystone in
    the task's first latent over the other held latents (Geiru Keystone Attention)."""
    if attention:
        from .keystone_attention import install_keystone_attention

        model = install_keystone_attention(model)
    if not originals:
        return model
    from comfy.patcher_extension import WrappersMP

    patched = model.clone()
    patched.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, _RESTORE_KEY, _restore_wrapper(originals))
    return patched
