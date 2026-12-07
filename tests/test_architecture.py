import ast
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Union, get_args, get_origin

from fastapi.routing import APIRoute

from app.core.schema import CamelModel
from app.main import app

ROOT = Path(__file__).parents[1]
APP_DIR = ROOT / "app"
FEATURES_DIR = APP_DIR / "features"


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


def test_no_cross_feature_imports() -> None:
    violations: list[str] = []

    for feature_dir in sorted(p for p in FEATURES_DIR.iterdir() if p.is_dir()):
        current_feature = feature_dir.name
        for py_file in sorted(feature_dir.rglob("*.py")):
            rel_path = py_file.relative_to(ROOT)
            for lineno, mod in _iter_imported_modules(py_file):
                if mod.startswith("app.features."):
                    target = mod.split(".")[2]
                    if target != current_feature:
                        violations.append(f"{rel_path}:{lineno} imports {mod}")

    assert violations == [], f"Cross-feature imports found: {violations}"


def test_dependency_direction() -> None:
    violations: list[str] = []
    rules = (
        (APP_DIR / "integrations", ("app.features",)),
        (APP_DIR / "core", ("app.features", "app.integrations")),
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
    invalid = [
        f"{sorted(route.methods or ())} {route.path} -> {route.response_model!r}"
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.include_in_schema
        and (route.response_model is None or not _contains_only_camel_models(route.response_model))
    ]
    assert invalid == [], f"API routes must use CamelModel response_model: {invalid}"
