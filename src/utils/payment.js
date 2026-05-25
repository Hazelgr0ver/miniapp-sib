import { api } from './api'

const PAYMENT_API_BASE_URL = import.meta.env.VITE_PAYMENT_API_URL || ''
const PAYMENT_TIMEOUT_MS = Number(import.meta.env.VITE_PAYMENT_API_TIMEOUT_MS || 15000)
const LAST_PAYMENT_ORDER_ID_KEY = 'last_payment_order_id'

const paymentLinksByPlan = {
  1: import.meta.env.VITE_HELEKET_LINK_PLAN_1 || '',
  2: import.meta.env.VITE_HELEKET_LINK_PLAN_2 || '',
  3: import.meta.env.VITE_HELEKET_LINK_PLAN_3 || '',
  4: import.meta.env.VITE_HELEKET_LINK_PLAN_4 || '',
  5: import.meta.env.VITE_HELEKET_LINK_PLAN_5 || '',
  6: import.meta.env.VITE_HELEKET_LINK_PLAN_6 || '',
  7: import.meta.env.VITE_HELEKET_LINK_PLAN_7 || '',
}

const fallbackLink = import.meta.env.VITE_HELEKET_FALLBACK_LINK || ''

export function getPaymentLink(planId) {
  const numericPlanId = Number(planId)
  return paymentLinksByPlan[numericPlanId] || fallbackLink || ''
}

export function openExternalPaymentLink(url) {
  if (!url) return false

  if (window.Telegram?.WebApp?.openLink) {
    window.Telegram.WebApp.openLink(url)
    return true
  }

  window.open(url, '_blank', 'noopener,noreferrer')
  return true
}

function getAuthHeaders() {
  const token = localStorage.getItem('token')
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`
  return headers
}

async function paymentRequest(method, path, body = null) {
  if (!PAYMENT_API_BASE_URL) {
    if (method === 'GET') return api.get(path)
    return api.post(path, body)
  }

  const controller = new AbortController()
  const timerId = setTimeout(() => controller.abort(), PAYMENT_TIMEOUT_MS)

  let res
  try {
    res = await fetch(`${PAYMENT_API_BASE_URL}${path}`, {
      method,
      headers: getAuthHeaders(),
      body: body != null ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    })
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new Error('Сервер оплаты не отвечает (таймаут)')
    }
    throw err
  } finally {
    clearTimeout(timerId)
  }

  const data = await res.json().catch(() => ({ detail: res.statusText }))
  if (!res.ok) {
    const message = data?.detail ?? 'Ошибка платежного запроса'
    throw new Error(typeof message === 'string' ? message : JSON.stringify(message))
  }

  return data
}

export function rememberLastPaymentOrderId(orderId) {
  if (!orderId) return
  localStorage.setItem(LAST_PAYMENT_ORDER_ID_KEY, String(orderId))
}

export function getLastPaymentOrderId() {
  return localStorage.getItem(LAST_PAYMENT_ORDER_ID_KEY) || ''
}

export function clearLastPaymentOrderId() {
  localStorage.removeItem(LAST_PAYMENT_ORDER_ID_KEY)
}

export async function createHeleketInvoice(planId, amount = null, accountsCount = null) {
  const body = { plan_id: Number(planId) }
  if (amount !== null && amount !== undefined) body.amount = String(amount)
  if (accountsCount !== null && accountsCount !== undefined) body.accounts_count = Number(accountsCount)
  return paymentRequest('POST', '/api/payments/invoice', body)
}

export async function getHeleketInvoiceStatus(orderId) {
  if (!orderId) throw new Error('order_id не указан')
  return paymentRequest('GET', `/api/payments/invoice/${encodeURIComponent(orderId)}`)
}

export async function getLatestHeleketInvoiceStatus() {
  return paymentRequest('GET', '/api/payments/invoice/latest')
}