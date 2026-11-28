"""站位布设领域服务：布设站位需校验航次计划状态、气象海况和人员可用性。

站位状态必须按「待布设 -> 已布设 -> 已作业」顺序流转，已跳过的站位不能开工。
每次确认/开工/采样都会写一条回执（见 :mod:`app.services.station_receipts`），
开工回执必须引用同一站位记录、同一航次、且先于此前的布设凭据；没有布设凭据、
凭据属于别的航次或该站位已被跳过时，一律拒绝开工。
"""
from __future__ import annotations

from typing import Any

from app.services import station_receipts as receipts
from app.services.base import BaseModuleService
from app.store import store

# 状态流转的起点约束：不允许从中间状态跳级，也不允许从已结束状态回退。
CONFIRM = "确认站位"
START_WORK = "开始作业"
SKIP = "跳过站位"

DEPLOYED = "已布设"
WORKED = "已作业"
SKIPPED = "已跳过"
PENDING = "待布设"


class StationDeployService(BaseModuleService):
    MODULE = "station_deploy"
    ENTITY = "站位记录"
    OPERATION_TERM = "确认站位"
    LIST_FIELDS = ["站位编号", "经纬度坐标", "水深数据", "采样类型", "计划作业时间", "实际作业时间", "布设人", "航次编号", "备注说明"]
    REQUIRED_FIELDS = ["站位编号", "经纬度坐标", "水深数据"]
    STATUS_ORDER = ["待布设", "已布设", "已作业", "已跳过"]
    ACTION_RULES = {"确认站位": "已布设", "开始作业": "已作业", "跳过站位": "已跳过"}
    NEGATIVE_ACTIONS = ["跳过站位"]

    # 关键防线：只有「待布设」能确认，只有「已布设」能开工，已跳过/已作业都不能再开工。
    ACTION_FROM_STATUSES = {
        CONFIRM: (PENDING,),
        START_WORK: (DEPLOYED,),
        SKIP: (PENDING, DEPLOYED),
    }

    # ---------------------------------------------------------------- 动作入口
    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry, message, _ = self.execute_action(entry_id, action, context)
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

        # 同一站位编号跨航次共用一把锁：确认、开工、采样对凭据的读改写必须是原子的，
        # 否则「领队补报确认」与「采样员同时开工」会互相穿插。
        station_no = str(entry.get("站位编号", ""))
        with store.named_lock(f"station-credential:{station_no}"):
            replay, conflict = self._replay(action, entry_id, context)
            if conflict:
                error = "请求号已被另一次站位作业使用，不能用于当前站位"
                receipt = self._reject(
                    entry_id, entry, action, receipts.CODE_DUPLICATE, error, context)
                return None, error, receipt
            if replay is not None:
                if action == START_WORK:
                    message = (
                        f"开工请求已受理并返回原作业回执 {replay['receipt_id']}，"
                        f"实际作业时间保持 {replay.get('实际作业时间', '')}"
                    )
                else:
                    message = f"动作「{action}」已受理，返回原回执 {replay['receipt_id']}"
                return entry, message, receipts.enrich_receipt(replay)
            if action == CONFIRM:
                return self._confirm(entry_id, entry, context)
            if action == START_WORK:
                return self._start_work(entry_id, entry, context)
            return self._skip(entry_id, entry, context)

    def _replay(
        self,
        action: str,
        requested_id: int,
        context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, bool]:
        """回执丢失后的重送：命中同一请求号已受理的回执即原样返回。

        返回 (原回执, 是否请求号被别的站位占用)。此检查先于状态校验执行——首次开工
        已把状态推进到「已作业」，若先查状态会把重送误判成“已作业不能再开工”。
        """
        request_id = receipts.request_id_from(context)
        if not request_id:
            return None, False
        replay = receipts.find_accepted_request(
            request_id, module=self.MODULE, action=action)
        if replay is None:
            return None, False
        if replay.get("station_id") != requested_id:
            return None, True
        return replay, False

    # ---------------------------------------------------------------- 确认站位
    def _confirm(
        self, entry_id: int, entry: dict[str, Any], context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        error = self.check_start_status(CONFIRM, str(entry.get("status", "")))
        if error:
            receipt = self._reject(entry_id, entry, CONFIRM, receipts.CODE_STATE, error, context)
            return None, error, receipt

        idempotent_key = f"{self.MODULE}:{entry_id}:{CONFIRM}"
        if store.is_idempotent(idempotent_key):
            return None, f"动作「{CONFIRM}」已执行，请勿重复操作", None

        # 站位布设前置条件：检查航次计划是否已批准
        if not any(r.get("status") == "已批准" for r in store.rows("cruise_plan")):
            error = "航次计划尚未批准，无法布设站位"
            receipt = self._reject(entry_id, entry, CONFIRM, receipts.CODE_STATE, error, context)
            return None, error, receipt

        voyage = receipts.context_voyage(context) or receipts.effective_station_voyage(entry)
        if voyage and not receipts.record_voyage(entry):
            # 航次上下文落到记录上，后续开工/采样据此判断是否同一航次。
            entry["航次编号"] = voyage

        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=CONFIRM,
            accepted=True,
            code=receipts.CODE_OK,
            message="站位已确认布设",
            station_id=entry_id,
            站位记录id=entry_id,
            站位编号=str(entry.get("站位编号", "")),
            航次编号=voyage,
            布设人=str(entry.get("布设人", "")),
            请求号=receipts.request_id_from(context),
            before_status=entry.get("status"),
            after_status=DEPLOYED,
        )

        entry["status"] = DEPLOYED
        entry["pending"] = True
        entry["abnormal"] = False
        entry["deployment_receipt_id"] = receipt["receipt_id"]
        entry["布设凭据"] = receipt["receipt_id"]
        entry["布设序号"] = receipt["sequence"]
        entry["确认时间"] = receipt["created_at"]
        entry["action_timestamp"] = receipt["created_at"]
        store.mark_idempotent(idempotent_key)

        return entry, f"{self.ENTITY}已{CONFIRM}", receipts.enrich_receipt(receipt)

    # ---------------------------------------------------------------- 开始作业
    def _start_work(
        self, entry_id: int, entry: dict[str, Any], context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        # 根因防线：待布设 / 已跳过 / 已作业都拒绝开工。
        current = str(entry.get("status", ""))
        if current == SKIPPED:
            error = "站位已跳过，不能开始作业"
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_SKIPPED, error, context)
            return None, error, receipt
        if current == PENDING:
            error = "站位尚未布设，需先执行确认站位"
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_NOT_DEPLOYED, error, context)
            return None, error, receipt
        error = self.check_start_status(START_WORK, current)
        if error:
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_STATE, error, context)
            return None, error, receipt

        idempotent_key = f"{self.MODULE}:{entry_id}:{START_WORK}"
        if store.is_idempotent(idempotent_key):
            error = f"动作「{START_WORK}」已执行，请勿重复操作"
            return None, error, None

        # 站位作业前置条件：检查是否有恶劣海况
        if any(r.get("status") == "恶劣海况" for r in store.rows("weather_obs")):
            error = "当前存在恶劣海况标记，无法开始站位作业"
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_STATE, error, context)
            return None, error, receipt

        # 检查布设人是否可用（受排班和潜水影响）
        deployer = entry.get("布设人", "")
        if deployer:
            for crew in store.find_by("crew_schedule", "队员姓名", deployer):
                if crew.get("unavailable") or crew.get("diving_aborted"):
                    error = f"布设人「{deployer}」当前不可用（受排班/潜水中止影响）"
                    receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_STATE, error, context)
                    return None, error, receipt

        # 凭据校验：必须存在同一站位记录、同一航次、先于本次开工的布设凭据。
        credential, error = self._resolve_deployment_credential(entry, context)
        if error:
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_NO_CREDENTIAL, error, context)
            return None, error, receipt

        voyage = receipts.record_voyage(credential)
        requested_voyage = receipts.context_voyage(context)
        if requested_voyage and voyage and requested_voyage != voyage:
            error = (
                f"站位记录属于航次「{voyage}」，与开工请求的航次「{requested_voyage}」不一致，"
                "不能用其他航次的布设记录开工"
            )
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_VOYAGE_MISMATCH, error, context, credential=credential)
            return None, error, receipt

        # 开工必须接续确认：凭据已受理，且凭据序号严格早于本次开工。
        # 序号从 store 严格递增分配，因此“确认先于开工”是可判定的事实，
        # 而不是依赖同秒时间戳或跨记录猜测。
        confirmation_precedes = int(credential.get("sequence", 0)) < store.peek_sequence()
        if not confirmation_precedes:
            error = "开工没有接续上有效的布设确认，请重新确认站位后再开工"
            receipt = self._reject(entry_id, entry, START_WORK, receipts.CODE_CREDENTIAL_INVALID, error, context, credential=credential)
            return None, error, receipt

        work_time = str(context.get("actual_time") or "").strip() or receipts.now_iso()
        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=START_WORK,
            accepted=True,
            code=receipts.CODE_OK,
            message="站位开始作业",
            station_id=entry_id,
            站位记录id=entry_id,
            站位编号=str(entry.get("站位编号", "")),
            航次编号=voyage,
            confirmation_receipt_id=credential["receipt_id"],
            confirmation_linked=True,
            confirmation_precedes_work=True,
            确认时间=credential.get("created_at"),
            布设人=str(entry.get("布设人", "")),
            请求号=receipts.request_id_from(context),
            实际作业时间=work_time,
            before_status=entry.get("status"),
            after_status=WORKED,
        )

        entry["status"] = WORKED
        entry["pending"] = False
        entry["abnormal"] = False
        entry["work_receipt_id"] = receipt["receipt_id"]
        entry["开工作业回执"] = receipt["receipt_id"]
        entry["确认依据回执"] = credential["receipt_id"]
        entry["实际作业时间"] = work_time
        entry["开工时间"] = receipt["created_at"]
        entry["action_timestamp"] = receipt["created_at"]
        if voyage:
            entry["航次编号"] = voyage
        store.mark_idempotent(idempotent_key)

        # 作业凭据更新后，之前因没有有效凭据而需重办的采样继续标记为需重办，
        # 由采样员按回执中的 sampling_to_redo 重办；这里只做提示，不改采样状态。
        return entry, f"{self.ENTITY}已{START_WORK}", receipts.enrich_receipt(receipt)

    # ---------------------------------------------------------------- 跳过站位
    def _skip(
        self, entry_id: int, entry: dict[str, Any], context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        error = self.check_start_status(SKIP, str(entry.get("status", "")))
        if error:
            receipt = self._reject(entry_id, entry, SKIP, receipts.CODE_STATE, error, context)
            return None, error, receipt

        idempotent_key = f"{self.MODULE}:{entry_id}:{SKIP}"
        if store.is_idempotent(idempotent_key):
            return None, f"动作「{SKIP}」已执行，请勿重复操作", None

        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=SKIP,
            accepted=True,
            code=receipts.CODE_OK,
            message="站位已跳过",
            station_id=entry_id,
            站位记录id=entry_id,
            站位编号=str(entry.get("站位编号", "")),
            航次编号=receipts.effective_station_voyage(entry),
            请求号=receipts.request_id_from(context),
            before_status=entry.get("status"),
            after_status=SKIPPED,
        )

        entry["status"] = SKIPPED
        entry["pending"] = False
        entry["abnormal"] = True
        entry["action_timestamp"] = receipt["created_at"]
        store.mark_idempotent(idempotent_key)
        return entry, f"{self.ENTITY}已{SKIP}", receipts.enrich_receipt(receipt)

    # ---------------------------------------------------------------- 凭据解析
    def _resolve_deployment_credential(
        self, entry: dict[str, Any], context: dict[str, Any], *, mint_legacy: bool = True,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """解析本记录自己的布设凭据。

        只认本记录（station_id）的凭据，绝不按站位编号去别的航次记录里借用；
        这是「甲航次的布设记录不能使乙航次开始作业」的关键。
        """
        entry_id = int(entry.get("id", 0))
        credential = receipts.find_receipt(entry.get("deployment_receipt_id"))
        if credential is None:
            if not mint_legacy:
                # 只读场景（可作业列表）：不写台账，存量记录按同样规则判定是否可补登。
                if str(entry.get("status", "")) not in (DEPLOYED, WORKED):
                    return None, "站位缺少有效布设凭据"
                if receipts.has_foreign_confirmation(
                        str(entry.get("站位编号", "")), entry_id):
                    return None, "站位缺少有效布设凭据"
                return {"legacy": True, "station_id": entry_id, "accepted": True}, None
            # 历史数据/直接置为已布设的存量记录：仅在记录本身已处于已布设时补一份
            # 明确绑定本记录与航次的凭据，绝不跨记录补发。
            legacy = self._legacy_credential(entry)
            if legacy is not None:
                entry["deployment_receipt_id"] = legacy["receipt_id"]
                entry["布设凭据"] = legacy["receipt_id"]
                return legacy, None
            return None, "站位缺少有效布设凭据，需先确认站位后再开始作业"

        if credential.get("module") != self.MODULE or credential.get("action") != CONFIRM:
            return None, "站位布设凭据类型不正确，需重新确认站位"
        if not credential.get("accepted"):
            return None, "站位布设凭据未受理，需重新确认站位"
        if credential.get("station_id") != entry_id:
            return None, "布设凭据不属于当前站位记录，不能跨记录开工"

        credential_voyage = receipts.record_voyage(credential)
        record_voyage = receipts.effective_station_voyage(entry)
        if credential_voyage and record_voyage and credential_voyage != record_voyage:
            return None, (
                f"布设凭据属于航次「{credential_voyage}」，当前站位记录属于航次"
                f"「{record_voyage}」，不能用其他航次的布设记录开工"
            )

        requested_voyage = receipts.context_voyage(context)
        if requested_voyage and credential_voyage and requested_voyage != credential_voyage:
            return None, (
                f"布设凭据属于航次「{credential_voyage}」，与开工请求的航次"
                f"「{requested_voyage}」不一致"
            )
        return credential, None

    def _legacy_credential(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        """为存量「已布设」记录补一份绑定本记录的凭据，兼容旧数据与既有流程。

        注意：若同号站位在**别的航次**已有确认回执，则不再补登——乙航次不能用甲航次
        的布设记录开工，必须自己重新确认。
        """
        if str(entry.get("status", "")) not in (DEPLOYED, WORKED):
            return None
        if entry.get("deployment_receipt_id"):
            return None
        credited = receipts.find_receipt(entry.get("legacy_credential_id"))
        if credited is not None:
            return credited
        voyage = receipts.effective_station_voyage(entry)
        if receipts.has_foreign_confirmation(
                str(entry.get("站位编号", "")), int(entry.get("id", 0))):
            return None
        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=CONFIRM,
            accepted=True,
            code=receipts.CODE_OK,
            message="存量已布设站位补登布设凭据",
            station_id=int(entry.get("id", 0)),
            站位记录id=int(entry.get("id", 0)),
            站位编号=str(entry.get("站位编号", "")),
            航次编号=voyage,
            布设人=str(entry.get("布设人", "")),
            legacy=True,
        )
        entry["legacy_credential_id"] = receipt["receipt_id"]
        return receipt

    # ---------------------------------------------------------------- 回执/详情
    def _reject(
        self,
        entry_id: int,
        entry: dict[str, Any],
        action: str,
        code: str,
        message: str,
        context: dict[str, Any],
        credential: dict[str, Any] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """记录一条未受理回执，让失败也能被点位详情追溯。"""
        field_map = {
            "station_id": entry_id,
            "站位记录id": entry_id,
            "站位编号": str(entry.get("站位编号", "")),
            "航次编号": receipts.context_voyage(context) or receipts.effective_station_voyage(entry),
            "请求号": receipts.request_id_from(context),
            "before_status": entry.get("status"),
            "after_status": entry.get("status"),
            "confirmation_receipt_id": (
                credential.get("receipt_id") if credential
                else entry.get("deployment_receipt_id")),
            "confirmation_linked": False,
            "confirmation_precedes_work": False,
        }
        field_map.update(extra)
        receipt = receipts.create_receipt(
            module=self.MODULE,
            action=action,
            accepted=False,
            code=code,
            message=message,
            **field_map,
        )
        return receipts.enrich_receipt(receipt)

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        """站位详情附带全部回执，值班员可直接核对开工回执关联的确认依据。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        detail = dict(entry)
        detail["receipts"] = receipts.all_receipts_for_display(entry_id)
        detail["deployment_receipt"] = receipts.enrich_receipt(
            receipts.find_receipt(entry.get("deployment_receipt_id")))
        detail["work_receipt"] = receipts.enrich_receipt(
            receipts.find_receipt(entry.get("work_receipt_id")))
        detail["confirmation_evidence"] = detail["work_receipt"].get("confirmation") \
            if detail["work_receipt"] else detail["deployment_receipt"]
        detail["sampling_to_redo"] = receipts.sampling_redo_entries(
            str(entry.get("站位编号", "")), receipts.effective_station_voyage(entry))
        return detail

    def get_operable_stations(self) -> list[dict[str, Any]]:
        """返回当前可作业的站位列表：只有已布设且凭据有效的站位可以开工。"""
        weather_rows = store.rows("weather_obs")
        severe = any(r.get("status") == "恶劣海况" for r in weather_rows)
        operable = []
        for r in list(store.rows(self.MODULE)):
            if r.get("status") != DEPLOYED:
                continue
            credential, error = self._resolve_deployment_credential(r, {}, mint_legacy=False)
            if error:
                continue
            if severe:
                r["weather_blocked"] = True
                r["weather_block_reason"] = "当前存在恶劣海况标记"
            deployer = r.get("布设人", "")
            if deployer:
                for crew in store.find_by("crew_schedule", "队员姓名", deployer):
                    if crew.get("unavailable") or crew.get("diving_aborted"):
                        r["crew_blocked"] = True
                        r["crew_block_reason"] = f"布设人{deployer}不可用"
            operable.append(r)
        return operable
