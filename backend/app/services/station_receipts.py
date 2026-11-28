"""站位作业回执台账。

站位「确认 -> 开工 -> 采样」是一条有先后顺序的作业链，回执是这条链上的凭据：

* 确认站位生成**布设凭据**（deployment receipt），记录确认发生在哪个航次的哪个站位；
* 开始作业生成**开工作业回执**（work receipt），必须引用一份此前已受理的布设凭据；
* 记录采样生成**采样回执**，必须引用一次有效的站位作业（或其布设凭据）。

台账只追加不覆盖：同一次请求重送时命中原回执，既不会重复开工，也不会改写首次记录的
实际作业时间。所有比对都使用 ``store.next_sequence()`` 分配的严格递增序号，避免同一
秒内的操作无法判先后。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from app.store import store

RECEIPTS_MODULE = "operation_receipt"

# 站位作业链上出现过问题的回执原因码，供接口和前端判断后续处理方式。
CODE_OK = "OK"
CODE_STATE = "STATION_STATE_INVALID"
CODE_NOT_DEPLOYED = "STATION_NOT_DEPLOYED"
CODE_SKIPPED = "STATION_SKIPPED"
CODE_NO_CREDENTIAL = "STATION_CREDENTIAL_MISSING"
CODE_CREDENTIAL_INVALID = "STATION_CREDENTIAL_INVALID"
CODE_VOYAGE_MISMATCH = "STATION_VOYAGE_MISMATCH"
CODE_DUPLICATE = "DUPLICATE_REQUEST"
CODE_SAMPLING_STATION = "SAMPLING_STATION_INVALID"
CODE_SAMPLING_RECEIPT = "SAMPLING_WORK_RECEIPT_INVALID"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_voyage(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


VOYAGE_KEYS = ("航次编号", "航次", "voyage", "cruise_no", "cruise_id")


def record_voyage(row: dict[str, Any]) -> str | None:
    """从记录里读取航次标识，兼容中英文字段名。"""
    for key in VOYAGE_KEYS:
        voyage = normalize_voyage(row.get(key))
        if voyage:
            return voyage
    return None


def receipts() -> list[dict[str, Any]]:
    return store.rows(RECEIPTS_MODULE)


def station_lock(station_no: str) -> threading.Lock:
    """同一站位编号（跨航次）的确认、开工、采样共用一把锁，保证校验与写入原子。"""
    return store.named_lock(f"station-credential:{station_no}")


def find_receipt(receipt_id: Any) -> dict[str, Any] | None:
    if not receipt_id:
        return None
    for row in receipts():
        if row.get("receipt_id") == receipt_id:
            return row
    return None


def find_accepted_request(
    request_id: Any,
    *,
    module: str | None = None,
    action: str | None = None,
) -> dict[str, Any] | None:
    """查找同一请求已经受理的回执；只用于幂等重送，不命中失败回执。"""
    if not request_id:
        return None
    for row in receipts():
        if row.get("request_id") != request_id:
            continue
        if module is not None and row.get("module") != module:
            continue
        if action is not None and row.get("action") != action:
            continue
        if row.get("accepted"):
            return row
    return None


def create_receipt(
    *,
    module: str,
    action: str,
    accepted: bool,
    code: str,
    message: str,
    **fields: Any,
) -> dict[str, Any]:
    """追加一条回执，返回包含业务回执号的记录。"""
    sequence = store.next_sequence()
    receipt = {
        "receipt_id": f"RCPT-{sequence:06d}",
        "sequence": sequence,
        "module": module,
        "action": action,
        "accepted": accepted,
        "ok": accepted,
        "code": code,
        "message": message,
        "created_at": now_iso(),
        "needs_redo": not accepted,
    }
    receipt.update(fields)
    # 中文键便于值班员阅读，英文键供代码按请求号/航次做幂等与归属判断，两者保持同步。
    if "请求号" in receipt:
        receipt["request_id"] = receipt["请求号"]
    if "航次编号" in receipt:
        receipt["voyage"] = receipt["航次编号"]
    if "站位编号" in receipt:
        receipt["station_no"] = receipt["站位编号"]
    return store.append_row(RECEIPTS_MODULE, receipt)


def request_id_from(context: dict[str, Any] | None) -> str | None:
    if not context:
        return None
    value = context.get("request_id")
    text = str(value or "").strip()
    return text or None


def context_voyage(context: dict[str, Any] | None) -> str | None:
    if not context:
        return None
    return normalize_voyage(context.get("voyage"))


def effective_station_voyage(entry: dict[str, Any]) -> str | None:
    """站位所属航次：优先记录字段，其次布设凭据上固化的航次。"""
    voyage = record_voyage(entry)
    if voyage:
        return voyage
    deployment = find_receipt(entry.get("deployment_receipt_id"))
    if deployment:
        return record_voyage(deployment)
    return None


def station_receipts(station_id: int) -> list[dict[str, Any]]:
    return [row for row in receipts() if row.get("station_id") == station_id]


def has_foreign_confirmation(station_no: str, record_id: int) -> bool:
    """同一站位编号是否已在**另一条站位记录**上被确认过。

    用于兼容存量数据时防止“甲航次的布设记录”被当作乙航次的依据：同号站位只要在
    别的记录上有已受理的确认回执，当前记录就必须自行确认，不能靠补登蒙混过渡。
    航次标识缺失时同样按“别的记录已确认”处理，宁可要求重新确认也不跨记录放行。
    """
    for row in receipts():
        if row.get("module") != "station_deploy":
            continue
        if row.get("action") != "确认站位" or not row.get("accepted"):
            continue
        if int(row.get("station_id") or 0) == int(record_id):
            continue
        if str(row.get("站位编号", "")) == str(station_no):
            return True
    return False


def work_receipts(station_id: int) -> list[dict[str, Any]]:
    return [
        row for row in receipts()
        if row.get("station_id") == station_id
        and row.get("action") == "开始作业"
        and row.get("accepted")
    ]


def sampling_redo_entries(station_no: str, voyage: str | None) -> list[dict[str, Any]]:
    """列出该站位（同航次优先）下被标记需重办的采样单。"""
    result: list[dict[str, Any]] = []
    for row in store.rows("sampling_record"):
        if str(row.get("采样站位", "")) != str(station_no):
            continue
        row_voyage = record_voyage(row)
        if voyage and row_voyage and row_voyage != voyage:
            continue
        if not row.get("需重办"):
            continue
        result.append({
            "采样单": row.get("id"),
            "样品编号": row.get("样品编号", ""),
            "采样站位": row.get("采样站位", ""),
            "航次编号": row_voyage,
            "原因": row.get("重办原因", ""),
            "采样回执": row.get("sampling_receipt_id"),
        })
    return result


def enrich_receipt(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """补全回执的可读信息，尤其是开工回执关联的确认依据与需重办的采样。"""
    if not receipt:
        return None
    public = dict(receipt)
    if receipt.get("action") == "开始作业":
        confirmation = find_receipt(receipt.get("confirmation_receipt_id"))
        public["confirmation"] = dict(confirmation) if confirmation else None
        # 中文别名，方便从站位详情直接核对。
        public["确认依据回执"] = receipt.get("confirmation_receipt_id")
        public["接续确认"] = bool(receipt.get("confirmation_linked"))
        public["确认先于开工"] = bool(receipt.get("confirmation_precedes_work"))
        redo = sampling_redo_entries(
            str(receipt.get("站位编号", "")), receipt.get("航次编号"))
        public["sampling_to_redo"] = redo
        public["需重办采样"] = redo
    return public


def all_receipts_for_display(station_id: int) -> list[dict[str, Any]]:
    return [enrich_receipt(row) for row in station_receipts(station_id) if row]
