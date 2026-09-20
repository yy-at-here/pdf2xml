import type { OpenSheetMusicDisplay } from 'opensheetmusicdisplay'
import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchSystem } from '../api'
import { assertRectsAligned, cellRect, fitSvg, newOsmd, svgEl } from '../osmd'
import type {
  CellInfo,
  MarkInfo,
  MarkState,
  PartInfo,
  Phase,
  StackInfo,
  SystemInfo,
} from '../shared/api'

type Props = {
  run: string
  phase: Phase
  system: SystemInfo
  parts: PartInfo[]
  marks: MarkInfo[]
  cells: Record<string, CellInfo>
  stacks: Record<string, StackInfo>
  selId: string | null
  /** ヒント付き再提案で置き換えられた元マークの id 集合（楽譜上で淡く表示する） */
  supersededIds?: Set<string>
  /** 承認・取り消しのたびに増やす。変わったら段を取り直して描き直す。 */
  version: number
  onSelect: (id: string) => void
  onFocus: (id: string) => void
  onHover: (id: string | null, x: number, y: number) => void
  /** 段の描画が終わったとき（決定 → 再描画の所要時間の計測用） */
  onRendered?: () => void
}

const STATE_COLOR: Record<MarkState, string> = {
  pending: 'var(--pending)',
  approved: 'var(--ok)',
  rejected: 'var(--reject)',
  manual: 'var(--manual)',
}

let hatchSeq = 0

/**
 * 対訳ビューの 1 ブロック = 見出し + 原本 PDF の段 + 直下に現在の XML（OSMD 1 行描画）。
 * 画面に入った段だけ描画し、承認で版が上がった段だけ取り直す。
 */
