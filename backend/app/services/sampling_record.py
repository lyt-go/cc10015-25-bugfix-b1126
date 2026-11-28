"""采样记录领域服务：采样入库时自动联动样品登记模块创建或更新对应样品记录。

采样写入必须关联到一次具有有效布设凭据的站位作业：

* 站位已布设（尚在等待开工）时，采样可以挂在布设凭据上，这是既有合规流程；
* 站位已作业时，采样必须挂在有效的开工作业回执上，且该回执引用的布设确认要早于开工；
* 站位待布设、已跳过，或布设凭据属于别的航次时，采样一律拒绝并标记为需重办。
"""
from __future__ import annotations

from typing import Any

from app.services import station_receipts as receipts
from app.services.base import BaseModuleService
from app.store import store

SAMPLE_ACTION = "记录采样"


class SamplingRecordService(BaseModuleService):
    MODULE = "sampling_record"
    ENTITY = "采样单"
    OPERATION_TERM = "记录采样"
    LIST_FIELDS = ["采样站位", "采样深度", "样品类型", "样品编号", "采样器型号", "采样人", "采样时间", "航次编号", "备注说明"]
    REQUIRED_FIELDS = ["采样站位", "采样深度", "样品类型"]
    STATUS_ORDER = ["待采样", "已采样", "已入库", "已废弃"]
    ACTION_RULES = {"记录采样": "已采样", "样品入库": "已入库", "废弃样品": "已废弃"}
    NEGATIVE_ACTIONS = ["废弃样品"]

    # 采样只能从待采样发起，已采样/已入库/已废弃都不能再写一次采样。
    ACTION_FROM_STATUSES = {SAMPLE_ACTION: ("待采样",)}

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message, _ = self.execute_action(entry_id, action, None)
        return entry, message

    def execute_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        context = context or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None

        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围", None

        station_no = str(entry.get("采样站位", ""))
        with store.named_lock(f"station-credential:{station_no}"):
            if action == SAMPLE_ACTION:
                # 采样回执重送必须先于状态校验：首次采样已把状态推进到「已采样」。
                replay = receipts.find_accepted_request(
                    receipts.request_id_from(context),
                    module=self.MODULE,
                    action=SAMPLE_ACTION,
                )
                if replay is not None and replay.get("sampling_id") == entry_id:
                    return entry, "采样已受理，返回原采样回执", receipts.enrich_receipt(replay)
                return self._record_sample(entry_id, entry, context)

            # 其他动作保持原流程：已采样 -> 已入库 / 已废弃。
            idempotent_key = f"{self.MODULE}:{entry_id}:{action}"
            if store.is_idempotent(idempotent_key):
                return None, f"动作「{action}」已执行，请勿重复操作", None

            entry["status"] = target
            entry["pending"] = target in ("待采样", "已采样")
            entry["abnormal"] = action in self.NEGATIVE_ACTIONS
            store.mark_idempotent(idempotent_key)

            if action == "样品入库":
                self._sync_to_registry(entry)
            return entry, f"{self.ENTITY}已{action}", None

    # ---------------------------------------------------------------- 记录采样
    def _record_sample(
        self, entry_id: int, entry: dict[str, Any], context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        idempotent_key = f"{self.MODULE}:{entry_id}:{SAMPLE_ACTION}"
        if store.is_idempotent(idempotent_key):
            return None, f"动作「{SAMPLE_ACTION}」已执行，请勿重复操作", None

        error = self.check_start_status(SAMPLE_ACTION, str(entry.get("status", "")))
        if error:
            receipt = self._reject(entry_id, entry, receipts.CODE_STATE, error, context)
            return None, error, receipt

        station_no = str(entry.get("采样站位", ""))
        request_voyage = receipts.context_voyage(context)
        record_voyage = receipts.record_voyage(entry)
        if request_voyage and record_voyage and request_voyage != record_voyage:
            error = (
                f"采样单标注航次「{record_voyage}」，与本次采样请求的航次"
                f"「{request_voyage}」不一致，不能用其他航次的站位凭据采样（需重办）"
            )
            receipt = self._reject(entry_id, entry, receipts.CODE_VOYAGE_MISMATCH, error, context)
            return None, error, receipt

        station, credential, error, code = self._resolve_station_credential(
            station_no, entry, context)
        if error:
            receipt = self._reject(entry_id, entry, code, error, context)
            return None, error, receipt

        # work_receipt 仅当凭证本身就是开工回执时才存在；布设凭据走既有已布设采样流程。
        work_receipt = credential if credential.get("action") == "开始作业" else None

        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=SAMPLE_ACTION,
            accepted=True,
            code=receipts.CODE_OK,
            message="采样已记录",
            sampling_id=entry_id,
            station_id=int(station.get("id", 0)),
            站位记录id=int(station.get("id", 0)),
            站位编号=station_no,
            航次编号=credential.get("航次编号"),
            样品编号=str(entry.get("样品编号", "")),
            请求号=receipts.request_id_from(context),
            # 采样写入所关联的凭据：优先开工作业回执，否则是布设凭据。
            work_receipt_id=(work_receipt or {}).get("receipt_id"),
            deployment_receipt_id=(credential.get("receipt_id")
                                   if credential.get("action") == "确认站位" else
                                   credential.get("confirmation_receipt_id")),
            station_receipt_id=credential.get("receipt_id"),
            credential_kind=("work_receipt" if work_receipt else "deployment_receipt"),
            before_status=entry.get("status"),
            after_status="已采样",
        )

        entry["status"] = "已采样"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["采样回执"] = receipt["receipt_id"]
        entry["sampling_receipt_id"] = receipt["receipt_id"]
        entry["站位凭据"] = credential.get("receipt_id")
        entry["站位开工作业回执"] = receipt.get("work_receipt_id")
        entry["航次编号"] = credential.get("航次编号")
        entry["需重办"] = False
        entry["重办原因"] = ""
        store.mark_idempotent(idempotent_key)

        return entry, f"{self.ENTITY}已记录采样", receipts.enrich_receipt(receipt)

    def _resolve_station_credential(
        self,
        station_no: str,
        sample: dict[str, Any],
        context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None, str]:
        """解析采样站位对应的有效凭据。

        返回 (站位记录, 凭据, 错误信息, 原因码)。同号站位按航次分别审查：
        优先匹配采样单指定的航次，绝不拿别的航次的布设记录来放行。
        """
        if not station_no:
            return None, None, "采样单未填写采样站位", receipts.CODE_SAMPLING_STATION

        rows = [r for r in store.rows("station_deploy")
                if str(r.get("站位编号", "")) == station_no]
        if not rows:
            return None, None, f"采样站位「{station_no}」未在站位布设中登记", receipts.CODE_SAMPLING_STATION

        requested_voyage = receipts.context_voyage(context) or receipts.record_voyage(
            sample)

        candidates = rows
        if requested_voyage:
            candidates = [
                r for r in rows
                if receipts.effective_station_voyage(r) == requested_voyage
            ]
            if not candidates:
                return None, None, (
                    f"站位编号「{station_no}」在航次「{requested_voyage}」下没有布设记录，"
                    "不能用其他航次的布设记录采样"), receipts.CODE_VOYAGE_MISMATCH
        elif len(rows) > 1:
            # 同号站位分属多个航次且未指定航次时，只接受唯一一个可判定凭据的站位记录。
            resolved = [r for r in rows if self._pick_credential(r, requested_voyage)[1]]
            if len(resolved) != 1:
                return None, None, (
                    f"站位编号「{station_no}」在多个航次下都有记录，采样单需注明航次编号"), \
                    receipts.CODE_VOYAGE_MISMATCH
            candidates = resolved

        last_error = ""
        last_code = receipts.CODE_SAMPLING_STATION
        for row in candidates:
            credential, error = self._pick_credential(row, requested_voyage)
            if error:
                last_error, last_code = error, receipts.CODE_SAMPLING_STATION
                continue
            return row, credential, None, receipts.CODE_OK
        return None, None, last_error, last_code

    def _pick_credential(
        self,
        station: dict[str, Any],
        requested_voyage: str | None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """为一条站位记录挑选可用的凭据：优先开工回执，其次布设凭据。"""
        status = str(station.get("status", ""))
        if status == "已跳过":
            return None, (
                f"采样站位「{station.get('站位编号', '')}」已跳过，不能采样（需重办）")
        if status == "待布设":
            return None, (
                f"采样站位「{station.get('站位编号', '')}」尚未布设，不能采样（需重办）")

        station_voyage = receipts.effective_station_voyage(station)
        if requested_voyage and station_voyage and requested_voyage != station_voyage:
            return None, (
                f"采样站位「{station.get('站位编号', '')}」属于航次「{station_voyage}」，"
                f"与采样单航次「{requested_voyage}」不一致（需重办）")

        if status == "已作业":
            work = receipts.find_receipt(station.get("work_receipt_id"))
            if work is None:
                # 存量已作业记录：取本记录最近一次受理的开工回执。
                accepted = receipts.work_receipts(int(station.get("id", 0)))
                work = accepted[-1] if accepted else None
            if work is None or not work.get("accepted"):
                return None, (
                    f"采样站位「{station.get('站位编号', '')}」缺少有效的开工作业回执，不能采样（需重办）")
            confirmation = receipts.find_receipt(work.get("confirmation_receipt_id"))
            if confirmation is None or not confirmation.get("accepted"):
                return None, (
                    f"采样站位「{station.get('站位编号', '')}」的开工作业回执没有关联有效确认依据（需重办）")
            if int(work.get("sequence", 0)) <= int(confirmation.get("sequence", 0)):
                return None, (
                    f"采样站位「{station.get('站位编号', '')}」的开工没有接续上确认（需重办）")
            if requested_voyage and receipts.record_voyage(work) not in (None, requested_voyage):
                return None, (
                    f"采样站位「{station.get('站位编号', '')}」的开工作业回执属于航次"
                    f"「{work.get('航次编号')}」，与采样单航次不一致（需重办）")
            return work, None

        # 已布设：既有合规流程——允许在合规已布设站位记录采样，凭据为布设回执。
        deployment = receipts.find_receipt(station.get("deployment_receipt_id"))
        if deployment is None:
            legacy = self._legacy_deployment_credential(station)
            deployment = legacy
        if deployment is None or not deployment.get("accepted"):
            return None, (
                f"采样站位「{station.get('站位编号', '')}」缺少有效布设凭据，不能采样（需重办）")
        if requested_voyage and receipts.record_voyage(deployment) not in (None, requested_voyage):
            return None, (
                f"采样站位「{station.get('站位编号', '')}」的布设凭据属于航次"
                f"「{deployment.get('航次编号')}」，与采样单航次不一致（需重办）")
        return deployment, None

    def _legacy_deployment_credential(
        self, station: dict[str, Any],
    ) -> dict[str, Any] | None:
        """为直接置为已布设的存量站位补一份绑定本记录的布设凭据。"""
        credited = receipts.find_receipt(station.get("legacy_credential_id"))
        if credited is not None:
            return credited
        # 同号站位在别的记录已有确认时，不允许用补登凭据蒙混过去。
        if receipts.has_foreign_confirmation(
                str(station.get("站位编号", "")), int(station.get("id", 0))):
            return None
        receipt = receipts.create_receipt(
            module="station_deploy",
            action="确认站位",
            accepted=True,
            code=receipts.CODE_OK,
            message="存量已布设站位补登布设凭据",
            station_id=int(station.get("id", 0)),
            站位记录id=int(station.get("id", 0)),
            站位编号=str(station.get("站位编号", "")),
            航次编号=receipts.effective_station_voyage(station),
            布设人=str(station.get("布设人", "")),
            legacy=True,
        )
        station["legacy_credential_id"] = receipt["receipt_id"]
        station["deployment_receipt_id"] = receipt["receipt_id"]
        station["布设凭据"] = receipt["receipt_id"]
        return receipt

    def _reject(
        self,
        entry_id: int,
        entry: dict[str, Any],
        code: str,
        message: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """采样被拒：记录未受理回执，并把采样单标记为需重办。"""
        # 拒绝不是「写了采样」，采样单状态保持待采样，但值班员能从需重办标记追踪。
        entry["需重办"] = True
        entry["重办原因"] = message
        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=SAMPLE_ACTION,
            accepted=False,
            code=code,
            message=message,
            sampling_id=entry_id,
            站位编号=str(entry.get("采样站位", "")),
            样品编号=str(entry.get("样品编号", "")),
            航次编号=receipts.context_voyage(context) or receipts.record_voyage(
                entry),
            请求号=receipts.request_id_from(context),
            before_status=entry.get("status"),
            after_status=entry.get("status"),
            needs_redo=True,
        )
        entry["重办回执"] = receipt["receipt_id"]
        return receipts.enrich_receipt(receipt)

    # ---------------------------------------------------------------- 样品登记联动
    def _sync_to_registry(self, entry: dict[str, Any]) -> None:
        """采样入库后自动在样品登记中创建或更新记录。"""
        sample_no = entry.get("样品编号", "")
        sample_type = entry.get("样品类型", "")
        station = entry.get("采样站位", "")

        # 查找是否已存在
        existing = store.find_one_by("sample_registry", "样品编号", sample_no)
        if existing:
            existing["status"] = "已登记"
            existing["pending"] = True
            existing["synced_from"] = "sampling_record"
        else:
            new_entry = {
                "样品编号": sample_no,
                "样品类型": sample_type,
                "采集站位": station,
                "保存方式": "待确认",
                "存放位置": "待分配",
                "登记人": entry.get("采样人", ""),
                "登记日期": entry.get("采样时间", ""),
                "备注说明": "由采样记录自动创建",
                "status": "待登记",
                "pending": True,
                "abnormal": False,
                "synced_from": "sampling_record",
            }
            store.append_row("sample_registry", new_entry)
