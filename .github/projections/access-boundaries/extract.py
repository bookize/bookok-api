"""Extractor for bookok-api's API Access & Isolation Matrix.

Maps every active /api/v1 FastAPI route across app/modules/**/router.py to its
client boundary (kids / account / web / adult / public), authentication dependency,
Firebase App Check gate, rate limiter, PostgreSQL transaction role/RLS mode
(including Neon WebBase without role switch), and external upstreams.

Pure AST extraction (stdlib only, works across Python 3.9+ and 3.12+ commits).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from projections import request, result

_PEP695_HEADER = re.compile(
    r"^(\s*(?:class|def|async\s+def)\s+[A-Za-z_]\w*)\[[^\]]+\]",
    re.MULTILINE,
)

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})


def parse_python(source: str) -> ast.AST:
    try:
        return ast.parse(source)
    except SyntaxError:
        return ast.parse(_PEP695_HEADER.sub(r"\1", source))


def const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def const_bool(node: ast.AST | None) -> bool | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def const_num(node: ast.AST | None) -> int | float | None:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    return None


def join_path(prefix: str, suffix: str) -> str:
    if not suffix:
        return prefix or "/"
    if prefix.endswith("/") and suffix.startswith("/"):
        return prefix[:-1] + suffix
    if not prefix.endswith("/") and not suffix.startswith("/"):
        return f"{prefix}/{suffix}"
    return prefix + suffix


def extract_feature_db_and_upstreams(
    root: Path, feature_files: list[str], module_name: str
) -> tuple[str, list[str]]:
    """Inspect a subfeature's non-test Python files for DB role and external upstreams."""
    roles: set[str] = set()
    upstreams: set[str] = set()

    for rel_path in feature_files:
        source = (root / rel_path).read_text(encoding="utf-8")
        tree = parse_python(source)

        uses_web_db = module_name == "web"
        web_db_aliases: set[str] = set()

        for node in ast.walk(tree):
            # External integrations and web db module imported by this subfeature
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    if len(parts) >= 3 and parts[0] == "app" and parts[1] == "integrations":
                        upstreams.add(parts[2])
                    elif alias.name == "app.modules.web.db":
                        uses_web_db = True
                        web_db_aliases.add(alias.asname or "db")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                parts = node.module.split(".")
                if len(parts) >= 3 and parts[0] == "app" and parts[1] == "integrations":
                    upstreams.add(parts[2])
                elif node.module == "app.integrations":
                    for alias in node.names:
                        upstreams.add(alias.name)
                elif node.module == "app.modules.web":
                    for alias in node.names:
                        if alias.name == "db":
                            uses_web_db = True
                            web_db_aliases.add(alias.asname or "db")
                elif node.module == "app.modules.web.db":
                    uses_web_db = True

            # DB transaction calls
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id == "kids_transaction":
                    roles.add("supabase:authenticated (transitional)")
                    upstreams.add("supabase")
                elif isinstance(fn, ast.Attribute) and fn.attr == "transaction":
                    receiver_name = fn.value.id if isinstance(fn.value, ast.Name) else ""
                    # 키즈 Cloud SQL 트랜잭션(kids/store.py)은 항상 api_kids와 회원 id(RLS)
                    if module_name == "kids" and receiver_name == "store":
                        roles.add("api_kids + RLS")
                        continue
                    if uses_web_db and (
                        receiver_name in web_db_aliases
                        or (
                            receiver_name in ("web_db", "db")
                            and not node.args
                            and not node.keywords
                        )
                    ):
                        roles.add("web-neon (no role switch)")
                        continue

                    # db.transaction(role="api_core", user_id=...) or positional args
                    role_name = "api_core"
                    has_user_id = False
                    if node.args:
                        first_str = const_str(node.args[0])
                        if first_str:
                            role_name = first_str
                        if len(node.args) >= 2:
                            has_user_id = True
                    for kw in node.keywords:
                        if kw.arg == "role" and (r := const_str(kw.value)):
                            role_name = r
                        if kw.arg == "user_id":
                            if not (isinstance(kw.value, ast.Constant) and kw.value.value is None):
                                has_user_id = True
                    roles.add(f"{role_name} + RLS" if has_user_id else role_name)

    if not roles:
        db_role = "none"
    else:
        # Prefer RLS-scoped role label if present alongside plain role
        rls_roles = sorted(r for r in roles if "RLS" in r or "supabase" in r)
        db_role = ", ".join(rls_roles) if rls_roles else ", ".join(sorted(roles))

    return db_role, sorted(upstreams)


