import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ApiError,
  fetchExportFile,
  fetchPreview,
  fetchReproposeStatus,
  fetchRuns,
  fetchState,
  postDecision,
  postExport,
  postFreeze,
  postRepropose,
} from './api'
import { ExportModal } from './components/ExportModal'
import { FocusOverlay } from './components/FocusOverlay'
import { Header } from './components/Header'
import { MarkDetail, type ReproposeUi } from './components/MarkDetail'
import { MarkList } from './components/MarkList'
import { MiniScore } from './components/MiniScore'
import { SystemBlock } from './components/SystemBlock'
import { confidenceBand, STATE_LABEL, scopeLabel } from './labels'
import { clearMiniCache } from './osmd'
import type {
  DecisionAction,
  ExportFiles,
  MarkState,
  Phase,
  PreviewResponse,
  ReportJson,
  RunInfo,
  StateResponse,
} from './shared/api'

type Filters = {
  state: 'all' | MarkState
  category: string
  source: string
  minConf: number
  proposal: 'all' | 'with' | 'without'
  /** ヒント付き再提案で置き換えられた元マークも一覧・j/k の巡回に含めるか（既定は飛ばす） */
  showSuperseded: boolean
}

const DEFAULT_FILTERS: Filters = {
  state: 'all',
  category: 'all',
  source: 'all',
  minConf: 0,
  proposal: 'all',
  showSuperseded: false,
}

type Query = { run: string | null; phase: Phase; sel: string | null; focus: boolean }

function readQuery(): Query {
  const q = new URLSearchParams(location.search)
  const phase = q.get('phase') === '2' ? 2 : 1
  return {
    run: q.get('run'),
    phase,
    sel: q.get('sel'),
    focus: q.get('focus') === '1',
  }
}