export function SystemBlock({
  run,
  phase,
  system,
  parts,
  marks,
  cells,
  stacks,
  selId,
  supersededIds,
  version,
  onSelect,
  onFocus,
  onHover,
  onRendered,
}: Props) {
  const onRenderedRef = useRef(onRendered)
  onRenderedRef.current = onRendered
  const cardRef = useRef<HTMLDivElement>(null)
  const hostRef = useRef<HTMLDivElement>(null)
  const osmdRef = useRef<OpenSheetMusicDisplay | null>(null)
  const [visible, setVisible] = useState(false)
  const [status, setStatus] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const [error, setError] = useState<string | null>(null)
  const [ms, setMs] = useState<{ fetch: number; render: number } | null>(null)
  const [painted, setPainted] = useState(0)

  // 画面に入った段だけ描く
  useEffect(() => {
    const el = cardRef.current
    if (!el || visible) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true)
          io.disconnect()
        }
      },
      { rootMargin: '300px 0px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [visible])

  const paint = useCallback(() => {
    const osmd = osmdRef.current
    const host = hostRef.current
    if (!osmd || !host?.querySelector('svg')) return
    const fit = fitSvg(osmd, host)
    if (!fit) return
    const { svg, upp } = fit
    svg.querySelector('.omr-marks')?.remove()
    const g = svgEl('g', { class: 'omr-marks' })

    const hatchId = `omr-hatch-${++hatchSeq}`
    const defs = svgEl('defs')
    const pattern = svgEl('pattern', {
      id: hatchId,
      width: 6,
      height: 6,
      patternUnits: 'userSpaceOnUse',
      patternTransform: 'rotate(45)',
    })
    pattern.appendChild(svgEl('rect', { width: 6, height: 6, fill: 'none' }))
    pattern.appendChild(
      svgEl('line', {
        x1: 0,
        y1: 0,
        x2: 0,
        y2: 6,
        stroke: 'var(--manual)',
        'stroke-width': 2,
        opacity: 0.22,
      }),
    )
    defs.appendChild(pattern)
    g.appendChild(defs)

    // 描画のたびに「矩形が小節の上に乗っているか」を検算する材料
    const checks: { label: string; local: number; staff: number; xPx: number; wPx: number }[] = []

    // 小節番号（文書順 idx）
    for (let idx = system.idxFrom; idx <= system.idxTo; idx += 1) {
      const r = cellRect(osmd, idx - system.idxFrom, 0)
      if (!r) continue
      checks.push({
        label: `m.${idx}`,
        local: idx - system.idxFrom,
        staff: 0,
        xPx: r.x * upp,
        wPx: r.w * upp,
      })
      const text = svgEl('text', {
        x: (r.x + 0.4) * upp,
        y: (r.y - 0.5) * upp,
        'font-size': Math.max(7, 1.5 * upp),
        'font-family': 'IBM Plex Mono, monospace',
        fill: 'var(--ink-3)',
      })
      text.textContent = `m.${idx}`
      g.appendChild(text)
    }

    for (const mark of marks) {
      const local = mark.from - system.idxFrom
      const localTo = mark.to - system.idxFrom
      let rect = cellRect(
        osmd,
        local,
        mark.isStack ? 0 : parts.findIndex((p) => p.id === mark.parts[0]),
      )
      if (!rect) continue
      if (mark.isStack) {
        const bottom = cellRect(osmd, local, parts.length - 1)
        if (bottom) rect = { ...rect, h: bottom.y + bottom.h - rect.y }
      }
      if (localTo > local) {
        const right = cellRect(osmd, Math.min(localTo, system.idxTo - system.idxFrom), 0)
        if (right) rect = { ...rect, w: right.x + right.w - rect.x }
      }
      if (mark.from === mark.to) {
        checks.push({
          label: mark.id,
          local,
          staff: mark.isStack ? 0 : parts.findIndex((p) => p.id === mark.parts[0]),
          xPx: rect.x * upp,
          wPx: rect.w * upp,
        })
      }
      const color = STATE_COLOR[mark.state]
      const low = (mark.confidence ?? 1) < 0.5 && mark.state === 'pending'
      const selected = selId === mark.id
      const superseded = supersededIds?.has(mark.id) ?? false
      const r = svgEl('rect', {
        x: rect.x * upp,
        y: rect.y * upp,
        width: rect.w * upp,
        height: rect.h * upp,
        rx: 2,
        fill: superseded ? color : low ? `url(#${hatchId})` : color,
        'fill-opacity': superseded ? 0.04 : low ? 1 : mark.state === 'rejected' ? 0.05 : 0.12,
        stroke: color,
        'stroke-width': selected ? 2.4 : superseded ? 1 : 1.4,
        'stroke-opacity': superseded ? 0.35 : 1,
        'stroke-dasharray': superseded ? '2 2' : mark.state === 'rejected' ? '4 3' : null,
      })
      r.setAttribute('data-mark', mark.id)
      r.style.cursor = 'pointer'
      r.style.pointerEvents = 'all'
      if (selected) {
        g.appendChild(
          svgEl('rect', {
            x: rect.x * upp - 2,
            y: rect.y * upp - 2,
            width: rect.w * upp + 4,
            height: rect.h * upp + 4,
            rx: 3,
            fill: 'none',
            stroke: 'var(--accent)',
            'stroke-width': 1.6,
            'stroke-opacity': 0.8,
          }),
        )
      }
      g.appendChild(r)
    }
    svg.appendChild(g)
    if (import.meta.env.DEV) assertRectsAligned(osmd, fit, checks)
  }, [marks, parts, selId, supersededIds, system.idxFrom, system.idxTo])

  // 段の取得と描画（画面に入ったとき・承認で版が上がったとき）
  // biome-ignore lint/correctness/useExhaustiveDependencies: version は「取り直せ」の合図
  useEffect(() => {
    if (!visible) return
    let cancelled = false
    const host = hostRef.current
    if (!host) return
    setStatus('loading')
    const t0 = performance.now()
    fetchSystem(run, phase, system.sheet, system.system)
      .then(async (res) => {
        if (cancelled) return
        const tFetch = performance.now() - t0
        if (!osmdRef.current) {
          host.innerHTML = ''
          osmdRef.current = newOsmd(host)
        }
        const osmd = osmdRef.current
        const t1 = performance.now()
        await osmd.load(res.xml)
        if (cancelled) return
        osmd.render()
        setMs({ fetch: Math.round(tFetch), render: Math.round(performance.now() - t1) })
        setStatus('ready')
        setPainted((n) => n + 1)
        onRenderedRef.current?.()
      })
      .catch((err: unknown) => {
        if (cancelled) return
        setStatus('error')
        setError(err instanceof Error ? err.message : String(err))
      })
    return () => {
      cancelled = true
    }
  }, [visible, version, run, phase, system.sheet, system.system])

  // 選択・状態が変わったら矩形だけ描き直す（楽譜は再描画しない）
  // biome-ignore lint/correctness/useExhaustiveDependencies: painted は再描画後にもう一度塗る合図
  useEffect(() => {
    if (status === 'ready') paint()
  }, [status, paint, painted])

  useEffect(() => {
    return () => {
      osmdRef.current?.clear()
      osmdRef.current = null
    }
  }, [])

  const selMark = marks.find((m) => m.id === selId) ?? null
  const boxes = selMark ? boxesFor(selMark, cells, stacks) : []

  return (
    <div className="card" ref={cardRef} data-system={`${system.sheet}-${system.system}`}>
      <div className="card-head">
        <h3>
          p.{system.sheet} system {system.system}
        </h3>
        <span className="sub">
          m.{system.idxFrom}–{system.idxTo}
        </span>
        <span className="spacer" />
        <span className="sub">{parts.map((p) => p.short).join(' / ')}</span>
        {ms && (
          <span className="ms">
            取得 {ms.fetch}ms · 描画 {ms.render}ms
          </span>
        )}
      </div>
      <div className="card-body">
        <div className="srow">
          <p className="srow-label">
            原本 PDF <span className="tag">段の切り抜き</span>
          </p>
          <div className="media">
            <div className="media-in">
              {system.crop ? (
                <img alt={`p.${system.sheet} system ${system.system} の原本`} src={system.crop} />
              ) : (
                <p className="loading">切り抜きがありません</p>
              )}
              {boxes.map((b) => (
                <div
                  key={b.key}
                  className={`box state-${selMark?.state ?? 'pending'}`}
                  style={{ left: `${b.l}%`, top: `${b.t}%`, width: `${b.w}%`, height: `${b.h}%` }}
                />
              ))}
            </div>
          </div>
        </div>
        <div className="srow">
          <p className="srow-label">
            現在の XML <span className="tag">OSMD · 1 行描画</span>
          </p>
          <div className="media">
            <div className="media-in">
              {status !== 'ready' && (
                <p className="loading">
                  {status === 'error'
                    ? `OSMD 読み込みエラー: ${error}`
                    : visible
                      ? '描画中…'
                      : '（画面に入ると描画します）'}
                </p>
              )}
              {/* OSMD がこの div の中身を直接書き換えるので、React の子要素は置かない
                  （置くと React が消した覚えのないノードを外そうとして落ちる） */}
              {/* biome-ignore lint/a11y/noStaticElementInteractions: SVG 内の rect をイベント委譲で拾う */}
              {/* biome-ignore lint/a11y/useKeyWithClickEvents: キーボード操作は j/k/a/r/m/u で別途提供 */}
              {/* biome-ignore lint/a11y/useKeyWithMouseEvents: 吹き出しはマウス専用の補助表示 */}
              <div
                className="osmd-host"
                ref={hostRef}
                onClick={(e) => {
                  const id = (e.target as Element).getAttribute?.('data-mark')
                  if (id) onSelect(id)
                }}
                onDoubleClick={(e) => {
                  const id = (e.target as Element).getAttribute?.('data-mark')
                  if (id) onFocus(id)
                }}
                onMouseOver={(e) => {
                  const id = (e.target as Element).getAttribute?.('data-mark')
                  if (id) onHover(id, e.clientX, e.clientY)
                }}
                onMouseOut={(e) => {
                  if ((e.target as Element).getAttribute?.('data-mark')) onHover(null, 0, 0)
                }}
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

type Box = { key: string; l: number; t: number; w: number; h: number }

function boxesFor(
  mark: MarkInfo,
  cells: Record<string, CellInfo>,
  stacks: Record<string, StackInfo>,
): Box[] {
  const out: Box[] = []
  if (mark.isStack) {
    for (let idx = mark.from; idx <= mark.to; idx += 1) {
      const s = stacks[String(idx)]
      if (s) out.push({ key: `s${idx}`, ...s.pctOfSystem })
    }
    return out
  }
  for (const part of mark.parts) {
    for (let idx = mark.from; idx <= mark.to; idx += 1) {
      const c = cells[`${part}:${idx}`]
      if (c) out.push({ key: `${part}:${idx}`, ...c.pctOfSystem })
    }
  }
  return out
}
