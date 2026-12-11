"""Re-ranking with BAAI/bge-reranker-v2-m3: reads the question and each passage together and
scores how well the passage answers it (0..1, sigmoid of the model's logit).

Runs on the Mac's GPU (MPS) in half precision, loaded on first use (~1.1 GB). `model` and
`tokenizer` can be injected; unit tests use tiny fakes.
"""

import threading
from functools import lru_cache
from pathlib import Path

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.retrieval.embedder import pick_device

log = get_logger(__name__)
MODEL_FILES = [
    "config.json",
    "model.safetensors",
    "sentencepiece.bpe.model",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
]


class Reranker:
    def __init__(self, settings: Settings | None = None, *, model=None, tokenizer=None,
                 device: str | None = None):  # fmt: skip
        self.settings = settings or get_settings()
        self._model, self._tokenizer, self._device = model, tokenizer, device
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()  # one batch at a time on the GPU (several users)

    def _model_dir(self) -> Path:
        from huggingface_hub import snapshot_download

        name = self.settings.reranker_model
        try:
            return Path(snapshot_download(name, allow_patterns=MODEL_FILES, local_files_only=True))
        except Exception:
            log.info("reranker_downloading", model=name)
            return Path(snapshot_download(name, allow_patterns=MODEL_FILES))

    def load(self) -> None:
        if self._model is not None and self._tokenizer is not None:
            return
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        with self._lock:
            if self._model is not None and self._tokenizer is not None:
                return
            path = self._model_dir()
            device = self._device or pick_device(self.settings.reranker_device)
            half = self.settings.reranker_fp16 and device != "cpu"
            dtype = torch.float16 if half else torch.float32
            model = AutoModelForSequenceClassification.from_pretrained(path, dtype=dtype)
            self._tokenizer = AutoTokenizer.from_pretrained(path)
            self._model = model.to(device).eval()
            self._device = device
            log.info("reranker_loaded", model=self.settings.reranker_model, device=device,
                     dtype=str(dtype))  # fmt: skip

    @property
    def device(self) -> str:
        if self._device is None:
            self._device = pick_device(self.settings.reranker_device)
        return self._device

    def score(self, question: str, passages: list[str]) -> list[float]:
        """One 0..1 relevance score per passage, in the same order."""
        if not passages:
            return []
        import torch

        self.load()
        s = self.settings
        scores: list[float] = []
        for start in range(0, len(passages), max(1, s.reranker_batch_size)):
            batch = passages[start : start + max(1, s.reranker_batch_size)]
            enc = self._tokenizer(
                [question] * len(batch), batch, padding=True, truncation="only_second",
                max_length=s.reranker_max_length, return_tensors="pt",
            )  # fmt: skip
            enc = {k: v.to(self.device) for k, v in enc.items()}
            with self._run_lock, torch.inference_mode():
                logits = self._model(**enc).logits.view(-1).float()
                batch_scores = torch.sigmoid(logits).cpu().tolist()
            scores.extend(batch_scores)
        return scores


@lru_cache
def get_reranker() -> Reranker:
    return Reranker()
