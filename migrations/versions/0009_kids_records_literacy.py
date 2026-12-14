"""키즈 독서 기록·목표, 문해력 5개, 법정대리인 동의 테이블과 권한·RLS (#52, docs/08-shared-db.md)

#52 이관 리허설 전에 옮겨 받을 빈 테이블을 만든다. 이 마이그레이션은 더하기만 한다.
- 원본은 키즈 Supabase(`supabase/migrations`, 대시보드로 만든 테이블은 2026-12-10 백업의 스키마)다.
  참고만 하고 그대로 옮기지 않는다. 바뀐 점: `book_id`는 `public.books(uuid)`,
  `literacy_passages.embedding`과 pgvector는 없음(결정 4), `prescribed_books`(도서 스냅샷) 대신
  `prescribed_isbns`(ISBN만).
- 권한은 `api_kids`만 갖는다. `api_core`는 `kids` 스키마를 쓰지 못한다(0005).
- 외래 키 검사는 RLS를 거치지 않는다. 그래서 다른 회원의 자녀(`OWN_CHILD`)나 직접 입력
  도서(`OWN_BOOK`)를 참조하는 쓰기는 정책의 `WITH CHECK`로 막는다.
- RLS는 테이블 주인에게 적용되지 않는다(FORCE 하지 않음). 지금 앱 동작은 같다.
- 커뮤니티 테이블은 0010에서 구조만 만든다.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0005와 같은 식. 마이그레이션은 서로 import하지 않고 그 시점의 식을 고정한다.
APP_USER = "(SELECT nullif(current_setting('app.user_id', true), '')::uuid)"
OWN_BOOK = (
    "(book_id IS NULL OR EXISTS (SELECT 1 FROM public.books b"
    " WHERE b.id = book_id AND (b.created_by IS NULL OR b.created_by = user_id)))"
)
# 내 자녀만 참조한다. child_id가 없는 행(부모 본인 기록)은 통과한다.
OWN_CHILD = (
    "(child_id IS NULL OR EXISTS (SELECT 1 FROM kids.children c"
    " WHERE c.id = child_id AND c.parent_id = user_id))"
)

# (테이블, api_kids 권한, WITH CHECK에 더할 검사). None이면 RLS 없음(콘텐츠·익명 통계)
TABLES = (
    ("read_books", "SELECT, INSERT, UPDATE, DELETE", f"{OWN_CHILD} AND {OWN_BOOK}"),
    ("reading_goals", "SELECT, INSERT, UPDATE, DELETE", OWN_CHILD),
    ("literacy_assessments", "SELECT, INSERT, DELETE", OWN_CHILD),
    # 동의 증빙이라 고치거나 지우지 않는다(탈퇴·자녀 삭제 때는 외래 키로 함께 지워진다)
    ("guardian_consents", "SELECT, INSERT", OWN_CHILD),
    # 문항 생성·저장 흐름을 옮길 때(#50) INSERT를 더한다
    ("literacy_passages", "SELECT", None),
    ("literacy_questions", "SELECT", None),
    # 진단 id·점수가 있어 다른 회원 것을 읽지 못하게 쓰기만 준다(통계 조회는 관리자 흐름에서)
    ("literacy_item_responses", "INSERT", None),
    ("literacy_word_answers", "SELECT, INSERT, DELETE", None),
)


def _now() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _user_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["user_id"], ["public.users.id"], name=f"fk_{table}_user_id_users", ondelete="CASCADE"
    )


def _child_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["child_id"], ["kids.children.id"], name=f"fk_{table}_child_id_children", ondelete="CASCADE"
    )


def _index(table: str, *columns: str) -> None:
    op.create_index(f"ix_kids_{table}_{'_'.join(columns)}", table, list(columns), schema="kids")


def upgrade() -> None:
    op.create_table(
        "read_books",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("child_id", sa.BigInteger(), nullable=True),  # 없으면 부모 본인 기록
        sa.Column("book_id", sa.Uuid(), nullable=True),  # 없으면 직접 입력 챌린지
        sa.Column(
            "read_date", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        _now(),
        sa.Column("observation_data", postgresql.JSONB(), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("difficulty_rating", sa.Text(), nullable=True),
        sa.Column("reading_time_minutes", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "difficulty_rating IN ('쉬움', '적당', '어려움')",
            name=op.f("ck_read_books_difficulty_rating"),
        ),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name=op.f("ck_read_books_rating")),
        sa.CheckConstraint(
            "reading_time_minutes >= 0", name=op.f("ck_read_books_reading_time_minutes")
        ),
        # 원본과 같다: 한 자녀가 같은 책을 두 번 기록하지 않는다(book_id 없는 챌린지는 여러 개)
        sa.UniqueConstraint("child_id", "book_id", name=op.f("uq_read_books_child_id_book_id")),
        _user_fk("read_books"),
        _child_fk("read_books"),
        # NO ACTION: 탈퇴 삭제로 기록과 직접 입력 도서가 함께 지워져도 오류가 없다(08 문서 2장)
        sa.ForeignKeyConstraint(
            ["book_id"], ["public.books.id"], name="fk_read_books_book_id_books"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_read_books"),
        schema="kids",
    )
    # child_id는 유일 제약 (child_id, book_id)의 인덱스가 대신한다
    for column in ("user_id", "book_id"):
        _index("read_books", column)

    op.create_table(
        "reading_goals",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("child_id", sa.BigInteger(), nullable=False),
        sa.Column("goal_type", sa.Text(), nullable=False),
        sa.Column("target_books", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.CheckConstraint(
            "goal_type IN ('weekly', 'monthly')", name=op.f("ck_reading_goals_goal_type")
        ),
        sa.CheckConstraint("target_books > 0", name=op.f("ck_reading_goals_target_books")),
        sa.CheckConstraint("end_date >= start_date", name=op.f("ck_reading_goals_date_range")),
        _user_fk("reading_goals"),
        _child_fk("reading_goals"),
        sa.PrimaryKeyConstraint("id", name="pk_reading_goals"),
        schema="kids",
    )
    for column in ("user_id", "child_id"):
        _index("reading_goals", column)
    op.create_index(
        "ix_kids_reading_goals_active",
        "reading_goals",
        ["is_active"],
        schema="kids",
        postgresql_where=sa.text("is_active = true"),
    )

    op.create_table(
        "literacy_passages",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("grade_level", sa.Integer(), nullable=False),  # 0: 유아, 1~6: 초등 학년
        sa.Column("genre", sa.Text(), nullable=False),
        sa.Column(
            "interest_tags",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=True,
        ),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column(
            "source_attribution",
            sa.Text(),
            server_default=sa.text("'Book,ok 자체 제작 지문'"),
            nullable=True,
        ),
        sa.Column(
            "key_vocabularies",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.CheckConstraint(
            "grade_level BETWEEN 0 AND 6", name=op.f("ck_literacy_passages_grade_level")
        ),
        sa.PrimaryKeyConstraint("id", name="pk_literacy_passages"),
        schema="kids",
    )
    op.create_index(
        "ix_kids_literacy_passages_grade_genre",
        "literacy_passages",
        ["grade_level", "genre"],
        schema="kids",
        postgresql_where=sa.text("is_active = true"),
    )

    op.create_table(
        "literacy_questions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("passage_id", sa.Uuid(), nullable=True),  # 낱말 문항은 지문 없음
        sa.Column("area", sa.Text(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("options", postgresql.JSONB(), nullable=False),
        sa.Column(
            "correct_answer", sa.Integer(), nullable=False
        ),  # API가 클라이언트에 보내지 않는다
        sa.Column("evidence", sa.Text(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("critic_score", sa.Integer(), server_default=sa.text("100"), nullable=True),
        sa.Column("is_verified", sa.Boolean(), server_default=sa.text("true"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column("item_order", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("question_type", sa.Text(), server_default=sa.text("'passage'"), nullable=False),
        sa.Column("grade_level", sa.SmallInteger(), nullable=True),
        sa.CheckConstraint(
            "area IN ('vocabulary', 'factual', 'inferential', 'critical')",
            name=op.f("ck_literacy_questions_area"),
        ),
        sa.CheckConstraint(
            "correct_answer BETWEEN 0 AND 3", name=op.f("ck_literacy_questions_correct_answer")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(options) = 'array' AND jsonb_array_length(options) = 4",
            name=op.f("ck_literacy_questions_options_len"),
        ),
        sa.CheckConstraint(
            "item_order BETWEEN 0 AND 19", name=op.f("ck_literacy_questions_item_order_range")
        ),
        sa.CheckConstraint(
            "(question_type = 'passage' AND passage_id IS NOT NULL AND evidence IS NOT NULL)"
            " OR (question_type IN ('cloze', 'synonym', 'antonym', 'meaning', 'spelling',"
            " 'odd_one_out') AND passage_id IS NULL AND area = 'vocabulary'"
            " AND grade_level IS NOT NULL AND grade_level BETWEEN 0 AND 6)",
            name=op.f("ck_literacy_questions_type_shape"),
        ),
        sa.ForeignKeyConstraint(
            ["passage_id"],
            ["kids.literacy_passages.id"],
            name="fk_literacy_questions_passage_id_literacy_passages",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_literacy_questions"),
        schema="kids",
    )
    op.create_index(
        "ix_kids_literacy_questions_passage_id",
        "literacy_questions",
        ["passage_id"],
        schema="kids",
        postgresql_where=sa.text("is_verified = true"),
    )
    op.create_index(
        "uq_kids_literacy_questions_passage_area_order",
        "literacy_questions",
        ["passage_id", "area", "item_order"],
        unique=True,
        schema="kids",
    )
    # 학년별 낱말 문항 풀과 같은 학년·같은 질문 중복 방지
    op.create_index(
        "ix_kids_literacy_questions_word_pool",
        "literacy_questions",
        ["grade_level"],
        schema="kids",
        postgresql_where=sa.text("passage_id IS NULL AND is_verified = true"),
    )
    op.create_index(
        "uq_kids_literacy_questions_word_text",
        "literacy_questions",
        ["grade_level", "question_type", sa.text("md5(question)")],
        unique=True,
        schema="kids",
        postgresql_where=sa.text("passage_id IS NULL"),
    )

    op.create_table(
        "literacy_assessments",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("child_id", sa.BigInteger(), nullable=False),
        sa.Column("passage_id", sa.Uuid(), nullable=False),
        sa.Column("grade_level", sa.Integer(), nullable=False),
        sa.Column("reading_time_seconds", sa.Integer(), nullable=False),
        sa.Column("raw_wpm", sa.Numeric(6, 2), nullable=False),
        sa.Column("effective_wpm", sa.Numeric(6, 2), nullable=False),
        sa.Column("answers", postgresql.JSONB(), nullable=False),
        sa.Column("score_vocabulary", sa.Integer(), nullable=False),
        sa.Column("score_factual", sa.Integer(), nullable=False),
        sa.Column("score_inferential", sa.Integer(), nullable=False),
        sa.Column("score_critical", sa.Integer(), nullable=False),
        sa.Column("score_fluency", sa.Integer(), nullable=True),  # 유창성 미산정 허용
        sa.Column("total_bli_score", sa.Integer(), nullable=False),
        sa.Column("bli_tier", sa.Text(), nullable=False),
        sa.Column("weakest_area", sa.Text(), nullable=False),
        sa.Column("strength_area", sa.Text(), nullable=False),
        sa.Column("ai_diagnosis_summary", sa.Text(), nullable=False),
        sa.Column(
            "prescribed_keywords",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=True,
        ),
        sa.Column(
            "prescribed_isbns",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True
        ),
        sa.Column(
            "scoring_version", sa.SmallInteger(), server_default=sa.text("1"), nullable=False
        ),
        sa.Column("passage_snapshot", postgresql.JSONB(), nullable=True),  # 자체 제작 지문
        sa.Column("session_nonce", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "grade_level BETWEEN 0 AND 6", name=op.f("ck_literacy_assessments_grade_range")
        ),
        sa.CheckConstraint(
            "score_vocabulary BETWEEN 0 AND 100 AND score_factual BETWEEN 0 AND 100"
            " AND score_inferential BETWEEN 0 AND 100 AND score_critical BETWEEN 0 AND 100"
            " AND (score_fluency IS NULL OR score_fluency BETWEEN 0 AND 100)"
            " AND total_bli_score BETWEEN 0 AND 100",
            name=op.f("ck_literacy_assessments_score_range"),
        ),
        _user_fk("literacy_assessments"),
        _child_fk("literacy_assessments"),
        sa.ForeignKeyConstraint(
            ["passage_id"],
            ["kids.literacy_passages.id"],
            name="fk_literacy_assessments_passage_id_literacy_passages",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_literacy_assessments"),
        schema="kids",
    )
    op.create_index(
        "ix_kids_literacy_assessments_child_created",
        "literacy_assessments",
        ["child_id", sa.text("created_at DESC")],
        schema="kids",
    )
    for column in ("user_id", "passage_id"):
        _index("literacy_assessments", column)
    op.create_index(
        "uq_kids_literacy_assessments_session_nonce",
        "literacy_assessments",
        ["session_nonce"],
        unique=True,
        schema="kids",
        postgresql_where=sa.text("session_nonce IS NOT NULL"),
    )

    # 문항 정답률 통계. 진단이 지워져도 익명으로 남는다(assessment_id SET NULL)
    op.create_table(
        "literacy_item_responses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("session_nonce", sa.Uuid(), nullable=False),
        sa.Column("assessment_id", sa.Uuid(), nullable=True),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("passage_id", sa.Uuid(), nullable=True),
        sa.Column("grade_level", sa.SmallInteger(), nullable=False),
        sa.Column("area", sa.Text(), nullable=False),
        sa.Column("question_type", sa.Text(), server_default=sa.text("'passage'"), nullable=False),
        sa.Column("selected", sa.SmallInteger(), nullable=False),  # -1: 모르겠어요
        sa.Column("correct_answer", sa.SmallInteger(), nullable=False),
        sa.Column("is_correct", sa.Boolean(), nullable=False),
        sa.Column("unsure", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("time_spent_sec", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("total_score", sa.SmallInteger(), nullable=False),
        _now(),
        sa.CheckConstraint(
            "grade_level BETWEEN 0 AND 6", name=op.f("ck_literacy_item_responses_grade_level")
        ),
        sa.CheckConstraint(
            "selected BETWEEN -1 AND 3", name=op.f("ck_literacy_item_responses_selected")
        ),
        sa.CheckConstraint(
            "correct_answer BETWEEN 0 AND 3", name=op.f("ck_literacy_item_responses_correct_answer")
        ),
        sa.CheckConstraint(
            "total_score BETWEEN 0 AND 100", name=op.f("ck_literacy_item_responses_total_score")
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["kids.literacy_assessments.id"],
            name="fk_literacy_item_responses_assessment_id_literacy_assessments",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["kids.literacy_questions.id"],
            name="fk_literacy_item_responses_question_id_literacy_questions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["passage_id"],
            ["kids.literacy_passages.id"],
            name="fk_literacy_item_responses_passage_id_literacy_passages",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_literacy_item_responses"),
        sa.UniqueConstraint(
            "session_nonce",
            "question_id",
            name=op.f("uq_literacy_item_responses_session_nonce_question_id"),
        ),
        schema="kids",
    )
    for columns in (("question_id",), ("grade_level", "area"), ("assessment_id",), ("passage_id",)):
        _index("literacy_item_responses", *columns)

    # 낱말 문항: 세션(nonce)당 문항별 첫 답만 인정한다
    op.create_table(
        "literacy_word_answers",
        sa.Column("nonce", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("selected", sa.SmallInteger(), nullable=False),
        _now(),
        sa.CheckConstraint(
            "selected BETWEEN 0 AND 3", name=op.f("ck_literacy_word_answers_selected")
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["kids.literacy_questions.id"],
            name="fk_literacy_word_answers_question_id_literacy_questions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("nonce", "question_id", name="pk_literacy_word_answers"),
        schema="kids",
    )
    _index("literacy_word_answers", "question_id")

    # 자녀를 추가할 때 법정대리인 동의 한 행. 탈퇴 뒤 보관 여부는 쟁점 B-4(지금은 연쇄 삭제)
    op.create_table(
        "guardian_consents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("child_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column(
            "agreed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        _child_fk("guardian_consents"),
        _user_fk("guardian_consents"),
        sa.PrimaryKeyConstraint("id", name="pk_guardian_consents"),
        schema="kids",
    )
    for column in ("child_id", "user_id"):
        _index("guardian_consents", column)

    for table, grants, check in TABLES:
        op.execute(f"GRANT {grants} ON kids.{table} TO api_kids")
        if check is None:
            continue
        op.execute(f"ALTER TABLE kids.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY own_rows ON kids.{table}"
            f" USING (user_id = {APP_USER}) WITH CHECK (user_id = {APP_USER} AND {check})"
        )


def downgrade() -> None:
    # 테이블을 지우면 인덱스·권한·정책도 함께 사라진다. 역할은 0005가 남겨 둔다
    for table in (
        "guardian_consents",
        "literacy_word_answers",
        "literacy_item_responses",
        "literacy_assessments",
        "literacy_questions",
        "literacy_passages",
        "reading_goals",
        "read_books",
    ):
        op.drop_table(table, schema="kids")
