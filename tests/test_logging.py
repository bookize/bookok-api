"""동네(region 쿼리)가 access 로그에 남지 않는다."""

import logging

from app.core.logging import StripQueryString, install_log_filters

ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'  # uvicorn.protocols.http.*_impl 의 access 로그


def access_record(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        ACCESS_FORMAT,
        ("127.0.0.1:1", "GET", path, "1.1", 200),
        None,
    )


def test_strips_query_from_access_log():
    rec = access_record("/api/books/9791162544327/libraries?region=11010")
    assert StripQueryString().filter(rec) is True
    message = rec.getMessage()
    assert "11010" not in message
    assert "region" not in message
    assert '"GET /api/books/9791162544327/libraries HTTP/1.1" 200' in message


def test_leaves_path_without_query():
    rec = access_record("/api/recommendations")
    StripQueryString().filter(rec)
    assert rec.getMessage() == '127.0.0.1:1 - "GET /api/recommendations HTTP/1.1" 200'


def test_leaves_other_records():
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "hello %s", ("x?y",), None)
    assert StripQueryString().filter(rec) is True
    assert rec.getMessage() == "hello x?y"


def test_installed_on_app_import():
    import app.main  # noqa: F401

    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, StripQueryString) for f in access.filters) == 1
    install_log_filters()  # --reload 등으로 다시 불려도 한 번만 단다
    assert sum(isinstance(f, StripQueryString) for f in access.filters) == 1
    assert logging.getLogger("httpx").level >= logging.WARNING
