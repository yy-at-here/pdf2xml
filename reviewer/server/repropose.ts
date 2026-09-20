import { type ChildProcess, spawn } from 'node:child_process'
import { join } from 'node:path'
import type { Phase, ReproposeResult, ReproposeStage } from '../src/shared/api'
import { REPO_ROOT } from './paths'
import { foldDecisions, invalidateApplied, loadDecisions } from './state'

const PYTHON = process.env.REVIEW_PYTHON || 'python3'
const REVIEW_AI_CLI = join(REPO_ROOT, 'bin', 'review_ai.py')

// bin/review/ai.py の DEFAULT_TIMEOUT_SEC（既定 600 秒）に、プロセス起動やパースの
// 余裕を足しただけ。Python 側が自前でタイムアウトするので、ここで先に kill することは
// 通常ない（万一 Python 側が固まった場合の保険）。
const HARD_KILL_MS = 11 * 60 * 1000

export type ReproposeJob = {
  id: string
  runKey: string
  runDir: string
  phase: Phase
  mark: string
  hint: string
  state: 'running' | 'done' | 'error'
  stage: ReproposeStage
  startedAt: number
  finishedAt: number | null
  result: ReproposeResult | null
  error: string | null
  child: ChildProcess | null
}

export class ReproposeConflictError extends Error {}

const jobs = new Map<string, ReproposeJob>()
// `${runKey}:${mark}` -> 実行中の jobId（同じマークへの二重実行を防ぐ）
const activeByMark = new Map<string, string>()

let seq = 0
function newJobId(): string {
  seq += 1
  return `rp-${Date.now().toString(36)}-${seq}`
}

function markKey(runKey: string, mark: string): string {
  return `${runKey}:${mark}`
}

// 再提案専用の直列化キュー（実行ディレクトリ単位）。apply/preview/export は
// `python.ts` の `serialized`（別のキュー）を使うので、repropose 実行中（実運用で
// 5〜6 分）でも他のマークの承認・拒否・プレビュー取得は待たされない。
// 同じ実行ディレクトリへの repropose 同士は marks.json への追記が競合するので、
// このキューで直列のままにする。
const reproposeQueues = new Map<string, Promise<unknown>>()

function serializeRepropose<T>(key: string, task: () => Promise<T>): Promise<T> {
  const prev = reproposeQueues.get(key) ?? Promise.resolve()
  const next = prev.then(task, task)
  reproposeQueues.set(
    key,
    next.catch(() => undefined),
  )
  return next
}

const STAGES: ReproposeStage[] = ['queued', 'start', 'calling', 'parsed', 'done']

function parseStage(line: string): ReproposeStage | null {
  const m = /^\[repropose]\s+(\w+)/.exec(line)
  if (!m) return null
  const stage = m[1] as ReproposeStage
  return STAGES.includes(stage) ? stage : null
}

/**
 * 1 件のヒント付き再提案ジョブを開始する。再提案専用の直列化キュー
 * （`serializeRepropose`、実行ディレクトリ単位。apply/preview/export の
 * キューとは別）に載せるので、実行中でも他のマークの決定は待たされない。
 *
 * 同じ `(runKey, mark)` へ既に実行中のジョブがあれば `ReproposeConflictError`
 * （呼び出し側で 409 にする）。
 */
export function startRepropose(
  runKey: string,
  runDir: string,
  phase: Phase,
  mark: string,
  hint: string,
): ReproposeJob {
  const mk = markKey(runKey, mark)
  const activeId = activeByMark.get(mk)
  if (activeId) {
    const active = jobs.get(activeId)
    if (active && active.state === 'running') {
      throw new ReproposeConflictError(`このマークへの再提案はすでに実行中です: ${mark}`)
    }
  }

  const job: ReproposeJob = {
    id: newJobId(),
    runKey,
    runDir,
    phase,
    mark,
    hint,
    state: 'running',
    stage: 'queued',
    startedAt: Date.now(),
    finishedAt: null,
    result: null,
    error: null,
    child: null,
  }
  jobs.set(job.id, job)
  activeByMark.set(mk, job.id)

  void serializeRepropose(runKey, () => runJob(job))
  return job
}

