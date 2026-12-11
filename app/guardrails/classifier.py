"""Small text classifiers used by the guardrails, run on the Mac GPU (MPS, fp16) like the
re-ranker: the prompt-injection model (DeBERTa) and the toxicity model (Detoxify's toxic-bert).

LLM Guard can't be installed next to Docling (it pins transformers 4.51; we have 5.x), so its
PromptInjection model is loaded here directly. `model`/`tokenizer` can be injected for tests;
unit tests use `FakeClassifier`-style objects with the same `scores()` method instead.
"""

import threading
from functools import lru_cache

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.retrieval.embedder import pick_device

log = get_logger(__name__)


class TextClassifier:
    """`scores(texts)` → one {label: 0..1} dict per text.

    `activation`: "softmax" (one label wins, e.g. SAFE / INJECTION) or "sigmoid" (independent
    labels, e.g. toxic / insult / threat)."""

    def __init__(self, model_name: str, activation: str, max_length: int,
                 settings: Settings | None = None, *, model=None, tokenizer=None,
                 device: str | None = None):  # fmt: skip
        self.settings = settings or get_settings()
        self.model_name, self.activation, self.max_length = model_name, activation, max_length
        self._model, self._tokenizer, self._device = model, tokenizer, device
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()  # one batch at a time on the GPU
        self.labels: list[str] = []
        if model is not None:
            self.labels = self._labels(model)

    @staticmethod
    def _labels(model) -> list[str]:
        id2label = getattr(model.config, "id2label", {}) or {}
        return [str(id2label[i]).lower() for i in sorted(id2label)]

    def load(self) -> None:
        if self._model is not None and self._tokenizer is not None:
            return
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        with self._lock:
            if self._model is not None and self._tokenizer is not None:
                return
            device = self._device or pick_device(self.settings.guard_model_device)
            half = self.settings.guard_model_fp16 and device != "cpu"
            dtype = torch.float16 if half else torch.float32
            model = AutoModelForSequenceClassification.from_pretrained(self.model_name,
                                                                       dtype=dtype)  # fmt: skip
            self._tokenizer = AutoTokenizer.from_pretrained(self.model_name)
            self._model = model.to(device).eval()
            self._device = device
            self.labels = self._labels(model)
            log.info("guard_model_loaded", model=self.model_name, device=device, dtype=str(dtype))

    def scores(self, texts: list[str]) -> list[dict[str, float]]:
        if not texts:
            return []
        import torch

        self.load()
        out: list[dict[str, float]] = []
        size = max(1, self.settings.guard_model_batch_size)
        for start in range(0, len(texts), size):
            batch = texts[start : start + size]
            enc = self._tokenizer(batch, padding=True, truncation=True,
                                  max_length=self.max_length, return_tensors="pt")  # fmt: skip
            enc = {k: v.to(self._device) for k, v in enc.items()}
            with self._run_lock, torch.inference_mode():
                logits = self._model(**enc).logits.float()
                probs = logits.softmax(-1) if self.activation == "softmax" else logits.sigmoid()
                rows = probs.cpu().tolist()
            out += [dict(zip(self.labels, row, strict=True)) for row in rows]
        return out


@lru_cache
def get_injection_classifier() -> TextClassifier:
    s = get_settings()
    return TextClassifier(s.injection_model, "softmax", s.injection_max_length, s)


@lru_cache
def get_toxicity_classifier() -> TextClassifier:
    s = get_settings()
    return TextClassifier(s.toxicity_model, "sigmoid", s.toxicity_max_length, s)
