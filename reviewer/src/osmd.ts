import { OpenSheetMusicDisplay } from 'opensheetmusicdisplay'

/**
 * OSMD の使い方はモック（reviewer/docs/mock-template.html）で実証した手順に揃える。
 * - 段ごとに OSMD インスタンス 1 つ・1 行描画
 * - 描画後に SVG へ viewBox を付けて幅 100%
 * - マークは SVG 内に rect を足す（SVG と一緒に拡縮されるのでズレない）
 */
export const OSMD_OPTS = {
  backend: 'svg',
  autoResize: false,
  drawTitle: false,
  drawSubtitle: false,
  drawComposer: false,
  drawLyricist: false,
  drawCredits: false,
  drawPartNames: true,
  drawPartAbbreviations: false,
  drawMeasureNumbers: false,
  autoBeam: false,
  renderSingleHorizontalStaffline: true,
  pageFormat: 'Endless',
  drawingParameters: 'compacttight',
} as const

export function newOsmd(host: HTMLElement): OpenSheetMusicDisplay {
  const osmd = new OpenSheetMusicDisplay(host, { ...OSMD_OPTS })
  try {
    const rules = osmd.EngravingRules
    rules.PageTopMargin = 0.8
    rules.PageBottomMargin = 0.8
    rules.PageLeftMargin = 0.8
    rules.PageRightMargin = 0.8
    rules.InstrumentLabelTextHeight = 1.4
  } catch {
    // 版によっては無い
  }
  return osmd
}

export type Fit = { svg: SVGSVGElement; w: number; h: number; upp: number }

/** OSMD の描画単位。1 unit = 10px × zoom（VexFlowMusicSheetDrawer の unit）。 */
const UNIT_PX = 10

/**
 * 描画済み SVG を幅 100% で拡縮できるようにし、px/unit（SVG のユーザ座標系）を返す。
 *
 * **倍率は表示サイズから求めてはいけない。** 一度 width/height 属性を外して
 * `width:100%` にすると、以後 `svg.width.baseVal.value` は CSS の表示幅を返すので、
 * 2 回目以降の呼び出しで `表示幅 / units` を使うと矩形が実際の 0.7 倍などになる。
 * そこで、初回は素の描画サイズから viewBox を付け、2 回目以降は**その viewBox**
 * （表示幅に依存しない）を基準にする。OSMD は描画のたびに `<svg>` を作り直すので、
 * viewBox が付いている = この描画で既に fit 済み、と判断できる。
 */
