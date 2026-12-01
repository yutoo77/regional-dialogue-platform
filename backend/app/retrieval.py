"""Versioned passage retrieval over the facility documents supplied by KnowledgeService."""
from __future__ import annotations

from array import array
from collections import Counter, OrderedDict
from contextlib import closing, nullcontext
from dataclasses import dataclass
from functools import lru_cache
from http.client import HTTPConnection, HTTPException
import json
import math
import os
import re
from struct import Struct
from threading import Lock, Thread
from time import monotonic
import unicodedata

# Bump when chunk boundaries or the document embedding input format change.
INDEX_VERSION = "managed-bm25-dense-v1"
CHUNK_SIZE = 600
CHUNK_OVERLAP = 80
MAX_NEW_VECTORS = 16
# Covers the largest corpus allowed for one facility (200 * 89 chunks).
MAX_CACHED_VECTORS = 18000
RRF_K = 60
# Relevance is only a ranking signal. Guidance still requires source evidence.
MIN_COSINE = 0.35

_TOKENS = re.compile(r"[ぁ-ゖァ-ヺー一-龯々]+|[a-z0-9]+")
_JAPANESE_STOP = frozenset(("です", "ます", "した", "して", "する", "こと", "あり", "って", "たい"))


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def tokens(text):
    for word in _TOKENS.findall(normalized(text)):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            for offset in range(len(word) - 1):
                token = word[offset:offset + 2]
                if token not in _JAPANESE_STOP:
                    yield token


@dataclass(frozen=True)
class Passage:
    id: str
    document_id: str
    start: int
    end: int
    terms: Counter
    length: int


