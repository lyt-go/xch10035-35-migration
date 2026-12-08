#!/usr/bin/env python3
"""铭牌旧编号迁移场景的可执行验收脚本（服务层直连，与 HTTP 接口同一领域服务）。

按任务叙述顺序走完全部关键情节并逐项断言，打印中文验收报告：

  0. 场景播种：001-东（A 树 TREE-0001 东侧）→ TAG-88 换号映射凭据；
     同号在另一树 TREE-0006 的时间范围保留。
  1. 迁移启动，取到旧牌原值后在 fetch_original 检查点停住。
  2. 巡护员张巡查扫旧号 001-东，取得复核权限凭据 SCN-* 并在现场等待。
  3. 未开始的李巡护核对现在实际可领项（TAG-88 新号查验）。
  4. 李巡护用新号申领同一安装点查验 → 权限冲突。
  5. 旧号可查同一安装点历史登记与跨树时间范围。
  6. 古树登记凭映射凭据实际核验，裁决旧号查验可延续并回传铭牌管理。
  7. 安装点整体裁决：两项查验 scope 分离、均可继续。
  8. 重启迁移续跑至完成；原扫描凭据不变；不凭旧号重复挂牌。
  9. 刷新两个在用信息；旧码仍能查到全部原事实；完整性校验通过。

用法：
    cd backend
    .venv/bin/python scripts/plaque_scenario.py            # 写入默认 runtime 库并重置铭牌域
    .venv/bin/python scripts/plaque_scenario.py --temp     # 使用全新临时库（不污染 runtime）
    .venv/bin/python scripts/plaque_scenario.py --db /path/to/x.sqlite3
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

# 允许从 scripts/ 目录直接运行时导入 backend/app
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))


def main() -> int:
    parser = argparse.ArgumentParser(description="铭牌换号迁移场景验收脚本")
    parser.add_argument("--db", help="SQLite 库路径（默认 backend/runtime/workbench.sqlite3）")
    parser.add_argument("--temp", action="store_true", help="使用全新临时数据库")
    parser.add_argument("--no-reset", action="store_true", help="不重置铭牌域（在既有状态上续跑）")
    args = parser.parse_args()

    if args.temp:
        fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        os.environ["WORKBENCH_DB"] = db_path
    elif args.db:
        os.environ["WORKBENCH_DB"] = args.db
    else:
        os.environ.setdefault("WORKBENCH_DB", str(BACKEND_DIR / "runtime" / "workbench.sqlite3"))

    from app.services.plaque_migration import (  # noqa: E402
        SCENARIO,
        plaque_service,
    )
    from app.store import store  # noqa: E402

    if not args.no_reset:
        plaque_service.reset_scenario()

    checks: list[tuple[str, bool, str]] = []

    def step(title: str) -> None:
        print(f"\n■ {title}")

    def expect(name: str, condition: bool, detail: str = "") -> None:
        checks.append((name, bool(condition), detail))
        mark = "PASS" if condition else "FAIL"
        print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""))
        if not condition:
            raise AssertionError(f"验收项失败：{name} {detail}")

    s = SCENARIO
    OLD, NEW, CRED = s["old_code"], s["new_code"], s["credential_id"]
    TREE_A, INSTALL_A = s["tree_a"], s["install_a"]
    TREE_B = s["tree_b"]

    # 0. 播种事实 ----------------------------------------------------------
    step("0. 场景基础事实（SQLite 旧铭牌 / 时间范围 / 映射凭据）")
    fact0 = plaque_service.directory.resolve(OLD)
    expect("旧号解析到新号 TAG-88", fact0["current_resolution"]["code"] == NEW)
    spans = {(u["tree_code"], u["install_point"]): u for u in fact0["usages"]}
    expect("A 树同安装点旧号区间",
           spans[(TREE_A, INSTALL_A)]["valid_to"] == s["replaced_at"])
    expect("另一树 TREE-0006 时间范围保留",
           spans[(TREE_B, s["install_b"])]["valid_from"] == "2008-04-01 08:30:00"
           and spans[(TREE_B, s["install_b"])]["valid_to"] == "2019-05-10 09:00:00")
    ver0 = plaque_service.verifier.verify(credential_id=CRED)
    expect("映射凭据 HMAC 实际核验通过", ver0["verified"],
           f"{sum(c['passed'] for c in ver0['checks'])}/{len(ver0['checks'])} 项检查")

    # 1. 迁移启动并在取到旧牌原值后停住 -----------------------------------
    step("1. 迁移 001-东：取到旧牌原值后停住")
    paused = plaque_service.migration.bootstrap_canonical_pause()["job"]
    expect("作业状态 paused", paused["status"] == "paused", paused["status"])
    cp = paused["checkpoint_obj"]
    expect("检查点阶段 fetch_original", paused["stage"] == "fetch_original")
    expect("取到旧牌原值 001-东", cp["original_value"] == OLD, json.dumps(cp["original_record"], ensure_ascii=False)[:120])
    job_id = paused["job_id"]
    expect("停住时新格式身份尚未生成",
           plaque_service.db.query_one("SELECT COUNT(*) c FROM plaque_identities")["c"] == 0)

    # 2. 旧号扫码 -----------------------------------------------------------
    step("2. 张巡查先扫旧号，取得复核权限并在现场等待")
    old_scan = plaque_service.inspections.open_claim(
        code=OLD, ranger=s["ranger_old"], at=s["scan_at"], source="scan")
    c1 = old_scan["claim"]
    srn = c1["credential_id"]
    expect("旧号扫码凭据已签发", srn.startswith("SCN-"), srn)
    expect("旧号查验状态=进行中（现场等待）", c1["status"] == "进行中", c1["status"])
    expect("扫码当时旧号已过换牌时刻（可办理性可审计）",
           old_scan["as_of"]["phase"] == "after_replacement"
           and old_scan["as_of"]["legacy_verification_available"] is True)

    # 3. 未开始者核对可领项 ------------------------------------------------
    step("3. 李巡护（未开始）核对现在实际可领的项目")
    avail = plaque_service.inspections.claimable_items(code=NEW)
    new_item = avail["items"][0]
    expect("TAG-88 新号查验当前可领", new_item["claimable"] is True, new_item["claim_hint"])
    expect("唯一有效在用编号=TAG-88 且对应现场安装",
           avail["install_points"][0]["unique_active_code"] == NEW)
    old_avail = plaque_service.inspections.claimable_items(code=OLD)["items"][0]
    expect("旧号现场核查已被张巡查持有，不可重复领取",
           old_avail["claimable"] is False and old_avail["active_claim"]["credential_id"] == srn)

    # 4. 新号申领冲突 -------------------------------------------------------
    step("4. 李巡护用新号申领同一安装点查验 → 权限冲突")
    new_claim = plaque_service.inspections.open_claim(
        code=NEW, ranger=s["ranger_new"], at=s["claim_new_at"], source="list")
    c2 = new_claim["claim"]
    expect("新号申领登记为冲突态", c2["status"] == "冲突", c2["status"])
    expect("冲突方指向旧号扫码凭据",
           new_claim["conflict"]["conflict_with"] == c1["claim_id"],
           f"{c2['claim_id']} ↔ {c1['claim_id']}")
    c1_now = plaque_service.inspections.get_claim(c1["claim_id"])
    expect("旧号凭据反向关联冲突", c1_now["conflict_with"] == c2["claim_id"])

    # 5. 旧码查原事实 -------------------------------------------------------
    step("5. 旧号仍可找到同一安装点历史登记与跨树时间范围")
    facts = plaque_service.directory.resolve(OLD)
    reg_ids = {r["reg_id"] for r in facts["registrations"]}
    expect("含 A 树 2019 挂牌登记", "REG-2019-T001-001D" in reg_ids)
    expect("含另一树 2008 历史登记", "REG-2008-T006-001D" in reg_ids)
    expect("含 2026 换号登记", "REG-2026-T001-REPLACE" in reg_ids)

    # 6. 古树登记核验 + 延续裁决回传 ---------------------------------------
    step("6. 古树登记凭换号映射凭据实际核验，裁决旧号查验能否延续并回传铭牌管理")
    verdict1 = plaque_service.inspections.adjudicate_claim(c1["claim_id"], actor="古树登记·王主任")
    adj1 = verdict1["adjudication"]
    expect("凭据核验通过", adj1["mapping_verification"]["verified"] is True)
    expect("旧号扫码查验可延续", adj1["can_continue"] is True, adj1["decision"])
    expect("原扫描凭据编号不变", adj1["credential_id_unchanged"] == srn)
    expect("回传铭牌管理回执已送达", adj1["callback"]["delivered"] is True
           and adj1["callback"]["target_module"] == "heritage_sign")
    cont = plaque_service.inspections.continuity(c1["claim_id"])
    expect("铭牌管理侧可查询延续结论", cont["continuity"]["decision"] == adj1["decision"])

    # 7. 安装点整体裁决 -----------------------------------------------------
    step("7. 进古树登记核对同一安装点两位巡护员谁能继续办理")
    install_verdict = plaque_service.inspections.adjudicate_install(
        tree_code=TREE_A, install_point=INSTALL_A)
    by_code = {d["code"]: d for d in install_verdict["decisions"]}
    expect("旧号项：可延续（凭据不变）",
           by_code[OLD]["can_continue"] and "可延续" in by_code[OLD]["decision"])
    expect("新号项：可办理（当前在用编号查验）",
           by_code[NEW]["can_continue"] and "可办理" in by_code[NEW]["decision"])
    expect("两项 scope 分离、不互相覆盖",
           "不改变 TAG-88 唯一在用编号" in by_code[OLD]["scope"])

    # 8. 重启迁移续跑 -------------------------------------------------------
    step("8. 已完成换牌的迁移中断再续跑 / 重启")
    restart = plaque_service.migration.restart_canonical(actor="重启迁移")
    job_after = restart["job"]
    expect("迁移作业完成", job_after["status"] == "completed", job_after.get("message", ""))
    c1_after = plaque_service.inspections.get_claim(c1["claim_id"])
    expect("原扫描查验凭据不改变", c1_after["credential_id"] == srn,
           f"{srn} -> {c1_after['credential_id']}")
    sign_old = [r for r in store.rows("heritage_sign") if r.get("铭牌编号") == OLD]
    sign_new = [r for r in store.rows("heritage_sign") if r.get("铭牌编号") == NEW]
    expect("未凭旧号重复挂牌（001-东 铭牌行仍 1 条）", len(sign_old) == 1, f"{len(sign_old)} 条")
    expect("新号铭牌行仍 1 条", len(sign_new) == 1, f"{len(sign_new)} 条")

    # 9. 刷新在用信息 + 旧码查原事实 + 完整性 --------------------------------
    step("9. 重启后刷新两个在用信息，核对旧码还能查原事实")
    in_use = restart["in_use"]
    expect("两个在用信息齐全", set(in_use["codes"].keys()) == {OLD, NEW})
    expect("旧码视图映射核验通过", in_use["codes"][OLD]["mapping_verified"] is True)
    expect("新码视图映射核验通过", in_use["codes"][NEW]["mapping_verified"] is True)
    inst_a = next(i for i in in_use["install_points"] if i["install_point"] == INSTALL_A)
    expect("唯一有效在用编号对应现场安装",
           inst_a["unique_active_code"] == NEW
           and inst_a["identity_current_code"] == NEW
           and inst_a["identity_matches_field_install"] is True)
    facts2 = plaque_service.directory.resolve(OLD)
    expect("新格式身份保存当前编号 TAG-88", facts2["identity"]["current_code"] == NEW)
    expect("新格式身份保存旧牌别名 001-东（带时间范围）",
           any(a["code"] == OLD and a["valid_to"] == s["replaced_at"]
               for a in facts2["identity"]["aliases"]))
    expect("旧码仍能查到原登记事实",
           any(r["reg_id"] == "REG-2008-T006-001D" for r in facts2["registrations"])
           and any(r["reg_id"] == "REG-2019-T001-001D" for r in facts2["registrations"]))
    integrity = plaque_service.in_use.integrity_check()
    expect("完整性校验全部通过", integrity["ok"],
           "; ".join(c["detail"] for c in integrity["checks"] if not c["passed"]))

    # 汇总 ------------------------------------------------------------------
    passed = sum(1 for _, ok, _ in checks if ok)
    print("\n" + "=" * 64)
    print(f"场景验收完成：{passed}/{len(checks)} 项通过")
    print(f"数据库：{os.environ['WORKBENCH_DB']}")
    print(f"迁移作业：{job_after['job_id']}（{job_after['status']}）")
    print(f"旧号凭据：{srn}（{c1_after['status']}）；新号申领：{c2['claim_id']}（"
          f"{plaque_service.inspections.get_claim(c2['claim_id'])['status']}）")
    print("=" * 64)
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as exc:
        print(f"\n场景验收中断：{exc}", file=sys.stderr)
        raise SystemExit(1)
