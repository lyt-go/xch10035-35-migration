"""铭牌换号迁移与扫码查验接口。

路径同时提供 kebab（/api/plaque-migration/...）与 snake（/api/plaque_migration/...）
两种命名，便于不同调用方/测试脚本对接；业务逻辑全部在
``app.services.plaque_migration.plaque_service``。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.services.plaque_migration import (
    SCENARIO,
    PlaqueError,
    plaque_service,
)

router = APIRouter(prefix="/api", tags=["铭牌换号迁移"])


# ---------------------------------------------------------------------------
# 请求契约
# ---------------------------------------------------------------------------

class StartMigrationPayload(BaseModel):
    old_code: str | None = Field(default=None, description="要迁移的旧铭牌编号；默认 001-东")
    stop_after: str | None = Field(
        default=None,
        description="检查点阶段：discover/fetch_original/verify_mapping/"
                    "build_new_format/preserve_history/complete；取到旧牌原值后停住用 fetch_original",
    )
    actor: str | None = None


class ResumePayload(BaseModel):
    stop_after: str | None = None
    actor: str | None = None


class ScanPayload(BaseModel):
    code: str = Field(..., description="扫码/申领使用的铭牌编号（旧号 001-东 或新号 TAG-88）")
    ranger: str = Field(..., description="巡护员姓名")
    at: str | None = Field(default=None, description="扫码/申领时间（ISO 或 YYYY-MM-DD HH:MM:SS）")
    scanned_at: str | None = None
    item_type: str | None = None
    source: str = Field(default="scan", description="scan=扫码；list=从铭牌列表领取")
    tree_code: str | None = None
    install_point: str | None = None
    strict: bool = False


class VerifyMappingPayload(BaseModel):
    credential_id: str | None = None
    credential: dict[str, Any] | None = None
    old_code: str | None = None
    new_code: str | None = None
    tree_code: str | None = None
    install_point: str | None = None
    claim_id: str | None = Field(default=None, description="附带裁决该扫码查验能否延续")
    actor: str | None = "古树登记核验"


class AdjudicateInstallPayload(BaseModel):
    tree_code: str = SCENARIO["tree_a"]
    install_point: str | None = SCENARIO["install_a"]
    actor: str | None = "古树登记核验"


def _error(exc: PlaqueError) -> JSONResponse:
    content: dict[str, Any] = {"ok": False, "message": exc.message, "detail": exc.message}
    content.update(exc.payload)
    return JSONResponse(status_code=exc.status_code, content=content)


# ---------------------------------------------------------------------------
# 迁移作业
# ---------------------------------------------------------------------------

@router.get("/plaque-migration/overview")
def migration_overview() -> dict[str, Any]:
    return {"ok": True, **plaque_service.migration.overview()}


@router.post("/plaque-migration/start")
def migration_start(payload: StartMigrationPayload | None = None) -> dict[str, Any]:
    try:
        job = plaque_service.migration.start(
            old_code=(payload.old_code if payload else None),
            stop_after=(payload.stop_after if payload else None),
            actor=(payload.actor if payload and payload.actor else "迁移引擎"))
        return {"ok": True, "message": job.get("message", "迁移作业已启动"), "job": job}
    except PlaqueError as exc:
        return _error(exc)


@router.post("/plaque-migration/bootstrap")
def migration_bootstrap() -> dict[str, Any]:
    """按任务叙述预置：迁移 001-东，取到旧牌原值后停住。"""
    try:
        result = plaque_service.migration.bootstrap_canonical_pause()
        job = result["job"]
        return {"ok": True, "reused": result["reused"],
                "message": "迁移已取到旧牌原值 001-东 并在检查点停住", "job": job}
    except PlaqueError as exc:
        return _error(exc)


@router.post("/plaque-migration/jobs/{job_id}/resume")
def migration_resume(job_id: str, payload: ResumePayload | None = None) -> dict[str, Any]:
    try:
        job = plaque_service.migration.resume(
            job_id, stop_after=(payload.stop_after if payload else None),
            actor=(payload.actor if payload and payload.actor else "迁移引擎"))
        return {"ok": True, "message": job.get("message", "迁移作业已续跑"), "job": job}
    except PlaqueError as exc:
        return _error(exc)


@router.post("/plaque-migration/restart")
def migration_restart(payload: ResumePayload | None = None) -> dict[str, Any]:
    try:
        result = plaque_service.migration.restart_canonical(
            actor=(payload.actor if payload and payload.actor else "迁移引擎重启"))
        return {"ok": True,
                "message": "迁移已重启/续跑，两个在用信息已刷新；旧码仍可查原事实",
                **result}
    except PlaqueError as exc:
        return _error(exc)


@router.get("/plaque-migration/jobs")
def migration_jobs() -> dict[str, Any]:
    return {"ok": True, "items": plaque_service.migration.list_jobs()}


@router.get("/plaque-migration/jobs/{job_id}")
def migration_job_detail(job_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "job": plaque_service.migration._get_job(job_id)}
    except PlaqueError as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# 编号目录 / 旧码事实 / 当时可办理性 / 在用信息 / 完整性
# ---------------------------------------------------------------------------

@router.get("/plaque/codes")
def plaque_codes(q: str | None = Query(default=None),
                 tree_code: str | None = Query(default=None)) -> dict[str, Any]:
    rows = plaque_service.db.query(
        "SELECT DISTINCT code, tree_code, install_point FROM plaque_code_usages "
        "ORDER BY code")
    if q:
        rows = [r for r in rows if q in r["code"]]
    if tree_code:
        rows = [r for r in rows if r["tree_code"] == tree_code]
    return {"ok": True, "items": rows}


@router.get("/plaque/codes/{code}/processability")
def code_processability(code: str, at: str | None = Query(default=None)) -> dict[str, Any]:
    try:
        return {"ok": True, **plaque_service.directory.processability(code, at)}
    except PlaqueError as exc:
        return _error(exc)


@router.get("/plaque/codes/{code}")
def code_facts(code: str) -> dict[str, Any]:
    try:
        return {"ok": True, "fact": plaque_service.directory.resolve(code)}
    except PlaqueError as exc:
        return _error(exc)


@router.get("/plaque/claimable")
def claimable_items(code: str | None = Query(default=None),
                    tree_code: str | None = Query(default=None)) -> dict[str, Any]:
    return {"ok": True,
            **plaque_service.inspections.claimable_items(code=code, tree_code=tree_code)}


@router.get("/plaque/in-use")
def in_use_snapshot() -> dict[str, Any]:
    return {"ok": True, **plaque_service.in_use.snapshot()}


@router.post("/plaque/integrity-check")
def integrity_check() -> dict[str, Any]:
    return plaque_service.in_use.integrity_check()


@router.post("/plaque/reset")
def plaque_reset() -> dict[str, Any]:
    return plaque_service.reset_scenario()


# ---------------------------------------------------------------------------
# 扫码 / 申领查验 / 凭据查询 / 延续回传
# ---------------------------------------------------------------------------

@router.post("/plaque/scans")
def scan_plaque(payload: ScanPayload) -> dict[str, Any]:
    try:
        result = plaque_service.inspections.open_claim(
            code=payload.code, ranger=payload.ranger,
            at=payload.at or payload.scanned_at, item_type=payload.item_type,
            source="scan", tree_code=payload.tree_code, install_point=payload.install_point,
            strict=payload.strict)
        return result
    except PlaqueError as exc:
        return _error(exc)


@router.post("/plaque/claims")
def claim_plaque(payload: ScanPayload) -> dict[str, Any]:
    try:
        result = plaque_service.inspections.open_claim(
            code=payload.code, ranger=payload.ranger,
            at=payload.at or payload.scanned_at, item_type=payload.item_type,
            source=payload.source or "list", tree_code=payload.tree_code,
            install_point=payload.install_point, strict=payload.strict)
        return result
    except PlaqueError as exc:
        return _error(exc)


@router.get("/plaque/claims")
def list_claims(tree_code: str | None = Query(default=None),
                code: str | None = Query(default=None),
                status: str | None = Query(default=None)) -> dict[str, Any]:
    return {"ok": True,
            "items": plaque_service.inspections.list_claims(
                tree_code=tree_code, code=code, status=status)}


@router.get("/plaque/claims/{claim_id}/continuity")
def claim_continuity(claim_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, **plaque_service.inspections.continuity(claim_id)}
    except PlaqueError as exc:
        return _error(exc)


@router.get("/plaque/claims/{claim_id}")
def claim_detail(claim_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "claim": plaque_service.inspections.get_claim(claim_id)}
    except PlaqueError as exc:
        return _error(exc)


@router.post("/plaque/claims/{claim_id}/complete")
def claim_complete(claim_id: str, actor: str | None = Query(default=None)) -> dict[str, Any]:
    try:
        return {"ok": True, "claim": plaque_service.inspections.complete_claim(claim_id, actor)}
    except PlaqueError as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# 古树登记侧：实际核验换号映射凭据 + 裁决谁能继续办理，并回传铭牌管理
# ---------------------------------------------------------------------------

@router.post("/tree_register/plaque-mapping/verify")
def tree_register_verify_mapping(payload: VerifyMappingPayload) -> dict[str, Any]:
    expected: dict[str, str] = {}
    if payload.old_code:
        expected["old_code"] = payload.old_code
    if payload.new_code:
        expected["new_code"] = payload.new_code
    if payload.tree_code:
        expected["tree_code"] = payload.tree_code
    if payload.install_point:
        expected["install_point"] = payload.install_point
    try:
        verification = plaque_service.inspections.verify_mapping(
            credential_id=payload.credential_id, credential=payload.credential,
            expected=expected or None)
        result: dict[str, Any] = {
            "ok": True,
            "verified": verification["verified"],
            "verification": verification,
            "message": ("铭牌换号映射凭据实际核验通过" if verification["verified"]
                        else "铭牌换号映射凭据核验未通过"),
        }
        if payload.claim_id:
            adjudication = plaque_service.inspections.adjudicate_claim(
                payload.claim_id, actor=payload.actor or "古树登记核验")
            result["adjudication"] = adjudication["adjudication"]
            result["claim"] = adjudication["claim"]
            result["message"] = (
                f"核验通过；{adjudication['adjudication']['decision']}，"
                f"结论已回传铭牌管理（{adjudication['adjudication']['callback']['callback_id']}）")
        return result
    except PlaqueError as exc:
        return _error(exc)


@router.post("/tree_register/plaque-mapping/adjudicate")
def tree_register_adjudicate_install(payload: AdjudicateInstallPayload) -> dict[str, Any]:
    try:
        result = plaque_service.inspections.adjudicate_install(
            tree_code=payload.tree_code, install_point=payload.install_point,
            actor=payload.actor or "古树登记核验")
        return {"ok": True,
                "message": "古树登记已凭换号映射凭据核对安装点全部在办查验，裁决已回传铭牌管理",
                **result}
    except PlaqueError as exc:
        return _error(exc)


# ---------------------------------------------------------------------------
# snake_case 路径别名（与模块 key 命名风格一致，方便既有调用约定对接）
# ---------------------------------------------------------------------------

_ALIASES: list[tuple[str, str, str]] = [
    ("GET", "/plaque_migration/overview", "migration_overview"),
    ("POST", "/plaque_migration/start", "migration_start"),
    ("POST", "/plaque_migration/bootstrap", "migration_bootstrap"),
    ("POST", "/plaque_migration/restart", "migration_restart"),
    ("GET", "/plaque_migration/jobs", "migration_jobs"),
    ("POST", "/plaque_migration/jobs/{job_id}/resume", "migration_resume"),
    ("GET", "/plaque_migration/jobs/{job_id}", "migration_job_detail"),
    ("GET", "/plaque_codes", "plaque_codes"),
    ("GET", "/plaque_codes/{code}/processability", "code_processability"),
    ("GET", "/plaque_codes/{code}", "code_facts"),
    ("GET", "/plaque_claimable", "claimable_items"),
    ("GET", "/plaque_in_use", "in_use_snapshot"),
    ("POST", "/plaque_integrity_check", "integrity_check"),
    ("POST", "/plaque_reset", "plaque_reset"),
    ("POST", "/plaque_scans", "scan_plaque"),
    ("POST", "/plaque_claims", "claim_plaque"),
    ("GET", "/plaque_claims", "list_claims"),
    ("GET", "/plaque_claims/{claim_id}/continuity", "claim_continuity"),
    ("GET", "/plaque_claims/{claim_id}", "claim_detail"),
    ("POST", "/plaque_claims/{claim_id}/complete", "claim_complete"),
    ("POST", "/tree_register/plaque_mapping/verify", "tree_register_verify_mapping"),
    ("POST", "/tree_register/plaque_mapping/adjudicate", "tree_register_adjudicate_install"),
]

_HANDLERS = {
    name: globals().get(name)
    for _, _, name in _ALIASES
}

for _method, _alias_path, _handler_name in _ALIASES:
    _handler = _HANDLERS.get(_handler_name)
    if _handler is not None:
        router.add_api_route(_alias_path, _handler, methods=[_method],
                             name=f"{_handler_name}_snake_alias")
