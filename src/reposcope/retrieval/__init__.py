"""Retrievers: issue text -> ranked symbols and files within one snapshot.

Every retriever implements `Retriever` (base.py) and is registered by name in REGISTRY, so the eval
runner can compare them with `--retrievers bm25,dense,hybrid` and produce the ablation table.
"""
from .base import REGISTRY, RankedSymbol, Retriever, files_from_symbols, register
from .bm25 import BM25Retriever
from .bm25v2 import BM25Config, BM25V2Retriever  # registers bm25v2 and its ablation variants
from .dense import DenseRetriever  # registers "dense"; torch is imported lazily, on first query
from .hybrid import HybridRetriever  # registers "hybrid"

__all__ = ["REGISTRY", "BM25Config", "BM25Retriever", "BM25V2Retriever", "DenseRetriever", "HybridRetriever",
           "RankedSymbol", "Retriever", "files_from_symbols", "register"]
