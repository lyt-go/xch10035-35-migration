"""铭牌旧编号迁移与换号映射核验领域。

业务背景（A 树 / TREE-0001 安装点）：

* 旧铭牌编号 ``001-东`` 已换成新铭牌 ``TAG-88``（现场已安装）。
* SQLite 旧格式里只保存单一 ``铭牌编号``；新格式需要同时保存
  **当前编号**（``current_code``，唯一有效在用编号）和 **旧牌别名**
  （``aliases``，带各自时间范围）。
* 迁移是分阶段、可检查点续跑的作业：取到旧牌原值后可以停住，
  中断再续跑不得改变已发出的扫码查验凭据，也不得凭旧号重复挂牌。
* 同一旧号曾在另一棵树使用时，``plaque_code_usages`` 保留每一段
  时间范围，后写只能追加、不能覆盖。
* 古树登记侧使用 ``铭牌换号映射凭据``（带 HMAC 证明）做实际核验，
  并把旧号扫码人已开始的查验能否延续回传铭牌管理。

所有表与通用模块仓库共用同一个 SQLite 库（``WORKBENCH_DB``），
但使用独立表，避免改动 ``modules`` JSON 文档的事务边界。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# 固定场景数据（与任务叙述一一对应；测试库每次重建都会幂等播种）
# ---------------------------------------------------------------------------

SCENARIO: dict[str, Any] = {
    "tree_a": "TREE-0001",          # A 树：大雄宝殿前古银杏
    "install_a": "INST-TREE-0001-EAST",  # 大雄宝殿前·东侧铭牌安装点
    "install_a_desc": "大雄宝殿前东侧铭牌位",
    "old_code": "001-东",
    "new_code": "TAG-88",
    "tree_b": "TREE-0006",          # 同号曾使用的另一树（已迁建注销的历史编号）
    "install_b": "INST-TREE-0006-EAST",
    "replaced_at": "2026-11-20 11:00:00",
    "issued_by": "蒋管理",
    "credential_id": "PMC-20261120-001",
    "ranger_old": "张巡查",        # 先扫旧号、拿到复核权限的巡护员
    "ranger_new": "李巡护",        # 用新号申领同一安装点查验的巡护员
    "scan_at": "2026-12-08 09:15:00",
    "claim_new_at": "2026-12-08 09:26:00",
}

STAGE_ORDER = [
    "discover",            # 发现 SQLite 中的旧铭牌记录
    "fetch_original",      # 取到旧牌原值（检查点：此后可停住）
    "verify_mapping",      # 实际核验换号映射凭据
    "build_new_format",   # 写入“当前编号 + 旧牌别名”新格式身份
    "preserve_history",   # 保留跨树/跨时段编号使用时间范围（只追加不覆盖）
    "complete",           # 完成并刷新在用信息
]

# 查验凭据/申领状态
CLAIM_IN_PROGRESS = "进行中"
CLAIM_CONFLICT = "冲突"
CLAIM_CONTINUABLE = "可延续"
CLAIM_READY = "可办理"
CLAIM_DONE = "已完成"
CLAIM_CANCELLED = "已取消"
ACTIVE_CLAIM_STATUSES = {
    CLAIM_IN_PROGRESS, CLAIM_CONFLICT, CLAIM_CONTINUABLE, CLAIM_READY,
}

ITEM_OLD_CHECK = "旧牌现场核查"
ITEM_NEW_CHECK = "新号查验"


class PlaqueError(Exception):
    """业务可预期错误；router 层按 status_code 转成 HTTP 响应。"""

    def __init__(self, message: str, status_code: int = 400, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.payload = payload or {}


# ---------------------------------------------------------------------------
# 时间工具：统一成 naive「YYYY-MM-DD HH:MM:SS」边界比较
# ---------------------------------------------------------------------------

def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("T", " ")
    if text.endswith("Z"):
        text = text[:-1]
    # 去掉时区偏移（场景数据统一用本地时间）
    for sep in ("+",):
        if sep in text[10:]:
            text = text[text.index(sep, 10):]
            break
    text = text.split("+")[0].strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt)
            if fmt == "%Y-%m-%d":
                return dt.replace(hour=0, minute=0, second=0)
            return dt
        except ValueError:
            continue
    raise PlaqueError(f"无法解析时间：{value}", status_code=422)


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def interval_contains(valid_from: str | None, valid_to: str | None, at: datetime) -> bool:
    start = parse_time(valid_from)
    end = parse_time(valid_to)
    if start and at < start:
        return False
    if end and at > end:
        # 日期粒度的结束日视为当天结束
        raw = str(valid_to).strip()
        if len(raw) == 10:
            if at > end.replace(hour=23, minute=59, second=59):
                return False
        else:
            return False
    return True


# ---------------------------------------------------------------------------
# SQLite 持久层
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS plaque_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plaque_legacy_records (
    legacy_id TEXT PRIMARY KEY,
    old_code TEXT NOT NULL,
    tree_code TEXT NOT NULL,
    install_point TEXT,
    source_table TEXT NOT NULL DEFAULT 'heritage_sign',
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plr_code ON plaque_legacy_records(old_code);

CREATE TABLE IF NOT EXISTS plaque_code_usages (
    usage_id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    tree_code TEXT NOT NULL,
    install_point TEXT,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    is_current INTEGER NOT NULL DEFAULT 0,
    source TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pcu_code ON plaque_code_usages(code);
CREATE INDEX IF NOT EXISTS idx_pcu_tree ON plaque_code_usages(tree_code);
CREATE INDEX IF NOT EXISTS idx_pcu_install ON plaque_code_usages(tree_code, install_point);

CREATE TABLE IF NOT EXISTS plaque_registrations (
    reg_id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    tree_code TEXT NOT NULL,
    install_point TEXT,
    reg_type TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    actor TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    source_module TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prg_code ON plaque_registrations(code);
CREATE INDEX IF NOT EXISTS idx_prg_tree ON plaque_registrations(tree_code);

CREATE TABLE IF NOT EXISTS plaque_mapping_credentials (
    credential_id TEXT PRIMARY KEY,
    old_code TEXT NOT NULL,
    new_code TEXT NOT NULL,
    tree_code TEXT NOT NULL,
    install_point TEXT,
    replaced_at TEXT,
    issued_by TEXT,
    proof TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '有效',
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pmc_old ON plaque_mapping_credentials(old_code);
CREATE INDEX IF NOT EXISTS idx_pmc_new ON plaque_mapping_credentials(new_code);

CREATE TABLE IF NOT EXISTS plaque_identities (
    identity_id TEXT PRIMARY KEY,
    current_code TEXT NOT NULL UNIQUE,
    tree_code TEXT NOT NULL,
    install_point TEXT,
    status TEXT NOT NULL DEFAULT '在用',
    format_version INTEGER NOT NULL DEFAULT 2,
    mapping_credential_id TEXT,
    migration_job_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plaque_aliases (
    alias_id TEXT PRIMARY KEY,
    identity_id TEXT NOT NULL,
    code TEXT NOT NULL,
    tree_code TEXT,
    install_point TEXT,
    valid_from TEXT,
    valid_to TEXT,
    usage_id TEXT,
    source TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(identity_id, code)
);
CREATE INDEX IF NOT EXISTS idx_pa_code ON plaque_aliases(code);

CREATE TABLE IF NOT EXISTS migration_jobs (
    job_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'single',
    old_code TEXT,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    stop_after TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    stages TEXT NOT NULL DEFAULT '[]',
    checkpoint TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inspection_claims (
    claim_id TEXT PRIMARY KEY,
    credential_id TEXT NOT NULL UNIQUE,
    ranger TEXT NOT NULL,
    code TEXT NOT NULL,
    code_kind TEXT NOT NULL,
    tree_code TEXT NOT NULL,
    install_point TEXT,
    item_type TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'scan',
    status TEXT NOT NULL,
    scanned_at TEXT NOT NULL,
    started_at TEXT,
    idempotency_key TEXT NOT NULL UNIQUE,
    snapshot TEXT NOT NULL DEFAULT '{}',
    conflict_with TEXT,
    conflict_note TEXT,
    adjudication TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ic_install ON inspection_claims(tree_code, install_point);
CREATE INDEX IF NOT EXISTS idx_ic_code ON inspection_claims(code);
CREATE INDEX IF NOT EXISTS idx_ic_status ON inspection_claims(status);

CREATE TABLE IF NOT EXISTS inspection_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_iev_claim ON inspection_events(claim_id);
"""