def describe_dep_expr(
    expr: ast.AST,
    var_defs: dict[str, str],
    const_nums: dict[str, int | float],
) -> tuple[str | None, str | None]:
    """Inspect a Depends(...) or variable reference; return (app_check, rate_limit)."""
    if isinstance(expr, ast.Name) and expr.id in var_defs:
        tag = var_defs[expr.id]
        if tag.startswith("app_check:"):
            return (tag.split(":", 1)[1], None)
        if tag.startswith("rate_limit:"):
            return (None, tag.split(":", 1)[1])

    if isinstance(expr, ast.Call):
        fn_name = (
            expr.func.id
            if isinstance(expr.func, ast.Name)
            else expr.func.attr
            if isinstance(expr.func, ast.Attribute)
            else ""
        )
        if fn_name == "Depends" and expr.args:
            inner = expr.args[0]
            if isinstance(inner, ast.Name):
                if "app" in inner.id.lower() and "kids" in inner.id.lower():
                    return ("kids, web", None)
                if "rate_limit" in inner.id.lower():
                    rpm = const_nums.get("RATE_LIMIT_PER_MINUTE")
                    if rpm is not None:
                        return (None, f"ip ({int(rpm)}/min)")
                    return (None, "ip")
            if isinstance(inner, ast.Call):
                inner_name = (
                    inner.func.id
                    if isinstance(inner.func, ast.Name)
                    else inner.func.attr
                    if isinstance(inner.func, ast.Attribute)
                    else ""
                )
                if inner_name == "user_rate_limit":
                    limit = const_num(inner.args[1]) if len(inner.args) >= 2 else None
                    window = const_num(inner.args[2]) if len(inner.args) >= 3 else None
                    if limit is not None and window == 60:
                        return (None, f"user ({int(limit)}/min)")
                    if limit is not None and window == 3600:
                        return (None, f"user ({int(limit)}/hr)")
                    if limit is not None and window == 86400:
                        return (None, f"user ({int(limit)}/day)")
                    if limit is not None and window is not None:
                        return (None, f"user ({int(limit)}/{int(window)}s)")
                    if limit is not None:
                        return (None, f"user ({int(limit)})")
                    return (None, "user")
    return (None, None)


