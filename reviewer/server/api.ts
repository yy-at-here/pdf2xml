import { appendFileSync, existsSync, mkdirSync, readFileSync } from 'node:fs'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { dirname, extname, isAbsolute, join, resolve } from 'node:path'
import type {
  ApplyReport,
  CellContent,
  DecisionRequest,
  DecisionResponse,
  ExportFileName,
  ExportFileResponse,
  ExportResponse,
  FreezeResponse,
  MarkInfo,
  MarkState,
  Phase,
  PreviewResponse,
  ReportJson,
  ReproposeRequest,
  ReproposeStartResponse,
  ReproposeStatusResponse,
  RunInfo,
  SystemResponse,
} from '../src/shared/api'
import {
  BadRequestError,
  listRunKeys,
  mtimeMs,
  REPO_ROOT,
  resolveRunDir,
  resolveRunFile,
} from './paths'
import {
  PythonError,
  pyCell,
  pyCheck,
  pyExcerpt,
  pyExport,
  pyFreeze,
  pyPreview,
  serialized,
} from './python'
import { getJob, ReproposeConflictError, startRepropose } from './repropose'
import {
  buildMarks,
  buildState,
  correctedPath,
  countMarks,
  decisionsPath,
  ensureApplied,
  invalidateApplied,
  loadManifest,
  loadMarks,
  partInfos,
  phase2BasePath,
  systemsOf,
  systemsOfRange,
} from './state'

const MAX_BODY_BYTES = 1_000_000

type Ctx = { runKey: string; runDir: string; phase: Phase }

export function createApiHandler() {
  return function apiHandler(req: IncomingMessage, res: ServerResponse): void {
    void handle(req, res).catch((error: unknown) => {
      sendError(res, error)
    })
  }
}

async function handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const url = new URL(req.url ?? '/', 'http://localhost')
  const path = url.pathname.replace(/\/+$/, '') || '/'
  const method = req.method ?? 'GET'

  if (method === 'GET' && path === '/runs') return sendJson(res, 200, { runs: listRuns() })
  if (method === 'GET' && path === '/state') return await getState(res, ctx(url))
  if (method === 'GET' && path === '/system') return await getSystem(res, url, ctx(url))
  if (method === 'GET' && path === '/preview') return await getPreview(res, url, ctx(url))
  if (method === 'GET' && path === '/crop') return getCrop(res, url)
  if (method === 'POST' && path === '/decisions') return await postDecision(req, res)
  if (method === 'POST' && path === '/freeze') return await postFreeze(req, res)
  if (method === 'POST' && path === '/repropose') return await postRepropose(req, res)
  if (method === 'GET' && path === '/repropose/status') return getReproposeStatus(res, url)
  if (method === 'POST' && path === '/export') return await postExport(req, res)
  if (method === 'GET' && path === '/export/file') return getExportFile(res, url)

  sendJson(res, 404, { error: `見つかりません: ${method} ${path}` })
}

function ctx(url: URL): Ctx {
  const runKey = url.searchParams.get('run')
  const runDir = resolveRunDir(runKey)
  return { runKey: runKey as string, runDir, phase: parsePhase(url.searchParams.get('phase')) }
}

function parsePhase(raw: string | null): Phase {
  const n = Number(raw ?? '1')
  if (n !== 1 && n !== 2) throw new BadRequestError(`phase は 1 か 2 です: ${raw}`)
  return n
}

// --------------------------------------------------------------------------- GET /runs

function listRuns(): RunInfo[] {
  const out: RunInfo[] = []
  for (const key of listRunKeys()) {
    try {
      const dir = resolveRunDir(key)
      const manifest = loadManifest(dir)
      const [book, name] = key.split('/')
      out.push({
        run: key,
        book,
        name,
        cellCount: manifest.cellCount ?? 0,
        parts: manifest.parts.map((p) => p.id),
        hasPhase2Base: existsSync(phase2BasePath(dir)),
        phase1Marks: loadMarks(dir, 1).length,
        phase2Marks: loadMarks(dir, 2).length,
      })
    } catch {
      // 壊れた実行ディレクトリは一覧から外す
    }
  }
  return out
}