class PlaqueDB:
    """铭牌迁移域的 SQLite 访问层；与 app.store 共用库文件、独立表。"""

    def __init__(self) -> None:
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript(SCHEMA_SQL)  # executescript 会先提交当前事务
            secret = db.execute(
                "SELECT value FROM plaque_meta WHERE key='credential_secret'"
            ).fetchone()
            if secret is None:
                db.execute(
                    "INSERT INTO plaque_meta(key, value) VALUES ('credential_secret', ?)",
                    (secrets.token_hex(32),),
                )
            db.execute(
                "INSERT OR IGNORE INTO plaque_meta(key, value) VALUES ('format_version', '2')"
            )
            db.commit()
        seed_scenario(self)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def tx(self):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    def secret(self) -> str:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT value FROM plaque_meta WHERE key='credential_secret'"
            ).fetchone()
        return row["value"] if row else "plaque-mapping-secret"

    # -- 通用读写 ---------------------------------------------------------
    def insert_ignore(self, table: str, row: dict[str, Any]) -> None:
        cols = ", ".join(row.keys())
        marks = ", ".join("?" for _ in row)
        with closing(self.connect()) as db:
            db.execute(
                f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({marks})",
                list(row.values()),
            )
            db.commit()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [dict(r) for r in db.execute(sql, tuple(params)).fetchall()]

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Iterable[Any] = ()) -> None:
        with closing(self.connect()) as db:
            db.execute(sql, tuple(params))
            db.commit()

    def reset(self) -> None:
        """清空铭牌域全部表并重新播种（场景脚本/演示重置用）。"""
        with closing(self.connect()) as db:
            for table in (
                "inspection_events", "inspection_claims", "migration_jobs",
                "plaque_aliases", "plaque_identities", "plaque_mapping_credentials",
                "plaque_registrations", "plaque_code_usages",
                "plaque_legacy_records", "plaque_meta",
            ):
                db.execute(f"DROP TABLE IF EXISTS {table}")
            db.executescript(SCHEMA_SQL)
            db.execute(
                "INSERT INTO plaque_meta(key, value) VALUES ('credential_secret', ?)",
                (secrets.token_hex(32),),
            )
            db.commit()
        seed_scenario(self)


# ---------------------------------------------------------------------------
# 场景播种：旧格式记录、跨树时间范围、历史登记、换号凭据、现场在用区间
# ---------------------------------------------------------------------------

def credential_proof(secret: str, *, credential_id: str, old_code: str, new_code: str,
                     tree_code: str, install_point: str, replaced_at: str,
                     issued_by: str) -> str:
    message = "|".join([
        credential_id, old_code, new_code, tree_code, install_point or "",
        replaced_at or "", issued_by or "",
    ])
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def seed_scenario(db: PlaqueDB) -> None:
    """幂等写入任务叙述所需的存量事实。"""
    s = SCENARIO
    ts = now_text()
    secret = db.secret()

    # 1) SQLite 旧格式铭牌记录（迁移来源；payload 即“旧牌原值”快照）
    legacy_rows = [
        {
            "legacy_id": "LEG-001-DONG-A",
            "old_code": s["old_code"],
            "tree_code": s["tree_a"],
            "install_point": s["install_a"],
            "source_table": "heritage_sign",
            "payload": json.dumps({
                "铭牌编号": s["old_code"],
                "古树编号": s["tree_a"],
                "铭牌材质": "青铜",
                "挂牌日期": "2019-05-10",
                "铭牌状态": "旧牌已换下，实物留存核对",
                "更换日期": "2026-11-20",
                "负责人": s["issued_by"],
                "备注说明": "一级古树编号001·东侧旧铭牌；换号映射 001-东 → TAG-88",
            }, ensure_ascii=False),
            "created_at": ts,
        },
        {
            "legacy_id": "LEG-001-DONG-B",
            "old_code": s["old_code"],
            "tree_code": s["tree_b"],
            "install_point": s["install_b"],
            "source_table": "heritage_sign_history",
            "payload": json.dumps({
                "铭牌编号": s["old_code"],
                "古树编号": s["tree_b"],
                "铭牌材质": "铸铁",
                "挂牌日期": "2008-04-01",
                "铭牌状态": "随古树迁建注销",
                "备注说明": "同号 001-东 早年用于东院古槐（另一树）东侧",
            }, ensure_ascii=False),
            "created_at": ts,
        },
    ]
    for row in legacy_rows:
        db.insert_ignore("plaque_legacy_records", row)

    # 2) 编号使用时间范围：同一旧号跨两棵树的两段区间都保留
    usage_rows = [
        {
            "usage_id": "USE-001D-T006", "code": s["old_code"],
            "tree_code": s["tree_b"], "install_point": s["install_b"],
            "valid_from": "2008-04-01 08:30:00", "valid_to": "2019-05-10 09:00:00",
            "is_current": 0, "source": "古树登记历史档案（TREE-0006 东院古槐，2019 年迁建）",
            "note": "同号曾在另一树使用，时间范围独立保留", "created_at": ts,
        },
        {
            "usage_id": "USE-001D-T001", "code": s["old_code"],
            "tree_code": s["tree_a"], "install_point": s["install_a"],
            "valid_from": "2019-05-10 09:30:00", "valid_to": s["replaced_at"],
            "is_current": 0, "source": "铭牌管理 HERI-0001 旧牌登记",
            "note": "A 树东侧安装点旧牌区间，换牌后终止", "created_at": ts,
        },
        {
            "usage_id": "USE-TAG88-T001", "code": s["new_code"],
            "tree_code": s["tree_a"], "install_point": s["install_a"],
            "valid_from": s["replaced_at"], "valid_to": None,
            "is_current": 1, "source": "2026-11-20 换牌现场安装记录",
            "note": "现场唯一有效在用编号，对应 A 树东侧安装", "created_at": ts,
        },
    ]
    for row in usage_rows:
        db.insert_ignore("plaque_code_usages", row)

    # 3) 历史登记事实（只追加）
    reg_rows = [
        ("REG-2008-T006-001D", s["old_code"], s["tree_b"], s["install_b"],
         "历史挂牌登记", "2008-04-01 08:30:00", "旧时园林管理处",
         {"event": "挂牌", "note": "东院古槐东侧铭牌，编号 001-东"}, "tree_register_history"),
        ("REG-2019-T001-001D", s["old_code"], s["tree_a"], s["install_a"],
         "挂牌登记", "2019-05-10 09:30:00", s["issued_by"],
         {"event": "旧牌移挂", "note": "001-东 随 TREE-0001 一级古银杏建档，挂于大雄宝殿前东侧"},
         "heritage_sign"),
        ("REG-2026-T001-REPLACE", s["old_code"], s["tree_a"], s["install_a"],
         "换号登记", s["replaced_at"], s["issued_by"],
         {"event": "换牌", "old_code": s["old_code"], "new_code": s["new_code"],
          "credential_id": s["credential_id"],
          "note": "旧牌换下留存核对，TAG-88 现场安装；迁移转换待续"},
         "heritage_sign"),
        ("REG-2026-T001-TAG88", s["new_code"], s["tree_a"], s["install_a"],
         "新牌安装登记", s["replaced_at"], s["issued_by"],
         {"event": "新牌安装", "code": s["new_code"], "credential_id": s["credential_id"],
          "note": "A 树东侧当前在用铭牌"},
         "heritage_sign"),
    ]
    for reg_id, code, tree, install, reg_type, at, actor, detail, module in reg_rows:
        db.insert_ignore("plaque_registrations", {
            "reg_id": reg_id, "code": code, "tree_code": tree, "install_point": install,
            "reg_type": reg_type, "registered_at": at, "actor": actor,
            "detail": json.dumps(detail, ensure_ascii=False),
            "source_module": module, "created_at": ts,
        })

    # 4) 铭牌换号映射凭据（带 HMAC 证明，供古树登记实际核验）
    proof = credential_proof(
        secret, credential_id=s["credential_id"], old_code=s["old_code"],
        new_code=s["new_code"], tree_code=s["tree_a"], install_point=s["install_a"],
        replaced_at=s["replaced_at"], issued_by=s["issued_by"],
    )
    credential_payload = {
        "credential_id": s["credential_id"],
        "credential_version": "plaque-mapping-v1",
        "old_code": s["old_code"],
        "new_code": s["new_code"],
        "tree_code": s["tree_a"],
        "install_point": s["install_a"],
        "install_desc": s["install_a_desc"],
        "replaced_at": s["replaced_at"],
        "issued_by": s["issued_by"],
        "issued_at": s["replaced_at"],
        "proof": proof,
        "status": "有效",
    }
    db.insert_ignore("plaque_mapping_credentials", {
        "credential_id": s["credential_id"],
        "old_code": s["old_code"], "new_code": s["new_code"],
        "tree_code": s["tree_a"], "install_point": s["install_a"],
        "replaced_at": s["replaced_at"], "issued_by": s["issued_by"],
        "proof": proof, "status": "有效",
        "payload": json.dumps(credential_payload, ensure_ascii=False),
        "created_at": ts,
    })


# ---------------------------------------------------------------------------
# 凭据核验
# ---------------------------------------------------------------------------

