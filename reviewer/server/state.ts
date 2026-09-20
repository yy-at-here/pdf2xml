import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import type {
  ApplyReport,
  CellInfo,
  Counts,
  MarkInfo,
  MarkState,
  PartInfo,
  Phase,
  StackInfo,
  StateResponse,
  SystemInfo,
} from '../src/shared/api'
import { BadRequestError, mtimeMs } from './paths'
import { pyApply, serialized } from './python'

// --------------------------------------------------------------------------- 生データ

type Manifest = {
  source: { musicxml: string; omr: string }
  sheets: { sheet: number; crops?: { ui?: string } }[]
  parts: { id: string; name: string }[]
  systems: {
    sheet: number
    system: number
    idxFrom: number
    idxTo: number
    crops?: { ui?: string }
  }[]
  mappingWarnings?: unknown[]
  measureCounts?: Record<string, number>
  cellCount?: number
}

type RawCell = {
  idx: number
  part: string
  number?: string | null
  sheet: number
  system: number
  pctOfSystem: { l: number; t: number; w: number; h: number }
  crops?: { ui?: string }
  status?: string | null
  expected?: string | null
  actual?: string | null
}

type RawStack = {
  sheet: number
  system: number
  pctOfSystem: { l: number; t: number; w: number; h: number }
  crops?: { ui?: string }
}

type RawCells = { cells: Record<string, RawCell>; stacks: Record<string, RawStack> }

type RawMark = {
  id: string
  phase: string
  scope: { parts: string[]; from: number; to?: number }
  source?: string
  category?: string
  confidence?: number | null
  reason?: string
  evidence?: Record<string, unknown>
  proposal?: MarkInfo['proposal']
  supersedes?: string | null
  aiDisagreements?: MarkInfo['aiDisagreements']
}

export type DecisionRow = { ts?: string; mark?: string; action?: string; note?: string }

const ACTION_STATE: Record<string, MarkState> = {
  approve: 'approved',
  reject: 'rejected',
  manual: 'manual',
  reset: 'pending',
}

// キャッシュ: ファイルの mtime が変わったら読み直す。
const jsonCache = new Map<string, { mtime: number; value: unknown }>()

function readJson<T>(path: string): T {
  const mtime = mtimeMs(path)
  const hit = jsonCache.get(path)
  if (hit && hit.mtime === mtime && mtime !== 0) return hit.value as T
  const value = JSON.parse(readFileSync(path, 'utf8')) as T
  jsonCache.set(path, { mtime, value })
  return value
}

export function loadManifest(runDir: string): Manifest {
  return readJson<Manifest>(join(runDir, 'manifest.json'))
}

export function loadCells(runDir: string): RawCells {
  const path = join(runDir, 'cells.json')
  if (!existsSync(path)) return { cells: {}, stacks: {} }
  return readJson<RawCells>(path)
}

export function marksPath(runDir: string, phase: Phase): string {
  return join(runDir, `phase${phase}`, 'marks.json')
}

export function decisionsPath(runDir: string, phase: Phase): string {
  return join(runDir, `phase${phase}`, 'decisions.jsonl')
}

export function correctedPath(runDir: string): string {
  return join(runDir, 'corrected.musicxml')
}

export function phase2BasePath(runDir: string): string {
  return join(runDir, 'phase2', 'base.musicxml')
}

export function loadMarks(runDir: string, phase: Phase): RawMark[] {
  const path = marksPath(runDir, phase)
  if (!existsSync(path)) return []
  const doc = readJson<RawMark[] | { marks?: RawMark[] }>(path)
  if (Array.isArray(doc)) return doc
  return doc.marks ?? []
}

export function loadDecisions(runDir: string, phase: Phase): DecisionRow[] {
  const path = decisionsPath(runDir, phase)
  if (!existsSync(path)) return []
  const out: DecisionRow[] = []
  for (const line of readFileSync(path, 'utf8').split('\n')) {
    const trimmed = line.trim()
    if (!trimmed) continue
    try {
      out.push(JSON.parse(trimmed) as DecisionRow)
    } catch {
      // 壊れた行は飛ばす（Python 側の load_decisions と同じ）
    }
  }
  return out
}

