/**
 * サーバ API の結合テスト。
 *
 * 実データ（review/korngold_quartet/p1-eval）の一時コピーに対して、実際の Vite dev サーバを
 * 立てて叩く。`crops` は元の実体（review/korngold_quartet/p1-4/crops）へのシンボリックリンクに
 * し直すので、画像は複製しない。
 *
 *   npm test
 */
import assert from 'node:assert/strict'
import {
  chmodSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { after, before, describe, it } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer, type ViteDevServer } from 'vite'

const HERE = dirname(fileURLToPath(import.meta.url))
const REVIEWER_DIR = join(HERE, '..')
const REPO_ROOT = join(REVIEWER_DIR, '..')
const SOURCE_RUN = join(REPO_ROOT, 'review', 'korngold_quartet', 'p1-eval')
const SOURCE_CROPS = join(REPO_ROOT, 'review', 'korngold_quartet', 'p1-4', 'crops')

const RUN_KEY = 'korngold_quartet/p1-eval'
const MARK = 'p2-0001-P2-a1'
const DUP_MARK = 'test-dup-P2-0001'
// 提案の無い rule マーク（1 パート × 1 小節）。ヒント付き再提案のテスト用。
const REPROPOSE_MARK = 'p2-0010-P3-r1'

let server: ViteDevServer
let origin: string
let runDir: string

// bin/review_ai.py repropose が呼ぶ「claude」の実体を丸ごとスタブに差し替える。
// tests/review/test_repropose.py の STUB_SCRIPT と同じ封筒（`claude -p --output-format json`
// の出力）を返すが、こちらはプロンプト（stdin）から idx/part/現状のイベント列を自分で読み取り、
// 末尾の音の音名を書き換えて返すので、どの mark id に対しても使い回せる。
// REVIEW_CLAUDE_STUB_MODE で "wrong"（既定・差分あり）/ "ok"（差分なし）/ "unreadable" を切り替え、
// REVIEW_CLAUDE_STUB_DELAY_MS で応答を遅らせて「実行中」を観測できるようにする。
const CLAUDE_STUB = `#!/usr/bin/env python3
import json, os, re, sys, time

def extract(text):
    m = re.search(r"小節番号（0始まりの通し index）=\\s*(\\d+)、パート\\s*=\\s*(\\S+?)（", text)
    idx = int(m.group(1)) if m else 0
    part = m.group(2) if m else "P1"
    m2 = re.search(r"## 現状のイベント列（現在の XML）\\n\\n(.*?)\\n\\n## 拒否された", text, re.S)
    block = m2.group(1).strip() if m2 else ""
    lines = [ln for ln in block.splitlines() if ln.strip() and ln.strip() != "(なし)"]
    return idx, part, lines

def mutate(lines):
    lines = list(lines)
    for i, line in enumerate(lines):
        tokens = line.split()
        if len(tokens) < 4:
            continue
        pitch = tokens[2]
        if pitch == "R" or "+" in pitch:
            continue
        if any(t.startswith("tie(") for t in tokens[4:]):
            continue
        tokens[2] = "D4" if pitch != "D4" else "E4"
        lines[i] = " ".join(tokens)
        return lines
    if lines:
        tokens = [t for t in lines[0].split() if not t.startswith("tie(")]
        if len(tokens) > 2:
            first = tokens[2].split("+")[0]
            tokens[2] = "D4" if first != "D4" else "E4"
            lines[0] = " ".join(tokens)
    return lines

def main():
    prompt = sys.stdin.read()
    idx, part, lines = extract(prompt)
    mode = os.environ.get("REVIEW_CLAUDE_STUB_MODE", "wrong")
    delay_ms = float(os.environ.get("REVIEW_CLAUDE_STUB_DELAY_MS", "0"))
    if delay_ms:
        time.sleep(delay_ms / 1000)
    if mode == "unreadable":
        part_result = {"verdict": "unreadable", "confidence": 0.2, "reason": "stub: unreadable"}
    elif mode == "ok" or not lines:
        part_result = {"verdict": "ok", "confidence": 0.75, "reason": "stub: ok as-is"}
    else:
        part_result = {"verdict": "wrong", "confidence": 0.82, "reason": "stub: rewritten",
                       "events": mutate(lines)}
    result_obj = {"idx": idx, "parts": {part: part_result}}
    envelope = {
        "type": "result", "subtype": "success", "is_error": False,
        "result": json.dumps(result_obj, ensure_ascii=False),
        "total_cost_usd": float(os.environ.get("REVIEW_CLAUDE_STUB_COST", "0.013")),
        "usage": {"input_tokens": 500, "output_tokens": 120},
        "session_id": "stub-session", "duration_ms": 10,
    }
    sys.stdout.write(json.dumps(envelope))
    return 0

if __name__ == "__main__":
    sys.exit(main())
`