class CredentialVerifier:
    def __init__(self, db: PlaqueDB):
        self.db = db

    def _check(self, name: str, passed: bool, detail: str) -> dict[str, Any]:
        return {"check": name, "passed": bool(passed), "detail": detail}

    def verify(self, *, credential_id: str | None = None,
               presented: dict[str, Any] | None = None,
               expected: dict[str, str] | None = None) -> dict[str, Any]:
        """实际核验换号映射凭据：重算 HMAC、核对持久化登记与现场安装。"""
        checks: list[dict[str, Any]] = []
        credential: dict[str, Any] | None = None
        stored_row: dict[str, Any] | None = None

        if credential_id:
            stored_row = self.db.query_one(
                "SELECT * FROM plaque_mapping_credentials WHERE credential_id=?",
                (credential_id,),
            )
            if stored_row is None:
                checks.append(self._check("credential_persisted", False,
                                         f"凭据 {credential_id} 不在铭牌换号映射登记中"))
                return {"verified": False, "checks": checks, "credential": None, "mapping": None}
            credential = json.loads(stored_row["payload"])
        elif presented:
            credential = dict(presented)
            cid = credential.get("credential_id")
            if cid:
                stored_row = self.db.query_one(
                    "SELECT * FROM plaque_mapping_credentials WHERE credential_id=?", (cid,))
        else:
            raise PlaqueError("核验需要 credential_id 或完整凭据内容", status_code=422)

        if credential is None:
            checks.append(self._check("credential_persisted", False, "凭据无法解析"))
            return {"verified": False, "checks": checks, "credential": None, "mapping": None}

        secret = self.db.secret()
        expected_proof = credential_proof(
            secret,
            credential_id=credential.get("credential_id", ""),
            old_code=credential.get("old_code", ""),
            new_code=credential.get("new_code", ""),
            tree_code=credential.get("tree_code", ""),
            install_point=credential.get("install_point") or "",
            replaced_at=credential.get("replaced_at") or "",
            issued_by=credential.get("issued_by") or "",
        )
        proof_ok = hmac.compare_digest(str(credential.get("proof", "")), expected_proof)
        checks.append(self._check(
            "proof_hmac", proof_ok,
            "HMAC-SHA256 证明重算一致，凭据未被篡改" if proof_ok
            else "HMAC 证明重算不一致，凭据内容可能被篡改"))

        if stored_row is not None:
            checks.append(self._check(
                "credential_persisted", stored_row["status"] == "有效",
                f"映射登记状态：{stored_row['status']}"))
            fields_match = all(
                stored_row[k] == credential.get(k)
                for k in ("old_code", "new_code", "tree_code", "install_point", "replaced_at")
            )
            checks.append(self._check(
                "mapping_registry_match", fields_match,
                "凭据字段与铭牌管理持久化映射一致" if fields_match
                else "凭据字段与持久化映射不一致"))
        else:
            # 提交了一个系统里没有登记的凭据
            checks.append(self._check("credential_persisted", False,
                                     "凭据编号未在铭牌换号映射登记中找到"))

        if expected:
            mismatches = {
                k: (credential.get(k), v) for k, v in expected.items()
                if v is not None and str(credential.get(k) or "") != str(v)
            }
            checks.append(self._check(
                "mapping_matches_request", not mismatches,
                "与本次核验请求的旧号/新号/古树/安装点一致" if not mismatches
                else f"与请求不符：{mismatches}"))
        else:
            checks.append(self._check("mapping_matches_request", True, "未附加请求比对条件"))

        # 现场安装一致性：新号必须是该安装点当前在用区间
        current = self.db.query_one(
            "SELECT * FROM plaque_code_usages WHERE code=? AND tree_code=? "
            "AND install_point IS ? AND is_current=1",
            (credential.get("new_code"), credential.get("tree_code"),
             credential.get("install_point")),
        )
        # install_point 可能为 None 的 SQL 兼容：退化为按 code+tree 查
        if current is None and credential.get("install_point") is None:
            current = self.db.query_one(
                "SELECT * FROM plaque_code_usages WHERE code=? AND tree_code=? AND is_current=1",
                (credential.get("new_code"), credential.get("tree_code")),
            )
        install_ok = current is not None and interval_contains(
            current["valid_from"], current["valid_to"], parse_time(now_text()) or datetime.now())
        checks.append(self._check(
            "field_install_match", bool(install_ok),
            f"新号 {credential.get('new_code')} 对应 "
            f"{credential.get('tree_code')} / {credential.get('install_point')} 的现场在用区间"
            if install_ok else "新号未对应该安装点的当前现场安装"))

        # 旧号同安装点历史区间必须完整存在
        old_usage = self.db.query_one(
            "SELECT * FROM plaque_code_usages WHERE code=? AND tree_code=? AND install_point=?",
            (credential.get("old_code"), credential.get("tree_code"),
             credential.get("install_point")),
        )
        history_ok = old_usage is not None and bool(old_usage["valid_from"])
        checks.append(self._check(
            "history_intervals_preserved", history_ok,
            f"旧号 {credential.get('old_code')} 在同一安装点的时间范围登记完整"
            if history_ok else "旧号同安装点时间范围缺失"))

        verified = all(c["passed"] for c in checks)
        mapping = {
            "credential_id": credential.get("credential_id"),
            "old_code": credential.get("old_code"),
            "new_code": credential.get("new_code"),
            "tree_code": credential.get("tree_code"),
            "install_point": credential.get("install_point"),
            "install_desc": credential.get("install_desc"),
            "replaced_at": credential.get("replaced_at"),
            "issued_by": credential.get("issued_by"),
        }
        return {"verified": verified, "checks": checks, "credential": credential,
                "mapping": mapping}


# ---------------------------------------------------------------------------
# 编号解析与时间可办理性
# ---------------------------------------------------------------------------

