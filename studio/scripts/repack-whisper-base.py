"""Repack the pinned Whisper-base weights for the legacy whisper.cpp loader.

The native loader's tensor names/layout follow upstream convert-h5-to-ggml.py.
The source GGUF's Q8 matrices and FP16 convolution weights are verbatim. Q8
vectors and positional embeddings expand exactly into required FP32 storage.
"""

from base64 import b64decode
from hashlib import sha256
import json
from math import prod
from pathlib import Path
import re
from struct import calcsize, pack, unpack
import sys

import numpy as np

SOURCE_HASH = "7073e51db7ab02b38cc4fceeac39adc2d7a19beb98badf66aa708f4f0ac71aa9"
VOCAB_HASH = "b34b360dbb493e781e479794586d661700670d65564001f23024971d1f2fa126"
F32, F16, Q8 = 0, 1, 8
Q8_BLOCK = np.dtype([("scale", "<f2"), ("weights", "i1", (32,))])
ATTENTION = {"k_proj": "key", "q_proj": "query", "v_proj": "value", "out_proj": "out"}
LAYER_NAMES = {
    "self_attn_layer_norm": "attn_ln", "encoder_attn_layer_norm": "cross_attn_ln",
    "final_layer_norm": "mlp_ln", "fc1": "mlp.0", "fc2": "mlp.2",
}


def target_name(name: str) -> str:
    name = name.removeprefix("model.")
    match = re.fullmatch(r"(encoder|decoder)\.layers\.(\d+)\.(.+)\.(weight|bias)", name)
    if match:
        group, layer, term, parameter = match.groups()
        if term in LAYER_NAMES:
            native = LAYER_NAMES[term]
        else:
            attention, projection = term.split(".")
            native = ("attn" if attention == "self_attn" else "cross_attn") + "." + ATTENTION[projection]
        return f"{group}.blocks.{layer}.{native}.{parameter}"
    name = name.replace("encoder.layer_norm.", "encoder.ln_post.")
    name = name.replace("decoder.layer_norm.", "decoder.ln.")
    name = name.replace("embed_positions.weight", "positional_embedding")
    return name.replace("decoder.embed_tokens.weight", "decoder.token_embedding.weight")


def repack(source: Path, vocabulary: Path, destination: Path) -> dict:
    raw = source.read_bytes()
    vocab = vocabulary.read_bytes()
    assert sha256(raw).hexdigest() == SOURCE_HASH
    assert sha256(vocab).hexdigest() == VOCAB_HASH
    with source.open("rb") as stream:
        def scalar(fmt):
            return unpack("<" + fmt, stream.read(calcsize("<" + fmt)))[0]

        def string():
            return stream.read(scalar("Q")).decode("utf-8")

        assert stream.read(4) == b"GGUF" and scalar("I") == 3
        tensor_count, metadata_count = scalar("Q"), scalar("Q")
        assert tensor_count == 246 and metadata_count == 3
        metadata = {}
        for _ in range(metadata_count):
            name, kind = string(), scalar("I")
            metadata[name] = string() if kind == 8 else scalar("I")
        assert metadata == {"general.architecture": "whisper", "whisper.n_mels": 80, "whisper.n_vocab": 51865}
        tensors = {}
        for _ in range(tensor_count):
            name = string()
            dimensions = tuple(scalar("Q") for _ in range(scalar("I")))
            tensors[name] = dimensions, scalar("I"), scalar("Q")
        payload_offset = (stream.tell() + 31) // 32 * 32

    assert tensors["model.encoder.embed_positions.weight"][0] == (512, 1500)
    assert tensors["model.decoder.embed_positions.weight"][0] == (512, 448)
    assert tensors["model.decoder.embed_tokens.weight"][0] == (512, 51865)
    assert {name.split(".")[3] for name in tensors if name.startswith("model.encoder.layers.")} == set("012345")
    assert {name.split(".")[3] for name in tensors if name.startswith("model.decoder.layers.")} == set("012345")

    tokens = []
    for line in vocab.splitlines():
        token, index = line.split()
        assert int(index) == len(tokens)
        tokens.append(b"" if token == b"=" else b64decode(token, validate=True))
    assert len(tokens) == 50257

    def payload(dimensions, kind, offset):
        size = prod(dimensions)
        if kind == Q8:
            assert size % 32 == 0
            byte_count = size // 32 * Q8_BLOCK.itemsize
        else:
            byte_count = size * {F32: 4, F16: 2}[kind]
        return memoryview(raw)[payload_offset + offset:payload_offset + offset + byte_count]

    direct = expanded = 0
    with destination.open("wb") as output:
        # Original multilanguage Whisper base topology. Quantization version 2, Q8_0.
        output.write(pack("<12i", 0x67676D6C, 51865, 1500, 512, 8, 6, 448, 512, 8, 6, 80, 2007))
        mel_dimensions, kind, mel_offset = tensors.pop("mel_filters")
        assert mel_dimensions == (201, 80) and kind == F32
        output.write(pack("<2i", 80, 201))
        output.write(payload(mel_dimensions, kind, mel_offset))
        output.write(pack("<i", len(tokens)))
        for token in tokens:
            output.write(pack("<i", len(token)))
            output.write(token)
        for name, (dimensions, source_kind, offset) in tensors.items():
            native = target_name(name)
            data = payload(dimensions, source_kind, offset)
            native_kind = source_kind
            if len(dimensions) == 1 or native.endswith("positional_embedding"):
                assert source_kind == Q8
                blocks = np.frombuffer(data, dtype=Q8_BLOCK)
                data = (blocks["scale"].astype("<f4")[:, None] * blocks["weights"].astype("<f4")).tobytes()
                native_kind = F32
                expanded += 1
            else:
                assert (len(dimensions), source_kind) in ((3, F16), (2, Q8)), (native, dimensions, source_kind)
                direct += 1
            if native in ("encoder.conv1.bias", "encoder.conv2.bias"):
                dimensions = (1, *dimensions)
            encoded_name = native.encode("utf-8")
            output.write(pack("<3i", len(dimensions), len(encoded_name), native_kind))
            output.write(pack(f"<{len(dimensions)}i", *dimensions))
            output.write(encoded_name)
            output.write(data)
    return {
        "source_gguf_sha256": SOURCE_HASH, "vocabulary_sha256": VOCAB_HASH,
        "model_sha256": sha256(destination.read_bytes()).hexdigest(),
        "model_bytes": destination.stat().st_size,
        "verbatim_tensor_count": direct, "exactly_expanded_q8_tensor_count": expanded,
    }


if __name__ == "__main__":
    evidence = repack(*(Path(arg) for arg in sys.argv[1:]))
    print(json.dumps(evidence))
