import { useEffect, useRef } from 'react'
import { scopeLabel } from '../labels'
import type {
  CellInfo,
  DecisionAction,
  MarkInfo,
  PartInfo,
  PreviewResponse,
  StackInfo,
} from '../shared/api'
import { MarkDetail, type ReproposeUi } from './MarkDetail'

type Props = {
  mark: MarkInfo
  parts: PartInfo[]
  cells: Record<string, CellInfo>
  stacks: Record<string, StackInfo>
  preview: PreviewResponse | null
  previewError: string | null
  position: { index: number; total: number }
  busy: boolean
  onDecide: (action: DecisionAction, note?: string) => void
  onStep: (dir: 1 | -1) => void
  onClose: () => void
  repropose?: ReproposeUi | null
  onRepropose?: (hint: string) => void
  supersededBy?: MarkInfo | null
  originalMark?: MarkInfo | null
  onJumpTo?: (id: string) => void
}

/**
 * フォーカス表示 = 1 件を判断する虫眼鏡。
 * 「原本拡大 / 現状 / 提案後」の 3 面を横並びにし、現状と提案後は同じ縮尺で描く。
 */
export function FocusOverlay({
  mark,
  parts,
  cells,
  stacks,
  preview,
  previewError,
  position,
  busy,
  onDecide,
  onStep,
  onClose,
  repropose,
  onRepropose,
  supersededBy,
  originalMark,
  onJumpTo,
}: Props) {
  const cardRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    document.body.classList.add('focus-open')
    cardRef.current?.focus()
    return () => document.body.classList.remove('focus-open')
  }, [])

  return (
    <div className="focus-overlay" role="dialog" aria-modal="true" aria-label="マークの拡大表示">
      <button type="button" className="focus-scrim" aria-label="閉じる" onClick={onClose} />
      {/* tabIndex={-1} はオーバーレイを開いた直後にフォーカスを移すため */}
      <div className="focus-card" ref={cardRef} tabIndex={-1}>
        <div className="focus-bar">
          <div className="c-nav">
            <button className="btn ghost" type="button" onClick={() => onStep(-1)}>
              ← 前 <kbd>k</kbd>
            </button>
            <button className="btn ghost" type="button" onClick={() => onStep(1)}>
              次 <kbd>j</kbd> →
            </button>
            <span className="c-pos">
              {position.index + 1} / {position.total}
            </span>
          </div>
          <span className="sub">{scopeLabel(mark, parts)}</span>
          <button className="btn ghost" type="button" onClick={onClose}>
            閉じる <kbd>Esc</kbd>
          </button>
        </div>
        <div className="focus-body">
          <MarkDetail
            mark={mark}
            parts={parts}
            cells={cells}
            stacks={stacks}
            preview={preview}
            previewError={previewError}
            variant="focus"
            busy={busy}
            onDecide={onDecide}
            repropose={repropose}
            onRepropose={onRepropose}
            supersededBy={supersededBy}
            originalMark={originalMark}
            onJumpTo={onJumpTo}
          />
        </div>
      </div>
    </div>
  )
}
