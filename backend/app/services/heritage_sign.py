"""铭牌管理领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

除通用状态流转外，``run_action`` 额外分派铭牌换号迁移场景动作
（扫旧号、从铭牌列表申领查验、核对可领项、迁移续跑/重启、凭据核验），
这些动作由 ``app.services.plaque_migration`` 的独立 SQLite 表承载。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.plaque_actions import dispatch_heritage_action


class HeritageSignService(BaseModuleService):
    MODULE = "heritage_sign"
    ENTITY = "铭牌档案"
    OPERATION_TERM = "确认挂牌"
    ACTION_HOLD = None
    LIST_FIELDS = ["铭牌编号", "古树编号", "铭牌材质", "挂牌日期", "铭牌状态", "更换日期", "负责人", "备注说明"]
    REQUIRED_FIELDS = ["铭牌编号", "古树编号", "铭牌材质"]
    STATUS_ORDER = ["待挂牌", "完好", "破损", "已更换"]
    ACTION_RULES = {"确认挂牌": "完好", "标记破损": "破损", "更换铭牌": "已更换"}
    NEGATIVE_ACTIONS = []

    # 场景动作动词（经 /api/heritage_sign/{id}/actions 调用时也能驱动迁移域）
    SCENARIO_ACTIONS = {
        "扫描旧号", "扫码旧号", "扫码核验", "扫码",
        "申领查验", "领取查验", "认领查验", "从铭牌列表领取查验",
        "核对可领项", "可领核对", "核对实际可领", "查询可领项",
        "迁移铭牌编号", "启动铭牌迁移", "开始迁移",
        "续跑迁移", "继续迁移", "恢复转换", "重启迁移", "重新迁移",
        "核对换号映射凭据", "核验铭牌换号凭据", "核验换号映射", "核验映射凭据",
    }

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action.strip() in self.SCENARIO_ACTIONS:
            return dispatch_heritage_action(action, entry_id, context or {})
        return super().run_action(entry_id, action, context)