function writeClaudeStub(root: string): string {
  const path = join(root, 'claude-stub.py')
  writeFileSync(path, CLAUDE_STUB, 'utf8')
  chmodSync(path, 0o755)
  return path
}

function makeFixture(): string {
  const root = mkdtempSync(join(tmpdir(), 'reviewer-test-'))
  const dest = join(root, 'korngold_quartet', 'p1-eval')
  mkdirSync(dirname(dest), { recursive: true })
  cpSync(SOURCE_RUN, dest, { recursive: true, filter: (src) => !src.endsWith('/crops') })
  if (existsSync(SOURCE_CROPS)) symlinkSync(SOURCE_CROPS, join(dest, 'crops'))

  // 重なりの 409 を確かめるため、同じセルを掴む 2 件目の提案付きマークを足す
  const marksPath = join(dest, 'phase2', 'marks.json')
  const doc = JSON.parse(readFileSync(marksPath, 'utf8')) as {
    marks: { id: string }[]
  }
  const original = doc.marks.find((m) => m.id === MARK)
  assert.ok(original, `${MARK} がフィクスチャにありません`)
  doc.marks.push({ ...structuredClone(original), id: DUP_MARK })
  writeFileSync(marksPath, JSON.stringify(doc), 'utf8')
  return root
}

// biome-ignore lint/suspicious/noExplicitAny: テストではレスポンスを素のまま触る
async function get(path: string): Promise<{ status: number; body: any }> {
  const res = await fetch(origin + path)
  const text = await res.text()
  return { status: res.status, body: text ? JSON.parse(text) : null }
}