/** 決定ログを畳んで、マークごとの現在状態・メモ・最終決定時刻にする。 */
export function foldDecisions(rows: DecisionRow[]): {
  states: Record<string, MarkState>
  notes: Record<string, string | null>
  decidedAt: Record<string, string | null>
} {
  const states: Record<string, MarkState> = {}
  const notes: Record<string, string | null> = {}
  const decidedAt: Record<string, string | null> = {}
  for (const row of rows) {
    const id = row.mark
    const action = row.action
    if (!id || !action || !(action in ACTION_STATE)) continue
    states[id] = ACTION_STATE[action]
    notes[id] = typeof row.note === 'string' && row.note !== '' ? row.note : null
    decidedAt[id] = row.ts ?? null
  }
  return { states, notes, decidedAt }
}

// --------------------------------------------------------------------------- apply

type AppliedEntry = { phase: Phase; report: ApplyReport; stamp: string }

const applied = new Map<string, AppliedEntry>()

function applyStamp(runDir: string, phase: Phase): string {
  return [
    mtimeMs(decisionsPath(runDir, phase)),
    mtimeMs(marksPath(runDir, phase)),
    mtimeMs(phase2BasePath(runDir)),
  ].join(':')
}

/**
 * corrected.musicxml を「このフェーズの承認済み」に合わせる。
 *
 * corrected.musicxml は 1 本しかないので、フェーズを切り替えたら必ず apply し直す。
 * 決定ログ・マーク・ベースが変わっていなければ前回の report を使い回す。
 */
export async function ensureApplied(
  runKey: string,
  runDir: string,
  phase: Phase,
  force = false,
): Promise<ApplyReport> {
  const stamp = applyStamp(runDir, phase)
  const hit = applied.get(runKey)
  if (!force && hit && hit.phase === phase && hit.stamp === stamp) return hit.report
  return serialized(runKey, async () => {
    const again = applied.get(runKey)
    if (!force && again && again.phase === phase && again.stamp === applyStamp(runDir, phase)) {
      return again.report
    }
    const report = await pyApply<ApplyReport>(runDir, phase)
    applied.set(runKey, { phase, report, stamp: applyStamp(runDir, phase) })
    return report
  })
}

export function invalidateApplied(runKey: string): void {
  applied.delete(runKey)
}

export function lastReport(runKey: string): ApplyReport | null {
  return applied.get(runKey)?.report ?? null
}

// --------------------------------------------------------------------------- 組み立て

const SHORT_NAMES: Record<string, string> = {
  'violin 1': 'Vn1',
  'violin 2': 'Vn2',
  viola: 'Va',
  cello: 'Vc',
  violoncello: 'Vc',
}

export function shortName(id: string, name: string): string {
  return SHORT_NAMES[name.trim().toLowerCase()] ?? name.trim() ?? id
}

export function partInfos(runDir: string): PartInfo[] {
  return loadManifest(runDir).parts.map((p) => ({
    id: p.id,
    name: p.name,
    short: shortName(p.id, p.name),
  }))
}

export function cropUrl(runKey: string, rel: string | undefined | null): string | null {
  if (!rel) return null
  return `/api/crop?run=${encodeURIComponent(runKey)}&path=${encodeURIComponent(rel)}`
}

export function systemsOf(runKey: string, runDir: string): SystemInfo[] {
  return loadManifest(runDir).systems.map((s) => ({
    sheet: s.sheet,
    system: s.system,
    idxFrom: s.idxFrom,
    idxTo: s.idxTo,
    crop: cropUrl(runKey, s.crops?.ui),
  }))
}

/** idx が載っている段（無ければ null）。 */
export function systemOfIdx(systems: SystemInfo[], idx: number): SystemInfo | null {
  return systems.find((s) => idx >= s.idxFrom && idx <= s.idxTo) ?? null
}

/** [from..to] に掛かる段すべて。 */
export function systemsOfRange(
  systems: SystemInfo[],
  from: number,
  to: number,
): { sheet: number; system: number }[] {
  return systems
    .filter((s) => to >= s.idxFrom && from <= s.idxTo)
    .map((s) => ({ sheet: s.sheet, system: s.system }))
}

