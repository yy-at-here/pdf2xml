import { useEffect, useRef } from 'react'
import type { ExportFiles, ReportBucket, ReportJson } from '../shared/api'

type Props = {
  report: ReportJson
  files: ExportFiles
  manualTodo: string
  onClose: () => void
}

/**
 * 書き出し結果（承認率の要約 + 要手修正チェックリスト）をモーダルで見せる。
 * `FocusOverlay` と同じダイアログの骨格（.focus-overlay/.focus-scrim/.focus-card）を再利用する。
 */
export function ExportModal({ report, files, manualTodo, onClose }: Props) {
  const cardRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    document.body.classList.add('focus-open')
    cardRef.current?.focus()
    return () => document.body.classList.remove('focus-open')
  }, [])

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="focus-overlay" role="dialog" aria-modal="true" aria-label="書き出し結果">
      <button type="button" className="focus-scrim" aria-label="閉じる" onClick={onClose} />
      <div className="focus-card modal-card" ref={cardRef} tabIndex={-1}>
        <div className="focus-bar">
          <span className="sub">書き出し結果（{report.generatedAt}）</span>
          <button className="btn ghost" type="button" onClick={onClose}>
            閉じる <kbd>Esc</kbd>
          </button>
        </div>
        <div className="modal-body">
          <div>
            <h4>出力ファイル</h4>
            <ul className="filepaths">
              <li>
                <span className="flabel">manual-todo.md</span>
                {files.manualTodoMd}
              </li>
              <li>
                <span className="flabel">report.md</span>
                {files.reportMd}
              </li>
              <li>
                <span className="flabel">report.json</span>
                {files.reportJson}
              </li>
            </ul>
          </div>

          <div>
            <h4>承認率の要約</h4>
            <div style={{ display: 'grid', gap: 10 }}>
              <RateTable
                caption="全体 / AI 提案付きのみ"
                rows={[
                  ['全体', report.totals],
                  ['AI 提案付きのみ', report.aiProposed],
                ]}
              />
              <RateTable
                caption="フェーズ別"
                rows={Object.entries(report.byPhase).map(([k, v]) => [phaseLabel(k), v])}
              />
              <RateTable
                caption="カテゴリ別"
                rows={Object.entries(report.byCategory).map(([k, v]) => [k, v])}
              />
              <RateTable
                caption="出所別"
                rows={Object.entries(report.bySource).map(([k, v]) => [k, v])}
              />
              <RateTable
                caption="確信度帯別"
                rows={Object.entries(report.byConfidenceBand).map(([k, v]) => [k, v])}
              />
            </div>
          </div>

          <div>
            <h4>
              要手修正チェックリスト（manual-todo.md）
              <span className="sub" style={{ marginLeft: 8 }}>
                全 {report.markCount} マーク中 未解決 {countTodoLines(manualTodo)} 行
              </span>
            </h4>
            <pre className="todo-pre">{manualTodo}</pre>
          </div>
        </div>
      </div>
    </div>
  )
}

function phaseLabel(key: string): string {
  return key === 'structure' ? '構造（フェーズ 1）' : key === 'notes' ? '音符（フェーズ 2）' : key
}

function countTodoLines(md: string): number {
  return md.split('\n').filter((l) => l.trim().startsWith('- [ ]')).length
}

function rate(v: number | null): string {
  return v === null ? '—' : `${Math.round(v * 100)}%`
}

function approvalRateOf(b: ReportBucket): number | null {
  const denom = b.approved + b.rejected + b.manual
  return denom === 0 ? null : b.approved / denom
}

function RateTable({ caption, rows }: { caption: string; rows: [string, ReportBucket][] }) {
  if (rows.length === 0) return null
  return (
    <table className="rtable">
      <caption>{caption}</caption>
      <thead>
        <tr>
          <th />
          <th>件数</th>
          <th>承認</th>
          <th>拒否</th>
          <th>要手修正</th>
          <th>未決</th>
          <th>承認率</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([label, b]) => (
          <tr key={label}>
            <th scope="row">{label}</th>
            <td>{b.count}</td>
            <td>{b.approved}</td>
            <td>{b.rejected}</td>
            <td>{b.manual}</td>
            <td>{b.pending}</td>
            <td className="rate">{rate(approvalRateOf(b))}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
