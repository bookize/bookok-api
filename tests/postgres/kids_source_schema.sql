-- 키즈 Supabase 원본의 최소 모양(#52 이관 시험용). 컬럼 이름·타입은 원본 그대로, 제약·RLS는 없다.
-- 출처: docs/superpowers/plans/kids-52/kids-ddl.sql·kids-ddl-2.sql, kidsmig/*literacy*.sql 적용 뒤 모양.
-- literacy_passages.embedding은 pgvector 없이 text로 둔다.

CREATE SCHEMA auth;

CREATE TABLE auth.users (
    id uuid PRIMARY KEY,
    email character varying(255),
    encrypted_password character varying(255),
    created_at timestamp with time zone,
    email_confirmed_at timestamp with time zone,
    last_sign_in_at timestamp with time zone,
    banned_until timestamp with time zone,
    deleted_at timestamp with time zone
);

CREATE TABLE auth.identities (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id uuid NOT NULL,
    provider text NOT NULL,
    provider_id text,
    identity_data jsonb,
    created_at timestamp with time zone
);

CREATE TABLE public.profiles (
    id uuid PRIMARY KEY,
    role text DEFAULT 'user'::text NOT NULL,
    nickname text,
    full_name text,
    birthdate date,
    phone text,
    name text,
    email text,
    is_admin boolean DEFAULT false,
    is_active boolean DEFAULT true,
    unlinked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    favorite_libraries jsonb DEFAULT '[]'::jsonb,
    eula_agreed_at timestamp with time zone
);

CREATE TABLE public.children (
    id bigint PRIMARY KEY,
    parent_id uuid,
    name text NOT NULL,
    nickname text,
    birthdate date,
    created_at timestamp with time zone DEFAULT now(),
    type text,
    gender text,
    preferred_topics text[] DEFAULT '{}'::text[]
);

CREATE TABLE public.books (
    id bigint PRIMARY KEY,
    bookid text NOT NULL,
    category text NOT NULL,
    title text NOT NULL,
    author text NOT NULL,
    imgsrc text,
    pages integer,
    genre text,
    recommendation_type text,
    description text,
    toc text,
    "pubDate" text,
    publisher text
);

CREATE TABLE public.book_scraps (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id uuid NOT NULL,
    book_id bigint,
    isbn text NOT NULL,
    title text NOT NULL,
    author text,
    imgsrc text,
    category text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE TABLE public.read_books (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id uuid NOT NULL,
    child_id bigint NOT NULL,
    book_id bigint,
    read_date timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    observation_data jsonb,
    rating integer,
    difficulty_rating text,
    reading_time_minutes integer
);

CREATE TABLE public.reading_goals (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id uuid NOT NULL,
    child_id bigint NOT NULL,
    goal_type text NOT NULL,
    target_books integer NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

CREATE TABLE public.literacy_passages (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    title text NOT NULL,
    content text NOT NULL,
    grade_level integer NOT NULL,
    genre text NOT NULL,
    interest_tags text[] DEFAULT '{}',
    word_count integer NOT NULL,
    char_count integer NOT NULL,
    source_attribution text,
    key_vocabularies jsonb DEFAULT '[]'::jsonb,
    embedding text,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now()
);

CREATE TABLE public.literacy_questions (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    passage_id uuid,
    area text NOT NULL,
    question text NOT NULL,
    options jsonb NOT NULL,
    correct_answer integer NOT NULL,
    evidence text,
    explanation text NOT NULL,
    critic_score integer DEFAULT 100,
    is_verified boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    item_order smallint NOT NULL DEFAULT 0,
    review_note text,
    question_type text NOT NULL DEFAULT 'passage',
    grade_level smallint
);

CREATE TABLE public.literacy_assessments (
    id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
    user_id uuid NOT NULL,
    child_id bigint NOT NULL,
    passage_id uuid NOT NULL,
    grade_level integer NOT NULL,
    reading_time_seconds integer NOT NULL,
    raw_wpm numeric(6, 2) NOT NULL,
    effective_wpm numeric(6, 2) NOT NULL,
    answers jsonb NOT NULL,
    score_vocabulary integer NOT NULL,
    score_factual integer NOT NULL,
    score_inferential integer NOT NULL,
    score_critical integer NOT NULL,
    score_fluency integer,
    total_bli_score integer NOT NULL,
    bli_tier text NOT NULL,
    weakest_area text NOT NULL,
    strength_area text NOT NULL,
    ai_diagnosis_summary text NOT NULL,
    prescribed_keywords text[] DEFAULT '{}',
    prescribed_books jsonb DEFAULT '[]'::jsonb,
    created_at timestamp with time zone DEFAULT now(),
    scoring_version smallint NOT NULL DEFAULT 1,
    passage_snapshot jsonb,
    session_nonce uuid
);

CREATE TABLE public.literacy_item_responses (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_nonce uuid NOT NULL,
    assessment_id uuid,
    question_id uuid NOT NULL,
    passage_id uuid,
    grade_level smallint NOT NULL,
    area text NOT NULL,
    question_type text NOT NULL DEFAULT 'passage',
    selected smallint NOT NULL,
    correct_answer smallint NOT NULL,
    is_correct boolean NOT NULL,
    unsure boolean NOT NULL DEFAULT false,
    time_spent_sec integer NOT NULL DEFAULT 0,
    total_score smallint NOT NULL,
    created_at timestamp with time zone NOT NULL DEFAULT now()
);

CREATE TABLE public.literacy_word_answers (
    nonce uuid NOT NULL,
    question_id uuid NOT NULL,
    selected smallint NOT NULL,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (nonce, question_id)
);
