import ast
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Union, get_args, get_origin

from fastapi import Response
from fastapi.routing import APIRoute, iter_route_contexts

from app.core.schema import CamelModel
from app.main import app

ROOT = Path(__file__).parents[1]
APP_DIR = ROOT / "app"
MODULES_DIR = APP_DIR / "modules"
EXPECTED_MODULES = ("bookok", "common", "kids", "web")


def _resolve_relative_import(py_file: Path, level: int, module: str | None) -> str:
    package_parts = list(py_file.relative_to(ROOT).with_suffix("").parts)[:-1]
    base_parts = package_parts[: max(0, len(package_parts) - (level - 1))]
    if module:
        base_parts.extend(module.split("."))
    return ".".join(base_parts)


def _iter_imported_modules(py_file: Path) -> Iterator[tuple[int, str]]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = _resolve_relative_import(py_file, node.level, node.module)
                if node.module:
                    yield node.lineno, base
                else:
                    for alias in node.names:
                        yield node.lineno, f"{base}.{alias.name}" if base else alias.name
            elif node.module:
                for alias in node.names:
                    yield node.lineno, f"{node.module}.{alias.name}"
                yield node.lineno, node.module


def test_legacy_features_directory_is_removed() -> None:
    assert not (APP_DIR / "features").exists()
    assert not (APP_DIR / "core" / "reading_records.py").exists()


def test_no_cross_module_imports() -> None:
    violations: list[str] = []
    module_dirs = sorted(p for p in MODULES_DIR.iterdir() if p.is_dir() and p.name != "__pycache__")
    assert tuple(p.name for p in module_dirs) == EXPECTED_MODULES

    for module_dir in module_dirs:
        current_module = module_dir.name
        for py_file in sorted(module_dir.rglob("*.py")):
            rel_path = py_file.relative_to(ROOT)
            for lineno, mod in _iter_imported_modules(py_file):
                if mod.startswith("app.modules."):
                    parts = mod.split(".")
                    if len(parts) >= 3 and parts[2] != current_module:
                        violations.append(f"{rel_path}:{lineno} imports {mod}")

    assert violations == [], f"Cross-module imports found: {violations}"


def test_no_cross_subfeature_imports_within_module() -> None:
    violations: list[str] = []

    for module_dir in sorted(
        p for p in MODULES_DIR.iterdir() if p.is_dir() and p.name != "__pycache__"
    ):
        current_module = module_dir.name
        subfeatures = {
            p.name
            for p in module_dir.iterdir()
            if p.is_dir() and p.name not in {"tests", "__pycache__"}
        }
        for subfeature in sorted(subfeatures):
            subfeature_dir = module_dir / subfeature
            for py_file in sorted(subfeature_dir.rglob("*.py")):
                if "tests" in py_file.relative_to(subfeature_dir).parts:
                    continue
                rel_path = py_file.relative_to(ROOT)
                for lineno, mod in _iter_imported_modules(py_file):
                    if mod.startswith(f"app.modules.{current_module}."):
                        parts = mod.split(".")
                        if len(parts) >= 4 and parts[3] in subfeatures and parts[3] != subfeature:
                            violations.append(f"{rel_path}:{lineno} imports {mod}")

    assert violations == [], f"Cross-subfeature imports found: {violations}"


def test_dependency_direction() -> None:
    violations: list[str] = []
    rules = (
        (APP_DIR / "integrations", ("app.features", "app.modules")),
        (APP_DIR / "core", ("app.features", "app.modules", "app.integrations")),
    )

    for layer_dir, forbidden_prefixes in rules:
        if not layer_dir.exists():
            continue
        for py_file in sorted(layer_dir.rglob("*.py")):
            rel_path = py_file.relative_to(ROOT)
            for lineno, mod in _iter_imported_modules(py_file):
                if any(mod == p or mod.startswith(f"{p}.") for p in forbidden_prefixes):
                    violations.append(f"{rel_path}:{lineno} imports {mod}")

    assert violations == [], f"Dependency direction violations found: {violations}"


