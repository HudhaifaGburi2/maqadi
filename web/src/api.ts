export type Status = 'needed' | 'bought' | 'unavailable' | 'removed'
export interface Item {
  id: string
  name: string
  label: string
  section: string
  status: Status
  urgent: boolean
  uncertain: boolean
}
export interface Duplicate extends Item { extra: string }
export interface Settings {
  group_minutes: number
  daily_hour: number | null
  quiet_start: number | null
  quiet_end: number | null
  urgent_ignores_quiet: boolean
  show_names: boolean
  tell_bought: boolean
}
export interface State {
  me: number
  family: { id: number; name: string; role: string }[]
  items: Item[]
  sections: Record<string, string>
  settings: Settings
}

interface TelegramApp {
  initData: string
  ready(): void
  expand(): void
  HapticFeedback?: { impactOccurred(style: string): void }
}
export let telegram: TelegramApp | undefined

export class ApiError extends Error {
  constructor(public status: number) {
    super(String(status))
  }
}

/** Telegram adds launch details to the address. Only then is its script needed. */
export async function connectTelegram(): Promise<void> {
  if (!location.hash.includes('tgWebAppData')) return
  await new Promise<void>((done) => {
    const script = document.createElement('script')
    script.src = 'https://telegram.org/js/telegram-web-app.js'
    script.onload = script.onerror = () => done()
    document.head.append(script)
  })
  const app = (window as { Telegram?: { WebApp?: TelegramApp } }).Telegram?.WebApp
  if (app?.initData) {
    telegram = app
    app.ready()
    app.expand()
  }
}

export async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { 'X-Maqadi': '1' }
  if (telegram) headers.Authorization = `tma ${telegram.initData}`
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const reply = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!reply.ok) throw new ApiError(reply.status)
  return reply.json()
}
