"""Geiru Keystone Attention for Anchor continuity.

Ported from roycho87/geiru_context_suite, keystone_attention.py at e959cf7 (GPL-3.0), with the
suite's default settings fixed: balance 10 on the 13 lighting blocks, taken from the carried
context. The node's other choices (custom blocks, taking from every part of the attention, a
latent tacked onto the back of the video) are left out; the attention code is the suite's.
The default balance and the lower-memory last step follow the suite at a4a74cc (1.1.43); its
flash-kernel route, H3 Streamed Blocks support and head_chunks setting are not ported.

Every token's attention adds up to 100%: prompt, reference pictures, audio, the new frames,
the carried context (the frames held from the previous task) and the keystone (the anchor's
clean frame in the first latent). This leaves every share the size H3 would make it, except
the one shared by the keystone and the carried context. Inside that share only, ``balance``
moves attention from the carried context to the keystone.

Per attention call, per token, per head, exact:
- One normal attention pass, plus each token's keystone share (pK) and context share (pC).
- Two small passes over only the keystone keys and only the context keys give what each part
  contributes.
- Inside the shared part S = pK + pC, the keystone gets S * b*pK / (b*pK + pC) instead of pK;
  the context gets the rest of S. The output is corrected by that shift.
"""

from __future__ import annotations

import contextlib
import logging
import types
from typing import Any, Callable

import torch
import torch.nn.functional as F

LOGGER = logging.getLogger("easy_media.h3_anchor")


def _pause_malloc_graph() -> Any:
    """Allocate and release cross-block index tensors outside ComfyUI's aimdo malloc_graph."""
    try:
        import comfy.model_prefetch

        return comfy.model_prefetch.pause_malloc_graph()
    except (ImportError, AttributeError):
        return contextlib.nullcontext()

KEY = "easy_media_h3_keystone_attention"
# A weight on the keystone: each keystone token counts this many times when the shared part is
# divided. The suite's default since 1.1.27: over ten scenes of 20 clips, 10 held brightness as
# well as 20, and the keystone's share levels off near 10 (roycho87/NerdNotes, tests 24 and 27).
KEYSTONE_BALANCE = 10.0
# Tokens per slice in the last step of the balance, which keeps its float32 temporaries small.
BLEND_SLICE = 8192
# The blocks found to carry brightness on H3 (roycho87/NerdNotes, tests 19 to 21).
LIGHTING_BLOCKS = (31, 32, 33, 36, 37, 38, 39, 40, 41, 42, 43, 44, 47)

# Which ways of doing the balanced attention work on this machine: None = not tried yet.
_WORKS: dict[str, bool | None] = {"sage": None, "own": None, "torch": None}


def _torch_lse(q: torch.Tensor, k: torch.Tensor, v: torch.Tensor, scale: float) -> tuple[torch.Tensor, torch.Tensor]:
    """PyTorch's memory-efficient attention kernel, which also returns each row's log-sum-exp. [B, H, T, D]."""
    o, lse = torch.ops.aten._scaled_dot_product_efficient_attention(q, k, v, None, True, 0.0, False, scale=scale)[:2]
    return o, lse.float()[..., :q.shape[2]]


def _sage_lse(q: torch.Tensor, k: torch.Tensor, v: torch.Tensor, scale: float) -> tuple[torch.Tensor, torch.Tensor]:
    """Sage attention that also returns each row's log-sum-exp (natural log, of the scaled scores)."""
    from sageattention import sageattn

    o, lse = sageattn(q, k, v, tensor_layout="HND", is_causal=False, sm_scale=scale, return_lse=True)
    return o, lse.float().reshape(q.shape[0], q.shape[1], -1)[..., :q.shape[2]]


def _sage_plain(q: torch.Tensor, k: torch.Tensor, v: torch.Tensor, mask: Any = None) -> torch.Tensor:
    """Plain Sage attention, for cards where Sage cannot return the log-sum-exp. [B, H, T, D]."""
    from sageattention import sageattn

    return sageattn(q, k, v, tensor_layout="HND", is_causal=False)


def _under_sparse(override: Any) -> tuple[bool, Any]:
    """ComfyUI's Model Sparse Attention puts its own attention override on the hook. Returns
    (it is that one, the override that was there before it or None)."""
    if not getattr(override, "__module__", "").endswith("nodes_sparse_attention"):
        return False, None
    try:
        under = override.__closure__[override.__code__.co_freevars.index("previous")].cell_contents
    except (AttributeError, IndexError, TypeError, ValueError):
        under = None
    return True, under


