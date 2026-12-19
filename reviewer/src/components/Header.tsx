import { useState } from 'react'
import { STATE_LABEL } from '../labels'
import type { ApplyReport, Counts, MarkState, Phase, RunInfo } from '../shared/api'

type Props = {
  runs: RunInfo[]
  run: string
  phase: Phase
  counts: Counts | null
  report: ApplyReport | null
  hasPhase2Base: boolean
  phase1Pending: number
  busy: boolean
  onRunChange: (run: string) => void
  onPhaseChange: (phase: Phase) => void
  onFreeze: () => void
  /** 実行中のヒント付き再提案ジョブの数（このマークが今どれか、はツールチップに出す） */
  runningRepropose: string[]
  exporting: boolean
  onExport: () => void
}

const ORDER: MarkState[] = ['pending', 'approved', 'rejected', 'manual']

export function Header({
  runs,
  run,
  phase,
  counts,
  report,
  hasPhase2Base,
  phase1Pending,
  busy,
  onRunChange,
  onPhaseChange,
  onFreeze,
  runningRepropose,
  exporting,
  onExport,
}: Props) {
  const [showWarnings, setShowWarnings] = useState(false)
  const stale = report?.stale?.length ?? 0
  const conflicts = report?.conflicts?.length ?? 0
  const errors = report?.errors?.length ?? 0
  const warnings = report?.warnings?.length ?? 0
  const badge = stale + conflicts + errors

  return (
    <header className="app-head">
      <div className="head-grid">
        <div className="brand">
          <h1>
            OMR 校正レビュー<span className="dim">対訳ビュー</span>
          </h1>
        </div>
        <div className="head-tools">
          <select
            aria-label="レビュー実行ディレクトリ"
            value={run}
            onChange={(e) => onRunChange(e.target.value)}
          >
            {runs.map((r) => (
              <option key={r.run} value={r.run}>
                {r.run}（{r.cellCount} セル）
              </option>
            ))}
          </select>
          {/* biome-ignore lint/a11y/useSemanticElements: fieldset だと行の高さが揃わない */}
          <div className="seg" role="group" aria-label="レビューフェーズ">
            <button type="button" aria-pressed={phase === 1} onClick={() => onPhaseChange(1)}>
              1 構造
            </button>
            <button
              type="button"
              aria-pressed={phase === 2}
              disabled={!hasPhase2Base}
              title={hasPhase2Base ? undefined : 'フェーズ 1 を確定すると使えます'}
              onClick={() => onPhaseChange(2)}
            >
              2 音符
            </button>
          </div>
          <div className="counters" aria-live="polite">
            {ORDER.map((s) => (
              <span key={s} className="cnt">
                <span className="sw" data-state={s} aria-hidden="true" />
                {STATE_LABEL[s]} <b>{counts ? counts[s] : 0}</b>
              </span>
            ))}
          </div>
          {runningRepropose.length > 0 && (
            <span className="jobbadge" title={`実行中: ${runningRepropose.join(', ')}`}>
              再提案 実行中 {runningRepropose.length} 件
            </span>
          )}
          {(badge > 0 || warnings > 0) && (
            <button
              type="button"
              className="warnbadge"
              onClick={() => setShowWarnings((v) => !v)}
              aria-expanded={showWarnings}
            >
              適用: 期限切れ {stale} · 重なり {conflicts} · エラー {errors} · 警告 {warnings}
            </button>
          )}
          <button className="btn" type="button" disabled={busy} onClick={onFreeze}>
            構造を確定
          </button>
          <button className="btn" type="button" disabled={exporting} onClick={onExport}>
            {exporting ? '書き出し中…' : '書き出し'}
          </button>
        </div>
      </div>
      {showWarnings && report && (
        <div className="keys">
          <div className="keys-in" style={{ display: 'block' }}>
            {report.errors?.map((e) => (
              <div key={e} className="err-line">
                エラー: {e}
              </div>
            ))}
            {report.conflicts?.map((c) => (
              <div key={c.cell}>
                重なり: {c.cell} ← {c.marks.join(', ')}
              </div>
            ))}
            {report.stale?.map((s) => (
              <div key={s.mark}>期限切れ: {s.mark}</div>
            ))}
            {report.warnings?.map((w) => (
              <div key={w}>警告: {w}</div>
            ))}
          </div>
        </div>
      )}
      <div className="keys">
        <div className="keys-in">
          <span>
            <kbd>j</kbd>
            <kbd>k</kbd> 次 / 前のマーク
          </span>
          <span>
            <kbd>a</kbd> 承認
          </span>
          <span>
            <kbd>r</kbd> 拒否
          </span>
          <span>
            <kbd>m</kbd> 要手修正
          </span>
          <span>
            <kbd>u</kbd> 未決に戻す
          </span>
          <span>
            <kbd>f</kbd> 拡大表示
          </span>
          <span>
            <kbd>Shift</kbd>
            <kbd>A</kbd> 同じ小節の提案付き未決を全部承認
          </span>
          <span className="keys-note">フェーズ 1 の未決 {phase1Pending} 件</span>
        </div>
      </div>
    </header>
  )
}
