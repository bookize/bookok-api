"""Extractor for bookok-api's SQLAlchemy 2 ORM schema, cross-schema FKs, and Alembic RLS/roles.

Parses ORM models under app/ (both shared Cloud SQL `Base` and Neon `WebBase`)
and Alembic migrations under migrations/versions/ using pure AST inspection
(stdlib only, no DB connection or virtualenv required).
Emits Projections' database/v0 schema so the built-in ERD renderer draws tables,
columns, and foreign-key relationships alongside Postgres database/schema/RLS/role facts.
"""

from __future__ import annotations

import ast
import re
from contextlib import suppress
from pathlib import Path
from typing import Any

from projections import request, result

_PEP695_HEADER = re.compile(
    r"^(\s*(?:class|def|async\s+def)\s+[A-Za-z_]\w*)\[[^\]]+\]",
    re.MULTILINE,
)


def parse_python(source: str) -> ast.AST:
    try:
        return ast.parse(source)
    except SyntaxError:
        return ast.parse(_PEP695_HEADER.sub(r"\1", source))


def is_model_candidate(rel_path: str) -> bool:
    if not rel_path.endswith(".py"):
        return False
    parts = rel_path.split("/")
    if not parts or parts[0] != "app":
        return False
    if "tests" in parts or parts[-1].startswith("test_"):
        return False
    return parts[1] == "core" or parts[-1] == "models.py"


def const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def const_bool(node: ast.AST | None) -> bool | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def base_database_for_class(cls: ast.ClassDef) -> str | None:
    """Return the database target for an ORM model class ('web-neon' or 'shared-cloudsql')."""
    for base in cls.bases:
        name = (
            base.id
            if isinstance(base, ast.Name)
            else base.attr
            if isinstance(base, ast.Attribute)
            else None
        )
        if name == "WebBase":
            return "web-neon"
        if name == "Base":
            return "shared-cloudsql"
    return None


def is_base_subclass(cls: ast.ClassDef) -> bool:
    return base_database_for_class(cls) is not None


def extract_schema_from_table_args(node: ast.AST) -> str:
    if isinstance(node, ast.Dict):
        for idx, k in enumerate(node.keys):
            if const_str(k) == "schema":
                val = const_str(node.values[idx])
                if val:
                    return val
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            if isinstance(elt, ast.Dict):
                found = extract_schema_from_table_args(elt)
                if found != "public":
                    return found
    return "public"


def extract_table_fks(node: ast.AST) -> list[dict[str, Any]]:
    """Extract table-level ForeignKeyConstraint(...) calls from __table_args__."""
    fks: list[dict[str, Any]] = []
    if not isinstance(node, (ast.Tuple, ast.List)):
        return fks
    for elt in node.elts:
        if not isinstance(elt, ast.Call):
            continue
        func_name = (
            elt.func.id
            if isinstance(elt.func, ast.Name)
            else elt.func.attr
            if isinstance(elt.func, ast.Attribute)
            else ""
        )
        if func_name != "ForeignKeyConstraint" or len(elt.args) < 2:
            continue
        src_cols = [c for c in _str_list(elt.args[0]) if c]
        dst_refs = [c for c in _str_list(elt.args[1]) if c]
        if not src_cols or len(src_cols) != len(dst_refs):
            continue
        on_delete = None
        for kw in elt.keywords:
            if kw.arg == "ondelete":
                on_delete = const_str(kw.value)
        target_tables = {_split_fk_ref(ref)[0] for ref in dst_refs}
        if len(target_tables) != 1:
            continue
        target_schema, target_table = next(iter(target_tables))
        principal_cols = [_split_fk_ref(ref)[1] for ref in dst_refs]
        fks.append(
            {
                "columns": src_cols,
                "targetSchema": target_schema,
                "targetTable": target_table,
                "principalColumns": principal_cols,
                "onDelete": on_delete,
            }
        )
    return fks


def _str_list(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple)):
        return [s for elt in node.elts if (s := const_str(elt)) is not None]
    return []


def _split_fk_ref(ref: str) -> tuple[tuple[str, str], str]:
    parts = ref.split(".")
    if len(parts) == 3:
        return ((parts[0], parts[1]), parts[2])
    if len(parts) == 2:
        return (("public", parts[0]), parts[1])
    return (("public", ref), "id")


