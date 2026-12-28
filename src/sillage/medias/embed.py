"""Sentence embeddings of article titles, on CPU, with ONNX Runtime (no PyTorch). Titles never leave the machine.

The model is pinned by repository revision and by the SHA-256 of every file; a file that does not match is refused.
Library facts read from the installed versions (onnxruntime 1.32, tokenizers 1.0): the model takes input_ids,
attention_mask and token_type_ids (int64) and returns last_hidden_state; the sentence vector is the mean of the
token vectors over the attention mask (the model's own 1_Pooling config), then L2-normalised.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx

from ..config import ROOT

MODEL_DIR = Path(os.environ.get("SILLAGE_MODEL_DIR") or ROOT / "data" / "models")
MODEL = {
    "name": "paraphrase-multilingual-MiniLM-L12-v2 (int8)",
    "repo": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    "revision": "e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
    "licence": "Apache-2.0",
    "prefix": "",
    "maxTokens": 64,
    "files": {
        "onnx/model_qint8_avx512_vnni.onnx": "783fea82d71a58179b830a4dbd2d58447e640609e98eedf9ffa12622d375a672",
        "tokenizer.json": "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
    },
    "onnx": "onnx/model_qint8_avx512_vnni.onnx",
}


def model_path(model: dict = MODEL, root: Path | None = None) -> Path:
    return (root or MODEL_DIR) / model["revision"]


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(model: dict = MODEL, root: Path | None = None) -> Path:
    """Download the pinned files that are missing (or wrong) and check their hash. Returns the model directory."""
    d = model_path(model, root)
    for rel, sha in model["files"].items():
        dest = d / rel
        if dest.exists() and _sha(dest) == sha:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/{rel}"
        tmp = dest.with_suffix(".part")
        with httpx.stream("GET", url, follow_redirects=True, timeout=120) as r:
            r.raise_for_status()
            with tmp.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        if _sha(tmp) != sha:
            tmp.unlink()
            raise RuntimeError(f"{rel}: hash differs from the pinned one")
        tmp.replace(dest)
    return d


class Embedder:
    def __init__(self, model: dict = MODEL, root: Path | None = None):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        d = model_path(model, root)
        for rel, sha in model["files"].items():
            if not (d / rel).exists() or _sha(d / rel) != sha:
                raise FileNotFoundError(f"model file {rel} missing or altered in {d}: run `sillage medias-modele`")
        self._np, self.model = np, model
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1  # same arithmetic order on every machine
        so.inter_op_num_threads = 1
        self._s = ort.InferenceSession(str(d / model["onnx"]), so, providers=["CPUExecutionProvider"])
        self._tok = Tokenizer.from_file(str(d / model.get("tokenizer", "tokenizer.json")))
        self._tok.enable_truncation(model["maxTokens"])
        self._tok.enable_padding(pad_id=self._tok.token_to_id("<pad>") or 0, pad_token="<pad>")

    def encode(self, texts: list[str], batch: int = 32):
        """L2-normalised vectors, one row per text, rounded to 4 decimals (hardware noise must not move a threshold)."""
        np = self._np
        order = sorted(range(len(texts)), key=lambda i: (len(texts[i]), texts[i]))  # fixed batches: fixed results
        out = np.zeros((len(texts), 384), dtype=np.float32)
        for k in range(0, len(order), batch):
            idx = order[k:k + batch]
            enc = self._tok.encode_batch([self.model["prefix"] + texts[i] for i in idx])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            h = self._s.run(None, {"input_ids": ids, "attention_mask": mask,
                                   "token_type_ids": np.zeros_like(ids)})[0]
            m = mask[:, :, None].astype(np.float32)
            v = (h * m).sum(1) / np.maximum(m.sum(1), 1e-9)
            v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
            out[idx] = v
        return np.round(out, 4)