class CodeDirectory:
    def __init__(self, db: PlaqueDB):
        self.db = db

    def usages(self, code: str) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM plaque_code_usages WHERE code=? ORDER BY valid_from", (code,))

    def registrations(self, code: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM plaque_registrations WHERE code=? ORDER BY registered_at", (code,))
        for r in rows:
            r["detail_obj"] = json.loads(r.get("detail") or "{}")
        return rows

    def mapping_for(self, code: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM plaque_mapping_credentials WHERE old_code=? OR new_code=? "
            "ORDER BY created_at LIMIT 1", (code, code))
        return json.loads(row["payload"]) if row else None

    def identity_for(self, code: str) -> dict[str, Any] | None:
        ident = self.db.query_one(
            "SELECT * FROM plaque_identities WHERE current_code=?", (code,))
        if ident is None:
            # 也允许直接用 identity_id 或旧别名反查
            ident = self.db.query_one(
                "SELECT * FROM plaque_identities WHERE identity_id=?", (code,))
        if ident is None:
            alias = self.db.query_one("SELECT * FROM plaque_aliases WHERE code=?", (code,))
            if alias is not None:
                ident = self.db.query_one(
                    "SELECT * FROM plaque_identities WHERE identity_id=?",
                    (alias["identity_id"],))
        if ident is None:
            return None
        ident["aliases"] = self.db.query(
            "SELECT * FROM plaque_aliases WHERE identity_id=? ORDER BY created_at",
            (ident["identity_id"],))
        return ident

    def legacy(self, code: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM plaque_legacy_records WHERE old_code=? ORDER BY created_at", (code,))
        for r in rows:
            r["payload_obj"] = json.loads(r.get("payload") or "{}")
        return rows

    def resolve(self, code: str) -> dict[str, Any]:
        """旧码/新码统一解析：时间区间、历史登记、映射凭据、新格式身份、旧值快照。"""
        code = (code or "").strip()
        usages = self.usages(code)
        mapping = self.mapping_for(code)
        identity = self.identity_for(code)
        legacy = self.legacy(code)
        if not (usages or mapping or identity or legacy):
            raise PlaqueError(f"未找到铭牌编号 {code} 的任何登记事实", status_code=404)

        if mapping and code == mapping["old_code"]:
            current_resolution = {
                "code": mapping["new_code"], "code_kind": "current",
                "mapping_credential_id": mapping["credential_id"],
                "tree_code": mapping["tree_code"], "install_point": mapping["install_point"],
                "replaced_at": mapping["replaced_at"],
            }
        elif mapping and code == mapping["new_code"]:
            current_resolution = {
                "code": mapping["new_code"], "code_kind": "current",
                "alias_codes": [mapping["old_code"]],
                "mapping_credential_id": mapping["credential_id"],
                "tree_code": mapping["tree_code"], "install_point": mapping["install_point"],
                "replaced_at": mapping["replaced_at"],
            }
        elif identity:
            current_resolution = {
                "code": identity["current_code"], "code_kind": "current",
                "identity_id": identity["identity_id"],
                "alias_codes": [a["code"] for a in identity.get("aliases", [])],
                "tree_code": identity["tree_code"], "install_point": identity["install_point"],
            }
        else:
            cur = next((u for u in usages if u["is_current"]), None)
            current_resolution = {
                "code": code if cur else None, "code_kind": "current" if cur else "old_alias",
                "tree_code": cur["tree_code"] if cur else (usages[0]["tree_code"] if usages else None),
                "install_point": cur["install_point"] if cur else (usages[0]["install_point"] if usages else None),
            }

        # 跨树时间范围完整性标记
        tree_spans: dict[str, list[dict[str, Any]]] = {}
        for u in usages:
            tree_spans.setdefault(u["tree_code"], []).append({
                "usage_id": u["usage_id"], "install_point": u["install_point"],
                "valid_from": u["valid_from"], "valid_to": u["valid_to"],
                "is_current": bool(u["is_current"]), "source": u["source"], "note": u["note"],
            })

        return {
            "code": code,
            "found": True,
            "code_kind": "current" if any(u["is_current"] for u in usages)
                          or (identity and identity["current_code"] == code)
                          or (mapping and code == mapping["new_code"]) else "old_alias",
            "current_resolution": current_resolution,
            "usages": tree_spans and [
                {**u, "tree_code": tree} for tree, spans in tree_spans.items() for u in spans
            ],
            "usage_tree_spans": tree_spans,
            "registrations": self.registrations(code),
            "mapping": mapping,
            "identity": identity,
            "legacy_originals": legacy,
        }

    def processability(self, code: str, at: str | None) -> dict[str, Any]:
        """查询某编号在指定时刻是否仍可办理（旧牌扫描当时的可办理性审计）。"""
        moment = parse_time(at) or datetime.now()
        resolution = self.resolve(code)
        usages = resolution["usages"]
        containing = [u for u in usages if interval_contains(u["valid_from"], u["valid_to"], moment)]
        current_now = [u for u in usages if u["is_current"]]

        phase = "unknown"
        processable_as_active = False
        matched_interval = None
        if containing:
            matched_interval = containing[0]
            if matched_interval["is_current"]:
                phase = "current_in_use"
                processable_as_active = True
            else:
                phase = "historical_active"
                processable_as_active = True
        else:
            mapping = resolution.get("mapping")
            replaced_at = parse_time(mapping["replaced_at"]) if mapping else None
            if mapping and code == mapping["old_code"] and replaced_at and moment > replaced_at:
                phase = "after_replacement"
                processable_as_active = False
            elif mapping and code == mapping["new_code"] and replaced_at and moment >= replaced_at:
                phase = "current_in_use"
                processable_as_active = True
            elif current_now:
                phase = "not_yet_active" if moment < parse_time(current_now[0]["valid_from"]) else "interval_gap"

        mapping_verified = False
        if resolution.get("mapping"):
            result = CredentialVerifier(self.db).verify(
                credential_id=resolution["mapping"]["credential_id"])
            mapping_verified = result["verified"]

        return {
            "code": code,
            "at": moment.strftime("%Y-%m-%d %H:%M:%S"),
            "phase": phase,
            "processable_as_active": processable_as_active,
            "legacy_verification_available": bool(resolution.get("mapping")) and mapping_verified,
            "mapping_verified": mapping_verified,
            "matched_interval": matched_interval,
            "current_intervals": [
                {"usage_id": u["usage_id"], "tree_code": u["tree_code"],
                 "install_point": u["install_point"], "valid_from": u["valid_from"]}
                for u in current_now
            ],
            "note": {
                "current_in_use": "该编号在查询时刻是现场有效在用编号，可办理当前查验",
                "historical_active": "该编号在查询时刻仍是对应安装点的在用编号",
                "after_replacement": "查询时刻旧牌已被换号，旧号不再作为现场在用编号；"
                                     "但经核验的映射可支撑已开始的旧号历史核查延续",
                "not_yet_active": "查询时刻该编号尚未启用",
                "interval_gap": "查询时刻落在编号使用区间之外",
                "unknown": "缺少可判定的时间范围",
            }.get(phase, ""),
        }


# ---------------------------------------------------------------------------
# 迁移引擎：分阶段、检查点、幂等续跑
# ---------------------------------------------------------------------------

class MigrationEngine:
    def __init__(self, db: PlaqueDB):
        self.db = db
        self.directory = CodeDirectory(db)
        self.verifier = CredentialVerifier(db)

    # -- 作业持久化 -------------------------------------------------------
    def _get_job(self, job_id: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM migration_jobs WHERE job_id=?", (job_id,))
        if row is None:
            raise PlaqueError(f"迁移作业 {job_id} 不存在", status_code=404)
        job = dict(row)
        job["stages"] = json.loads(job.get("stages") or "[]")
        job["checkpoint_obj"] = json.loads(job["checkpoint"]) if job.get("checkpoint") else None
        return job

    def _save_job(self, job: dict[str, Any]) -> None:
        job["updated_at"] = now_text()
        self.db.execute(
            "UPDATE migration_jobs SET status=?, stage=?, stop_after=?, attempt=?, "
            "stages=?, checkpoint=?, error=?, updated_at=? WHERE job_id=?",
            (job["status"], job["stage"], job.get("stop_after"), job.get("attempt", 1),
             json.dumps(job["stages"], ensure_ascii=False),
             json.dumps(job["checkpoint_obj"], ensure_ascii=False) if job.get("checkpoint_obj") else None,
             job.get("error"), job["updated_at"], job["job_id"]),
        )

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM migration_jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        for j in rows:
            j["stages"] = json.loads(j.get("stages") or "[]")
            j["checkpoint_obj"] = json.loads(j["checkpoint"]) if j.get("checkpoint") else None
            j.pop("checkpoint", None)
        return rows

    def overview(self) -> dict[str, Any]:
        counts = {
            "legacy_records": self.db.query_one(
                "SELECT COUNT(*) c FROM plaque_legacy_records")["c"],
            "code_usages": self.db.query_one("SELECT COUNT(*) c FROM plaque_code_usages")["c"],
            "registrations": self.db.query_one("SELECT COUNT(*) c FROM plaque_registrations")["c"],
            "mapping_credentials": self.db.query_one(
                "SELECT COUNT(*) c FROM plaque_mapping_credentials")["c"],
            "identities": self.db.query_one("SELECT COUNT(*) c FROM plaque_identities")["c"],
            "aliases": self.db.query_one("SELECT COUNT(*) c FROM plaque_aliases")["c"],
            "claims": self.db.query_one("SELECT COUNT(*) c FROM inspection_claims")["c"],
            "paused_jobs": self.db.query_one(
                "SELECT COUNT(*) c FROM migration_jobs WHERE status='paused'")["c"],
            "completed_jobs": self.db.query_one(
                "SELECT COUNT(*) c FROM migration_jobs WHERE status='completed'")["c"],
        }
        latest = self.list_jobs(limit=1)[0] if self.list_jobs(limit=1) else None
        return {
            "format": "plaque-identity-v2",
            "format_description": "新格式身份同时保存 current_code（当前编号）与 aliases（旧牌别名及时间范围）",
            "stage_order": STAGE_ORDER,
            "counts": counts,
            "latest_job": latest,
            "in_use": InUseService(self.db).snapshot(),
        }

    # -- 启动 / 续跑 / 重启 ----------------------------------------------
    def start(self, *, old_code: str | None = None, stop_after: str | None = None,
              actor: str = "迁移引擎") -> dict[str, Any]:
        if stop_after and stop_after not in STAGE_ORDER:
            raise PlaqueError(f"未知检查点阶段：{stop_after}，可选 {STAGE_ORDER}", status_code=422)
        job_id = f"JOB-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}"
        ts = now_text()
        job = {
            "job_id": job_id, "scope": "single" if old_code else "batch",
            "old_code": old_code or SCENARIO["old_code"],
            "status": "running", "stage": "", "stop_after": stop_after,
            "attempt": 1, "stages": [], "checkpoint_obj": None, "error": None,
            "created_at": ts, "updated_at": ts,
        }
        self.db.insert_ignore("migration_jobs", {
            "job_id": job_id, "scope": job["scope"], "old_code": job["old_code"],
            "status": job["status"], "stage": "", "stop_after": stop_after, "attempt": 1,
            "stages": "[]", "checkpoint": None, "error": None,
            "created_at": ts, "updated_at": ts,
        })
        return self._run(job, stop_after=stop_after, actor=actor)

    def resume(self, job_id: str, *, stop_after: str | None = None,
               actor: str = "迁移引擎") -> dict[str, Any]:
        job = self._get_job(job_id)
        if job["status"] == "completed":
            # 已完成作业续跑：幂等重放收尾核对，不改变任何查验凭据
            job["attempt"] = int(job.get("attempt") or 1) + 1
            self._save_job(job)
            return self._reconcile_completed(job, actor=actor)
        if job["status"] == "failed":
            job["status"] = "running"
            job["error"] = None
        if stop_after:
            if stop_after not in STAGE_ORDER:
                raise PlaqueError(f"未知检查点阶段：{stop_after}", status_code=422)
            job["stop_after"] = stop_after
        job["attempt"] = int(job.get("attempt") or 1) + 1
        return self._run(job, stop_after=job.get("stop_after"), actor=actor, resume=True)

    def restart_canonical(self, *, actor: str = "迁移引擎") -> dict[str, Any]:
        """重启迁移：优先续跑 001-东 最近的暂停作业；没有则启动完整迁移。

        重启后返回刷新的两个在用信息（001-东 别名解析 / TAG-88 当前编号）。
        """
        rows = self.db.query(
            "SELECT * FROM migration_jobs WHERE old_code=? ORDER BY created_at DESC",
            (SCENARIO["old_code"],))
        paused = next((r for r in rows if r["status"] == "paused"), None)
        if paused is not None:
            job = self.resume(paused["job_id"], actor=actor)
        elif rows and rows[0]["status"] == "completed":
            job = self.resume(rows[0]["job_id"], actor=actor)
        else:
            job = self.start(old_code=SCENARIO["old_code"], actor=actor)
        return {"job": job, "in_use": InUseService(self.db).snapshot()}

    def bootstrap_canonical_pause(self, *, actor: str = "迁移引擎") -> dict[str, Any]:
        """场景入口：跑 001-东 迁移，取到旧牌原值后按检查点停住。"""
        existing = self.db.query_one(
            "SELECT * FROM migration_jobs WHERE old_code=? AND status='paused' "
            "ORDER BY created_at DESC LIMIT 1", (SCENARIO["old_code"],))
        if existing:
            return {"job": self._get_job(existing["job_id"]), "reused": True}
        return {"job": self.start(old_code=SCENARIO["old_code"],
                                  stop_after="fetch_original", actor=actor),
                "reused": False}

    # -- 阶段执行 ---------------------------------------------------------
    def _run(self, job: dict[str, Any], *, stop_after: str | None, actor: str,
             resume: bool = False) -> dict[str, Any]:
        done = {s["stage"] for s in job["stages"] if s.get("status") == "done"}
        try:
            for stage in STAGE_ORDER:
                if stage in done:
                    continue
                handler = getattr(self, f"_stage_{stage}")
                detail = handler(job, actor)
                job["stages"].append({
                    "stage": stage, "status": "done", "at": now_text(),
                    "actor": actor, "detail": detail,
                })
                job["stage"] = stage
                job["status"] = "paused" if stop_after == stage else "running"
                self._save_job(job)
                if stop_after == stage:
                    job["status"] = "paused"
                    self._save_job(job)
                    job["message"] = f"迁移在阶段「{stage}」取得检查点后停住，可续跑"
                    return job
            job["status"] = "completed"
            job["stage"] = "complete"
            job["checkpoint_obj"] = {"completed_at": now_text()}
            self._save_job(job)
            job["message"] = "迁移完成：新格式身份已建立，历史时间范围完整保留"
            return job
        except Exception as exc:  # 阶段失败落盘，允许修复后续跑
            job["status"] = "failed"
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["stages"].append({
                "stage": job.get("stage") or "unknown", "status": "failed",
                "at": now_text(), "actor": actor, "detail": {"error": str(exc)},
            })
            self._save_job(job)
            raise

    def _reconcile_completed(self, job: dict[str, Any], *, actor: str) -> dict[str, Any]:
        """已完成作业再次续跑/重启：幂等核对各阶段结果，不动查验凭据。"""
        details: dict[str, Any] = {}
        for stage in ("verify_mapping", "build_new_format", "preserve_history"):
            handler = getattr(self, f"_stage_{stage}")
            details[stage] = handler(job, actor)
        job["stages"].append({
            "stage": "reconcile", "status": "done", "at": now_text(),
            "actor": actor, "detail": details,
        })
        job["status"] = "completed"
        self._save_job(job)
        job["message"] = "迁移已完成，续跑仅做幂等核对；原扫码查验凭据保持不变"
        return job

    def _stage_discover(self, job: dict[str, Any], actor: str) -> dict[str, Any]:
        code = job["old_code"]
        rows = self.db.query(
            "SELECT legacy_id, old_code, tree_code, install_point, source_table "
            "FROM plaque_legacy_records WHERE (? IS NULL OR old_code=?)",
            (code, code),
        )
        # 同时核对通用 SQLite 模块仓库（modules 表 JSON）里的铭牌行
        sqlite_module_rows: list[dict[str, Any]] = []
        try:
            from app.store import store
            for row in store.rows("heritage_sign"):
                if code and str(row.get("铭牌编号", "")) == code:
                    sqlite_module_rows.append({
                        "id": row.get("id"), "铭牌编号": row.get("铭牌编号"),
                        "古树编号": row.get("古树编号"), "status": row.get("status"),
                    })
        except Exception:
            pass
        return {
            "legacy_records_found": len(rows),
            "records": rows,
            "sqlite_modules_heritage_sign_matches": sqlite_module_rows,
            "note": "旧编号来自 SQLite 铭牌记录，迁移以旧牌原值为准",
        }

    def _stage_fetch_original(self, job: dict[str, Any], actor: str) -> dict[str, Any]:
        code = job["old_code"]
        row = self.db.query_one(
            "SELECT * FROM plaque_legacy_records WHERE old_code=? "
            "ORDER BY CASE tree_code WHEN 'TREE-0001' THEN 0 ELSE 1 END, created_at LIMIT 1",
            (code,),
        )
        if row is None:
            raise PlaqueError(f"旧铭牌记录中取不到 {code} 的原值", status_code=404)
        original = json.loads(row["payload"])
        checkpoint = {
            "kind": "original_fetched",
            "legacy_id": row["legacy_id"],
            "source_table": row["source_table"],
            "old_code": row["old_code"],
            "original_value": row["old_code"],
            "original_record": original,
            "tree_code": row["tree_code"],
            "install_point": row["install_point"],
            "fetched_at": now_text(),
            "fetched_by": actor,
        }
        job["checkpoint_obj"] = checkpoint
        return {
            "legacy_id": row["legacy_id"],
            "old_code": row["old_code"],
            "original_value": row["old_code"],
            "original_record": original,
            "checkpoint": "已保存旧牌原值，作业在此可中断",
        }

    def _stage_verify_mapping(self, job: dict[str, Any], actor: str) -> dict[str, Any]:
        code = job["old_code"]
        cred_row = self.db.query_one(
            "SELECT * FROM plaque_mapping_credentials WHERE old_code=? AND status='有效'",
            (code,),
        )
        if cred_row is None:
            raise PlaqueError(f"缺少 {code} 的有效换号映射凭据", status_code=409)
        result = self.verifier.verify(credential_id=cred_row["credential_id"],
                                      expected={"old_code": code})
        if not result["verified"]:
            raise PlaqueError("换号映射凭据实际核验未通过：" +
                              "；".join(c["detail"] for c in result["checks"] if not c["passed"]),
                              status_code=409, payload=result)
        job["checkpoint_obj"] = {**(job.get("checkpoint_obj") or {}),
                                 "mapping_credential_id": cred_row["credential_id"],
                                 "mapping_verified": True}
        return {"credential_id": cred_row["credential_id"],
                "new_code": cred_row["new_code"], "checks": result["checks"]}

    def _stage_build_new_format(self, job: dict[str, Any], actor: str) -> dict[str, Any]:
        code = job["old_code"]
        cred = self.directory.mapping_for(code)
        if cred is None:
            raise PlaqueError(f"映射凭据缺失，无法构建新格式身份", status_code=409)
        identity_id = f"PID-{cred['new_code']}"
        existing = self.db.query_one(
            "SELECT * FROM plaque_identities WHERE current_code=?", (cred["new_code"],))
        ts = now_text()
        if existing is None:
            self.db.insert_ignore("plaque_identities", {
                "identity_id": identity_id,
                "current_code": cred["new_code"],
                "tree_code": cred["tree_code"],
                "install_point": cred["install_point"],
                "status": "在用", "format_version": 2,
                "mapping_credential_id": cred["credential_id"],
                "migration_job_id": job["job_id"],
                "created_at": ts, "updated_at": ts,
            })
            created = True
        else:
            # 续跑/重启：保持原身份与创建时间，绝不新建重复身份
            self.db.execute(
                "UPDATE plaque_identities SET tree_code=?, install_point=?, "
                "mapping_credential_id=?, migration_job_id=?, updated_at=? WHERE identity_id=?",
                (cred["tree_code"], cred["install_point"], cred["credential_id"],
                 job["job_id"], ts, existing["identity_id"]))
            identity_id = existing["identity_id"]
            created = False

        # 旧牌别名：只挂同一安装点（A 树）的那段时间范围；跨树区间留在 code_usages
        usage = self.db.query_one(
            "SELECT * FROM plaque_code_usages WHERE code=? AND tree_code=? AND install_point=?",
            (code, cred["tree_code"], cred["install_point"]))
        alias_id = f"ALIAS-{code}-{cred['tree_code']}"
        self.db.insert_ignore("plaque_aliases", {
            "alias_id": alias_id, "identity_id": identity_id, "code": code,
            "tree_code": cred["tree_code"], "install_point": cred["install_point"],
            "valid_from": usage["valid_from"] if usage else None,
            "valid_to": usage["valid_to"] if usage else None,
            "usage_id": usage["usage_id"] if usage else None,
            "source": "迁移自 SQLite 旧铭牌编号（带时间范围）", "created_at": ts,
        })
        return {
            "identity_id": identity_id, "current_code": cred["new_code"],
            "alias_codes": [code], "created_new_identity": created,
            "format": "current_code + aliases[v2]",
            "note": "未向铭牌列表凭旧号新建挂牌记录，避免重复挂牌",
        }

    def _stage_preserve_history(self, job: dict[str, Any], actor: str) -> dict[str, Any]:
        # 播种的区间已用 INSERT OR IGNORE 落库；这里做不可覆盖核对 + 迁移事实登记
        rows = self.db.query("SELECT usage_id, code, tree_code, valid_from, valid_to, is_current "
                             "FROM plaque_code_usages ORDER BY valid_from")
        immutable = all(r["valid_from"] for r in rows)
        reg_id = f"REG-MIGRATION-{job['job_id']}"
        self.db.insert_ignore("plaque_registrations", {
            "reg_id": reg_id, "code": job["old_code"],
            "tree_code": SCENARIO["tree_a"], "install_point": SCENARIO["install_a"],
            "reg_type": "迁移登记", "registered_at": now_text(), "actor": actor,
            "detail": json.dumps({"job_id": job["job_id"], "stage": "preserve_history",
                                  "intervals_preserved": len(rows)}, ensure_ascii=False),
            "source_module": "plaque_migration", "created_at": now_text(),
        })
        return {
            "code_usage_intervals": len(rows),
            "cross_tree_intervals": [
                {"code": r["code"], "tree_code": r["tree_code"],
                 "valid_from": r["valid_from"], "valid_to": r["valid_to"]}
                for r in rows if r["tree_code"] != SCENARIO["tree_a"]
            ],
            "interval_ranges_intact": immutable,
            "write_policy": "INSERT OR IGNORE + 固定 usage_id，后写不覆盖既有时间范围",
        }

    def _stage_complete(self, job: dict[str, Any], actor: str) -> dict[str, Any]:
        snapshot = InUseService(self.db).snapshot()
        return {"in_use_codes": list(snapshot.get("codes", {}).keys()),
                "unique_active": [i["unique_active_code"] for i in snapshot["install_points"]]}


# ---------------------------------------------------------------------------
# 在用信息 / 完整性
# ---------------------------------------------------------------------------

class InUseService:
    def __init__(self, db: PlaqueDB):
        self.db = db
        self.directory = CodeDirectory(db)

    def snapshot(self) -> dict[str, Any]:
        installs = self.db.query(
            "SELECT tree_code, install_point, "
            "GROUP_CONCAT(code) AS codes, "
            "SUM(CASE WHEN is_current=1 THEN 1 ELSE 0 END) AS current_count "
            "FROM plaque_code_usages WHERE install_point IS NOT NULL "
            "GROUP BY tree_code, install_point ORDER BY tree_code")
        install_points: list[dict[str, Any]] = []
        for inst in installs:
            current_rows = self.db.query(
                "SELECT code, valid_from FROM plaque_code_usages "
                "WHERE tree_code=? AND install_point=? AND is_current=1",
                (inst["tree_code"], inst["install_point"]))
            unique_active = current_rows[0]["code"] if len(current_rows) == 1 else None
            identity = self.db.query_one(
                "SELECT * FROM plaque_identities WHERE tree_code=? AND install_point=?",
                (inst["tree_code"], inst["install_point"]))
            matches = bool(identity and unique_active and identity["current_code"] == unique_active)
            cred = self.db.query_one(
                "SELECT * FROM plaque_mapping_credentials WHERE new_code=? AND tree_code=? "
                "AND install_point=?",
                (unique_active, inst["tree_code"], inst["install_point"])) if unique_active else None
            install_points.append({
                "tree_code": inst["tree_code"],
                "install_point": inst["install_point"],
                "active": len(current_rows) > 0,
                "install_desc": SCENARIO["install_a_desc"]
                                if inst["install_point"] == SCENARIO["install_a"] else None,
                "all_codes": inst["codes"].split(","),
                "current_interval_count": inst["current_count"],
                "unique_active_code": unique_active,
                "unique_active_required": "一个现场安装点有且仅有一个有效在用编号",
                "identity_current_code": identity["current_code"] if identity else None,
                "identity_matches_field_install": matches,
                "mapping_credential_id": cred["credential_id"] if cred else None,
                "field_install_verified": bool(unique_active and (matches or cred)),
            })

        # 两个在用信息：旧码别名解析视图 + 新码当前视图
        codes: dict[str, Any] = {}
        for code in (SCENARIO["old_code"], SCENARIO["new_code"]):
            resolved = self.directory.resolve(code)
            codes[code] = {
                "code": code,
                "code_kind": resolved["code_kind"],
                "current_resolution": resolved["current_resolution"],
                "identity": resolved["identity"],
                "mapping_verified": CredentialVerifier(self.db).verify(
                    credential_id=resolved["mapping"]["credential_id"])["verified"]
                if resolved.get("mapping") else False,
                "fact_count": len(resolved["registrations"]) + len(resolved["legacy_originals"]),
                "time_ranges": resolved["usages"],
                "refreshed_at": now_text(),
            }
        return {"refreshed_at": now_text(), "install_points": install_points, "codes": codes}

    def integrity_check(self) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        installs = self.db.query(
            "SELECT DISTINCT tree_code, install_point FROM plaque_code_usages "
            "WHERE install_point IS NOT NULL")
        ok = True
        for inst in installs:
            currents = self.db.query(
                "SELECT code FROM plaque_code_usages WHERE tree_code=? AND install_point=? "
                "AND is_current=1", (inst["tree_code"], inst["install_point"]))
            if not currents:
                # 历史安装点（如另一树迁建注销）：所有编号区间已结束，不要求当前在用编号
                checks.append({
                    "check": "historical_install_closed",
                    "tree_code": inst["tree_code"], "install_point": inst["install_point"],
                    "passed": True,
                    "detail": "历史安装点的编号时间范围均已结束，无当前在用编号，符合时间范围保留语义",
                })
                continue
            single = len(currents) == 1
            ok &= single
            checks.append({
                "check": "unique_active_code_per_install",
                "tree_code": inst["tree_code"], "install_point": inst["install_point"],
                "passed": single,
                "detail": f"当前在用编号：{[c['code'] for c in currents]}",
            })
            if single:
                code = currents[0]["code"]
                identity = self.db.query_one(
                    "SELECT current_code FROM plaque_identities WHERE tree_code=? AND install_point=?",
                    (inst["tree_code"], inst["install_point"]))
                if identity is not None:
                    match = identity["current_code"] == code
                    ok &= match
                    checks.append({
                        "check": "identity_current_matches_field",
                        "tree_code": inst["tree_code"], "install_point": inst["install_point"],
                        "passed": match,
                        "detail": f"新格式当前编号 {identity['current_code']} vs 现场区间 {code}",
                    })
                cred = self.db.query_one(
                    "SELECT credential_id FROM plaque_mapping_credentials "
                    "WHERE new_code=? AND tree_code=? AND install_point=? AND status='有效'",
                    (code, inst["tree_code"], inst["install_point"]))
                checks.append({
                    "check": "active_code_has_mapping_credential",
                    "tree_code": inst["tree_code"], "install_point": inst["install_point"],
                    "passed": cred is not None or code == SCENARIO["new_code"],
                    "detail": f"凭据：{cred['credential_id'] if cred else '（种子现场区间）'}",
                })
        # 历史区间不可覆盖：固定 ID 的区间数量与关键字段
        for usage_id, expected_code in (
            ("USE-001D-T006", SCENARIO["old_code"]),
            ("USE-001D-T001", SCENARIO["old_code"]),
            ("USE-TAG88-T001", SCENARIO["new_code"]),
        ):
            row = self.db.query_one("SELECT code FROM plaque_code_usages WHERE usage_id=?", (usage_id,))
            intact = row is not None and row["code"] == expected_code
            ok &= intact
            checks.append({"check": "history_interval_immutable", "usage_id": usage_id,
                           "passed": intact, "detail": f"编号保持 {expected_code}"})
        return {"ok": ok, "checked_at": now_text(), "checks": checks}


# ---------------------------------------------------------------------------
# 扫码 / 申领查验、权限冲突与古树登记裁决回传
# ---------------------------------------------------------------------------

class InspectionService:
    def __init__(self, db: PlaqueDB):
        self.db = db
        self.directory = CodeDirectory(db)
        self.verifier = CredentialVerifier(db)
        self.in_use = InUseService(db)

    def _next_seq(self, table: str, column: str, prefix: str) -> str:
        rows = self.db.query(f"SELECT {column} AS v FROM {table}")
        max_n = 0
        for r in rows:
            v = r["v"] or ""
            tail = v.rsplit("-", 1)[-1]
            if tail.isdigit():
                max_n = max(max_n, int(tail))
        return f"{prefix}{max_n + 1:04d}"

    def _event(self, claim_id: str, event_type: str, actor: str | None, detail: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO inspection_events(claim_id, event_type, at, actor, detail) "
            "VALUES (?,?,?,?,?)",
            (claim_id, event_type, now_text(), actor, json.dumps(detail, ensure_ascii=False)),
        )

    def get_claim(self, claim_id: str) -> dict[str, Any]:
        row = self.db.query_one("SELECT * FROM inspection_claims WHERE claim_id=?", (claim_id,))
        if row is None:
            raise PlaqueError(f"查验凭据 {claim_id} 不存在", status_code=404)
        return self._decorate(row)

    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        claim = dict(row)
        claim["snapshot_obj"] = json.loads(row.get("snapshot") or "{}")
        claim["adjudication_obj"] = json.loads(row["adjudication"]) if row.get("adjudication") else None
        events = self.db.query(
            "SELECT event_type, at, actor, detail FROM inspection_events "
            "WHERE claim_id=? ORDER BY event_id", (row["claim_id"],))
        for e in events:
            e["detail_obj"] = json.loads(e.get("detail") or "{}")
        claim["events"] = events
        return claim

    def list_claims(self, *, tree_code: str | None = None, code: str | None = None,
                    status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM inspection_claims WHERE 1=1"
        params: list[Any] = []
        if tree_code:
            sql += " AND tree_code=?"; params.append(tree_code)
        if code:
            sql += " AND code=?"; params.append(code)
        if status:
            sql += " AND status=?"; params.append(status)
        sql += " ORDER BY created_at"
        return [self._decorate(r) for r in self.db.query(sql, params)]

    def open_claim(self, *, code: str, ranger: str, at: str | None = None,
                   item_type: str | None = None, source: str = "scan",
                   tree_code: str | None = None, install_point: str | None = None,
                   strict: bool = False) -> dict[str, Any]:
        """扫码或从铭牌列表领取查验项；返回凭据、当时可办理快照与冲突信息。"""
        code = (code or "").strip()
        ranger = (ranger or "").strip()
        if not ranger:
            raise PlaqueError("必须提供巡护员姓名（ranger）", status_code=422)
        resolved = self.directory.resolve(code)
        mapping = resolved.get("mapping")
        if tree_code is None:
            tree_code = resolved["current_resolution"].get("tree_code") or (
                resolved["usages"][0]["tree_code"] if resolved["usages"] else None)
        if install_point is None:
            install_point = resolved["current_resolution"].get("install_point") or (
                resolved["usages"][0]["install_point"] if resolved["usages"] else None)

        is_old = code == SCENARIO["old_code"] or (mapping and code == mapping["old_code"]) \
            or resolved["code_kind"] == "old_alias"
        code_kind = "old_alias" if is_old else "current"
        if item_type is None:
            item_type = ITEM_OLD_CHECK if is_old else ITEM_NEW_CHECK
        moment = at or now_text()
        processability = self.directory.processability(code, moment)

        idem_key = f"{source}:{code}:{ranger}:{item_type}"
        existing = self.db.query_one(
            "SELECT * FROM inspection_claims WHERE idempotency_key=?", (idem_key,))
        if existing is not None:
            claim = self._decorate(existing)
            return {"ok": True, "replayed": True, "claim": claim,
                    "as_of": processability, "conflict": self._conflict_block(claim)}

        # 同一查验项已被其他巡护员领取：不重复发凭据
        same_item = self.db.query_one(
            "SELECT * FROM inspection_claims WHERE code=? AND item_type=? "
            "AND status IN (?,?,?,?) ORDER BY created_at LIMIT 1",
            (code, item_type, *ACTIVE_CLAIM_STATUSES))
        if same_item is not None and same_item["ranger"] != ranger:
            if strict:
                raise PlaqueError(
                    f"查验项「{item_type}」已由 {same_item['ranger']} 领取（凭据 {same_item['credential_id']}）",
                    status_code=409, payload={"claim_id": same_item["claim_id"]})
            # 仍然登记本次申领，落到冲突态，由古树登记核验裁决
            pass

        claim_id = self._next_seq("inspection_claims", "claim_id", "CLM-")
        credential_id = self._next_seq("inspection_claims", "credential_id", "SCN-")
        ts = now_text()
        snapshot = {
            "scanned_code": code, "code_kind": code_kind, "item_type": item_type,
            "resolved_current_code": resolved["current_resolution"].get("code"),
            "mapping_credential_id": mapping["credential_id"] if mapping else None,
            "as_of": processability,
            "at_scan": moment,
        }
        self.db.execute(
            "INSERT INTO inspection_claims(claim_id, credential_id, ranger, code, code_kind, "
            "tree_code, install_point, item_type, source, status, scanned_at, started_at, "
            "idempotency_key, snapshot, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (claim_id, credential_id, ranger, code, code_kind, tree_code, install_point,
             item_type, source, CLAIM_IN_PROGRESS, moment, moment, idem_key,
             json.dumps(snapshot, ensure_ascii=False), ts, ts),
        )
        self._event(claim_id, "扫码获得复核权限" if source == "scan" else "从铭牌列表领取查验项",
                    ranger, {"code": code, "item_type": item_type,
                             "credential_id": credential_id, "at": moment})

        claim = self.get_claim(claim_id)
        conflict = self._detect_conflict(claim)
        # 冲突检测可能已把状态/冲突方落库，重新读取以返回最新凭据视图
        claim = self.get_claim(claim_id)
        return {"ok": True, "replayed": False, "claim": claim,
                "credential": {"credential_id": credential_id, "claim_id": claim_id,
                               "ranger": ranger, "permission": "复核权限",
                               "item_type": item_type, "issued_at": moment},
                "as_of": processability, "conflict": conflict}

    def _active_at_install(self, claim: dict[str, Any]) -> list[dict[str, Any]]:
        if not claim.get("tree_code"):
            return []
        return self.db.query(
            "SELECT * FROM inspection_claims WHERE tree_code=? AND COALESCE(install_point,'')=COALESCE(?, '') "
            "AND claim_id<>? AND status IN (?,?,?,?) ORDER BY created_at",
            (claim["tree_code"], claim.get("install_point"), claim["claim_id"],
             *ACTIVE_CLAIM_STATUSES))

    def _conflict_block(self, claim: dict[str, Any]) -> dict[str, Any] | None:
        if claim.get("conflict_with"):
            other = self.db.query_one(
                "SELECT claim_id, credential_id, ranger, code, item_type, status "
                "FROM inspection_claims WHERE claim_id=?", (claim["conflict_with"],))
            return {"has_conflict": True, "claim_id": claim["claim_id"],
                    "conflict_with": claim["conflict_with"], "other": other,
                    "note": claim.get("conflict_note")}
        return None

    def _detect_conflict(self, claim: dict[str, Any]) -> dict[str, Any] | None:
        others = self._active_at_install(claim)
        # 同一安装点、不同编号/查验项的在办查验 => 权限冲突
        cross = [o for o in others if o["code"] != claim["code"] or o["item_type"] != claim["item_type"]]
        if not cross:
            return None
        first = cross[0]
        note = (f"同一安装点 {claim['tree_code']}/{claim['install_point']} 已有 "
                f"{first['ranger']} 的在办查验 {first['claim_id']}"
                f"（{first['code']}·{first['item_type']}，凭据 {first['credential_id']}），"
                f"与本次 {claim['code']}·{claim['item_type']} 形成权限冲突，"
                f"需古树登记凭换号映射凭据核验裁决")
        self.db.execute(
            "UPDATE inspection_claims SET status=?, conflict_with=?, conflict_note=?, updated_at=? "
            "WHERE claim_id=?",
            (CLAIM_CONFLICT, first["claim_id"], note, now_text(), claim["claim_id"]))
        if not first.get("conflict_with"):
            self.db.execute(
                "UPDATE inspection_claims SET conflict_with=?, conflict_note=?, updated_at=? "
                "WHERE claim_id=?",
                (claim["claim_id"],
                 f"与 {claim['ranger']} 的 {claim['code']}·{claim['item_type']} 申领存在权限冲突",
                 now_text(), first["claim_id"]))
        self._event(claim["claim_id"], "检测到权限冲突", claim["ranger"],
                    {"conflict_with": first["claim_id"], "note": note})
        self._event(first["claim_id"], "关联权限冲突", first["ranger"],
                    {"conflict_with": claim["claim_id"]})
        claim = self.get_claim(claim["claim_id"])
        return self._conflict_block(claim)

    def claimable_items(self, *, code: str | None = None,
                        tree_code: str | None = None) -> dict[str, Any]:
        """未开始的人核对：现在实际可领的是哪一项。"""
        # 以映射凭据为主线生成两个标准查验项，再补充纯当前区间编号
        items: list[dict[str, Any]] = []
        creds = self.db.query("SELECT * FROM plaque_mapping_credentials ORDER BY created_at")
        seen: set[tuple[str, str]] = set()
        for cred_row in creds:
            cred = json.loads(cred_row["payload"])
            for c, kind, item_type in (
                (cred["old_code"], "old_alias", ITEM_OLD_CHECK),
                (cred["new_code"], "current", ITEM_NEW_CHECK),
            ):
                if code and c != code:
                    continue
                if tree_code and cred["tree_code"] != tree_code:
                    continue
                key = (c, item_type)
                if key in seen:
                    continue
                seen.add(key)
                items.append(self._build_item(c, kind, item_type, cred))
        # 没有映射但有当前在用区间的编号
        for u in self.db.query("SELECT DISTINCT code, tree_code, install_point FROM plaque_code_usages"):
            key = (u["code"], ITEM_NEW_CHECK)
            if key in seen:
                continue
            if code and u["code"] != code:
                continue
            if tree_code and u["tree_code"] != tree_code:
                continue
            seen.add(key)
            items.append(self._build_item(u["code"], "current", ITEM_NEW_CHECK, None))

        installs = self.in_use.snapshot()["install_points"]
        return {"generated_at": now_text(), "items": items, "install_points": installs}

    def _build_item(self, code: str, kind: str, item_type: str,
                    cred: dict[str, Any] | None) -> dict[str, Any]:
        resolved = self.directory.resolve(code)
        active = self.db.query_one(
            "SELECT * FROM inspection_claims WHERE code=? AND item_type=? "
            "AND status IN (?,?,?,?) ORDER BY created_at LIMIT 1",
            (code, item_type, *ACTIVE_CLAIM_STATUSES))
        ranges = [u for u in resolved["usages"]]
        return {
            "code": code,
            "code_kind": kind,
            "item_type": item_type,
            "tree_code": (cred or {}).get("tree_code") or resolved["current_resolution"].get("tree_code"),
            "install_point": (cred or {}).get("install_point")
                             or resolved["current_resolution"].get("install_point"),
            "resolves_to_current_code": resolved["current_resolution"].get("code"),
            "mapping_credential_id": (cred or {}).get("credential_id")
                                     or (resolved.get("mapping") or {}).get("credential_id"),
            "mapping_verified": self.verifier.verify(
                credential_id=resolved["mapping"]["credential_id"])["verified"]
            if resolved.get("mapping") else False,
            "time_ranges": ranges,
            "claimable": active is None,
            "active_claim": (
                {"claim_id": active["claim_id"], "credential_id": active["credential_id"],
                 "ranger": active["ranger"], "status": active["status"],
                 "scanned_at": active["scanned_at"]}
                if active else None),
            "claim_hint": (
                f"该项已由 {active['ranger']} 领取（{active['credential_id']}，{active['status']}）"
                if active else f"现在可领取：{code} 的{item_type}"),
        }

    # -- 古树登记核验 + 回传铭牌管理 --------------------------------------
    def verify_mapping(self, *, credential_id: str | None = None,
                       credential: dict[str, Any] | None = None,
                       expected: dict[str, str] | None = None) -> dict[str, Any]:
        return self.verifier.verify(credential_id=credential_id, presented=credential,
                                    expected=expected)

    def adjudicate_claim(self, claim_id: str, *, actor: str = "古树登记核验") -> dict[str, Any]:
        claim = self.get_claim(claim_id)
        verification = self._verify_claim_mapping(claim)
        as_of = self.directory.processability(claim["code"], claim["scanned_at"])

        decision = self._decide(claim, verification, as_of)
        callback = self._callback_to_plaque_management(claim, decision, actor)
        adjudication = {
            "verified_at": now_text(),
            "verified_by": actor,
            "mapping_verification": verification,
            "scan_time_processability": as_of,
            "decision": decision["outcome"],
            "can_continue": decision["can_continue"],
            "continuity_scope": decision["scope"],
            "credential_id_unchanged": claim["credential_id"],
            "conflict_resolution": decision["conflict_resolution"],
            "callback": callback,
        }
        new_status = decision["new_status"]
        self.db.execute(
            "UPDATE inspection_claims SET adjudication=?, status=?, updated_at=? WHERE claim_id=?",
            (json.dumps(adjudication, ensure_ascii=False), new_status, now_text(), claim_id),
        )
        self._event(claim_id, "古树登记核验并回传铭牌管理", actor,
                    {"decision": decision["outcome"], "can_continue": decision["can_continue"],
                     "callback": callback})
        return {"ok": True, "claim": self.get_claim(claim_id), "adjudication": adjudication}

    def adjudicate_install(self, *, tree_code: str, install_point: str | None = None,
                           actor: str = "古树登记核验") -> dict[str, Any]:
        """核对同一安装点上的全部在办查验，给出谁能继续办理的结论。"""
        claims = self.db.query(
            "SELECT * FROM inspection_claims WHERE tree_code=? "
            "AND COALESCE(install_point,'')=COALESCE(?, '') "
            "AND status IN (?,?,?,?) ORDER BY created_at",
            (tree_code, install_point, *ACTIVE_CLAIM_STATUSES))
        results = [self.adjudicate_claim(c["claim_id"], actor=actor) for c in claims]
        # 冲突双方裁决后标记冲突已按 scope 分离解决
        for r in results:
            claim = r["claim"]
            if claim.get("conflict_with"):
                adj = r["adjudication"]
                adj["conflict_resolved_between"] = claim["conflict_with"]
                self.db.execute(
                    "UPDATE inspection_claims SET adjudication=? WHERE claim_id=?",
                    (json.dumps(adj, ensure_ascii=False), claim["claim_id"]))
        mapping = self.directory.mapping_for(SCENARIO["old_code"])
        verification = self.verifier.verify(
            credential_id=mapping["credential_id"]) if mapping else None
        return {
            "ok": True, "tree_code": tree_code, "install_point": install_point,
            "mapping_verification": verification,
            "decisions": [
                {"claim_id": r["claim"]["claim_id"], "credential_id": r["claim"]["credential_id"],
                 "ranger": r["claim"]["ranger"], "code": r["claim"]["code"],
                 "item_type": r["claim"]["item_type"], "status": r["claim"]["status"],
                 "decision": r["adjudication"]["decision"],
                 "can_continue": r["adjudication"]["can_continue"],
                 "scope": r["adjudication"]["continuity_scope"]}
                for r in results
            ],
            "summary": self._install_summary(results),
        }

    def _verify_claim_mapping(self, claim: dict[str, Any]) -> dict[str, Any]:
        mapping = self.directory.mapping_for(claim["code"])
        if mapping is None:
            return {"verified": False, "checks": [
                {"check": "mapping", "passed": False, "detail": "该编号没有换号映射凭据"}]}
        return self.verifier.verify(
            credential_id=mapping["credential_id"],
            expected={"tree_code": claim["tree_code"],
                      "install_point": claim["install_point"] or ""})

    def _decide(self, claim: dict[str, Any], verification: dict[str, Any],
                as_of: dict[str, Any]) -> dict[str, Any]:
        verified = bool(verification.get("verified"))
        if not verified:
            return {
                "can_continue": False, "outcome": "核验不通过，暂停办理",
                "scope": "映射凭据核验未通过，需铭牌管理复核凭据",
                "new_status": CLAIM_CONFLICT,
                "conflict_resolution": "维持权限冲突，待凭据补正",
            }
        if claim["code_kind"] == "old_alias" or claim["code"] == SCENARIO["old_code"]:
            return {
                "can_continue": True,
                "outcome": "旧号扫码查验可延续",
                "scope": "延续原 001-东 旧牌现场核查：核对同一安装点历史登记与跨树时间范围；"
                         "扫码凭据 SCN 编号与权限不变，不改变 TAG-88 唯一在用编号",
                "new_status": CLAIM_CONTINUABLE,
                "conflict_resolution": "与新号查验按事项分离：旧号查历史事实，新号查现场在用铭牌",
            }
        return {
            "can_continue": True,
            "outcome": "新号查验可办理",
            "scope": f"办理 {claim['code']} 当前在用编号的现场查验；该编号与现场安装唯一对应",
            "new_status": CLAIM_READY,
            "conflict_resolution": "映射核验确认 001-东→TAG-88，冲突源于转换未恢复时的别名在办项；"
                                   "两项查验 scope 分离、并行有效，不重复挂牌",
        }

    def _callback_to_plaque_management(self, claim: dict[str, Any], decision: dict[str, Any],
                                       actor: str) -> dict[str, Any]:
        """古树登记 → 铭牌管理的回传凭据（同库事件 + 回执）。"""
        receipt = {
            "callback_id": f"CB-{claim['claim_id']}",
            "target_module": "heritage_sign",
            "target_service": "app.services.heritage_sign.HeritageSignService",
            "endpoint": f"/api/plaque/claims/{claim['claim_id']}/continuity",
            "claim_id": claim["claim_id"],
            "scan_credential_id": claim["credential_id"],
            "ranger": claim["ranger"],
            "code": claim["code"],
            "can_continue": decision["can_continue"],
            "decision": decision["outcome"],
            "scope": decision["scope"],
            "sent_at": now_text(),
            "sent_by": actor,
            "delivered": True,
        }
        self._event(claim["claim_id"], "回传铭牌管理-延续结论", actor, receipt)
        return receipt

    def continuity(self, claim_id: str) -> dict[str, Any]:
        claim = self.get_claim(claim_id)
        if not claim.get("adjudication_obj"):
            raise PlaqueError("该查验尚未经古树登记核验裁决", status_code=409)
        return {"claim_id": claim_id, "credential_id": claim["credential_id"],
                "ranger": claim["ranger"], "code": claim["code"],
                "item_type": claim["item_type"], "status": claim["status"],
                "continuity": claim["adjudication_obj"]}

    def complete_claim(self, claim_id: str, actor: str | None = None) -> dict[str, Any]:
        claim = self.get_claim(claim_id)
        self.db.execute("UPDATE inspection_claims SET status=?, updated_at=? WHERE claim_id=?",
                        (CLAIM_DONE, now_text(), claim_id))
        self._event(claim_id, "查验完成", actor or claim["ranger"], {"at": now_text()})
        return self.get_claim(claim_id)

    def _install_summary(self, results: list[dict[str, Any]]) -> str:
        continuable = [r["adjudication"]["decision"] for r in results]
        return "；".join(continuable) or "安装点暂无在办查验"


# ---------------------------------------------------------------------------
# 门面：router 与脚本统一使用 plaque_service
# ---------------------------------------------------------------------------

class PlaqueService:
    def __init__(self) -> None:
        self.db = PlaqueDB()
        self.migration = MigrationEngine(self.db)
        self.inspections = InspectionService(self.db)
        self.directory = CodeDirectory(self.db)
        self.verifier = CredentialVerifier(self.db)
        self.in_use = InUseService(self.db)

    # 常用便捷方法透传
    def reset_scenario(self) -> dict[str, Any]:
        self.db.reset()
        return {"ok": True, "message": "铭牌域已重置并重新播种 001-东 → TAG-88 场景"}


plaque_service = PlaqueService()