// --------------------------------------------------------------------------- GET /state

async function getState(res: ServerResponse, c: Ctx): Promise<void> {
  sendJson(res, 200, await buildState(c.runKey, c.runDir, c.phase))
}

// --------------------------------------------------------------------------- GET /system

const systemCache = new Map<string, { stamp: string; xml: string }>()

async function getSystem(res: ServerResponse, url: URL, c: Ctx): Promise<void> {
  const sheet = Number(url.searchParams.get('sheet'))
  const system = Number(url.searchParams.get('system'))
  const systems = systemsOf(c.runKey, c.runDir)
  const found = systems.find((s) => s.sheet === sheet && s.system === system)
  if (!found) throw new BadRequestError(`段が見つかりません: sheet=${sheet} system=${system}`)

  const started = Date.now()
  await ensureApplied(c.runKey, c.runDir, c.phase)
  const xmlPath = existsSync(correctedPath(c.runDir))
    ? correctedPath(c.runDir)
    : basePathFor(c.runDir, c.phase)
  const stamp = `${mtimeMs(xmlPath)}`
  const key = `${c.runDir}|${c.phase}|${sheet}|${system}`
  const hit = systemCache.get(key)
  let xml: string
  if (hit && hit.stamp === stamp) {
    xml = hit.xml
  } else {
    const parts = partInfos(c.runDir)
    xml = await serialized(c.runKey, () =>
      pyExcerpt(
        xmlPath,
        parts.map((p) => p.id),
        found.idxFrom,
        found.idxTo,
        parts.map((p) => p.short),
      ),
    )
    systemCache.set(key, { stamp, xml })
  }
  const body: SystemResponse = {
    run: c.runKey,
    phase: c.phase,
    sheet,
    system,
    idxFrom: found.idxFrom,
    idxTo: found.idxTo,
    xml,
    source: xmlPath === correctedPath(c.runDir) ? 'corrected' : 'base',
    ms: Date.now() - started,
  }
  sendJson(res, 200, body)
}

/**
 * そのフェーズのベース XML（Python 側の base_path_for / resolve_manifest_path と同じ規則）。
 * manifest の source.musicxml は実行ディレクトリ基準（新しい manifest）か
 * リポジトリルート基準（古い manifest）なので、実行ディレクトリ → リポジトリルート → cwd の順に探す。
 */
function basePathFor(runDir: string, phase: Phase): string {
  if (phase === 2 && existsSync(phase2BasePath(runDir))) return phase2BasePath(runDir)
  const rel = loadManifest(runDir).source.musicxml
  if (isAbsolute(rel)) return rel
  for (const root of [runDir, REPO_ROOT, process.cwd()]) {
    const candidate = resolve(root, rel)
    if (existsSync(candidate)) return candidate
  }
  return rel
}

// --------------------------------------------------------------------------- GET /preview

const previewCache = new Map<string, PreviewResponse>()
const cellCache = new Map<string, CellContent | null>()

