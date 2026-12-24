"""In-process BGE-M3 CPU inference, shared by graphs in this process."""

import os
import threading
import weakref
from importlib.util import find_spec

from . import models

_sessions = weakref.WeakValueDictionary()
_load_lock = threading.Lock()


def installed():
    return all(
        find_spec(name) is not None for name in ("numpy", "tokenizers", "onnxruntime", "filelock")
    )


class LocalEmbedding:
    model = "bge-m3"
    dim = 1024

    def __init__(self):
        if not installed():
            raise ImportError("Install mcs-core[local] to use local BGE-M3")
        self.root = models.directory()
        self.original = (self.root / models.ORIGINAL[0]).is_file()
        self.offline = models.offline()
        self.version = "int8-v1" if self.original else "xenova-int8-" + models.WEIGHTS[2][:16]
        self._runtime = None

    @property
    def fingerprint(self):
        return f"{self.model}:{self.version}:{self.dim}"

    def encode(self, texts):
        if self._runtime is None:
            with _load_lock:
                key = (self.root, self.version)
                runtime = _sessions.get(key)
                if runtime is None:
                    files = models.ensure(self.root, original=self.original, offline=self.offline)
                    runtime = _Runtime(*files)
                    _sessions[key] = runtime
                self._runtime = runtime
        return self._runtime.encode(texts)


class _Runtime:
    def __init__(self, weights, tokenizer):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = int(os.getenv("MCS_ONNX_THREADS", "0"))
        self.session = ort.InferenceSession(
            str(weights), options, providers=["CPUExecutionProvider"]
        )
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=8192)
        self.with_types = any(item.name == "token_type_ids" for item in self.session.get_inputs())
        self.lock = threading.Lock()

    def encode(self, texts):
        import numpy as np

        ids = [self.tokenizer.encode(t).ids for t in texts]
        order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
        result = np.empty((len(ids), 1024), dtype="<f4")
        # Match storyteller-embed padding, order and batch sizes. Dynamic
        # quantization can change the result when the batch changes.
        with self.lock:
            start = 0
            while start < len(ids):
                end = start + 1
                while (
                    end < len(ids)
                    and end - start < 32
                    and len(ids[order[end]]) * (end - start + 1) <= 4096
                ):
                    end += 1
                batch = order[start:end]
                tokens = np.full((len(batch), len(ids[batch[-1]])), 1, dtype=np.int64)
                mask = np.zeros_like(tokens)
                for row, i in enumerate(batch):
                    tokens[row, : len(ids[i])] = ids[i]
                    mask[row, : len(ids[i])] = 1
                inputs = {"input_ids": tokens, "attention_mask": mask}
                if self.with_types:
                    inputs["token_type_ids"] = np.zeros_like(tokens)
                hidden = self.session.run(None, inputs)[0]
                result[batch] = hidden[:, 0, :]
                start = end
        norms = np.linalg.norm(result, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or not (norms > 0).all():
            raise ValueError("Invalid local embedding")
        return result / norms
