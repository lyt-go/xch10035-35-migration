"""把铭牌换号场景动作接入既有通用动作接口（/api/{module}/{id}/actions）。

通用动作路由会在 ``context`` 里携带 ranger/code/credential/claim_id 等字段；
这里把中文动作动词分派到 ``plaque_migration`` 领域服务。注意：场景动作写的是
铭牌域独立表，不能放在 ``store.edit`` 的 SQLite 事务里，因此各模块服务在
``run_action`` 重写中先判断场景动词、直接走本分派，普通状态流转仍走基类。
"""
from __future__ import annotations

from typing import Any

from app.services.plaque_migration import (
    SCENARIO,
    PlaqueError,
    plaque_service,
)

SCAN_VERBS = {"扫描旧号", "扫码旧号", "扫码核验", "扫码"}
CLAIM_VERBS = {"申领查验", "领取查验", "认领查验", "从铭牌列表领取查验"}
CLAIMABLE_VERBS = {"核对可领项", "可领核对", "核对实际可领", "查询可领项"}
MIGRATE_START_VERBS = {"迁移铭牌编号", "启动铭牌迁移", "开始迁移"}
MIGRATE_RESUME_VERBS = {"续跑迁移", "继续迁移", "恢复转换"}
MIGRATE_RESTART_VERBS = {"重启迁移", "重新迁移"}
VERIFY_VERBS = {"核对换号映射凭据", "核验铭牌换号凭据", "核验换号映射", "核验映射凭据"}
ADJUDICATE_VERBS = {"核对查验延续", "裁决查验", "核对谁能继续办理", "核对安装点办理"}


def _ok(entry: dict[str, Any], message: str) -> tuple[dict[str, Any], str]:
    return entry, message


def _fail(exc: PlaqueError) -> tuple[None, str]:
    return None, exc.message


def _code_from_context(entry: dict[str, Any] | None, context: dict[str, Any],
                       field: str = "铭牌编号") -> str | None:
    code = context.get("code")
    if code:
        return str(code)
    if entry:
        value = entry.get(field)
        if value:
            return str(value)
    return None


