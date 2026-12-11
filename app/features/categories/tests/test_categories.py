"""GET /api/categories: 15개, 순서, camelCase 응답, Hono 코드표와 같은 값."""

from fastapi.testclient import TestClient

from app.features.categories.service import CATEGORIES, CATEGORY_CODES
from app.main import app

client = TestClient(app)

HONO_CODES = [
    "NOVEL",
    "POEM_ESSAY",
    "HUMANITIES",
    "SOCIETY",
    "ECON_BIZ",
    "SELF_DEV",
    "SCIENCE",
    "HISTORY",
    "ART",
    "IT",
    "TRAVEL_HOBBY",
    "RELIGION",
    "COMICS",
    "CHILD_YA",
    "ETC",
]


def test_returns_fifteen_categories_in_display_order() -> None:
    res = client.get("/api/categories")
    assert res.status_code == 200
    items = res.json()["items"]
    assert [i["code"] for i in items] == HONO_CODES
    assert all(set(i) == {"code", "name"} and i["name"] for i in items)


def test_names_are_unique_and_codes_set_matches() -> None:
    assert len({c.name for c in CATEGORIES}) == 15
    assert CATEGORY_CODES == set(HONO_CODES)


def test_no_auth_required() -> None:
    assert client.get("/api/categories", headers={}).status_code == 200