def _is_oom(error: BaseException) -> bool:
    return isinstance(error, torch.OutOfMemoryError) or "out of memory" in str(error).lower()


def _try(name: str, what: str, fn: Callable[[], Any]) -> Any:
    """Run one way of doing the balanced attention. The first time it fails it is switched off
    (and the next way is used); once it has worked, a later error is a real one and is raised."""
    if _WORKS[name] is False:
        return None
    try:
        result = fn()
    except Exception as error:
        if _WORKS[name] or _is_oom(error):  # Running out of memory says nothing about whether this way works.
            raise
        _WORKS[name] = False
        LOGGER.warning("Keystone attention: %s does not work here (%s); using the next way (slower) "
                       "until ComfyUI restarts", what, error)
        return None
    if _WORKS[name] is None:
        _WORKS[name] = True
        LOGGER.info("Keystone attention: balanced attention by %s", what)
    return result


def keystone_rows(denoise_mask: torch.Tensor | None, video_shape: tuple[int, ...],
                  slots: tuple[int, ...]) -> tuple[torch.Tensor, torch.Tensor] | None:
    """Which video rows (2x2 latent patches, in token order) are the keystone and which the
    carried context, as two bool vectors, or None when the mask does not show both.

    A row is held when its whole patch has a noise mask below 0.5. The keystone is a fully held
    latent in ``slots``; the context is every other held row.
    """
    if denoise_mask is None:
        return None
    mask = denoise_mask[0, 0].to(torch.float32)
    latent_t = int(video_shape[2])
    if mask.dim() != 3 or mask.shape[0] != latent_t:
        return None
    height = int(video_shape[3]) + int(video_shape[3]) % 2
    width = int(video_shape[4]) + int(video_shape[4]) % 2
    held = F.pad((mask < 0.5).float(), (0, width - mask.shape[-1], 0, height - mask.shape[-2]), mode="replicate") > 0.5
    held = held.reshape(latent_t, height // 2, 2, width // 2, 2).all(dim=4).all(dim=2)
    rows = held.reshape(latent_t, -1).cpu()
    anchor = torch.zeros(latent_t, dtype=torch.bool)
    for slot in slots:
        if 0 <= slot < latent_t:
            anchor[slot] = True
    anchor &= rows.all(dim=1)  # Only fully held latents count as the keystone.
    key = (anchor[:, None] & rows).reshape(-1)
    context = (~anchor[:, None] & rows).reshape(-1)
    if not bool(key.any()) or not bool(context.any()):
        return None
    return key, context


def shift_to_keystone(out: torch.Tensor, key_out: torch.Tensor, context_out: torch.Tensor,
                      key_share: torch.Tensor, context_share: torch.Tensor,
                      balance: float) -> tuple[torch.Tensor, torch.Tensor]:
    """Move attention from the context to the keystone inside the part the two share.

    ``out`` is the normal attention output, ``key_out`` and ``context_out`` the outputs of attention
    over only the keystone keys and only the context keys, and the shares each token's attention on
    them; all are [B, H, T, ...]. ``out`` is corrected in place, in slices of tokens so the float32
    temporaries stay slice-sized on long tasks. Returns it and the keystone's new share.
    """
    shared = key_share + context_share
    weighted = balance * key_share + context_share
    new_key_share = torch.where(weighted > 1e-12, shared * balance * key_share / weighted.clamp_min(1e-12), key_share)
    delta = new_key_share - key_share  # The keystone gains delta, the context loses it.
    for start in range(0, out.shape[2], BLEND_SLICE):
        part = slice(start, start + BLEND_SLICE)
        moved = key_out[:, :, part].float()
        moved.sub_(context_out[:, :, part].float()).mul_(delta[:, :, part]).add_(out[:, :, part].float())
        out[:, :, part] = moved.to(out.dtype)
        del moved
    return out, new_key_share


def _flat(out: torch.Tensor, into: torch.Tensor | None = None) -> torch.Tensor | None:
    """[B, H, T, D] -> [B, T, H * D]. With ``into`` (the block's output for these heads, [T, H * D])
    it is written there in slices of tokens instead, so no second full-size copy is made."""
    batch, heads, tokens, d = out.shape
    if into is None:
        return out.transpose(1, 2).reshape(batch, tokens, heads * d)
    for start in range(0, tokens, BLEND_SLICE):
        into[start:start + BLEND_SLICE] = out[0, :, start:start + BLEND_SLICE].transpose(0, 1).reshape(-1, heads * d)
    return None


def balanced_attention(q: torch.Tensor, k: torch.Tensor, v: torch.Tensor, key_index: torch.Tensor,
                       context_index: torch.Tensor, balance: float, route: str = "torch",
                       own: Callable[..., torch.Tensor] | None = None,
                       note: Callable[[torch.Tensor, torch.Tensor, torch.Tensor], None] | None = None,
                       into: torch.Tensor | None = None) -> torch.Tensor | None:
    """The balanced attention for one group of heads: q, k, v are [1, H, T, D]; returns [1, T, H * D],
    or writes it into ``into`` ([T, H * D]) and returns None.

    It needs the normal output, each token's keystone and context share, and what the keystone and
    the context each contribute. The ways, fastest that fits first:
    - "sage": where Sage is this block's attention. One Sage pass that also returns each row's
      log-sum-exp; the shares are exp(log-sum-exp of that part - log-sum-exp of everything).
    - "own": any other attention the model is set to. It runs twice: the normal pass, and once more
      over two marker channels, which reads the shares straight out.
    - "torch": PyTorch's memory-efficient kernel for everything (it returns the log-sum-exp too).
    - the last way: PyTorch attention with two extra value channels. Works everywhere, slowest.
    """
    d = q.shape[-1]
    scale = d ** -0.5
    batch, heads, tokens, _ = q.shape
    keys = k.shape[2]
    key_k, key_v = k.index_select(2, key_index), v.index_select(2, key_index)
    context_k, context_v = k.index_select(2, context_index), v.index_select(2, context_index)

    def with_lse(main: Callable[[], tuple[torch.Tensor, torch.Tensor]]) -> tuple[torch.Tensor, ...]:
        out, lse = main()
        key_out, key_lse = _torch_lse(q, key_k, key_v, scale)
        context_out, context_lse = _torch_lse(q, context_k, context_v, scale)
        return (out, key_out, context_out, torch.exp(key_lse - lse).unsqueeze(-1),
                torch.exp(context_lse - lse).unsqueeze(-1))

    def with_own() -> tuple[torch.Tensor, ...]:
        out = own(q, k, v)
        mark = v.new_zeros(batch, heads, keys, d)
        mark[:, :, key_index, 0] = 1.0
        mark[:, :, context_index, 1] = 1.0
        shares = own(q, k, mark)
        del mark
        key_share = shares[..., 0:1].float().clamp_(0.0, 1.0)
        context_share = shares[..., 1:2].float().clamp_(0.0, 1.0)
        del shares
        return (out, F.scaled_dot_product_attention(q, key_k, key_v, scale=scale),
                F.scaled_dot_product_attention(q, context_k, context_v, scale=scale), key_share, context_share)

    result = None
    if route == "sage":
        result = _try("sage", "Sage", lambda: with_lse(lambda: _sage_lse(q, k, v, scale)))
    if result is None and own is not None and route in ("sage", "own"):
        result = _try("own", "the attention the model is set to", with_own)
    if result is None:
        result = _try("torch", "PyTorch's memory-efficient kernel", lambda: with_lse(lambda: _torch_lse(q, k, v, scale)))
    if result is None:
        # The last way: a full pass with two extra value channels, the keystone and context shares.
        marks = v.new_zeros(keys, 2)
        marks[key_index, 0] = 1.0
        marks[context_index, 1] = 1.0
        pad = (-(d + 2)) % 8
        wide = torch.cat([v, marks.view(1, 1, keys, 2).expand(batch, heads, keys, 2),
                          v.new_zeros(batch, heads, keys, pad)], dim=-1)
        full = F.scaled_dot_product_attention(q, k, wide, scale=scale)
        del wide
        result = (full[..., :d], F.scaled_dot_product_attention(q, key_k, key_v, scale=scale),
                  F.scaled_dot_product_attention(q, context_k, context_v, scale=scale),
                  full[..., d:d + 1].float(), full[..., d + 1:d + 2].float())
    out, key_out, context_out, key_share, context_share = result
    out, new_key_share = shift_to_keystone(out, key_out, context_out, key_share, context_share, balance)
    if note is not None:
        note(key_share, new_key_share, context_share)
    return _flat(out, into)


def install_keystone_attention(model: Any, slots: tuple[int, ...] = (0,), balance: float = KEYSTONE_BALANCE,
                               blocks: tuple[int, ...] = LIGHTING_BLOCKS) -> Any:
    """Return a clone of an H3 model whose ``blocks`` favor the keystone latents in ``slots``
    over the other held video latents, on every model call whose noise mask shows both."""
    import comfy.ldm.modules.attention as comfy_attention
    import comfy.model_management
    import comfy.patcher_extension
    import comfy.quant_ops

    balance = float(balance)
    chosen = tuple(sorted(set(int(block) for block in blocks)))
    if abs(balance - 1.0) < 1e-6 or not chosen or not slots:
        return model
    patched = model.clone()
    diffusion_model = patched.get_model_object("diffusion_model")
    h3_blocks = getattr(diffusion_model, "blocks", None)
    if not h3_blocks or not hasattr(h3_blocks[0], "attn") or not hasattr(h3_blocks[0].attn, "qkv_proj"):
        raise ValueError("easy h3 anchor: Keystone Attention needs a MiniMax H3 model; "
                         "turn it off in the Anchor settings for this model")
    if chosen[-1] >= len(h3_blocks):
        raise ValueError(f"easy h3 anchor: Keystone Attention runs on blocks up to {chosen[-1]}; "
                         f"this model has {len(h3_blocks)}")
    noted = {"shares": False, "sparse": False, "layout": False, "memory": False}

    def indices(topts: dict[str, Any], seq_len: int, device: Any) -> tuple[torch.Tensor, torch.Tensor] | None:
        state = topts.get(KEY)
        layout = topts.get("minimax_h3_layout")
        if not state or state["key"] is None or layout is None or getattr(layout, "seq_len", None) != seq_len:
            return None
        cache_key = (id(layout), str(device))
        if cache_key in state["cache"]:
            return state["cache"][cache_key]
        found = None
        for start, end, kind in layout.segments:
            if kind == "video" and state["key"].numel() == end - start:
                with _pause_malloc_graph():
                    found = ((torch.nonzero(state["key"]).flatten() + start).to(device),
                             (torch.nonzero(state["context"]).flatten() + start).to(device))
                break
        state["cache"][cache_key] = found
        if found is None and not noted["layout"]:
            # A wrapper inside this one changed the video the blocks see (spatial tiles).
            noted["layout"] = True
            LOGGER.warning("Keystone attention: the model call's video rows are not the ones its noise mask "
                           "describes (tiled sampling?); those calls run without the balance")
        return found

    # ComfyUI's Model Sparse Attention swaps a block's whole attention for its sparse one, which
    # would skip this. On model calls where the balance applies, these blocks run with their
    # normal attention instead; every other block stays sparse.
    def keep_dense(topts: dict[str, Any]) -> None:
        replace = topts.get("patches_replace")
        dit = replace.get("dit") if isinstance(replace, dict) else None
        if not dit:
            return
        new = None
        for index in chosen:
            fn = dit.get(("double_block", index))
            if fn is None or getattr(fn, "_easy_media_keeps_dense", False):
                continue

            def run(args: dict[str, Any], extra: dict[str, Any], _fn: Any = fn) -> Any:
                original = extra["original_block"]

                def plain(a: dict[str, Any]) -> Any:
                    call_topts = a.get("transformer_options") or {}
                    img = a.get("img")
                    tokens = img[0] if isinstance(img, list) else img
                    applies = (
                        indices(call_topts, int(tokens.shape[0]), tokens.device) is not None
                        if hasattr(tokens, "shape")
                        else bool((call_topts.get(KEY) or {}).get("key") is not None)
                    )
                    if a.get("attention") is not None and applies:
                        a = {name: value for name, value in a.items() if name != "attention"}
                        if not noted["sparse"]:
                            noted["sparse"] = True
                            LOGGER.info("Keystone attention: sparse attention is on; blocks %s stay on normal "
                                        "attention so the balance applies", ", ".join(map(str, chosen)))
                    return original(a)
                return _fn(args, {**extra, "original_block": plain})
            run._easy_media_keeps_dense = True
            if new is None:
                new = dict(dit)
            new[("double_block", index)] = run
        if new is not None:
            topts["patches_replace"] = {**replace, "dit": new}

    # 1) Per model call, find the keystone rows and the context rows (video rows only).
    def wrapper(executor: Any, x: Any, timestep: Any, context: Any, transformer_options: dict[str, Any] = {},
                *args: Any, **kwargs: Any) -> Any:
        state: dict[str, Any] = {"key": None, "context": None, "cache": {}}
        try:
            video = x[0] if isinstance(x, (list, tuple)) else x
            with _pause_malloc_graph():
                rows = keystone_rows(kwargs.get("denoise_mask"), tuple(video.shape), slots)
            if rows is not None:
                state["key"], state["context"] = rows
        except (AttributeError, IndexError, RuntimeError, TypeError, ValueError) as error:
            LOGGER.warning("Keystone attention: could not read the noise mask (%s); this call runs without it", error)
        transformer_options[KEY] = state
        if state["key"] is not None:
            try:
                keep_dense(transformer_options)
            except (AttributeError, KeyError, RuntimeError, TypeError, ValueError) as error:
                LOGGER.warning("Keystone attention: could not keep blocks off sparse attention (%s)", error)
        try:
            return executor(x, timestep, context, transformer_options, *args, **kwargs)
        finally:
            if state["cache"]:
                with _pause_malloc_graph():
                    state["cache"].clear()

    patched.add_wrapper_with_key(comfy.patcher_extension.WrappersMP.DIFFUSION_MODEL, KEY, wrapper)

    def note_shares(block: int) -> Callable[[torch.Tensor, torch.Tensor, torch.Tensor], None] | None:
        if noted["shares"]:
            return None

        def note(key_share: torch.Tensor, new_key_share: torch.Tensor, context_share: torch.Tensor) -> None:
            noted["shares"] = True
            before, after = float(key_share.float().mean()), float(new_key_share.float().mean())
            carried = float(context_share.float().mean())
            LOGGER.info("Keystone attention: balance x%g, block %d, first step: the keystone gets %.1f%% -> %.1f%% "
                        "of the attention (%.1fx), the carried frames %.1f%% -> %.1f%%", balance, block,
                        before * 100, after * 100, after / max(before, 1e-9), carried * 100,
                        (carried + before - after) * 100)
        return note

    # 2) This attention forward on the chosen blocks. It replaces whatever forward is there (H3's
    #    own, or another pack's patch), but only acts on calls where the balance applies; every
    #    other call goes to that previous forward untouched.
    def make_forward(previous: Any, block: int, stock: bool) -> Any:
        previous_fn = getattr(previous, "__func__", previous)
        previous_sage = "sage" in getattr(previous_fn, "__name__", "").lower()
        through_comfy = stock or bool(getattr(previous_fn, "_uses_optimized_attention", False))

        def how(attn: Any, topts: dict[str, Any]) -> tuple[str, Any]:
            """Which attention this block would use without this -> (route, that attention or None)."""
            if previous_sage:
                return "sage", _sage_plain
            if not through_comfy:
                return "torch", None  # Some other attention patch: it cannot be called, so PyTorch.
            override = topts.get("optimized_attention_override")
            if override is not None:
                sparse, under = _under_sparse(override)
                if sparse:  # This block stays dense: call what is under the sparse override.
                    topts = dict(topts)
                    if under is None:
                        topts.pop("optimized_attention_override", None)
                    else:
                        topts["optimized_attention_override"] = under
            preferred = getattr(attn, "comfy_attention", None) if stock else None
            extra = {"preferred_attention": preferred} if preferred is not None else {}

            def own(qg: torch.Tensor, kg: torch.Tensor, vg: torch.Tensor, mask: Any = None) -> torch.Tensor:
                heads = qg.shape[1]
                out = comfy_attention.optimized_attention(qg, kg, vg, heads, mask=mask, skip_reshape=True,
                                                          transformer_options=topts, **extra)
                return out.reshape(qg.shape[0], qg.shape[2], heads, -1).transpose(1, 2)

            picked = "optimized_attention_override" in topts or getattr(preferred, "function", None) is not None
            default = getattr(comfy_attention.optimized_attention, "__name__", "")
            return ("sage" if not picked and default == "attention_sage" else "own"), own

        def forward(self: Any, x: Any, rope_freqs: Any = None, transformer_options: dict[str, Any] = {}) -> torch.Tensor:
            topts = transformer_options if isinstance(transformer_options, dict) else {}
            state = topts.get(KEY)
            if not state or state.get("key") is None:
                return previous(x, rope_freqs=rope_freqs, transformer_options=transformer_options)
            tokens = x[0] if isinstance(x, list) else x
            seq_len = tokens.shape[0]
            found = indices(topts, seq_len, tokens.device)
            if found is None:
                return previous(x, rope_freqs=rope_freqs, transformer_options=transformer_options)
            if isinstance(x, list):
                x = x.pop()  # A low VRAM block patch hands the tokens over in a list.
            key_index, context_index = found
            device, dtype = x.device, x.dtype
            q, k, v = self.qkv_proj(x).split(self.heads * self.head_dim, dim=-1)
            del x
            v = v.view(seq_len, self.heads, self.head_dim)
            if rope_freqs is not None:
                q = q.view(1, seq_len, self.heads, self.head_dim)
                k = k.view(1, seq_len, self.heads, self.head_dim)
                q_weight = comfy.model_management.cast_to(self.q_norm.weight, device=device)
                k_weight = comfy.model_management.cast_to(self.k_norm.weight, device=device)
                rot = rope_freqs.shape[-3] * 2
                if comfy.model_management.in_training:
                    q, k = comfy.quant_ops.ck.rms_rope_split_half(
                        q, k, rope_freqs, q_weight, k_weight, epsilon=self.q_norm.eps, rot_dim=rot)
                else:
                    comfy.quant_ops.ck.rms_rope_split_half_(
                        q, k, rope_freqs, q_weight, k_weight, epsilon=self.q_norm.eps, rot_dim=rot)
                q = q[0]
                k = k[0]
            else:
                q = self.q_norm(q.view(seq_len, self.heads, self.head_dim))
                k = self.k_norm(k.view(seq_len, self.heads, self.head_dim))
            q = q.transpose(0, 1).unsqueeze(0)
            k = k.transpose(0, 1).unsqueeze(0)
            v = v.transpose(0, 1).unsqueeze(0)
            # Head groups keep the memory down (heads are independent, so the result is the same);
            # follows a low VRAM patch's head_chunks when it is set.
            groups = max(1, min(int(topts.get("minimax_head_chunks", 4) or 4), self.heads))
            route, own = how(self, topts)
            out = torch.empty((seq_len, self.heads * self.head_dim), dtype=dtype, device=device)
            first = 0
            for size in [self.heads // groups + (1 if index < self.heads % groups else 0) for index in range(groups)]:
                last = first + size
                try:
                    balanced_attention(q[:, first:last], k[:, first:last], v[:, first:last], key_index,
                                       context_index, balance, route, own, note_shares(block),
                                       into=out[:, first * self.head_dim:last * self.head_dim])
                except Exception as error:
                    # Passed on as it is: carrying on after it aborted ComfyUI on PyTorch's
                    # cudaMallocAsync allocator (geiru_context_suite 1.1.23).
                    if _is_oom(error) and not noted["memory"]:
                        noted["memory"] = True
                        LOGGER.warning(
                            "Keystone attention: out of memory in block %d with %d of %d heads at a time. Use a "
                            "smaller size or a shorter task, raise head_chunks on a MiniMax H3 Low VRAM Attention "
                            "node in front of the Project, or turn Keystone attention off in the Anchor settings",
                            block, size, self.heads)
                    raise
                first = last
            del q, k, v
            return self.out_proj(out)
        return forward

    others = set()
    for index in chosen:
        attn = h3_blocks[index].attn
        name = f"diffusion_model.blocks.{index}.attn.forward"
        previous = patched.object_patches.get(name)
        stock = previous is None
        if stock:
            previous = types.MethodType(type(attn).forward, attn)
        else:
            others.add(getattr(getattr(previous, "__func__", previous), "__name__", "patch"))
        patched.add_object_patch(name, types.MethodType(make_forward(previous, index, stock), attn))
    LOGGER.info("Keystone attention: balance x%g on blocks %s%s", balance, ", ".join(map(str, chosen)),
                f", on top of the attention patch already there ({', '.join(sorted(others))})" if others else "")
    return patched
