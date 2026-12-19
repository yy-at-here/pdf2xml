import { useEffect, useState } from 'react'
import { diffLines } from '../events'
import {
  confidenceBand,
  confidenceLabel,
  partLabel,
  REPROPOSE_STAGE_LABEL,
  SOURCE_LABEL,
  STATE_LABEL,
  scopeLabel,
} from '../labels'
import type {
  CellContent,
  CellInfo,
  DecisionAction,
  MarkInfo,
  PartInfo,
  PreviewResponse,
  ReproposeResult,
  ReproposeStage,
  StackInfo,
} from '../shared/api'
import { MiniScore } from './MiniScore'

export type ReproposeUi = {
  jobId: string
  state: 'running' | 'done' | 'error'
  stage: ReproposeStage
  elapsedMs: number
  result?: ReproposeResult
  error?: string
}

type Props = {
  mark: MarkInfo
  parts: PartInfo[]
  cells: Record<string, CellInfo>
  stacks: Record<string, StackInfo>
  preview: PreviewResponse | null
  previewError?: string | null
  variant: 'panel' | 'focus'
  busy?: boolean
  onDecide: (action: DecisionAction, note?: string) => void
  onOpenFocus?: () => void
  /** このマークについて実行中/直近の再提案ジョブ（無ければ再提案は未実行）。 */
  repropose?: ReproposeUi | null
  onRepropose?: (hint: string) => void
  /** このマークを置き換えた新しいマーク（`source:"hint"` 側から見た元マーク） */
  supersededBy?: MarkInfo | null
  /** このマーク自身が hint マークのとき、置き換えた元のマーク */
  originalMark?: MarkInfo | null
  onJumpTo?: (id: string) => void
}

/**
 * 1 件のマークを判断するための表示。詳細パネル（右・細い）とフォーカス表示
 * （3 面横並び・大きい）で同じ部品を使い、`variant` で並びだけ変える。
 */
