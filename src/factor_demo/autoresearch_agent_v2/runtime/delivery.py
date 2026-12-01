"""验证 Worker 交付清单、状态与实际产物引用。"""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Deliverable(BaseModel):
    """当前 Assignment 的一个交付项。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    id: str
    status: Literal["provided", "unavailable"]
    content: str = Field(min_length=1)
    artifact_refs: list[str]


class Candidate(BaseModel):
    """一条弱/不确定线索，与"显著性/完成度"解耦。

    这类线索通常(统计上)不显著，但仍可能是真实根因，按契约必须无损交给 Router，
    由 Router 结合多 Worker 互证、机制与效应量判断，而不是在 Worker 侧丢弃。
    只保留 3 个紧凑键，避免自由文本膨胀；未知字段保留，容忍字符串等宽松形态。
    """

    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)
    scope: str = ""
    """对象/范围（通道、族、维度，如 chamber_temp_z*）。"""
    evidence: str = ""
    """关键证据一句话：时窗 + 数值/效应量(+单位) + 方法。"""
    why_uncertain: str = ""
    """为何判为弱/不确定（如 n=2、不显著、仅单源），但仍上报。"""

    @model_validator(mode="before")
    @classmethod
    def _loosen(cls, value: object) -> object:
        """把任意形态的候选(字符串/任意 dict)收纳为 dict，不回绝。"""
        if isinstance(value, str):
            return {"evidence": value}
        if isinstance(value, dict):
            return value
        return {"evidence": str(value)}


class WorkerResult(BaseModel):
    """执行终止结果，不代表证据已经验收。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    outcome: Literal["completed", "failed", "blocked", "cancelled"]
    summary: str = Field(min_length=1)
    deliverables: list[Deliverable]
    limitations: list[str]
    candidates: list[Candidate] | list[object] = Field(default_factory=list)
    """弱/不确定线索清单（每条 scope/evidence/why_uncertain）；必须上报，不允许以
    "不显著"为由丢弃。容忍字符串或任意对象，尽量无损保存。"""
    tested: list[object] = Field(default_factory=list)
    """实际筛查过的空间/维度（简短覆盖集）；用于让"无异常/negative"可审计。"""
    validity_note: str = ""
    """可选短注（一两句）：方法灵敏度/盲区，或症状与根因之分。不是必填长文。"""


def validate_delivery(content: str, assignment: dict, workdir: Path) -> dict:
    """验证格式及引用，保持收集响应在通用输出上限内。"""
    if len(content.encode()) > 32_000:
        raise ValueError("交付记录超过 32000 字节；更长的内容请保存到产物并引用")
    result = WorkerResult.model_validate_json(content)
    # 结构强制：candidates 与 tested 必须显式出现（可为空），促使 Worker 主动上报弱
    # 线索与筛查覆盖，而不是靠模型自觉或事后文本审计。
    required = {"candidates", "tested"}
    present = set(json.loads(content))
    missing = sorted(required - present)
    if missing:
        raise ValueError(
            "交付缺少必需字段，请显式补充（可为空但要写出）："
            + "、".join(missing)
            + "。candidates 每条含 scope/evidence/why_uncertain；tested 写明筛查覆盖空间。"
        )
    expected = {item["id"] for item in assignment["deliver_list"]}
    actual = [item.id for item in result.deliverables]
    if len(actual) != len(expected) or set(actual) != expected:
        raise ValueError("每个已分配的交付 ID 必须恰好出现一次")
    if result.outcome == "completed" and any(
        item.status != "provided" for item in result.deliverables
    ):
        raise ValueError("completed 要求全部交付项为 provided")
    root = workdir.resolve(strict=True)
    for item in result.deliverables:
        for reference in item.artifact_refs:
            path = Path(reference)
            path = (root / path).resolve(strict=True) if not path.is_absolute() else path.resolve(
                strict=True
            )
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("产物引用必须指向真实存在的授权工作目录文件")
    return result.model_dump(mode="json")


def terminal_result(assignment: dict, outcome: str, reason: str) -> dict:
    """宿主异常终止时保留每个交付 ID，不冒称已经交付。"""
    return {
        "outcome": outcome,
        "summary": reason[:1000],
        "deliverables": [
            {"id": item["id"], "status": "unavailable", "content": "执行已终止，原因见 summary。",
             "artifact_refs": []}
            for item in assignment["deliver_list"]
        ],
        "limitations": ["执行已终止；已写入的文件和会话检查点仍保留，交付内容需重新核对。"],
        "candidates": [],
        "tested": [],
        "validity_note": "",
    }