@lru_cache(maxsize=256)
def passages_for(document_id, title, text):
    passages = []
    start = 0
    while start < len(text):
        end = min(len(text), start + CHUNK_SIZE)
        if end < len(text):
            split = max(text.rfind(sep, start + CHUNK_SIZE // 2, end) for sep in ("\n", "。", "！", "？"))
            if split != -1:
                end = split + 1
        if text[start:end].strip():
            terms = Counter(tokens(title + "\n" + text[start:end]))
            passages.append(Passage(f"{document_id}:{start}:{end}", document_id, start, end, terms, terms.total()))
        if end == len(text):
            break
        start = end - CHUNK_OVERLAP
    return tuple(passages)


def bm25(query, passages):
    terms = set(tokens(query))
    if not terms or not passages:
        return []
    count = len(passages)
    average_length = sum(passage.length for passage in passages) / count or 1
    frequencies = Counter(token for passage in passages for token in terms if token in passage.terms)
    weights = {term: math.log1p((count - df + 0.5) / (df + 0.5)) for term, df in frequencies.items()}
    scores = {}
    k1, b = 1.2, 0.75
    for passage in passages:
        normalization = k1 * (1 - b + b * passage.length / average_length)
        score = sum(weight * frequency * (k1 + 1) / (frequency + normalization)
                    for term, weight in weights.items() if (frequency := passage.terms[term]))
        if score:
            scores[passage.id] = score
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def reciprocal_rank_fusion(*rankings):
    scores = Counter()
    for ranking in rankings:
        for position, (passage_id, _) in enumerate(ranking, start=1):
            scores[passage_id] += 1 / (RRF_K + position)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class EmbeddingUnavailable(Exception):
    """The local encoder cannot provide a compatible batch."""


class OllamaEmbeddings:
    dimensions = 768

    def __init__(self, model, port, query_timeout):
        if model == "embeddinggemma":
            model += ":latest"
        if not re.fullmatch(r"embeddinggemma:(?:latest|300m)", model):
            raise ValueError("RDP_EMBEDDING_MODELはローカルのembeddinggemma:latestまたはembeddinggemma:300mにしてください")
        if not 1 <= port <= 65535 or not math.isfinite(query_timeout) or not 0 < query_timeout <= 5:
            raise ValueError("RDP_EMBEDDING_PORTまたはRDP_EMBEDDING_QUERY_TIMEOUT_SECONDSを確認してください")
        self.model = model
        self.port = port
        self.query_timeout = query_timeout

    @classmethod
    def from_environment(cls):
        return cls(os.getenv("RDP_EMBEDDING_MODEL", "embeddinggemma:latest"),
                   int(os.getenv("RDP_EMBEDDING_PORT", "11434")),
                   float(os.getenv("RDP_EMBEDDING_QUERY_TIMEOUT_SECONDS", "1")))

    def _request(self, method, path, timeout, payload=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        try:
            # The configured port is loopback HTTP. A direct connection avoids
            # proxy and TLS setup on each model metadata and embedding lookup.
            with closing(HTTPConnection("127.0.0.1", self.port, timeout=min(0.3, timeout))) as connection:
                connection.connect()
                connection.sock.settimeout(timeout)
                connection.request(method, path, body, headers)
                with connection.getresponse() as response:
                    if response.status != 200:
                        raise EmbeddingUnavailable("ローカルEmbeddingの応答を確認できません")
                    raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise EmbeddingUnavailable("Embeddingの応答上限を超えました")
            return json.loads(raw)
        except (OSError, HTTPException, ValueError):
            raise EmbeddingUnavailable("ローカルEmbeddingを利用できません") from None

    def identity(self, *, background=False):
        data = self._request("GET", "/api/tags", 2 if background else min(self.query_timeout, 0.3))
        rows = data.get("models") if isinstance(data, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict) or row.get("model", row.get("name")) != self.model:
                    continue
                digest = row.get("digest")
                if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) and not row.get("remote_model"):
                    return self.model, digest
        raise EmbeddingUnavailable("ローカルのEmbeddingモデルの版を確認できません")

    def embed(self, inputs, *, background=False):
        data = self._request("POST", "/api/embed", 60 if background else self.query_timeout,
                             {"model": self.model, "input": inputs, "truncate": False})
        vectors = data.get("embeddings") if isinstance(data, dict) else None
        try:
            if not isinstance(vectors, list) or not vectors or len(vectors) != len(inputs):
                raise ValueError
            size = len(vectors[0])
            if size != self.dimensions:
                raise ValueError
            normalized_vectors = []
            for vector in vectors:
                if not isinstance(vector, list) or len(vector) != size or any(type(value) not in (int, float) for value in vector):
                    raise ValueError
                norm = math.hypot(*vector)
                if not norm or not math.isfinite(norm):
                    raise ValueError
                normalized_vectors.append(array("f", (value / norm for value in vector)))
            return normalized_vectors
        except (ValueError, TypeError, OverflowError):
            raise EmbeddingUnavailable("Embeddingの応答形式を確認できません") from None


class HybridRetriever:
    """Bounded, lazy index for both SQLite and PostgreSQL.

    Only passages supplied for this search are eligible, even if the cache
    still contains embeddings for an older version or another facility.
    """

    def __init__(self, embeddings, persistence=None):
        self.embeddings = embeddings
        self.persistence = persistence
        self._cache = OrderedDict()
        self._state_lock = Lock()
        self._encoder_lock = Lock()
        self._warm_thread = None
        self._retry_after = 0
        self._identity = None

    @staticmethod
    def _passages(documents):
        return {passage.id: passage for document in documents.values()
                for passage in passages_for(document["id"], document["title"], document["content"])}

    def prime(self, facility_id, documents):
        passages = self._passages(documents)
        with self._state_lock:
            missing = [key for key in passages if (facility_id, key) not in self._cache]
        self._schedule_warm(facility_id, documents, passages, missing)

    def rank(self, facility_id, query, documents, method="hybrid"):
        passages = self._passages(documents)
        keyword = bm25(query, tuple(passages.values()))
        ranked, search_method, embedding_status = keyword, "bm25", "skipped"
        if method != "keyword" and passages:
            dense, embedding_status = self._dense(facility_id, query, documents, passages, keyword)
            if dense or embedding_status == "ready":
                ranked = dense if method == "dense" else reciprocal_rank_fusion(keyword, dense)
                search_method = "dense_cosine" if method == "dense" else "hybrid_rrf"
        return [(passages[passage_id], score) for passage_id, score in ranked], search_method, embedding_status

    def _schedule_warm(self, facility_id, documents, passages, missing):
        if not missing:
            return False
        with self._state_lock:
            if self._warm_thread and self._warm_thread.is_alive():
                return True
            if monotonic() < self._retry_after:
                return False
            self._warm_thread = Thread(target=self._warm, args=(facility_id, documents, passages, missing),
                                       daemon=True, name="rdp-embeddings")
            try:
                self._warm_thread.start()
            except RuntimeError:
                self._retry_after = monotonic() + 30
                return False
            return True

    def _model_identity(self, *, background=False):
        return (*self.embeddings.identity(background=background), self.embeddings.dimensions)

    def _embedding_slot(self, *, foreground=False):
        enabled = os.getenv("RDP_SEMANTIC_TOPICS", "false").strip().lower() == "true"
        slot = getattr(self.persistence, "embedding_slot", None) if enabled else None
        return slot(foreground=foreground) if slot else nullcontext(True)

    def _restore(self, facility_id, passages, missing, identity, vector_format):
        if self.persistence is None:
            return {}
        stored = self.persistence.load_knowledge_embeddings(
            facility_id, {passages[key].document_id for key in missing}, INDEX_VERSION, identity)
        restored = {}
        for key in missing:
            passage = passages[key]
            blob = stored.get((passage.document_id, passage.start, passage.end))
            if blob is not None and len(blob) == vector_format.size:
                components = vector_format.unpack(blob)
                if math.isclose(math.hypot(*components), 1, rel_tol=1e-5):
                    restored[key] = array("f", components)
        return restored

    def _warm(self, facility_id, documents, passages, missing):
        # Document encoding and model loading are kept off the conversation's critical path.
        with self._encoder_lock, self._embedding_slot() as acquired:
            if not acquired:
                return
            try:
                identity = self._model_identity(background=True)
                vector_format = Struct(f"<{identity[-1]}f")
                restored = self._restore(facility_id, passages, missing, identity, vector_format)
                pending = [passages[key] for key in missing if key not in restored][:MAX_NEW_VECTORS]
                inputs = []
                for passage in pending:
                    document = documents[passage.document_id]
                    inputs.append(f"title: {normalized(document['title'])} | text: "
                                  + normalized(document["content"][passage.start:passage.end]))
                # Reloading a cold encoder does not require encoding the documents again.
                vectors = self.embeddings.embed(inputs or ["task: search result | query: 施設案内"], background=True)
                if identity != self._model_identity(background=True) or any(len(vector) != identity[-1] for vector in vectors):
                    raise EmbeddingUnavailable("Embeddingの版が検索中に変更されました")
                generated = dict(zip((passage.id for passage in pending), vectors, strict=True)) if pending else {}
                if self.persistence is not None and pending:
                    self.persistence.save_knowledge_embeddings(
                        facility_id, INDEX_VERSION, identity,
                        [(passage.document_id, passage.start, passage.end, vector_format.pack(*generated[passage.id]))
                         for passage in pending],
                    )
                with self._state_lock:
                    if identity != self._identity:
                        self._cache.clear()
                        self._identity = identity
                    for passage_id, value in (restored | generated).items():
                        self._cache[(facility_id, passage_id)] = value
                        self._cache.move_to_end((facility_id, passage_id))
                    while len(self._cache) > MAX_CACHED_VECTORS:
                        self._cache.popitem(last=False)
            except EmbeddingUnavailable:
                with self._state_lock:
                    self._retry_after = monotonic() + 30

    def _dense(self, facility_id, query, documents, passages, keyword):
        # Mix likely exact matches with the beginning of eligible documents,
        # allowing paraphrases to enter the index as well.
        by_start = sorted(passages, key=lambda item: (passages[item].start, item))
        order = list(dict.fromkeys([item for item, _ in keyword[:8]] + by_start))
        with self._state_lock:
            cached = {}
            for passage_id in passages:
                key = (facility_id, passage_id)
                if key in self._cache:
                    cached[passage_id] = self._cache[key]
                    self._cache.move_to_end(key)
            cached_identity = self._identity
        missing = [passage_id for passage_id in order if passage_id not in cached]
        if not cached:
            warming = self._schedule_warm(facility_id, documents, passages, missing)
            return [], "warming" if warming else "unavailable"
        if not self._encoder_lock.acquire(blocking=False):
            return [], "warming"
        try:
            with self._embedding_slot(foreground=True) as acquired:
                if not acquired:
                    return [], "warming"
                identity = self._model_identity()
                if identity != cached_identity:
                    raise EmbeddingUnavailable("Embeddingの版が変更されました")
                from .telemetry import span
                with span("embedding.query"):
                    vector, = self.embeddings.embed(["task: search result | query: " + normalized(query)])
                if identity != self._model_identity() or len(vector) != identity[-1]:
                    raise EmbeddingUnavailable("Embeddingの互換性を確認できません")
        except EmbeddingUnavailable:
            vector = None
        finally:
            self._encoder_lock.release()
        if vector is None:
            # A slow query can mean the encoder was unloaded. Rewarm asynchronously
            # even when all document vectors are already cached.
            self._schedule_warm(facility_id, documents, passages, missing or order[:1])
            return [], "query_failed"
        self._schedule_warm(facility_id, documents, passages, missing)
        scores = [(passage_id, math.sumprod(vector, value)) for passage_id, value in cached.items()]
        ranked = sorted((row for row in scores if row[1] >= MIN_COSINE), key=lambda row: (-row[1], row[0]))
        return ranked, "warming" if missing else "ready"
