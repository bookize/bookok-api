import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "post_review", Path(__file__).parents[1] / ".github/scripts/post_review.py"
)
assert _spec and _spec.loader
post_review = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(post_review)

DIFF = """\
diff --git a/a.c b/a.c
--- a/a.c
+++ b/a.c
@@ -1,2 +1,3 @@
 int x;
+++counter;
-old
 y
diff --git a/gone.txt b/gone.txt
--- a/gone.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
diff --git a/my file.txt b/my file.txt
--- a/my file.txt\t
+++ b/my file.txt\t
@@ -0,0 +1 @@
+hi
diff --git "a/\\355\\225\\234.py" "b/\\355\\225\\234.py"
--- /dev/null
+++ "b/\\355\\225\\234.py"
@@ -0,0 +1 @@
+x = 1
"""


def test_parse_valid_right_lines() -> None:
    assert post_review.parse_valid_right_lines(DIFF) == {
        ("a.c", 1),
        ("a.c", 2),  # 내용이 "++"로 시작하는 추가 라인
        ("a.c", 3),
        ("my file.txt", 1),  # 공백 경로 뒤 탭
        ("한.py", 1),  # git C 스타일 인용 경로
    }
