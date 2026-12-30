from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .blocks import BlockError, instantiate_block, load_block
from .cli_adapter import CliAdapterError, LcedaCli
from .compiler import CompileError, compile_requirement
from .engine import ProjectFormatError, audit_project, load_project
from .normalize import normalize_snapshot
from .repairs import generate_repair_candidates


def _json_dump(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _audit_text(report: Any) -> str:
    counts = report.counts()
    lines = [
        f"工程：{report.project_name}",
        (
            "结果："
            f"PASS={counts['PASS']} "
            f"FAIL={counts['FAIL']} "
            f"UNKNOWN={counts['UNKNOWN']} "
            f"NOT_APPLICABLE={counts['NOT_APPLICABLE']}"
        ),
    ]
    for result in report.results:
        lines.append(
            f"[{result.status.value}] {result.rule_id} {result.title}：{result.summary}"
        )
        for missing in result.missing:
            lines.append(f"  缺少证据：{missing}")
        for remediation in result.remediations:
            lines.append(f"  建议：{remediation}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="power-review",
        description="嘉立创 EDA 电源与硬件设计规则审查基础引擎",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    audit = subparsers.add_parser("audit", help="审查规范化工程事实 JSON")
    audit.add_argument("project", help="工程事实 JSON 文件")
    audit.add_argument(
        "--stage",
        choices=("schematic", "pcb"),
        help="只运行某个阶段的规则",
    )
    audit.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    repairs = subparsers.add_parser(
        "repairs", help="枚举反馈、电容、铜宽、过孔和掉电保持的受控修复候选"
    )
    repairs.add_argument("project", help="规范化工程事实 JSON 文件")
    repairs.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    compile_parser = subparsers.add_parser(
        "compile", help="把受限自然语言要求编译成结构化规则"
    )
    compile_parser.add_argument("text", help="自然语言约束")
    compile_parser.add_argument("--rule-id", default="REQ-001")
    compile_parser.add_argument("--json", action="store_true", help="输出 JSON")

    blocks = subparsers.add_parser("blocks", help="验证或实例化已验证电路模块")
    block_commands = blocks.add_subparsers(dest="blocks_command", required=True)
    validate = block_commands.add_parser("validate", help="验证模块定义")
    validate.add_argument("block")
    instantiate = block_commands.add_parser("instantiate", help="实例化模块")
    instantiate.add_argument("block")
    instantiate.add_argument(
        "--params-json",
        default="{}",
        help="参数 JSON 字符串或 JSON 文件路径",
    )
    instantiate.add_argument("--output", "-o", help="写入实例化结果 JSON")

    live = subparsers.add_parser(
        "cli", help="通过官方 lceda-pro CLI 读取或受控修改真实工程"
    )
    live_commands = live.add_subparsers(dest="cli_command", required=True)
    live_commands.add_parser("doctor", help="检查 CLI 与编辑器连接")
    live_commands.add_parser("sessions", help="列出存活编辑器会话")

    probe = live_commands.add_parser(
        "probe", help="提取真实工程、网表、BOM、PCB 与 DRC 证据"
    )
    probe.add_argument("--session", help="存活会话 ID；仅一个会话时可省略")
    probe.add_argument("--project-dir", help="本地 .eprj3 目录，用于树哈希")
    probe.add_argument("--output", "-o", help="保存原始证据 JSON")

    live_audit = live_commands.add_parser(
        "audit", help="读取真实工程并按设计意图运行规则"
    )
    live_audit.add_argument("--intent", required=True, help="设计意图补充 JSON")
    live_audit.add_argument("--session", help="存活会话 ID")
    live_audit.add_argument("--project-dir", help="本地 .eprj3 目录")
    live_audit.add_argument("--json", action="store_true", help="输出审计 JSON")
    live_audit.add_argument("--normalized-output", help="保存归一化事实 JSON")
    live_audit.add_argument("--snapshot-output", help="保存 CLI 原始证据 JSON")

    apply_width = live_commands.add_parser(
        "apply-width", help="经用户确认后修改某一网络的全部铜线宽度并运行 DRC"
    )
    apply_width.add_argument("--session", help="存活会话 ID")
    apply_width.add_argument("--net", required=True)
    apply_width.add_argument("--width-mil", required=True, type=float)
    apply_width.add_argument(
        "--confirm",
        action="store_true",
        help="确认已获得用户对这次具体修改的批准",
    )
    apply_width.add_argument("--json", action="store_true")
    return parser


def _load_params(text: str) -> dict[str, Any]:
    candidate = Path(text)
    if candidate.exists():
        raw = json.loads(candidate.read_text(encoding="utf-8"))
    else:
        raw = json.loads(text)
    if not isinstance(raw, dict):
        raise BlockError("参数必须是 JSON 对象")
    return raw


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            report = audit_project(load_project(args.project), stage=args.stage)
            if args.json:
                _json_dump(report.to_dict())
            else:
                print(_audit_text(report))
            return report.exit_code

        if args.command == "repairs":
            project = load_project(args.project)
            candidates = generate_repair_candidates(project)
            if args.json:
                _json_dump({"project": project.get("project", {}).get("name"), "candidate_count": len(candidates), "candidates": candidates})
            else:
                print(f"修复候选：{len(candidates)}")
                for item in candidates:
                    print(f"[{item['rule_id']}] {item['target']} -> {item['action']}")
                    print(f"  当前：{json.dumps(item['current'], ensure_ascii=False)}")
                    print(f"  建议：{json.dumps(item['proposed'], ensure_ascii=False)}")
                    if item.get("note"):
                        print(f"  说明：{item['note']}")
            return 0

        if args.command == "compile":
            compiled = compile_requirement(args.text, rule_id=args.rule_id)
            if args.json:
                _json_dump(compiled.to_dict())
            else:
                print(json.dumps(compiled.to_dict(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "blocks":
            if args.blocks_command == "validate":
                block = load_block(args.block)
                print(
                    f"模块定义有效：{block['id']} {block['version']}"
                )
                return 0
            if args.blocks_command == "instantiate":
                result = instantiate_block(
                    load_block(args.block), _load_params(args.params_json)
                )
                rendered = json.dumps(result, ensure_ascii=False, indent=2)
                if args.output:
                    Path(args.output).write_text(rendered + "\n", encoding="utf-8")
                    print(f"已写入：{args.output}")
                else:
                    print(rendered)
                return 0

        if args.command == "cli":
            cli = LcedaCli()
            if args.cli_command == "doctor":
                _json_dump(cli.doctor())
                return 0
            if args.cli_command == "sessions":
                _json_dump(cli.sessions())
                return 0
            session = cli.select_session(args.session)
            if args.cli_command == "probe":
                snapshot = cli.probe_project(
                    session, project_dir=args.project_dir
                )
                rendered = json.dumps(snapshot, ensure_ascii=False, indent=2)
                if args.output:
                    Path(args.output).write_text(rendered + "\n", encoding="utf-8")
                    print(f"已写入：{args.output}")
                else:
                    print(rendered)
                return 0
            if args.cli_command == "audit":
                intent = json.loads(Path(args.intent).read_text(encoding="utf-8"))
                snapshot = cli.probe_project(
                    session, project_dir=args.project_dir
                )
                normalized = normalize_snapshot(snapshot, intent)
                report = audit_project(normalized)
                if args.snapshot_output:
                    Path(args.snapshot_output).write_text(
                        json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                if args.normalized_output:
                    Path(args.normalized_output).write_text(
                        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                if args.json:
                    _json_dump(
                        {
                            "provenance": normalized["provenance"],
                            "report": report.to_dict(),
                        }
                    )
                else:
                    print(_audit_text(report))
                return report.exit_code
            if args.cli_command == "apply-width":
                result = cli.apply_trace_width(
                    session,
                    net=args.net,
                    width_mil=args.width_mil,
                    confirmed=args.confirm,
                )
                _json_dump(result)
                return 0 if result.get("drcPassed") else 1
        parser.error("未知命令")
    except (
        BlockError,
        CliAdapterError,
        CompileError,
        ProjectFormatError,
        json.JSONDecodeError,
        OSError,
    ) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 3
    return 0

