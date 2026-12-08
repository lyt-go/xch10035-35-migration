"""铭牌旧编号迁移场景的端到端测试。

覆盖任务叙述中的全部关键契约：
1. SQLite 旧铭牌编号迁移为“当前编号 + 旧牌别名”新格式，迁移取到旧牌原值后可停住、可续跑；
2. 001-东 → TAG-88 换号映射凭据由古树登记实际核验（HMAC + 持久化 + 现场安装）；
3. 旧号扫码先得复核权限，新号申领同一安装点出现权限冲突；
4. 旧号可查同一安装点历史登记，同号在另一树的时间范围保留、不被后写覆盖；
5. 古树登记裁决旧号扫码查验能否延续并回传铭牌管理；未开始者可核对实际可领项；
6. 换牌/转换交错时唯一有效在用编号对应现场安装，可查扫描当时是否仍可办理；
7. 中断续跑不改变原扫描凭据、不凭旧号重复挂牌；重启后两个在用信息刷新、旧码仍查原事实。
"""
from __future__ import annotations

import os
import sys
import tempfile
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

OLD = "001-东"
NEW = "TAG-88"
CRED = "PMC-20261120-001"
TREE_A = "TREE-0001"
INSTALL_A = "INST-TREE-0001-EAST"
TREE_B = "TREE-0006"
SCAN_AT = "2026-12-08 09:15:00"
CLAIM_NEW_AT = "2026-12-08 09:26:00"


@pytest.fixture
def client():
    """每个测试一个全新临时库并重新导入 app，保证种子场景干净。"""
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    old_db = os.environ.get("WORKBENCH_DB")
    os.environ["WORKBENCH_DB"] = path

    for mod in list(sys.modules):
        if mod.startswith("app"):
            del sys.modules[mod]

    from app.main import app
    with TestClient(app) as test_client:
        yield test_client

    if old_db is not None:
        os.environ["WORKBENCH_DB"] = old_db
    else:
        os.environ.pop("WORKBENCH_DB", None)
    try:
        os.unlink(path)
    except OSError:
        pass


def q(code: str) -> str:
    return quote(code, safe="")


# ============================================================
# 1. 种子事实：旧码历史（含跨树时间范围）与映射凭据
# ============================================================

class TestScenarioSeedFacts:
    def test_old_code_finds_same_install_history_and_other_tree_range(self, client):
        resp = client.get(f"/api/plaque/codes/{q(OLD)}")
        assert resp.status_code == 200, resp.text
        fact = resp.json()["fact"]
        assert fact["found"] is True
        assert fact["current_resolution"]["code"] == NEW

        spans = {(u["tree_code"], u["install_point"]): u for u in fact["usages"]}
        # 同一安装点 A 的旧号区间
        a = spans[(TREE_A, INSTALL_A)]
        assert a["valid_from"] == "2019-05-10 09:30:00"
        assert a["valid_to"] == "2026-11-20 11:00:00"
        assert a["is_current"] is False
        # 同号曾在另一树使用：时间范围独立保留
        b = spans[(TREE_B, "INST-TREE-0006-EAST")]
        assert b["valid_from"] == "2008-04-01 08:30:00"
        assert b["valid_to"] == "2019-05-10 09:00:00"

        reg_codes = {(r["reg_id"], r["code"]) for r in fact["registrations"]}
        assert ("REG-2019-T001-001D", OLD) in reg_codes       # 同一安装点历史登记
        assert ("REG-2008-T006-001D", OLD) in reg_codes       # 另一树历史登记
        assert fact["legacy_originals"][0]["payload_obj"]["铭牌编号"] == OLD

    def test_new_code_is_unique_current_for_field_install(self, client):
        resp = client.get("/api/plaque/in-use")
        data = resp.json()
        install = next(i for i in data["install_points"]
                       if i["install_point"] == INSTALL_A)
        assert install["unique_active_code"] == NEW
        assert install["current_interval_count"] == 1
        assert install["field_install_verified"] is True

    def test_mapping_credential_actually_verifies(self, client):
        resp = client.post("/api/tree_register/plaque-mapping/verify",
                           json={"credential_id": CRED,
                                 "old_code": OLD, "new_code": NEW,
                                 "tree_code": TREE_A, "install_point": INSTALL_A})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["verified"] is True
        check_names = {c["check"]: c["passed"] for c in data["verification"]["checks"]}
        assert check_names["proof_hmac"] is True
        assert check_names["credential_persisted"] is True
        assert check_names["mapping_registry_match"] is True
        assert check_names["field_install_match"] is True
        assert check_names["history_intervals_preserved"] is True

    def test_tampered_credential_fails_verification(self, client):
        fact = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        cred = dict(fact["mapping"])
        # 构造一个“提交上来的凭据”，篡改新号但保留原 proof
        presented = {
            "credential_id": cred["credential_id"], "old_code": OLD,
            "new_code": "TAG-FAKE", "tree_code": TREE_A,
            "install_point": INSTALL_A, "replaced_at": cred["replaced_at"],
            "issued_by": cred["issued_by"], "proof": cred["proof"],
        }
        resp = client.post("/api/tree_register/plaque-mapping/verify",
                           json={"credential": presented})
        data = resp.json()
        assert data["verified"] is False
        checks = {c["check"]: c["passed"] for c in data["verification"]["checks"]}
        assert checks["proof_hmac"] is False

    def test_processability_as_of_scan_time_is_auditable(self, client):
        # 旧牌扫描发生在换牌之后：旧号不再是现场在用编号，但映射可支撑历史核查
        resp = client.get(f"/api/plaque/codes/{q(OLD)}/processability",
                          params={"at": SCAN_AT})
        data = resp.json()
        assert data["phase"] == "after_replacement"
        assert data["processable_as_active"] is False
        assert data["legacy_verification_available"] is True
        assert data["mapping_verified"] is True

        # 换牌前一天扫描同一旧号：当时仍可办理
        resp = client.get(f"/api/plaque/codes/{q(OLD)}/processability",
                          params={"at": "2026-11-19 10:00:00"})
        data = resp.json()
        assert data["phase"] == "historical_active"
        assert data["processable_as_active"] is True

        # 新号在当前时刻是在用编号
        resp = client.get(f"/api/plaque/codes/{q(NEW)}/processability",
                          params={"at": "2026-12-08 10:00:00"})
        assert resp.json()["phase"] == "current_in_use"
        assert resp.json()["processable_as_active"] is True


