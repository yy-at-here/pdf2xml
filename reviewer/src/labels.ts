import type { MarkInfo, MarkState, PartInfo, ReproposeStage } from './shared/api'

export const STATE_LABEL: Record<MarkState, string> = {
  pending: '未決',
  approved: '承認済み',
  rejected: '拒否',
  manual: '要手修正',
}

export const SOURCE_LABEL: Record<string, string> = {
  rule: '機械チェック',
  ai: 'AI',
  'ai+rule': 'AI + 機械チェック',
  hint: 'ヒント再提案',
  truth: '正解データ',
}

export const REPROPOSE_STAGE_LABEL: Record<ReproposeStage, string> = {
  queued: '順番待ち',
  start: '準備中',
  calling: 'AI に問い合わせ中',
  parsed: '結果を解析中',
  done: '完了',
}

export function confidenceBand(conf: number | null): 'high' | 'medium' | 'low' | 'none' {
  if (conf === null || conf === undefined) return 'none'
  if (conf >= 0.8) return 'high'
  if (conf >= 0.5) return 'medium'
  return 'low'
}

export function confidenceLabel(conf: number | null): string {
  const band = confidenceBand(conf)
  if (band === 'none') return '確信度 —'
  const name = band === 'high' ? '高' : band === 'medium' ? '中' : '低'
  return `確信度 ${name}（${conf?.toFixed(2)}）`
}

export function partLabel(parts: PartInfo[], id: string): string {
  return parts.find((p) => p.id === id)?.short ?? id
}

export function scopeLabel(mark: MarkInfo, parts: PartInfo[]): string {
  const range = mark.from === mark.to ? `m.${mark.from}` : `m.${mark.from}–${mark.to}`
  if (mark.isStack) return `${range} 全パート`
  return `${range} · ${mark.parts.map((p) => partLabel(parts, p)).join(', ')}`
}

export function markTitle(mark: MarkInfo, parts: PartInfo[]): string {
  return `${scopeLabel(mark, parts)} — ${mark.category}`
}

/** マークが掛かるセルのキー（`P3:7`）。 */
export function markCellKeys(mark: MarkInfo): string[] {
  const out: string[] = []
  for (const part of mark.parts) {
    for (let idx = mark.from; idx <= mark.to; idx += 1) out.push(`${part}:${idx}`)
  }
  return out
}