def annotation_allows_none(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    # Unwrap Mapped[...]
    if isinstance(ann, ast.Subscript):
        base = ann.value
        if (isinstance(base, ast.Name) and base.id == "Mapped") or (
            isinstance(base, ast.Attribute) and base.attr == "Mapped"
        ):
            ann = ann.slice
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return annotation_allows_none(ann.left) or annotation_allows_none(ann.right)
    if isinstance(ann, ast.Constant) and ann.value is None:
        return True
    if (
        isinstance(ann, ast.Subscript)
        and isinstance(ann.value, ast.Name)
        and ann.value.id == "Optional"
    ):
        return True
    return False


def describe_sql_type(arg: ast.AST | None) -> tuple[str, bool]:
    """Return (type_label, is_list) from the first SQLAlchemy type argument."""
    if arg is None:
        return ("unknown", False)
    if isinstance(arg, ast.Name):
        if arg.id == "TextArray":
            return ("text", True)
        if arg.id == "JsonB":
            return ("jsonb", False)
        return (arg.id.lower(), False)
    if isinstance(arg, ast.Attribute):
        return (arg.attr.lower(), False)
    if isinstance(arg, ast.Call):
        # Handle BigInteger().with_variant(Integer(), "sqlite")
        if isinstance(arg.func, ast.Attribute) and arg.func.attr == "with_variant":
            return describe_sql_type(arg.func.value)
        name = (
            arg.func.id
            if isinstance(arg.func, ast.Name)
            else arg.func.attr
            if isinstance(arg.func, ast.Attribute)
            else "unknown"
        )
        if name == "ARRAY":
            inner, _ = describe_sql_type(arg.args[0] if arg.args else None)
            return (inner, True)
        if name == "DateTime":
            tz = any(kw.arg == "timezone" and const_bool(kw.value) is True for kw in arg.keywords)
            return ("timestamptz" if tz else "timestamp", False)
        if name == "Numeric" and len(arg.args) >= 2:
            p = arg.args[0].value if isinstance(arg.args[0], ast.Constant) else None
            s = arg.args[1].value if isinstance(arg.args[1], ast.Constant) else None
            if p is not None and s is not None:
                return (f"numeric({p},{s})", False)
        return (name.lower(), False)
    return ("unknown", False)


def parse_column_fk(arg: ast.AST) -> dict[str, Any] | None:
    if not isinstance(arg, ast.Call):
        return None
    name = (
        arg.func.id
        if isinstance(arg.func, ast.Name)
        else arg.func.attr
        if isinstance(arg.func, ast.Attribute)
        else ""
    )
    if name != "ForeignKey" or not arg.args:
        return None
    ref = const_str(arg.args[0])
    if not ref:
        return None
    (target_schema, target_table), principal_col = _split_fk_ref(ref)
    on_delete = None
    for kw in arg.keywords:
        if kw.arg == "ondelete":
            on_delete = const_str(kw.value)
    return {
        "targetSchema": target_schema,
        "targetTable": target_table,
        "principalColumn": principal_col,
        "onDelete": on_delete,
    }


def tables_from_module(tree: ast.Module) -> list[tuple[str, bool]]:
    """Names in a module-level `TABLES`, each with whether its tuple ends in None (no RLS)."""
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id == "TABLES"
            and isinstance(stmt.value, (ast.Tuple, ast.List))
        ):
            tables: list[tuple[str, bool]] = []
            for elt in stmt.value.elts:
                if (name := const_str(elt)) is not None:
                    tables.append((name, False))
                elif (
                    isinstance(elt, (ast.Tuple, ast.List))
                    and elt.elts
                    and (name := const_str(elt.elts[0])) is not None
                ):
                    last = elt.elts[-1]
                    without_rls = isinstance(last, ast.Constant) and last.value is None
                    tables.append((name, without_rls))
            return tables
    return []