# ============================================================
# 2. 迁移：取到旧牌原值停住 → 续跑完成 → 幂等且不重复挂牌
# ============================================================

class TestMigrationCheckpointResume:
    def test_run_stops_after_fetching_original_value(self, client):
        resp = client.post("/api/plaque-migration/start",
                           json={"old_code": OLD, "stop_after": "fetch_original"})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        job = data["job"]
        assert job["status"] == "paused"
        assert job["stage"] == "fetch_original"
        cp = job["checkpoint_obj"]
        assert cp["kind"] == "original_fetched"
        assert cp["old_code"] == OLD
        assert cp["original_value"] == OLD
        assert cp["original_record"]["铭牌编号"] == OLD
        assert cp["original_record"]["古树编号"] == TREE_A

        # 停住时尚未建立新格式身份
        overview = client.get("/api/plaque-migration/overview").json()
        assert overview["counts"]["identities"] == 0
        assert overview["counts"]["aliases"] == 0
        assert overview["counts"]["paused_jobs"] == 1

    def test_resume_builds_new_format_with_current_and_alias(self, client):
        job_id = client.post("/api/plaque-migration/start",
                            json={"old_code": OLD, "stop_after": "fetch_original"}
                            ).json()["job"]["job_id"]
        resp = client.post(f"/api/plaque-migration/jobs/{job_id}/resume", json={})
        assert resp.status_code == 200, resp.text
        job = resp.json()["job"]
        assert job["status"] == "completed"
        assert [s["stage"] for s in job["stages"]
                if s["status"] == "done"] == [
            "discover", "fetch_original", "verify_mapping",
            "build_new_format", "preserve_history", "complete"]

        fact = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        identity = fact["identity"]
        assert identity["current_code"] == NEW
        assert identity["format_version"] == 2
        assert [a["code"] for a in identity["aliases"]] == [OLD]
        alias = identity["aliases"][0]
        assert alias["valid_from"] == "2019-05-10 09:30:00"
        assert alias["valid_to"] == "2026-11-20 11:00:00"

        integrity = client.post("/api/plaque/integrity-check").json()
        assert integrity["ok"] is True
        assert all(c["passed"] for c in integrity["checks"])

    def test_resume_after_scan_keeps_credential_and_does_not_duplicate_plaque(self, client):
        from app.store import store

        job_id = client.post("/api/plaque-migration/start",
                             json={"old_code": OLD, "stop_after": "fetch_original"}
                             ).json()["job"]["job_id"]

        # 旧号扫码人先取得复核权限凭据
        scan = client.post("/api/plaque/scans", json={
            "code": OLD, "ranger": "张巡查", "at": SCAN_AT}).json()
        claim_id = scan["claim"]["claim_id"]
        credential_id = scan["claim"]["credential_id"]
        assert credential_id.startswith("SCN-")
        assert scan["claim"]["status"] == "进行中"

        sign_rows_before = [r for r in store.rows("heritage_sign")
                            if r.get("铭牌编号") == OLD]
        assert len(sign_rows_before) == 1  # 种子铭牌列表中的 001-东 行

        # 中断作业续跑至完成
        resumed = client.post(f"/api/plaque-migration/jobs/{job_id}/resume", json={})
        assert resumed.json()["job"]["status"] == "completed"

        # 凭据不改变
        detail = client.get(f"/api/plaque/claims/{claim_id}").json()["claim"]
        assert detail["credential_id"] == credential_id
        assert detail["claim_id"] == claim_id
        assert detail["ranger"] == "张巡查"

        # 已完成作业再次续跑（幂等核对）也不改变凭据
        again = client.post(f"/api/plaque-migration/jobs/{job_id}/resume", json={})
        assert again.json()["job"]["status"] == "completed"
        detail2 = client.get(f"/api/plaque/claims/{claim_id}").json()["claim"]
        assert detail2["credential_id"] == credential_id

        # 没有凭旧号重复挂牌：铭牌列表里 001-东 仍只有种子那一条
        sign_rows_after = [r for r in store.rows("heritage_sign")
                           if r.get("铭牌编号") == OLD]
        assert len(sign_rows_after) == 1
        # 新号 TAG-88 也只有种子行，迁移不写 heritage_sign
        tag_rows = [r for r in store.rows("heritage_sign")
                    if r.get("铭牌编号") == NEW]
        assert len(tag_rows) == 1

    def test_later_writes_never_overwrite_cross_tree_time_ranges(self, client):
        # 第一次完整迁移 + 重启（幂等重放）
        client.post("/api/plaque-migration/start", json={"old_code": OLD})
        client.post("/api/plaque-migration/restart", json={})
        client.post("/api/plaque-migration/restart", json={})

        fact = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        by_usage = {u["usage_id"]: u for u in fact["usages"]}
        assert by_usage["USE-001D-T006"]["tree_code"] == TREE_B
        assert by_usage["USE-001D-T006"]["valid_to"] == "2019-05-10 09:00:00"
        assert by_usage["USE-001D-T001"]["valid_to"] == "2026-11-20 11:00:00"
        # 区间行数不膨胀、不被改写
        assert len(fact["usages"]) == 2
        # 迁移登记只追加
        mig_regs = [r for r in fact["registrations"] if r["reg_type"] == "迁移登记"]
        assert len(mig_regs) >= 1


