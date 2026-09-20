import { useEffect, useRef, useState } from 'react'
import { renderMini, syncPairScale } from '../osmd'

type Props = {
  /** キャッシュのキー（マーク id + 種別 + ベースの版） */
  cacheKey: string
  xml: string | null
  tall?: boolean
  /** 「現状」と「提案後」を同じ縮尺にする面 */
  pair?: boolean
  onRendered?: () => void
}

/**
 * 1 小節（または数小節）の MusicXML を OSMD で描いて表示する。
 * 描画は共有インスタンスの直列キュー（src/osmd.ts）に任せ、ここは文字列を差すだけ。
 */
export function MiniScore({ cacheKey, xml, tall, pair, onRendered }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const [html, setHtml] = useState<string | null>(null)

  useEffect(() => {
    if (!xml) {
      setHtml(null)
      return
    }
    let cancelled = false
    setHtml(null)
    renderMini(cacheKey, xml).then((out) => {
      if (!cancelled) setHtml(out)
    })
    return () => {
      cancelled = true
    }
  }, [cacheKey, xml])

  useEffect(() => {
    if (!html) return
    // 同じ縮尺にする相手は [data-pair-scope] の中の兄弟（MarkDetail の 3 面）
    const scope = ref.current?.closest<HTMLElement>('[data-pair-scope]')
    if (pair && scope) syncPairScale(scope)
    onRendered?.()
  }, [html, pair, onRendered])

  const className = `mini${tall ? ' tall' : ''}${pair ? ' mini-scaled' : ''}`
  // 中身は常に innerHTML で入れる（React の子要素と混ぜない）
  const inner = html ?? `<p class="loading">${xml ? '描画中…' : '—'}</p>`
  return (
    <div
      ref={ref}
      className={className}
      {...(pair ? { 'data-mini-pair': '1' } : {})}
      // OSMD が作った SVG の文字列をそのまま差し込む（サーバ生成の楽譜のみ）
      // biome-ignore lint/security/noDangerouslySetInnerHtml: OSMD の描画結果を複製するため
      dangerouslySetInnerHTML={{ __html: inner }}
    />
  )
}
