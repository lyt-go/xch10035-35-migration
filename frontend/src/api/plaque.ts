/** 铭牌换号迁移控制台的接口封装。 */
import { request } from './client'

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const body = await response.json().catch(() => ({}))
  if (!response.ok && body?.ok !== false) {
    throw new Error(body?.detail || body?.message || `接口返回 ${response.status}`)
  }
  return body as T
}

function post<T>(path: string, payload?: unknown): Promise<T> {
  return call<T>(path, { method: 'POST', body: JSON.stringify(payload ?? {}) })
}

function get<T>(path: string): Promise<T> {
  return call<T>(path)
}

export type PlaqueCheck = { check: string; passed: boolean; detail: string }

export type Verification = {
  verified: boolean
  checks: PlaqueCheck[]
  credential: Record<string, unknown> | null
  mapping: Record<string, unknown> | null
}

export type Claim = {
  claim_id: string
  credential_id: string
  ranger: string
  code: string
  code_kind: string
  tree_code: string
  install_point: string | null
  item_type: string
  source: string
  status: string
  scanned_at: string
  conflict_with: string | null
  conflict_note: string | null
  adjudication_obj?: {
    decision?: string
    can_continue?: boolean
    continuity_scope?: string
    credential_id_unchanged?: string
    callback?: { callback_id?: string; delivered?: boolean }
  } | null
}

export type ClaimItem = {
  code: string
  code_kind: string
  item_type: string
  tree_code: string
  install_point: string | null
  resolves_to_current_code: string
  mapping_credential_id: string | null
  mapping_verified: boolean
  claimable: boolean
  claim_hint: string
  active_claim: { claim_id: string; credential_id: string; ranger: string; status: string; scanned_at: string } | null
  time_ranges: { tree_code: string; install_point: string | null; valid_from: string; valid_to: string | null; is_current: boolean }[]
}

export type JobStage = { stage: string; status: string; at: string; actor?: string; detail?: unknown }
export type MigrationJob = {
  job_id: string
  status: string
  stage: string
  stop_after: string | null
  stages: JobStage[]
  checkpoint_obj?: {
    original_value?: string
    original_record?: Record<string, unknown>
    kind?: string
    fetched_at?: string
  } | null
  message?: string
}

export type InUseSnapshot = {
  refreshed_at: string
  install_points: {
    tree_code: string
    install_point: string
    active: boolean
    unique_active_code: string | null
    identity_current_code: string | null
    identity_matches_field_install: boolean
    field_install_verified: boolean
  }[]
  codes: Record<string, {
    code: string
    code_kind: string
    mapping_verified: boolean
    fact_count: number
    identity: { current_code: string; aliases: { code: string; valid_from: string | null; valid_to: string | null }[] } | null
    time_ranges: { tree_code: string; valid_from: string; valid_to: string | null }[]
  }>
}

export type CodeFact = {
  code: string
  code_kind: string
  current_resolution: { code?: string; tree_code?: string; install_point?: string | null }
  usages: { tree_code: string; install_point: string | null; valid_from: string; valid_to: string | null; is_current: boolean }[]
  registrations: { reg_id: string; reg_type: string; registered_at: string; actor: string; detail_obj?: Record<string, unknown> }[]
  mapping: { credential_id: string; old_code: string; new_code: string; replaced_at: string } | null
  identity: InUseSnapshot['codes'][string]['identity']
  legacy_originals: { legacy_id: string; payload_obj: Record<string, unknown> }[]
}

export const plaqueApi = {
  overview: () => get<{ ok: boolean; counts: Record<string, number>; latest_job: MigrationJob | null; in_use: InUseSnapshot }>('/api/plaque-migration/overview'),
  bootstrap: () => post<{ ok: boolean; reused: boolean; message: string; job: MigrationJob }>('/api/plaque-migration/bootstrap'),
  startPause: () => post<{ ok: boolean; job: MigrationJob; message?: string }>('/api/plaque-migration/start', { old_code: '001-东', stop_after: 'fetch_original' }),
  resume: (jobId: string) => post<{ ok: boolean; job: MigrationJob; message?: string }>(`/api/plaque-migration/jobs/${jobId}/resume`, {}),
  restart: () => post<{ ok: boolean; job: MigrationJob; in_use: InUseSnapshot; message?: string }>('/api/plaque-migration/restart', {}),
  jobs: () => get<{ ok: boolean; items: MigrationJob[] }>('/api/plaque-migration/jobs'),
  claimable: (code?: string) => get<{ ok: boolean; items: ClaimItem[]; install_points: InUseSnapshot['install_points'] }>(`/api/plaque/claimable${code ? `?code=${encodeURIComponent(code)}` : ''}`),
  scans: (body: { code: string; ranger: string; at?: string; item_type?: string }) =>
    post<{ ok: boolean; claim: Claim; conflict: { has_conflict: boolean; conflict_with: string } | null; as_of?: { phase: string; processable_as_active: boolean; note?: string } }>('/api/plaque/scans', body),
  claims: (body: { code: string; ranger: string; at?: string; item_type?: string }) =>
    post<{ ok: boolean; claim: Claim; conflict: { has_conflict: boolean; conflict_with: string } | null }>('/api/plaque/claims', { ...body, source: 'list' }),
  listClaims: () => get<{ ok: boolean; items: Claim[] }>('/api/plaque/claims'),
  verify: (body: { credential_id?: string; claim_id?: string; old_code?: string; new_code?: string }) =>
    post<{ ok: boolean; verified: boolean; verification: Verification; message: string; adjudication?: { decision: string; can_continue: boolean; callback?: { callback_id: string; delivered: boolean } } }>('/api/tree_register/plaque-mapping/verify', body),
  adjudicateInstall: () =>
    post<{ ok: boolean; summary: string; decisions: { claim_id: string; credential_id: string; ranger: string; code: string; item_type: string; status: string; decision: string; can_continue: boolean; scope: string }[] }>('/api/tree_register/plaque-mapping/adjudicate', { tree_code: 'TREE-0001', install_point: 'INST-TREE-0001-EAST' }),
  continuity: (claimId: string) => get<{ ok: boolean; status: string; continuity: { decision: string; can_continue: boolean; continuity_scope: string; callback?: { callback_id: string } } }>(`/api/plaque/claims/${claimId}/continuity`),
  codeFacts: (code: string) => get<{ ok: boolean; fact: CodeFact }>(`/api/plaque/codes/${encodeURIComponent(code)}`),
  processability: (code: string, at: string) => get<{ ok: boolean; phase: string; processable_as_active: boolean; legacy_verification_available: boolean; note: string }>(`/api/plaque/codes/${encodeURIComponent(code)}/processability?at=${encodeURIComponent(at)}`),
  integrity: () => post<{ ok: boolean; checks: PlaqueCheck[] }>('/api/plaque/integrity-check'),
  reset: () => post<{ ok: boolean; message: string }>('/api/plaque/reset'),
}
