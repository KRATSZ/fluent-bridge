"""Offline Tecan FluentControl AI diagnostics & static analysis toolkit.

Pure Python standard library, zero external dependencies, MIT-friendly.
Uses PEP 562 lazy exports so ``python -m metabiofab_d28.fluent_tools.<mod>``
runs cleanly without ``runpy`` double-import warnings.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "build_trajectory": (".trajectory", "build_trajectory"),
    "fca_tip_xyz": (".trajectory", "fca_tip_xyz"),
    "export_verified_trajectory": (".trajectory", "export_verified_trajectory"),
    "export_verified_780": (".trajectory", "export_verified_780"),
    "compare_copy3": (".alignment", "compare_copy3"),
    "check_deck": (".sim_deck", "check_deck"),
    "INFOPAD_UIA_PS1": (".infopad_parser", "INFOPAD_UIA_PS1"),
    "InfoPadItem": (".infopad_parser", "InfoPadItem"),
    "InfoPadReport": (".infopad_parser", "InfoPadReport"),
    "parse_infopad": (".infopad_parser", "parse_infopad"),
    "AuditRecord": (".log_diagnostics", "AuditRecord"),
    "DiagnosticCategory": (".log_diagnostics", "DiagnosticCategory"),
    "DiagnosticReport": (".log_diagnostics", "DiagnosticReport"),
    "LogEntry": (".log_diagnostics", "LogEntry"),
    "MotionPlan": (".log_diagnostics", "MotionPlan"),
    "WellPitchStep": (".log_diagnostics", "WellPitchStep"),
    "diagnose_run": (".log_diagnostics", "diagnose_run"),
    "parse_audit_trail": (".log_diagnostics", "parse_audit_trail"),
    "parse_ulf_xml": (".log_diagnostics", "parse_ulf_xml"),
    "IndexedScript": (".script_search", "IndexedScript"),
    "ScriptIndex": (".script_search", "ScriptIndex"),
    "ScriptStatement": (".script_search", "ScriptStatement"),
    "SearchMatch": (".script_search", "SearchMatch"),
    "build_script_index": (".script_search", "build_script_index"),
    "CarrierSpec": (".zeia_parser", "CarrierSpec"),
    "LabwareSpec": (".zeia_parser", "LabwareSpec"),
    "LiquidClassSpec": (".zeia_parser", "LiquidClassSpec"),
    "MethodChain": (".zeia_parser", "MethodChain"),
    "ObjectReference": (".zeia_parser", "ObjectReference"),
    "ZeiaObject": (".zeia_parser", "ZeiaObject"),
    "ZeiaPackage": (".zeia_parser", "ZeiaPackage"),
    "parse_zeia": (".zeia_parser", "parse_zeia"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        mod_name, attr_name = _EXPORTS[name]
        module = importlib.import_module(mod_name, __name__)
        value = getattr(module, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
