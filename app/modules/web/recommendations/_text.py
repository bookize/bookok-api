"""임베딩·추천 이유 생성에 공통으로 쓰는 텍스트 정제·자르기 헬퍼."""

import html
import re

from .schemas import Book

INTRO_MAX_CHARS = 700
TOC_MAX_CHARS = 300
BOOK_EMBED_MAX_CHARS = 1000

_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_whitespace(text: str | None) -> str:
    """연속 공백을 하나의 공백으로 줄이고 앞뒤 공백을 제거한다."""
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", text).strip()


def clean_text(text: str | None) -> str:
    """HTML 엔티티를 복원하고 HTML 태그를 제거한 뒤 연속 공백을 하나로 줄인다."""
    if not text:
        return ""
    unescaped = html.unescape(text)
    without_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return normalize_whitespace(without_tags)


def truncate(text: str, limit: int) -> str:
    """문자열을 지정 길이 이하로 자른다."""
    if limit <= 0:
        return ""
    return text[:limit].strip()


def format_book_for_embedding(book: Book) -> str:
    """도서의 제목·소개·목차 앞부분을 임베딩 입력 문자열(최대 1,000자)로 조합한다."""
    title = clean_text(book.title)
    intro = truncate(clean_text(book.intro), INTRO_MAX_CHARS)
    toc = truncate(clean_text(book.toc), TOC_MAX_CHARS)

    parts: list[str] = []
    if title:
        parts.append(f"제목: {title}")
    if intro:
        parts.append(f"소개: {intro}")
    if toc:
        parts.append(f"목차: {toc}")

    combined = "\n".join(parts) if parts else book.isbn13
    return truncate(combined, BOOK_EMBED_MAX_CHARS)
