"""키즈 커뮤니티 API(글·댓글·좋아요·조회수·신고·차단). 메모리 SQLite, 가짜 데이터만."""

from uuid import UUID, uuid4

import pytest

from app.core.config import settings
from app.modules.kids.conftest import auth

pytestmark = pytest.mark.usefixtures("kids_cloudsql")

POSTS = "/api/v1/kids/posts"


def agree(client, user: UUID) -> None:
    resp = client.post(
        "/api/v1/me/consents",
        json={"consentType": "kids_community", "version": "v1", "app": "kids"},
        headers=auth(user),
    )
    assert resp.status_code == 201, resp.text


def member(client, nickname: str | None = None) -> UUID:
    user = uuid4()
    if nickname:
        client.patch("/api/v1/me", json={"nickname": nickname}, headers=auth(user))
    agree(client, user)
    return user


def write(client, user: UUID, title: str = "제목", **extra) -> dict:
    body = {"category": "자유게시판", "title": title, "content": "본문", **extra}
    resp = client.post(POSTS, json=body, headers=auth(user))
    assert resp.status_code == 201, resp.text
    return resp.json()


def comment(client, user: UUID, post_id: int, content: str = "댓글", **extra) -> dict:
    resp = client.post(
        f"{POSTS}/{post_id}/comments", json={"content": content, **extra}, headers=auth(user)
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_writing_needs_community_consent(client, parent):
    body = {"category": "자유게시판", "title": "t", "content": "c"}
    resp = client.post(POSTS, json=body, headers=auth(parent))
    assert resp.status_code == 403
    assert resp.json() == {"error": "community_terms_required"}

    author = member(client)
    post = write(client, author)
    resp = client.post(
        f"{POSTS}/{post['id']}/comments", json={"content": "x"}, headers=auth(parent)
    )
    assert resp.status_code == 403

    agree(client, parent)
    assert client.post(POSTS, json=body, headers=auth(parent)).status_code == 201


def test_create_and_read_post(client):
    author = member(client, "책벌레")
    created = write(client, author, title="  첫 글 ", content="가" * 150)
    assert created["title"] == "첫 글"
    assert created["authorNickname"] == "책벌레"
    assert created["isMine"] is True
    assert created["content"] == "가" * 150
    assert created["preview"] == "가" * 100
    assert (created["viewCount"], created["likeCount"], created["commentCount"]) == (0, 0, 0)
    assert created["imageUrl"] is None
    assert created["hasImage"] is False

    reader = uuid4()
    detail = client.get(f"{POSTS}/{created['id']}", headers=auth(reader)).json()
    assert detail["isMine"] is False
    assert detail["viewCount"] == 1
    # 같은 회원은 한 번만 센다
    assert client.get(f"{POSTS}/{created['id']}", headers=auth(reader)).json()["viewCount"] == 1
    assert client.get(f"{POSTS}/{created['id']}", headers=auth(author)).json()["viewCount"] == 2

    assert client.get(f"{POSTS}/999", headers=auth(reader)).json() == {"error": "not_found"}


def test_nickname_falls_back(client):
    author = member(client)
    assert write(client, author)["authorNickname"] == "사용자"


def test_list_orders_filters_and_pages(client):
    author = member(client)
    reader = uuid4()
    first = write(client, author, title="오래된 글", content="고양이 이야기")
    second = write(client, author, title="독서 고민", category="유아동 독서 고민")
    for _ in range(2):
        client.get(f"{POSTS}/{first['id']}", headers=auth(uuid4()))

    latest = client.get(POSTS, headers=auth(reader)).json()
    assert [p["id"] for p in latest["items"]] == [second["id"], first["id"]]
    assert latest["page"] == 1
    assert latest["hasNext"] is False
    assert "content" not in latest["items"][0]

    popular = client.get(POSTS, params={"sort": "popular"}, headers=auth(reader)).json()
    assert [p["id"] for p in popular["items"]] == [first["id"], second["id"]]
    assert popular["items"][0]["viewCount"] == 2

    by_category = client.get(
        POSTS, params={"category": "유아동 독서 고민"}, headers=auth(reader)
    ).json()
    assert [p["id"] for p in by_category["items"]] == [second["id"]]

    found = client.get(POSTS, params={"q": "고양이"}, headers=auth(reader)).json()
    assert [p["id"] for p in found["items"]] == [first["id"]]
    # LIKE 와일드카드는 글자 그대로 찾는다
    assert client.get(POSTS, params={"q": "%"}, headers=auth(reader)).json()["items"] == []

    for i in range(20):  # 회원당 글쓰기 제한(10분 10회) 때문에 나눠 쓴다
        write(client, member(client), title=f"글 {i}")
    page1 = client.get(POSTS, headers=auth(reader)).json()
    assert (len(page1["items"]), page1["hasNext"]) == (20, True)
    page2 = client.get(POSTS, params={"page": 2}, headers=auth(reader)).json()
    assert (len(page2["items"]), page2["hasNext"]) == (2, False)


def test_notice_comes_first(client, memory_db):
    import asyncio

    from app.modules.kids.models import Post

    author = member(client)
    write(client, author, title="일반 글")

    async def add_notice() -> None:
        async with memory_db() as session, session.begin():
            session.add(
                Post(
                    user_id=author,
                    category="공지사항",
                    title="공지",
                    content="공지 본문",
                    author_nickname="관리자",
                    is_notice=True,
                )
            )

    asyncio.run(add_notice())
    items = client.get(POSTS, params={"sort": "popular"}, headers=auth(uuid4())).json()["items"]
    assert [(p["title"], p["isNotice"]) for p in items] == [("공지", True), ("일반 글", False)]


def test_delete_own_post_only(client):
    author = member(client)
    other = member(client)
    post = write(client, author)
    assert client.delete(f"{POSTS}/{post['id']}", headers=auth(other)).status_code == 404
    assert client.delete(f"{POSTS}/{post['id']}", headers=auth(author)).status_code == 204
    assert client.delete(f"{POSTS}/{post['id']}", headers=auth(author)).status_code == 404
    assert client.get(f"{POSTS}/{post['id']}", headers=auth(author)).status_code == 404
    assert client.get(POSTS, headers=auth(author)).json()["items"] == []
    resp = client.post(f"{POSTS}/{post['id']}/comments", json={"content": "x"}, headers=auth(other))
    assert resp.status_code == 404


def test_like_once_per_member(client):
    author = member(client)
    post = write(client, author)
    url = f"{POSTS}/{post['id']}/like"
    fan = uuid4()
    assert client.put(url, headers=auth(fan)).json() == {"liked": True, "likeCount": 1}
    assert client.put(url, headers=auth(fan)).json() == {"liked": True, "likeCount": 1}
    assert client.put(url, headers=auth(author)).json() == {"liked": True, "likeCount": 2}
    detail = client.get(f"{POSTS}/{post['id']}", headers=auth(fan)).json()
    assert (detail["likedByMe"], detail["likeCount"]) == (True, 2)
    assert client.delete(url, headers=auth(fan)).json() == {"liked": False, "likeCount": 1}
    assert client.delete(url, headers=auth(fan)).json() == {"liked": False, "likeCount": 1}
    assert client.put(f"{POSTS}/999/like", headers=auth(fan)).status_code == 404


def test_comments_and_replies(client):
    author = member(client, "글쓴이")
    other = member(client, "이웃")
    post = write(client, author)
    top = comment(client, other, post["id"], " 좋아요 ")
    assert top["content"] == "좋아요"
    assert (top["authorNickname"], top["isMine"], top["parentId"]) == ("이웃", True, None)
    reply = comment(client, author, post["id"], "고마워요", parentId=top["id"])
    assert reply["parentId"] == top["id"]

    # 답글의 답글, 다른 글의 댓글, 없는 댓글에는 답글을 달 수 없다
    other_post = write(client, author)
    for parent_id in (reply["id"], 999):
        resp = client.post(
            f"{POSTS}/{post['id']}/comments",
            json={"content": "x", "parentId": parent_id},
            headers=auth(author),
        )
        assert resp.status_code == 400
        assert resp.json()["field"] == "parentId"
    resp = client.post(
        f"{POSTS}/{other_post['id']}/comments",
        json={"content": "x", "parentId": top["id"]},
        headers=auth(author),
    )
    assert resp.status_code == 400

    listed = client.get(f"{POSTS}/{post['id']}/comments", headers=auth(author)).json()
    assert [(c["id"], c["isMine"]) for c in listed["items"]] == [
        (top["id"], False),
        (reply["id"], True),
    ]
    assert client.get(f"{POSTS}/{post['id']}", headers=auth(author)).json()["commentCount"] == 2

    # 답글이 남은 원댓글을 지우면 자리만 남는다
    assert (
        client.delete(f"/api/v1/kids/comments/{top['id']}", headers=auth(author)).status_code == 404
    )
    assert (
        client.delete(f"/api/v1/kids/comments/{top['id']}", headers=auth(other)).status_code == 204
    )
    listed = client.get(f"{POSTS}/{post['id']}/comments", headers=auth(author)).json()["items"]
    assert listed[0] == {
        "id": top["id"],
        "parentId": None,
        "isDeleted": True,
        "content": None,
        "authorNickname": None,
        "isMine": False,
        "createdAt": listed[0]["createdAt"],
    }
    assert client.get(f"{POSTS}/{post['id']}", headers=auth(author)).json()["commentCount"] == 1

    # 답글까지 지우면 둘 다 빠진다
    client.delete(f"/api/v1/kids/comments/{reply['id']}", headers=auth(author))
    assert client.get(f"{POSTS}/{post['id']}/comments", headers=auth(author)).json()["items"] == []


def test_comments_page_by_cursor(client):
    author = member(client)
    post = write(client, author)
    ids = [comment(client, author, post["id"], f"c{i}")["id"] for i in range(3)]
    url = f"{POSTS}/{post['id']}/comments"
    first = client.get(url, params={"limit": 2}, headers=auth(author)).json()
    assert [c["id"] for c in first["items"]] == ids[:2]
    rest = client.get(
        url, params={"limit": 2, "cursor": first["nextCursor"]}, headers=auth(author)
    ).json()
    assert [c["id"] for c in rest["items"]] == ids[2:]
    assert rest["nextCursor"] is None


def test_report_and_inquiry(client):
    author = member(client)
    reporter = uuid4()
    post = write(client, author)
    c = comment(client, author, post["id"])
    url = "/api/v1/kids/reports"

    resp = client.post(
        url,
        json={"targetType": "post", "targetId": post["id"], "content": "광고"},
        headers=auth(reporter),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert (body["type"], body["title"], body["status"], body["replyContent"]) == (
        "report",
        "게시글 신고",
        "pending",
        None,
    )
    assert (
        client.post(
            url,
            json={"targetType": "comment", "targetId": c["id"], "content": "욕설"},
            headers=auth(reporter),
        ).json()["title"]
        == "댓글 신고"
    )
    assert (
        client.post(
            url,
            json={"type": "inquiry", "title": "문의", "content": "질문"},
            headers=auth(reporter),
        ).status_code
        == 201
    )
    missing = client.post(
        url, json={"targetType": "post", "targetId": 999, "content": "x"}, headers=auth(reporter)
    )
    assert missing.status_code == 404

    mine = client.get(url, headers=auth(reporter)).json()
    assert [r["title"] for r in mine["items"]] == ["문의", "댓글 신고", "게시글 신고"]
    page = client.get(url, params={"limit": 1}, headers=auth(reporter)).json()
    rest = client.get(
        url, params={"limit": 5, "cursor": page["nextCursor"]}, headers=auth(reporter)
    ).json()
    assert [r["title"] for r in rest["items"]] == ["댓글 신고", "게시글 신고"]
    assert client.get(url, headers=auth(author)).json()["items"] == []
    assert client.get(url, params={"cursor": "x"}, headers=auth(reporter)).status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        {"content": "x"},
        {"targetType": "post", "content": "x"},
        {"targetType": "post", "targetId": 1, "content": " "},
        {"type": "inquiry", "content": "x"},
        {"type": "inquiry", "title": "t", "targetType": "post", "targetId": 1, "content": "x"},
        {"targetType": "book", "targetId": 1, "content": "x"},
    ],
)
def test_report_validation(client, parent, payload):
    assert (
        client.post("/api/v1/kids/reports", json=payload, headers=auth(parent)).status_code == 400
    )