async function getPreview(res: ServerResponse, url: URL, c: Ctx): Promise<void> {
  const markId = url.searchParams.get('mark')
  if (!markId) throw new BadRequestError('mark を指定してください')
  const started = Date.now()
  const parts = partInfos(c.runDir)
  const marks = buildMarks(c.runDir, c.phase, systemsOf(c.runKey, c.runDir), parts.length)
  const mark = marks.find((m) => m.id === markId)
  if (!mark) throw new BadRequestError(`マークが見つかりません: ${markId}`)

  const base = basePathFor(c.runDir, c.phase)
  const stamp = `${mtimeMs(base)}`
  const key = `${c.runDir}|${c.phase}|${markId}|${stamp}`
  const hit = previewCache.get(key)
  if (hit) {
    sendJson(res, 200, { ...hit, cached: true, ms: Date.now() - started })
    return
  }

  const body = await serialized(c.runKey, async () => {
    const current = await currentCells(base, stamp, mark)
    // review_apply.py preview は提案の無いマーク（機械チェックのみ）でも
    // {before, after:null, changes:[]} を返すようになった（M3）ので、常にこれを呼ぶ。
    const out = await pyPreview<{
      before: string
      after: string | null
      changes: PreviewResponse['changes']
      errors: string[] | null
      stale: unknown[] | null
    }>(
      c.runDir,
      c.phase,
      markId,
      // excerpt の --part-names は位置で対応するので、プレビューに入るパートだけを渡す
      mark.parts.map((id) => parts.find((p) => p.id === id)?.short ?? id),
    )
    return {
      mark: markId,
      before: out.before,
      after: out.after,
      changes: out.changes ?? [],
      current,
      errors: out.errors ?? [],
      stale: out.stale ?? [],
      cached: false,
      ms: 0,
    } satisfies PreviewResponse
  })
  previewCache.set(key, body)
  sendJson(res, 200, { ...body, ms: Date.now() - started })
}

/** マークが掛かっているセルの現在の CellContent（イベント列の差分表示用）。 */
async function currentCells(
  base: string,
  stamp: string,
  mark: MarkInfo,
): Promise<Record<string, CellContent | null>> {
  const out: Record<string, CellContent | null> = {}
  for (const part of mark.parts) {
    for (let idx = mark.from; idx <= mark.to; idx += 1) {
      const cellKey = `${part}:${idx}`
      const ck = `${base}|${stamp}|${cellKey}`
      if (!cellCache.has(ck)) {
        try {
          const info = await pyCell<{ content: CellContent }>(base, part, idx)
          cellCache.set(ck, info.content ?? null)
        } catch {
          cellCache.set(ck, null)
        }
      }
      out[cellKey] = cellCache.get(ck) ?? null
    }
  }
  return out
}

// --------------------------------------------------------------------------- POST /decisions

const INVERSE: Record<MarkState, DecisionRequest['action']> = {
  pending: 'reset',
  approved: 'approve',
  rejected: 'reject',
  manual: 'manual',
}

async function postDecision(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const body = parseJsonBody<DecisionRequest>(await readBody(req))
  const runDir = resolveRunDir(body.run)
  const runKey = body.run
  const phase = parsePhase(String(body.phase ?? 1))
  const action = body.action
  if (!['approve', 'reject', 'manual', 'reset'].includes(action)) {
    throw new BadRequestError(`action が不正です: ${action}`)
  }
  const parts = partInfos(runDir)
  const systems = systemsOf(runKey, runDir)
  const before = buildMarks(runDir, phase, systems, parts.length)
  const mark = before.find((m) => m.id === body.mark)
  if (!mark) throw new BadRequestError(`マークが見つかりません: ${body.mark}`)
  if (action === 'approve' && !mark.hasProposal) {
    throw new BadRequestError(`提案の無いマークは承認できません: ${mark.id}`)
  }

  const started = Date.now()
  append(runDir, phase, { ts: nowIso(), mark: mark.id, action, note: body.note })
  invalidateApplied(runKey)
  let report = await ensureApplied(runKey, runDir, phase, true)

  const conflicts = (report.conflicts ?? []).filter((c) => c.marks.includes(mark.id))
  if (conflicts.length > 0) {
    // 重なりは適用されない（report の errors にも出る）。記録を取り消して 409 を返す。
    append(runDir, phase, {
      ts: nowIso(),
      mark: mark.id,
      action: INVERSE[mark.state],
      note: '重なりのため自動で取り消し',
    })
    invalidateApplied(runKey)
    report = await ensureApplied(runKey, runDir, phase, true)
    sendJson(res, 409, {
      error: '同じセルに掛かる承認がすでにあります（この承認は取り消しました）',
      conflicts,
      detail: (report.errors ?? []).join(' / '),
    })
    return
  }

  const after = buildMarks(runDir, phase, systems, parts.length)
  const states: Record<string, MarkState> = {}
  const notes: Record<string, string | null> = {}
  for (const m of after) {
    states[m.id] = m.state
    notes[m.id] = m.note
  }
  // 承認は attributes の正規化で次の小節にも効きうるので、1 つ後ろの段まで含める
  const affected = systemsOfRange(systems, mark.from, mark.to + 1)
  const body2: DecisionResponse = {
    ok: true,
    report,
    counts: countMarks(after),
    states,
    notes,
    affected,
    ms: Date.now() - started,
  }
  sendJson(res, 200, body2)
}

