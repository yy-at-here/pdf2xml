/**
 * サーバ（Vite プラグイン）とブラウザで共有する API の型。
 * 実装の正は Python 側（bin/review_apply.py）で、ここはその出力の写し。
 */

export type Phase = 1 | 2
export type MarkState = 'pending' | 'approved' | 'rejected' | 'manual'
export type DecisionAction = 'approve' | 'reject' | 'manual' | 'reset'

export const MARK_STATES: MarkState[] = ['pending', 'approved', 'rejected', 'manual']

export type Rect = { l: number; t: number; w: number; h: number }

export type RunInfo = {
  /** `<book>/<run>`。API のキーはすべてこの形。 */
  run: string
  book: string
  name: string
  cellCount: number
  parts: string[]
  hasPhase2Base: boolean
  phase1Marks: number
  phase2Marks: number
}

export type PartInfo = { id: string; name: string; short: string }

export type SystemInfo = {
  sheet: number
  system: number
  idxFrom: number
  idxTo: number
  /** 段の切り抜き画像 URL（無ければ null） */
  crop: string | null
}

export type CellInfo = {
  idx: number
  part: string
  number: string | null
  sheet: number
  system: number
  /** 段の切り抜き画像に対する % 座標 */
  pctOfSystem: Rect
  crop: string | null
  status: string | null
  expected: string | null
  actual: string | null
}

export type StackInfo = {
  idx: number
  sheet: number
  system: number
  pctOfSystem: Rect
  crop: string | null
}

/** CellContent（docs/specs/review-data-marks.md §2）。UI はイベント列の表示にだけ使う。 */
export type CellEvent = {
  onset: string
  dur: string
  type: string | null
  dots?: number
  pitches: string[]
  tie?: Record<string, string>
  tuplet?: string
  tupletNormal?: string
  grace?: true
  measureRest?: true
  hidden?: true
}

export type CellAttributes = {
  time: string | null
  timeSymbol: string | null
  key: number | null
  clef: string | null
}

export type CellContent = {
  attributes: CellAttributes
  midAttributes: { onset: string; index?: number; clef?: string }[]
  voices: Record<string, CellEvent[]>
}

export type MarkInfo = {
  id: string
  phase: 'structure' | 'notes'
  parts: string[]
  from: number
  to: number
  source: string
  category: string
  confidence: number | null
  reason: string
  evidence: Record<string, unknown>
  supersedes: string | null
  /** スタックマーク（全パートに掛かる）か */
  isStack: boolean
  hasProposal: boolean
  proposal: { measures: Record<string, CellContent[]> } | null
  /** マークが載っている段（scope.from の段） */
  sheet: number
  system: number
  state: MarkState
  note: string | null
  decidedAt: string | null
  /** 機械チェックのマークに AI が「問題なし」と言っている場合の理由 */
  aiDisagreements?: { part?: string; idx?: number; aiReason?: string }[]
}

export type ApplyChange = {
  part: string
  kind: string
  voice?: string
  onset?: string
  pitches?: string[]
  notes?: number
}

export type ApplyReport = {
  base: string
  applied: string[]
  stale: { mark: string; cells: { cell: string; expected: string; actual: string }[] }[]
  conflicts: { cell: string; marks: string[] }[]
  skipped: { mark: string; reason: string }[]
  errors: string[]
  warnings: string[]
  changes: Record<string, ApplyChange[]>
  divisionsScaled: Record<string, number>
  fillStatus: Record<string, number>
  measureCounts: Record<string, number>
  output?: string
  phase?: number
}

export type Counts = {
  total: number
  pending: number
  approved: number
  rejected: number
  manual: number
  withProposal: number
}

export type StateResponse = {
  run: string
  phase: Phase
  parts: PartInfo[]
  systems: SystemInfo[]
  cells: Record<string, CellInfo>
  stacks: Record<string, StackInfo>
  marks: MarkInfo[]
  counts: Counts
  /** 直近の apply の report（未実行ならサーバが 1 回走らせて入れる） */
  report: ApplyReport | null
  /** 段の描画に使っている XML（corrected があればそれ） */
  xmlSource: 'corrected' | 'base'
  hasPhase2Base: boolean
  phase1Pending: number
  mappingWarnings: unknown[]
  pageCrops: Record<string, string>
}

