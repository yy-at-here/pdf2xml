import { execFile } from 'node:child_process'
import { join } from 'node:path'
import { REPO_ROOT } from './paths'

const PYTHON = process.env.REVIEW_PYTHON || 'python3'
const APPLY_CLI = join(REPO_ROOT, 'bin', 'review_apply.py')
const CHECK_CLI = join(REPO_ROOT, 'bin', 'review_check.py')
const EXPORT_CLI = join(REPO_ROOT, 'bin', 'review_export.py')

const MAX_BUFFER = 64 * 1024 * 1024
const TIMEOUT_MS = 120_000

export class PythonError extends Error {
  constructor(
    message: string,
    readonly stdout: string,
    readonly stderr: string,
    readonly code: number | null,
  ) {
    super(message)
  }
}

type Run = { stdout: string; stderr: string; code: number }

/**
 * Python の CLI を 1 回呼ぶ。楽譜のロジックはすべて Python 側にあり、
 * ここは引数を組み立てて stdout を受け取るだけ。
 *
 * 終了コード 2（report に errors）は失敗ではなく、stdout の JSON に情報があるので
 * そのまま返す。
 */
function run(script: string, args: string[]): Promise<Run> {
  return new Promise((resolvePromise, reject) => {
    execFile(
      PYTHON,
      [script, ...args],
      { cwd: REPO_ROOT, maxBuffer: MAX_BUFFER, timeout: TIMEOUT_MS, encoding: 'utf8' },
      (error, stdout, stderr) => {
        const code = error && typeof error.code === 'number' ? error.code : 0
        if (error && code !== 2) {
          reject(
            new PythonError(
              `${PYTHON} ${script} が失敗しました: ${stderr.trim() || error.message}`,
              stdout,
              stderr,
              code,
            ),
          )
          return
        }
        resolvePromise({ stdout, stderr, code })
      },
    )
  })
}

function parseJson<T>(out: Run, what: string): T {
  try {
    return JSON.parse(out.stdout) as T
  } catch {
    throw new PythonError(
      `${what} の出力を JSON として読めませんでした`,
      out.stdout,
      out.stderr,
      out.code,
    )
  }
}

export async function pyApply<T>(runDir: string, phase: number): Promise<T> {
  const out = await run(APPLY_CLI, ['apply', '--run', runDir, '--phase', String(phase)])
  return parseJson<T>(out, 'apply')
}

export async function pyFreeze<T>(runDir: string): Promise<T> {
  const out = await run(APPLY_CLI, ['freeze', '--run', runDir])
  return parseJson<T>(out, 'freeze')
}

export async function pyExcerpt(
  xml: string,
  parts: string[],
  from: number,
  to: number,
  partNames: string[],
): Promise<string> {
  const args = ['excerpt', '--xml', xml, '--from', String(from), '--to', String(to), '--clean']
  if (parts.length) args.push('--parts', parts.join(','))
  if (partNames.length) args.push('--part-names', partNames.join(','))
  const out = await run(APPLY_CLI, args)
  return out.stdout
}

export async function pyPreview<T>(
  runDir: string,
  phase: number,
  mark: string,
  partNames: string[],
): Promise<T> {
  const args = ['preview', '--run', runDir, '--phase', String(phase), '--mark', mark]
  if (partNames.length) args.push('--part-names', partNames.join(','))
  const out = await run(APPLY_CLI, args)
  return parseJson<T>(out, 'preview')
}

export async function pyCell<T>(xml: string, part: string, idx: number): Promise<T> {
  const out = await run(APPLY_CLI, ['cell', '--xml', xml, '--part', part, '--idx', String(idx)])
  return parseJson<T>(out, 'cell')
}

/** `bin/review_export.py --run <dir>` の stdout（書き出したファイルのパスと概要）。 */
export async function pyExport<T>(runDir: string, outDir?: string): Promise<T> {
  const args = ['--run', runDir]
  if (outDir) args.push('--out-dir', outDir)
  const out = await run(EXPORT_CLI, args)
  return parseJson<T>(out, 'export')
}

export async function pyCheck(
  runDir: string,
  phase: number,
  xml: string,
): Promise<{ ok: boolean; stdout: string; stderr: string }> {
  try {
    const out = await run(CHECK_CLI, ['--run', runDir, '--phase', String(phase), '--xml', xml])
    return { ok: out.code === 0, stdout: out.stdout, stderr: out.stderr }
  } catch (error) {
    if (error instanceof PythonError) {
      return { ok: false, stdout: error.stdout, stderr: error.stderr || error.message }
    }
    throw error
  }
}

/**
 * 実行ディレクトリ単位の直列化。
 *
 * apply は corrected.musicxml を上書きするので、同じ実行ディレクトリに対する
 * apply / excerpt / preview が重ならないようにする（読み手が書きかけを見ないため）。
 */
const queues = new Map<string, Promise<unknown>>()

export function serialized<T>(key: string, task: () => Promise<T>): Promise<T> {
  const prev = queues.get(key) ?? Promise.resolve()
  const next = prev.then(task, task)
  // 失敗を次の待ち行列に伝播させない（チェーンが壊れると以後全部落ちる）
  queues.set(
    key,
    next.catch(() => undefined),
  )
  return next
}