def extract_migrations_security(
    root: Path, migration_files: list[str]
) -> tuple[set[str], dict[str, set[str]], dict[str, set[str]]]:
    """Scan Alembic migrations for RLS enablement, policies, and role GRANTs.

    Returns (rls_tables, policies_by_table, roles_by_table) keyed by 'schema.table'.
    """
    rls_tables: set[str] = set()
    policies: dict[str, set[str]] = {}
    roles: dict[str, set[str]] = {}

    rls_re = re.compile(
        r"ALTER\s+TABLE\s+(?:(?P<schema>\w+)\.)?(?P<table>\w+)\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY",
        re.IGNORECASE,
    )
    policy_re = re.compile(
        r"CREATE\s+POLICY\s+(?P<policy>\w+)\s+ON\s+(?:(?P<schema>\w+)\.)?(?P<table>\w+)",
        re.IGNORECASE,
    )
    grant_re = re.compile(
        r"GRANT\s+[A-Z,\s]+\s+ON\s+(?:TABLE\s+)?(?:(?P<schema>\w+)\.)?(?P<table>\w+)\s+TO\s+(?P<roles>[\w,\s]+)",
        re.IGNORECASE,
    )

    def normalize_table(schema: str | None, table: str) -> str:
        return f"{schema or 'public'}.{table}"

    def scan_sql(sql: str) -> None:
        for m in rls_re.finditer(sql):
            rls_tables.add(normalize_table(m.group("schema"), m.group("table")))
        for m in policy_re.finditer(sql):
            key = normalize_table(m.group("schema"), m.group("table"))
            policies.setdefault(key, set()).add(m.group("policy"))
        for m in grant_re.finditer(sql):
            if m.group("table").upper() in ("SCHEMA", "SEQUENCE"):
                continue
            key = normalize_table(m.group("schema"), m.group("table"))
            for r in m.group("roles").split(","):
                role = r.strip()
                if role:
                    roles.setdefault(key, set()).add(role)

    for rel_path in sorted(migration_files):
        source = (root / rel_path).read_text(encoding="utf-8")
        tree = parse_python(source)

        # Resolve module-level literal tuples like PUBLIC_GRANTS and TABLES
        # used in upgrade() loops (e.g. 0005 and 0007).
        module_tuples: dict[str, Any] = {}
        for stmt in tree.body:
            if (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
            ):
                with suppress(ValueError, TypeError, SyntaxError):
                    module_tuples[stmt.targets[0].id] = ast.literal_eval(stmt.value)

        if "PUBLIC_GRANTS" in module_tuples and isinstance(
            module_tuples["PUBLIC_GRANTS"], (tuple, list)
        ):
            for entry in module_tuples["PUBLIC_GRANTS"]:
                if (
                    isinstance(entry, (tuple, list))
                    and len(entry) >= 3
                    and isinstance(entry[0], str)
                ):
                    tbl = f"public.{entry[0]}"
                    if entry[1]:
                        roles.setdefault(tbl, set()).add("api_core")
                    if entry[2]:
                        roles.setdefault(tbl, set()).add("api_kids")

        # Inspect upgrade() only (ignore downgrade() which drops policies/revokes grants)
        upgrade_fn = next(
            (s for s in tree.body if isinstance(s, ast.FunctionDef) and s.name == "upgrade"),
            None,
        )
        if upgrade_fn is None:
            continue

        # Expand `for table in TABLES:` loops that run ALTER TABLE / CREATE POLICY / GRANT.
        # TABLES may hold plain names (0007) or tuples whose first item is the name (0009). A tuple
        # ending in None marks a table the loop leaves without RLS (`if check is None: continue`).
        loop_tables = tables_from_module(tree)
        for node in ast.walk(upgrade_fn):
            if isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "execute"
                    and node.args
                ):
                    arg = node.args[0]
                    if (s := const_str(arg)) is not None:
                        scan_sql(s)
                    elif isinstance(arg, ast.JoinedStr):
                        # Reconstruct template replacing `{table}` when TABLES is defined
                        parts_txt: list[str] = []
                        has_table_var = False
                        for val in arg.values:
                            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                                parts_txt.append(val.value)
                            elif isinstance(val, ast.FormattedValue) and isinstance(
                                val.value, ast.Name
                            ):
                                if val.value.id == "table":
                                    has_table_var = True
                                    parts_txt.append("{table}")
                                else:
                                    parts_txt.append("EXPR")
                            else:
                                parts_txt.append("EXPR")
                        tmpl = "".join(parts_txt)
                        if has_table_var and loop_tables:
                            rls_only = bool(
                                re.search(r"ROW\s+LEVEL\s+SECURITY|CREATE\s+POLICY", tmpl, re.I)
                            )
                            for tname, without_rls in loop_tables:
                                if rls_only and without_rls:
                                    continue
                                scan_sql(tmpl.replace("{table}", tname))
                        else:
                            scan_sql(tmpl)

    return rls_tables, policies, roles


