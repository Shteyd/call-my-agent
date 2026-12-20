"""Inference-only LoRA for the MLX Fish dual autoregressive transformer.

This module is imported only by the native speech worker.
"""

import json

import mlx.core as mx
from mlx import nn


class AdaptedLinear(nn.Module):
    def __init__(self, base, a, b, scale):
        super().__init__()
        out, width = base.weight.shape
        if isinstance(base, nn.QuantizedLinear):
            width = width * 32 // base.bits
        if a.shape[0] != width or b.shape != (a.shape[1], out):
            raise ValueError("Incompatible adapter dimensions")
        self.base = base
        self.a = a.astype(mx.bfloat16)
        self.b = b.astype(mx.bfloat16)
        self.scale = scale

    def __call__(self, x):
        output = self.base(x)
        return output + (((x @ self.a) @ self.b) * self.scale).astype(output.dtype)


def install(model, path):
    tensors, meta = mx.load(str(path), return_metadata=True)
    if meta.get("format") != "fish-line-v1":
        raise ValueError("Unknown line voice format")
    cfg = json.loads(meta["layers"])
    net = model.model
    for key, layers in (("layers", net.layers), ("fast_layers", net.fast_layers)):
        count = cfg["slow" if key == "layers" else "fast"]
        if not 0 <= count <= len(layers):
            raise ValueError("Incompatible layer count")
        for index in range(len(layers) - count, len(layers)):
            attention = layers[index].attention
            for name in ("wqkv", "wo"):
                prefix = f"{key}.{index}.attention.{name}."
                a, b = (tensors.pop(prefix + k) for k in ("lora_a", "lora_b"))
                if a.ndim != 2 or a.shape[1] != cfg["rank"]:
                    raise ValueError("Incompatible adapter rank")
                base = getattr(attention, name)
                setattr(attention, name, AdaptedLinear(base, a, b, cfg["scale"]))
    texts, codes = [], []
    for i in range(2):
        tokens = tensors.pop(f"prompt.{i}.text")
        audio = tensors.pop(f"prompt.{i}.codes")
        if (
            tokens.ndim != 1
            or not 1 <= tokens.size <= 1024
            or audio.ndim != 2
            or audio.shape[0] != net.num_codebooks
            or not 1 <= audio.shape[1] <= 512
            or audio.dtype != mx.int32
            or audio.min().item() < 0
            or audio.max().item() >= model.config.audio_decoder_config.vocab_size
        ):
            raise ValueError("Invalid encoded reference")
        texts.append(
            model.tokenizer.decode(
                tokens.tolist(), skip_special_tokens=False, clean_up_tokenization_spaces=False
            )
        )
        codes.append(audio)
    if tensors:
        raise ValueError("Unexpected line voice weights")
    model.eval()
    mx.eval(net.parameters())
    return texts, codes
