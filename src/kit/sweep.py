"""`kit report hotspots`: where property tests and formal models pay off, over all of the target's code (not one PR's
added lines), and whether a `property` row (or, for a state machine, a `model` row) covers each place yet.

    parser        a function that reads text the kit or app did not write (JSON, PR bodies, comments, command output):
                  it loads JSON, or matches or splits a body, comment, raw, payload, markdown, output or text value; or
                  it is named parse/serialize/deserialize/encode/decode
    round trip    a writer (render, write, format, dump, serialize, encode, template, to_...) and the readers in the
                  same file that share a text constant or pattern with it, or its name after the verb
    state machine status strings a value moves between: a state, status, phase, stage, mode or step slot that takes
                  three or more string values, two or more of them assigned; or a *State class or *STATES list

Python files are read with `ast`; other code files only by name (the marks.PARSER and marks.STATE_MACHINE patterns).
A property or model row covers an entry when a file its `run=` command names mentions the entry's file stem and its
first function name (a state machine: two or more of its values). Parsers count property rows; state machines count
both, and the report says when one has no model row.
The nightly run prints this report.
"""
import ast
import os
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from kit import generate, gitutil, marks, proofs
from kit.settings import Settings

CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".swift", ".kt", ".go", ".rb", ".rs", ".java", ".sh", ".m", ".mm", ".c", ".cc", ".cpp"}
PARSE_NAME = re.compile(r"^_*(?:parse|serialize|deserialize|encode|decode)(?:_|$)")
WRITER = re.compile(r"^_*(render|write|format|dump|serialize|encode|template|to)(?:_(\w+))?$")
READER = re.compile(r"^_*(parse|read|load|decode|deserialize|from|is_for|open_count|owner_ticks|checkbox_lines)(?:_(\w+))?$|_(?:count|ticks|lines)$")
FOREIGN = re.compile(r"(?:^|_)(?:body|comments?|raw|payload|markdown|output|stdout|revisions?)(?:$|_)")
LOADERS = {"loads", "load", "fromstring", "safe_load", "reader", "DictReader"}
MATCHERS = {"match", "search", "fullmatch", "findall", "finditer", "splitlines"}
STATE_SLOT = re.compile(r"(?:^|_)(?:state|status|phase|stage|mode|step)$")
MIN_VALUES = 3
MIN_ASSIGNED = 2
NO_MODEL = "no model row"
ROW_KINDS = ("property", "model")


def code_files(root: str) -> List[str]:
    return [p for p in gitutil.tracked_files(cwd=root) if os.path.splitext(p)[1] in CODE_EXT and not marks.is_test_path(p)
            and p not in generate.GENERATED_FILES]


