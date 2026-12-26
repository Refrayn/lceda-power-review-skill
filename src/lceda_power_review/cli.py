from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .blocks import BlockError, instantiate_block, load_block
from .compiler import CompileError, compile_requirement
from .engine import ProjectFormatError, audit_project, load_project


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
        parser.error("未知命令")
    except (BlockError, CompileError, ProjectFormatError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 3
    return 0

