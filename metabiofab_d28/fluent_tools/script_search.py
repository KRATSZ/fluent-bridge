"""Offline indexer and searcher for historical FluentControl scripts & archives.

Scans FluentControl ``UserSpecific`` directories and/or ``.zeia`` archives
(``.xmth``, ``.xscr``, ``.xwsp``, ``.zeia``) into a lightweight JSON-serializable
index and supports keyword, regex, fuzzy, command-type, labware, liquid-class,
and method-name queries.

Pure Python standard library; zero external dependencies.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import sys
from typing import Any, Sequence
import zipfile

from .zeia_parser import (
    ZeiaObject,
    decode_xml_bytes,
    detect_object_type,
    normalize_command_name,
    parse_vxdata_xml,
)

INDEXABLE_TYPES = {"method", "script", "workspace", "worklist"}


@dataclass
class ScriptStatement:
    line_number: int
    command_type: str
    raw_command: str
    module: str = ""
    statement: str = ""
    labware: list[str] = field(default_factory=list)
    liquid_class: str = ""
    worklist_path: str = ""
    parameters: dict[str, str] = field(default_factory=dict)


@dataclass
class IndexedScript:
    script_name: str
    script_guid: str
    source_path: str
    method_names: list[str] = field(default_factory=list)
    method_guids: list[str] = field(default_factory=list)
    workspace_name: str = ""
    workspace_guid: str = ""
    labware: list[str] = field(default_factory=list)
    liquid_classes: list[str] = field(default_factory=list)
    worklist_paths: list[str] = field(default_factory=list)
    statements: list[ScriptStatement] = field(default_factory=list)


@dataclass
class SearchMatch:
    method_name: str
    script_name: str
    script_guid: str
    workspace_name: str
    workspace_guid: str
    source_path: str
    line_number: int
    command_type: str
    statement: str
    context_before: list[str] = field(default_factory=list)
    context_after: list[str] = field(default_factory=list)
    labware: list[str] = field(default_factory=list)
    liquid_classes: list[str] = field(default_factory=list)
    worklist_paths: list[str] = field(default_factory=list)
    score: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _format_statement(cmd_type: str, module: str, params: dict[str, str]) -> str:
    prefix = f"[{module}] {cmd_type}" if module else cmd_type
    if not params:
        return prefix
    parts = [f"{k}={v}" for k, v in list(params.items())[:8]]
    return f"{prefix}({', '.join(parts)})"


def _extract_statement_fields(params: dict[str, str]) -> tuple[list[str], str, str]:
    labware: list[str] = []
    liquid_class = ""
    worklist = ""
    for k, v in params.items():
        kl = k.lower()
        if any(tok in kl for tok in ("labware", "source", "target", "carrier", "rack")) and not v.lower().endswith(".gwl"):
            if v not in labware:
                labware.append(v)
        if "liquidclass" in kl or kl == "liquid":
            liquid_class = v
        candidate = v.strip().strip("\"'")
        if candidate.lower().endswith(".gwl"):
            worklist = candidate
    return labware, liquid_class, worklist


def _collect_objects(paths: Sequence[str | Path]) -> tuple[list[ZeiaObject], list[str]]:
    objects: list[ZeiaObject] = []
    errors: list[str] = []

    for raw_path in paths:
        target = Path(raw_path)
        if not target.exists():
            errors.append(f"Path not found: {target}")
            continue
        if target.is_file() and zipfile.is_zipfile(target):
            with zipfile.ZipFile(target, "r") as zf:
                for member in sorted(zf.namelist()):
                    if member.endswith("/"):
                        continue
                    obj_type = detect_object_type(member)
                    if obj_type not in INDEXABLE_TYPES:
                        continue
                    try:
                        text = decode_xml_bytes(zf.read(member))
                        objects.append(parse_vxdata_xml(text, f"{target}::{member}", obj_type))
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{target}::{member}: {exc}")
        elif target.is_dir():
            for fp in sorted(target.rglob("*")):
                if not fp.is_file():
                    continue
                if fp.suffix.lower() == ".zeia" and zipfile.is_zipfile(fp):
                    sub_objs, sub_errs = _collect_objects([fp])
                    objects.extend(sub_objs)
                    errors.extend(sub_errs)
                    continue
                obj_type = detect_object_type(fp.name)
                if obj_type not in INDEXABLE_TYPES:
                    continue
                try:
                    text = decode_xml_bytes(fp.read_bytes())
                    objects.append(parse_vxdata_xml(text, str(fp), obj_type))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{fp}: {exc}")
        else:
            obj_type = detect_object_type(target.name)
            if obj_type in INDEXABLE_TYPES:
                try:
                    text = decode_xml_bytes(target.read_bytes())
                    objects.append(parse_vxdata_xml(text, str(target), obj_type))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{target}: {exc}")
    return objects, errors


def _match_text(needle: str, haystack: str, *, use_regex: bool, fuzzy: bool) -> float:
    if not needle:
        return 1.0
    if not haystack:
        return 0.0
    if use_regex:
        return 1.0 if re.search(needle, haystack, re.IGNORECASE) else 0.0
    n_low = needle.lower().strip()
    h_low = haystack.lower()
    if n_low in h_low:
        return 1.0
    tokens = [t for t in re.split(r"[\s_\-/]+", n_low) if t]
    if tokens and all(t in h_low for t in tokens):
        return 0.92
    if not fuzzy:
        return 0.0
    # Fuzzy match against candidate tokens and sliding substrings
    words = [w for w in re.split(r"[\s,;()=:/\\]+", h_low) if len(w) >= 3]
    best = 0.0
    for w in words:
        ratio = SequenceMatcher(None, n_low, w).ratio()
        if ratio > best:
            best = ratio
    if best >= 0.65:
        return round(best * 0.85, 3)
    return 0.0


@dataclass
class ScriptIndex:
    entries: list[IndexedScript] = field(default_factory=list)
    source_roots: list[str] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)

    @classmethod
    def build(cls, paths: str | Path | Sequence[str | Path]) -> "ScriptIndex":
        root_list = [paths] if isinstance(paths, (str, Path)) else list(paths)
        objects, errors = _collect_objects(root_list)

        return cls.from_objects(objects, source_roots=[str(p) for p in root_list], errors=errors)

    @classmethod
    def from_objects(
        cls, objects: Sequence[ZeiaObject], *, source_roots: Sequence[str] = (),
        errors: Sequence[str] = (),
    ) -> "ScriptIndex":
        """Index in-memory read-only samples without persisting private source files."""
        ws_by_guid: dict[str, ZeiaObject] = {}
        ws_by_name: dict[str, ZeiaObject] = {}
        methods: list[ZeiaObject] = []
        scripts: list[ZeiaObject] = []

        for obj in objects:
            if obj.object_type == "workspace":
                if obj.guid:
                    ws_by_guid[obj.guid.lower()] = obj
                ws_by_name[obj.name.lower()] = obj
            elif obj.object_type == "method":
                methods.append(obj)
            elif obj.object_type in {"script", "worklist"}:
                scripts.append(obj)

        # Build reverse map script_guid/name -> parent methods
        script_methods_by_guid: dict[str, list[ZeiaObject]] = {}
        script_methods_by_name: dict[str, list[ZeiaObject]] = {}
        for m in methods:
            for ref in m.references:
                if "script" in ref.type_id.lower() or not ref.type_id:
                    if ref.guid:
                        script_methods_by_guid.setdefault(ref.guid.lower(), []).append(m)
                    if ref.object_name and not ref.guid:
                        script_methods_by_name.setdefault(ref.object_name.lower(), []).append(m)

        entries: list[IndexedScript] = []
        for scr in scripts:
            parent_methods: list[ZeiaObject] = []
            seen_m: set[str] = set()
            for candidate in (
                script_methods_by_guid.get(scr.guid.lower(), [])
                + script_methods_by_name.get(scr.name.lower(), [])
            ):
                key = candidate.guid or candidate.name
                if key not in seen_m:
                    seen_m.add(key)
                    parent_methods.append(candidate)

            ws_guid = scr.base_workspace_guid.lower()
            ws_name = ""
            for ref in scr.references:
                if "workspace" in ref.type_id.lower():
                    ws_guid = ws_guid or ref.guid.lower()
                    ws_name = ws_name or ref.object_name
            if ws_guid and ws_guid in ws_by_guid:
                ws_name = ws_by_guid[ws_guid].name
            elif ws_name and ws_name.lower() in ws_by_name:
                ws_guid = ws_guid or ws_by_name[ws_name.lower()].guid

            all_labware: list[str] = list(scr.placed_labware)
            all_liquid_classes: list[str] = []
            all_worklists: list[str] = list(scr.worklist_paths)
            for ref in scr.references:
                if ref.type_id.lower() == "worktablecomponent" and ref.object_name and ref.object_name not in all_labware:
                    all_labware.append(ref.object_name)
                if "liquidclass" in ref.type_id.lower() and ref.object_name and ref.object_name not in all_liquid_classes:
                    all_liquid_classes.append(ref.object_name)

            statements: list[ScriptStatement] = []
            for cmd in scr.commands:
                stmt_lw, stmt_lc, stmt_wl = _extract_statement_fields(cmd.parameters)
                for lw in stmt_lw:
                    if lw not in all_labware:
                        all_labware.append(lw)
                if stmt_lc and stmt_lc not in all_liquid_classes:
                    all_liquid_classes.append(stmt_lc)
                if stmt_wl and stmt_wl not in all_worklists:
                    all_worklists.append(stmt_wl)
                statements.append(
                    ScriptStatement(
                        line_number=cmd.line_number,
                        command_type=cmd.command_type,
                        raw_command=cmd.raw_command,
                        module=cmd.module,
                        statement=_format_statement(cmd.command_type, cmd.module, cmd.parameters),
                        labware=stmt_lw,
                        liquid_class=stmt_lc,
                        worklist_path=stmt_wl,
                        parameters=cmd.parameters,
                    )
                )

            entries.append(
                IndexedScript(
                    script_name=scr.name,
                    script_guid=scr.guid,
                    source_path=scr.source_path,
                    method_names=[m.name for m in parent_methods],
                    method_guids=[m.guid for m in parent_methods],
                    workspace_name=ws_name,
                    workspace_guid=ws_guid,
                    labware=all_labware,
                    liquid_classes=all_liquid_classes,
                    worklist_paths=all_worklists,
                    statements=statements,
                )
            )

        return cls(
            entries=entries,
            source_roots=list(source_roots),
            parse_errors=list(errors),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save_json(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    @classmethod
    def load_json(cls, path: str | Path) -> "ScriptIndex":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        entries = [
            IndexedScript(
                script_name=e["script_name"],
                script_guid=e["script_guid"],
                source_path=e["source_path"],
                method_names=list(e.get("method_names", [])),
                method_guids=list(e.get("method_guids", [])),
                workspace_name=e.get("workspace_name", ""),
                workspace_guid=e.get("workspace_guid", ""),
                labware=list(e.get("labware", [])),
                liquid_classes=list(e.get("liquid_classes", [])),
                worklist_paths=list(e.get("worklist_paths", [])),
                statements=[ScriptStatement(**s) for s in e.get("statements", [])],
            )
            for e in data.get("entries", [])
        ]
        return cls(
            entries=entries,
            source_roots=list(data.get("source_roots", [])),
            parse_errors=list(data.get("parse_errors", [])),
        )

    def search(
        self,
        *,
        query: str | None = None,
        command_type: str | None = None,
        labware: str | None = None,
        liquid_class: str | None = None,
        method: str | None = None,
        regex: bool = False,
        fuzzy: bool = True,
        context_lines: int = 2,
        limit: int = 50,
    ) -> list[SearchMatch]:
        """Search indexed scripts and return statement-level matches with context."""
        matches: list[SearchMatch] = []
        norm_cmd = normalize_command_name(command_type) if command_type else None

        for entry in self.entries:
            method_display = ", ".join(entry.method_names) if entry.method_names else entry.script_name

            if method:
                m_blob = " ".join(entry.method_names + [entry.script_name])
                if _match_text(method, m_blob, use_regex=regex, fuzzy=fuzzy) <= 0:
                    continue

            if labware:
                lw_blob = " ".join(entry.labware)
                if _match_text(labware, lw_blob, use_regex=regex, fuzzy=fuzzy) <= 0:
                    continue

            if liquid_class:
                lc_blob = " ".join(entry.liquid_classes)
                if _match_text(liquid_class, lc_blob, use_regex=regex, fuzzy=fuzzy) <= 0:
                    continue

            stmts = entry.statements
            entry_matched = False

            for idx, st in enumerate(stmts):
                if norm_cmd:
                    cmd_score = max(
                        _match_text(norm_cmd, st.command_type, use_regex=regex, fuzzy=fuzzy),
                        _match_text(command_type or "", st.raw_command, use_regex=regex, fuzzy=fuzzy),
                    )
                    if cmd_score <= 0:
                        continue
                else:
                    cmd_score = 1.0

                if labware:
                    stmt_lw_score = _match_text(
                        labware,
                        " ".join(st.labware) + " " + st.statement,
                        use_regex=regex,
                        fuzzy=fuzzy,
                    )
                else:
                    stmt_lw_score = 1.0

                if liquid_class:
                    stmt_lc_score = _match_text(
                        liquid_class,
                        st.liquid_class + " " + st.statement,
                        use_regex=regex,
                        fuzzy=fuzzy,
                    )
                else:
                    stmt_lc_score = 1.0

                if (labware and stmt_lw_score <= 0) or (liquid_class and stmt_lc_score <= 0):
                    continue

                if query:
                    stmt_blob = " ".join(
                        [
                            method_display,
                            entry.script_name,
                            entry.workspace_name,
                            st.command_type,
                            st.raw_command,
                            st.statement,
                            " ".join(entry.labware),
                            " ".join(entry.liquid_classes),
                            " ".join(entry.worklist_paths),
                        ]
                    )
                    q_score = _match_text(query, stmt_blob, use_regex=regex, fuzzy=fuzzy)
                    if q_score <= 0:
                        continue
                else:
                    q_score = 1.0

                # Prefer statements that directly mention filtered labware/liquid_class
                bonus = 0.0
                if labware and stmt_lw_score > 0:
                    bonus += 0.1
                if liquid_class and stmt_lc_score > 0:
                    bonus += 0.1
                score = round(min(1.0, (cmd_score * 0.4 + q_score * 0.6) + bonus), 3)

                before = [s.statement for s in stmts[max(0, idx - context_lines) : idx]]
                after = [s.statement for s in stmts[idx + 1 : idx + 1 + context_lines]]
                matches.append(
                    SearchMatch(
                        method_name=method_display,
                        script_name=entry.script_name,
                        script_guid=entry.script_guid,
                        workspace_name=entry.workspace_name,
                        workspace_guid=entry.workspace_guid,
                        source_path=entry.source_path,
                        line_number=st.line_number,
                        command_type=st.command_type,
                        statement=st.statement,
                        context_before=before,
                        context_after=after,
                        labware=entry.labware,
                        liquid_classes=entry.liquid_classes,
                        worklist_paths=entry.worklist_paths,
                        score=score,
                    )
                )
                entry_matched = True

            # If a script has no statements (or only script-level metadata matched) and no command filter was set
            if not entry_matched and not norm_cmd and not stmts:
                meta_blob = " ".join(
                    [
                        method_display,
                        entry.script_name,
                        entry.workspace_name,
                        " ".join(entry.labware),
                        " ".join(entry.liquid_classes),
                        " ".join(entry.worklist_paths),
                    ]
                )
                q_score = _match_text(query or "", meta_blob, use_regex=regex, fuzzy=fuzzy)
                if q_score > 0:
                    matches.append(
                        SearchMatch(
                            method_name=method_display,
                            script_name=entry.script_name,
                            script_guid=entry.script_guid,
                            workspace_name=entry.workspace_name,
                            workspace_guid=entry.workspace_guid,
                            source_path=entry.source_path,
                            line_number=0,
                            command_type="ScriptMetadata",
                            statement=f"Script {entry.script_name} (workspace={entry.workspace_name})",
                            labware=entry.labware,
                            liquid_classes=entry.liquid_classes,
                            worklist_paths=entry.worklist_paths,
                            score=q_score,
                        )
                    )

        matches.sort(key=lambda m: (-m.score, m.method_name, m.script_name, m.line_number))
        return matches[:limit]


def build_script_index(paths: str | Path | Sequence[str | Path]) -> ScriptIndex:
    """Convenience wrapper around ``ScriptIndex.build``."""
    return ScriptIndex.build(paths)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Index and search historical FluentControl scripts & .zeia archives.")
    parser.add_argument("paths", nargs="*", help="Directories, .zeia archives, or script files to index.")
    parser.add_argument("--load-index", help="Load a previously saved JSON index instead of scanning.")
    parser.add_argument("--save-index", help="Save the built index to a JSON file.")
    parser.add_argument("--query", "-q", help="Free-text keyword / regex / fuzzy query.")
    parser.add_argument("--command", "-c", help="Filter by command type (e.g. LoadWorklist, TransferLabware).")
    parser.add_argument("--labware", help="Filter by labware name.")
    parser.add_argument("--liquid-class", help="Filter by liquid class name.")
    parser.add_argument("--method", help="Filter by method or script name.")
    parser.add_argument("--regex", action="store_true", help="Interpret filters as regular expressions.")
    parser.add_argument("--no-fuzzy", action="store_true", help="Disable fuzzy matching fallback.")
    parser.add_argument("--context", type=int, default=2, help="Context lines before/after matched statement.")
    parser.add_argument("--limit", type=int, default=25, help="Max results to return.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args(argv)

    if args.load_index:
        index = ScriptIndex.load_json(args.load_index)
    elif args.paths:
        index = ScriptIndex.build(args.paths)
    else:
        parser.error("Provide at least one path or --load-index.")

    if args.save_index:
        index.save_json(args.save_index)

    results = index.search(
        query=args.query,
        command_type=args.command,
        labware=args.labware,
        liquid_class=args.liquid_class,
        method=args.method,
        regex=args.regex,
        fuzzy=not args.no_fuzzy,
        context_lines=args.context,
        limit=args.limit,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "indexed_scripts": len(index.entries),
                    "match_count": len(results),
                    "matches": [m.to_dict() for m in results],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"Indexed scripts: {len(index.entries)} | Matches: {len(results)}")
        for m in results:
            print(
                f"  [{m.score:.2f}] Method={m.method_name} | Script={m.script_name} ({m.script_guid or '-'}) "
                f"| WS={m.workspace_name or '-'} | L{m.line_number}: {m.statement}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
