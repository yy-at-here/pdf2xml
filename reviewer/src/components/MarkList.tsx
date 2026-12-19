import { useEffect, useRef } from 'react'
import { confidenceBand, scopeLabel } from '../labels'
import type { MarkInfo, PartInfo } from '../shared/api'

type Props = {
  marks: MarkInfo[]
  parts: PartInfo[]
  selId: string | null
  onSelect: (id: string) => void
  /** 元マーク id -> 置き換えた新マーク id（`置き換え済みも表示` が有効なときだけ渡る） */
  supersededByMap?: Map<string, string>
}

const BAND_LABEL: Record<string, string> = { high: '高', medium: '中', low: '低', none: '—' }

export function MarkList({ marks, parts, selId, onSelect, supersededByMap }: Props) {
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!selId) return
    const el = ref.current?.querySelector<HTMLElement>(`[data-id="${CSS.escape(selId)}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [selId])

  if (marks.length === 0) return <p className="empty">条件に合うマークはありません。</p>

  return (
    <div className="mlist" ref={ref}>
      {marks.map((m) => {
        const newer = supersededByMap?.get(m.id)
        return (
          <button
            key={m.id}
            type="button"
            className={newer ? 'mrow superseded' : 'mrow'}
            data-id={m.id}
            data-state={m.state}
            aria-current={selId === m.id}
            onClick={() => onSelect(m.id)}
          >
            <span
              className="sw"
              data-state={m.state}
              data-low={(m.confidence ?? 1) < 0.5 && m.state === 'pending' ? '1' : undefined}
              aria-hidden="true"
            />
            <span>
              <span className="mid">{scopeLabel(m, parts)}</span> {m.category}
              {m.hasProposal ? '' : '（提案なし）'}
            </span>
            {newer ? (
              // biome-ignore lint/a11y/useKeyWithClickEvents: 親の button と同じクリック操作を提供するだけ
              // biome-ignore lint/a11y/noStaticElementInteractions: 上記と同じ理由
              <span
                className="jump"
                onClick={(e) => {
                  e.stopPropagation()
                  onSelect(newer)
                }}
              >
                再提案あり →
              </span>
            ) : (
              <span className="mid conf" title="確信度">
                {BAND_LABEL[confidenceBand(m.confidence)]}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}