export function MarkDetail({
  mark,
  parts,
  cells,
  stacks,
  preview,
  previewError,
  variant,
  busy,
  onDecide,
  onOpenFocus,
  repropose,
  onRepropose,
  supersededBy,
  originalMark,
  onJumpTo,
}: Props) {
  const [note, setNote] = useState(mark.note ?? '')
  const [hint, setHint] = useState('')
  // biome-ignore lint/correctness/useExhaustiveDependencies: マークを切り替えたら入力欄も差し替える
  useEffect(() => {
    setNote(mark.note ?? '')
    setHint('')
  }, [mark.id, mark.note])

  const band = confidenceBand(mark.confidence)
  // 楽譜上の矩形と同じ条件（SystemBlock）: 確信度 0.5 未満の未決は斜線
  const lowPending = (mark.confidence ?? 1) < 0.5 && mark.state === 'pending'
  const cropUrl = mark.isStack
    ? (stacks[String(mark.from)]?.crop ?? null)
    : (cells[`${mark.parts[0]}:${mark.from}`]?.crop ?? null)
  const key = `${mark.id}:${preview?.before.length ?? 0}`
  const tall = mark.isStack || mark.parts.length > 1
  const big = variant === 'focus'

  const panes = (
    <div
      className={big ? 'c-top' : 'd-body'}
      data-pair-scope="1"
      style={big ? undefined : { padding: 0, gap: 10 }}
    >
      <div className="c-pane">
        <h4>原本 PDF（該当セル）</h4>
        {cropUrl ? (
          <div className="pane-pdf">
            <img alt={`原本の切り抜き ${scopeLabel(mark, parts)}`} src={cropUrl} />
          </div>
        ) : (
          <p className="loading">切り抜きがありません</p>
        )}
      </div>
      <div className="c-pane">
        <h4>現在の XML</h4>
        <MiniScore cacheKey={`${key}:cur`} xml={preview?.before || null} tall={tall} pair={big} />
      </div>
      <div className="c-pane">
        {mark.hasProposal ? (
          <>
            <h4>
              提案後（変更箇所は<span className="newnote">橙</span>）
            </h4>
            <MiniScore
              cacheKey={`${key}:prop`}
              xml={preview?.after || null}
              tall={tall}
              pair={big}
            />
          </>
        ) : (
          <>
            <h4>提案なし — 指摘の内容</h4>
            <p className="reason big">{mark.reason || '（理由なし）'}</p>
          </>
        )}
      </div>
    </div>
  )

  const aiSays = mark.aiDisagreements?.map((d) => d.aiReason).filter(Boolean) ?? []

  const jobRunning = repropose?.state === 'running'
  const scopeOk = mark.parts.length === 1 && mark.from === mark.to
  let reproposeTitle: string | undefined
  if (mark.state === 'approved') {
    reproposeTitle = '承認済みのマークは再提案できません（先に取り消してください）'
  } else if (!scopeOk) {
    reproposeTitle =
      '再提案は 1 パート × 1 小節のマークにのみ対応しています（複数パート・複数小節は対象外）'
  } else if (jobRunning) {
    reproposeTitle = '再提案を実行中です'
  } else if (!hint.trim()) {
    reproposeTitle = 'ヒントを入力してください'
  }
  const reproposeDisabled = !onRepropose || !!reproposeTitle

  return (
    <>
      <div className={big ? 'd-title' : 'd-head'}>
        <div className="d-title">
          <span className="d-id">{mark.id}</span>
          <h3>{scopeLabel(mark, parts)}</h3>
          {!big && onOpenFocus && (
            <button className="btn ghost" type="button" onClick={onOpenFocus}>
              拡大 <kbd>f</kbd>
            </button>
          )}
        </div>
        <div className="d-meta">
          <span className="st">
            <span
              className="sw"
              data-state={mark.state}
              data-low={lowPending ? '1' : undefined}
              aria-hidden="true"
            />
            {STATE_LABEL[mark.state]}
          </span>
          <span className="cat">{mark.category}</span>
          <span className={band === 'low' || band === 'none' ? 'conf low' : 'conf'}>
            {confidenceLabel(mark.confidence)}
          </span>
          <span>{SOURCE_LABEL[mark.source] ?? mark.source}</span>
          {!mark.hasProposal && <span>提案なし</span>}
        </div>
      </div>

      <div className="d-body">
        {previewError && (
          <p className="note-err">プレビューを取得できませんでした: {previewError}</p>
        )}
        {panes}

        {mark.hasProposal && <p className="reason">{mark.reason}</p>}
        {band === 'low' && mark.state === 'pending' && (
          <p className="lowconf">確信度 低 — 原本をよく見てから判断してください。</p>
        )}
        {aiSays.length > 0 && (
          <p className="aisays">AI の見立ては「問題なし」: {aiSays.join(' / ')}</p>
        )}
        {supersededBy && (
          <p className="supersede">
            → 再提案あり:
            <button type="button" className="btn ghost" onClick={() => onJumpTo?.(supersededBy.id)}>
              {scopeLabel(supersededBy, parts)}（{supersededBy.id}）へ
            </button>
          </p>
        )}
        {mark.source === 'hint' && (
          <div className="hintinfo">
            <div>ヒント: {typeof mark.evidence.hint === 'string' ? mark.evidence.hint : '—'}</div>
            <div>
              元のマーク:{' '}
              {mark.supersedes ? (
                <button
                  type="button"
                  className="btn ghost"
                  onClick={() => mark.supersedes && onJumpTo?.(mark.supersedes)}
                >
                  {originalMark
                    ? `${scopeLabel(originalMark, parts)}（${mark.supersedes}）`
                    : mark.supersedes}
                </button>
              ) : (
                '—'
              )}
            </div>
          </div>
        )}

        <div className="acts">
          <button
            className="btn approve"
            type="button"
            aria-pressed={mark.state === 'approved'}
            disabled={!mark.hasProposal || busy}
            title={mark.hasProposal ? undefined : '提案が無いマークは承認できません'}
            onClick={() => onDecide('approve', note)}
          >
            <span className="sw" data-state="approved" aria-hidden="true" />
            承認 <kbd>a</kbd>
          </button>
          <button
            className="btn reject"
            type="button"
            aria-pressed={mark.state === 'rejected'}
            disabled={busy}
            onClick={() => onDecide('reject', note)}
          >
            <span className="sw" data-state="rejected" aria-hidden="true" />
            拒否{mark.hasProposal ? '' : '（問題なし）'} <kbd>r</kbd>
          </button>
          <button
            className="btn manual"
            type="button"
            aria-pressed={mark.state === 'manual'}
            disabled={busy}
            onClick={() => onDecide('manual', note)}
          >
            <span className="sw" data-state="manual" aria-hidden="true" />
            要手修正 <kbd>m</kbd>
          </button>
          <button
            className="btn ghost"
            type="button"
            disabled={busy}
            onClick={() => onDecide('reset', note)}
          >
            未決に戻す <kbd>u</kbd>
          </button>
        </div>

        <div>
          <h4>イベント列（現状 / 提案）</h4>
          <EventDiff mark={mark} preview={preview} parts={parts} />
        </div>

        <div>
          <h4>メモ</h4>
          <div className="hintrow">
            <input
              type="text"
              value={note}
              placeholder="例）付点ではなくスタッカート"
              aria-label="メモ"
              onChange={(e) => setNote(e.target.value)}
            />
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => onDecide(currentAction(mark), note)}
              title="現在の状態のまま、メモだけを決定ログに追記します"
            >
              メモを保存
            </button>
          </div>
        </div>

        <div>
          <h4>ヒント付き再提案</h4>
          <div className="hintrow">
            <input
              type="text"
              value={hint}
              placeholder="例）3 拍目は B♭"
              aria-label="再提案のヒント"
              data-hint-input="1"
              disabled={jobRunning}
              onChange={(e) => setHint(e.target.value)}
            />
            <button
              className="btn"
              type="button"
              disabled={reproposeDisabled}
              title={reproposeTitle}
              onClick={() => {
                onRepropose?.(hint)
                setHint('')
              }}
            >
              再提案
            </button>
          </div>
          {jobRunning && repropose && (
            <p className="repropose-progress">
              AI が原本を読み直しています（5〜6 分かかります）… 経過{' '}
              {Math.round(repropose.elapsedMs / 1000)} 秒
              <span className="stage"> [{REPROPOSE_STAGE_LABEL[repropose.stage]}]</span>
            </p>
          )}
          {!jobRunning && repropose?.state === 'done' && repropose.result && (
            <p className={repropose.result.newMarkId ? 'reason' : 'note'}>
              {repropose.result.newMarkId
                ? `新しいマーク ${repropose.result.newMarkId} を追加しました（source: hint）。`
                : repropose.result.reason}
            </p>
          )}
          {!jobRunning && repropose?.state === 'done' && repropose.result?.originalApproved && (
            <p className="note">
              元のマークが承認済みのため、この再提案を採用するには元の承認を取り消してください。
            </p>
          )}
          {!jobRunning && repropose?.state === 'error' && (
            <p className="note-err">再提案でエラー: {repropose.error}</p>
          )}
        </div>
      </div>
    </>
  )
}