def test_block_hides_author_and_reports(client):
    author = member(client, "말썽")
    blocker = member(client)
    bystander = uuid4()
    post = write(client, author)
    mine = write(client, blocker, title="내 글")
    c = comment(client, author, mine["id"])

    resp = client.post("/api/v1/kids/blocks", json={"commentId": c["id"]}, headers=auth(blocker))
    assert resp.status_code == 204
    # 이미 차단했어도 성공
    resp = client.post("/api/v1/kids/blocks", json={"postId": post["id"]}, headers=auth(blocker))
    assert resp.status_code == 204

    assert [p["id"] for p in client.get(POSTS, headers=auth(blocker)).json()["items"]] == [
        mine["id"]
    ]
    assert client.get(f"{POSTS}/{post['id']}", headers=auth(blocker)).status_code == 404
    assert client.get(f"{POSTS}/{mine['id']}/comments", headers=auth(blocker)).json()["items"] == []
    assert len(client.get(POSTS, headers=auth(bystander)).json()["items"]) == 2

    reports = client.get("/api/v1/kids/reports", headers=auth(blocker)).json()["items"]
    assert {r["title"] for r in reports} == {"사용자 차단으로 인한 자동 신고"}
    assert {r["targetType"] for r in reports} == {"post", "comment"}

    blocks = client.get("/api/v1/kids/blocks", headers=auth(blocker)).json()["items"]
    assert [b["nickname"] for b in blocks] == ["말썽"]
    assert set(blocks[0]) == {"id", "nickname", "createdAt"}
    block_url = f"/api/v1/kids/blocks/{blocks[0]['id']}"
    assert client.delete(block_url, headers=auth(author)).status_code == 404
    assert client.delete(block_url, headers=auth(blocker)).status_code == 204
    assert len(client.get(POSTS, headers=auth(blocker)).json()["items"]) == 2