def extract_auth_from_func(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    all_args = list(fn.args.posonlyargs) + list(fn.args.args) + list(fn.args.kwonlyargs)
    for arg in all_args:
        ann = arg.annotation
        if isinstance(ann, ast.Name):
            if ann.id in ("CurrentUser", "CurrentUserIncludingDeleted"):
                return ann.id
        elif isinstance(ann, ast.Attribute):
            if ann.attr in ("CurrentUser", "CurrentUserIncludingDeleted"):
                return ann.attr
        elif isinstance(ann, ast.Subscript):
            # Annotated[AuthUser, Depends(get_current_user)]
            for sub in ast.walk(ann):
                if isinstance(sub, ast.Name) and sub.id in (
                    "CurrentUser",
                    "CurrentUserIncludingDeleted",
                    "get_current_user",
                ):
                    return "CurrentUser" if sub.id == "get_current_user" else sub.id
    return "public"


def func_uses_quota(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Attribute) and node.attr == "acquire":
            if isinstance(node.value, ast.Name) and "quota" in node.value.id.lower():
                return True
    return False


def boundary_for_route(full_path: str, auth: str, module_name: str = "") -> str:
    if full_path.startswith("/api/v1/kids") or full_path.startswith("/api/kids"):
        return "kids"
    if (
        full_path in ("/api/v1/me", "/api/me")
        or full_path.startswith("/api/v1/me/")
        or full_path.startswith("/api/me/")
    ):
        return "account"
    if module_name == "web":
        return "web"
    if auth != "public":
        return "adult"
    return "public"


def _is_api_router_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
    return name == "APIRouter"


def _is_legacy_router_call(name: str, call: ast.Call) -> bool:
    if name == "legacy_router":
        return True
    for kw in call.keywords:
        if kw.arg == "include_in_schema" and const_bool(kw.value) is False:
            return True
    return False


def parse_module_router(
    source: str,
) -> dict[str, tuple[str, str | None, str | None, str]]:
    """Inspect app/modules/<module>/router.py for v1_router prefix, deps, and included subrouters.

    Returns mapping: subfeature -> (module_prefix, module_app_check, module_rate_limit, router_var).
    """
    tree = parse_python(source)
    alias_to_subrouter: dict[str, tuple[str, str]] = {}
    const_nums: dict[str, int | float] = {}
    var_defs: dict[str, str] = {}
    v1_prefix = ""
    v1_app_check: str | None = None
    v1_rate_limit: str | None = None
    included: dict[str, tuple[str, str | None, str | None, str]] = {}

    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.level == 1 and stmt.module:
            parts = stmt.module.split(".")
            if len(parts) == 2 and parts[1] == "router":
                subfeature = parts[0]
                for alias in stmt.names:
                    local_name = alias.asname or alias.name
                    alias_to_subrouter[local_name] = (subfeature, alias.name)
        elif (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            name = stmt.targets[0].id
            num = const_num(stmt.value)
            if num is not None:
                const_nums[name] = num
                continue
            ac, rl = describe_dep_expr(stmt.value, var_defs, const_nums)
            if ac:
                var_defs[name] = f"app_check:{ac}"
            elif rl:
                var_defs[name] = f"rate_limit:{rl}"

            if (
                name == "v1_router"
                and _is_api_router_call(stmt.value)
                and isinstance(stmt.value, ast.Call)
            ):
                for kw in stmt.value.keywords:
                    if kw.arg == "prefix" and (p := const_str(kw.value)) is not None:
                        v1_prefix = p
                    elif kw.arg == "dependencies" and isinstance(kw.value, (ast.List, ast.Tuple)):
                        for dep in kw.value.elts:
                            ac2, rl2 = describe_dep_expr(dep, var_defs, const_nums)
                            if ac2:
                                v1_app_check = ac2
                            if rl2:
                                v1_rate_limit = rl2
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "v1_router"
                and call.func.attr == "include_router"
                and call.args
                and isinstance(call.args[0], ast.Name)
            ):
                target = alias_to_subrouter.get(call.args[0].id)
                if target is not None:
                    subfeature, router_var = target
                    included[subfeature] = (v1_prefix, v1_app_check, v1_rate_limit, router_var)

    return included


def parse_router_file(
    rel_path: str,
    source: str,
    module_name: str,
    feature: str,
    db_role: str,
    upstreams: list[str],
    module_prefix: str = "",
    module_app_check: str | None = None,
    module_rate_limit: str | None = None,
    target_router_var: str | None = None,
) -> list[dict[str, Any]]:
    tree = parse_python(source)

    const_nums: dict[str, int | float] = {}
    var_defs: dict[str, str] = {}
    router_configs: dict[str, tuple[str, str | None, str | None]] = {}
    legacy_routers: set[str] = {"legacy_router"}

    # Pass 1: collect constants, dependency variables, and APIRouter(...) configs
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            name = stmt.targets[0].id
            num = const_num(stmt.value)
            if num is not None:
                const_nums[name] = num
                continue
            ac, rl = describe_dep_expr(stmt.value, var_defs, const_nums)
            if ac:
                var_defs[name] = f"app_check:{ac}"
            elif rl:
                var_defs[name] = f"rate_limit:{rl}"

            if _is_api_router_call(stmt.value) and isinstance(stmt.value, ast.Call):
                if _is_legacy_router_call(name, stmt.value):
                    legacy_routers.add(name)
                    continue
                sub_prefix = ""
                sub_app_check: str | None = None
                sub_rate_limit: str | None = None
                for kw in stmt.value.keywords:
                    if kw.arg == "prefix" and (p := const_str(kw.value)) is not None:
                        sub_prefix = p
                    elif kw.arg == "dependencies" and isinstance(kw.value, (ast.List, ast.Tuple)):
                        for dep in kw.value.elts:
                            ac2, rl2 = describe_dep_expr(dep, var_defs, const_nums)
                            if ac2:
                                sub_app_check = ac2
                            if rl2:
                                sub_rate_limit = rl2
                router_configs[name] = (sub_prefix, sub_app_check, sub_rate_limit)

    if target_router_var and target_router_var in router_configs:
        active_router = target_router_var
    elif "v1_router" in router_configs:
        active_router = "v1_router"
    elif "router" in router_configs:
        active_router = "router"
    elif router_configs:
        active_router = next(iter(router_configs))
    else:
        return []

    if active_router in legacy_routers:
        return []

    sub_prefix, sub_app_check, sub_rate_limit = router_configs[active_router]
    router_prefix = join_path(module_prefix, sub_prefix) if module_prefix else sub_prefix
    router_app_check = sub_app_check or module_app_check
    router_rate_limit = sub_rate_limit or module_rate_limit

    # Map function definitions by name so add_api_route(...) can inspect them too
    funcs_by_name: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs_by_name[stmt.name] = stmt

    routes: list[dict[str, Any]] = []

    def build_route(
        method: str,
        subpath: str,
        fn: ast.FunctionDef | ast.AsyncFunctionDef,
        dep_nodes: list[ast.AST],
        summary: str | None,
    ) -> dict[str, Any]:
        full_path = join_path(router_prefix, subpath)
        auth = extract_auth_from_func(fn)
        app_check = router_app_check or "none"
        rate_limit = router_rate_limit or "none"

        for dep in dep_nodes:
            ac, rl = describe_dep_expr(dep, var_defs, const_nums)
            if ac:
                app_check = ac
            if rl:
                rate_limit = rl

        if rate_limit == "none" and func_uses_quota(fn):
            rate_limit = "quota (ip + session)"

        boundary = boundary_for_route(full_path, auth, module_name)
        data: dict[str, Any] = {
            "method": method,
            "path": full_path,
            "module": module_name,
            "feature": feature,
            "boundary": boundary,
            "auth": auth,
            "appCheck": app_check,
            "rateLimit": rate_limit,
            "dbRole": db_role,
            "upstreams": upstreams,
            "handler": fn.name,
        }
        if summary:
            data["summary"] = summary

        return {
            "id": f"route:{method} {full_path}",
            "kind": "route",
            "label": f"{method} {full_path}",
            "data": data,
            "evidence": [{"kind": "file", "source": rel_path}],
        }

    # Pass 2: decorated handlers (@v1_router.get, @router.post, ...)
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in stmt.decorator_list:
                if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                    continue
                if not (
                    isinstance(dec.func.value, ast.Name) and dec.func.value.id == active_router
                ):
                    continue
                attr = dec.func.attr.lower()
                if attr not in HTTP_METHODS:
                    continue
                subpath = const_str(dec.args[0]) if dec.args else ""
                if subpath is None:
                    continue
                dep_nodes: list[ast.AST] = []
                summary = None
                for kw in dec.keywords:
                    if kw.arg == "dependencies" and isinstance(kw.value, (ast.List, ast.Tuple)):
                        dep_nodes.extend(kw.value.elts)
                    elif kw.arg == "summary":
                        summary = const_str(kw.value)
                routes.append(build_route(attr.upper(), subpath, stmt, dep_nodes, summary))

        # Pass 3: imperative v1_router.add_api_route("/clicks", ...)
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == active_router
                and call.func.attr == "add_api_route"
                and len(call.args) >= 2
            ):
                subpath = const_str(call.args[0])
                fn_node = (
                    funcs_by_name.get(call.args[1].id)
                    if isinstance(call.args[1], ast.Name)
                    else None
                )
                if subpath is None or fn_node is None:
                    continue
                methods: list[str] = ["GET"]
                dep_nodes = []
                summary = None
                for kw in call.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                        parsed = [s.upper() for e in kw.value.elts if (s := const_str(e))]
                        if parsed:
                            methods = parsed
                    elif kw.arg == "dependencies" and isinstance(kw.value, (ast.List, ast.Tuple)):
                        dep_nodes.extend(kw.value.elts)
                    elif kw.arg == "summary":
                        summary = const_str(kw.value)
                for m in methods:
                    routes.append(build_route(m, subpath, fn_node, dep_nodes, summary))

    return routes


