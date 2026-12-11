"""bge-m3 embeddings: a dense vector and a sparse (lexical) vector from one model pass.

This follows bge-m3's own "M3" recipe (as in the FlagEmbedding library) directly on top of
transformers, because FlagEmbedding pins older transformers versions than Docling needs:
- dense  = the [CLS] hidden state, L2-normalised (1024 numbers);
- sparse = relu(sparse_linear(hidden state)) for every token, keeping the highest weight per
  token id and dropping special tokens. Keys are token ids, which Qdrant uses as sparse indices.

Runs on the Mac's GPU (MPS) when available, in half precision. The model is loaded on first use.
"""

import threading
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)
MODEL_FILES = [
    "config.json",
    "pytorch_model.bin",
    "sparse_linear.pt",
    "sentencepiece.bpe.model",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
]


@dataclass
class Embedding:
    dense: list[float]
    sparse: dict[int, float] = field(default_factory=dict)


def pick_device(preference: str) -> str:
    import torch

    if preference != "auto":
        return preference
    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


class BGEM3Embedder:
    """Thread-safe, lazily loaded bge-m3 encoder.

    `model`, `tokenizer` and `sparse_linear` can be injected (tests use tiny fakes).
    """

    def __init__(self, settings: Settings | None = None, *, model=None, tokenizer=None,
                 sparse_linear=None, device: str | None = None):  # fmt: skip
        self.settings = settings or get_settings()
        self._model, self._tokenizer, self._sparse = model, tokenizer, sparse_linear
        self._device = device
        self._path: Path | None = None
        self._lock = threading.Lock()
        # One batch at a time on the GPU: the API may index an upload while answering questions.
        # Taken per batch, so a question can slip in between an upload's batches.
        self._run_lock = threading.Lock()

    # ---------- loading ----------

    def _model_dir(self) -> Path:
        """Local model folder: the cached copy if present, else download it (once, ~2.3 GB)."""
        if self._path is None:
            from huggingface_hub import snapshot_download

            name = self.settings.embedding_model
            try:
                path = snapshot_download(name, allow_patterns=MODEL_FILES, local_files_only=True)
            except Exception:
                log.info("embedder_downloading", model=name)
                path = snapshot_download(name, allow_patterns=MODEL_FILES)
            self._path = Path(path)
        return self._path

    @property
    def tokenizer(self):
        if self._tokenizer is None:
            from transformers import AutoTokenizer

            self._tokenizer = AutoTokenizer.from_pretrained(self._model_dir())
        return self._tokenizer

    def load(self) -> None:
        if self._model is not None and self._sparse is not None:
            return
        import torch
        from transformers import AutoModel

        with self._lock:
            if self._model is not None and self._sparse is not None:
                return
            path = self._model_dir()
            device = self._device or pick_device(self.settings.embedding_device)
            half = self.settings.embedding_fp16 and device != "cpu"
            dtype = torch.float16 if half else torch.float32
            model = AutoModel.from_pretrained(path, dtype=dtype)
            sparse = torch.nn.Linear(model.config.hidden_size, 1)
            sparse.load_state_dict(
                torch.load(path / "sparse_linear.pt", map_location="cpu", weights_only=True)
            )
            self._model = model.to(device).eval()
            self._sparse = sparse.to(device=device, dtype=dtype).eval()
            self._device = device
            log.info("embedder_loaded", model=self.settings.embedding_model, device=device,
                     dtype=str(dtype))  # fmt: skip

    @property
    def device(self) -> str:
        if self._device is None:
            self._device = pick_device(self.settings.embedding_device)
        return self._device

    # ---------- tokens ----------

    def count_tokens(self, text: str) -> int:
        return len(self.tokenizer(text, add_special_tokens=False)["input_ids"])

    def _special_ids(self) -> set[int]:
        tok = self.tokenizer
        ids = {tok.cls_token_id, tok.eos_token_id, tok.pad_token_id, tok.unk_token_id}
        return {i for i in ids if i is not None}

    # ---------- encoding ----------

    def embed(self, texts: list[str], max_length: int | None = None) -> list[Embedding]:
        """Embed texts (in batches, shortest first to limit padding). Order is preserved."""
        if not texts:
            return []
        self.load()
        max_length = max_length or self.settings.embedding_max_length
        batch_size = max(1, self.settings.embedding_batch_size)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        results: list[Embedding | None] = [None] * len(texts)
        for start in range(0, len(order), batch_size):
            idx = order[start : start + batch_size]
            with self._run_lock:
                encoded = self._encode([texts[i] for i in idx], max_length)
            for i, emb in zip(idx, encoded, strict=True):
                results[i] = emb
        return results  # type: ignore[return-value]

    def embed_query(self, text: str) -> Embedding:
        return self.embed([text], max_length=self.settings.embedding_query_max_length)[0]

    def _encode(self, texts: list[str], max_length: int) -> list[Embedding]:
        import torch

        batch = self.tokenizer(
            texts, padding=True, truncation=True, max_length=max_length, return_tensors="pt"
        )
        batch = {k: v.to(self.device) for k, v in batch.items()}
        with torch.inference_mode():
            hidden = self._model(**batch).last_hidden_state  # (B, L, H)
            dense = torch.nn.functional.normalize(hidden[:, 0].float(), dim=-1)
            weights = torch.relu(self._sparse(hidden)).squeeze(-1).float()  # (B, L)
        dense_rows = dense.cpu().tolist()
        weight_rows = weights.cpu().tolist()
        id_rows = batch["input_ids"].cpu().tolist()
        mask_rows = batch["attention_mask"].cpu().tolist()
        special = self._special_ids()
        out = []
        for d, ids, ws, mask in zip(dense_rows, id_rows, weight_rows, mask_rows, strict=True):
            sparse: dict[int, float] = {}
            for tid, w, m in zip(ids, ws, mask, strict=True):
                if not m or tid in special or w <= 0:
                    continue
                if w > sparse.get(tid, 0.0):
                    sparse[tid] = w
            out.append(Embedding(dense=d, sparse=sparse))
        return out


@lru_cache
def get_embedder() -> BGEM3Embedder:
    return BGEM3Embedder()