def test_web_module_is_isolated_from_unified_auth_and_models() -> None:
    web_dir = MODULES_DIR / "web"
    web_db_file = web_dir / "db.py"
    forbidden_prefixes = (
        "app.core.auth",
        "app.core.app_check",
        "app.core.users",
        "app.core.books",
        "app.core.categories",
        "app.integrations.apple",
        "app.integrations.firebase",
        "app.integrations.supabase",
    )
    forbidden_db_symbols = {"Base", "transaction", "get_engine", "get_sessionmaker", "*"}
    violations: list[str] = []

    for py_file in sorted(web_dir.rglob("*.py")):
        rel_path = py_file.relative_to(ROOT)
        for lineno, mod in _iter_imported_modules(py_file):
            if any(mod == p or mod.startswith(f"{p}.") for p in forbidden_prefixes):
                violations.append(f"{rel_path}:{lineno} imports {mod}")

        if py_file == web_db_file or "tests" in py_file.relative_to(web_dir).parts:
            continue

        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "app.core.db" or alias.name.startswith("app.core.db."):
                        violations.append(f"{rel_path}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                resolved = (
                    _resolve_relative_import(py_file, node.level, node.module)
                    if node.level > 0
                    else (node.module or "")
                )
                if resolved == "app.core" and any(a.name == "db" for a in node.names):
                    violations.append(f"{rel_path}:{node.lineno} imports app.core.db")
                elif resolved == "app.core.db":
                    bad = [a.name for a in node.names if a.name in forbidden_db_symbols]
                    if bad:
                        violations.append(
                            f"{rel_path}:{node.lineno} imports {bad} from app.core.db"
                        )

    assert violations == [], f"Web module isolation violations found: {violations}"


def test_non_kids_modules_do_not_access_kids() -> None:
    violations: list[str] = []

    for module_name in ("common", "web", "bookok"):
        module_dir = MODULES_DIR / module_name
        for py_file in sorted(module_dir.rglob("*.py")):
            if "tests" in py_file.relative_to(module_dir).parts:
                continue
            rel_path = py_file.relative_to(ROOT)
            for lineno, mod in _iter_imported_modules(py_file):
                if mod == "app.modules.kids" or mod.startswith("app.modules.kids."):
                    violations.append(f"{rel_path}:{lineno} imports {mod}")

            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            doc_ids = _collect_docstring_nodes(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if id(node) not in doc_ids and "kids." in node.value.lower():
                        violations.append(f"{rel_path}:{node.lineno} references kids schema")

    assert violations == [], f"Non-kids module accessed kids: {violations}"


def _collect_docstring_nodes(tree: ast.AST) -> set[int]:
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_ids.add(id(node.body[0].value))
    return doc_ids


def test_no_forbidden_book_image_url() -> None:
    violations: list[str] = []

    for py_file in sorted(APP_DIR.rglob("*.py")):
        if "tests" in py_file.relative_to(APP_DIR).parts:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        doc_ids = _collect_docstring_nodes(tree)
        rel_path = py_file.relative_to(ROOT)

        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) not in doc_ids and "bookImageURL" in node.value:
                    violations.append(f"{rel_path}:{node.lineno} string literal")
            elif isinstance(node, ast.Name) and "bookImageURL" in node.id:
                violations.append(f"{rel_path}:{node.lineno} identifier {node.id}")
            elif isinstance(node, ast.Attribute) and "bookImageURL" in node.attr:
                violations.append(f"{rel_path}:{node.lineno} attribute {node.attr}")
            elif isinstance(node, ast.arg) and "bookImageURL" in node.arg:
                violations.append(f"{rel_path}:{node.lineno} arg {node.arg}")
            elif isinstance(node, ast.keyword) and node.arg and "bookImageURL" in node.arg:
                violations.append(f"{rel_path}:{node.lineno} keyword {node.arg}")

    assert violations == [], f"Forbidden 'bookImageURL' reference found in: {violations}"


def _contains_only_camel_models(tp: object) -> bool:
    if isinstance(tp, type):
        return issubclass(tp, CamelModel)
    origin = get_origin(tp)
    if origin is Annotated:
        return _contains_only_camel_models(get_args(tp)[0])
    if origin in (Union, types.UnionType):
        non_none = [arg for arg in get_args(tp) if arg is not type(None)]
        return bool(non_none) and all(_contains_only_camel_models(arg) for arg in non_none)
    if origin in (list, set, tuple):
        args = [arg for arg in get_args(tp) if arg is not Ellipsis]
        return bool(args) and all(_contains_only_camel_models(arg) for arg in args)
    return False


def test_all_api_routes_declare_camel_response_model() -> None:
    checked = 0
    invalid: list[str] = []
    for ctx in iter_route_contexts(app.routes):
        route = ctx.route
        path = ctx.path or ""
        if not isinstance(route, APIRoute) or not path.startswith("/api/"):
            continue
        if route.status_code == 204:
            continue
        # 이미지 같은 바이너리 응답(response_class=Response)은 JSON 모델이 없다
        if route.response_class is Response:
            continue
        checked += 1
        if route.response_model is None or not _contains_only_camel_models(route.response_model):
            invalid.append(f"{sorted(route.methods or ())} {path} -> {route.response_model!r}")

    assert checked >= 48
    assert invalid == [], f"API routes must use CamelModel response_model: {invalid}"