function append(runDir: string, phase: Phase, row: Record<string, unknown>): void {
  const path = decisionsPath(runDir, phase)
  mkdirSync(dirname(path), { recursive: true })
  const clean: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(row)) {
    if (v !== undefined && v !== null && v !== '') clean[k] = v
  }
  appendFileSync(path, `${JSON.stringify(clean)}\n`, 'utf8')
}

function nowIso(): string {
  return `${new Date().toISOString().replace(/\.\d+Z$/, '')}Z`
}

// --------------------------------------------------------------------------- POST /freeze

async function postFreeze(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const body = parseJsonBody<{ run: string }>(await readBody(req))
  const runDir = resolveRunDir(body.run)
  const started = Date.now()
  const out = await serialized(body.run, async () => {
    const report = await pyFreeze<ApplyReport>(runDir)
    const check = await pyCheck(runDir, 2, phase2BasePath(runDir))
    return { report, check }
  })
  invalidateApplied(body.run)
  systemCache.clear()
  previewCache.clear()
  const payload: FreezeResponse = { ok: true, ...out, ms: Date.now() - started }
  sendJson(res, 200, payload)
}

// --------------------------------------------------------------------------- POST /repropose, GET /repropose/status

async function postRepropose(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const body = parseJsonBody<ReproposeRequest>(await readBody(req))
  const runDir = resolveRunDir(body.run)
  const runKey = body.run
  const phase = parsePhase(String(body.phase ?? 2))
  if (phase !== 2) throw new BadRequestError('ヒント付き再提案はフェーズ 2 のみです')
  const mark = body.mark
  const hint = (body.hint ?? '').trim()
  if (!mark) throw new BadRequestError('mark を指定してください')
  if (!hint) throw new BadRequestError('ヒントを入力してください')

  // マークの存在だけ先に確かめる（scope・承認済みチェックは Python 側が行い、
  // 検証エラーは終了コード 2 として GET /repropose/status の error に出す）。
  const parts = partInfos(runDir)
  const systems = systemsOf(runKey, runDir)
  const marks = buildMarks(runDir, phase, systems, parts.length)
  if (!marks.some((m) => m.id === mark)) {
    throw new BadRequestError(`マークが見つかりません: ${mark}`)
  }

  try {
    const job = startRepropose(runKey, runDir, phase, mark, hint)
    const payload: ReproposeStartResponse = { jobId: job.id }
    sendJson(res, 200, payload)
  } catch (error) {
    if (error instanceof ReproposeConflictError) {
      sendJson(res, 409, { error: error.message })
      return
    }
    throw error
  }
}

function getReproposeStatus(res: ServerResponse, url: URL): void {
  const runKey = url.searchParams.get('run')
  if (!runKey) throw new BadRequestError('run を指定してください')
  // run の形式だけ検証する（実在確認は起動時に済んでいる）
  resolveRunDir(runKey)
  const jobId = url.searchParams.get('job')
  if (!jobId) throw new BadRequestError('job を指定してください')
  const job = getJob(jobId)
  if (!job || job.runKey !== runKey) {
    sendJson(res, 404, { error: `ジョブが見つかりません: ${jobId}` })
    return
  }
  // state キャッシュの無効化はジョブ完了時点で repropose.ts の finish() が
  // 確実に行う（ここでのポーリングを待たない）。
  const elapsedMs = (job.finishedAt ?? Date.now()) - job.startedAt
  const payload: ReproposeStatusResponse = {
    state: job.state,
    stage: job.stage,
    elapsedMs,
    ...(job.result ? { result: job.result } : {}),
    ...(job.error ? { error: job.error } : {}),
  }
  sendJson(res, 200, payload)
}

