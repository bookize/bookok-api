"""`uv run python -m jobs.migrate_kids --source <복원 DB URL> [--apply]` (run.py 참고)."""

import argparse
import asyncio
import sys

from jobs.migrate_kids.run import main

parser = argparse.ArgumentParser(description="키즈 Supabase 백업 → bookok-api 이관(#52)")
parser.add_argument("--source", required=True, help="키즈 백업을 복원한 DB 접속 문자열")
parser.add_argument("--apply", action="store_true", help="커밋한다(없으면 시험 실행 후 되돌림)")
args = parser.parse_args()
sys.exit(asyncio.run(main(args.source, args.apply)))