def read(root: str, path: str) -> str:
    try:
        with open(os.path.join(root, path), encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def find(root: str, settings: Settings) -> Dict[str, Any]:
    """{"parsers": [...], "state_machines": [...]} for every code file, each entry with the rows covering it
    ("property: <name>" or "model: <name>")."""
    parsers: List[Dict[str, Any]] = []
    machines: List[Dict[str, Any]] = []
    for path in code_files(root):
        text = read(root, path)
        if path.endswith(".py"):
            found_parsers, found_machines = python_hotspots(path, text)
        else:
            found_parsers, found_machines = named_hotspots(path, text)
        parsers += found_parsers
        machines += found_machines
    rows = row_texts(root, settings)
    for entry in parsers + machines:
        entry["covered_by"] = ["%s: %s" % (kind, name) for kind, name, text, covered in rows
                               if row_covers(entry, kind, text, covered)]
    return {"parsers": parsers, "state_machines": machines}


def row_texts(root: str, settings: Settings) -> List[Tuple[str, str, str, List[str]]]:
    found = []
    for kind in ROW_KINDS:
        for row in settings.of(kind):
            files = proofs.proof_files(row.opts.get("run", ""))
            found.append((kind, row.name, "\n".join(read(root, p) for p in files), proofs.covered_files(row)))
    return found


def row_covers(entry: Dict[str, Any], kind: str, text: str, covered: List[str]) -> bool:
    """A model row with covers= covers exactly the files it names; any other row is matched by its text."""
    if covered:
        return entry["kind"] == "state machine" and os.path.normpath(entry["path"]) in covered
    return (kind == "property" or entry["kind"] == "state machine") and covers(entry, text)


def covers(entry: Dict[str, Any], text: str) -> bool:
    stem = os.path.splitext(os.path.basename(entry["path"]))[0]
    if not text or not re.search(r"\b%s\b" % re.escape(stem), text):
        return False
    if entry["kind"] == "state machine":
        return sum(1 for value in entry["values"] if re.search(r"[\"']%s[\"']" % re.escape(value), text)) >= 2
    return bool(re.search(r"\b%s\b" % re.escape(entry["names"][0]), text))


def named_hotspots(path: str, text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    parsers, machines = [], []
    for number, line in enumerate(text.splitlines(), 1):
        found = marks.PARSER.search(line)
        if found:
            parsers.append(entry("parser", path, number, [found.group(1)], "named %s" % found.group(1)))
        found = marks.STATE_MACHINE.search(line)
        if found:
            machines.append(dict(entry("state machine", path, number, [found.group(1) or found.group(2)], "a state list"), values=[]))
    return parsers, machines


def entry(kind: str, path: str, line: int, names: List[str], why: str) -> Dict[str, Any]:
    return {"kind": kind, "path": path, "line": line, "names": names, "why": why}


def python_hotspots(path: str, text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    try:
        tree = ast.parse(text)
        return ast_hotspots(path, tree)
    except (SyntaxError, ValueError, RecursionError):
        return named_hotspots(path, text)


def ast_hotspots(path: str, tree: ast.Module) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    constants = text_constants(tree)
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    ids = {id(node) for node in functions}
    inner = {id(sub) for node in functions for sub in ast.walk(node) if sub is not node and id(sub) in ids}
    outer = [node for node in functions if id(node) not in inner]
    parsers = []
    for node in outer:
        why = reads_text(node)
        if why:
            parsers.append(entry("parser", path, node.lineno, [node.name], why))
    parsers.sort(key=lambda item: item["line"])
    parsers += round_trips(path, outer, constants)
    return parsers, state_machines(path, tree)


def text_constants(tree: ast.Module) -> Set[str]:
    """Module-level names bound to a string, a format string or a compiled pattern."""
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and is_text(node.value):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return names


def is_text(value: ast.AST) -> bool:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return True
    if isinstance(value, ast.BinOp):
        return is_text(value.left) or is_text(value.right)
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
        return value.func.attr == "compile" or is_text(value.func.value)
    return isinstance(value, ast.JoinedStr)


def reads_text(node: ast.AST) -> str:
    name = getattr(node, "name", "")
    if PARSE_NAME.match(name):
        return "named %s" % name
    loads, matches, foreign = False, False, False
    for inner in ast.walk(node):
        if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute):
            owner = inner.func.value
            if inner.func.attr in LOADERS and isinstance(owner, ast.Name) and owner.id in ("json", "csv", "yaml", "tomllib", "ET"):
                loads = loads or any(is_foreign(arg) for arg in inner.args)
            if inner.func.attr in MATCHERS:
                matches = True
        foreign = foreign or is_foreign(inner) or (isinstance(inner, ast.arg) and bool(FOREIGN.search(inner.arg)))
    if loads:
        return "loads JSON or another format from text it was given"
    if matches and foreign:
        return "matches text it was given"
    return ""


def is_foreign(node: ast.AST) -> bool:
    """A name, attribute or string key in node that holds text from outside (a body, comment, output...)."""
    for inner in ast.walk(node):
        name = inner.id if isinstance(inner, ast.Name) else inner.attr if isinstance(inner, ast.Attribute) else \
            inner.value if isinstance(inner, ast.Constant) and isinstance(inner.value, str) else ""
        if name and FOREIGN.search(name):
            return True
    return False


def names_in(node: ast.AST) -> Set[str]:
    return {inner.id for inner in ast.walk(node) if isinstance(inner, ast.Name)}


def round_trips(path: str, functions: List[ast.AST], constants: Set[str]) -> List[Dict[str, Any]]:
    """A writer and the readers in the same file that share a text constant with it, or its name after the verb."""
    found = []
    for writer in functions:
        written = WRITER.match(writer.name)
        if not written:
            continue
        shared_by_writer = names_in(writer) & constants
        readers, shared = [], set()
        for reader in functions:
            if reader is writer or not READER.search(reader.name):
                continue
            common = shared_by_writer & names_in(reader)
            same_noun = written.group(2) and READER.match(reader.name) and READER.match(reader.name).group(2) == written.group(2)
            if common or same_noun:
                readers.append(reader.name)
                shared |= common
        if readers:
            why = "writer and reader%s%s" % ("s" if len(readers) > 1 else "",
                                             " share %s" % ", ".join(sorted(shared)) if shared else " share a name")
            found.append(entry("round trip", path, writer.lineno, [writer.name] + sorted(set(readers)), why))
    return found


def slot_name(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Subscript):
        key = node.slice if isinstance(node.slice, ast.Constant) else getattr(node.slice, "value", node.slice)
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
        key = node.args[0]
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value
    return None


def strings(node: ast.AST) -> List[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [s for item in node.elts for s in strings(item)]
    if isinstance(node, ast.IfExp):
        return strings(node.body) + strings(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [s for item in node.values for s in strings(item)]
    return []


def state_machines(path: str, tree: ast.Module) -> List[Dict[str, Any]]:
    """Slots named like a state that take MIN_VALUES or more string values, MIN_ASSIGNED or more of them assigned."""
    assigned: Dict[str, Set[str]] = {}
    seen: Dict[str, Set[str]] = {}
    first: Dict[str, int] = {}

    def note(slot: Optional[str], values: List[str], line: int, is_assignment: bool) -> None:
        if not slot or not STATE_SLOT.search(slot) or not values:
            return
        seen.setdefault(slot, set()).update(values)
        first.setdefault(slot, line)
        if is_assignment:
            assigned.setdefault(slot, set()).update(values)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                note(slot_name(target), strings(node.value), node.lineno, True)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    note(key.value, strings(value), node.lineno, True)
        elif isinstance(node, ast.keyword):
            note(node.arg, strings(node.value), getattr(node.value, "lineno", 0), True)
        elif isinstance(node, ast.Compare):
            for value in node.comparators:
                note(slot_name(node.left), strings(value), node.lineno, False)
        elif isinstance(node, ast.ClassDef) and node.name.endswith("State"):
            seen.setdefault(node.name, set())
            assigned.setdefault(node.name, set())
            first.setdefault(node.name, node.lineno)
    found = []
    for slot, values in sorted(seen.items(), key=lambda kv: first[kv[0]]):
        is_class = slot.endswith("State") and slot[:1].isupper()
        if is_class or (len(values) >= MIN_VALUES and len(assigned.get(slot, ())) >= MIN_ASSIGNED):
            why = "a State class" if is_class else "moves between %s" % ", ".join(sorted(values))
            found.append(dict(entry("state machine", path, first[slot], [slot], why), values=sorted(values)))
    return found


def has_model(item: Dict[str, Any]) -> bool:
    return any(label.startswith("model: ") for label in item["covered_by"])


def coverage(item: Dict[str, Any]) -> str:
    parts = ["; ".join(item["covered_by"]) if item["covered_by"] else "no property row"]
    if item["kind"] == "state machine" and not has_model(item):
        parts.append(NO_MODEL)
    return "; ".join(parts)


def summary(report: Dict[str, Any]) -> str:
    parsers, machines = report["parsers"], report["state_machines"]
    return "hotspots: %d parsers and round trips (%d without a property row), %d state machines (%d without a model row)" % (
        len(parsers), len([p for p in parsers if not p["covered_by"]]), len(machines), len([m for m in machines if not has_model(m)]))


def render(report: Dict[str, Any]) -> List[str]:
    lines = ["# Hotspots: parsers, text round trips and state machines", "", summary(report), ""]
    for title, items in (("Parsers and text round trips", report["parsers"]), ("State machines", report["state_machines"])):
        lines.append("## %s (%d)" % (title, len(items)))
        lines.append("")
        if not items:
            lines.append("None found.")
        for item in items:
            names = item["names"][0] + (" \u2194 " + ", ".join(item["names"][1:]) if item["kind"] == "round trip" else "")
            lines.append("- %s:%d `%s` (%s): %s; %s" % (item["path"], item["line"], names, item["kind"], item["why"], coverage(item)))
        lines.append("")
    return lines