def dispatch_heritage_action(action: str, entry_id: int,
                             context: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """铭牌管理模块的场景动作分派。entry 为 heritage_sign 行（可能为 None）。"""
    try:
        from app.store import store
        entry = store.find("heritage_sign", entry_id)
        verb = action.strip()
        ranger = context.get("ranger") or context.get("actor") \
            or (entry or {}).get("负责人") or "现场巡护员"
        code = _code_from_context(entry, context) or SCENARIO["old_code"]
        at = context.get("at") or context.get("scanned_at")

        if verb in SCAN_VERBS:
            result = plaque_service.inspections.open_claim(
                code=code, ranger=str(ranger), at=at,
                item_type=context.get("item_type"), source="scan",
                tree_code=context.get("tree_code") or (entry or {}).get("古树编号"),
                install_point=context.get("install_point"),
                strict=bool(context.get("strict")))
            claim = result["claim"]
            conflict = result.get("conflict")
            message = (f"已扫 {code}，{claim['ranger']} 取得复核权限凭据 "
                       f"{claim['credential_id']}（{claim['item_type']}，状态 {claim['status']}）")
            if conflict:
                message += f"；检测到权限冲突：与 {conflict['conflict_with']} 同一安装点在办"
            return _ok(result, message)

        if verb in CLAIM_VERBS:
            result = plaque_service.inspections.open_claim(
                code=code, ranger=str(ranger), at=at,
                item_type=context.get("item_type"), source="list",
                tree_code=context.get("tree_code") or (entry or {}).get("古树编号"),
                install_point=context.get("install_point"),
                strict=bool(context.get("strict")))
            claim = result["claim"]
            message = f"已从铭牌列表领取 {code} 的{claim['item_type']}，凭据 {claim['credential_id']}"
            if result.get("conflict"):
                message += "；存在权限冲突，需古树登记核验裁决"
            return _ok(result, message)

        if verb in CLAIMABLE_VERBS:
            data = plaque_service.inspections.claimable_items(
                code=code if context.get("code") else None,
                tree_code=context.get("tree_code"))
            items = [i for i in data["items"] if i["code"] == code] or data["items"]
            claimable = [i for i in items if i["claimable"]]
            return _ok({"items": items, "claimable_items": claimable,
                        "install_points": data["install_points"]},
                       f"当前实际可领 {len(claimable)} 项：" +
                       "、".join(f"{i['code']}·{i['item_type']}" for i in claimable))

        if verb in MIGRATE_START_VERBS:
            job = plaque_service.migration.start(
                old_code=code, stop_after=context.get("stop_after"),
                actor=str(context.get("actor") or "铭牌迁移"))
            return _ok({"job": job}, job.get("message", "迁移已启动"))

        if verb in MIGRATE_RESUME_VERBS:
            job_id = context.get("job_id")
            if job_id:
                job = plaque_service.migration.resume(
                    str(job_id), stop_after=context.get("stop_after"),
                    actor=str(context.get("actor") or "铭牌迁移续跑"))
            else:
                result = plaque_service.migration.restart_canonical(
                    actor=str(context.get("actor") or "铭牌迁移续跑"))
                return _ok(result, result["job"].get("message", "迁移已续跑，在用信息已刷新"))
            return _ok({"job": job}, job.get("message", "迁移已续跑"))

        if verb in MIGRATE_RESTART_VERBS:
            result = plaque_service.migration.restart_canonical(
                actor=str(context.get("actor") or "重启迁移"))
            return _ok(result, "迁移已重启，两个在用信息已刷新，旧码仍可查原事实")

        if verb in VERIFY_VERBS:
            verification = plaque_service.inspections.verify_mapping(
                credential_id=context.get("credential_id"),
                credential=context.get("credential"),
                expected={"old_code": code} if code else None)
            return _ok({"verification": verification},
                       "换号映射凭据核验通过" if verification["verified"]
                       else "换号映射凭据核验未通过")

        return None, f"动作「{verb}」不属于铭牌换号场景可执行范围"
    except PlaqueError as exc:
        return _fail(exc)


def dispatch_tree_action(action: str, entry_id: int,
                         context: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """古树登记模块的场景动作分派：核验映射凭据并裁决查验延续。"""
    try:
        from app.store import store
        entry = store.find("tree_register", entry_id)
        verb = action.strip()
        actor = str(context.get("actor") or context.get("ranger") or "古树登记核验")

        if verb in VERIFY_VERBS:
            expected: dict[str, str] = {}
            tree_code = context.get("tree_code") or (entry or {}).get("古树编号")
            if tree_code:
                expected["tree_code"] = str(tree_code)
            if context.get("install_point"):
                expected["install_point"] = str(context["install_point"])
            if context.get("code"):
                expected["old_code"] = str(context["code"])
            if context.get("credential_id"):
                verification = plaque_service.inspections.verify_mapping(
                    credential_id=str(context["credential_id"]),
                    credential=context.get("credential"), expected=expected or None)
            else:
                verification = plaque_service.inspections.verify_mapping(
                    credential=context.get("credential"), expected=expected or None)
            if context.get("claim_id"):
                adjudication = plaque_service.inspections.adjudicate_claim(
                    str(context["claim_id"]), actor=actor)
                return _ok(
                    {"verification": verification, "adjudication": adjudication["adjudication"],
                     "claim": adjudication["claim"]},
                    f"凭据{'核验通过' if verification['verified'] else '核验未通过'}；"
                    f"{adjudication['adjudication']['decision']}，结论已回传铭牌管理")
            return _ok({"verification": verification},
                       "铭牌换号映射凭据已实际核验：" +
                       ("全部检查通过" if verification["verified"] else "存在未通过检查"))

        if verb in ADJUDICATE_VERBS:
            claim_id = context.get("claim_id")
            if claim_id:
                adjudication = plaque_service.inspections.adjudicate_claim(
                    str(claim_id), actor=actor)
                adj = adjudication["adjudication"]
                return _ok(adjudication,
                           f"{adjudication['decision']}（凭据 {adj['credential_id_unchanged']}），"
                           f"已回传铭牌管理")
            tree_code = str(context.get("tree_code") or (entry or {}).get("古树编号")
                            or SCENARIO["tree_a"])
            result = plaque_service.inspections.adjudicate_install(
                tree_code=tree_code, install_point=context.get("install_point"), actor=actor)
            return _ok(result, result["summary"] + "；裁决已回传铭牌管理")

        return None, f"动作「{verb}」不属于古树登记核验场景可执行范围"
    except PlaqueError as exc:
        return _fail(exc)