export function fitSvg(osmd: OpenSheetMusicDisplay, host: HTMLElement): Fit | null {
  const svg = host.querySelector('svg')
  if (!svg) return null

  const box = svg.viewBox?.baseVal
  let w: number
  let h: number
  if (box && box.width > 0) {
    // この描画ではもう fit 済み
    w = box.width
    h = box.height
  } else {
    w = svg.width.baseVal.value || svg.getBoundingClientRect().width
    h = svg.height.baseVal.value || svg.getBoundingClientRect().height
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`)
  }
  svg.setAttribute('preserveAspectRatio', 'xMinYMin meet')
  svg.removeAttribute('width')
  svg.removeAttribute('height')
  svg.style.width = '100%'
  svg.style.height = 'auto'

  // px/unit は VexFlow が描くときの単位そのもの（1 unit = 10px × zoom）を使う。
  // SVG の幅 ÷ ページ幅(unit) は、SVG が数 px 広く作られるぶん 1% ほど大きく出て、
  // 段の右端で 10px 以上ずれる。
  return { svg, w, h, upp: UNIT_PX * zoomOf(osmd) }
}

function zoomOf(osmd: OpenSheetMusicDisplay): number {
  const zoom = (osmd as unknown as { zoom?: number }).zoom
  return typeof zoom === 'number' && zoom > 0 ? zoom : 1
}

type VexStave = { getX?: () => number; getWidth?: () => number; getY?: () => number }

/**
 * 開発時の自己点検: マーク矩形が本当にその小節の上に乗っているかを、
 * OSMD が描いた VexFlow の五線（px）と突き合わせる。ずれていれば console.error。
 *
 * 倍率の取り違え（上の fitSvg のコメント）は見た目にしか出ず、テストで捕まえにくいので、
 * 描画のたびにここで検算する。
 */
export function assertRectsAligned(
  osmd: OpenSheetMusicDisplay,
  fit: Fit,
  rects: { label: string; local: number; staff: number; xPx: number; wPx: number }[],
  tolerancePx = 3,
): string[] {
  const problems: string[] = []
  const expectedUpp = UNIT_PX * zoomOf(osmd)
  if (Math.abs(fit.upp - expectedUpp) > 0.01) {
    problems.push(`px/unit が ${fit.upp.toFixed(3)}（期待 ${expectedUpp.toFixed(3)}）`)
  }
  if (!(fit.w > 0) || !(fit.h > 0)) problems.push(`viewBox が ${fit.w}x${fit.h}`)
  const list = osmd.GraphicSheet?.MeasureList as ({ stave?: VexStave } | undefined)[][] | undefined
  for (const r of rects) {
    const stave = list?.[r.local]?.[r.staff]?.stave
    if (!stave?.getX || !stave.getWidth) continue
    const x = stave.getX()
    const w = stave.getWidth()
    if (!(w > 0)) continue
    if (Math.abs(x - r.xPx) > tolerancePx || Math.abs(w - r.wPx) > tolerancePx * 2) {
      problems.push(
        `${r.label}: 矩形 x=${r.xPx.toFixed(1)} w=${r.wPx.toFixed(1)} / 五線 x=${x.toFixed(1)} w=${w.toFixed(1)}`,
      )
    }
  }
  if (problems.length > 0) {
    console.error('[reviewer] マーク矩形が小節に合っていません:', problems.join(' | '))
  }
  return problems
}

const SVGNS = 'http://www.w3.org/2000/svg'

export function svgEl<K extends keyof SVGElementTagNameMap>(
  name: K,
  attrs?: Record<string, string | number | null | undefined>,
): SVGElementTagNameMap[K] {
  const el = document.createElementNS(SVGNS, name)
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v !== null && v !== undefined) el.setAttribute(k, String(v))
  }
  return el
}

export type UnitRect = { x: number; y: number; w: number; h: number }

type BoundingBox = {
  AbsolutePosition: { x: number; y: number }
  BorderLeft?: number
  BorderRight?: number
}

/**
 * OSMD の 1 小節 × 1 譜表の矩形（OSMD unit）。
 * `AbsolutePosition.y` は五線の一番上の線で、五線は 4 unit。上下に余白を足す。
 */
export function cellRect(
  osmd: OpenSheetMusicDisplay,
  local: number,
  staff: number,
): UnitRect | null {
  const list = osmd.GraphicSheet?.MeasureList as
    | ({ PositionAndShape: BoundingBox } | undefined)[][]
    | undefined
  const measure = list?.[local]?.[staff]
  if (!measure) return null
  const ps = measure.PositionAndShape
  const x = ps.AbsolutePosition.x + (ps.BorderLeft ?? 0)
  let w = (ps.BorderRight ?? 0) - (ps.BorderLeft ?? 0)
  if (!(w > 0)) w = 6
  return { x, y: ps.AbsolutePosition.y - 1.6, w, h: 4 + 3.2 }
}

// --------------------------------------------------------- 1 小節のプレビュー描画

let miniHost: HTMLDivElement | null = null
let miniOsmd: OpenSheetMusicDisplay | null = null
const miniCache = new Map<string, string>()
let miniChain: Promise<unknown> = Promise.resolve()

function ensureMiniHost(): HTMLDivElement {
  if (miniHost) return miniHost
  const host = document.createElement('div')
  host.style.cssText = 'position:absolute;left:-10000px;top:0;width:640px'
  document.body.appendChild(host)
  miniHost = host
  return host
}

/**
 * 1 小節（数小節）の XML を描いて SVG の HTML 文字列を返す。
 *
 * OSMD インスタンスを 1 つ使い回すので **必ず直列化**する
 * （並行に load() を投げると全部が最後に読んだ譜面の SVG になる）。結果は文字列でキャッシュ。
 */
export function renderMini(key: string, xml: string): Promise<string> {
  const cached = miniCache.get(key)
  if (cached !== undefined) return Promise.resolve(cached)
  const task = async (): Promise<string> => {
    const again = miniCache.get(key)
    if (again !== undefined) return again
    const host = ensureMiniHost()
    if (!miniOsmd) miniOsmd = newOsmd(host)
    try {
      await miniOsmd.load(xml)
      miniOsmd.render()
      fitSvg(miniOsmd, host)
      const html = host.innerHTML
      miniCache.set(key, html)
      return html
    } catch {
      const html = '<p class="loading">描画できませんでした</p>'
      miniCache.set(key, html)
      return html
    }
  }
  const next = miniChain.then(task, task)
  miniChain = next.catch(() => undefined)
  return next
}

export function clearMiniCache(): void {
  miniCache.clear()
}

/**
 * 「現状」と「提案後」を同じ縮尺にする。
 * 五線 1 段 = 4 OSMD unit = viewBox 上で 40（SVG の高さは余白を含むので使えない）。
 */
export function syncPairScale(container: HTMLElement): void {
  const els = Array.from(container.querySelectorAll<HTMLElement>('[data-mini-pair]'))
  const svgs = els.map((el) => el.querySelector('svg')).filter((s): s is SVGSVGElement => !!s)
  if (svgs.length < 2) return
  const widths = svgs.map((s) => s.viewBox?.baseVal?.width ?? 0)
  if (widths.some((w) => !(w > 0))) return
  const availW = Math.max(...els.map((el) => el.clientWidth))
  if (!(availW > 0)) return
  let scale = availW / Math.max(...widths)
  const STAFF_VB = 40
  const MAX_STAFF_PX = 56
  if (STAFF_VB * scale > MAX_STAFF_PX) scale = MAX_STAFF_PX / STAFF_VB
  if (!(scale > 0) || !Number.isFinite(scale)) return
  svgs.forEach((svg, i) => {
    svg.style.setProperty('--mw', `${Math.max(1, widths[i] * scale)}px`)
  })
}
