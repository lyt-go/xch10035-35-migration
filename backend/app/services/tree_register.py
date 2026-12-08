"""古树登记领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

``run_action`` 额外承接“凭铭牌换号映射凭据实际核验 + 裁决旧号扫码查验能否
延续并回传铭牌管理”的跨模块场景动作，业务实现在铭牌迁移域。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.plaque_actions import dispatch_tree_action


class TreeRegisterService(BaseModuleService):
    MODULE = "tree_register"
    ENTITY = "古树档案"
    OPERATION_TERM = "确认建档"
    ACTION_HOLD = None
    LIST_FIELDS = ["古树编号", "树种名称", "树龄估算", "胸径CM", "树高M", "冠幅M", "保护等级", "备注说明"]
    REQUIRED_FIELDS = ["古树编号", "树种名称", "树龄估算"]
    STATUS_ORDER = ["待登记", "已建档", "濒危关注", "已死亡"]
    ACTION_RULES = {"确认建档": "已建档", "标记濒危": "濒危关注", "登记死亡": "已死亡"}
    NEGATIVE_ACTIONS = []

    SCENARIO_ACTIONS = {
        "核对换号映射凭据", "核验铭牌换号凭据", "核验换号映射", "核验映射凭据",
        "核对查验延续", "裁决查验", "核对谁能继续办理", "核对安装点办理",
    }

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action.strip() in self.SCENARIO_ACTIONS:
            return dispatch_tree_action(action, entry_id, context or {})
        return super().run_action(entry_id, action, context)
