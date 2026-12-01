"""4단계 임베딩 유사도 순위 (BE-3)."""

import numpy as np

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client

from ._text import CONCERN_MAX_CHARS, clean_text, format_book_for_embedding, truncate
from .schemas import Book, Pick


def _cosine_similarity(query: np.ndarray, query_norm: float, raw_vec: list[float]) -> float:
    vec = np.asarray(raw_vec, dtype=np.float64)
    if vec.shape != query.shape or not np.all(np.isfinite(vec)):
        return -1.0
    vec_norm = float(np.linalg.norm(vec))
    if not np.isfinite(vec_norm) or vec_norm <= 0.0:
        return -1.0
    return float(np.clip(np.dot(query, vec) / (query_norm * vec_norm), -1.0, 1.0))


async def rank(concern: str, books: list[Book], n: int = 3) -> list[Pick]:
    """고민과 책(제목·소개·목차 앞부분)을 한 번에 임베딩해 코사인 유사도 상위 n권.

    벡터는 요청이 끝나면 버린다(저장 금지). 실패하면 UpstreamUnavailable("embedding").
    """
    if not books or n <= 0:
        return []

    concern_text = truncate(clean_text(concern), CONCERN_MAX_CHARS)
    if not concern_text:
        raise UpstreamUnavailable("embedding", "empty_concern")

    texts = [concern_text, *(format_book_for_embedding(book) for book in books)]
    vectors = await llm_client.embed(texts)
    if len(vectors) != len(texts):
        raise UpstreamUnavailable("embedding", "vector_count_mismatch")

    query = np.asarray(vectors[0], dtype=np.float64)
    if query.ndim != 1 or query.size == 0 or not np.all(np.isfinite(query)):
        raise UpstreamUnavailable("embedding", "invalid_query_vector")
    query_norm = float(np.linalg.norm(query))
    if not np.isfinite(query_norm) or query_norm <= 0.0:
        raise UpstreamUnavailable("embedding", "invalid_query_vector")

    scored = [
        (_cosine_similarity(query, query_norm, vectors[idx + 1]), idx, book)
        for idx, book in enumerate(books)
    ]
    scored.sort(key=lambda item: (-item[0], -item[2].loan_count, item[1]))
    return [Pick(book=book, score=score) for score, _, book in scored[:n]]
