/**
 * Lightweight fetch wrapper с авто-рефрешем access token при 401.
 */
const BASE_URL   = import.meta.env.VITE_API_URL ?? ''
const TIMEOUT_MS = 8000

let _isRefreshing    = false
let _refreshPromise  = null

async function _tryRefresh() {
  if (_isRefreshing) return _refreshPromise

  const refreshToken = localStorage.getItem('refresh_token')
  if (!refreshToken) return false

  _isRefreshing   = true
  _refreshPromise = fetch(`${BASE_URL}/auth/refresh`, {
    method:  'POST',
    headers: { 'Content-Type': 'application/json' },
    body:    JSON.stringify({ refresh_token: refreshToken }),
  })
    .then(async res => {
      if (!res.ok) return false
      const data = await res.json()
      localStorage.setItem('token',         data.access_token)
      localStorage.setItem('refresh_token', data.refresh_token)
      return true
    })
    .catch(() => false)
    .finally(() => {
      _isRefreshing   = false
      _refreshPromise = null
    })

  return _refreshPromise
}

function _clearSession() {
  localStorage.removeItem('token')
  localStorage.removeItem('refresh_token')
  localStorage.removeItem('user')
  window.location.href = '/'
}

async function request(method, path, body = null, _retry = false) {
  const token   = localStorage.getItem('token')
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers['Authorization'] = `Bearer ${token}`

  const controller = new AbortController()
  const timerId    = setTimeout(() => controller.abort(), TIMEOUT_MS)

  let res
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body:   body != null ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    })
  } catch (err) {
    if (err.name === 'AbortError') throw new Error('Сервер не отвечает (таймаут)')
    throw err
  } finally {
    clearTimeout(timerId)
  }

  if (res.status === 204) return null

  const data = await res.json().catch(() => ({ detail: res.statusText }))

  if (res.status === 401 && !_retry) {
    const refreshed = await _tryRefresh()
    if (refreshed) {
      return request(method, path, body, true)
    }
    _clearSession()
    throw new Error('Сессия истекла, войдите снова')
  }

  if (!res.ok) {
    const message = data?.detail ?? 'Ошибка запроса'
    throw new Error(typeof message === 'string' ? message : JSON.stringify(message))
  }

  return data
}

/** Poll an endpoint every `intervalMs` ms, call `onData(data)` each tick. */
export function poll(path, onData, intervalMs = 10000) {
  let active = true
  const tick = () =>
    request('GET', path)
      .then(onData)
      .catch(() => {})
      .finally(() => { if (active) setTimeout(tick, intervalMs) })
  tick()
  return () => { active = false }
}

export const api = {
  get:    (path)        => request('GET',    path),
  post:   (path, body)  => request('POST',   path, body),
  put:    (path, body)  => request('PUT',    path, body),
  delete: (path)        => request('DELETE', path),
}
