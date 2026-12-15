"""키즈 Supabase 백업(을 복원한 DB) → bookok-api 스키마 이관(#52, docs/08-shared-db.md 2장).

    uv run python -m jobs.migrate_kids --source postgresql://.../복원DB [--apply]

대상은 `DATABASE_URL`(테이블 주인, RLS 적용 안 됨)이다. 모든 쓰기를 한 트랜잭션에서 하고,
기본은 끝에 되돌리는 시험 실행이다. `--apply`가 있을 때만 커밋한다. 대상에 키즈 자녀가 이미
있으면 아무것도 쓰지 않고 멈춘다(두 번 실행 금지).

출력은 표 이름과 건수뿐이다. 회원 값과 id는 출력하지 않는다. DB 오류도 메시지(값이 들어 있을 수
있음) 대신 오류 종류만 낸다.

행은 `to_jsonb`로 읽고 `jsonb_populate_recordset`으로 써서 컬럼 타입(jsonb, text[], numeric 등)을
DB가 그대로 바꾸게 한다.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.pool import NullPool

from app.core import db
from app.core.config import settings
from app.integrations.yes24.categories import map_category
from jobs.migrate_kids.transform import (
    MigrationError,
    SourceBook,
    SourceUser,
    age_group,
    dedupe_scraps,
    is_book_code,
    is_isbn13,
    plan_books,
    plan_users,
    strip_book_info,
)

# 원본과 대상에 모두 있는 컬럼을 그대로 옮기는 표: (원본 표, 대상 표)
LITERACY_COPY = (
    ("public.literacy_passages", "kids.literacy_passages"),
    ("public.literacy_questions", "kids.literacy_questions"),
    ("public.literacy_word_answers", "kids.literacy_word_answers"),
)
# 결정 4(임베딩). children.type은 이름이 달라(age_group, 0011) 따로 옮긴다
NEVER_COPY = frozenset({"embedding", "type"})


@dataclass
class Report:
    counts: dict[str, tuple[int, int]] = field(
        default_factory=dict
    )  # 표 → (옮길 건수, 들어간 건수)
    notes: dict[str, int] = field(default_factory=dict)  # 버림·자름·건너뜀 건수


# ── DB 도우미 ────────────────────────────────────────────────────────────────


def _dumps(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


async def _scalar(conn: AsyncConnection, sql: str, **params: Any) -> Any:
    return (await conn.execute(text(sql), params)).scalar_one()


async def _rows(conn: AsyncConnection, select_sql: str, **params: Any) -> list[dict[str, Any]]:
    sql = f"SELECT coalesce(jsonb_agg(to_jsonb(t)), '[]')::text FROM ({select_sql}) t"  # noqa: S608  고정 SQL
    return json.loads(await _scalar(conn, sql, **params))


async def _columns(conn: AsyncConnection, qualified: str) -> list[str]:
    schema, table = qualified.split(".")
    result = await conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = :s AND table_name = :t AND is_generated = 'NEVER'"
            " ORDER BY ordinal_position"
        ),
        {"s": schema, "t": table},
    )
    return [r[0] for r in result]


async def _shared_columns(source: AsyncConnection, target: AsyncConnection, src: str, tgt: str):
    src_cols = set(await _columns(source, src))
    return [c for c in await _columns(target, tgt) if c in src_cols and c not in NEVER_COPY]


def _col_list(columns: list[str]) -> str:
    return ", ".join(f'"{c}"' for c in columns)


async def _count(conn: AsyncConnection, table: str) -> int:
    return await _scalar(conn, f"SELECT count(*) FROM {table}")  # noqa: S608  고정 목록


async def _insert(
    conn: AsyncConnection,
    table: str,
    rows: list[dict[str, Any]],
    columns: list[str],
    *,
    overriding: bool = False,
    conflict: str = "",
) -> int:
    """`rows`를 넣고 실제로 들어간 행 수를 돌려준다."""
    if not rows:
        return 0
    cols = _col_list(columns)
    override = "OVERRIDING SYSTEM VALUE " if overriding else ""
    sql = (
        f"WITH ins AS (INSERT INTO {table} ({cols}) {override}"  # noqa: S608  고정 목록
        f"SELECT {cols} FROM jsonb_populate_recordset(NULL::{table}, CAST(:rows AS jsonb))"
        f" {conflict} RETURNING 1) SELECT count(*) FROM ins"
    )
    return await _scalar(conn, sql, rows=_dumps(rows))


async def _sync_identity(conn: AsyncConnection, table: str) -> None:
    """원본 id를 그대로 넣은 identity 열의 시퀀스를 최댓값 다음으로 맞춘다."""
    await conn.execute(
        text(
            f"SELECT setval(pg_get_serial_sequence(:t, 'id'), max(id)) FROM {table}"  # noqa: S608
            " HAVING max(id) IS NOT NULL"
        ),
        {"t": table},
    )


async def _copy(
    target: AsyncConnection,
    report: Report,
    table: str,
    rows: list[dict[str, Any]],
    columns: list[str],
    *,
    overriding: bool = False,
) -> None:
    """빈 표로 가정하고 넣은 뒤 대상 건수가 정확히 늘었는지 확인한다."""
    before = await _count(target, table)
    inserted = await _insert(target, table, rows, columns, overriding=overriding)
    _check(report, table, len(rows), inserted, await _count(target, table) - before)


def _check(report: Report, table: str, expected: int, inserted: int, delta: int) -> None:
    report.counts[table] = (expected, inserted)
    if inserted != expected or delta != inserted:
        raise MigrationError(f"{table} 건수 불일치: 예상 {expected}, 넣음 {inserted}, 증가 {delta}")


# ── 단계 ─────────────────────────────────────────────────────────────────────


def _as_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


async def _read_users(source: AsyncConnection) -> list[SourceUser]:
    rows = await _rows(
        source,
        "SELECT u.id, u.created_at, p.id IS NOT NULL AS has_profile, p.nickname, p.is_admin,"
        " p.role, p.favorite_libraries, p.is_active, p.unlinked_at, p.eula_agreed_at,"
        " (SELECT coalesce(jsonb_agg(jsonb_build_array(i.provider,"
        "   coalesce(i.created_at, u.created_at))), '[]')"
        "  FROM auth.identities i WHERE i.user_id = u.id) AS providers"
        " FROM auth.users u LEFT JOIN public.profiles p ON p.id = u.id",
    )
    users = []
    for r in rows:
        created_at = _dt(r["created_at"])
        if created_at is None:
            raise MigrationError("가입 시각 없는 회원이 있다")
        users.append(
            SourceUser(
                id=UUID(r["id"]),
                created_at=created_at,
                providers=[(p, _dt(t) or created_at) for p, t in r["providers"]],
                nickname=r["nickname"],
                is_admin=r["is_admin"],
                role=r["role"],
                favorite_libraries=r["favorite_libraries"],
                is_active=r["is_active"],
                unlinked_at=_dt(r["unlinked_at"]),
                eula_agreed_at=_dt(r["eula_agreed_at"]),
                has_profile=r["has_profile"],
            )
        )
    return users


# 전환기에 공용 API가 만든 행(docs/09 2장)은 이관 값으로 갱신한다. firebase_uid는 이미 있으면 두고,
# 관리자 권한은 잃지 않으며, 가입 시각은 더 이른 쪽(원래 키즈 가입)을 쓴다.
USERS_UPSERT = """
WITH ins AS (
  INSERT INTO users (id, created_at, firebase_uid, nickname, auth_provider, is_admin,
                     favorite_libraries, deleted_at)
  SELECT id, created_at, firebase_uid, nickname, auth_provider, is_admin, favorite_libraries,
         deleted_at
  FROM jsonb_populate_recordset(NULL::users, CAST(:rows AS jsonb))
  ON CONFLICT (id) DO UPDATE SET
    nickname = coalesce(EXCLUDED.nickname, users.nickname),
    is_admin = users.is_admin OR EXCLUDED.is_admin,
    favorite_libraries = EXCLUDED.favorite_libraries,
    created_at = least(users.created_at, EXCLUDED.created_at),
    firebase_uid = coalesce(users.firebase_uid, EXCLUDED.firebase_uid)
  RETURNING (xmax = 0) AS fresh
)
SELECT count(*) FILTER (WHERE fresh), count(*) FILTER (WHERE NOT fresh) FROM ins
"""


async def _migrate_users(source: AsyncConnection, target: AsyncConnection, report: Report):
    source_users = await _read_users(source)
    # 공용 API에서 이미 탈퇴한 회원: 회원 행은 지워졌고 외부 계정 삭제가 목록에 있다(완료 포함).
    # Supabase 삭제 전에 뜬 덤프에 남아 있어도 되살리지 않는다. subject는 Supabase id이거나,
    # 이관 회원이면 그와 같은 Firebase uid다
    subjects = await _scalar(
        target, "SELECT coalesce(array_agg(subject), '{}') FROM account_deletion_tasks"
    )
    deletion_requested = {sid for sid in map(_as_uuid, subjects) if sid is not None}
    plan = plan_users(source_users, deletion_requested)
    report.notes["nicknames_truncated"] = plan.truncated_nicknames
    report.notes["users_withdrawn"] = len(plan.withdrawn_ids) - plan.deletion_requested
    report.notes["users_deletion_requested"] = plan.deletion_requested

    # 이관 대상이 아닌 회원(docs/09 2장)의 전환기 행을 지운다: 탈퇴 상태이거나, auth.users에 없는데
    # firebase_uid가 없는 행(Supabase 토큰으로만 만들어짐. Firebase 회원은 firebase_uid가 있다)
    report.notes["users_withdrawn_deleted"] = await _scalar(
        target,
        "WITH d AS (DELETE FROM users WHERE id = ANY(:ids) RETURNING 1) SELECT count(*) FROM d",
        ids=list(plan.withdrawn_ids),
    )
    report.notes["users_missing_deleted"] = await _scalar(
        target,
        "WITH d AS (DELETE FROM users WHERE firebase_uid IS NULL AND NOT (id = ANY(:ids))"
        " RETURNING 1) SELECT count(*) FROM d",
        ids=[u.id for u in source_users],
    )

    ids = [u["id"] for u in plan.users]
    existing = await _scalar(target, "SELECT count(*) FROM users WHERE id = ANY(:ids)", ids=ids)
    report.notes["users_existing"] = existing
    before = await _count(target, "users")
    inserted, updated = 0, 0
    if plan.users:
        inserted, updated = (
            await target.execute(text(USERS_UPSERT), {"rows": _dumps(plan.users)})
        ).one()
    delta = await _count(target, "users") - before
    report.counts["users"] = (len(plan.users), inserted)
    if inserted != len(plan.users) - existing or updated != existing or delta != inserted:
        raise MigrationError(
            f"users 건수 불일치: 예상 새 행 {len(plan.users) - existing}, 넣음 {inserted},"
            f" 갱신 {updated}"
        )

    consent_cols = ["user_id", "consent_type", "version", "app", "agreed_at"]
    await _copy(target, report, "user_consents", plan.consents, consent_cols)
    return set(ids)


async def _resolve_isbns(target: AsyncConnection, report: Report, wanted: dict[str, str]):
    """ISBN13 → 대상 도서 id. 대상에 이미 있으면(성인 앱이 만든 도서) 그 id를 쓴다."""
    found = await _rows(
        target, "SELECT id, isbn13 FROM books WHERE isbn13 = ANY(:i)", i=list(wanted)
    )
    ids = {r["isbn13"]: UUID(r["id"]) for r in found}
    report.notes["books_isbn_existing"] = len(ids)
    new = [
        {"id": uuid4(), "isbn13": isbn, "category_code": category}
        for isbn, category in wanted.items()
        if isbn not in ids
    ]
    ids.update({row["isbn13"]: row["id"] for row in new})
    return ids, new


async def migrate(source: AsyncConnection, target: AsyncConnection) -> Report:
    """원본을 읽어 대상 트랜잭션 안에서 모두 쓰고 검증한다. 커밋은 호출한 쪽이 한다."""
    report = Report()
    if await _scalar(target, "SELECT EXISTS (SELECT 1 FROM kids.children)"):
        raise MigrationError("대상에 이미 키즈 자녀가 있다. 두 번 실행하지 않는다")

    # 1) 회원
    migrated = await _migrate_users(source, target, report)

    # 2) 옮길 자녀·기록·찜(옮긴 회원 것만)
    child_cols = await _shared_columns(source, target, "public.children", "kids.children")
    has_type = "type" in await _columns(source, "public.children")
    type_col = ', "type"' if has_type else ""
    children = [
        r
        for r in await _rows(
            source,
            f"SELECT {_col_list(child_cols)}{type_col} FROM public.children",  # noqa: S608
        )
        if r["parent_id"] and UUID(r["parent_id"]) in migrated
    ]
    # 연령 구분: 키즈 앱의 네 값만 옮기고, 나머지는 비워 API가 생년월일로 계산한다
    dropped = 0
    for r in children:
        source_type = r.pop("type", None)
        r["age_group"] = age_group(source_type)
        dropped += source_type is not None and r["age_group"] is None
    report.notes["children_age_group_dropped"] = dropped
    child_cols = [*child_cols, "age_group"]

    child_parent = {r["id"]: r["parent_id"] for r in children}

    def owned(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 대상 RLS는 user_id가 자녀의 부모여야 한다. 주인 접속은 RLS를 거치지 않으니 여기서 막는다
        kept = [r for r in rows if r["child_id"] in child_parent]
        mismatched = sum(1 for r in kept if r["user_id"] != child_parent[r["child_id"]])
        if mismatched:
            raise MigrationError(f"자녀 주인과 다른 기록 {mismatched}건")
        return kept

    rb_cols = await _shared_columns(source, target, "public.read_books", "kids.read_books")
    read_books_all = await _rows(source, f"SELECT {_col_list(rb_cols)} FROM public.read_books")  # noqa: S608
    read_books = owned(read_books_all)
    goal_cols = await _shared_columns(source, target, "public.reading_goals", "kids.reading_goals")
    goals_all = await _rows(source, f"SELECT {_col_list(goal_cols)} FROM public.reading_goals")  # noqa: S608
    goals = owned(goals_all)
    scraps_all = await _rows(
        source, "SELECT user_id, book_id, isbn, category, created_at FROM public.book_scraps"
    )
    scraps = [s for s in scraps_all if UUID(s["user_id"]) in migrated]
    report.notes["children_skipped"] = await _count(source, "public.children") - len(children)
    report.notes["read_books_skipped"] = len(read_books_all) - len(read_books)
    report.notes["reading_goals_skipped"] = len(goals_all) - len(goals)
    report.notes["scraps_skipped"] = len(scraps_all) - len(scraps)

    # 3) 도서
    books = [
        SourceBook(
            id=r["id"],
            bookid=r["bookid"],
            category=r["category"],
            title=r["title"],
            author=r["author"],
        )
        for r in await _rows(source, "SELECT id, bookid, category, title, author FROM public.books")
    ]
    refs = [
        (r["book_id"], UUID(r["user_id"]))
        for r in [*read_books, *scraps]
        if r["book_id"] is not None
    ]
    book_plan = plan_books(books, refs)
    report.notes["books_dropped"] = book_plan.dropped

    wanted: dict[str, str] = {}
    for s in scraps:  # book_id 없는 찜은 찜의 ISBN으로 도서를 찾거나 만든다
        if s["book_id"] is None and is_book_code(s["isbn"]):
            wanted.setdefault(s["isbn"], map_category(s["category"]))
    wanted.update(dict(book_plan.isbn_books.values()))
    isbn_ids, new_isbn_books = await _resolve_isbns(target, report, wanted)
    manual_rows = [{"id": uuid4(), **row} for row in book_plan.manual_books.values()]
    manual_map = {
        key: row["id"] for key, row in zip(book_plan.manual_books, manual_rows, strict=True)
    }
    isbn_map = {old: isbn_ids[isbn] for old, (isbn, _) in book_plan.isbn_books.items()}

    before = await _count(target, "books")
    inserted = await _insert(target, "books", new_isbn_books, ["id", "isbn13", "category_code"])
    inserted += await _insert(
        target,
        "books",
        manual_rows,
        ["id", "isbn13", "title", "authors", "category_code", "created_by"],
    )
    expected = len(new_isbn_books) + len(manual_rows)
    _check(report, "books", expected, inserted, await _count(target, "books") - before)

    def new_book_id(old: int, user_id: UUID) -> UUID:
        book_id = manual_map.get((old, user_id)) or isbn_map.get(old)
        if book_id is None:
            raise MigrationError("대응하는 도서가 없는 기록이 있다")
        return book_id

    # 4) 자녀(원본 id 그대로)
    await _copy(target, report, "kids.children", children, child_cols, overriding=True)
    await _sync_identity(target, "kids.children")

    # 5) 기록·목표
    for r in read_books:
        if r["book_id"] is not None:
            r["book_id"] = new_book_id(r["book_id"], UUID(r["user_id"]))
        r["observation_data"] = strip_book_info(r["observation_data"])
    await _copy(target, report, "kids.read_books", read_books, rb_cols)
    await _copy(target, report, "kids.reading_goals", goals, goal_cols)

    # 6) 찜
    scrap_rows = []
    dropped = 0
    for s in scraps:
        user_id = UUID(s["user_id"])
        if s["book_id"] is not None:
            book_id = new_book_id(s["book_id"], user_id)
        elif is_book_code(s["isbn"]):
            book_id = isbn_ids[s["isbn"]]
        else:
            dropped += 1
            continue
        scrap_rows.append(
            {"user_id": user_id, "book_id": book_id, "created_at": _dt(s["created_at"])}
        )
    report.notes["scraps_dropped"] = dropped
    scrap_rows = dedupe_scraps(scrap_rows)
    report.notes["scraps_duplicate"] = len(scraps) - dropped - len(scrap_rows)
    existing = await _scalar(
        target,
        "SELECT count(*) FROM book_scraps s JOIN jsonb_to_recordset(CAST(:rows AS jsonb))"
        " AS p(user_id uuid, book_id uuid) USING (user_id, book_id)",
        rows=_dumps(scrap_rows),
    )
    report.notes["scraps_existing"] = existing
    before = await _count(target, "book_scraps")
    inserted = await _insert(
        target,
        "book_scraps",
        scrap_rows,
        ["user_id", "book_id", "created_at"],
        conflict="ON CONFLICT DO NOTHING",
    )
    report.counts["book_scraps"] = (len(scrap_rows), inserted)
    if (
        inserted != len(scrap_rows) - existing
        or await _count(target, "book_scraps") - before != inserted
    ):
        raise MigrationError("book_scraps 건수 불일치")

    # 7) 문해력
    for src_table, tgt_table in LITERACY_COPY:
        cols = await _shared_columns(source, target, src_table, tgt_table)
        rows = await _rows(source, f"SELECT {_col_list(cols)} FROM {src_table}")  # noqa: S608
        await _copy(target, report, tgt_table, rows, cols)

    a_cols = await _shared_columns(
        source, target, "public.literacy_assessments", "kids.literacy_assessments"
    )
    assessments_all = await _rows(
        source,
        f"SELECT {_col_list(a_cols)}, prescribed_books FROM public.literacy_assessments",  # noqa: S608
    )
    assessments = owned(assessments_all)
    report.notes["assessments_skipped"] = len(assessments_all) - len(assessments)
    for a in assessments:
        a["prescribed_isbns"] = _prescribed_isbns(a.pop("prescribed_books"))
    await _copy(
        target, report, "kids.literacy_assessments", assessments, [*a_cols, "prescribed_isbns"]
    )

    r_cols = await _shared_columns(
        source, target, "public.literacy_item_responses", "kids.literacy_item_responses"
    )
    responses = await _rows(
        source,
        f"SELECT {_col_list(r_cols)} FROM public.literacy_item_responses",  # noqa: S608
    )
    kept = {a["id"] for a in assessments}
    unlinked = 0
    for r in responses:  # 옮기지 않은 진단의 응답은 통계용으로 익명 보관(ON DELETE SET NULL과 같음)
        if r.get("assessment_id") and r["assessment_id"] not in kept:
            r["assessment_id"] = None
            unlinked += 1
    report.notes["item_responses_unlinked"] = unlinked
    await _copy(target, report, "kids.literacy_item_responses", responses, r_cols, overriding=True)
    await _sync_identity(target, "kids.literacy_item_responses")
    return report


def _prescribed_isbns(books: Any) -> list[str]:
    """처방 도서 스냅샷에서 ISBN13만 남긴다(예스24 제목·표지는 버림)."""
    isbns: list[str] = []
    for book in books if isinstance(books, list) else []:
        if not isinstance(book, dict):
            continue
        for key in ("isbn13", "isbn"):
            value = book.get(key)
            if isinstance(value, str) and is_isbn13(value.strip()):
                isbns.append(value.strip())
                break
    return isbns


def _print_report(report: Report) -> None:
    print("표\t옮길 건수\t들어간 건수")
    for table, (expected, inserted) in report.counts.items():
        print(f"{table}\t{expected}\t{inserted}")
    print("기타\t건수")
    for name, value in report.notes.items():
        print(f"{name}\t{value}")


async def main(source_url: str, apply: bool) -> int:
    """이관을 돌려 건수를 출력한다. `apply`일 때만 커밋하고, 아니면 되돌린다."""
    if not settings.database_url:
        print("DATABASE_URL이 없다")
        return 1
    source_engine = db.make_engine(db.normalize_database_url(source_url), poolclass=NullPool)
    target_engine = db.make_engine(
        db.normalize_database_url(settings.database_url), poolclass=NullPool
    )
    try:
        async with source_engine.connect() as source, target_engine.connect() as target:
            tx = await target.begin()
            try:
                report = await migrate(source, target)
            except MigrationError as exc:
                await tx.rollback()
                print(f"이관 중단(아무것도 쓰지 않음): {exc}")
                return 1
            except DBAPIError as exc:
                await tx.rollback()
                # 메시지에 값이 들어 있을 수 있어 오류 종류만 낸다
                print(f"이관 중단(아무것도 쓰지 않음): DB 오류 {type(exc.orig).__name__}")
                return 1
            _print_report(report)
            if apply:
                await tx.commit()
                print("커밋함")
            else:
                await tx.rollback()
                print("시험 실행이라 되돌림(커밋하려면 --apply)")
            return 0
    finally:
        await source_engine.dispose()
        await target_engine.dispose()
