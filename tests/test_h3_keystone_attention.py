from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
import torch
import torch.nn.functional as F

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.motion_context import keystone_attention as ka  # noqa: E402


@pytest.fixture(autouse=True)
def _untried_ways(monkeypatch):
    # Which ways work is remembered for the whole session; every test starts from none tried.
    monkeypatch.setattr(ka, "_WORKS", {name: None for name in ka._WORKS})


def _optimized_attention(q, k, v, heads, mask=None, skip_reshape=False, transformer_options=None, **kwargs):
    """ComfyUI's optimized_attention for [B, H, T, D] inputs: returns [B, T, H * D]."""
    return F.scaled_dot_product_attention(q, k, v).transpose(1, 2).reshape(q.shape[0], q.shape[2], -1)


@pytest.fixture
def comfy(monkeypatch):
    """The parts of ComfyUI the install imports. Other tests leave their own stand-ins for
    ComfyUI's modules in sys.modules, so these tests bring theirs."""
    modules = {
        "comfy": types.ModuleType("comfy"),
        "comfy.ldm": types.ModuleType("comfy.ldm"),
        "comfy.ldm.modules": types.ModuleType("comfy.ldm.modules"),
        "comfy.ldm.modules.attention": types.SimpleNamespace(optimized_attention=_optimized_attention),
        "comfy.model_management": types.SimpleNamespace(cast_to=lambda weight, device=None: weight, in_training=False),
        "comfy.patcher_extension": types.SimpleNamespace(WrappersMP=types.SimpleNamespace(DIFFUSION_MODEL="diffusion_model")),
        "comfy.quant_ops": types.SimpleNamespace(ck=None),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(modules[parent], child, module)


class _Attention(torch.nn.Module):
    """H3's attention module (comfy/ldm/minimax/model.py Attention) as it runs without rope."""

    def __init__(self, hidden=32, heads=4, head_dim=8):
        super().__init__()
        self.heads, self.head_dim = heads, head_dim
        self.qkv_proj = torch.nn.Linear(hidden, heads * head_dim * 3, bias=False)
        self.q_norm = torch.nn.RMSNorm(head_dim, eps=1e-6)
        self.k_norm = torch.nn.RMSNorm(head_dim, eps=1e-6)
        self.out_proj = torch.nn.Linear(heads * head_dim, hidden, bias=False)

    def forward(self, x, rope_freqs=None, transformer_options={}):
        tokens = x.shape[0]
        q, k, v = self.qkv_proj(x).split(self.heads * self.head_dim, dim=-1)
        q = self.q_norm(q.view(tokens, self.heads, self.head_dim)).transpose(0, 1).unsqueeze(0)
        k = self.k_norm(k.view(tokens, self.heads, self.head_dim)).transpose(0, 1).unsqueeze(0)
        v = v.view(tokens, self.heads, self.head_dim).transpose(0, 1).unsqueeze(0)
        return self.out_proj(_optimized_attention(q, k, v, self.heads, skip_reshape=True).squeeze(0))


def _mask(held, frames=4, height=4, width=4):
    mask = torch.ones(1, 1, frames, height, width)
    for latent, value in held.items():
        mask[:, :, latent] = value
    return mask


def test_the_keystone_is_the_fully_held_first_latent_and_the_context_the_other_held_rows():
    # Four latents of 4 x 4, so four 2 x 2 rows each. Context Noise leaves mask values between 0 and 1:
    # below one half a row still counts as held.
    key, context = ka.keystone_rows(_mask({0: 0.0, 1: 0.4, 2: 0.6}), (1, 24, 4, 4, 4), (0,))
    assert key.tolist() == [True] * 4 + [False] * 12
    assert context.tolist() == [False] * 4 + [True] * 4 + [False] * 8
    # An odd latent size is padded to whole rows, like the model does.
    key, context = ka.keystone_rows(_mask({0: 0.0, 1: 0.0}, height=3, width=3), (1, 24, 4, 3, 3), (0,))
    assert int(key.sum()) == 4 and int(context.sum()) == 4
    # Nothing to balance: no mask, a first latent that is not wholly held, or no other held row.
    assert ka.keystone_rows(None, (1, 24, 4, 4, 4), (0,)) is None
    partly = _mask({0: 0.0, 1: 0.0})
    partly[:, :, 0, 0, 0] = 1.0
    assert ka.keystone_rows(partly, (1, 24, 4, 4, 4), (0,)) is None
    assert ka.keystone_rows(_mask({0: 0.0}), (1, 24, 4, 4, 4), (0,)) is None
    assert ka.keystone_rows(_mask({0: 0.0, 1: 0.0}), (1, 24, 5, 4, 4), (0,)) is None


def _reweighted(q, k, v, key_index, context_index, balance):
    """The same attention worked out from the full weights: inside the keystone's and the
    context's joint share, the keystone's weights count ``balance`` times."""
    weights = torch.softmax(q @ k.transpose(-1, -2) * q.shape[-1] ** -0.5, dim=-1)
    key_share = weights[..., key_index].sum(-1, keepdim=True)
    context_share = weights[..., context_index].sum(-1, keepdim=True)
    new_key_share = (key_share + context_share) * balance * key_share / (balance * key_share + context_share)
    weights = weights.clone()
    weights[..., key_index] *= new_key_share / key_share
    weights[..., context_index] *= (key_share + context_share - new_key_share) / context_share
    assert torch.allclose(weights.sum(-1), torch.ones_like(weights.sum(-1)), atol=1e-5)
    out = weights @ v
    return out.transpose(1, 2).reshape(q.shape[0], q.shape[2], -1), key_share, new_key_share


def _own(q, k, v, mask=None):
    return F.scaled_dot_product_attention(q, k, v)


@pytest.mark.parametrize("route,own", [("torch", None), ("own", _own), ("sage", _own)])
def test_balanced_attention_moves_attention_from_the_context_to_the_keystone_only(route, own):
    torch.manual_seed(7)
    q, k, v = (torch.randn(1, 2, 10, 8) for _ in range(3))
    key_index, context_index = torch.tensor([2, 3]), torch.tensor([4, 5, 6])
    plain = F.scaled_dot_product_attention(q, k, v).transpose(1, 2).reshape(1, 10, 16)
    noted = []
    out = ka.balanced_attention(q, k, v, key_index, context_index, 20.0, route, own,
                                lambda *shares: noted.append(shares))
    expected, key_share, new_key_share = _reweighted(q, k, v, key_index, context_index, 20.0)
    assert torch.allclose(out, expected, atol=1e-5) and not torch.allclose(out, plain, atol=1e-3)
    # The keystone gains what the context loses; the rest of each token's attention is as it was.
    before, after, context_share = noted[0]
    assert torch.allclose(before, key_share, atol=1e-5) and torch.allclose(after, new_key_share, atol=1e-5)
    assert torch.all(after > before) and torch.all(after <= before + context_share + 1e-6)
    # A balance of 1 is the model's own attention.
    assert torch.allclose(ka.balanced_attention(q, k, v, key_index, context_index, 1.0, route, own), plain, atol=1e-5)


class _Patcher:
    """The parts of ComfyUI's ModelPatcher the install uses."""

    def __init__(self, diffusion_model):
        self.diffusion_model = diffusion_model
        self.object_patches = {}
        self.wrappers = {}

    def clone(self):
        copy = _Patcher(self.diffusion_model)
        copy.object_patches = dict(self.object_patches)
        copy.wrappers = dict(self.wrappers)
        return copy

    def get_model_object(self, name):
        assert name == "diffusion_model"
        return self.diffusion_model

    def add_object_patch(self, name, value):
        self.object_patches[name] = value

    def add_wrapper_with_key(self, kind, key, wrapper):
        self.wrappers[key] = wrapper


def _h3_model(blocks=48):
    torch.manual_seed(3)
    attentions = [_Attention().requires_grad_(False) for _ in range(blocks)]
    return _Patcher(types.SimpleNamespace(blocks=[types.SimpleNamespace(attn=attention) for attention in attentions]))


def _call(patched, block, tokens, mask):
    """One model call through the install's wrapper, as far as one block's attention."""
    layout = types.SimpleNamespace(seq_len=tokens.shape[0], segments=[(0, 3, "text"), (3, tokens.shape[0], "video")])
    topts = {"minimax_h3_layout": layout}
    forward = patched.object_patches[f"diffusion_model.blocks.{block}.attn.forward"]

    def executor(x, timestep, context, transformer_options, **kwargs):
        return forward(tokens.clone(), transformer_options=transformer_options)

    video = torch.zeros(1, 24, 4, 4, 4)
    return patched.wrappers[ka.KEY](executor, [video, torch.zeros(1, 32, 2, 10)], None, None, topts, denoise_mask=mask)


def test_install_balances_the_lighting_blocks_only_on_calls_that_hold_a_keystone_and_context(comfy):
    model = _h3_model()
    tokens = torch.randn(19, 32)  # Three text tokens and the 16 rows of four 4 x 4 latents.
    stock = model.diffusion_model.blocks[31].attn(tokens.clone())
    held = _mask({0: 0.0, 1: 0.0, 2: 0.0})

    patched = ka.install_keystone_attention(model)
    assert patched is not model and model.object_patches == {} and model.wrappers == {}
    assert sorted(patched.object_patches) == sorted(f"diffusion_model.blocks.{index}.attn.forward"
                                                    for index in ka.LIGHTING_BLOCKS)
    assert not torch.allclose(_call(patched, 31, tokens, held), stock, atol=1e-3)
    # Without a keystone and context in the noise mask (a task that starts a chain), or on a call
    # whose layout it cannot place them in, the block runs its own attention.
    assert torch.equal(_call(patched, 31, tokens, None), stock)
    assert torch.equal(_call(patched, 31, tokens, _mask({0: 0.0})), stock)
    # A wrapper inside this one that tiles the video gives the blocks other rows than the mask describes.
    tiled = torch.randn(11, 32)
    assert torch.equal(_call(patched, 31, tiled, held), model.diffusion_model.blocks[31].attn(tiled.clone()))
    # At a balance next to 1 the balanced path gives the block's own result: its own projections,
    # normalization and head order.
    nearly = ka.install_keystone_attention(model, balance=1.00001)
    assert torch.allclose(_call(nearly, 31, tokens, held), stock, atol=1e-4)
    # A balance of 1 changes nothing, so nothing is installed.
    assert ka.install_keystone_attention(model, balance=1.0) is model


def test_install_refuses_a_model_that_is_not_h3(comfy):
    with pytest.raises(ValueError, match="needs a MiniMax H3 model"):
        ka.install_keystone_attention(_Patcher(types.SimpleNamespace(blocks=None)))
    with pytest.raises(ValueError, match="this model has 40"):
        ka.install_keystone_attention(_h3_model(40))


def test_sparse_attention_is_kept_when_inner_layout_does_not_match(comfy):
    model = _h3_model()
    patched = ka.install_keystone_attention(model)
    held = _mask({0: 0.0, 1: 0.0, 2: 0.0})
    seen_attention = []

    def sparse_block(args, extra):
        return extra["original_block"]({**args, "attention": "sparse_producer"})

    def run_call(token_count):
        layout = types.SimpleNamespace(seq_len=token_count, segments=[(0, 3, "text"), (3, token_count, "video")])
        topts = {"minimax_h3_layout": layout, "patches_replace": {"dit": {("double_block", 31): sparse_block}}}

        def executor(x, timestep, context, transformer_options, **kwargs):
            block_fn = transformer_options["patches_replace"]["dit"][("double_block", 31)]
            block_fn({"img": torch.zeros(token_count, 32), "transformer_options": transformer_options},
                     {"original_block": lambda a: seen_attention.append(a.get("attention"))})
            return x

        video = torch.zeros(1, 24, 4, 4, 4)
        patched.wrappers[ka.KEY](executor, [video, torch.zeros(1, 32, 2, 10)], None, None, topts, denoise_mask=held)

    # Matching layout (19 tokens = 3 text + 16 video rows): sparse attention is stripped so balance applies.
    run_call(19)
    # Mismatched inner layout (11 tokens): Keystone Attention skips the call, so sparse attention stays on.
    run_call(11)
    assert seen_attention == [None, "sparse_producer"]


def test_keystone_attention_pauses_malloc_graph_for_cached_index_lifecycle(comfy, monkeypatch):
    events: list[str] = []

    class _PauseScope:
        def __enter__(self):
            events.append("enter")

        def __exit__(self, *_args):
            events.append("exit")

    monkeypatch.setattr(ka, "_pause_malloc_graph", lambda: _PauseScope())

    patched = ka.install_keystone_attention(_h3_model(), blocks=(31,))
    held = torch.ones(1, 1, 4, 4, 4)
    held[:, :, 0] = 0.0
    held[:, :, 1] = 0.2
    layout = types.SimpleNamespace(seq_len=19, segments=[(0, 3, "text"), (3, 19, "video")])
    topts = {
        "minimax_h3_layout": layout,
        "patches_replace": {
            "dit": {
                ("double_block", 31): lambda args, extra: extra["original_block"](args)
            }
        },
    }

    def executor(x, timestep, context, transformer_options, **_kwargs):
        block_fn = transformer_options["patches_replace"]["dit"][("double_block", 31)]
        block_fn(
            {"img": torch.zeros(19, 32), "transformer_options": transformer_options},
            {"original_block": lambda a: a},
        )
        assert transformer_options[ka.KEY]["cache"]
        return x

    patched.wrappers[ka.KEY](
        executor, [torch.zeros(1, 24, 4, 4, 4), torch.zeros(1, 32, 2, 10)], None, None, topts, denoise_mask=held
    )
    assert topts[ka.KEY]["cache"] == {}
    # Paused for keystone_rows, for cached index allocation, and for finally cleanup.
    assert events == ["enter", "exit", "enter", "exit", "enter", "exit"]


def test_the_default_balance_is_the_suites():
    # geiru_context_suite 1.1.27: 10 held brightness as well as 20 over ten scenes (NerdNotes tests 24 and 27).
    assert ka.KEYSTONE_BALANCE == 10.0


@pytest.mark.parametrize("route,own", [("torch", None), ("own", _own)])
def test_the_last_step_gives_the_same_result_in_slices_and_written_in_place(route, own, monkeypatch):
    torch.manual_seed(11)
    q, k, v = (torch.randn(1, 2, 10, 8) for _ in range(3))
    key_index, context_index = torch.tensor([0, 1]), torch.tensor([5, 6, 7])
    expected = _reweighted(q, k, v, key_index, context_index, 10.0)[0]
    whole = ka.balanced_attention(q, k, v, key_index, context_index, 10.0, route, own)
    # Slices shorter than the ten tokens, with a last one that is not full.
    monkeypatch.setattr(ka, "BLEND_SLICE", 3)
    sliced = ka.balanced_attention(q, k, v, key_index, context_index, 10.0, route, own)
    assert torch.allclose(whole, expected, atol=1e-5) and torch.equal(sliced, whole)
    # The block's forward hands over its output for these heads and gets nothing back.
    into = torch.zeros(10, 16)
    assert ka.balanced_attention(q, k, v, key_index, context_index, 10.0, route, own, into=into) is None
    assert torch.equal(into, whole[0])


def test_running_out_of_memory_is_passed_on_with_one_line_on_what_to_change(comfy, monkeypatch, caplog):
    patched = ka.install_keystone_attention(_h3_model(), blocks=(31,))
    held = _mask({0: 0.0, 1: 0.0, 2: 0.0})

    def full(*args, **kwargs):
        raise torch.OutOfMemoryError("CUDA out of memory")

    monkeypatch.setattr(ka, "balanced_attention", full)
    with caplog.at_level("WARNING", logger="easy_media.h3_anchor"):
        for _ in range(2):
            with pytest.raises(torch.OutOfMemoryError):
                _call(patched, 31, torch.randn(19, 32), held)
    lines = [record.getMessage() for record in caplog.records if "out of memory in block 31" in record.getMessage()]
    assert len(lines) == 1 and "1 of 4 heads" in lines[0] and "head_chunks" in lines[0]
