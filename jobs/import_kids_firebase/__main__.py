"""`uv run python -m jobs.import_kids_firebase --source <복원 DB URL> [...]` (run.py 참고)."""

import argparse
import asyncio
import sys

from jobs.import_kids_firebase.run import main

parser = argparse.ArgumentParser(description="키즈 Supabase 회원 → Firebase 가져오기(#53)")
parser.add_argument("--source", required=True, help="키즈 백업을 복원한 DB 접속 문자열")
parser.add_argument("--apply", action="store_true", help="Firebase에 넣는다(없으면 시험 실행)")
target = parser.add_mutually_exclusive_group()
target.add_argument("--tenant", help="리허설용 Identity Platform 테넌트 id")
target.add_argument("--production", action="store_true", help="운영 프로젝트(테넌트 없음)에 넣는다")
args = parser.parse_args()
sys.exit(asyncio.run(main(args.source, args.apply, args.tenant, args.production)))