function runJob(job: ReproposeJob): Promise<void> {
  return new Promise((resolveJob) => {
    const args = [
      REVIEW_AI_CLI,
      'repropose',
      '--run',
      job.runDir,
      '--phase',
      String(job.phase),
      '--mark',
      job.mark,
      '--hint',
      job.hint,
    ]
    let child: ChildProcess
    try {
      child = spawn(PYTHON, args, { cwd: REPO_ROOT })
    } catch (err) {
      finish(job, 'error', null, `${PYTHON} を起動できませんでした: ${String(err)}`)
      resolveJob()
      return
    }
    job.child = child

    let stdout = ''
    let stderrTail = ''
    const killTimer = setTimeout(() => child.kill('SIGTERM'), HARD_KILL_MS)

    child.stdout?.on('data', (chunk: Buffer) => {
      stdout += chunk.toString('utf8')
    })
    child.stderr?.on('data', (chunk: Buffer) => {
      const text = chunk.toString('utf8')
      stderrTail += text
      if (stderrTail.length > 8000) stderrTail = stderrTail.slice(-8000)
      for (const line of text.split('\n')) {
        const stage = parseStage(line)
        if (stage) job.stage = stage
      }
    })
    child.on('error', (err) => {
      clearTimeout(killTimer)
      finish(job, 'error', null, `${PYTHON} の起動に失敗しました: ${err.message}`)
      resolveJob()
    })
    child.on('close', (code) => {
      clearTimeout(killTimer)
      if (code === 0) {
        try {
          const result = JSON.parse(stdout) as ReproposeResult
          if (result.newMarkId && isApproved(job.runDir, job.phase, job.mark)) {
            // 元マークが再提案の実行中に承認された（Python 側の事前検証は開始時点の
            // ものなので検出できない）。新マークは追記されるが重なりになるので、
            // UI 側で「元の承認を取り消してください」と分かるようにする。
            result.originalApproved = true
          }
          finish(job, 'done', result, null)
        } catch {
          finish(job, 'error', null, 'repropose の出力を JSON として読めませんでした')
        }
      } else if (code === 2) {
        // 事前検証エラー（未検出・複数パート scope・承認済みの元マーク）。
        // stderr は "エラー: ..." の 1 行（bin/review_ai.py の main() が付ける）。
        finish(job, 'error', null, stderrTail.trim().replace(/^エラー:\s*/, '') || '検証エラー')
      } else {
        finish(job, 'error', null, stderrTail.trim() || `終了コード ${code}`)
      }
      resolveJob()
    })
  })
}

/** 完了時点で、指定マークが decisions.jsonl 上で承認済みかどうか。 */
function isApproved(runDir: string, phase: Phase, mark: string): boolean {
  const { states } = foldDecisions(loadDecisions(runDir, phase))
  return states[mark] === 'approved'
}

function finish(
  job: ReproposeJob,
  state: 'done' | 'error',
  result: ReproposeResult | null,
  error: string | null,
): void {
  job.state = state
  job.stage = 'done'
  job.result = result
  job.error = error
  job.finishedAt = Date.now()
  job.child = null
  const mk = markKey(job.runKey, job.mark)
  if (activeByMark.get(mk) === job.id) activeByMark.delete(mk)
  // marks.json が書き換わった（かもしれない）ので、次の state 取得で確実に
  // apply し直させる（apply の stamp には marks.json の mtime も入っているので
  // 本来は自動で追従するが、完了時点で確実に無効化しておく）。
  invalidateApplied(job.runKey)
}

export function getJob(id: string): ReproposeJob | undefined {
  return jobs.get(id)
}

export function runningJobsFor(runKey: string): ReproposeJob[] {
  return [...jobs.values()].filter((j) => j.runKey === runKey && j.state === 'running')
}

/** サーバ終了時に、実行中の子プロセスをすべて止める。 */
export function killAllReproposeJobs(): void {
  for (const job of jobs.values()) {
    if (job.state === 'running') job.child?.kill('SIGTERM')
  }
}