def test_block_errors(client):
    author = member(client)
    post = write(client, author)
    url = "/api/v1/kids/blocks"
    resp = client.post(url, json={"postId": post["id"]}, headers=auth(author))
    assert (resp.status_code, resp.json()) == (400, {"error": "cannot_block_self"})
    assert client.post(url, json={"postId": 999}, headers=auth(uuid4())).status_code == 404
    for payload in ({}, {"postId": 1, "commentId": 1}):
        assert client.post(url, json=payload, headers=auth(author)).status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        {"category": "공지사항", "title": "t", "content": "c"},
        {"category": "자유게시판", "title": " ", "content": "c"},
        {"category": "자유게시판", "title": "가" * 101, "content": "c"},
        {"category": "자유게시판", "title": "t", "content": "가" * 5001},
        {"category": "자유게시판", "title": "t", "content": "c", "imageKey": "../x.jpg"},
    ],
)
def test_post_validation(client, payload):
    user = member(client)
    assert client.post(POSTS, json=payload, headers=auth(user)).status_code == 400


def test_disabled_is_503(client, parent, monkeypatch):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", False)
    assert client.get(POSTS, headers=auth(parent)).status_code == 503
    assert client.get("/api/v1/kids/popups/current", headers=auth(parent)).status_code == 503