# ============================================================
# 3. 权限冲突、可领项核对、古树登记裁决与回传
# ============================================================

class TestConflictAdjudication:
    def test_availability_shows_what_is_actually_claimable_before_start(self, client):
        data = client.get("/api/plaque/claimable").json()
        old_item = next(i for i in data["items"] if i["code"] == OLD)
        new_item = next(i for i in data["items"] if i["code"] == NEW)
        assert old_item["item_type"] == "旧牌现场核查"
        assert new_item["item_type"] == "新号查验"
        assert old_item["claimable"] is True
        assert new_item["claimable"] is True
        assert new_item["resolves_to_current_code"] == NEW
        assert new_item["mapping_verified"] is True

        # 未开始的新号申领人只核对 TAG-88 这一项
        only_new = client.get("/api/plaque/claimable", params={"code": NEW}).json()
        codes = {i["code"] for i in only_new["items"]}
        assert codes == {NEW}
        assert only_new["items"][0]["claimable"] is True

    def test_scan_then_new_claim_creates_permission_conflict(self, client):
        scan = client.post("/api/plaque/scans", json={
            "code": OLD, "ranger": "张巡查", "at": SCAN_AT}).json()
        c1 = scan["claim"]
        assert scan["conflict"] is None
        assert c1["status"] == "进行中"
        assert c1["credential_id"].startswith("SCN-")

        # 旧号已被领取后，旧号项不可再领
        avail = client.get("/api/plaque/claimable", params={"code": OLD}).json()
        old_item = avail["items"][0]
        assert old_item["claimable"] is False
        assert old_item["active_claim"]["claim_id"] == c1["claim_id"]

        # 另一人用新号申领同一安装点查验 → 权限冲突（申领仍登记，状态落冲突）
        claim2 = client.post("/api/plaque/claims", json={
            "code": NEW, "ranger": "李巡护", "at": CLAIM_NEW_AT}).json()
        c2 = claim2["claim"]
        assert c2["status"] == "冲突"
        assert claim2["conflict"]["has_conflict"] is True
        assert claim2["conflict"]["conflict_with"] == c1["claim_id"]
        assert c2["conflict_with"] == c1["claim_id"]

        # C1 也被反向关联冲突
        c1_detail = client.get(f"/api/plaque/claims/{c1['claim_id']}").json()["claim"]
        assert c1_detail["conflict_with"] == c2["claim_id"]

    def test_tree_register_verifies_and_callbacks_continuation(self, client):
        c1 = client.post("/api/plaque/scans", json={
            "code": OLD, "ranger": "张巡查", "at": SCAN_AT}).json()["claim"]
        c2 = client.post("/api/plaque/claims", json={
            "code": NEW, "ranger": "李巡护", "at": CLAIM_NEW_AT}).json()["claim"]

        # 古树登记用映射凭据实际核验，并对旧号扫码查验作延续裁决
        resp = client.post("/api/tree_register/plaque-mapping/verify", json={
            "credential_id": CRED, "claim_id": c1["claim_id"],
            "actor": "古树登记·王主任"})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["verified"] is True
        adj = data["adjudication"]
        assert adj["can_continue"] is True
        assert "可延续" in adj["decision"]
        assert adj["credential_id_unchanged"] == c1["credential_id"]
        assert adj["scan_time_processability"]["phase"] == "after_replacement"
        cb = adj["callback"]
        assert cb["target_module"] == "heritage_sign"
        assert cb["delivered"] is True
        assert cb["scan_credential_id"] == c1["credential_id"]

        # 回传结果可在铭牌管理侧按凭据查询
        cont = client.get(f"/api/plaque/claims/{c1['claim_id']}/continuity").json()
        assert cont["continuity"]["decision"] == adj["decision"]
        assert cont["status"] == "可延续"

        # 安装点整体核对：两位巡护员的两项查验分别给出结论
        verdict = client.post("/api/tree_register/plaque-mapping/adjudicate", json={
            "tree_code": TREE_A, "install_point": INSTALL_A}).json()
        assert verdict["mapping_verification"]["verified"] is True
        by_code = {d["code"]: d for d in verdict["decisions"]}
        assert by_code[OLD]["can_continue"] is True
        assert "可延续" in by_code[OLD]["decision"]
        assert by_code[NEW]["can_continue"] is True
        assert "可办理" in by_code[NEW]["decision"]
        assert {d["ranger"] for d in verdict["decisions"]} == {"张巡查", "李巡护"}

        c2_after = client.get(f"/api/plaque/claims/{c2['claim_id']}").json()["claim"]
        assert c2_after["status"] == "可办理"

    def test_generic_action_endpoint_drives_same_scenario(self, client):
        # 走既有 /api/heritage_sign/{id}/actions 约定（id=4 即种子 001-东 行）
        resp = client.post("/api/heritage_sign/4/actions",
                           json={"action": "扫描旧号", "ranger": "赵巡护", "at": SCAN_AT})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        claim = data["entry"]["claim"]
        assert claim["code"] == OLD
        assert claim["credential_id"].startswith("SCN-")
        assert "复核权限" in data["message"]

        # 古树登记通用动作也能核验凭据
        resp = client.post("/api/tree_register/1/actions",
                           json={"action": "核对换号映射凭据", "credential_id": CRED})
        data = resp.json()
        assert data["ok"] is True
        assert data["entry"]["verification"]["verified"] is True

        # 普通状态流转在新上下文参数下保持原行为
        resp = client.post("/api/tree_register/5/actions", json={"action": "确认建档"})
        assert resp.json()["ok"] is True
        assert resp.json()["entry"]["status"] == "已建档"