export type SystemResponse = {
  run: string
  phase: Phase
  sheet: number
  system: number
  idxFrom: number
  idxTo: number
  xml: string
  source: 'corrected' | 'base'
  ms: number
}

export type PreviewResponse = {
  mark: string
  before: string
  /** 提案の無いマークは null（M3。以前は空文字列だった）。 */
  after: string | null
  /** そのマーク 1 件分の変更配列（M3 で `review_apply.py preview` の形が変わった。以前はマーク id をキーにした辞書だった）。 */
  changes: ApplyChange[]
  /** 現状のセル内容（キー `P3:7`）。イベント列の差分表示に使う。 */
  current: Record<string, CellContent | null>
  errors: string[]
  stale: unknown[]
  cached: boolean
  ms: number
}

export type DecisionRequest = {
  run: string
  phase: Phase
  mark: string
  action: DecisionAction
  note?: string
}

export type DecisionResponse = {
  ok: true
  report: ApplyReport
  counts: Counts
  states: Record<string, MarkState>
  notes: Record<string, string | null>
  /** 再描画が必要な段 */
  affected: { sheet: number; system: number }[]
  ms: number
}

export type FreezeResponse = {
  ok: true
  report: ApplyReport
  check: { ok: boolean; stdout: string; stderr: string }
  ms: number
}

export type ApiError = {
  error: string
  detail?: string
  conflicts?: { cell: string; marks: string[] }[]
}

// --------------------------------------------------------------------- M3: ヒント付き再提案

export type ReproposeRequest = { run: string; phase: Phase; mark: string; hint: string }

export type ReproposeStartResponse = { jobId: string }

/** `bin/review_ai.py repropose` の stderr 進捗（`[repropose] <stage> ...`）。
 * `queued` はサーバ側の直列化待ち（Python はまだ起動していない）。 */
export type ReproposeStage = 'queued' | 'start' | 'calling' | 'parsed' | 'done'

export type ReproposeJobState = 'running' | 'done' | 'error'

/** CLI の stdout（`{ok, newMarkId, reason, durationMs, costUsd}`）。
 * `originalApproved` はサーバが完了時に付け足すフィールド（CLI の出力には無い）:
 * 元マークが再提案の実行中に承認されていた場合 `true`（重なりになるので、UI 側で
 * 「元の承認を取り消してください」と分かるようにするため）。 */
export type ReproposeResult = {
  ok: boolean
  newMarkId: string | null
  reason: string
  durationMs: number
  costUsd: number
  originalApproved?: boolean
}

export type ReproposeStatusResponse = {
  state: ReproposeJobState
  stage: ReproposeStage
  elapsedMs: number
  result?: ReproposeResult
  /** 終了コード 2（事前検証エラー）やその他の失敗の説明（stderr をそのまま） */
  error?: string
}

// --------------------------------------------------------------------- M3: 書き出し

export type ReportBucket = {
  count: number
  approved: number
  rejected: number
  manual: number
  pending: number
}

export type ReportNote = { phase: number; mark: string; action: string; note: string; ts: string }

/** `bin/review/report.py` の `report.json`（docs/specs/review-data-marks.md §11.1）。 */
export type ReportJson = {
  generatedAt: string
  run: string
  markCount: number
  totals: ReportBucket
  approvalRate: number | null
  aiProposed: ReportBucket
  aiProposedApprovalRate: number | null
  byPhase: Record<string, ReportBucket>
  byCategory: Record<string, ReportBucket>
  bySource: Record<string, ReportBucket>
  byConfidenceBand: Record<string, ReportBucket>
  notes: ReportNote[]
}

export type ExportFiles = { manualTodoMd: string; reportMd: string; reportJson: string }

export type ExportResponse = {
  ok: true
  report: ReportJson
  files: ExportFiles
  manualTodoCount: number
  ms: number
}

export type ExportFileName = 'manual-todo.md' | 'report.md' | 'report.json'

export type ExportFileResponse = { name: ExportFileName; content: string }
