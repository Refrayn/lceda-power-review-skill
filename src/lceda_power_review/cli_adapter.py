from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class CliAdapterError(RuntimeError):
    """Raised when the LCEDA CLI cannot satisfy an adapter operation."""


@dataclass
class CliResult:
    command: list[str]
    ok: bool
    value: Any = None
    error: dict[str, Any] | None = None
    duration_ms: int | None = None


def _decode_envelope(text: str) -> dict[str, Any]:
    source = text.replace("\ufeff", "").strip()
    start = source.find("{")
    if start < 0:
        raise CliAdapterError(f"CLI 未返回 JSON：{source[:240]}")
    try:
        payload, _ = json.JSONDecoder().raw_decode(source[start:])
    except json.JSONDecodeError as exc:
        raise CliAdapterError(f"CLI JSON 无法解析：{exc}") from exc
    if not isinstance(payload, dict):
        raise CliAdapterError("CLI 返回的 JSON 根节点不是对象")
    return payload


def sha256_tree(root: str | Path) -> str:
    base = Path(root).resolve()
    digest = hashlib.sha256()
    for path in sorted(item for item in base.rglob("*") if item.is_file()):
        relative = path.relative_to(base).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class LcedaCli:
    """Thin, subprocess-only adapter for the official `lceda-pro` client."""

    def __init__(
        self,
        executable: str | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        configured = executable or os.environ.get("LCEDA_CLI") or "lceda-pro"
        resolved = shutil.which(configured)
        if not resolved:
            raise CliAdapterError(f"找不到 EDA CLI：{configured}")
        self.executable = resolved
        self.env = env

    def _command(
        self, args: list[str], *, timeout_ms: int, expect_envelope: bool = True
    ) -> CliResult:
        command = [self.executable, *args]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_ms / 1000.0 + 5.0,
                env=self.env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CliAdapterError(
                f"EDA CLI 超时（{timeout_ms} ms）：{' '.join(args[:2])}"
            ) from exc
        output = (completed.stdout or completed.stderr or "").strip()
        if not expect_envelope:
            if completed.returncode != 0:
                raise CliAdapterError(output or f"EDA CLI 退出码 {completed.returncode}")
            return CliResult(command=command, ok=True, value=output)
        payload = _decode_envelope(output)
        result = CliResult(
            command=command,
            ok=bool(payload.get("ok")),
            value=payload.get("value"),
            error=payload.get("error"),
            duration_ms=payload.get("durationMs"),
        )
        if completed.returncode != 0 or not result.ok:
            message = (
                result.error.get("message")
                if isinstance(result.error, dict)
                else output[:300]
            )
            raise CliAdapterError(f"EDA CLI 操作失败：{message}")
        return result

    def doctor(self) -> dict[str, Any]:
        return self._command(["doctor"], timeout_ms=15000).value

    def sessions(self) -> list[dict[str, Any]]:
        value = self._command(["session", "list"], timeout_ms=15000).value
        return value if isinstance(value, list) else []

    def select_session(self, session_id: str | None = None) -> str:
        sessions = [
            session
            for session in self.sessions()
            if session.get("status") == "alive" and session.get("sessionId")
        ]
        if session_id:
            for session in sessions:
                if session["sessionId"] == session_id:
                    return session_id
            raise CliAdapterError(f"指定的 EDA 会话不存活：{session_id}")
        if not sessions:
            raise CliAdapterError("没有存活的 EDA 会话；请先用 CLI 打开目标工程")
        if len(sessions) > 1:
            choices = ", ".join(str(item["sessionId"]) for item in sessions)
            raise CliAdapterError(f"存在多个 EDA 会话，必须显式指定：{choices}")
        return str(sessions[0]["sessionId"])

    def invoke(
        self, session_id: str, code: str, *, timeout_ms: int = 120000
    ) -> Any:
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".js",
            encoding="utf-8",
            delete=False,
        )
        try:
            handle.write(code)
            handle.close()
            result = self._command(
                [
                    "invoke",
                    "--session",
                    session_id,
                    "--ext-uuid",
                    "eda",
                    "--code-file",
                    handle.name,
                    "--timeout",
                    str(timeout_ms),
                ],
                timeout_ms=timeout_ms,
            )
            return result.value
        finally:
            Path(handle.name).unlink(missing_ok=True)

    def close_session(self, session_id: str, *, destroy: bool = True) -> Any:
        args = ["session", "close", "--session", session_id]
        if destroy:
            args.extend(["--destroy", "true"])
        return self._command(args, timeout_ms=30000).value

    def project_info(self, session_id: str) -> dict[str, Any]:
        value = self.invoke(
            session_id,
            "return await eda.dmt_Project.getCurrentProjectInfo();",
            timeout_ms=30000,
        )
        if not isinstance(value, dict):
            raise CliAdapterError("当前 EDA 会话没有已打开的工程")
        return value

    def export_netlist(self, session_id: str) -> dict[str, Any]:
        text = self.invoke(
            session_id,
            """
const info = await eda.dmt_Project.getCurrentProjectInfo();
if (!info?.data) throw new Error("No current project information");
const board = info.data.find((item) => item.schematic?.page?.length);
const page = board?.schematic?.page?.[0];
if (!page?.uuid) throw new Error("Project has no schematic page");
const tabId = await eda.dmt_EditorControl.openDocument(page.uuid);
if (!tabId) throw new Error("Schematic page did not open");
await new Promise((resolve) => setTimeout(resolve, 1500));
return await eda.sch_Netlist.getNetlist("JLCEDA");
""",
            timeout_ms=120000,
        )
        if not isinstance(text, str) or not text.strip():
            raise CliAdapterError("EDA 没有返回 JLCEDA 网表")
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CliAdapterError(f"JLCEDA 网表不是有效 JSON：{exc}") from exc
        if not isinstance(value, dict):
            raise CliAdapterError("JLCEDA 网表根节点不是对象")
        return value

    def export_bom_csv(self, session_id: str) -> str:
        value = self.invoke(
            session_id,
            """
const info = await eda.dmt_Project.getCurrentProjectInfo();
if (!info?.data) throw new Error("No current project information");
const board = info.data.find((item) => item.schematic?.page?.length);
const page = board?.schematic?.page?.[0];
if (!page?.uuid) throw new Error("Project has no schematic page");
await eda.dmt_EditorControl.openDocument(page.uuid);
await new Promise((resolve) => setTimeout(resolve, 1200));
const file = await eda.sch_ManufactureData.getBomFile("BOM", "csv");
if (!file) throw new Error("BOM export returned no file");
return await file.text();
""",
            timeout_ms=120000,
        )
        if not isinstance(value, str):
            raise CliAdapterError("BOM 导出结果不是文本")
        return value

    def export_pcb_facts(self, session_id: str) -> dict[str, Any]:
        value = self.invoke(session_id, _PCB_FACTS_JS, timeout_ms=300000)
        if not isinstance(value, dict):
            raise CliAdapterError("PCB 事实导出结果不是对象")
        return value

    def apply_trace_width(
        self,
        session_id: str,
        *,
        net: str,
        width_mil: float,
        confirmed: bool,
        wait_ms: int = 8000,
    ) -> dict[str, Any]:
        if not confirmed:
            raise CliAdapterError("修改走线宽度必须先得到用户明确批准（--confirm）")
        if not net or width_mil <= 0:
            raise CliAdapterError("网络名不能为空且宽度必须大于零")
        code = f"""
const net = {json.dumps(net, ensure_ascii=False)};
const width = {float(width_mil)};
const all = await eda.pcb_PrimitiveLine.getAll();
const targets = all.filter((line) => line.getState_Net() === net);
if (!targets.length) throw new Error("No copper lines found for net " + net);
const before = targets.map((line) => ({{
  id: line.getState_PrimitiveId(),
  width: line.getState_LineWidth(),
}}));
for (const line of targets) {{
  await eda.pcb_PrimitiveLine.modify(line.getState_PrimitiveId(), {{ lineWidth: width }});
}}
await eda.pcb_Document.save();
await new Promise((resolve) => setTimeout(resolve, {int(wait_ms)}));
const after = await Promise.all(before.map(async (entry) => {{
  const line = await eda.pcb_PrimitiveLine.get(entry.id);
  return {{ id: entry.id, width: line.getState_LineWidth() }};
}}));
const detailed = await eda.pcb_Drc.check(true, false, true);
const passed = await eda.pcb_Drc.check(true, false, false);
return {{
  net,
  requestedWidthMil: width,
  before,
  after,
  drcPassed: passed,
  drcViolationGroups: detailed.length,
}};
"""
        value = self.invoke(session_id, code, timeout_ms=max(120000, wait_ms + 60000))
        if not isinstance(value, dict):
            raise CliAdapterError("修改走线宽度没有返回结构化结果")
        return value

    def probe_project(
        self,
        session_id: str,
        *,
        project_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        doctor = self.doctor()
        info = self.project_info(session_id)
        netlist = self.export_netlist(session_id)
        bom = self.export_bom_csv(session_id)
        pcb = self.export_pcb_facts(session_id)
        provenance: dict[str, Any] = {
            "capturedAt": datetime.now(timezone.utc).isoformat(),
            "tool": "lceda-pro",
            "cliExecutable": self.executable,
            "doctor": doctor,
            "sessionId": session_id,
            "projectUuid": info.get("uuid"),
        }
        if project_dir is not None:
            root = Path(project_dir).resolve()
            if not root.exists():
                raise CliAdapterError(f"工程目录不存在：{root}")
            provenance["projectDirectory"] = str(root)
            provenance["projectTreeSha256"] = sha256_tree(root)
        return {
            "provenance": provenance,
            "projectInfo": info,
            "netlist": netlist,
            "bomCsv": bom,
            "pcb": pcb,
        }


_PCB_FACTS_JS = r"""
const info = await eda.dmt_Project.getCurrentProjectInfo();
if (!info?.data) throw new Error("No current project information");
const board = info.data.find((item) => item.pcb?.uuid);
if (!board?.pcb?.uuid) throw new Error("Project has no PCB document");
const tabId = await eda.dmt_EditorControl.openDocument(board.pcb.uuid);
if (!tabId) throw new Error("PCB document did not open");
await new Promise((resolve) => setTimeout(resolve, 1500));

const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const componentObjects = ids?.length
  ? await eda.pcb_PrimitiveComponent.get(ids)
  : [];
const components = [];
for (const component of componentObjects) {
  const id = component.getState_PrimitiveId();
  const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  components.push({
    id,
    designator: component.getState_Designator(),
    xMil: component.getState_X(),
    yMil: component.getState_Y(),
    rotation: component.getState_Rotation(),
    layer: component.getState_Layer(),
    pads: (pads || []).map((pad) => ({
      net: pad.getState_Net(),
      xMil: pad.getState_X(),
      yMil: pad.getState_Y(),
    })),
  });
}
const tracks = (await eda.pcb_PrimitiveLine.getAll()).map((line) => ({
  id: line.getState_PrimitiveId(),
  net: line.getState_Net(),
  layer: line.getState_Layer(),
  startXMil: line.getState_StartX(),
  startYMil: line.getState_StartY(),
  endXMil: line.getState_EndX(),
  endYMil: line.getState_EndY(),
  widthMil: line.getState_LineWidth(),
}));
const vias = (await eda.pcb_PrimitiveVia.getAll()).map((via) => ({
  id: via.getState_PrimitiveId(),
  net: via.getState_Net(),
  xMil: via.getState_X(),
  yMil: via.getState_Y(),
  holeDiameterMil: via.getState_HoleDiameter(),
  diameterMil: via.getState_Diameter(),
}));
await new Promise((resolve) => setTimeout(resolve, 2000));
const drcPassed = await eda.pcb_Drc.check(true, false, false);
return {
  projectUuid: info.uuid,
  pcbUuid: board.pcb.uuid,
  components,
  tracks,
  vias,
  drc: { passed: drcPassed },
};
"""