// --------------------------------------------------------------------------- POST /export, GET /export/file

const EXPORT_FILES: Record<ExportFileName, string> = {
  'manual-todo.md': 'manual-todo.md',
  'report.md': 'report.md',
  'report.json': 'report.json',
}

async function postExport(req: IncomingMessage, res: ServerResponse): Promise<void> {
  const body = parseJsonBody<{ run: string }>(await readBody(req))
  const runDir = resolveRunDir(body.run)
  const started = Date.now()
  const out = await serialized(body.run, () =>
    pyExport<{
      reportJson: string
      reportMd: string
      manualTodoMd: string
      markCount: number
      approvalRate: number | null
      aiProposedApprovalRate: number | null
      manualTodoCount: number
    }>(runDir),
  )
  const report = JSON.parse(readFileSync(out.reportJson, 'utf8')) as ReportJson
  const payload: ExportResponse = {
    ok: true,
    report,
    files: { manualTodoMd: out.manualTodoMd, reportMd: out.reportMd, reportJson: out.reportJson },
    manualTodoCount: out.manualTodoCount,
    ms: Date.now() - started,
  }
  sendJson(res, 200, payload)
}

function getExportFile(res: ServerResponse, url: URL): void {
  const runDir = resolveRunDir(url.searchParams.get('run'))
  const name = url.searchParams.get('name') as ExportFileName | null
  if (!name || !(name in EXPORT_FILES)) {
    throw new BadRequestError(`許可されていないファイル名です: ${name}`)
  }
  const file = join(runDir, EXPORT_FILES[name])
  if (!existsSync(file)) {
    sendJson(res, 404, { error: `書き出しをまず実行してください: ${name}` })
    return
  }
  const content = readFileSync(file, 'utf8')
  const payload: ExportFileResponse = { name, content }
  sendJson(res, 200, payload)
}

// --------------------------------------------------------------------------- GET /crop

const CONTENT_TYPES: Record<string, string> = {
  '.webp': 'image/webp',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
}

function getCrop(res: ServerResponse, url: URL): void {
  const runDir = resolveRunDir(url.searchParams.get('run'))
  const rel = url.searchParams.get('path') ?? ''
  const file = resolveRunFile(runDir, rel, 'crops/ui/')
  if (!existsSync(file)) {
    sendJson(res, 404, { error: `切り抜きがありません: ${rel}` })
    return
  }
  const buf = readFileSync(file)
  res.writeHead(200, {
    'Content-Type': CONTENT_TYPES[extname(file).toLowerCase()] ?? 'application/octet-stream',
    'Content-Length': String(buf.length),
    'Cache-Control': 'public, max-age=3600',
  })
  res.end(buf)
}

// --------------------------------------------------------------------------- 入出力

async function readBody(req: IncomingMessage): Promise<string> {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req) {
    const buffer = chunk as Buffer
    size += buffer.length
    if (size > MAX_BODY_BYTES) throw new BadRequestError('リクエストボディが大きすぎます')
    chunks.push(buffer)
  }
  return Buffer.concat(chunks).toString('utf8')
}

function parseJsonBody<T>(raw: string): T {
  try {
    return JSON.parse(raw) as T
  } catch {
    throw new BadRequestError('JSON として解釈できません')
  }
}

function sendJson(res: ServerResponse, status: number, body: unknown): void {
  const text = JSON.stringify(body)
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': String(Buffer.byteLength(text)),
    'Cache-Control': 'no-store',
  })
  res.end(text)
}

function sendError(res: ServerResponse, error: unknown): void {
  if (res.headersSent) {
    res.end()
    return
  }
  if (error instanceof BadRequestError) {
    sendJson(res, 400, { error: error.message })
    return
  }
  if (error instanceof PythonError) {
    sendJson(res, 500, { error: error.message, detail: error.stderr.slice(-2000) })
    return
  }
  const message = error instanceof Error ? error.message : String(error)
  sendJson(res, 500, { error: message })
}
