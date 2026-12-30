"""Stdlib CLI for raptor-vision (``python -m raptor_vision``).

Commands:
* ``doctor`` — report Python, raptor-vision, Pillow, and optional extras status.
* ``label <image>`` — label a local image using rules or a chat/decisions provider.
* ``plan --dry-run`` — build a read-only Frigate config change plan from a JSON file (never writes).
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import io
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from . import __version__, telemetry
from .frigate import (
    DEFAULT_PREFIX,
    Change,
    FrigateClient,
    FrigateError,
    ProfileChange,
    ProfileSettingChange,
    Removal,
    SettingChange,
    Writer,
)
from .label import DEFAULT_LABELS, Labeller
from .providers import build_provider, parse_provider
from .tasks import TaskConfig
from .types import Frame

_EXTRAS: dict[str, tuple[str, ...]] = {
    "segment": ("numpy", "onnxruntime"),
    "validate": ("jsonschema",),
    "yaml": ("yaml",),
    "entry": ("transformers", "torch"),
}

_DIST_NAME: dict[str, str] = {
    "PIL": "Pillow",
    "yaml": "PyYAML",
}


def _module_status(mod: str) -> dict[str, Any]:
    available = importlib.util.find_spec(mod) is not None
    version: str | None = None
    if available:
        dist = _DIST_NAME.get(mod, mod)
        try:
            version = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            version = None
    return {"module": mod, "available": available, "version": version}


def doctor_report() -> dict[str, Any]:
    core = _module_status("PIL")
    extras = {name: [_module_status(m) for m in mods] for name, mods in _EXTRAS.items()}
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "core": {"pillow": core},
        "extras": extras,
        "ok": bool(core["available"]),
    }


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = doctor_report()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        pillow = report["core"]["pillow"]
        p_state = f"ok ({pillow['version'] or 'unknown'})" if pillow["available"] else "MISSING"
        print(f"raptor-vision {report['version']} (Python {report['python']})")
        print(f"core.pillow: {p_state}")
        for extra, items in report["extras"].items():
            parts = [f"{i['module']}={i['version'] or 'ok' if i['available'] else 'missing'}" for i in items]
            print(f"extra.{extra}: {', '.join(parts)}")
    return 0 if report["ok"] else 1


def _parse_grid(raw: str) -> tuple[int, int]:
    parts = raw.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"grid must be COLSxROWS (e.g. 8x6), got {raw!r}")
    cols, rows = int(parts[0]), int(parts[1])
    if cols < 1 or rows < 1:
        raise ValueError(f"grid dimensions must be >= 1, got {raw!r}")
    return cols, rows


def _load_frame(path: Path, kind: str) -> Frame:
    from PIL import Image

    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as img:
        w, h = img.size
        fmt = (img.format or "").upper()
        if fmt == "JPEG":
            jpeg = raw
        else:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=92)
            jpeg = buf.getvalue()
    frame_kind: Literal["day", "night"] = "night" if kind == "night" else "day"
    return Frame(jpeg=jpeg, width=w, height=h, kind=frame_kind, ts=0.0)


def _cmd_label(args: argparse.Namespace) -> int:
    path = Path(args.image)
    if not path.is_file():
        print(f"error: image not found: {path}", file=sys.stderr)
        return 2

    labels: tuple[str, ...] = tuple(s.strip() for s in args.labels.split(",") if s.strip()) if args.labels else DEFAULT_LABELS
    grid: tuple[int, int] | None = None
    if args.grid:
        try:
            grid = _parse_grid(args.grid)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    provider = None
    if args.provider_kind == "rules":
        task = TaskConfig(mode="rules", min_confidence=args.min_confidence)
    else:
        if not args.base_url or not args.model:
            print("error: --base-url and --model are required for chat/decisions providers", file=sys.stderr)
            return 2
        cfg_raw: dict[str, Any] = {
            "kind": args.provider_kind,
            "base_url": args.base_url,
            "allow_frames": True,
        }
        if args.path:
            cfg_raw["path"] = args.path
        if args.api_key_env:
            cfg_raw["api_key_env"] = args.api_key_env
        if args.api_key_file:
            cfg_raw["api_key_file"] = args.api_key_file
        try:
            provider = build_provider(args.provider_kind, parse_provider(args.provider_kind, cfg_raw))
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        task = TaskConfig(
            mode="model",
            provider=args.provider_kind,
            model=args.model,
            send_frames=True,
            min_confidence=args.min_confidence,
        )

    try:
        frame = _load_frame(path, args.kind)
        labeller = Labeller(
            task,
            provider,
            grid=grid,
            merge=not args.no_merge,
            rules_floor=not args.no_rules_floor,
            strict=args.strict,
            coords=args.coords,
            cache_dir=args.cache_dir,
        )
        regions = labeller.label(frame, labels=labels, context=args.context)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps([asdict(r) for r in regions], indent=2))
    else:
        if not regions:
            print("no regions")
        for r in regions:
            note = f" ({r.note})" if r.note else ""
            print(f"{r.label}: conf={r.confidence:.2f} pts={len(r.polygon)} src={r.source}{note}")
    return 0


def _parse_change(raw: Any) -> Change | Removal | SettingChange | ProfileChange | ProfileSettingChange:
    if not isinstance(raw, dict):
        raise ValueError("each change must be a JSON object")
    kind = raw.get("type")
    if kind in ("zone", "motion_mask", "object_mask"):
        coords = tuple((float(p[0]), float(p[1])) for p in raw["coordinates"])
        return Change(
            kind=kind,
            camera=str(raw["camera"]),
            name=str(raw["name"]),
            coordinates=coords,
            objects=tuple(str(o) for o in raw.get("objects", ())),
            friendly_name=raw.get("friendly_name"),
            enabled=bool(raw.get("enabled", True)),
            privacy=bool(raw.get("privacy", False)),
            allow_foreign=bool(raw.get("allow_foreign", False)),
        )
    if kind == "removal":
        return Removal(kind=raw["kind"], camera=str(raw["camera"]), name=str(raw["name"]))
    if kind == "setting":
        return SettingChange(camera=str(raw["camera"]), path=tuple(str(p) for p in raw["path"]), values=dict(raw["values"]))
    if kind == "profile":
        zones = tuple(_parse_change(z) for z in raw.get("zones", ()))
        if not all(isinstance(z, Change) for z in zones):
            raise ValueError("profile zones must be zone changes")
        return ProfileChange(
            name=str(raw["name"]),
            friendly_name=str(raw["friendly_name"]),
            zones=tuple(z for z in zones if isinstance(z, Change)),
            allow_foreign=bool(raw.get("allow_foreign", False)),
        )
    if kind == "profile_setting":
        return ProfileSettingChange(
            camera=str(raw["camera"]),
            profile=str(raw["profile"]),
            path=tuple(str(p) for p in raw["path"]),
            values=dict(raw["values"]),
        )
    raise ValueError(f"unknown change type: {kind!r}")


def _cmd_plan(args: argparse.Namespace) -> int:
    changes_path = Path(args.changes)
    if not changes_path.is_file():
        print(f"error: changes file not found: {changes_path}", file=sys.stderr)
        return 2
    try:
        raw = json.loads(changes_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not raw:
            raise ValueError("changes file must contain a non-empty JSON array")
        changes = [_parse_change(item) for item in raw]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: invalid changes file: {exc}", file=sys.stderr)
        return 2

    try:
        client = FrigateClient(args.frigate_url, token_file=args.token_file)
        writer = Writer(client, allow_write=False, prefix=args.prefix, validate_schema=args.validate_schema)
        plan = writer.plan(changes)
    except (ValueError, FrigateError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "base": plan.base,
                    "version": plan.version,
                    "dry_run": True,
                    "diff": plan.diff,
                    "needs_approval": list(plan.needs_approval),
                    "calls": [asdict(c) for c in plan.calls],
                },
                indent=2,
            )
        )
    else:
        print(f"Dry-run plan for {plan.base} (Frigate {plan.version}):")
        print(plan.diff)
        if plan.needs_approval:
            print("Approval required:")
            for reason in plan.needs_approval:
                print(f"  - {reason}")
    return 0


def _cmd_telemetry(args: argparse.Namespace) -> int:
    client = telemetry.TelemetryClient(args.state_dir)
    features = telemetry.detect_features()
    if args.action == "status":
        info = client.status().as_dict()
        if args.json:
            print(json.dumps(info, indent=2, sort_keys=True))
        else:
            state_label = "enabled" if info["enabled"] else "disabled"
            print(f"telemetry: {state_label} (source: {info['source']})")
            print(f"endpoint: {info['endpoint'] or '(none)'}")
            print(f"install_id: {info['install_id']}")
            print(f"last_heartbeat: {info['last_heartbeat_at'] or 'never'}")
            print(f"crash_reports_sent: {info['crash_reports_sent']}")
        return 0
    if args.action == "preview":
        print(json.dumps(client.build_heartbeat(features), indent=2, sort_keys=True))
        return 0
    report = client.build_bug_report(features=features)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote redacted bug report to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="raptor-vision", description="Scene understanding and safe Frigate config planning.")
    parser.add_argument("--version", action="version", version=f"raptor-vision {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check Python, Pillow, and optional extras.")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_doc.set_defaults(func=_cmd_doctor)

    p_lab = sub.add_parser("label", help="Label regions in a local image.")
    p_lab.add_argument("image", help="Path to an image file.")
    p_lab.add_argument("--kind", choices=("day", "night"), default="day")
    p_lab.add_argument("--labels", default="", help="Comma-separated label names (default: all).")
    p_lab.add_argument("--context", default="", help="Optional context string (treated as data).")
    p_lab.add_argument("--provider-kind", choices=("rules", "chat", "decisions"), default="rules")
    p_lab.add_argument("--base-url", default=None, help="Provider base URL (for chat/decisions).")
    p_lab.add_argument("--path", default=None, help="Provider endpoint path override.")
    p_lab.add_argument("--model", default=None, help="Model name (for chat/decisions).")
    p_lab.add_argument("--api-key-env", default=None)
    p_lab.add_argument("--api-key-file", default=None)
    p_lab.add_argument("--min-confidence", type=float, default=0.7)
    p_lab.add_argument("--grid", default=None, help="Tile grid COLSxROWS (e.g. 8x6).")
    p_lab.add_argument("--no-merge", action="store_true")
    p_lab.add_argument("--no-rules-floor", action="store_true")
    p_lab.add_argument("--strict", action="store_true")
    p_lab.add_argument("--coords", choices=("auto", "permille", "pixels"), default="auto")
    p_lab.add_argument("--cache-dir", default=None, help="Optional directory for caching model replies.")
    p_lab.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_lab.set_defaults(func=_cmd_label)

    p_plan = sub.add_parser("plan", help="Build a read-only dry-run Frigate config change plan.")
    p_plan.add_argument("--frigate-url", required=True, help="Frigate base URL (http:// or https://).")
    p_plan.add_argument("--changes", required=True, help="Path to JSON array of changes.")
    p_plan.add_argument("--token-file", default=None, help="Optional bearer token file.")
    p_plan.add_argument("--prefix", default=DEFAULT_PREFIX, help=f"Managed item prefix (default: {DEFAULT_PREFIX}).")
    p_plan.add_argument("--validate-schema", action="store_true", help="Validate changes against Frigate's schema.")
    p_plan.add_argument("--dry-run", action="store_true", default=True, help="Read-only dry run (always enabled).")
    p_plan.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_plan.set_defaults(func=_cmd_plan)

    p_tel = sub.add_parser("telemetry", help="Opt-in telemetry status, payload preview, and redacted bug reports.")
    tel_sub = p_tel.add_subparsers(dest="action", required=True)
    p_tel_status = tel_sub.add_parser("status", help="Show telemetry status and counters.")
    p_tel_status.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_tel_status.add_argument("--state-dir", default=None, help="State directory override.")
    p_tel_preview = tel_sub.add_parser("preview", help="Print the exact redacted heartbeat payload.")
    p_tel_preview.add_argument("--state-dir", default=None, help="State directory override.")
    p_tel_report = tel_sub.add_parser("report", help="Write a pre-redacted JSON bug report for GitHub Issues.")
    p_tel_report.add_argument("--out", type=Path, default=None, help="Output file path (default: stdout).")
    p_tel_report.add_argument("--state-dir", default=None, help="State directory override.")
    p_tel.set_defaults(func=_cmd_telemetry)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func = args.func
    return int(func(args))
