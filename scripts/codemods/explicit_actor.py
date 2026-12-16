from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVICE = "DocumentSyncService"
RETIRED = {"capabilities", "range_policy", "structural_mode", "author"}
HELPERS = ("HOST_PERSON", "guest_actor")


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    text: str


def _line_starts(source: bytes) -> list[int]:
    starts = [0]
    for index, byte in enumerate(source):
        if byte == 10:
            starts.append(index + 1)
    return starts


def _offset(starts: list[int], line: int, col: int) -> int:
    return starts[line - 1] + col


def _is_service_ctor(node: ast.expr) -> bool:
    if isinstance(node, ast.Call):
        target = node.func
        if isinstance(target, ast.Attribute):
            target = target.value
        return isinstance(target, ast.Name) and target.id == SERVICE
    return False


def _annotated_service(node: ast.expr | None) -> bool:
    return node is not None and SERVICE in ast.unparse(node)


def service_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_service_ctor(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
                elif isinstance(target, ast.Attribute):
                    names.add(target.attr)
        elif isinstance(node, ast.arg) and _annotated_service(node.annotation):
            names.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _annotated_service(
            node.returns
        ):
            names.add(node.name)
    return names


OTHER_SERVICE_KEYWORDS = {"now_wall_ms", "connection_id"}
OTHER_RECEIVERS = ("pool", "executor", "ex.", "ex_", "cast(")


def _is_service_submit(call: ast.Call, names: set[str], uses_service: bool) -> bool:
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "submit"):
        return False
    if any(kw.arg in OTHER_SERVICE_KEYWORDS for kw in call.keywords):
        return False
    receiver = func.value
    if _is_service_ctor(receiver):
        return True
    text = ast.unparse(receiver)
    if any(marker in text for marker in OTHER_RECEIVERS) or text == "ex":
        return False
    if isinstance(receiver, ast.Name) and receiver.id in names:
        return True
    if isinstance(receiver, ast.Attribute) and receiver.attr in names:
        return True
    return uses_service and bool(call.args)


def _segment(source: bytes, starts: list[int], node: ast.expr | ast.keyword) -> str:
    assert node.end_lineno is not None and node.end_col_offset is not None
    begin = _offset(starts, node.lineno, node.col_offset)
    end = _offset(starts, node.end_lineno, node.end_col_offset)
    return source[begin:end].decode()


def _value_text(source: bytes, starts: list[int], node: ast.keyword) -> str:
    return _segment(source, starts, node.value)


def _actor_expression(
    source: bytes, starts: list[int], retired: dict[str, ast.keyword]
) -> str | None:
    capabilities = retired.get("capabilities")
    if capabilities is None:
        return "HOST_PERSON"
    caps = _value_text(source, starts, capabilities)
    if caps == "None":
        return "HOST_PERSON"
    author = retired.get("author")
    if author is None:
        return f"guest_actor({caps})"
    return f"guest_actor({caps}, {_value_text(source, starts, author)})"


def _intent(source: bytes, starts: list[int], retired: dict[str, ast.keyword]) -> str | None:
    structural = retired.get("structural_mode")
    if structural is not None and _value_text(source, starts, structural) == '"propose"':
        return '"propose"'
    policy = retired.get("range_policy")
    if policy is not None and _value_text(source, starts, policy) == '"apply"':
        return '"apply"'
    return None


def _call_edits(source: bytes, starts: list[int], call: ast.Call) -> tuple[list[Edit], bool]:
    if any(kw.arg == "actor" for kw in call.keywords):
        return [], False
    retired = {kw.arg: kw for kw in call.keywords if kw.arg in RETIRED}
    expression = _actor_expression(source, starts, retired)
    if expression is None:
        return [], False
    if "author" in retired and "capabilities" not in retired:
        print(f"review: author dropped at line {call.lineno}", file=sys.stderr)
    kept = [_segment(source, starts, arg) for arg in call.args]
    kept += [_segment(source, starts, kw) for kw in call.keywords if kw.arg not in RETIRED]
    kept.append(f"actor={expression}")
    intent = _intent(source, starts, retired)
    if intent is not None:
        kept.append(f"intent={intent}")
    assert call.func.end_lineno is not None and call.func.end_col_offset is not None
    assert call.end_lineno is not None and call.end_col_offset is not None
    opening = _offset(starts, call.func.end_lineno, call.func.end_col_offset) + 1
    closing = _offset(starts, call.end_lineno, call.end_col_offset) - 1
    return [Edit(opening, closing, ", ".join(kept))], True


def rewrite(source_text: str) -> tuple[str, int]:
    source = source_text.encode()
    tree = ast.parse(source_text)
    names = service_names(tree)
    starts = _line_starts(source)
    edits: list[Edit] = []
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_service_submit(node, names, SERVICE in source_text):
            found, changed = _call_edits(source, starts, node)
            edits.extend(found)
            count += changed
    if not count:
        return source_text, 0
    for edit in sorted(edits, key=lambda e: (e.start, e.end), reverse=True):
        source = source[: edit.start] + edit.text.encode() + source[edit.end :]
    return _with_import(source.decode()), count


def _with_import(text: str) -> str:
    tree = ast.parse(text)
    imported = {
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names = [name for name in HELPERS if name in used and name not in imported]
    if not names:
        return text
    last = max(
        (n.end_lineno or 0 for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))),
        default=0,
    )
    lines = text.split("\n")
    lines.insert(last, f"from actors import {', '.join(sorted(names))}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    targets = [Path(a) for a in argv] or sorted((ROOT / "tests").rglob("*.py"))
    total = 0
    for path in targets:
        if path.name == "actors.py":
            continue
        text = path.read_text()
        if SERVICE not in text:
            continue
        updated, count = rewrite(text)
        if count:
            path.write_text(updated)
            total += count
            print(f"{path.relative_to(ROOT)}: {count}")
    print(f"{total} call sites")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