function currentAction(mark: MarkInfo): DecisionAction {
  if (mark.state === 'approved') return 'approve'
  if (mark.state === 'rejected') return 'reject'
  if (mark.state === 'manual') return 'manual'
  return 'reset'
}

function EventDiff({
  mark,
  preview,
  parts,
}: {
  mark: MarkInfo
  preview: PreviewResponse | null
  parts: PartInfo[]
}) {
  const blocks: { label: string; current: CellContent | null; proposal: CellContent | null }[] = []
  for (const part of mark.parts) {
    const proposed = mark.proposal?.measures?.[part] ?? null
    for (let idx = mark.from; idx <= mark.to; idx += 1) {
      const cellKey = `${part}:${idx}`
      blocks.push({
        label: `${partLabel(parts, part)} m.${idx}`,
        current: preview?.current?.[cellKey] ?? null,
        proposal: proposed ? (proposed[idx - mark.from] ?? null) : null,
      })
    }
  }
  const multi = blocks.length > 1
  return (
    <>
      {blocks.map((b) => {
        const d = diffLines(b.current, b.proposal)
        return (
          <div key={b.label} className="ev-block">
            {multi && <div className="ms multi-label">{b.label}</div>}
            <div className="evgrid">
              <pre className="ev">
                {d.current.length === 0 ? '（取得中）' : null}
                {d.current.map((l) => (
                  <span key={l.key} className={l.changed ? 'chg' : undefined}>
                    {l.text}
                    {'\n'}
                  </span>
                ))}
              </pre>
              <pre className="ev prop">
                {d.proposal.length === 0 ? '（提案なし）' : null}
                {d.proposal.map((l) => (
                  <span key={l.key} className={l.changed ? 'chg' : undefined}>
                    {l.text}
                    {'\n'}
                  </span>
                ))}
              </pre>
            </div>
          </div>
        )
      })}
    </>
  )
}