# ============================================================
# 4. 完整叙述串讲（最终验收序列）
# ============================================================

class TestFullNarrativeSequence:
    def test_end_to_end_story(self, client):
        # —— 阶段一：迁移启动，取到旧牌原值后停住 ——
        paused = client.post("/api/plaque-migration/bootstrap").json()
        assert paused["ok"] is True and paused["reused"] is False
        job = paused["job"]
        assert job["status"] == "paused"
        assert job["checkpoint_obj"]["original_value"] == OLD
        job_id = job["job_id"]

        # —— 阶段二：旧号扫码人先拿到复核权限并在现场等待 ——
        old_scan = client.post("/api/plaque/scans", json={
            "code": OLD, "ranger": "张巡查", "at": SCAN_AT}).json()
        c1 = old_scan["claim"]
        srn_cred = c1["credential_id"]
        assert c1["status"] == "进行中"
        assert old_scan["as_of"]["phase"] == "after_replacement"

        # —— 阶段三：未开始的新号人核对现在实际可领项 ——
        avail = client.get("/api/plaque/claimable", params={"code": NEW}).json()
        new_item = avail["items"][0]
        assert new_item["code"] == NEW and new_item["claimable"] is True
        assert avail["install_points"][0]["unique_active_code"] == NEW

        # —— 阶段四：另一人用新号申领同一安装点查验，出现权限冲突 ——
        new_claim = client.post("/api/plaque/claims", json={
            "code": NEW, "ranger": "李巡护", "at": CLAIM_NEW_AT}).json()
        c2 = new_claim["claim"]
        assert c2["status"] == "冲突"
        assert new_claim["conflict"]["conflict_with"] == c1["claim_id"]

        # —— 阶段五：旧号仍可查同一安装点历史登记 + 跨树时间范围 ——
        facts = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        trees = {u["tree_code"] for u in facts["usages"]}
        assert {TREE_A, TREE_B} <= trees
        assert any(r["reg_id"] == "REG-2019-T001-001D" for r in facts["registrations"])

        # —— 阶段六：古树登记用映射凭据实际核验，裁决旧号查验延续并回传 ——
        verify = client.post("/api/tree_register/plaque-mapping/verify", json={
            "credential_id": CRED, "claim_id": c1["claim_id"]}).json()
        assert verify["verified"] is True
        assert verify["adjudication"]["can_continue"] is True
        assert verify["adjudication"]["callback"]["delivered"] is True

        verdict = client.post("/api/tree_register/plaque-mapping/adjudicate", json={
            "tree_code": TREE_A, "install_point": INSTALL_A}).json()
        assert len(verdict["decisions"]) == 2

        # —— 阶段七：迁移中断后重启/续跑 ——
        restart = client.post("/api/plaque-migration/restart", json={}).json()
        assert restart["ok"] is True
        assert restart["job"]["status"] == "completed"
        in_use = restart["in_use"]
        assert set(in_use["codes"].keys()) == {OLD, NEW}
        assert in_use["codes"][OLD]["mapping_verified"] is True
        assert in_use["codes"][NEW]["mapping_verified"] is True
        install_a = next(i for i in in_use["install_points"]
                         if i["install_point"] == INSTALL_A)
        assert install_a["unique_active_code"] == NEW
        assert install_a["identity_current_code"] == NEW
        assert install_a["identity_matches_field_install"] is True

        # —— 阶段八：原扫描查验凭据不改变，且没有凭旧号重复挂牌 ——
        c1_after = client.get(f"/api/plaque/claims/{c1['claim_id']}").json()["claim"]
        assert c1_after["credential_id"] == srn_cred
        assert c1_after["status"] == "可延续"
        from app.store import store
        assert len([r for r in store.rows("heritage_sign") if r.get("铭牌编号") == OLD]) == 1

        # —— 阶段九：重启后旧码仍能查原事实（新格式别名 + 历史登记都在）——
        facts2 = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        assert facts2["identity"]["current_code"] == NEW
        assert any(a["code"] == OLD for a in facts2["identity"]["aliases"])
        assert any(r["reg_id"] == "REG-2008-T006-001D" for r in facts2["registrations"])
        assert any(r["reg_id"] == "REG-2019-T001-001D" for r in facts2["registrations"])

        # snake_case 别名路径同样可用
        overview = client.get("/api/plaque_migration/overview")
        assert overview.status_code == 200
        assert overview.json()["counts"]["identities"] == 1


