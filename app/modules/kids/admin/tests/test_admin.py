"""키즈 관리자 API. 메모리 SQLite, 가짜 데이터만."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

from app.core.config import settings
from app.core.users import User
from app.integrations.gcs import storage
from app.modules.kids.conftest import add_child, auth
from app.modules.kids.models import (
    LiteracyItemResponse,
    LiteracyPassage,
    LiteracyQuestion,
    Post,
)

pytestmark = pytest.mark.usefixtures("kids_cloudsql")

ADMIN = "/api/v1/kids/admin"
POSTS = "/api/v1/kids/posts"


def run(memory_db, *statements_or_rows) -> None:
    async def go() -> None:
        async with memory_db() as session, session.begin():
            for item in statements_or_rows:
                if isinstance(
                    item, (Post, LiteracyPassage, LiteracyQuestion, LiteracyItemResponse)
                ):
                    session.add(item)
                    await session.flush()
                else:
                    await session.execute(item)

    asyncio.run(go())


def member(client, nickname: str | None = None) -> UUID:
    """커뮤니티 이용 규약에 동의한 회원."""
    user = uuid4()
    if nickname:
        client.patch("/api/v1/me", json={"nickname": nickname}, headers=auth(user))
    resp = client.post(
        "/api/v1/me/consents",
        json={"consentType": "kids_community", "version": "v1", "app": "kids"},
        headers=auth(user),
    )
    assert resp.status_code == 201, resp.text
    return user


@pytest.fixture
def admin(client, memory_db) -> UUID:
    user = member(client, "운영자")
    run(memory_db, update(User).where(User.id == user).values(is_admin=True))
    return user


def write(client, user: UUID, title: str = "제목", **extra) -> dict:
    body = {"category": "자유게시판", "title": title, "content": "본문", **extra}
    resp = client.post(POSTS, json=body, headers=auth(user))
    assert resp.status_code == 201, resp.text
    return resp.json()


def comment(client, user: UUID, post_id: int, content: str = "댓글") -> dict:
    resp = client.post(f"{POSTS}/{post_id}/comments", json={"content": content}, headers=auth(user))
    assert resp.status_code == 201, resp.text
    return resp.json()


def report(client, user: UUID, target_type: str, target_id: int, content: str = "사유") -> dict:
    resp = client.post(
        "/api/v1/kids/reports",
        json={"targetType": target_type, "targetId": target_id, "content": content},
        headers=auth(user),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/stats"),
        ("get", "/literacy-items"),
        ("get", "/users"),
        ("get", "/reports"),
        ("get", "/posts"),
        ("get", "/posts/1"),
        ("get", "/posts/1/image"),
        ("get", "/comments"),
        ("get", "/popups"),
        ("patch", f"/users/{uuid4()}"),
        ("patch", "/posts/1"),
        ("patch", "/comments/1"),
        ("patch", f"/reports/{uuid4()}"),
        ("patch", f"/popups/{uuid4()}"),
        ("post", "/posts"),
        ("post", "/popups"),
    ],
)
def test_only_admins(client, method, path):
    user = member(client)
    resp = client.request(method, ADMIN + path, json={}, headers=auth(user))
    assert resp.status_code == 403
    assert resp.json() == {"error": "admin_required"}
    assert client.request(method, ADMIN + path, json={}).status_code == 401


def test_disabled_is_503(client, admin, monkeypatch):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", False)
    assert client.get(f"{ADMIN}/reports", headers=auth(admin)).status_code == 503


def test_users_list_and_admin_flag(client, admin):
    parent = member(client, "부모님")
    add_child(client, parent)
    write(client, parent)

    resp = client.get(f"{ADMIN}/users", headers=auth(admin)).json()
    assert resp["total"] == 2
    assert resp["page"] == 1
    # 가입 시각이 같은 초라 순서는 보지 않는다(SQLite)
    assert {u["nickname"] for u in resp["items"]} == {"부모님", "운영자"}
    found = next(u for u in resp["items"] if u["id"] == str(parent))
    assert (found["childCount"], found["postCount"], found["isAdmin"]) == (1, 1, False)
    assert found["deletedAt"] is None

    by_name = client.get(f"{ADMIN}/users", params={"q": "부모"}, headers=auth(admin)).json()
    assert [u["nickname"] for u in by_name["items"]] == ["부모님"]
    admins = client.get(f"{ADMIN}/users", params={"isAdmin": True}, headers=auth(admin)).json()
    assert [u["nickname"] for u in admins["items"]] == ["운영자"]

    resp = client.patch(f"{ADMIN}/users/{parent}", json={"isAdmin": True}, headers=auth(admin))
    assert resp.status_code == 200
    assert resp.json()["isAdmin"] is True
    # 새 관리자도 바로 관리자 API를 쓴다
    assert client.get(f"{ADMIN}/stats", headers=auth(parent)).status_code == 200

    resp = client.patch(f"{ADMIN}/users/{admin}", json={"isAdmin": False}, headers=auth(admin))
    assert resp.status_code == 400
    assert resp.json() == {"error": "cannot_change_self"}
    resp = client.patch(f"{ADMIN}/users/{uuid4()}", json={"isAdmin": True}, headers=auth(admin))
    assert resp.json() == {"error": "not_found"}

    resp = client.patch(f"{ADMIN}/users/{parent}", json={"isAdmin": False}, headers=auth(admin))
    assert resp.json()["isAdmin"] is False
    assert client.get(f"{ADMIN}/stats", headers=auth(parent)).status_code == 403


def test_reports_handle_and_reply(client, admin):
    author = member(client, "작성자")
    reporter = member(client, "신고자")
    post = write(client, author, title="문제 글", content="문제 본문")
    reply = comment(client, author, post["id"], "문제 댓글")
    post_report = report(client, reporter, "post", post["id"])
    comment_report = report(client, reporter, "comment", reply["id"], "댓글 사유")
    inquiry = client.post(
        "/api/v1/kids/reports",
        json={"type": "inquiry", "title": "문의", "content": "궁금해요"},
        headers=auth(reporter),
    ).json()

    listed = client.get(f"{ADMIN}/reports", headers=auth(admin)).json()
    assert listed["total"] == 3
    by_id = {r["id"]: r for r in listed["items"]}
    got = by_id[post_report["id"]]
    assert got["reporterNickname"] == "신고자"
    assert got["reporterId"] == str(reporter)
    assert got["content"] == "사유"
    assert got["target"] == {
        "postId": post["id"],
        "commentId": None,
        "postTitle": "문제 글",
        "content": "문제 본문",
        "authorId": str(author),
        "authorNickname": "작성자",
        "isDeleted": False,
    }
    target = by_id[comment_report["id"]]["target"]
    assert (target["postId"], target["commentId"], target["content"]) == (
        post["id"],
        reply["id"],
        "문제 댓글",
    )
    assert by_id[inquiry["id"]]["target"] is None

    # 처리에는 답변이 필요하다
    url = f"{ADMIN}/reports/{post_report['id']}"
    assert client.patch(url, json={"status": "resolved"}, headers=auth(admin)).status_code == 400
    done = client.patch(
        url, json={"status": "resolved", "replyContent": " 숨겼습니다 "}, headers=auth(admin)
    ).json()
    assert (done["status"], done["replyContent"]) == ("resolved", "숨겼습니다")
    assert done["target"]["postId"] == post["id"]
    rejected = client.patch(
        f"{ADMIN}/reports/{comment_report['id']}", json={"status": "rejected"}, headers=auth(admin)
    ).json()
    assert (rejected["status"], rejected["replyContent"]) == ("rejected", None)

    # 대기 중인 것이 먼저
    listed = client.get(f"{ADMIN}/reports", headers=auth(admin)).json()
    assert listed["items"][0]["id"] == inquiry["id"]
    pending = client.get(
        f"{ADMIN}/reports", params={"status": "pending"}, headers=auth(admin)
    ).json()
    assert [r["id"] for r in pending["items"]] == [inquiry["id"]]
    inquiries = client.get(
        f"{ADMIN}/reports", params={"type": "inquiry"}, headers=auth(admin)
    ).json()
    assert inquiries["total"] == 1

    # 신고자는 내 신고 목록에서 결과를 본다
    mine = client.get("/api/v1/kids/reports", headers=auth(reporter)).json()["items"]
    assert {r["id"]: r["replyContent"] for r in mine}[post_report["id"]] == "숨겼습니다"

    resp = client.patch(
        f"{ADMIN}/reports/{uuid4()}", json={"status": "rejected"}, headers=auth(admin)
    )
    assert resp.json() == {"error": "not_found"}


def test_hide_and_restore_post(client, admin):
    author = member(client)
    reader = member(client)
    post = write(client, author, title="숨길 글")
    report(client, reader, "post", post["id"])
    url = f"{ADMIN}/posts/{post['id']}"

    hidden = client.patch(url, json={"isDeleted": True}, headers=auth(admin)).json()
    assert hidden["isDeleted"] is True
    assert hidden["reportCount"] == 1
    assert client.get(f"{POSTS}/{post['id']}", headers=auth(reader)).status_code == 404
    # 관리자는 숨긴 글도 본다
    assert client.get(url, headers=auth(admin)).json()["title"] == "숨길 글"
    deleted = client.get(f"{ADMIN}/posts", params={"isDeleted": True}, headers=auth(admin)).json()
    assert [p["id"] for p in deleted["items"]] == [post["id"]]

    restored = client.patch(url, json={"isDeleted": False}, headers=auth(admin)).json()
    assert restored["isDeleted"] is False
    assert client.get(f"{POSTS}/{post['id']}", headers=auth(reader)).status_code == 200

    assert client.patch(url, json={}, headers=auth(admin)).status_code == 400
    assert client.patch(
        f"{ADMIN}/posts/999", json={"isNotice": True}, headers=auth(admin)
    ).json() == {"error": "not_found"}
    assert client.get(f"{ADMIN}/posts/999", headers=auth(admin)).status_code == 404


def test_notices(client, admin):
    author = member(client)
    plain = write(client, author, title="일반 글")
    resp = client.post(
        f"{ADMIN}/posts",
        json={"category": "자유게시판", "title": " 공지 ", "content": "운영 안내"},
        headers=auth(admin),
    )
    assert resp.status_code == 201, resp.text
    notice = resp.json()
    assert (notice["title"], notice["isNotice"], notice["authorNickname"]) == (
        "공지",
        True,
        "북콕 운영팀",
    )

    later = write(client, author, title="나중 글")
    listed = client.get(POSTS, headers=auth(author)).json()["items"]
    assert [p["id"] for p in listed] == [notice["id"], later["id"], plain["id"]]

    # 일반 글을 공지로 올리고 내린다
    url = f"{ADMIN}/posts/{plain['id']}"
    assert client.patch(url, json={"isNotice": True}, headers=auth(admin)).json()["isNotice"]
    notices = client.get(f"{ADMIN}/posts", params={"isNotice": True}, headers=auth(admin)).json()
    assert {p["id"] for p in notices["items"]} == {notice["id"], plain["id"]}
    assert not client.patch(url, json={"isNotice": False}, headers=auth(admin)).json()["isNotice"]

    bad = {"category": "공지", "title": "t", "content": "c"}
    assert client.post(f"{ADMIN}/posts", json=bad, headers=auth(admin)).status_code == 400


def test_posts_list_counts_and_pages(client, admin):
    author = member(client)
    reader = member(client)
    first = write(client, author, title="고양이 글", content="고양이")
    comment(client, reader, first["id"])
    client.get(f"{POSTS}/{first['id']}", headers=auth(reader))
    client.put(f"{POSTS}/{first['id']}/like", headers=auth(reader))
    for i in range(9):
        write(client, author, title=f"글 {i}")
    for writer in (reader, member(client)):  # 회원당 글쓰기 제한(10분 10회) 때문에 나눠 쓴다
        for i in range(6):
            write(client, writer, title=f"다른 글 {i}")

    page1 = client.get(f"{ADMIN}/posts", headers=auth(admin)).json()
    assert page1["total"] == 22
    assert len(page1["items"]) == 20
    page2 = client.get(f"{ADMIN}/posts", params={"page": 2}, headers=auth(admin)).json()
    assert [p["id"] for p in page2["items"]][-1] == first["id"]
    got = page2["items"][-1]
    assert (got["viewCount"], got["likeCount"], got["commentCount"], got["reportCount"]) == (
        1,
        1,
        1,
        0,
    )
    assert got["content"] == "고양이"
    assert got["authorId"] == str(author)

    found = client.get(f"{ADMIN}/posts", params={"q": "고양이"}, headers=auth(admin)).json()
    assert [p["id"] for p in found["items"]] == [first["id"]]


def test_hide_and_restore_comment(client, admin):
    author = member(client)
    reader = member(client)
    post = write(client, author, title="글")
    first = comment(client, reader, post["id"], "나쁜 댓글")
    comment(client, reader, post["id"], "좋은 댓글")
    report(client, author, "comment", first["id"])

    listed = client.get(f"{ADMIN}/comments", headers=auth(admin)).json()
    assert listed["total"] == 2
    got = {c["id"]: c for c in listed["items"]}[first["id"]]
    assert (got["postTitle"], got["content"], got["reportCount"]) == ("글", "나쁜 댓글", 1)

    url = f"{ADMIN}/comments/{first['id']}"
    hidden = client.patch(url, json={"isDeleted": True}, headers=auth(admin)).json()
    assert hidden["isDeleted"] is True
    visible = client.get(f"{POSTS}/{post['id']}/comments", headers=auth(author)).json()["items"]
    assert [c["content"] for c in visible] == ["좋은 댓글"]

    deleted = client.get(
        f"{ADMIN}/comments", params={"isDeleted": True, "postId": post["id"]}, headers=auth(admin)
    ).json()
    assert [c["id"] for c in deleted["items"]] == [first["id"]]

    client.patch(url, json={"isDeleted": False}, headers=auth(admin))
    visible = client.get(f"{POSTS}/{post['id']}/comments", headers=auth(author)).json()["items"]
    assert len(visible) == 2
    assert client.patch(
        f"{ADMIN}/comments/999", json={"isDeleted": True}, headers=auth(admin)
    ).json() == {"error": "not_found"}


def test_admin_sees_hidden_post_image(client, admin, memory_db, monkeypatch):
    objects = {"posts/a.jpg": (b"jpeg", "image/jpeg")}

    async def download(bucket: str, name: str):
        assert bucket == "test-bucket"
        return objects.get(name)

    monkeypatch.setattr(settings, "kids_community_bucket", "test-bucket")
    monkeypatch.setattr(storage, "download", download)
    author = member(client)
    post = write(client, author)
    run(
        memory_db,
        update(Post)
        .where(Post.id == post["id"])
        .values(image_url="gs://test-bucket/posts/a.jpg", is_deleted=True),
    )

    got = client.get(f"{ADMIN}/posts/{post['id']}", headers=auth(admin)).json()
    assert got["imageUrl"] == f"{ADMIN}/posts/{post['id']}/image"
    image = client.get(got["imageUrl"], headers=auth(admin))
    assert image.status_code == 200
    assert image.content == b"jpeg"
    assert image.headers["content-type"] == "image/jpeg"

    plain = write(client, author)
    assert client.get(f"{ADMIN}/posts/{plain['id']}/image", headers=auth(admin)).status_code == 404


def test_popups(client, admin, parent):
    current = "/api/v1/kids/popups/current"
    resp = client.post(
        f"{ADMIN}/popups",
        json={
            "title": "이벤트",
            "content": "내용",
            "imageUrl": "https://image.example/p.png",
            "linkUrl": "https://bookok.kr/event",
        },
        headers=auth(admin),
    )
    assert resp.status_code == 201, resp.text
    popup = resp.json()
    assert popup["isActive"] is True
    assert popup["expiresAt"] is None
    assert client.get(current, headers=auth(parent)).json()["popup"]["id"] == popup["id"]

    url = f"{ADMIN}/popups/{popup['id']}"
    off = client.patch(url, json={"isActive": False}, headers=auth(admin)).json()
    assert off["isActive"] is False
    assert off["title"] == "이벤트"
    assert client.get(current, headers=auth(parent)).json() == {"popup": None}

    expires = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    changed = client.patch(
        url,
        json={"isActive": True, "imageUrl": None, "expiresAt": expires, "title": "새 제목"},
        headers=auth(admin),
    ).json()
    assert (changed["title"], changed["imageUrl"], changed["linkUrl"]) == (
        "새 제목",
        None,
        "https://bookok.kr/event",
    )
    assert changed["expiresAt"] is not None

    second = client.post(f"{ADMIN}/popups", json={"title": "둘째"}, headers=auth(admin)).json()
    listed = client.get(f"{ADMIN}/popups", headers=auth(admin)).json()["items"]
    # 같은 초에 만들어 순서는 보지 않는다(SQLite)
    assert {p["id"] for p in listed} == {second["id"], popup["id"]}

    for bad in (
        {"title": "t", "linkUrl": "http://bookok.kr"},
        {"title": "t", "expiresAt": "2027-01-01T00:00:00"},
        {"title": ""},
    ):
        assert client.post(f"{ADMIN}/popups", json=bad, headers=auth(admin)).status_code == 400
    for bad in ({}, {"title": None}, {"isActive": None}):
        assert client.patch(url, json=bad, headers=auth(admin)).status_code == 400
    assert client.patch(
        f"{ADMIN}/popups/{uuid4()}", json={"isActive": False}, headers=auth(admin)
    ).json() == {"error": "not_found"}


def test_stats(client, admin, memory_db):
    parent = member(client)
    add_child(client, parent)
    member(client)  # 자녀 없는 회원
    post = write(client, parent)
    comment(client, admin, post["id"])
    report(client, admin, "post", post["id"])
    # 오래된 글은 기간 안에 들지 않는다
    run(
        memory_db,
        Post(
            user_id=parent,
            category="자유게시판",
            title="옛 글",
            content="c",
            author_nickname="n",
            created_at=datetime.now(UTC) - timedelta(days=40),
        ),
    )

    resp = client.get(f"{ADMIN}/stats", params={"period": "30d"}, headers=auth(admin)).json()
    assert resp["period"] == "30d"
    assert resp["since"] is not None
    assert resp["members"] == {"total": 3, "inPeriod": 3}
    assert resp["kidsMembers"] == {"total": 1, "inPeriod": 1}
    assert resp["children"] == {"total": 1, "inPeriod": 1}
    assert resp["posts"] == {"total": 2, "inPeriod": 1}
    assert resp["comments"] == {"total": 1, "inPeriod": 1}
    assert resp["reports"] == {"total": 1, "inPeriod": 1}
    assert resp["readBooks"] == {"total": 0, "inPeriod": 0}
    assert resp["literacyAssessments"] == {"total": 0, "inPeriod": 0}
    assert resp["pendingReports"] == 1

    everything = client.get(f"{ADMIN}/stats", params={"period": "all"}, headers=auth(admin)).json()
    assert everything["since"] is None
    assert everything["posts"] == {"total": 2, "inPeriod": 2}
    today = client.get(f"{ADMIN}/stats", params={"period": "today"}, headers=auth(admin)).json()
    assert today["posts"]["total"] == 2


def test_literacy_items(client, admin, memory_db):
    passage = LiteracyPassage(
        id=uuid4(),
        title="지문",
        content="옛날",
        grade_level=2,
        genre="동화",
        word_count=10,
        char_count=30,
    )

    def question(**fields) -> LiteracyQuestion:
        return LiteracyQuestion(
            id=uuid4(),
            area=fields.pop("area", "factual"),
            question=fields.pop("question", "문항"),
            options=["a", "b", "c", "d"],
            correct_answer=0,
            explanation="해설",
            # SQLite는 서버 기본값 'true'를 글자로 넣는다
            is_verified=fields.pop("is_verified", True),
            **fields,
        )

    easy = question(passage_id=passage.id, evidence="근거", question="쉬운 문항")
    hard = question(area="vocabulary", question_type="cloze", grade_level=3, question="어려운 문항")
    untested = question(passage_id=passage.id, evidence="근거", question="응답 없음")
    unverified = question(passage_id=passage.id, evidence="근거", is_verified=False)
    rows: list = [passage, easy, hard, untested, unverified]

    def answer(q: LiteracyQuestion, correct: bool, score: int, unsure: bool = False):
        return LiteracyItemResponse(
            session_nonce=uuid4(),
            question_id=q.id,
            grade_level=q.grade_level or 2,
            area=q.area,
            selected=-1 if unsure else (0 if correct else 1),
            correct_answer=0,
            is_correct=correct,
            unsure=unsure,
            time_spent_sec=10,
            total_score=score,
        )

    rows += [answer(easy, True, 80) for _ in range(6)]
    # 하위 집단만 맞히는 역변별 문항
    rows += [answer(hard, False, 90) for _ in range(3)]
    rows += [answer(hard, True, 40) for _ in range(2)]
    rows += [answer(hard, False, 30, unsure=True) for _ in range(2)]
    run(memory_db, *rows)

    resp = client.get(f"{ADMIN}/literacy-items", headers=auth(admin)).json()
    summary = resp["summary"]
    assert summary == {
        "totalResponses": 13,
        "uniqueItemsTested": 2,
        "totalVerifiedItems": 3,
        "avgAccuracyRate": round((100 + 28.6) / 2, 1),
        "avgUnsureRate": round((0 + 28.6) / 2, 1),
        "flaggedCount": 2,
    }
    items = {i["question"]: i for i in resp["items"]}
    assert "문항" not in items  # 검수되지 않은 문항은 빠진다
    got = items["어려운 문항"]
    assert (got["attemptCount"], got["accuracyRate"], got["unsureRate"]) == (7, 28.6, 28.6)
    assert got["discriminationIndex"] == -0.5
    assert got["reviewReasons"] == ["역변별(음수)"]
    assert got["gradeLevel"] == 3
    assert got["passageTitle"] is None
    assert items["쉬운 문항"]["reviewReasons"] == ["변별력 낮음(>95%)"]
    assert items["쉬운 문항"]["discriminationIndex"] is None
    assert items["쉬운 문항"]["gradeLevel"] == 2
    assert items["쉬운 문항"]["passageTitle"] == "지문"
    assert items["응답 없음"]["attemptCount"] == 0
    assert items["응답 없음"]["needsReview"] is False
    assert resp["items"][-1]["question"] == "응답 없음"

    grade3 = client.get(
        f"{ADMIN}/literacy-items", params={"gradeLevel": 3}, headers=auth(admin)
    ).json()
    assert [i["question"] for i in grade3["items"]] == ["어려운 문항"]
