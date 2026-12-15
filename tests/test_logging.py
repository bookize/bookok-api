"""클라이언트 IP와 동네(region 쿼리)가 access 로그에 남지 않는다."""

import logging

from app.core.logging import MaskClientAddress, StripQueryString, install_log_filters

ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'  # uvicorn.protocols.http.*_impl 의 access 로그


def access_record(path: str, client_addr: str = "127.0.0.1:1") -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        ACCESS_FORMAT,
        (client_addr, "GET", path, "1.1", 200),
        None,
    )


def test_masks_client_address_from_access_log():
    rec = access_record("/api/feedback", client_addr="203.0.113.7:50000")
    assert MaskClientAddress().filter(rec) is True
    assert rec.getMessage() == '- - "GET /api/feedback HTTP/1.1" 200'


def test_strips_query_from_access_log():
    rec = access_record("/api/books/9791162544327/libraries?region=11010")
    assert StripQueryString().filter(rec) is True
    message = rec.getMessage()
    assert "11010" not in message
    assert "region" not in message
    assert '"GET /api/books/9791162544327/libraries HTTP/1.1" 200' in message


def test_strips_query_from_v1_libraries_access_log():
    rec = access_record("/api/v1/books/9791162544327/libraries?region=11010")
    assert StripQueryString().filter(rec) is True
    message = rec.getMessage()
    assert "11010" not in message
    assert "region" not in message
    assert '"GET /api/v1/books/9791162544327/libraries HTTP/1.1" 200' in message


def test_leaves_path_without_query():
    rec = access_record("/api/recommendations")
    StripQueryString().filter(rec)
    assert rec.getMessage() == '127.0.0.1:1 - "GET /api/recommendations HTTP/1.1" 200'


def test_leaves_records_without_args():
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "started ?ok", None, None)
    assert StripQueryString().filter(rec) is True
    assert rec.getMessage() == "started ?ok"


def test_installed_on_app_import():
    import app.main  # noqa: F401

    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, MaskClientAddress) for f in access.filters) == 1
    assert sum(isinstance(f, StripQueryString) for f in access.filters) == 1
    install_log_filters()  # --reload 등으로 다시 불려도 한 번만 단다
    assert sum(isinstance(f, MaskClientAddress) for f in access.filters) == 1
    assert sum(isinstance(f, StripQueryString) for f in access.filters) == 1
    assert logging.getLogger("httpx").level >= logging.WARNING


def test_masks_client_ip_and_strips_query_together(caplog):
    import app.main  # noqa: F401

    caplog.set_level("INFO")
    logging.getLogger("uvicorn.access").info(
        ACCESS_FORMAT,
        "203.0.113.7:50000",
        "GET",
        "/api/books/9791162544327/libraries?region=11010",
        "1.1",
        200,
    )
    assert "203.0.113.7" not in caplog.text
    assert "11010" not in caplog.text
    assert "region" not in caplog.text
    assert '- - "GET /api/books/9791162544327/libraries HTTP/1.1" 200' in caplog.text


def test_fails_closed_on_unknown_access_format():
    """uvicorn이 access 로그 인자를 바꿔도 쿼리는 지운다."""
    rec = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d %s',
        ("127.0.0.1:1", "GET", "/api/books/1/libraries?region=11010", "1.1", 200, "x"),
        None,
    )
    StripQueryString().filter(rec)
    assert "11010" not in rec.getMessage()


def test_strips_query_from_mapping_args():
    """인자가 매핑 하나면 logging은 record.args를 dict로 둔다(%(path)s 형식)."""
    rec = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        "%(method)s %(path)s",
        ({"method": "GET", "path": "/api/books/1/libraries?region=11010"},),
        None,
    )
    assert isinstance(rec.args, dict)
    StripQueryString().filter(rec)
    assert rec.getMessage() == "GET /api/books/1/libraries"
