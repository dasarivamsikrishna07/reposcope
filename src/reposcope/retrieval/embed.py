"""Symbol embeddings with BAAI/bge-small-en-v1.5 (384-d), computed on CPU, stored in symbols.embedding.

Embeddings live on the symbol row, and symbol rows belong to a content-addressed file version, so a
file version is embedded once, ever. `embed_snapshot` only touches symbols of the snapshot whose
embedding IS NULL: the second commit of a repo embeds only the files that changed.

Two interchangeable backends produce the same vectors (min cosine 1.00000 between them, measured):
  onnx  (default)  onnxruntime + the model's published fp32 ONNX export + `tokenizers`. No torch
                   (~50 MB of wheels instead of ~1 GB), model load ~6 s instead of ~40 s cold.
  torch            sentence-transformers on CPU torch. Fallback when onnxruntime is missing.
Bulk throughput is the same at 256 tokens (~7 symbols/s each on the i5-1235U, interleaved A/B,
machine shared with other jobs); onnx is ~1.2-1.4x faster at 128. Force a backend with
REPOSCOPE_EMBED_BACKEND=onnx|torch. int8 dynamic quantisation was tried and rejected: cosine to fp32
only 0.97 mean / 0.95 min, i.e. a different model whose vectors must not be mixed with these.

All imports of the optional extras are lazy, so the package and the bm25 retriever work without them.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Protocol

import psycopg

from .. import store
from .filters import TEST_PATH_PATTERN, not_test_sql

if TYPE_CHECKING:  # numpy arrives with the embed extra; keep import-time deps to the base set
    import numpy as np
    import numpy.typing as npt

    Vectors = npt.NDArray[np.float32]

log = logging.getLogger(__name__)

MODEL_NAME = "BAAI/bge-small-en-v1.5"
# bge v1.5 retrieval convention: queries get this instruction, passages do not.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# Passages are cut at 256 word pieces, not bge's 512 maximum. Encoder cost grows (super)linearly with
# length and CPU throughput is the bottleneck (256 -> 128 measured ~1.5-1.9x faster). Measured on
# flask symbols: median 145 tokens, p90 382, so 256 keeps most symbols whole,
# and for the long ones it holds path, qualname, signature, docstring and the first ~20-30 lines of
# body, which is where intent lives. The header goes first, so tail truncation only drops body.
PASSAGE_MAX_TOKENS = int(os.environ.get("REPOSCOPE_EMBED_MAX_TOKENS", "256"))
# Issue text is the query: one per search, so keep the full window (titles + stack traces matter).
QUERY_MAX_TOKENS = 512
# Pre-cut by characters so a 20 kB function is never tokenized only to discard 95% of it
# (code averages ~3 chars per word piece, so 1500 chars still covers the 256-token window).
PASSAGE_MAX_CHARS = 1500

# Stored next to every vector. A symbol counts as embedded only if its tag matches the current one,
# so changing the model, REPOSCOPE_EMBED_MAX_TOKENS or the text layout re-embeds instead of mixing
# vector spaces. Bump TEXT_LAYOUT whenever `symbol_text` changes. (onnx and torch backends are not
# part of the tag: they produce the same vectors, min cosine 1.00000.)
TEXT_LAYOUT = 1
EMBED_TAG = f"{MODEL_NAME}|max_tokens={PASSAGE_MAX_TOKENS}|layout={TEXT_LAYOUT}"

DEFAULT_BATCH = 32         # model forward batch (texts are length-sorted first, so padding is small)
WRITE_CHUNK = 512           # symbols encoded + written + committed per round (resumable progress)


class Encoder(Protocol):
    def encode(self, texts: Sequence[str], max_tokens: int, batch_size: int) -> Vectors:
        """L2-normalised (n, 384) float32 embeddings, in input order."""
        ...


def _normalise(v: Vectors) -> Vectors:
    import numpy as np

    # unit vectors: cosine distance (<=>) and inner product then rank identically
    out: Vectors = (v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)).astype(np.float32)
    return out


class OnnxEncoder:
    """bge-small via onnxruntime: tokenize, run, CLS-pool (bge's pooling), normalise."""

    def __init__(self) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._tok = Tokenizer.from_file(_hub_file("tokenizer.json"))
        opts = ort.SessionOptions()
        threads = int(os.environ.get("REPOSCOPE_EMBED_THREADS", "0"))  # 0 = onnxruntime default
        if threads:
            opts.intra_op_num_threads = threads
        self._sess = ort.InferenceSession(_hub_file("onnx/model.onnx"), opts,
                                          providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._sess.get_inputs()}
        dim = self._sess.get_outputs()[0].shape[-1]
        _check_dim(dim)

    def encode(self, texts: Sequence[str], max_tokens: int, batch_size: int) -> Vectors:
        import numpy as np

        self._tok.enable_truncation(max_length=max_tokens)
        self._tok.enable_padding()
        out = np.zeros((len(texts), store.EMBED_DIM), dtype=np.float32)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))   # similar lengths per batch
        for b in range(0, len(order), batch_size):
            idx = order[b:b + batch_size]
            enc = self._tok.encode_batch([texts[i] for i in idx])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            feed = {"input_ids": ids,
                    "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)}
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = self._sess.run(None, feed)[0]
            out[idx] = hidden[:, 0]
        return _normalise(out)


class TorchEncoder:
    """bge-small via sentence-transformers on CPU torch (CLS pooling comes from the model config)."""

    def __init__(self) -> None:
        from sentence_transformers import SentenceTransformer

        self._model: Any = SentenceTransformer(MODEL_NAME, device="cpu")
        dim_fn = (getattr(self._model, "get_embedding_dimension", None)       # sentence-transformers 6
                  or self._model.get_sentence_embedding_dimension)
        _check_dim(dim_fn())

    def encode(self, texts: Sequence[str], max_tokens: int, batch_size: int) -> Vectors:
        self._model.max_seq_length = max_tokens
        out: Vectors = self._model.encode(list(texts), batch_size=batch_size, normalize_embeddings=True,
                                          convert_to_numpy=True, show_progress_bar=False)
        return out


def _hub_file(name: str) -> str:
    """Path of a model file in the HF cache; only touches the network when it is not cached yet."""
    from huggingface_hub import hf_hub_download

    try:
        return str(hf_hub_download(MODEL_NAME, name, local_files_only=True))
    except Exception:  # not cached (LocalEntryNotFoundError and friends vary across hub versions)
        return str(hf_hub_download(MODEL_NAME, name))


def _check_dim(dim: object) -> None:
    if dim != store.EMBED_DIM:
        raise RuntimeError(f"{MODEL_NAME} produces {dim}-d vectors but the schema stores "
                           f"vector({store.EMBED_DIM})")


@lru_cache(maxsize=1)
def get_encoder() -> Encoder:
    """Load the model once per process. Downloads ~130 MB to the Hugging Face cache on first use."""
    want = os.environ.get("REPOSCOPE_EMBED_BACKEND", "").lower()
    if want not in ("", "onnx", "torch"):
        raise ValueError(f"REPOSCOPE_EMBED_BACKEND must be onnx or torch, not {want!r}")
    errors: list[str] = []
    for name, cls in (("onnx", OnnxEncoder), ("torch", TorchEncoder)):
        if want and want != name:
            continue
        try:
            enc: Encoder = cls()
        except ImportError as e:
            errors.append(f"{name}: {e}")
            continue
        log.info("embedding backend: %s (%s)", name, MODEL_NAME)
        return enc
    raise RuntimeError("dense retrieval needs the embed extra: pip install -e \".[embed]\" "
                       f"({'; '.join(errors)})")


def symbol_text(path: str, qualname: str, kind: str, signature: str, docstring: str, source: str) -> str:
    """What a symbol is embedded as: location header, then signature/docstring, then source.

    The parser's `source` already starts with the signature and docstring for functions and classes,
    so those are only added when they are not in it (avoids spending tokens twice).
    """
    parts = [f"{path} :: {qualname} ({kind})"]
    if signature and signature not in source:
        parts.append(signature)
    if docstring and docstring not in source:
        parts.append(docstring)
    if source:
        parts.append(source)
    return "\n".join(parts)[:PASSAGE_MAX_CHARS]


def encode_passages(texts: Sequence[str], batch_size: int = DEFAULT_BATCH) -> Vectors:
    return get_encoder().encode(texts, PASSAGE_MAX_TOKENS, batch_size)


def encode_query(query: str) -> list[float]:
    vec = get_encoder().encode([QUERY_PREFIX + query], QUERY_MAX_TOKENS, 1)[0]
    return [float(x) for x in vec]


def vector_literal(vec: Sequence[float]) -> str:
    """pgvector text format; avoids a dependency on the pgvector Python adapter."""
    return "[" + ",".join(f"{x:.7g}" for x in vec) + "]"


@dataclass(frozen=True)
class EmbedReport:
    snapshot_id: int
    embedded: int        # symbols embedded this call
    already: int         # symbols of the snapshot that already had an embedding (shared versions)
    seconds: float

    @property
    def per_second(self) -> float:
        return self.embedded / self.seconds if self.seconds > 0 else 0.0


def _scope(exclude_tests: bool) -> str:
    return f"AND {not_test_sql('sf.path')}" if exclude_tests else ""


def pending_count(conn: psycopg.Connection, snapshot_id: int,
                  exclude_tests: bool = False) -> tuple[int, int]:
    """(symbols needing an embedding, symbols with a current one) in the snapshot.

    "Current" means embedded by this encoder (EMBED_TAG); stale or untagged vectors count as missing.
    With ``exclude_tests`` only non-test files count (see filters.py): a retriever that never returns
    test files does not need them embedded.
    """
    row = conn.execute(
        f"""
        SELECT count(*) FILTER (WHERE s.embed_model IS DISTINCT FROM %(tag)s),
               count(*) FILTER (WHERE s.embed_model = %(tag)s)
        FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id
        WHERE sf.snapshot_id = %(snap)s {_scope(exclude_tests)}
        """, {"tag": EMBED_TAG, "snap": snapshot_id, "test_rx": TEST_PATH_PATTERN}).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def embed_snapshot(conn: psycopg.Connection, snapshot_id: int, batch_size: int = DEFAULT_BATCH,
                   chunk: int = WRITE_CHUNK, exclude_tests: bool = False) -> EmbedReport:
    """Embed every symbol of the snapshot that has no embedding yet. Commits after each chunk.

    Committing per chunk makes a long first run resumable: kill it and the next call carries on.
    The caller's open transaction is committed too, so call it between units of work.
    ``exclude_tests`` skips symbols in test files (filters.py).
    """
    t0 = time.perf_counter()
    # DISTINCT: one file version can appear at two paths of a snapshot (copied files)
    ids = [int(r[0]) for r in conn.execute(
        f"""
        SELECT DISTINCT s.id
        FROM snapshot_files sf JOIN symbols s ON s.file_version_id = sf.file_version_id
        WHERE sf.snapshot_id = %(snap)s AND s.embed_model IS DISTINCT FROM %(tag)s
              {_scope(exclude_tests)}
        ORDER BY s.id
        """, {"snap": snapshot_id, "tag": EMBED_TAG, "test_rx": TEST_PATH_PATTERN}).fetchall()]
    already = pending_count(conn, snapshot_id, exclude_tests)[1]

    done = 0
    for i in range(0, len(ids), chunk):
        part = ids[i:i + chunk]
        rows = conn.execute(
            """
            SELECT s.id, fv.path, s.qualname, s.kind, s.signature, s.docstring, s.source
            FROM symbols s JOIN file_versions fv ON fv.id = s.file_version_id
            WHERE s.id = ANY(%s)
            """, (part,)).fetchall()
        texts = [symbol_text(r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows]
        vecs = encode_passages(texts, batch_size)
        _write(conn, [int(r[0]) for r in rows], vecs)
        conn.commit()
        done += len(rows)
        log.info("embedded %d/%d symbols of snapshot %d (%.1f/s)", done, len(ids), snapshot_id,
                 done / (time.perf_counter() - t0))
    return EmbedReport(snapshot_id, done, already, time.perf_counter() - t0)


def _write(conn: psycopg.Connection, ids: list[int], vecs: Vectors) -> None:
    """COPY into a temp table, then one UPDATE ... FROM: one round trip per chunk, no per-row UPDATE."""
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS _emb (id bigint PRIMARY KEY, "
                    f"embedding vector({store.EMBED_DIM})) ON COMMIT DELETE ROWS")
        with cur.copy("COPY _emb (id, embedding) FROM STDIN") as cp:
            for sid, vec in zip(ids, vecs, strict=True):
                cp.write_row((sid, vector_literal(vec.tolist())))
        cur.execute("UPDATE symbols s SET embedding = e.embedding, embed_model = %s FROM _emb e "
                    "WHERE s.id = e.id", (EMBED_TAG,))
