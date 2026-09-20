import type {
  DecisionAction,
  DecisionResponse,
  ExportFileName,
  ExportFileResponse,
  ExportResponse,
  FreezeResponse,
  Phase,
  PreviewResponse,
  ReproposeStartResponse,
  ReproposeStatusResponse,
  RunInfo,
  StateResponse,
  SystemResponse,
} from './shared/api'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly body: unknown,
  ) {
    super(message)
  }
}

async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init)
  const text = await res.text()
  let body: unknown = null
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    body = text
  }
  if (!res.ok) {
    const message =
      body && typeof body === 'object' && 'error' in body
        ? String((body as { error: unknown }).error)
        : `${res.status} ${res.statusText}`
    throw new ApiError(message, res.status, body)
  }
  return body as T
}

export function fetchRuns(): Promise<{ runs: RunInfo[] }> {
  return getJson('/api/runs')
}

export function fetchState(run: string, phase: Phase): Promise<StateResponse> {
  return getJson(`/api/state?run=${encodeURIComponent(run)}&phase=${phase}`)
}

export function fetchSystem(
  run: string,
  phase: Phase,
  sheet: number,
  system: number,
): Promise<SystemResponse> {
  return getJson(
    `/api/system?run=${encodeURIComponent(run)}&phase=${phase}&sheet=${sheet}&system=${system}`,
  )
}

export function fetchPreview(run: string, phase: Phase, mark: string): Promise<PreviewResponse> {
  return getJson(
    `/api/preview?run=${encodeURIComponent(run)}&phase=${phase}&mark=${encodeURIComponent(mark)}`,
  )
}

export function postDecision(
  run: string,
  phase: Phase,
  mark: string,
  action: DecisionAction,
  note?: string,
): Promise<DecisionResponse> {
  return getJson('/api/decisions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run, phase, mark, action, note }),
  })
}

export function postFreeze(run: string): Promise<FreezeResponse> {
  return getJson('/api/freeze', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run }),
  })
}

export function postRepropose(
  run: string,
  phase: Phase,
  mark: string,
  hint: string,
): Promise<ReproposeStartResponse> {
  return getJson('/api/repropose', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run, phase, mark, hint }),
  })
}

export function fetchReproposeStatus(run: string, jobId: string): Promise<ReproposeStatusResponse> {
  return getJson(
    `/api/repropose/status?run=${encodeURIComponent(run)}&job=${encodeURIComponent(jobId)}`,
  )
}

export function postExport(run: string): Promise<ExportResponse> {
  return getJson('/api/export', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ run }),
  })
}

export function fetchExportFile(run: string, name: ExportFileName): Promise<ExportFileResponse> {
  return getJson(`/api/export/file?run=${encodeURIComponent(run)}&name=${encodeURIComponent(name)}`)
}