def main() -> None:
    root = Path(request.root)
    if not request.subject_matches("app/**/*.py"):
        result(schema="database/v0")
        return

    all_files = request.files()
    model_files = sorted(f for f in all_files if is_model_candidate(f))
    migration_files = sorted(
        f for f in all_files if f.startswith("migrations/versions/") and f.endswith(".py")
    )

    rls_tables, policies_by_table, roles_by_table = extract_migrations_security(
        root, migration_files
    )

    entities: dict[str, dict[str, Any]] = {}
    relationships: list[dict[str, Any]] = []
    pending_fks: list[tuple[str, str, dict[str, Any], str]] = []

    for rel_path in model_files:
        source = (root / rel_path).read_text(encoding="utf-8")
        tree = parse_python(source)
        for stmt in tree.body:
            if not isinstance(stmt, ast.ClassDef):
                continue
            db_kind = base_database_for_class(stmt)
            if db_kind is None:
                continue

            table_name: str | None = None
            schema = "public"
            table_fks: list[dict[str, Any]] = []
            for item in stmt.body:
                if (
                    isinstance(item, ast.Assign)
                    and len(item.targets) == 1
                    and isinstance(item.targets[0], ast.Name)
                ):
                    target_name = item.targets[0].id
                    if target_name == "__tablename__":
                        table_name = const_str(item.value)
                    elif target_name == "__table_args__":
                        schema = extract_schema_from_table_args(item.value)
                        table_fks.extend(extract_table_fks(item.value))

            if not table_name:
                continue

            full_name = f"{schema}.{table_name}"
            table_id = f"table:{full_name}"
            display_label = full_name if schema != "public" else table_name

            table_data: dict[str, Any] = {
                "name": table_name,
                "schema": schema,
                "database": db_kind,
                "model": stmt.name,
                "path": rel_path,
                "rlsEnabled": db_kind == "shared-cloudsql" and full_name in rls_tables,
            }
            if db_kind == "shared-cloudsql":
                if full_name in roles_by_table:
                    table_data["roles"] = sorted(roles_by_table[full_name])
                if full_name in policies_by_table:
                    table_data["rlsPolicies"] = sorted(policies_by_table[full_name])

            entities[table_id] = {
                "kind": "table",
                "label": display_label,
                "data": table_data,
                "evidence": [{"kind": "file", "source": rel_path}],
            }

            for fk in table_fks:
                pending_fks.append((table_id, full_name, fk, rel_path))

            # Parse Mapped[...] = mapped_column(...) columns
            for item in stmt.body:
                if not isinstance(item, ast.AnnAssign) or not isinstance(item.target, ast.Name):
                    continue
                if not isinstance(item.value, ast.Call):
                    continue
                fn = item.value.func
                fn_name = (
                    fn.id
                    if isinstance(fn, ast.Name)
                    else fn.attr
                    if isinstance(fn, ast.Attribute)
                    else ""
                )
                if fn_name != "mapped_column":
                    continue

                col_name = item.target.id
                col_id = f"column:{full_name}.{col_name}"
                sql_type = "unknown"
                is_list = False
                for arg in item.value.args:
                    col_fk = parse_column_fk(arg)
                    if col_fk is not None:
                        pending_fks.append(
                            (
                                table_id,
                                full_name,
                                {
                                    "columns": [col_name],
                                    "targetSchema": col_fk["targetSchema"],
                                    "targetTable": col_fk["targetTable"],
                                    "principalColumns": [col_fk["principalColumn"]],
                                    "onDelete": col_fk["onDelete"],
                                },
                                rel_path,
                            )
                        )
                    elif sql_type == "unknown":
                        sql_type, is_list = describe_sql_type(arg)

                primary_key = False
                unique = False
                nullable_kw: bool | None = None
                for kw in item.value.keywords:
                    if kw.arg == "primary_key":
                        primary_key = const_bool(kw.value) is True
                    elif kw.arg == "unique":
                        unique = const_bool(kw.value) is True
                    elif kw.arg == "nullable":
                        nullable_kw = const_bool(kw.value)

                if nullable_kw is not None:
                    nullable = nullable_kw
                elif primary_key:
                    nullable = False
                else:
                    nullable = annotation_allows_none(item.annotation)

                col_data: dict[str, Any] = {
                    "name": col_name,
                    "type": sql_type,
                    "nullable": nullable,
                    "primaryKey": primary_key,
                }
                if is_list:
                    col_data["list"] = True
                if unique:
                    col_data["unique"] = True

                entities[col_id] = {
                    "kind": "column",
                    "label": col_name,
                    "data": col_data,
                    "evidence": [{"kind": "file", "source": rel_path}],
                }
                relationships.append(
                    {
                        "id": f"contains:{table_id}->{col_id}",
                        "kind": "contains",
                        "from": table_id,
                        "to": col_id,
                    }
                )

    for src_table_id, src_full, fk, rel_path in pending_fks:
        dst_full = f"{fk['targetSchema']}.{fk['targetTable']}"
        dst_table_id = f"table:{dst_full}"
        if dst_table_id not in entities:
            continue
        cols = fk["columns"]
        pcols = fk["principalColumns"]
        fk_data: dict[str, Any] = {
            "columns": cols,
            "principalColumns": pcols,
        }
        if fk.get("onDelete"):
            fk_data["onDelete"] = fk["onDelete"]
        rel_id = f"fk:{src_full}({','.join(cols)})->{dst_full}({','.join(pcols)})"
        relationships.append(
            {
                "id": rel_id,
                "kind": "foreign-key",
                "from": src_table_id,
                "to": dst_table_id,
                "data": fk_data,
                "evidence": [{"kind": "file", "source": rel_path}],
            }
        )

    result(schema="database/v0", entities=entities, relationships=relationships)


if __name__ == "__main__":
    main()
