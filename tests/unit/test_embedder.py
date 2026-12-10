"""bge-m3 wrapper logic (dense + sparse) with a tiny fake model, so no download is needed."""

import math

import torch

from app.core.config import Settings
from app.retrieval.embedder import BGEM3Embedder

HIDDEN = 8
CLS, PAD, EOS, UNK = 0, 1, 2, 3


class FakeTokenizer:
    """Each word becomes token id 10 + its length; adds CLS ... EOS and pads."""

    cls_token_id, pad_token_id, eos_token_id, unk_token_id = CLS, PAD, EOS, UNK

    def __init__(self):
        self.calls: list[int] = []

    def _ids(self, text):
        return [10 + len(w) for w in text.split()]

    def __call__(self, texts, padding=False, truncation=False, max_length=None,
                 return_tensors=None, add_special_tokens=True):  # fmt: skip
        if isinstance(texts, str):
            return {"input_ids": self._ids(texts)}
        self.calls.append(len(texts))
        rows = [[CLS, *self._ids(t)][: max_length - 1] + [EOS] for t in texts]
        width = max(len(r) for r in rows)
        ids = [r + [PAD] * (width - len(r)) for r in rows]
        mask = [[1] * len(r) + [0] * (width - len(r)) for r in rows]
        return {"input_ids": torch.tensor(ids), "attention_mask": torch.tensor(mask)}


class FakeModel(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.emb = torch.nn.Embedding(64, HIDDEN)
        torch.nn.init.uniform_(self.emb.weight, 0.1, 1.0)  # positive: every token has weight

    def forward(self, input_ids, attention_mask):
        class Out:
            pass

        out = Out()
        out.last_hidden_state = self.emb(input_ids)
        return out


def make(batch_size=2) -> tuple[BGEM3Embedder, FakeTokenizer]:
    torch.manual_seed(0)
    sparse = torch.nn.Linear(HIDDEN, 1)
    torch.nn.init.constant_(sparse.weight, 1.0)
    torch.nn.init.constant_(sparse.bias, 0.0)
    tok = FakeTokenizer()
    s = Settings(_env_file=None, embedding_batch_size=batch_size, embedding_max_length=64)
    emb = BGEM3Embedder(s, model=FakeModel().eval(), tokenizer=tok, sparse_linear=sparse,
                        device="cpu")  # fmt: skip
    return emb, tok


def test_dense_vectors_are_unit_length_with_model_width():
    emb, _ = make()
    out = emb.embed(["annual leave", "hotel cap in London"])
    for e in out:
        assert len(e.dense) == HIDDEN
        assert math.isclose(math.sqrt(sum(x * x for x in e.dense)), 1.0, rel_tol=1e-5)


def test_sparse_keeps_one_max_weight_per_token_and_drops_special_tokens():
    emb, _ = make()
    (e,) = emb.embed(["aa bb cc ddd"])  # ids 12, 12, 12, 13
    assert set(e.sparse) == {12, 13}
    assert not {CLS, PAD, EOS, UNK} & set(e.sparse)
    assert all(w > 0 for w in e.sparse.values())


def test_padding_does_not_change_a_text_embedding():
    emb, _ = make(batch_size=4)
    alone = emb.embed(["aa bb"])[0]
    padded = emb.embed(["aa bb", "a much longer sentence with many more words"])[0]
    assert alone.sparse == padded.sparse
    assert all(
        math.isclose(a, b, abs_tol=1e-6) for a, b in zip(alone.dense, padded.dense, strict=True)
    )


def test_batches_and_order_are_preserved():
    emb, tok = make(batch_size=2)
    texts = ["one two three four five", "a", "bb cc", "ddd"]
    out = emb.embed(texts)
    assert tok.calls == [2, 2]
    for text, e in zip(texts, out, strict=True):
        assert e.sparse == emb.embed([text])[0].sparse


def test_empty_input_and_token_count():
    emb, _ = make()
    assert emb.embed([]) == []
    assert emb.count_tokens("three words here") == 3
