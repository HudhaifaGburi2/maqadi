import { reactive } from 'vue'
import { ApiError, call, type Item, type State, type Status } from './api'

/** Ticks waiting to be sent. Only the latest one per item matters. */
type Pending = Record<string, Status>
const STATE = 'maqadi.state'
const PENDING = 'maqadi.pending'

function read<T>(key: string, fallback: T): T {
  try {
    return JSON.parse(localStorage.getItem(key) ?? '') as T
  } catch {
    return fallback
  }
}
function write(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* Storage can be unavailable; the list still works while the screen is open. */
  }
}

export const store = reactive({
  state: read<State | null>(STATE, null),
  pending: read<Pending>(PENDING, {}),
  online: true,
  signedOut: false,
  noFamily: false,
})

export function forget() {
  store.state = null
  store.pending = {}
  try {
    localStorage.removeItem(STATE)
    localStorage.removeItem(PENDING)
  } catch {
    /* nothing was stored */
  }
}

function failed(error: unknown) {
  if (error instanceof ApiError && error.status === 401) {
    forget()
    store.signedOut = true
  } else if (error instanceof ApiError && error.status === 403) {
    forget()
    store.noFamily = true
  } else if (!(error instanceof ApiError) || error.status >= 500) {
    store.online = false
  }
}

let running: Promise<void> | null = null

/** Sends waiting ticks first, then loads the list, so nothing ticked here is undone. */
export function sync(): Promise<void> {
  running ??= (async () => {
    try {
      for (const [id, status] of Object.entries(store.pending)) {
        try {
          await call('PATCH', `/items/${id}`, { status })
        } catch (error) {
          // Someone deleted the item meanwhile: drop the tick. Otherwise keep it for later.
          if (!(error instanceof ApiError && error.status === 404)) throw error
        }
        if (store.pending[id] === status) delete store.pending[id]
        write(PENDING, store.pending)
      }
      const state = await call<State>('GET', '/state')
      for (const item of state.items) item.status = store.pending[item.id] ?? item.status
      store.state = state
      store.online = true
      store.signedOut = store.noFamily = false
      write(STATE, state)
    } catch (error) {
      failed(error)
    } finally {
      running = null
    }
  })()
  return running
}

export function mark(item: Item, status: Status) {
  item.status = status
  store.pending[item.id] = status
  write(PENDING, store.pending)
  write(STATE, store.state)
  void sync()
}