// biome-ignore lint/suspicious/noExplicitAny: テストではレスポンスを素のまま触る
async function post(path: string, payload: unknown): Promise<{ status: number; body: any }> {
  const res = await fetch(origin + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  const text = await res.text()
  return { status: res.status, body: text ? JSON.parse(text) : null }
}

function stateUrl(phase: number): string {
  return `/api/state?run=${encodeURIComponent(RUN_KEY)}&phase=${phase}`
}

function systemUrl(sheet: number, system: number): string {
  return `/api/system?run=${encodeURIComponent(RUN_KEY)}&phase=2&sheet=${sheet}&system=${system}`
}

function reproposeStatusUrl(jobId: string): string {
  return `/api/repropose/status?run=${encodeURIComponent(RUN_KEY)}&job=${encodeURIComponent(jobId)}`
}

/** ジョブが running でなくなるまで待つ（`bin/review_ai.py repropose` は実プロセスなので数百 ms〜数秒かかる）。 */
async function waitForJob(
  jobId: string,
  timeoutMs = 20000,
): Promise<Awaited<ReturnType<typeof get>>> {
  const started = Date.now()
  for (;;) {
    const res = await get(reproposeStatusUrl(jobId))
    if (res.body?.state !== 'running') return res
    if (Date.now() - started > timeoutMs) {
      throw new Error(`ジョブが時間内に終わりませんでした: ${JSON.stringify(res.body)}`)
    }
    await new Promise((r) => setTimeout(r, 120))
  }
}

/** ジョブが指定の stage（または running でなくなる状態）に達するまで待つ。 */
async function waitForStage(
  jobId: string,
  stage: string,
  timeoutMs = 10000,
): Promise<Awaited<ReturnType<typeof get>>> {
  const started = Date.now()
  for (;;) {
    const res = await get(reproposeStatusUrl(jobId))
    if (res.body?.state !== 'running' || res.body?.stage === stage) return res
    if (Date.now() - started > timeoutMs) {
      throw new Error(`stage=${stage} に到達しませんでした: ${JSON.stringify(res.body)}`)
    }
    await new Promise((r) => setTimeout(r, 40))
  }
}

describe('reviewer API', { concurrency: 1 }, () => {
  before(async () => {
    const root = makeFixture()
    runDir = join(root, 'korngold_quartet', 'p1-eval')
    process.env.REVIEW_ROOT = root
    process.env.REVIEW_CLAUDE_BIN = writeClaudeStub(root)
    server = await createServer({
      root: REVIEWER_DIR,
      configFile: join(REVIEWER_DIR, 'vite.config.ts'),
      logLevel: 'silent',
      server: { port: 0, host: '127.0.0.1' },
    })
    await server.listen()
    const url = server.resolvedUrls?.local?.[0]
    assert.ok(url, 'dev サーバの URL が取れません')
    origin = url.replace(/\/$/, '')
  })

  after(async () => {
    await server?.close()
  })

  it('GET /api/runs は一時コピーの実行ディレクトリを返す', async () => {
    const res = await get('/api/runs')
    assert.equal(res.status, 200)
    const found = res.body.runs.find((r: { run: string }) => r.run === RUN_KEY)
    assert.ok(found, JSON.stringify(res.body))
    assert.equal(found.cellCount, 260)
    assert.equal(found.hasPhase2Base, true)
  })

  it('GET /api/state はマーク・セル・段と apply の report を返す', async () => {
    const res = await get(stateUrl(2))
    assert.equal(res.status, 200)
    assert.equal(res.body.systems.length, 15)
    assert.equal(Object.keys(res.body.cells).length, 260)
    assert.equal(res.body.counts.total, 149) // 148 + テスト用の重複 1 件
    assert.equal(res.body.counts.pending, 149)
    assert.deepEqual(res.body.report.errors, [])
    const mark = res.body.marks.find((m: { id: string }) => m.id === MARK)
    assert.equal(mark.state, 'pending')
    assert.equal(mark.hasProposal, true)
    assert.ok(mark.proposal.measures.P2.length >= 1)
    const cell = res.body.cells['P3:7']
    assert.equal(cell.system, 2)
    assert.ok(cell.crop.startsWith('/api/crop?'))
  })

  it('承認すると段の XML に反映され、未決に戻すと元に戻る', async () => {
    const before = await get(systemUrl(1, 1))
    assert.equal(before.status, 200)
    assert.equal(before.body.source, 'corrected')

    const approved = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: MARK,
      action: 'approve',
    })
    assert.equal(approved.status, 200)
    assert.deepEqual(approved.body.report.applied, [MARK])
    assert.equal(approved.body.states[MARK], 'approved')
    assert.equal(approved.body.counts.approved, 1)
    assert.ok(
      approved.body.affected.some(
        (a: { sheet: number; system: number }) => a.sheet === 1 && a.system === 1,
      ),
      JSON.stringify(approved.body.affected),
    )

    const afterApprove = await get(systemUrl(1, 1))
    assert.notEqual(afterApprove.body.xml, before.body.xml)
    // 提案の付点 4 分が入っている（変更音符には色が付かない = apply の出力は色なし）
    assert.ok(afterApprove.body.xml.includes('<dot'), '付点が入っていません')

    const reset = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: MARK,
      action: 'reset',
    })
    assert.equal(reset.status, 200)
    assert.deepEqual(reset.body.report.applied, [])
    const afterReset = await get(systemUrl(1, 1))
    assert.equal(afterReset.body.xml, before.body.xml)
  })

  it('同じセルに掛かる 2 件目の承認は 409 で、記録が取り消される', async () => {
    const first = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: MARK,
      action: 'approve',
    })
    assert.equal(first.status, 200)

    const second = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: DUP_MARK,
      action: 'approve',
    })
    assert.equal(second.status, 409)
    assert.ok(second.body.conflicts.length > 0, JSON.stringify(second.body))

    // 2 件目は未決に戻り、1 件目の承認は生きている
    const state = await get(stateUrl(2))
    const dup = state.body.marks.find((m: { id: string }) => m.id === DUP_MARK)
    const first2 = state.body.marks.find((m: { id: string }) => m.id === MARK)
    assert.equal(dup.state, 'pending')
    assert.equal(first2.state, 'approved')
    assert.deepEqual(state.body.report.applied, [MARK])

    await post('/api/decisions', { run: RUN_KEY, phase: 2, mark: MARK, action: 'reset' })
  })

  it('提案の無いマークは承認できない / メモ付きの拒否は記録される', async () => {
    const noProposal = await get(stateUrl(2))
    const rule = noProposal.body.marks.find(
      (m: { hasProposal: boolean; source: string }) => !m.hasProposal && m.source === 'rule',
    )
    assert.ok(rule)

    const denied = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: rule.id,
      action: 'approve',
    })
    assert.equal(denied.status, 400)

    const rejected = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: rule.id,
      action: 'reject',
      note: 'AI は問題なしと言っている',
    })
    assert.equal(rejected.status, 200)
    assert.equal(rejected.body.states[rule.id], 'rejected')
    assert.equal(rejected.body.notes[rule.id], 'AI は問題なしと言っている')

    const log = readFileSync(join(runDir, 'phase2', 'decisions.jsonl'), 'utf8')
      .trim()
      .split('\n')
    const last = JSON.parse(log[log.length - 1])
    assert.equal(last.mark, rule.id)
    assert.equal(last.action, 'reject')
    assert.ok(last.ts)

    await post('/api/decisions', { run: RUN_KEY, phase: 2, mark: rule.id, action: 'reset' })
  })

  it('GET /api/preview は現状・提案後・現在のセル内容を返す', async () => {
    const res = await get(
      `/api/preview?run=${encodeURIComponent(RUN_KEY)}&phase=2&mark=${encodeURIComponent(MARK)}`,
    )
    assert.equal(res.status, 200)
    assert.ok(res.body.before.includes('<score-partwise'))
    assert.ok(res.body.after.includes('color='), '提案後に変更音符の色が付いていません')
    assert.ok(res.body.current['P2:1'].voices['1'].length > 0)
    // パート名はマークのパートだけを位置対応で渡す
    assert.ok(res.body.before.includes('<part-name>Vn2</part-name>'), res.body.before.slice(0, 400))

    const again = await get(
      `/api/preview?run=${encodeURIComponent(RUN_KEY)}&phase=2&mark=${encodeURIComponent(MARK)}`,
    )
    assert.equal(again.body.cached, true)
  })

  it('切り抜きは crops/ui/ だけを配信する', async () => {
    const ok = await fetch(
      `${origin}/api/crop?run=${encodeURIComponent(RUN_KEY)}&path=${encodeURIComponent('crops/ui/system-1-1.webp')}`,
    )
    assert.equal(ok.status, 200)
    assert.equal(ok.headers.get('content-type'), 'image/webp')
    assert.ok((await ok.arrayBuffer()).byteLength > 1000)

    for (const bad of ['crops/ai/system-1-1.png', '../../../etc/passwd', '/etc/passwd']) {
      const res = await get(
        `/api/crop?run=${encodeURIComponent(RUN_KEY)}&path=${encodeURIComponent(bad)}`,
      )
      assert.equal(res.status, 400, bad)
    }
  })

  it('run のパス検証（.. と絶対パスと未知のディレクトリを拒否）', async () => {
    for (const bad of ['../../etc', '/etc', 'korngold_quartet/../../etc', 'nope/nope']) {
      const res = await get(`/api/state?run=${encodeURIComponent(bad)}&phase=1`)
      assert.equal(res.status, 400, bad)
    }
  })

  // ------------------------------------------------------------ M3: ヒント付き再提案

  it('POST /api/repropose はスタブの claude でジョブを実行し、source:"hint" のマークを追記する', async () => {
    process.env.REVIEW_CLAUDE_STUB_MODE = 'wrong'
    process.env.REVIEW_CLAUDE_STUB_DELAY_MS = '500'
    const before2 = await get(stateUrl(2))
    const beforeIds = new Set(before2.body.marks.map((m: { id: string }) => m.id))

    const started = await post('/api/repropose', {
      run: RUN_KEY,
      phase: 2,
      mark: REPROPOSE_MARK,
      hint: 'テストヒント: 3 拍目の最後は E ナチュラル',
    })
    assert.equal(started.status, 200)
    assert.ok(started.body.jobId, JSON.stringify(started.body))

    // スタブに 500ms の遅延を入れてあるので、すぐ見ると running のはず
    const soon = await get(reproposeStatusUrl(started.body.jobId))
    assert.equal(soon.status, 200)
    assert.equal(soon.body.state, 'running', JSON.stringify(soon.body))

    const done = await waitForJob(started.body.jobId)
    assert.equal(done.status, 200)
    assert.equal(done.body.state, 'done', JSON.stringify(done.body))
    assert.equal(done.body.result.ok, true)
    assert.ok(done.body.result.newMarkId, JSON.stringify(done.body))
    assert.ok(!beforeIds.has(done.body.result.newMarkId))

    const after2 = await get(stateUrl(2))
    const newMark = after2.body.marks.find(
      (m: { id: string }) => m.id === done.body.result.newMarkId,
    )
    assert.ok(newMark, `新しいマークが state に見つかりません: ${done.body.result.newMarkId}`)
    assert.equal(newMark.source, 'hint')
    assert.equal(newMark.supersedes, REPROPOSE_MARK)
    assert.equal(newMark.state, 'pending')
    assert.equal(newMark.evidence.hint, 'テストヒント: 3 拍目の最後は E ナチュラル')
  })

  it('同じマークへの二重実行は 409（1 件目は running のまま完了させる）', async () => {
    process.env.REVIEW_CLAUDE_STUB_MODE = 'ok'
    process.env.REVIEW_CLAUDE_STUB_DELAY_MS = '800'
    const mark = 'p2-0012-P3-r1'
    const first = await post('/api/repropose', { run: RUN_KEY, phase: 2, mark, hint: 'ヒント A' })
    assert.equal(first.status, 200)

    const second = await post('/api/repropose', { run: RUN_KEY, phase: 2, mark, hint: 'ヒント B' })
    assert.equal(second.status, 409, JSON.stringify(second.body))

    const done = await waitForJob(first.body.jobId)
    assert.equal(done.body.state, 'done')
    // "ok" モードは現状と同じイベント列を返すので差分なし = newMarkId なし
    assert.equal(done.body.result.newMarkId, null)
  })

  it('承認済みマークへの再提案は AiError（終了コード 2）でエラーになる', async () => {
    process.env.REVIEW_CLAUDE_STUB_MODE = 'wrong'
    process.env.REVIEW_CLAUDE_STUB_DELAY_MS = '0'
    const approved = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: MARK,
      action: 'approve',
    })
    assert.equal(approved.status, 200)

    const started = await post('/api/repropose', {
      run: RUN_KEY,
      phase: 2,
      mark: MARK,
      hint: 'なんでもいい',
    })
    assert.equal(started.status, 200)
    const done = await waitForJob(started.body.jobId)
    assert.equal(done.body.state, 'error')
    assert.ok(done.body.error?.includes('承認済み'), done.body.error)

    await post('/api/decisions', { run: RUN_KEY, phase: 2, mark: MARK, action: 'reset' })
  })

  it('再提案の実行中でも、別マークの承認はキューで待たされない（専用キューに分離）', async () => {
    process.env.REVIEW_CLAUDE_STUB_MODE = 'wrong'
    process.env.REVIEW_CLAUDE_STUB_DELAY_MS = '4000'
    const reproposeMark = 'p2-0016-P3-r1'
    const otherMark = 'p2-0009-P2-a1'

    const started = await post('/api/repropose', {
      run: RUN_KEY,
      phase: 2,
      mark: reproposeMark,
      hint: 'キュー分離のテスト用ヒント',
    })
    assert.equal(started.status, 200)

    // まだ running のはず（claude スタブが 4 秒眠っている）
    const soon = await get(reproposeStatusUrl(started.body.jobId))
    assert.equal(soon.body.state, 'running', JSON.stringify(soon.body))

    // repropose と apply/preview/export は別キューなので、実行中でも別マークの
    // 承認は待たされずすぐ返るはず（3 秒以内。同じキューのままなら 4 秒以上かかる）。
    const t0 = Date.now()
    const approved = await post('/api/decisions', {
      run: RUN_KEY,
      phase: 2,
      mark: otherMark,
      action: 'approve',
    })
    const elapsedMs = Date.now() - t0
    assert.equal(approved.status, 200, JSON.stringify(approved.body))
    assert.ok(
      elapsedMs < 3000,
      `再提案（残り約 4 秒）と同じキューに乗っている可能性: 承認に ${elapsedMs}ms かかった`,
    )

    await post('/api/decisions', { run: RUN_KEY, phase: 2, mark: otherMark, action: 'reset' })

    const done = await waitForJob(started.body.jobId)
    assert.equal(done.body.state, 'done', JSON.stringify(done.body))
    assert.ok(done.body.result.newMarkId, JSON.stringify(done.body))

    const state = await get(stateUrl(2))
    const newMark = state.body.marks.find(
      (m: { id: string }) => m.id === done.body.result.newMarkId,
    )
    assert.ok(newMark, 'hint マークが state に見えていません')
    assert.equal(newMark.source, 'hint')
  })

  it('再提案の実行中に元マークが承認されると、完了結果に originalApproved が付き矛盾なく追記される', async () => {
    process.env.REVIEW_CLAUDE_STUB_MODE = 'wrong'
    process.env.REVIEW_CLAUDE_STUB_DELAY_MS = '2000'
    const mark = 'p2-0009-P4-a1'

    const started = await post('/api/repropose', {
      run: RUN_KEY,
      phase: 2,
      mark,
      hint: 'originalApproved のテスト用ヒント',
    })
    assert.equal(started.status, 200)

    // Python 側の「承認済みなら弾く」事前検証は起動直後（marks.json 読み込み直後、claude を
    // 呼ぶ前）に 1 回だけ行われる（bin/review/ai.py の repropose()）。ここでの承認は
    // 「その事前検証より後（claude 呼び出し中）」に起きたことにしたいので、stage が
    // calling（= 事前検証を通過して claude スタブが 2 秒眠り始めた後）になるまで待つ。
    await waitForStage(started.body.jobId, 'calling')

    // 再提案が終わる前に、元マークを承認してしまう。
    const approved = await post('/api/decisions', { run: RUN_KEY, phase: 2, mark, action: 'approve' })
    assert.equal(approved.status, 200, JSON.stringify(approved.body))

    const done = await waitForJob(started.body.jobId)
    assert.equal(done.body.state, 'done', JSON.stringify(done.body))
    assert.ok(done.body.result.newMarkId, JSON.stringify(done.body))
    assert.equal(done.body.result.originalApproved, true, JSON.stringify(done.body))

    // 新マークは未決で追記されるだけなので、決定ログ・corrected.musicxml と矛盾しない
    // （apply の report にエラーは出ず、元マークは承認済みとして反映されたまま）。
    const state = await get(stateUrl(2))
    assert.deepEqual(state.body.report.errors, [])
    assert.ok(
      state.body.report.applied.includes(mark),
      JSON.stringify(state.body.report.applied),
    )
    const newMark = state.body.marks.find(
      (m: { id: string }) => m.id === done.body.result.newMarkId,
    )
    assert.ok(newMark)
    assert.equal(newMark.state, 'pending')
    assert.equal(newMark.supersedes, mark)

    await post('/api/decisions', { run: RUN_KEY, phase: 2, mark, action: 'reset' })
  })

  // ------------------------------------------------------------ M3: 書き出し

  it('POST /api/export は 3 ファイルを作り report.json を返す', async () => {
    const res = await post('/api/export', { run: RUN_KEY })
    assert.equal(res.status, 200)
    assert.equal(typeof res.body.report.markCount, 'number')
    assert.ok(res.body.report.totals)
    assert.ok(res.body.report.byCategory)
    assert.ok(res.body.report.byPhase.notes)
    assert.ok(existsSync(res.body.files.reportJson), res.body.files.reportJson)
    assert.ok(existsSync(res.body.files.reportMd), res.body.files.reportMd)
    assert.ok(existsSync(res.body.files.manualTodoMd), res.body.files.manualTodoMd)
    // 実行ディレクトリ直下に書く（--out-dir を省略）
    assert.equal(dirname(res.body.files.reportJson), runDir)

    const file = await get(
      `/api/export/file?run=${encodeURIComponent(RUN_KEY)}&name=${encodeURIComponent('manual-todo.md')}`,
    )
    assert.equal(file.status, 200)
    assert.equal(file.body.name, 'manual-todo.md')
    assert.ok(file.body.content.includes('要手修正チェックリスト'))
  })

  it('GET /api/export/file はファイル名を許可リストで検証する', async () => {
    for (const bad of ['../secret', 'report.txt', '/etc/passwd', 'manual-todo.md/../x', '']) {
      const res = await get(
        `/api/export/file?run=${encodeURIComponent(RUN_KEY)}&name=${encodeURIComponent(bad)}`,
      )
      assert.equal(res.status, 400, bad)
    }
  })
})
