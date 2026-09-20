import type { CellContent, CellEvent } from './shared/api'

/**
 * CellContent（イベント列）を等幅テキストにする。
 * 表記は `bin/review/evtext.py` の `format_event` と同じ:
 * `v<voice> @<onset> <pitches> <type>[.<dots>] [<actual>:<normal>] [grace] [tie=…] [dur=…]`
 */

const TYPE_DUR: Record<string, [number, number]> = {
  '1024th': [1, 256],
  '512th': [1, 128],
  '256th': [1, 64],
  '128th': [1, 32],
  '64th': [1, 16],
  '32nd': [1, 8],
  '16th': [1, 4],
  eighth: [1, 2],
  quarter: [1, 1],
  half: [2, 1],
  whole: [4, 1],
  breve: [8, 1],
  long: [16, 1],
  maxima: [32, 1],
}

type Frac = [number, number]

function gcd(a: number, b: number): number {
  return b === 0 ? Math.abs(a) : gcd(b, a % b)
}

function norm([n, d]: Frac): Frac {
  if (d === 0) return [0, 1]
  const g = gcd(n, d) || 1
  const sign = d < 0 ? -1 : 1
  return [(sign * n) / g, (sign * d) / g]
}

export function parseFrac(raw: string | number | undefined | null): Frac {
  if (raw === undefined || raw === null) return [0, 1]
  const text = String(raw).trim()
  const slash = text.indexOf('/')
  if (slash < 0) return norm([Number(text) || 0, 1])
  return norm([Number(text.slice(0, slash)) || 0, Number(text.slice(slash + 1)) || 1])
}

function mul(a: Frac, b: Frac): Frac {
  return norm([a[0] * b[0], a[1] * b[1]])
}

function fracEq(a: Frac, b: Frac): boolean {
  return a[0] === b[0] && a[1] === b[1]
}

function fracValue(a: Frac): number {
  return a[0] / a[1]
}

function dotsFactor(dots: number): Frac {
  // 1 + 1/2 + 1/4 ... = (2^(d+1) - 1) / 2^d
  const den = 2 ** dots
  return norm([2 * den - 1, den])
}

function durationFromType(ev: CellEvent): Frac | null {
  if (!ev.type) return null
  const base = TYPE_DUR[ev.type.toLowerCase()]
  if (!base) return null
  let dur = mul(base, dotsFactor(ev.dots ?? 0))
  if (ev.tuplet) {
    const [actual, normal] = ev.tuplet.split(':')
    const a = Number(actual)
    const n = Number(normal)
    if (!a || !n) return null
    dur = mul(dur, [n, a])
  }
  return dur
}

function formatPitches(pitches: string[]): string {
  return pitches.length ? pitches.join('+') : 'R'
}

function formatType(ev: CellEvent): string {
  if (ev.measureRest) return 'measure-rest'
  if (!ev.type) return '-'
  return ev.type + '.'.repeat(ev.dots ?? 0)
}

function formatTie(ev: CellEvent): string | null {
  const tie = ev.tie
  if (!tie || Object.keys(tie).length === 0) return null
  const pitches = ev.pitches ?? []
  const first = pitches[0]
  const uniform =
    pitches.length > 0 &&
    first !== undefined &&
    tie[first] !== undefined &&
    pitches.every((p) => tie[p] === tie[first]) &&
    Object.keys(tie).every((p) => pitches.includes(p))
  if (uniform) return `tie=${tie[first]}`
  return Object.entries(tie)
    .map(([p, k]) => `tie(${p})=${k}`)
    .join(',')
}

export function formatEvent(voice: string, ev: CellEvent): string {
  const tokens = [`v${voice}`, `@${ev.onset}`, formatPitches(ev.pitches ?? []), formatType(ev)]
  if (ev.tuplet) tokens.push(ev.tuplet)
  if (ev.tupletNormal) tokens.push(`tupnorm=${ev.tupletNormal}`)
  if (ev.grace) tokens.push('grace')
  const tie = formatTie(ev)
  if (tie) tokens.push(tie)
  const derived = ev.measureRest ? null : durationFromType(ev)
  const actual = parseFrac(ev.dur)
  if (derived === null || !fracEq(derived, actual)) tokens.push(`dur=${ev.dur}`)
  if (ev.hidden) tokens.push('hidden')
  return tokens.join(' ')
}

function voiceSortKey(v: string): [number, string] {
  const n = Number(v)
  return Number.isFinite(n) ? [n, v] : [Number.POSITIVE_INFINITY, v]
}

export type EventLine = { key: string; text: string }

/** CellContent -> 行の配列（声部順 → onset 昇順）。 */
export function contentLines(content: CellContent | null | undefined): EventLine[] {
  if (!content) return []
  const out: EventLine[] = []
  const voices = Object.keys(content.voices ?? {}).sort((a, b) => {
    const ka = voiceSortKey(a)
    const kb = voiceSortKey(b)
    return ka[0] - kb[0] || (ka[1] < kb[1] ? -1 : ka[1] > kb[1] ? 1 : 0)
  })
  for (const v of voices) {
    const events = [...(content.voices[v] ?? [])].sort(
      (a, b) => fracValue(parseFrac(a.onset)) - fracValue(parseFrac(b.onset)),
    )
    for (const ev of events) out.push({ key: `${v}@${ev.onset}`, text: formatEvent(v, ev) })
  }
  return out
}

/** 小節頭の有効状態（拍子・調号・音部記号）の 1 行表示。 */
export function attributesLine(content: CellContent | null | undefined): string {
  if (!content) return ''
  const a = content.attributes ?? { time: null, timeSymbol: null, key: null, clef: null }
  const bits: string[] = []
  if (a.time) bits.push(`time=${a.time}${a.timeSymbol ? `(${a.timeSymbol})` : ''}`)
  if (a.key !== null && a.key !== undefined) bits.push(`key=${a.key}`)
  if (a.clef) bits.push(`clef=${a.clef}`)
  for (const m of content.midAttributes ?? []) {
    if (m.clef) bits.push(`@${m.onset}:clef=${m.clef}`)
  }
  return bits.length ? `# ${bits.join(' ')}` : ''
}

/**
 * 「現状」と「提案」の行を並べ、相手にない/違う行に印を付ける。
 * 突き合わせは `(voice, onset)` のキー。
 */
export function diffLines(
  current: CellContent | null | undefined,
  proposal: CellContent | null | undefined,
): {
  current: (EventLine & { changed: boolean })[]
  proposal: (EventLine & { changed: boolean })[]
} {
  const a = contentLines(current)
  const b = contentLines(proposal)
  const aByKey = new Map(a.map((l) => [l.key, l.text]))
  const bByKey = new Map(b.map((l) => [l.key, l.text]))
  return {
    current: a.map((l) => ({ ...l, changed: bByKey.get(l.key) !== l.text })),
    proposal: b.map((l) => ({ ...l, changed: aByKey.get(l.key) !== l.text })),
  }
}
