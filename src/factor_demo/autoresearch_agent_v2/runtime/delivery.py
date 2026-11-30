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
    """Worker 上报的一条弱/不确定线索，与"显著性/完成度"解耦。

    这类线索通常(统计上)不显著，但仍可能是真实根因，按契约必须无损交给 Router，
    由 Router 结合多 Worker 互证、机制与效应量来判断，而不是在 Worker 侧丢弃。

    字段全部可选，鼓励但**不强制** worker 使用固定 key；未知字段保留，避免因格式
    细节导致有效弱线索被校验拒绝。
    """

    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)
    finding: str = ""
    """观察到的现象一句话描述（可缺省，由其它字段兜底）。"""
    channel: str = ""
    """涉及通道/通道族/范围（如 chamber_temp_z*, emissivity_*）。"""
    when: str = ""
    """时窗/工步/位置（如 step6 16-18.5s）。"""
    method: str = ""
    """用什么检测/统计方法发现。"""
    effect_size: str = ""
    """效应量或量级（尽量带单位，如 +2.5 degC、Cohen d=-3.1）。"""
    uncertainty: str = ""
    """不确定度/为何不足以定论（如 n=2、Bonferroni 后不显著）。"""
    why_inconclusive: str = ""
    """为何判为弱线索（但仍上报）。"""

    @model_validator(mode="before")
    @classmethod
    def _loosen(cls, value: object) -> object:
        """把任意形态的候选(字符串/任意 dict/超模型)收纳为 dict，不回绝。"""
        if isinstance(value, str):
            return {"finding": value}
        if isinstance(value, dict):
            return value
        return {"finding": str(value)}


class WorkerResult(BaseModel):
    """执行终止结果，不代表证据已经验收。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    outcome: Literal["completed", "failed", "blocked", "cancelled"]
    summary: str = Field(min_length=1)
    deliverables: list[Deliverable]
    limitations: list[str]
    candidates: list[Candidate] | list[object] = Field(default_factory=list)
    """弱/不确定线索清单（可与 outcome 无关）；必须上报，不允许以"不显著"为由丢弃。
    容忍字符串或任意对象，尽量无损保存，避免格式细节导致整体交付失败。"""
    tested: list[object] = Field(default_factory=list)
    """实际筛查过的空间/维度（覆盖集）；用于让"无异常/negative"可审计。"""
    detection_power: str = ""
    """本任务所用判定/检测方法的灵敏度与盲区：能可靠判定多大的效应、多短/多瞬时的
    信号；低于该灵敏度或落在盲区的信号无法判定。任何"排除/无异常"结论必须据此说明
    该阴性是否可信（不适用时写原因）。"""
    symptom_vs_rootcause: str = ""
    """区分"症状"与"根因"：最显著的异常通常是症状，明确说明根因证据来自症状之外的
    何处，以及为何不是把症状本身当根因（不适用时写原因）。"""
    falsifiers: list[object] = Field(default_factory=list)
    """能推翻本结论的可观测结果（证伪条件）；不必为空。"""


def validate_delivery(content: str, assignment: dict, workdir: Path) -> dict:
    """验证格式及引用，保持收集响应在通用输出上限内。"""
    if len(content.encode()) > 12_000:
        raise ValueError("交付记录超过 12000 字节；长内容请保存到产物")
    result = WorkerResult.model_validate_json(content)
    # 结构强制：有效性字段必须"显式出现"（即使为空也要写，促使 Worker 主动交代检测
    # 灵敏度/盲区、症状与根因之分、证伪条件），而不是靠模型自觉或事后文本审计。
    required = {"candidates", "tested", "detection_power", "symptom_vs_rootcause", "falsifiers"}
    present = set(json.loads(content))
    missing = sorted(required - present)
    if missing:
        raise ValueError(
            "交付缺少必需的有效性字段，请显式补充（可为空但要说明）："
            + "、".join(missing)
            + "。detection_power 说明方法能判定多大/多短的信号、盲区在哪；"
            "symptom_vs_rootcause 说明根因证据来自症状之外的何处；falsifiers 为证伪条件。"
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
        "detection_power": "",
        "symptom_vs_rootcause": "",
        "falsifiers": [],
    }
