import { existsSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))

/** reviewer/ の 1 つ上 = pdf2xml のリポジトリルート。 */
export const REPO_ROOT = resolve(HERE, '..', '..')

/**
 * レビュー実行ディレクトリの置き場。既定は `<repo>/review`。
 * 環境変数 `REVIEW_ROOT` で差し替えられる（相対パスはリポジトリルート基準）。
 */
export function reviewRoot(env: NodeJS.ProcessEnv = process.env): string {
  const raw = env.REVIEW_ROOT
  if (!raw) return join(REPO_ROOT, 'review')
  return resolve(REPO_ROOT, raw)
}

export class BadRequestError extends Error {}

const RUN_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._-]*$/

/**
 * `run` クエリ（`<book>/<run>`）を実在するディレクトリに解決する。
 *
 * `..` と絶対パスは形の時点で弾き、さらに解決後のパスが review ルート直下 2 段に
 * なっていることと manifest.json があることを確かめる（localhost 専用とはいえ、
 * 任意のファイルを読ませないため）。
 */
export function resolveRunDir(run: string | null | undefined, env?: NodeJS.ProcessEnv): string {
  if (!run) throw new BadRequestError('run を指定してください（例 korngold_quartet/p1-eval）')
  if (!RUN_RE.test(run)) throw new BadRequestError(`run の形式が不正です: ${run}`)
  const root = reviewRoot(env)
  const dir = resolve(root, run)
  if (dir !== join(root, run)) throw new BadRequestError(`run の形式が不正です: ${run}`)
  if (!existsSync(join(dir, 'manifest.json'))) {
    throw new BadRequestError(`レビュー実行ディレクトリではありません: ${run}`)
  }
  return dir
}

/** manifest.json を持つ実行ディレクトリを `<book>/<run>` で列挙する。 */
export function listRunKeys(env?: NodeJS.ProcessEnv): string[] {
  const root = reviewRoot(env)
  if (!existsSync(root)) return []
  const out: string[] = []
  for (const book of safeReaddir(root)) {
    const bookDir = join(root, book)
    if (!isDir(bookDir)) continue
    for (const name of safeReaddir(bookDir)) {
      const dir = join(bookDir, name)
      if (!isDir(dir)) continue
      if (existsSync(join(dir, 'manifest.json'))) out.push(`${book}/${name}`)
    }
  }
  return out.sort()
}

function safeReaddir(dir: string): string[] {
  try {
    return readdirSync(dir).filter((n) => !n.startsWith('.'))
  } catch {
    return []
  }
}

function isDir(p: string): boolean {
  try {
    return statSync(p).isDirectory()
  } catch {
    return false
  }
}

/** 実行ディレクトリ配下の相対パスを検証して絶対パスにする（crops の配信用）。 */
export function resolveRunFile(runDir: string, rel: string, allowedPrefix: string): string {
  if (!rel || rel.includes('..') || rel.startsWith('/') || rel.includes('\0')) {
    throw new BadRequestError(`パスが不正です: ${rel}`)
  }
  if (!rel.startsWith(allowedPrefix)) {
    throw new BadRequestError(`${allowedPrefix} 配下のみ配信します: ${rel}`)
  }
  // crops/ は ../p1-4/crops へのシンボリックリンクのことがあるので realpath では検証せず、
  // 相対パスの形（.. を含まない・prefix が crops/ui/）だけで判断する。
  return join(runDir, rel)
}

export function mtimeMs(path: string): number {
  try {
    return statSync(path).mtimeMs
  } catch {
    return 0
  }
}