def main() -> None:
    root = Path(request.root)
    if not request.subject_matches("app/modules/**/router.py"):
        result(schema="graph/v0")
        return

    all_files = request.files()
    files_by_subfeature: dict[tuple[str, str], list[str]] = {}
    routers_by_subfeature: dict[tuple[str, str], str] = {}
    module_routers: dict[str, str] = {}

    for rel_path in sorted(all_files):
        if not rel_path.endswith(".py"):
            continue
        parts = rel_path.split("/")
        if len(parts) < 4 or parts[0] != "app" or parts[1] != "modules":
            continue
        if "tests" in parts or parts[-1].startswith("test_"):
            continue
        mod = parts[2]
        if len(parts) == 4 and parts[3] == "router.py":
            module_routers[mod] = rel_path
        elif len(parts) >= 5:
            sub = parts[3]
            files_by_subfeature.setdefault((mod, sub), []).append(rel_path)
            if len(parts) == 5 and parts[4] == "router.py":
                routers_by_subfeature[(mod, sub)] = rel_path

    module_router_info: dict[str, dict[str, tuple[str, str | None, str | None, str]]] = {}
    for mod, mrouter_path in sorted(module_routers.items()):
        msource = (root / mrouter_path).read_text(encoding="utf-8")
        module_router_info[mod] = parse_module_router(msource)

    entities: dict[str, dict[str, Any]] = {}
    relationships: list[dict[str, Any]] = []

    def ensure_node(node_id: str, kind: str, label: str, data: dict[str, Any]) -> None:
        if node_id not in entities:
            entities[node_id] = {"kind": kind, "label": label, "data": data}

    auth_labels = {
        "CurrentUser": "CurrentUser",
        "CurrentUserIncludingDeleted": "CurrentUser (incl. deleted)",
        "public": "public (anonymous)",
    }

    for (mod, sub), router_path in sorted(routers_by_subfeature.items()):
        db_role, upstreams = extract_feature_db_and_upstreams(
            root, files_by_subfeature.get((mod, sub), []), mod
        )
        mod_prefix, mod_ac, mod_rl, target_var = module_router_info.get(mod, {}).get(
            sub, ("", None, None, "v1_router")
        )
        source = (root / router_path).read_text(encoding="utf-8")
        for route_entity in parse_router_file(
            router_path,
            source,
            mod,
            sub,
            db_role,
            upstreams,
            module_prefix=mod_prefix,
            module_app_check=mod_ac,
            module_rate_limit=mod_rl,
            target_router_var=target_var,
        ):
            eid = route_entity.pop("id")
            entities[eid] = route_entity
            data = route_entity["data"]

            auth = data["auth"]
            auth_id = f"auth:{auth}"
            ensure_node(auth_id, "auth", auth_labels.get(auth, auth), {"name": auth})
            relationships.append(
                {
                    "id": f"requires:{eid}->{auth_id}",
                    "kind": "requires",
                    "from": eid,
                    "to": auth_id,
                }
            )

            app_check = data["appCheck"]
            if app_check != "none":
                ac_id = f"app-check:{app_check}"
                ensure_node(ac_id, "app-check", f"App Check ({app_check})", {"apps": app_check})
                relationships.append(
                    {
                        "id": f"app-check:{eid}->{ac_id}",
                        "kind": "app-check",
                        "from": eid,
                        "to": ac_id,
                    }
                )

            rate_limit = data["rateLimit"]
            if rate_limit != "none":
                rl_id = f"rate-limit:{rate_limit}"
                ensure_node(rl_id, "rate-limit", rate_limit, {"policy": rate_limit})
                relationships.append(
                    {
                        "id": f"rate-limit:{eid}->{rl_id}",
                        "kind": "rate-limit",
                        "from": eid,
                        "to": rl_id,
                    }
                )

            if db_role != "none":
                db_id = f"db-role:{db_role}"
                ensure_node(db_id, "db-role", db_role, {"role": db_role})
                relationships.append(
                    {
                        "id": f"db-role:{eid}->{db_id}",
                        "kind": "db-role",
                        "from": eid,
                        "to": db_id,
                    }
                )

            for upstream in upstreams:
                up_id = f"upstream:{upstream}"
                ensure_node(up_id, "upstream", upstream, {"name": upstream})
                relationships.append(
                    {
                        "id": f"calls:{eid}->{up_id}",
                        "kind": "calls",
                        "from": eid,
                        "to": up_id,
                    }
                )

    result(schema="graph/v0", entities=entities, relationships=relationships)


if __name__ == "__main__":
    main()