class TestTwoRangersListClaimsWhileConversionPaused:
    """A 树换装 TAG-88 但转换还没恢复时：两位巡护员分别从铭牌列表领
    原 001-东 的现场核查和新号查验，再进古树登记核对谁能继续办理。"""

    def test_both_list_claims_then_tree_register_rules(self, client):
        # 迁移只走到“取到旧牌原值”即停住，新格式身份尚未建立（转换未恢复）
        boot = client.post("/api/plaque-migration/bootstrap").json()
        assert boot["job"]["status"] == "paused"
        assert client.get("/api/plaque-migration/overview").json()["counts"]["identities"] == 0

        # 从铭牌列表核对可领项（两个人各自看到自己要领的那一项）
        claimable = client.get("/api/plaque/claimable").json()
        assert {i["item_type"] for i in claimable["items"]} >= {
            "旧牌现场核查", "新号查验"}

        # 巡护员甲从铭牌列表领原 001-东 的现场核查（source=list）
        c_old = client.post("/api/plaque/claims", json={
            "code": OLD, "ranger": "巡护员甲", "at": SCAN_AT,
            "item_type": "旧牌现场核查", "source": "list"}).json()
        assert c_old["claim"]["status"] == "进行中"
        old_cred = c_old["claim"]["credential_id"]

        # 巡护员乙从铭牌列表领 TAG-88 的新号查验 → 同一安装点权限冲突
        c_new = client.post("/api/plaque/claims", json={
            "code": NEW, "ranger": "巡护员乙", "at": CLAIM_NEW_AT,
            "item_type": "新号查验", "source": "list"}).json()
        assert c_new["claim"]["status"] == "冲突"
        assert c_new["conflict"]["conflict_with"] == c_old["claim"]["claim_id"]

        # 古树登记凭凭据实际核验并核对安装点上谁能继续办理
        verdict = client.post("/api/tree_register/plaque-mapping/adjudicate", json={
            "tree_code": TREE_A, "install_point": INSTALL_A}).json()
        assert verdict["mapping_verification"]["verified"] is True
        decisions = {d["code"]: d for d in verdict["decisions"]}
        assert decisions[OLD]["ranger"] == "巡护员甲"
        assert decisions[OLD]["can_continue"] is True
        assert decisions[OLD]["status"] == "可延续"
        assert decisions[NEW]["ranger"] == "巡护员乙"
        assert decisions[NEW]["can_continue"] is True
        assert decisions[NEW]["status"] == "可办理"

        # 转换仍未恢复：作业依旧 paused，凭据编号原样
        job = client.get(f"/api/plaque-migration/jobs/{boot['job']['job_id']}").json()["job"]
        assert job["status"] == "paused"
        assert client.get(f"/api/plaque/claims/{c_old['claim']['claim_id']}").json()[
            "claim"]["credential_id"] == old_cred

        # 重启迁移后刷新两个在用信息
        restart = client.post("/api/plaque-migration/restart", json={}).json()
        assert restart["job"]["status"] == "completed"
        assert restart["in_use"]["codes"][OLD]["identity"]["current_code"] == NEW
        assert restart["in_use"]["codes"][NEW]["mapping_verified"] is True
        # 旧码仍查得到原事实
        facts = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        assert any(r["reg_id"] == "REG-2019-T001-001D" for r in facts["registrations"])


class TestSnakeAliasAndReset:
    def test_snake_case_alias_endpoints(self, client):
        r = client.post("/api/plaque_migration/start",
                         json={"old_code": OLD, "stop_after": "fetch_original"})
        assert r.status_code == 200
        job_id = r.json()["job"]["job_id"]
        r2 = client.post(f"/api/plaque_migration/jobs/{job_id}/resume", json={})
        assert r2.json()["job"]["status"] == "completed"
        r3 = client.get(f"/api/plaque_codes/{q(OLD)}")
        assert r3.status_code == 200
        assert r3.json()["fact"]["identity"]["current_code"] == NEW

    def test_reset_restores_canonical_scenario(self, client):
        client.post("/api/plaque/scans", json={"code": OLD, "ranger": "甲"})
        assert client.get("/api/plaque/claims").json()["items"]
        reset = client.post("/api/plaque/reset").json()
        assert reset["ok"] is True
        assert client.get("/api/plaque/claims").json()["items"] == []
        facts = client.get(f"/api/plaque/codes/{q(OLD)}").json()["fact"]
        assert facts["mapping"]["new_code"] == NEW
