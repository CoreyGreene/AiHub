"""The embedding model: text in, a list of numbers (a vector) out; text with similar meaning gets similar vectors.

A BERT-style model exported to ONNX (model.onnx + tokenizer.json in models_dir/<embed_model>), run with
onnxruntime on the CPU: small and quick, and no PyTorch. Vectors are the first token's output (CLS pooling, as bge
models are trained), scaled to length 1, so comparing two is a dot product.
"""

import os
import threading
from pathlib import Path

import numpy as np

from . import settings

MAX_TOKENS = 512


class EmbedError(Exception):
    pass


def model_folder(cfg: dict) -> Path:
    base = os.environ.get("AIHUB_MODELS_DIR") or cfg.get("models_dir") or ""
    if not base:
        raise EmbedError("Finder doesn't know where its models are: start it from AiHub, or set models_dir in "
                         "server/settings.local.json.")
    return Path(base).expanduser() / cfg.get("embed_model", "")


class Embedder:
    def __init__(self):
        self.lock = threading.Lock()
        self.name = None
        self.session = None
        self.tokenizer = None

    def _load(self, cfg: dict) -> None:
        name = cfg.get("embed_model", "")
        if self.session is not None and self.name == name:
            return
        folder = model_folder(cfg)
        if not (folder / "model.onnx").exists() or not (folder / "tokenizer.json").exists():
            raise EmbedError(f"The embedding model isn't there: {folder} needs model.onnx and tokenizer.json.")
        import onnxruntime
        from tokenizers import Tokenizer

        tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        tok.enable_truncation(MAX_TOKENS)
        tok.enable_padding()
        opts = onnxruntime.SessionOptions()
        opts.log_severity_level = 3
        self.session = onnxruntime.InferenceSession(str(folder / "model.onnx"), opts,
                                                    providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tokenizer, self.name = tok, name

    def vectors(self, texts: list[str], cfg: dict | None = None, batch: int = 16) -> np.ndarray:
        """One vector per text, as float32 rows of length 1."""
        cfg = cfg or settings.load()
        with self.lock:
            self._load(cfg)
            out = []
            for i in range(0, len(texts), batch):
                enc = self.tokenizer.encode_batch(texts[i:i + batch])
                feed = {"input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                        "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
                        "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64)}
                hidden = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
                cls = hidden[:, 0, :]
                out.append(cls / np.linalg.norm(cls, axis=1, keepdims=True))
            return np.vstack(out).astype(np.float32) if out else np.zeros((0, 0), np.float32)

    def query(self, text: str, cfg: dict | None = None) -> np.ndarray:
        cfg = cfg or settings.load()
        return self.vectors([cfg.get("query_prefix", "") + text], cfg)[0]


embedder = Embedder()
