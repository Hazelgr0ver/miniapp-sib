import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  clearLastPaymentOrderId,
  getHeleketInvoiceStatus,
  getLatestHeleketInvoiceStatus,
  getLastPaymentOrderId,
} from '../utils/payment'

const PAID_STATUSES = new Set(['paid', 'success', 'completed'])
const FAILED_STATUSES = new Set(['failed', 'cancelled', 'expired'])

function normalizeStatus(status) {
  return String(status || '').toLowerCase().trim()
}

function formatStatus(status) {
  if (!status) return 'unknown'
  return status
}

const SuccessfulPayment = () => {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [invoice, setInvoice] = useState(null)
  const [resolvedOrderId, setResolvedOrderId] = useState('')

  const orderId = useMemo(() => {
    return searchParams.get('order_id') || getLastPaymentOrderId() || ''
  }, [searchParams])

  useEffect(() => {
    let active = true
    let timerId = null
    let currentOrderId = orderId

    setResolvedOrderId(orderId || '')

    const loadStatus = async () => {
      try {
        if (!active) return
        setLoading(true)

        let data
        if (currentOrderId) {
          data = await getHeleketInvoiceStatus(currentOrderId)
        } else {
          data = await getLatestHeleketInvoiceStatus()
          currentOrderId = String(data?.order_id || '')
          if (!currentOrderId) {
            throw new Error('Не найден номер заказа. Вернитесь в раздел подписки и создайте платеж заново.')
          }
        }

        if (!active) return

        setInvoice(data)
        setResolvedOrderId(String(data?.order_id || currentOrderId || ''))
        const status = normalizeStatus(data?.status)
        setError('')

        if (PAID_STATUSES.has(status) || FAILED_STATUSES.has(status)) {
          setLoading(false)
          if (PAID_STATUSES.has(status)) {
            clearLastPaymentOrderId()
          }
          return
        }

        timerId = setTimeout(loadStatus, 5000)
      } catch (err) {
        if (!active) return
        setLoading(false)
        setError(err?.message || 'Не удалось получить статус оплаты')
      }
    }

    loadStatus()

    return () => {
      active = false
      if (timerId) clearTimeout(timerId)
    }
  }, [orderId])

  const status = normalizeStatus(invoice?.status)
  const isPaid = PAID_STATUSES.has(status)
  const isFailed = FAILED_STATUSES.has(status)

  return (
    <div className="w-full bg-zinc-900 text-white rounded-2xl border border-zinc-700/50 p-4 md:p-8">
      <h1 className="text-xl md:text-2xl font-bold font-pragmatica">Проверка оплаты</h1>

      <div className="mt-4 p-4 rounded-xl bg-zinc-800/70 border border-zinc-700/70 text-sm md:text-base">
        <p className="text-zinc-300">Order ID</p>
        <p className="font-mono break-all mt-1">{resolvedOrderId || '—'}</p>
      </div>

      {loading && (
        <div className="mt-4 p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-amber-200 text-sm">
          Ожидаем подтверждение оплаты от Heleket...
        </div>
      )}

      {!loading && isPaid && (
        <div className="mt-4 p-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 text-emerald-200 text-sm">
          Оплата подтверждена. Статус: {formatStatus(status)}.
        </div>
      )}

      {!loading && isFailed && (
        <div className="mt-4 p-3 rounded-xl border border-red-500/40 bg-red-500/10 text-red-200 text-sm">
          Оплата не завершена. Статус: {formatStatus(status)}.
        </div>
      )}

      {!loading && !isPaid && !isFailed && !error && (
        <div className="mt-4 p-3 rounded-xl border border-zinc-600/60 bg-zinc-800/70 text-zinc-200 text-sm">
          Текущий статус: {formatStatus(status || 'unknown')}. Обновите страницу через несколько секунд.
        </div>
      )}

      {!!error && (
        <div className="mt-4 p-3 rounded-xl border border-red-500/40 bg-red-500/10 text-red-200 text-sm">
          {error}
        </div>
      )}

      <div className="mt-6 flex gap-3">
        <button
          onClick={() => navigate('/subscription')}
          className="px-4 h-10 rounded-xl bg-zinc-700/70 hover:bg-zinc-600/70 transition-colors"
        >
          К тарифам
        </button>
        <button
          onClick={() => navigate('/')}
          className="px-4 h-10 rounded-xl bg-violet-500/50 hover:bg-violet-500/70 transition-colors"
        >
          На главную
        </button>
      </div>
    </div>
  )
}

export default SuccessfulPayment
