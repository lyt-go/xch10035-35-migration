<template>
  <section class="page plaque-console" data-testid="plaque-migration-console">
    <header class="page-head">
      <div>
        <h2>铭牌换号迁移 · 旧号别名与查验权限控制台</h2>
        <p class="page-desc">
          SQLite 旧铭牌编号（如 <code>001-东</code>）迁移为「当前编号 + 旧牌别名」新格式；
          古树登记凭换号映射凭据实际核验，裁决旧号扫码查验能否延续并回传铭牌管理。
          标准场景：A 树 TREE-0001 东侧 <b>001-东 → TAG-88</b>。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="refresh-all" type="button" @click="refreshAll">刷新</button>
        <button class="btn ghost" data-testid="reset-scenario" type="button" @click="doReset">重置场景</button>
      </div>
    </header>

    <p v-if="notice" class="notice" :class="notice.kind" role="status">{{ notice.text }}</p>

    <!-- 迁移概览指标 -->
    <div class="stat-row">
      <article class="stat-card"><span class="stat-label">旧格式记录</span><strong class="stat-value">{{ overview?.counts.legacy_records ?? '-' }}</strong></article>
      <article class="stat-card"><span class="stat-label">新格式身份</span><strong class="stat-value">{{ overview?.counts.identities ?? '-' }}</strong></article>
      <article class="stat-card"><span class="stat-label">旧牌别名</span><strong class="stat-value">{{ overview?.counts.aliases ?? '-' }}</strong></article>
      <article class="stat-card"><span class="stat-label">编号时间区间</span><strong class="stat-value">{{ overview?.counts.code_usages ?? '-' }}</strong></article>
      <article class="stat-card"><span class="stat-label">在办查验凭据</span><strong class="stat-value">{{ activeClaimCount }}</strong></article>
      <article class="stat-card"><span class="stat-label">暂停 / 完成作业</span><strong class="stat-value">{{ overview?.counts.paused_jobs ?? 0 }} / {{ overview?.counts.completed_jobs ?? 0 }}</strong></article>
    </div>

    <!-- 迁移作业控制 -->
    <div class="panel">
      <div class="panel-head">
        <h3>迁移作业（分阶段检查点，可中断续跑）</h3>
        <div class="panel-actions">
          <button class="btn primary" data-testid="bootstrap-pause" type="button" :disabled="busy" @click="doBootstrap">
            迁移 001-东 · 取原值后停住
          </button>
          <button class="btn" data-testid="resume-job" type="button" :disabled="busy || !latestJob" @click="doResume">续跑最近作业</button>
          <button class="btn" data-testid="restart-migration" type="button" :disabled="busy" @click="doRestart">重启迁移并刷新在用</button>
        </div>
      </div>
      <div v-if="latestJob" class="job-box" :data-testid="`job-${latestJob.job_id}`">
        <div class="job-line">
          <span class="badge" :class="`status-${latestJob.status}`">{{ latestJob.status }}</span>
          <strong>{{ latestJob.job_id }}</strong>
          <span>当前阶段：{{ latestJob.stage || '—' }}</span>
          <span v-if="latestJob.stop_after">检查点：{{ latestJob.stop_after }}</span>
        </div>
        <ol class="stage-list">
          <li v-for="stage in STAGES" :key="stage" :class="stageState(stage)">
            <span class="stage-dot">{{ stageState(stage) === 'done' ? '✓' : stageState(stage) === 'pending' ? '…' : '·' }}</span>
            {{ stageLabel(stage) }}
          </li>
        </ol>
        <div v-if="latestJob.checkpoint_obj?.original_value" class="checkpoint">
          检查点已取到旧牌原值：<code>{{ latestJob.checkpoint_obj.original_value }}</code>
          <span class="muted">（{{ latestJob.checkpoint_obj.kind }}，{{ latestJob.checkpoint_obj.fetched_at }}）</span>
          <pre class="json-pre">{{ JSON.stringify(latestJob.checkpoint_obj.original_record, null, 2) }}</pre>
        </div>
        <p v-if="latestJob.message" class="muted">{{ latestJob.message }}</p>
      </div>
      <p v-else class="empty-state">尚无迁移作业，点击「迁移 001-东 · 取原值后停住」开始。</p>
    </div>

    <!-- 两个在用信息 -->
    <div class="panel">
      <div class="panel-head">
        <h3>两个在用信息（重启迁移后刷新）</h3>
        <button class="btn" type="button" :disabled="busy" @click="loadOverview">刷新在用信息</button>
      </div>
      <div class="grid-2">
        <article v-for="(info, code) in inUseCodes" :key="code" class="info-card" :data-testid="`inuse-${code}`">
          <h4><code>{{ code }}</code>
            <span class="badge" :class="info.code_kind === 'current' ? 'status-完成' : 'status-运行中'">
              {{ info.code_kind === 'current' ? '当前编号' : '旧牌别名' }}
            </span>
          </h4>
          <p>映射凭据核验：
            <span :class="info.mapping_verified ? 'ok-text' : 'err-text'">{{ info.mapping_verified ? '通过' : '未通过/缺失' }}</span>
            ｜ 原事实条目：{{ info.fact_count }}
          </p>
          <p v-if="info.identity">新格式身份：<code>{{ info.identity.current_code }}</code>
            ｜ 别名：<span v-for="a in info.identity.aliases" :key="a.code" class="alias-chip">{{ a.code }}（{{ a.valid_from }} ~ {{ a.valid_to || '至今' }}）</span>
          </p>
          <ul class="range-list">
            <li v-for="r in info.time_ranges" :key="`${r.tree_code}-${r.valid_from}`">
              {{ r.tree_code }} ｜ {{ r.valid_from }} ~ {{ r.valid_to || '至今' }}
            </li>
          </ul>
        </article>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>古树</th><th>安装点</th><th>现场唯一有效在用编号</th><th>新格式当前编号</th><th>与现场一致</th></tr></thead>
          <tbody>
            <tr v-for="inst in inUseInstalls" :key="inst.install_point">
              <td>{{ inst.tree_code }}</td>
              <td>{{ inst.install_point }}</td>
              <td><strong>{{ inst.unique_active_code || '（历史安装点，区间已结束）' }}</strong></td>
              <td>{{ inst.identity_current_code || '—' }}</td>
              <td>
                <span v-if="inst.identity_current_code" :class="inst.identity_matches_field_install ? 'ok-text' : 'err-text'">
                  {{ inst.identity_matches_field_install ? '✓ 对应现场安装' : '✗ 不一致' }}
                </span>
                <span v-else class="muted">迁移未建身份</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="panel-actions">
        <button class="btn" data-testid="integrity-check" type="button" :disabled="busy" @click="doIntegrity">运行唯一性/历史完整性校验</button>
        <pre v-if="integrity" class="json-pre">{{ JSON.stringify(integrity, null, 2) }}</pre>
      </div>
    </div>

    <!-- 铭牌列表可领项 + 扫码/申领 -->
    <div class="panel">
      <div class="panel-head">
        <h3>铭牌列表 · 现在实际可领的查验项</h3>
        <div class="claim-form">
          <label>巡护员<input v-model="claimRanger" data-testid="claim-ranger" placeholder="巡护员姓名" /></label>
          <label>办理时间<input v-model="claimAt" data-testid="claim-at" placeholder="2026-12-08 09:15:00" /></label>
          <button class="btn primary" data-testid="claim-old" type="button" :disabled="busy" @click="claimItem('001-东', '旧牌现场核查')">
            领 001-东 现场核查
          </button>
          <button class="btn primary" data-testid="claim-new" type="button" :disabled="busy" @click="claimItem('TAG-88', '新号查验')">
            领 TAG-88 新号查验
          </button>
        </div>
      </div>
      <div class="table-scroll">
        <table class="data-table" data-testid="claimable-table">
          <thead>
            <tr><th>铭牌编号</th><th>类型</th><th>查验项</th><th>古树/安装点</th><th>映射核验</th><th>时间范围</th><th>可领状态</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in claimableItems" :key="`${item.code}-${item.item_type}`" :data-testid="`claim-item-${item.code}`">
              <td><code>{{ item.code }}</code><br /><span class="muted">→ {{ item.resolves_to_current_code }}</span></td>
              <td>{{ item.code_kind === 'current' ? '当前编号' : '旧牌别名' }}</td>
              <td>{{ item.item_type }}</td>
              <td>{{ item.tree_code }}<br /><span class="muted">{{ item.install_point }}</span></td>
              <td><span :class="item.mapping_verified ? 'ok-text' : 'err-text'">{{ item.mapping_verified ? '✓' : '—' }}</span></td>
              <td class="range-cell">
                <div v-for="r in item.time_ranges" :key="`${r.tree_code}-${r.valid_from}`">
                  {{ r.tree_code }}：{{ r.valid_from.slice(0, 10) }} ~ {{ r.valid_to ? r.valid_to.slice(0, 10) : '至今' }}
                </div>
              </td>
              <td>
                <span class="badge" :class="item.claimable ? 'status-完成' : 'status-冲突'">
                  {{ item.claimable ? '可领' : '已被领取' }}
                </span>
                <div class="muted small">{{ item.claim_hint }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 查验凭据与冲突裁决 -->
    <div class="panel">
      <div class="panel-head">
        <h3>扫码/申领查验凭据 · 权限冲突与古树登记裁决</h3>
        <div class="panel-actions">
          <button class="btn primary" data-testid="adjudicate-install" type="button" :disabled="busy" @click="doAdjudicateInstall">
            进古树登记核对安装点谁能继续办理
          </button>
        </div>
      </div>
      <div class="table-scroll">
        <table class="data-table" data-testid="claims-table">
          <thead>
            <tr><th>凭据</th><th>巡护员</th><th>编号/事项</th><th>状态</th><th>冲突</th><th>古树登记裁决</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="c in claims" :key="c.claim_id" :data-testid="`claim-row-${c.claim_id}`">
              <td><code>{{ c.credential_id }}</code><br /><span class="muted">{{ c.claim_id }}</span></td>
              <td>{{ c.ranger }}</td>
              <td><code>{{ c.code }}</code><br />{{ c.item_type }}<br /><span class="muted">{{ c.scanned_at }}</span></td>
              <td><span class="badge" :class="claimStatusClass(c.status)">{{ c.status }}</span></td>
              <td>
                <span v-if="c.conflict_with" class="err-text">冲突→{{ c.conflict_with }}</span>
                <span v-else class="muted">—</span>
              </td>
              <td>
                <template v-if="c.adjudication_obj">
                  <div :class="c.adjudication_obj.can_continue ? 'ok-text' : 'err-text'">
                    {{ c.adjudication_obj.decision }}
                  </div>
                  <div class="muted small">{{ c.adjudication_obj.continuity_scope }}</div>
                  <div v-if="c.adjudication_obj.callback" class="muted small">
                    回传 {{ c.adjudication_obj.callback.callback_id }} · {{ c.adjudication_obj.callback.delivered ? '已送达铭牌管理' : '未送达' }}
                  </div>
                </template>
                <span v-else class="muted">未裁决</span>
              </td>
              <td class="row-actions">
                <button class="link" :data-testid="`verify-${c.claim_id}`" type="button" :disabled="busy" @click="doVerifyClaim(c)">
                  核验凭据并裁决
                </button>
                <button class="link" type="button" @click="loadContinuity(c.claim_id)">查延续回执</button>
              </td>
            </tr>
            <tr v-if="!claims.length"><td colspan="7" class="empty-state">还没有扫码/申领记录</td></tr>
          </tbody>
        </table>
      </div>
      <pre v-if="verificationDetail" class="json-pre">{{ JSON.stringify(verificationDetail, null, 2) }}</pre>
    </div>

    <!-- 旧码事实与当时可办理性查询 -->
    <div class="panel">
      <div class="panel-head">
        <h3>旧码原事实查询 / 扫描当时可办理性审计</h3>
      </div>
      <form class="analysis-form" @submit.prevent="queryFacts">
        <label>铭牌编号
          <input v-model="factCode" data-testid="fact-code" placeholder="001-东" style="width:160px" />
        </label>
        <label>审计时刻
          <input v-model="asOf" data-testid="as-of" placeholder="2026-12-08 09:15:00" style="width:200px" />
        </label>
        <button class="btn primary" data-testid="query-facts" type="submit">查询原事实</button>
        <button class="btn" type="button" @click="queryProcessability">查当时是否可办理</button>
      </form>
      <div v-if="processability" class="proc-box" :data-testid="`processability-${processability.phase}`">
        <strong>阶段：{{ processability.phase }}</strong>
        ｜ 当时作为在用编号可办理：
        <span :class="processability.processable_as_active ? 'ok-text' : 'err-text'">{{ processability.processable_as_active ? '是' : '否' }}</span>
        ｜ 经核验映射的历史核查可用：{{ processability.legacy_verification_available ? '是' : '否' }}
        <p class="muted">{{ processability.note }}</p>
      </div>
      <div v-if="facts" class="grid-2">
        <div class="info-card">
          <h4>编号时间范围（含跨树）</h4>
          <table class="data-table">
            <thead><tr><th>古树</th><th>起</th><th>止</th><th>当前</th></tr></thead>
            <tbody>
              <tr v-for="u in facts.usages" :key="`${u.tree_code}-${u.valid_from}`">
                <td>{{ u.tree_code }}</td><td>{{ u.valid_from }}</td><td>{{ u.valid_to || '至今' }}</td>
                <td>{{ u.is_current ? '是' : '否' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="info-card">
          <h4>历史登记事实（只追加）</h4>
          <ul class="reg-list">
            <li v-for="r in facts.registrations" :key="r.reg_id">
              <code>{{ r.reg_id }}</code> · {{ r.reg_type }} · {{ r.registered_at }} · {{ r.actor }}
            </li>
          </ul>
          <h4>旧牌原值快照</h4>
          <pre v-for="l in facts.legacy_originals" :key="l.legacy_id" class="json-pre small-pre">{{ JSON.stringify(l.payload_obj, null, 2) }}</pre>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>数据来自后端 SQLite（WORKBENCH_DB）铭牌域独立表</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  plaqueApi,
  type Claim,
  type ClaimItem,
  type CodeFact,
  type InUseSnapshot,
  type MigrationJob,
  type PlaqueCheck,
} from '@/api/plaque'

const STAGES = [
  'discover', 'fetch_original', 'verify_mapping',
  'build_new_format', 'preserve_history', 'complete',
]
const STAGE_LABELS: Record<string, string> = {
  discover: '发现 SQLite 旧记录',
  fetch_original: '取到旧牌原值（检查点）',
  verify_mapping: '核验换号映射凭据',
  build_new_format: '构建当前编号+别名新格式',
  preserve_history: '保留跨树时间范围',
  complete: '完成并刷新在用信息',
}

const busy = ref(false)
const notice = ref<{ kind: 'ok' | 'err'; text: string } | null>(null)
const errorMessage = ref('')

const overview = ref<Awaited<ReturnType<typeof plaqueApi.overview>> | null>(null)
const claimableItems = ref<ClaimItem[]>([])
const claims = ref<Claim[]>([])
const integrity = ref<{ ok: boolean; checks: PlaqueCheck[] } | null>(null)
const verificationDetail = ref<unknown>(null)
const facts = ref<CodeFact | null>(null)
const processability = ref<{ phase: string; processable_as_active: boolean; legacy_verification_available: boolean; note: string } | null>(null)

const claimRanger = ref('巡护员甲')
const claimAt = ref('2026-12-08 09:15:00')
const factCode = ref('001-东')
const asOf = ref('2026-12-08 09:15:00')

const latestJob = computed<MigrationJob | null>(() => overview.value?.latest_job ?? null)
const inUse = computed<InUseSnapshot | null>(() => overview.value?.in_use ?? null)
const inUseCodes = computed(() => inUse.value?.codes ?? {})
const inUseInstalls = computed(() => inUse.value?.install_points ?? [])
const activeClaimCount = computed(() => claims.value.filter((c) => ['进行中', '冲突', '可延续', '可办理'].includes(c.status)).length)

function flash(kind: 'ok' | 'err', text: string) {
  notice.value = { kind, text }
  if (kind === 'err') errorMessage.value = text
}

function stageState(stage: string): 'done' | 'active' | 'pending' {
  const job = latestJob.value
  if (!job) return 'pending'
  const done = new Set(job.stages.filter((s) => s.status === 'done').map((s) => s.stage))
  if (done.has(stage)) return 'done'
  if (job.stage === stage && job.status !== 'completed') return 'active'
  return 'pending'
}

function stageLabel(stage: string) {
  return STAGE_LABELS[stage] ?? stage
}

function claimStatusClass(status: string) {
  if (status === '冲突') return 'status-冲突'
  if (status === '可延续' || status === '可办理' || status === '已完成') return 'status-完成'
  return 'status-运行中'
}

async function withBusy<T>(fn: () => Promise<T>, okText?: string): Promise<T | null> {
  busy.value = true
  errorMessage.value = ''
  try {
    const result = await fn()
    if (okText) flash('ok', okText)
    return result
  } catch (error) {
    const message = error instanceof Error ? error.message : '操作失败'
    flash('err', message)
    return null
  } finally {
    busy.value = false
  }
}

async function loadOverview() {
  const data = await plaqueApi.overview()
  overview.value = data
}

async function loadClaimable() {
  const data = await plaqueApi.claimable()
  claimableItems.value = data.items
}

async function loadClaims() {
  const data = await plaqueApi.listClaims()
  claims.value = data.items
}

async function refreshAll() {
  await Promise.all([loadOverview().catch(() => null), loadClaimable().catch(() => null), loadClaims().catch(() => null)])
}

async function doBootstrap() {
  const r = await withBusy(() => plaqueApi.bootstrap(), '迁移已取到旧牌原值 001-东，作业停在 fetch_original 检查点')
  if (r) await refreshAll()
}

async function doStartPause() {
  const r = await withBusy(() => plaqueApi.startPause(), '已启动迁移并停在旧牌原值检查点')
  if (r) await refreshAll()
}

async function doResume() {
  const jobId = latestJob.value?.job_id
  if (!jobId) return
  const r = await withBusy(() => plaqueApi.resume(jobId), '迁移作业已续跑完成')
  if (r) await refreshAll()
}

async function doRestart() {
  const r = await withBusy(() => plaqueApi.restart(), '迁移已重启/续跑，两个在用信息已刷新')
  if (r) {
    overview.value = { ...(overview.value as NonNullable<typeof overview.value>), in_use: r.in_use, latest_job: r.job }
    await Promise.all([loadClaimable().catch(() => null), loadClaims().catch(() => null)])
  }
}

async function claimItem(code: string, itemType: string) {
  const ranger = claimRanger.value.trim() || '现场巡护员'
  const r = await withBusy(
    () => plaqueApi.claims({ code, ranger, at: claimAt.value || undefined, item_type: itemType }),
    `已领取 ${code} 的${itemType}`,
  )
  if (r) {
    if (r.conflict?.has_conflict) flash('err', `出现权限冲突：与 ${r.conflict.conflict_with} 同一安装点在办，请到古树登记核验裁决`)
    await refreshAll()
  }
}

async function doVerifyClaim(c: Claim) {
  const credId = (c as Claim & { snapshot_obj?: { mapping_credential_id?: string } }).snapshot_obj?.mapping_credential_id || 'PMC-20261120-001'
  const r = await withBusy(() => plaqueApi.verify({ credential_id: credId, claim_id: c.claim_id }), '古树登记核验完成，裁决已回传铭牌管理')
  if (r) {
    verificationDetail.value = r
    await loadClaims()
  }
}

async function doAdjudicateInstall() {
  const r = await withBusy(() => plaqueApi.adjudicateInstall(), '安装点全部在办查验已核对，结论已回传铭牌管理')
  if (r) {
    verificationDetail.value = r
    await loadClaims()
  }
}

async function loadContinuity(claimId: string) {
  const r = await withBusy(() => plaqueApi.continuity(claimId))
  if (r) verificationDetail.value = r
}

async function doIntegrity() {
  const r = await withBusy(() => plaqueApi.integrity())
  if (r) integrity.value = r
}

async function queryFacts() {
  const code = factCode.value.trim() || '001-东'
  const r = await withBusy(() => plaqueApi.codeFacts(code))
  if (r) facts.value = r.fact
}

async function queryProcessability() {
  const code = factCode.value.trim() || '001-东'
  const at = asOf.value.trim()
  const r = await withBusy(() => plaqueApi.processability(code, at || '2026-12-08 09:15:00'))
  if (r) processability.value = r
}

async function doReset() {
  if (!window.confirm('将清空铭牌域作业/查验记录并重新播种 001-东 → TAG-88 场景，确定？')) return
  const r = await withBusy(() => plaqueApi.reset(), '场景已重置为初始播种状态')
  if (r) {
    integrity.value = null
    verificationDetail.value = null
    facts.value = null
    processability.value = null
    await refreshAll()
  }
}

onMounted(refreshAll)
</script>

<style scoped>
.plaque-console .panel { background: transparent; border: none; margin-bottom: 18px; }
.panel-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
.panel-head h3 { margin: 0; font-size: 15px; }
.panel-actions { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.notice { padding: 8px 12px; border-radius: 6px; font-size: 13px; margin: 8px 0; }
.notice.ok { background: #ecfdf3; color: #067647; border: 1px solid #abefc6; }
.notice.err { background: #fef3f2; color: #b42318; border: 1px solid #fecdca; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #eef2f7; color: #475467; margin-right: 6px; }
.badge.status-paused { background: #fffaeb; color: #b54708; }
.badge.status-running, .badge.status-进行中, .badge.status-运行中 { background: #eff8ff; color: #175cd3; }
.badge.status-completed, .badge.status-完成, .badge.status-可延续, .badge.status-可办理 { background: #ecfdf3; color: #067647; }
.badge.status-冲突 { background: #fef3f2; color: #b42318; }
.job-box, .info-card { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; }
.job-line { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 13px; margin-bottom: 8px; }
.stage-list { list-style: none; display: flex; flex-wrap: wrap; gap: 8px; padding: 0; margin: 0 0 8px; }
.stage-list li { font-size: 12px; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); background: #f8fafc; color: var(--muted); }
.stage-list li.done { background: #ecfdf3; border-color: #abefc6; color: #067647; }
.stage-list li.active { background: #eff8ff; border-color: #b2ddff; color: #175cd3; }
.stage-dot { font-weight: bold; margin-right: 4px; }
.checkpoint { font-size: 13px; background: #f8fafc; border: 1px dashed var(--border); border-radius: 6px; padding: 8px 10px; }
.json-pre { background: #1e293b; color: #e2e8f0; border-radius: 6px; padding: 10px; font-size: 12px; overflow-x: auto; max-height: 260px; margin: 8px 0 0; white-space: pre-wrap; word-break: break-all; }
.small-pre { max-height: 180px; }
.grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; margin-bottom: 12px; }
.info-card h4 { margin: 0 0 8px; font-size: 14px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.range-list, .reg-list { margin: 0; padding-left: 18px; font-size: 12px; color: #334155; }
.range-list li, .reg-list li { margin-bottom: 4px; }
.alias-chip { display: inline-block; background: #eef2ff; color: #3730a3; border-radius: 4px; padding: 1px 6px; font-size: 12px; margin: 0 4px; }
.muted { color: var(--muted); }
.small { font-size: 12px; }
.ok-text { color: #067647; font-weight: 600; }
.err-text { color: #b42318; font-weight: 600; }
.claim-form { display: flex; gap: 8px; align-items: flex-end; flex-wrap: wrap; }
.claim-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.claim-form input { border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; width: 150px; }
.range-cell { font-size: 12px; white-space: nowrap; }
.proc-box { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; font-size: 13px; margin-bottom: 12px; }
code { background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; }
</style>
