import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { subscriptionPlans } from '../data/mockData'
import {
  createHeleketInvoice,
  getHeleketInvoiceStatus,
  getLastPaymentOrderId,
  openExternalPaymentLink,
  clearLastPaymentOrderId,
  rememberLastPaymentOrderId,
} from '../utils/payment'

const PAID_STATUSES = new Set(['paid', 'success', 'completed'])
const FAILED_STATUSES = new Set(['failed', 'cancelled', 'expired'])

function normalizeStatus(status) {
  return String(status || '').toLowerCase().trim()
}

const Payment = () => {
  const navigate = useNavigate()
  const { planId } = useParams()
  const [searchParams] = useSearchParams()
  const [isCreatingInvoice, setIsCreatingInvoice] = useState(false)
  const [isCheckingStatus, setIsCheckingStatus] = useState(false)
  const [orderId, setOrderId] = useState(() => getLastPaymentOrderId())
  const [invoiceStatus, setInvoiceStatus] = useState('')
  const [statusError, setStatusError] = useState('')
  const [autoPolling, setAutoPolling] = useState(false)

  const selectedPlan = useMemo(() => {
    if (String(planId) === 'custom') {
      const accounts = searchParams.get('accounts')
      const price = searchParams.get('price')
      if (accounts && price) {
        return { id: 'custom', accounts: `${accounts} аккаунтов`, price: `$${price}/мес.` }
      }
      return null
    }
    return subscriptionPlans.find((plan) => String(plan.id) === String(planId))
  }, [planId, searchParams])

  const effectivePlanId = planId === 'custom'
    ? (searchParams.get('planId') || '1')
    : planId

  const handlePayClick = async () => {
    if (isCreatingInvoice) return

    try {
      setIsCreatingInvoice(true)
      const customAmount = planId === 'custom' ? searchParams.get('price') : null
      const accountsCount = planId === 'custom' ? searchParams.get('accounts') : null
      const invoice = await createHeleketInvoice(effectivePlanId, customAmount, accountsCount)
      if (!invoice?.payment_url) {
        window.alert('Ссылка на оплату не получена от сервера.')
        return
      }
      if (invoice?.order_id) {
        rememberLastPaymentOrderId(invoice.order_id)
        setOrderId(invoice.order_id)
        setInvoiceStatus('created')
        setStatusError('')
      }
      openExternalPaymentLink(invoice.payment_url)
    } catch (err) {
      const message = err?.message || 'Не удалось создать счёт на оплату.'
      window.alert(message)
    } finally {
      setIsCreatingInvoice(false)
    }
  }

  const handleCheckStatus = async () => {
    if (!orderId || isCheckingStatus) return

    try {
      setIsCheckingStatus(true)
      setStatusError('')

      const invoice = await getHeleketInvoiceStatus(orderId)
      const normalizedStatus = normalizeStatus(invoice?.status)
      setInvoiceStatus(normalizedStatus)

      if (PAID_STATUSES.has(normalizedStatus)) {
        clearLastPaymentOrderId()
      }
    } catch (err) {
      setStatusError(err?.message || 'Не удалось получить статус оплаты')
    } finally {
      setIsCheckingStatus(false)
    }
  }

  useEffect(() => {
    if (!orderId) return undefined
    if (PAID_STATUSES.has(invoiceStatus) || FAILED_STATUSES.has(invoiceStatus)) return undefined

    let active = true
    setAutoPolling(true)

    const poll = async () => {
      try {
        const invoice = await getHeleketInvoiceStatus(orderId)
        if (!active) return
        const normalizedStatus = normalizeStatus(invoice?.status)
        setInvoiceStatus(normalizedStatus)
        setStatusError('')

        if (PAID_STATUSES.has(normalizedStatus)) {
          clearLastPaymentOrderId()
          setAutoPolling(false)
          return
        }

        if (!FAILED_STATUSES.has(normalizedStatus)) {
          setTimeout(poll, 5000)
          return
        }

        setAutoPolling(false)
      } catch (err) {
        if (!active) return
        setStatusError(err?.message || 'Не удалось получить статус оплаты')
        setAutoPolling(false)
      }
    }

    poll()

    return () => {
      active = false
      setAutoPolling(false)
    }
  }, [orderId, invoiceStatus])

  if (!selectedPlan) {
    return (
      <div className="w-full bg-zinc-900 text-white rounded-2xl border border-zinc-700/50 p-4 md:p-8">
        <h1 className="text-xl md:text-2xl font-bold font-pragmatica">Тариф не найден</h1>
        <p className="mt-2 text-sm md:text-base text-zinc-300">Выберите тариф на странице подписки.</p>
        <button
          onClick={() => navigate('/subscription')}
          className="mt-5 px-4 h-10 rounded-xl bg-violet-500/50 hover:bg-violet-500/70 transition-colors"
        >
          Вернуться к тарифам
        </button>
      </div>
    )
  }

  return (
    <div className="w-full bg-zinc-900 text-white rounded-2xl border border-zinc-700/50 p-4 md:p-8">
      <h1 className="text-xl md:text-2xl font-bold font-pragmatica">Оплата подписки</h1>

      <div className="mt-6 p-4 rounded-xl bg-zinc-800/70 border border-zinc-700/70">
        <p className="text-sm md:text-base text-zinc-300">Выбранный тариф</p>
        <p className="mt-1 text-lg md:text-2xl font-bold font-pragmatica">{selectedPlan.accounts}</p>
        <p className="mt-1 text-base md:text-xl font-bold font-pragmatica text-emerald-300">{selectedPlan.price}</p>
      </div>

      <div className="mt-4 p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-amber-200 text-xs md:text-sm">
        При нажатии создадим персональный инвойс через сервер и перенаправим на Heleket.
      </div>

      <div className="mt-2 text-[11px] md:text-xs text-zinc-400">
        Важно: простое закрытие страницы оплаты в Heleket не всегда сразу меняет статус на failed.
        Обычно статус остается created до webhook-события или истечения счета.
      </div>

      {!!orderId && (
        <div className="mt-4 p-3 rounded-xl border border-zinc-600/60 bg-zinc-800/70 text-zinc-200 text-xs md:text-sm">
          <div className="text-zinc-300">Текущий order_id</div>
          <div className="mt-1 break-all font-mono">{orderId}</div>
          {!!invoiceStatus && (
            <div className="mt-2">
              Статус: <span className="font-semibold">{invoiceStatus}</span>
            </div>
          )}

          {PAID_STATUSES.has(invoiceStatus) && (
            <div className="mt-2 text-emerald-300">Оплата подтверждена.</div>
          )}

          {FAILED_STATUSES.has(invoiceStatus) && (
            <div className="mt-2 text-red-300">Оплата не прошла или была отменена.</div>
          )}

          {!!statusError && <div className="mt-2 text-red-300">{statusError}</div>}

          {autoPolling && !PAID_STATUSES.has(invoiceStatus) && !FAILED_STATUSES.has(invoiceStatus) && (
            <div className="mt-2 text-amber-300">Автопроверка статуса каждые 5 секунд...</div>
          )}
        </div>
      )}

      <div className="mt-6 flex flex-col gap-3">
        <button
          onClick={handlePayClick}
          disabled={isCreatingInvoice}
          className="w-full h-12 rounded-xl bg-violet-500/50 hover:bg-violet-500/70 active:scale-95 transition-all text-sm font-semibold"
        >
          {isCreatingInvoice ? 'Создаём счёт...' : 'Перейти к оплате'}
        </button>
        <button
          onClick={handleCheckStatus}
          disabled={!orderId || isCheckingStatus}
          className="w-full h-12 rounded-xl bg-emerald-500/40 hover:bg-emerald-500/60 disabled:opacity-40 active:scale-95 transition-all text-sm font-semibold"
        >
          {isCheckingStatus ? 'Проверяем...' : 'Проверить статус'}
        </button>
        <button
          onClick={() => navigate('/subscription')}
          className="w-full h-10 rounded-xl bg-zinc-700/70 hover:bg-zinc-600/70 active:scale-95 transition-all text-sm text-zinc-300"
        >
          Назад
        </button>
      </div>
    </div>
  )
}

export default Payment