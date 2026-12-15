"""Extractor for bookok-api's 4-module architecture and layer boundaries.

Maps app/modules/{common,web,bookok,kids}/*, app/integrations/*, app/core/*,
jobs/*, and app/main.py using Python's AST (stdlib only, works across Python
3.9+ and 3.12+ revisions). Enforces module and layer boundaries via rules.yaml.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from projections import request, result

# Pure plumbing utilities under app/core that almost every file imports for
# settings/errors/CamelModel/deprecation. We still scan their *outbound* imports
# so any upward violation (core -> modules) is caught, while omitting noisy
# inbound edges to keep the architecture graph readable.
PLUMBING_CORE_MODULES = frozenset(
    {"config", "errors", "schema", "dates", "client_ip", "logging", "deprecation"}
)

# PEP 695 generic syntax (e.g. `class TTLCache[K, V]:`) appears in Python 3.12+
# files; strip type-parameter lists as a fallback when running on older Python 3.
_PEP695_HEADER = re.compile(
    r"^(\s*(?:class|def|async\s+def)\s+[A-Za-z_]\w*)\[[^\]]+\]",
    re.MULTILINE,
)


def parse_python(source: str) -> ast.AST:
    try:
        return ast.parse(source)
    except SyntaxError:
        sanitized = _PEP695_HEADER.sub(r"\1", source)
        return ast.parse(sanitized)


def is_runtime_source(rel_path: str) -> bool:
    if not rel_path.endswith(".py"):
        return False
    parts = rel_path.split("/")
    if not parts or parts[0] not in ("app", "jobs"):
        return False
    if "tests" in parts or "fixtures" in parts:
        return False
    filename = parts[-1]
    if filename.startswith("test_") or filename == "openapi_export.py":
        return False
    return True


def module_for_file(rel_path: str) -> tuple[str, str, str, str, str] | None:
    """Return (entity_id, kind, label, layer_id, canonical_path) for a runtime file."""
    parts = rel_path.split("/")
    if parts[0] == "app":
        if len(parts) == 2 and parts[1] == "main.py":
            return (
                "entrypoint:main",
                "entrypoint",
                "FastAPI app (main.py)",
                "layer:jobs",
                "app/main.py",
            )
        if len(parts) >= 5 and parts[1] == "modules":
            mod = parts[2]
            sub = parts[3]
            key = f"{mod}.{sub}"
            return (f"feature:{key}", "feature", key, "layer:modules", f"app/modules/{mod}/{sub}")
        if len(parts) == 4 and parts[1] == "modules" and parts[3] != "__init__.py":
            mod = parts[2]
            shared = parts[3][:-3]
            key = f"{mod}.{shared}"
            return (
                f"module-shared:{key}",
                "module-shared",
                key,
                "layer:modules",
                f"app/modules/{mod}/{shared}.py",
            )
        if len(parts) >= 4 and parts[1] == "integrations":
            integ = parts[2]
            return (
                f"integration:{integ}",
                "integration",
                integ,
                "layer:integrations",
                f"app/integrations/{integ}",
            )
        if len(parts) == 3 and parts[1] == "core" and parts[2] != "__init__.py":
            mod = parts[2][:-3]
            return (f"core:{mod}", "core-module", f"core.{mod}", "layer:core", f"app/core/{mod}.py")
        return None
    if parts[0] == "jobs":
        if len(parts) == 2 and parts[1] != "__init__.py":
            job = parts[1][:-3]
            return (f"job:{job}", "job", f"jobs.{job}", "layer:jobs", f"jobs/{job}.py")
        if len(parts) >= 3:
            job = parts[1]
            return (f"job:{job}", "job", f"jobs.{job}", "layer:jobs", f"jobs/{job}")
    return None


def resolve_import_targets(
    tree: ast.AST,
    rel_path: str,
    known_core_modules: set[str],
    known_features: set[str],
    known_module_shared: set[str],
    known_integrations: set[str],
    known_jobs: set[str],
) -> set[str]:
    targets: set[str] = set()
    package_parts = rel_path.split("/")[:-1]

    def map_dotted(dotted: str) -> str | None:
        parts = dotted.split(".")
        if len(parts) >= 4 and parts[0] == "app" and parts[1] == "modules":
            key = f"{parts[2]}.{parts[3]}"
            if key in known_features:
                return f"feature:{key}"
            if key in known_module_shared:
                return f"module-shared:{key}"
        if len(parts) >= 3 and parts[0] == "app" and parts[1] == "integrations":
            if parts[2] in known_integrations:
                return f"integration:{parts[2]}"
        if len(parts) >= 3 and parts[0] == "app" and parts[1] == "core":
            if parts[2] in known_core_modules:
                return f"core:{parts[2]}"
        if len(parts) >= 2 and parts[0] == "jobs":
            if parts[1] in known_jobs:
                return f"job:{parts[1]}"
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = map_dotted(alias.name)
                if target:
                    targets.add(target)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                abs_module = node.module
            elif node.level > 0:
                trim = node.level - 1
                if trim > len(package_parts):
                    continue
                base_parts = package_parts[: len(package_parts) - trim]
                abs_module = ".".join([*base_parts, node.module] if node.module else base_parts)
            else:
                continue

            if not abs_module:
                continue
            direct = map_dotted(abs_module)
            if direct:
                targets.add(direct)
            else:
                # Handle `from app.core import db, users` or `from app.modules.web import db`
                for alias in node.names:
                    combined = f"{abs_module}.{alias.name}"
                    target = map_dotted(combined)
                    if target:
                        targets.add(target)
    return targets


def main() -> None:
    root = Path(request.root)
    if not request.subject_matches("app/**/*.py"):
        result(schema="architecture/v0")
        return

    runtime_files = sorted(f for f in request.files() if is_runtime_source(f))
    if not runtime_files:
        result(schema="architecture/v0")
        return

    # First pass: discover all architectural modules in this revision.
    file_to_mod: dict[str, tuple[str, str, str, str, str]] = {}
    known_features: set[str] = set()
    known_module_shared: set[str] = set()
    known_integrations: set[str] = set()
    known_core_modules: set[str] = set()
    known_jobs: set[str] = set()

    for rel_path in runtime_files:
        info = module_for_file(rel_path)
        if not info:
            continue
        file_to_mod[rel_path] = info
        eid, kind, _label, _layer, _cpath = info
        name = eid.split(":", 1)[1]
        if kind == "feature":
            known_features.add(name)
        elif kind == "module-shared":
            known_module_shared.add(name)
        elif kind == "integration":
            known_integrations.add(name)
        elif kind == "core-module":
            known_core_modules.add(name)
        elif kind == "job":
            known_jobs.add(name)

    # Second pass: collect directed imports between discovered modules.
    edges: dict[tuple[str, str], list[str]] = {}
    for rel_path, info in file_to_mod.items():
        src_id = info[0]
        source = (root / rel_path).read_text(encoding="utf-8")
        tree = parse_python(source)
        targets = resolve_import_targets(
            tree,
            rel_path,
            known_core_modules=known_core_modules,
            known_features=known_features,
            known_module_shared=known_module_shared,
            known_integrations=known_integrations,
            known_jobs=known_jobs,
        )
        for dst_id in sorted(targets):
            if dst_id == src_id:
                continue
            # Suppress noisy inbound arrows to plumbing utilities unless it's a
            # cross-layer violation or plumbing itself imports something upward.
            if dst_id.startswith("core:") and dst_id.split(":", 1)[1] in PLUMBING_CORE_MODULES:
                continue
            edges.setdefault((src_id, dst_id), []).append(rel_path)

    # Decide which core modules to include as entities: all non-plumbing core
    # modules, plus any plumbing module that has an outbound non-plumbing edge.
    plumbing_with_outbound = {
        src_id
        for (src_id, _dst_id) in edges
        if src_id.startswith("core:") and src_id.split(":", 1)[1] in PLUMBING_CORE_MODULES
    }

    entities: dict[str, dict[str, Any]] = {}
    relationships: list[dict[str, Any]] = []

    seen_components: dict[str, tuple[str, str, str, str]] = {}
    for _rel_path, (eid, kind, label, layer_id, cpath) in file_to_mod.items():
        if kind == "core-module":
            mod_name = eid.split(":", 1)[1]
            if mod_name in PLUMBING_CORE_MODULES and eid not in plumbing_with_outbound:
                continue
        if eid not in seen_components:
            seen_components[eid] = (kind, label, layer_id, cpath)

    for eid, (kind, label, layer_id, cpath) in sorted(seen_components.items()):
        name = eid.split(":", 1)[1]
        data: dict[str, Any] = {
            "name": name,
            "layer": layer_id.split(":", 1)[1],
            "path": cpath,
        }
        if kind == "feature":
            mod, sub = name.split(".", 1)
            data["module"] = mod
            data["subfeature"] = sub
            data["boundary"] = (
                "kids"
                if mod == "kids"
                else "shared"
                if sub == "account"
                else "web"
                if mod == "web"
                else "adult-or-public"
            )
        elif kind == "module-shared":
            mod, shared = name.split(".", 1)
            data["module"] = mod
            data["shared"] = shared
        entities[eid] = {
            "kind": kind,
            "label": label,
            "data": data,
            "evidence": [{"kind": "file", "source": cpath}],
        }

    for (src_id, dst_id), source_files in sorted(edges.items()):
        if src_id not in entities or dst_id not in entities:
            continue
        rel_kind = (
            "mounts"
            if src_id == "entrypoint:main" and dst_id.startswith(("feature:", "module-shared:"))
            else "imports"
        )
        relationships.append(
            {
                "id": f"{rel_kind}:{src_id}->{dst_id}",
                "kind": rel_kind,
                "from": src_id,
                "to": dst_id,
                "evidence": [{"kind": "file", "source": source_files[0]}],
            }
        )

    result(schema="architecture/v0", entities=entities, relationships=relationships)


if __name__ == "__main__":
    main()