export function App() {
  const initial = useRef(readQuery()).current
  const [runs, setRuns] = useState<RunInfo[]>([])
  const [run, setRun] = useState<string | null>(initial.run)
  const [phase, setPhase] = useState<Phase>(initial.phase)
  const [state, setState] = useState<StateResponse | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [sel, setSel] = useState<string | null>(initial.sel)
  const [focus, setFocus] = useState(initial.focus)
  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS)
  const [sort, setSort] = useState<'score' | 'confidence'>('score')
  const [versions, setVersions] = useState<Record<string, number>>({})
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState<string | null>(null)
  const [previews, setPreviews] = useState<Record<string, PreviewResponse>>({})
  const [previewErrors, setPreviewErrors] = useState<Record<string, string>>({})
  const [hover, setHover] = useState<{ id: string; x: number; y: number } | null>(null)
  const [perf, setPerf] = useState<string | null>(null)
  const decidedAt = useRef<{ at: number; keys: Set<string> } | null>(null)

  // M3: ヒント付き再提案（元マーク id -> ジョブの状態）
  const [reproposeByMark, setReproposeByMark] = useState<Record<string, ReproposeUi>>({})
  const reproposeRef = useRef(reproposeByMark)
  reproposeRef.current = reproposeByMark

  // M3: 書き出し
  const [exporting, setExporting] = useState(false)
  const [exportData, setExportData] = useState<{
    report: ReportJson
    files: ExportFiles
    manualTodo: string
  } | null>(null)

  // ------------------------------------------------------------------ 読み込み
  useEffect(() => {
    fetchRuns()
      .then((res) => {
        setRuns(res.runs)
        setRun((cur) => cur ?? res.runs[0]?.run ?? null)
      })
      .catch((e: unknown) => setLoadError(e instanceof Error ? e.message : String(e)))
  }, [])

  const reload = useCallback(async (targetRun: string, targetPhase: Phase) => {
    try {
      const res = await fetchState(targetRun, targetPhase)
      setState(res)
      setLoadError(null)
      return res
    } catch (e) {
      setState(null)
      setLoadError(e instanceof Error ? e.message : String(e))
      return null
    }
  }, [])

  useEffect(() => {
    if (!run) return
    setState(null)
    setPreviews({})
    setPreviewErrors({})
    clearMiniCache()
    void reload(run, phase)
  }, [run, phase, reload])

  // URL に状態を書き戻す（スクリーンショットや共有で同じ画面を開けるように）
  useEffect(() => {
    const q = new URLSearchParams()
    if (run) q.set('run', run)
    q.set('phase', String(phase))
    if (sel) q.set('sel', sel)
    if (focus) q.set('focus', '1')
    history.replaceState(null, '', `?${q.toString()}`)
  }, [run, phase, sel, focus])

  // ------------------------------------------------------------------ 絞り込み
  const marks = state?.marks ?? []
  const markById = useMemo(() => new Map(marks.map((m) => [m.id, m])), [marks])

  // ヒント付き再提案（M3）: 元マーク id -> 置き換えた新マーク id
  const supersededByMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const m of marks) {
      if (m.supersedes) map.set(m.supersedes, m.id)
    }
    return map
  }, [marks])
  const supersededIds = useMemo(() => new Set(supersededByMap.keys()), [supersededByMap])

  const visible = useMemo(() => {
    const out = marks.filter((m) => {
      if (filters.state !== 'all' && m.state !== filters.state) return false
      if (filters.category !== 'all' && m.category !== filters.category) return false
      if (filters.source !== 'all' && m.source !== filters.source) return false
      if (filters.proposal === 'with' && !m.hasProposal) return false
      if (filters.proposal === 'without' && m.hasProposal) return false
      if (filters.minConf > 0 && (m.confidence ?? 0) < filters.minConf) return false
      // 置き換えられた元マークは既定で一覧・j/k の巡回から外す（仕様 §4.4）
      if (!filters.showSuperseded && supersededIds.has(m.id)) return false
      return true
    })
    if (sort === 'confidence') {
      out.sort((a, b) => (b.confidence ?? -1) - (a.confidence ?? -1) || a.from - b.from)
    }
    return out
  }, [marks, filters, sort, supersededIds])

  const categories = useMemo(
    () => Array.from(new Set(marks.map((m) => m.category))).sort(),
    [marks],
  )
  const sources = useMemo(() => Array.from(new Set(marks.map((m) => m.source))).sort(), [marks])

  const selMark = sel ? (markById.get(sel) ?? null) : null

  // 選択が今の一覧に無ければ先頭に寄せる
  useEffect(() => {
    if (!state) return
    if (sel && markById.has(sel)) return
    setSel(visible[0]?.id ?? null)
  }, [state, sel, markById, visible])

  // ------------------------------------------------------------------ preview
  const loadPreview = useCallback(
    (id: string) => {
      if (!run) return
      if (previews[id] || previewErrors[id]) return
      fetchPreview(run, phase, id)
        .then((res) => setPreviews((prev) => ({ ...prev, [id]: res })))
        .catch((e: unknown) =>
          setPreviewErrors((prev) => ({
            ...prev,
            [id]: e instanceof Error ? e.message : String(e),
          })),
        )
    },
    [run, phase, previews, previewErrors],
  )

  useEffect(() => {
    if (sel) loadPreview(sel)
  }, [sel, loadPreview])

  useEffect(() => {
    if (hover) loadPreview(hover.id)
  }, [hover, loadPreview])

  // ------------------------------------------------------------------ 決定
  const bump = useCallback((affected: { sheet: number; system: number }[]) => {
    const keys = new Set(affected.map((a) => `${a.sheet}-${a.system}`))
    decidedAt.current = { at: performance.now(), keys }
    setVersions((prev) => {
      const next = { ...prev }
      for (const key of keys) next[key] = (next[key] ?? 0) + 1
      return next
    })
  }, [])

  const decide = useCallback(
    async (id: string, action: DecisionAction, note?: string) => {
      if (!run) return
      const mark = markById.get(id)
      if (!mark) return
      if (action === 'approve' && !mark.hasProposal) {
        setToast('提案が無いマークは承認できません（拒否 = 問題なし、要手修正は可）')
        return
      }
      setBusy(true)
      try {
        const res = await postDecision(run, phase, id, action, note)
        setState((prev) =>
          prev
            ? {
                ...prev,
                marks: prev.marks.map((m) => ({
                  ...m,
                  state: res.states[m.id] ?? m.state,
                  note: res.notes[m.id] ?? null,
                })),
                counts: res.counts,
                report: res.report,
              }
            : prev,
        )
        bump(res.affected)
        setToast(
          `${scopeLabel(mark, state?.parts ?? [])}: ${STATE_LABEL[res.states[id]]}（apply ${res.ms}ms）`,
        )
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          setToast(`重なりのため承認できません: ${e.message}`)
          await reload(run, phase)
        } else {
          setToast(e instanceof Error ? e.message : String(e))
        }
      } finally {
        setBusy(false)
      }
    },
    [run, phase, markById, bump, reload, state?.parts],
  )

  /** Shift+A: 選択中マークと同じ小節（idx）の提案付き未決マークを全部承認。 */
  const approveMeasure = useCallback(async () => {
    if (!selMark) return
    const targets = marks.filter(
      (m) => m.from === selMark.from && m.state === 'pending' && m.hasProposal,
    )
    if (targets.length === 0) {
      setToast('この小節に承認できる未決マークはありません')
      return
    }
    for (const m of targets) {
      await decide(m.id, 'approve')
    }
    setToast(`m.${selMark.from} の ${targets.length} 件を承認しました`)
  }, [selMark, marks, decide])

  const doFreeze = useCallback(async () => {
    if (!run || !state) return
    if (state.phase1Pending > 0) {
      const ok = confirm(
        `フェーズ 1 に未決が ${state.phase1Pending} 件あります。このまま構造を確定しますか？`,
      )
      if (!ok) return
    }
    setBusy(true)
    try {
      const res = await postFreeze(run)
      setToast(
        `構造を確定しました（${res.ms}ms）。フェーズ 2 の AI レビューは CLI 'python3 bin/review_ai.py' で実行してください。`,
      )
      clearMiniCache()
      setPreviews({})
      setPreviewErrors({})
      await reload(run, phase)
      setVersions({})
    } catch (e) {
      setToast(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }, [run, state, phase, reload])

  // ------------------------------------------------------------------ M3: ヒント付き再提案
  const startRepropose = useCallback(
    async (markId: string, hint: string) => {
      if (!run) return
      try {
        const res = await postRepropose(run, phase, markId, hint)
        setReproposeByMark((prev) => ({
          ...prev,
          [markId]: { jobId: res.jobId, state: 'running', stage: 'queued', elapsedMs: 0 },
        }))
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          setToast(`このマークへの再提案はすでに実行中です: ${markId}`)
        } else {
          setToast(e instanceof Error ? e.message : String(e))
        }
      }
    },
    [run, phase],
  )

  // 実行中のジョブを 1.5 秒おきにポーリングする。完了したら state を取り直し、
  // 差分ありなら新しい（source:"hint" の）マークを選択状態にする。
  useEffect(() => {
    if (!run) return
    const timer = setInterval(() => {
      const runningEntries = Object.entries(reproposeRef.current).filter(
        ([, j]) => j.state === 'running',
      )
      for (const [markId, job] of runningEntries) {
        fetchReproposeStatus(run, job.jobId)
          .then((status) => {
            setReproposeByMark((prev) => {
              const cur = prev[markId]
              if (!cur || cur.jobId !== job.jobId) return prev
              return {
                ...prev,
                [markId]: {
                  ...cur,
                  state: status.state,
                  stage: status.stage,
                  elapsedMs: status.elapsedMs,
                  result: status.result,
                  error: status.error,
                },
              }
            })
            if (status.state !== 'running') {
              void reload(run, phase).then((next) => {
                if (status.state === 'done' && status.result?.ok && status.result.newMarkId) {
                  setSel(status.result.newMarkId)
                  // MarkList 側の「選択行を一覧内に入れる」scrollIntoView が先に走るため、
                  // それより後に側パネルを上に戻して詳細（新マークの提案）を見せる。
                  // requestAnimationFrame は非表示タブ（ヘッドレス計測時など）で間引かれる
                  // ことがあるため、確実に後で走る setTimeout(0) を使う。
                  setTimeout(() => {
                    document.querySelector('.side')?.scrollTo({ top: 0 })
                  }, 80)
                } else if (!next) {
                  // 別のフェーズ/run を見ている間に完了した場合は state が無い
                }
              })
            }
          })
          .catch(() => {
            // ポーリングの一時的な失敗は無視して次回に任せる
          })
      }
    }, 1500)
    return () => clearInterval(timer)
  }, [run, phase, reload])

  // ------------------------------------------------------------------ M3: 書き出し
  const doExport = useCallback(async () => {
    if (!run) return
    setExporting(true)
    try {
      const res = await postExport(run)
      const todo = await fetchExportFile(run, 'manual-todo.md')
      setExportData({ report: res.report, files: res.files, manualTodo: todo.content })
    } catch (e) {
      setToast(e instanceof Error ? e.message : String(e))
    } finally {
      setExporting(false)
    }
  }, [run])

  // ------------------------------------------------------------------ キー操作
  const step = useCallback(
    (dir: 1 | -1) => {
      if (visible.length === 0) return
      const i = visible.findIndex((m) => m.id === sel)
      const next =
        i < 0 ? (dir > 0 ? 0 : visible.length - 1) : (i + dir + visible.length) % visible.length
      setSel(visible[next].id)
    },
    [visible, sel],
  )

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.metaKey || e.ctrlKey || e.altKey) return
      const target = e.target as HTMLElement | null
      const tag = target?.tagName?.toLowerCase()
      if (tag === 'input' || tag === 'textarea' || tag === 'select') {
        if (e.key === 'Escape') target?.blur()
        return
      }
      if (e.key === 'A' && e.shiftKey) {
        void approveMeasure()
        e.preventDefault()
        return
      }
      const k = e.key.toLowerCase()
      if (k === 'j') {
        step(1)
        e.preventDefault()
      } else if (k === 'k') {
        step(-1)
        e.preventDefault()
      } else if (k === 'escape') {
        if (focus) setFocus(false)
      } else if (k === 'f') {
        if (sel) setFocus((v) => !v)
        e.preventDefault()
      } else if (sel && (k === 'a' || k === 'r' || k === 'm' || k === 'u')) {
        const action: DecisionAction =
          k === 'a' ? 'approve' : k === 'r' ? 'reject' : k === 'm' ? 'manual' : 'reset'
        void decide(sel, action)
        e.preventDefault()
      } else if (sel && k === 'h') {
        // ヒント付き再提案の入力欄にフォーカスする（開いているのがフォーカス表示か
        // 詳細パネルかで対象を切り替える）
        const scopeSel = focus ? '.focus-card' : '.side'
        const el = document.querySelector<HTMLInputElement>(`${scopeSel} [data-hint-input]`)
        el?.focus()
        e.preventDefault()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [step, sel, focus, decide, approveMeasure])

  useEffect(() => {
    if (!toast) return
    const timer = setTimeout(() => setToast(null), 3200)
    return () => clearTimeout(timer)
  }, [toast])

  // 承認 → 段の再描画完了までの実測（隅のバッジ）
  const onSystemRendered = useCallback((key: string) => {
    const pending = decidedAt.current
    if (!pending?.keys.has(key)) return
    pending.keys.delete(key)
    const ms = Math.round(performance.now() - pending.at)
    setPerf(`決定 → 段 ${key} 再描画完了 ${ms} ms`)
    if (pending.keys.size === 0) decidedAt.current = null
  }, [])

  // ------------------------------------------------------------------ 表示
  if (loadError && !state) {
    return (
      <div className="wrap" style={{ paddingTop: 24 }}>
        <div className="card">
          <div className="card-head">
            <h3>読み込めませんでした</h3>
          </div>
          <div className="card-body">
            <p className="reason">{loadError}</p>
            <p className="reason">
              実行ディレクトリ（review/&lt;book&gt;/&lt;run&gt;）と REVIEW_ROOT を確認してください。
            </p>
          </div>
        </div>
      </div>
    )
  }

  const parts = state?.parts ?? []
  const hoverMark = hover ? (markById.get(hover.id) ?? null) : null
  const hoverPreview = hover ? (previews[hover.id] ?? null) : null

  return (
    <>
      <Header
        runs={runs}
        run={run ?? ''}
        phase={phase}
        counts={state?.counts ?? null}
        report={state?.report ?? null}
        hasPhase2Base={state?.hasPhase2Base ?? false}
        phase1Pending={state?.phase1Pending ?? 0}
        busy={busy}
        onRunChange={(r) => {
          setRun(r)
          setSel(null)
          setFocus(false)
          setVersions({})
          setReproposeByMark({})
          setExportData(null)
        }}
        onPhaseChange={(p) => {
          setPhase(p)
          setSel(null)
          setFocus(false)
          setVersions({})
          setReproposeByMark({})
          setExportData(null)
        }}
        onFreeze={() => void doFreeze()}
        runningRepropose={Object.entries(reproposeByMark)
          .filter(([, j]) => j.state === 'running')
          .map(([markId]) => markId)}
        exporting={exporting}
        onExport={() => void doExport()}
      />

      <div className="wrap">
        <section className="pane">
          <div className="layout">
            <div className="col-main">
              {!state && <p className="loading">読み込み中…</p>}
              {state?.systems.map((sys) => {
                const key = `${sys.sheet}-${sys.system}`
                return (
                  <SystemBlock
                    key={key}
                    run={state.run}
                    phase={state.phase}
                    system={sys}
                    parts={parts}
                    marks={marks.filter((m) => m.to >= sys.idxFrom && m.from <= sys.idxTo)}
                    cells={state.cells}
                    stacks={state.stacks}
                    selId={sel}
                    supersededIds={supersededIds}
                    version={versions[key] ?? 0}
                    onSelect={setSel}
                    onFocus={(id) => {
                      setSel(id)
                      setFocus(true)
                    }}
                    onHover={(id, x, y) => setHover(id ? { id, x, y } : null)}
                    onRendered={() => onSystemRendered(key)}
                  />
                )
              })}
            </div>

            <aside className="side">
              {selMark && state && (
                <div className="card">
                  <MarkDetail
                    mark={selMark}
                    parts={parts}
                    cells={state.cells}
                    stacks={state.stacks}
                    preview={previews[selMark.id] ?? null}
                    previewError={previewErrors[selMark.id] ?? null}
                    variant="panel"
                    busy={busy}
                    onDecide={(action, note) => void decide(selMark.id, action, note)}
                    onOpenFocus={() => setFocus(true)}
                    repropose={reproposeByMark[selMark.id] ?? null}
                    onRepropose={(hint) => void startRepropose(selMark.id, hint)}
                    supersededBy={
                      supersededByMap.has(selMark.id)
                        ? (markById.get(supersededByMap.get(selMark.id) as string) ?? null)
                        : null
                    }
                    originalMark={
                      selMark.supersedes ? (markById.get(selMark.supersedes) ?? null) : null
                    }
                    onJumpTo={setSel}
                  />
                </div>
              )}

              <div className="card">
                <div className="card-head">
                  <h3>このフェーズのマーク</h3>
                  <span className="sub">
                    {visible.length} / {marks.length} 件
                  </span>
                </div>
                <div className="card-body">
                  <div className="filters" style={{ marginBottom: 8 }}>
                    <label>
                      状態
                      <select
                        value={filters.state}
                        onChange={(e) =>
                          setFilters({ ...filters, state: e.target.value as Filters['state'] })
                        }
                      >
                        <option value="all">すべて</option>
                        <option value="pending">未決</option>
                        <option value="approved">承認済み</option>
                        <option value="rejected">拒否</option>
                        <option value="manual">要手修正</option>
                      </select>
                    </label>
                    <label>
                      カテゴリ
                      <select
                        value={filters.category}
                        onChange={(e) => setFilters({ ...filters, category: e.target.value })}
                      >
                        <option value="all">すべて</option>
                        {categories.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      出所
                      <select
                        value={filters.source}
                        onChange={(e) => setFilters({ ...filters, source: e.target.value })}
                      >
                        <option value="all">すべて</option>
                        {sources.map((s) => (
                          <option key={s} value={s}>
                            {s}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      提案
                      <select
                        value={filters.proposal}
                        onChange={(e) =>
                          setFilters({
                            ...filters,
                            proposal: e.target.value as Filters['proposal'],
                          })
                        }
                      >
                        <option value="all">すべて</option>
                        <option value="with">あり</option>
                        <option value="without">なし</option>
                      </select>
                    </label>
                    <label>
                      確信度 ≥
                      <input
                        type="number"
                        min={0}
                        max={1}
                        step={0.1}
                        style={{ width: 62 }}
                        value={filters.minConf}
                        onChange={(e) =>
                          setFilters({ ...filters, minConf: Number(e.target.value) || 0 })
                        }
                      />
                    </label>
                    <label>
                      並び
                      <select
                        value={sort}
                        onChange={(e) => setSort(e.target.value as 'score' | 'confidence')}
                      >
                        <option value="score">楽譜順</option>
                        <option value="confidence">確信度順</option>
                      </select>
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={filters.showSuperseded}
                        onChange={(e) =>
                          setFilters({ ...filters, showSuperseded: e.target.checked })
                        }
                      />
                      置き換え済みも表示
                    </label>
                  </div>
                  <MarkList
                    marks={visible}
                    parts={parts}
                    selId={sel}
                    onSelect={setSel}
                    supersededByMap={supersededByMap}
                  />
                </div>
              </div>
            </aside>
          </div>
        </section>
      </div>

      {focus && selMark && state && (
        <FocusOverlay
          mark={selMark}
          parts={parts}
          cells={state.cells}
          stacks={state.stacks}
          preview={previews[selMark.id] ?? null}
          previewError={previewErrors[selMark.id] ?? null}
          position={{
            index: Math.max(
              0,
              visible.findIndex((m) => m.id === selMark.id),
            ),
            total: visible.length,
          }}
          busy={busy}
          onDecide={(action, note) => void decide(selMark.id, action, note)}
          onStep={step}
          onClose={() => setFocus(false)}
          repropose={reproposeByMark[selMark.id] ?? null}
          onRepropose={(hint) => void startRepropose(selMark.id, hint)}
          supersededBy={
            supersededByMap.has(selMark.id)
              ? (markById.get(supersededByMap.get(selMark.id) as string) ?? null)
              : null
          }
          originalMark={selMark.supersedes ? (markById.get(selMark.supersedes) ?? null) : null}
          onJumpTo={setSel}
        />
      )}

      {exportData && (
        <ExportModal
          report={exportData.report}
          files={exportData.files}
          manualTodo={exportData.manualTodo}
          onClose={() => setExportData(null)}
        />
      )}

      {hoverMark && hover && (
        <div
          className="pop"
          style={{
            left: Math.min(Math.max(8, hover.x + 14), window.innerWidth - 440),
            top: Math.min(hover.y + 18, window.innerHeight - 220),
          }}
        >
          <h5>
            <span className="d-id">{hoverMark.id}</span>
            {scopeLabel(hoverMark, parts)}
          </h5>
          {hoverMark.hasProposal ? (
            <MiniScore
              cacheKey={`${hoverMark.id}:prop:${hoverPreview?.after?.length ?? 0}`}
              xml={hoverPreview?.after ?? null}
              tall={hoverMark.isStack}
            />
          ) : (
            <p className="pop-reason">提案なし</p>
          )}
          <p className="pop-reason">
            {hoverMark.reason}（確信度{' '}
            {
              { high: '高', medium: '中', low: '低', none: '—' }[
                confidenceBand(hoverMark.confidence)
              ]
            }
            ）
          </p>
        </div>
      )}

      {toast && <div className="toast">{toast}</div>}
      {perf && <div className="perf">{perf}</div>}
    </>
  )
}