export function buildMarks(
  runDir: string,
  phase: Phase,
  systems: SystemInfo[],
  partCount: number,
): MarkInfo[] {
  const raw = loadMarks(runDir, phase)
  const { states, notes, decidedAt } = foldDecisions(loadDecisions(runDir, phase))
  const out: MarkInfo[] = raw.map((m) => {
    const from = Number(m.scope?.from ?? 0)
    const to = Number(m.scope?.to ?? from)
    const parts = m.scope?.parts ?? []
    const sys = systemOfIdx(systems, from)
    const proposal = m.proposal ?? null
    return {
      id: m.id,
      phase: m.phase === 'structure' ? 'structure' : 'notes',
      parts,
      from,
      to,
      source: m.source ?? 'rule',
      category: m.category ?? 'other',
      confidence: m.confidence ?? null,
      reason: m.reason ?? '',
      evidence: m.evidence ?? {},
      supersedes: m.supersedes ?? null,
      isStack: parts.length >= partCount && partCount > 0,
      hasProposal: !!proposal,
      proposal,
      sheet: sys?.sheet ?? 0,
      system: sys?.system ?? 0,
      state: states[m.id] ?? 'pending',
      note: notes[m.id] ?? null,
      decidedAt: decidedAt[m.id] ?? null,
      aiDisagreements: m.aiDisagreements,
    }
  })
  // 楽譜順（idx → パート順 → id）で返す。UI の既定の並び。
  const partOrder = new Map(loadManifest(runDir).parts.map((p, i) => [p.id, i]))
  out.sort((a, b) => {
    if (a.from !== b.from) return a.from - b.from
    const pa = partOrder.get(a.parts[0] ?? '') ?? 99
    const pb = partOrder.get(b.parts[0] ?? '') ?? 99
    if (pa !== pb) return pa - pb
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0
  })
  return out
}

export function countMarks(marks: MarkInfo[]): Counts {
  const counts: Counts = {
    total: marks.length,
    pending: 0,
    approved: 0,
    rejected: 0,
    manual: 0,
    withProposal: 0,
  }
  for (const m of marks) {
    counts[m.state] += 1
    if (m.hasProposal) counts.withProposal += 1
  }
  return counts
}

export async function buildState(
  runKey: string,
  runDir: string,
  phase: Phase,
): Promise<StateResponse> {
  const manifest = loadManifest(runDir)
  if (phase === 2 && !existsSync(phase2BasePath(runDir))) {
    throw new BadRequestError(
      'フェーズ 2 のベース（phase2/base.musicxml）がありません。先に構造を確定してください。',
    )
  }
  const report = await ensureApplied(runKey, runDir, phase)
  const parts = partInfos(runDir)
  const systems = systemsOf(runKey, runDir)
  const raw = loadCells(runDir)

  const cells: Record<string, CellInfo> = {}
  for (const [key, c] of Object.entries(raw.cells)) {
    cells[key] = {
      idx: c.idx,
      part: c.part,
      number: c.number ?? null,
      sheet: c.sheet,
      system: c.system,
      pctOfSystem: c.pctOfSystem,
      crop: cropUrl(runKey, c.crops?.ui),
      status: c.status ?? null,
      expected: c.expected ?? null,
      actual: c.actual ?? null,
    }
  }
  const stacks: Record<string, StackInfo> = {}
  for (const [key, s] of Object.entries(raw.stacks)) {
    stacks[key] = {
      idx: Number(key),
      sheet: s.sheet,
      system: s.system,
      pctOfSystem: s.pctOfSystem,
      crop: cropUrl(runKey, s.crops?.ui),
    }
  }

  const marks = buildMarks(runDir, phase, systems, parts.length)
  const phase1Marks = buildMarks(runDir, 1, systems, parts.length)
  const pageCrops: Record<string, string> = {}
  for (const sheet of manifest.sheets ?? []) {
    const url = cropUrl(runKey, sheet.crops?.ui)
    if (url) pageCrops[String(sheet.sheet)] = url
  }

  return {
    run: runKey,
    phase,
    parts,
    systems,
    cells,
    stacks,
    marks,
    counts: countMarks(marks),
    report,
    xmlSource: existsSync(correctedPath(runDir)) ? 'corrected' : 'base',
    hasPhase2Base: existsSync(phase2BasePath(runDir)),
    phase1Pending: phase1Marks.filter((m) => m.state === 'pending').length,
    mappingWarnings: manifest.mappingWarnings ?? [],
    pageCrops,
  }
}
