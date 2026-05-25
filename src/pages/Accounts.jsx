import { useState, useEffect, useCallback, useRef } from 'react'
import { X, Trash2, Pencil, Upload } from 'lucide-react'
import { api } from '../utils/api'

const EMPTY_FORM = { account_type: 'slave', proxy_protocol: 'http', proxy_host: '', token: '' }
const EMPTY_SUBSCRIPTION_STATUS = { active: false, accounts_limit: 0, expires_at: null, days_left: 0 }
const ACCOUNT_TYPE_ORDER = ['slave', 'master']
const ACCOUNT_TYPE_META = {
  slave: {
    label: 'Слейв',
    badgeClass: 'bg-cyan-500/20 border-cyan-300/60 text-cyan-100',
    activeButtonClass: 'bg-cyan-500/25 border-cyan-300/70 text-cyan-100 shadow-[0_0_14px_rgba(34,211,238,0.22)]',
  },
  master: {
    label: 'Главный',
    badgeClass: 'bg-rose-500/20 border-rose-300/60 text-rose-100',
    activeButtonClass: 'bg-rose-500/25 border-rose-300/70 text-rose-100 shadow-[0_0_14px_rgba(251,113,133,0.22)]',
  },
}

const getAccountTypeMeta = (accountType) => ACCOUNT_TYPE_META[accountType] || ACCOUNT_TYPE_META.slave

const splitProxy = (proxy) => {
  if (!proxy || typeof proxy !== 'string') return { proxy_protocol: 'http', proxy_host: '' }
  const separator = proxy.indexOf('://')
  if (separator === -1) return { proxy_protocol: 'http', proxy_host: proxy }
  const proto = proxy.slice(0, separator)
  const host = proxy.slice(separator + 3)
  if (!['http', 'socks4', 'socks5'].includes(proto)) {
    return { proxy_protocol: 'http', proxy_host: host }
  }
  return { proxy_protocol: proto, proxy_host: host }
}

const parseCsv = (text) => {
  const lines = text.split(/\r?\n/).map((l) => l.trimEnd()).filter(Boolean)
  if (lines.length === 0) return []

  const skipSep = /^sep=/i.test(lines[0])
  const remaining = skipSep ? lines.slice(1) : lines

  const sep = remaining[0]?.includes('\t') ? '\t' : ','

  const isHeader = remaining.length > 0 && /uid/i.test(remaining[0].split(sep)[0].trim())
  const dataLines = isHeader ? remaining.slice(1) : remaining

  return dataLines.map((line, idx) => {
    const cols = line.split(sep).map((c) => c.trim())
    const uid = cols[0] || ''
    const secondCol = (cols[1] || '').toLowerCase()
    const isOldFormat = secondCol === 'slave' || secondCol === 'master'
    const proxy = isOldFormat ? (cols[2] || '') : (cols[1] || '')
    const error = uid ? null : 'Пустой UID'
    return { _row: idx + 1, uid, account_type: 'slave', proxy, error }
  })
}

const formatSubscriptionDate = (value) => {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

const Accounts = () => {
  const [accounts, setAccounts] = useState([])
  const [subscription, setSubscription] = useState(EMPTY_SUBSCRIPTION_STATUS)
  const [subscriptionLoaded, setSubscriptionLoaded] = useState(false)
  const [subscriptionExpanded, setSubscriptionExpanded] = useState(false)
  const [showModal, setShowModal] = useState(false)
  const [showCsvModal, setShowCsvModal] = useState(false)
  const [csvRows, setCsvRows] = useState([])
  const [csvImporting, setCsvImporting] = useState(false)
  const [csvProgress, setCsvProgress] = useState(null)
  const [csvPasteText, setCsvPasteText] = useState('')
  const csvFileRef = useRef(null)
  const [confirmDialog, setConfirmDialog] = useState({ open: false, message: '', onConfirm: null })
  const [form, setForm] = useState(EMPTY_FORM)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [deletingId, setDeletingId] = useState(null)
  const [editingAccountId, setEditingAccountId] = useState(null)

  const fetchAccounts = useCallback(async () => {
    try {
      const rows = await api.get('/api/accounts')
      setAccounts(rows)
    } catch {
      // не авторизован или сервер недоступен
    }
  }, [])

  const fetchSubscriptionStatus = useCallback(async () => {
    try {
      const data = await api.get('/api/payments/subscription/status')
      const parsedLimit = Number(data?.accounts_limit || 0)
      const parsedDaysLeft = Number(data?.days_left || 0)
      setSubscription({
        active: Boolean(data?.active),
        accounts_limit: Number.isFinite(parsedLimit) ? Math.max(0, parsedLimit) : 0,
        expires_at: data?.expires_at || null,
        days_left: Number.isFinite(parsedDaysLeft) ? Math.max(0, parsedDaysLeft) : 0,
      })
    } catch {
      setSubscription(EMPTY_SUBSCRIPTION_STATUS)
    } finally {
      setSubscriptionLoaded(true)
    }
  }, [])

  useEffect(() => {
    fetchAccounts()
    fetchSubscriptionStatus()
  }, [fetchAccounts, fetchSubscriptionStatus])

  const hasMasterAccount = accounts.some((account) => account.account_type === 'master')
  const slaveAccountsCount = accounts.filter((account) => account.account_type === 'slave').length
  const subscriptionActive = Boolean(subscription.active)
  const subscriptionLimit = Number(subscription.accounts_limit || 0)
  const slaveSlotsLeft = Math.max(0, subscriptionLimit - slaveAccountsCount)
  const canCreateSlave = !subscriptionLoaded || (subscriptionActive && slaveSlotsLeft > 0)
  const canCreateMaster = !hasMasterAccount
  const canOpenCreateModal = canCreateSlave || canCreateMaster

  const editingAccount = editingAccountId
    ? accounts.find((account) => String(account.id) === String(editingAccountId))
    : null
  const canSelectSlaveInForm = !subscriptionLoaded
    || Boolean(editingAccount && editingAccount.account_type === 'slave')
    || canCreateSlave

  const handleOpen = () => {
    if (!canOpenCreateModal) return
    setForm({ ...EMPTY_FORM, account_type: canCreateSlave ? 'slave' : 'master' })
    setEditingAccountId(null)
    setError('')
    setShowModal(true)
  }

  const handleOpenEdit = (account) => {
    const proxyData = splitProxy(account.proxy || '')
    setForm({
      account_type: account.account_type || 'slave',
      proxy_protocol: proxyData.proxy_protocol,
      proxy_host: proxyData.proxy_host,
      token: account.token || account.uid || '',
    })
    setEditingAccountId(account.id)
    setError('')
    setShowModal(true)
  }

  const handleClose = () => {
    setShowModal(false)
    setEditingAccountId(null)
    setError('')
  }

  const handleChange = (field, value) => {
    setForm((prev) => ({ ...prev, [field]: value }))
  }

  const handleDelete = (account) => {
    openConfirm(`Удалить аккаунт ${account.uid}?`, async () => {
      setDeletingId(account.id)
      try {
        await api.delete(`/api/accounts/${account.id}`)
        await fetchAccounts()
      } catch (err) {
        openConfirm(err.message ?? 'Ошибка удаления', null)
      } finally {
        setDeletingId(null)
      }
    })
  }

  const openConfirm = (message, onConfirm) => setConfirmDialog({ open: true, message, onConfirm })
  const closeConfirm = () => setConfirmDialog({ open: false, message: '', onConfirm: null })

  const handleDeleteAll = () => {
    if (accounts.length === 0) return
    openConfirm(`Удалить все ${accounts.length} аккаунтов? Это действие необратимо.`, async () => {
      for (const account of accounts) {
        try { await api.delete(`/api/accounts/${account.id}`) } catch { /* продолжаем */ }
      }
      await Promise.all([fetchAccounts(), fetchSubscriptionStatus()])
    })
  }

  const handleOpenCsvModal = () => {
    setCsvRows([])
    setCsvProgress(null)
    setCsvPasteText('')
    setShowCsvModal(true)
  }

  const handleCsvFile = (file) => {
    if (!file) return
    const reader = new FileReader()
    reader.onload = (e) => {
      const text = e.target.result
      setCsvPasteText(text)
      setCsvRows(parseCsv(text))
      setCsvProgress(null)
    }
    reader.readAsText(file, 'utf-8')
  }

  const handleCsvPasteChange = (text) => {
    setCsvPasteText(text)
    setCsvRows(text.trim() ? parseCsv(text) : [])
    setCsvProgress(null)
  }

  const handleCsvImport = async () => {
    const validRows = csvRows.filter((r) => !r.error)
    if (validRows.length === 0) return
    setCsvImporting(true)
    setCsvProgress({ done: 0, total: validRows.length, success: 0, failed: 0, errors: {} })

    for (let i = 0; i < validRows.length; i++) {
      const row = validRows[i]
      try {
        await api.post('/api/accounts', {
          uid: row.uid,
          account_type: row.account_type,
          proxy: row.proxy,
          token: row.uid,
        })
        setCsvProgress((p) => ({ ...p, done: p.done + 1, success: p.success + 1 }))
      } catch (err) {
        const msg = err?.message || 'Ошибка'
        setCsvProgress((p) => ({
          ...p,
          done: p.done + 1,
          failed: p.failed + 1,
          errors: { ...p.errors, [row._row]: msg },
        }))
      }
    }

    setCsvImporting(false)
    await Promise.all([fetchAccounts(), fetchSubscriptionStatus()])
  }

  const handleSave = async () => {
    if (!form.token.trim()) {
      setError('MEXC UUID обязателен')
      return
    }

    const currentAccount = editingAccountId
      ? accounts.find((account) => String(account.id) === String(editingAccountId))
      : null
    const requiresNewSlaveSlot = form.account_type === 'slave' && (!currentAccount || currentAccount.account_type !== 'slave')
    if (requiresNewSlaveSlot && subscriptionLoaded) {
      if (!subscriptionActive) {
        setError('Для добавления слейв-аккаунтов нужна активная подписка.')
        return
      }
      if (slaveAccountsCount >= subscriptionLimit) {
        setError(`Достигнут лимит слейв-аккаунтов по подписке: ${subscriptionLimit}`)
        return
      }
    }

    const hasAnotherMaster = accounts.some(
      (account) => account.account_type === 'master' && account.id !== editingAccountId,
    )
    if (form.account_type === 'master' && hasAnotherMaster) {
      setError('Главный аккаунт уже добавлен. Может быть только один.')
      return
    }

    setLoading(true)
    const proxyHost = form.proxy_host.trim()
    const proxy = proxyHost ? `${form.proxy_protocol}://${proxyHost}` : ''
    try {
      const payload = {
        uid: form.token.trim(),
        account_type: form.account_type,
        proxy,
        token: form.token.trim(),
      }

      if (editingAccountId) {
        await api.put(`/api/accounts/${editingAccountId}`, payload)
      } else {
        await api.post('/api/accounts', payload)
      }

      setShowModal(false)
      setEditingAccountId(null)
      setError('')
      await Promise.all([fetchAccounts(), fetchSubscriptionStatus()])
    } catch (err) {
      setError(err.message ?? 'Ошибка сохранения аккаунта')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="w-full bg-zinc-900">
      {/* Таблица аккаунтов */}
      <div className="w-full flex flex-col items-center gap-4">
        <button
          type="button"
          onClick={() => setSubscriptionExpanded((v) => !v)}
          className="w-full md:max-w-[1066px] rounded-xl border border-zinc-700/70 bg-zinc-800/40 px-4 py-3 flex items-center justify-between gap-3 text-left hover:bg-zinc-800/60 transition-colors"
        >
          <div className="flex items-center gap-3 min-w-0">
            <span className="text-white text-sm md:text-base font-bold font-pragmatica shrink-0">Подписка</span>
            <span
              className={`inline-flex items-center px-2.5 py-1 rounded-full border text-[10px] md:text-xs font-bold shrink-0 ${
                subscriptionActive
                  ? 'bg-emerald-500/20 border-emerald-300/60 text-emerald-200'
                  : 'bg-zinc-700 border-zinc-500 text-zinc-300'
              }`}
            >
              {!subscriptionLoaded ? '...' : subscriptionActive ? 'Активна' : 'Неактивна'}
            </span>
            {subscriptionLoaded && subscriptionActive && (
              <span className="text-zinc-400 text-xs truncate">{slaveAccountsCount}/{subscriptionLimit} аккаунтов</span>
            )}
          </div>
          <span className="text-zinc-500 text-xs shrink-0">{subscriptionExpanded ? '▲' : '▼'}</span>
        </button>

        {subscriptionExpanded && (
          <div className="w-full md:max-w-[1066px] rounded-xl border border-zinc-700/70 bg-zinc-800/40 px-4 py-3 -mt-2">
            {!subscriptionLoaded ? (
              <p className="text-xs md:text-sm text-zinc-400">Загружаем статус подписки...</p>
            ) : subscriptionActive ? (
              <div className="text-xs md:text-sm text-zinc-300 space-y-1">
                <p>Слейв-аккаунтов: <span className="text-white font-semibold">{slaveAccountsCount}/{subscriptionLimit}</span></p>
                <p>Свободных слотов: <span className="text-white font-semibold">{slaveSlotsLeft}</span></p>
                <p>Действует до: <span className="text-white font-semibold">{formatSubscriptionDate(subscription.expires_at)}</span></p>
              </div>
            ) : (
              <p className="text-xs md:text-sm text-amber-300">Для добавления слейв-аккаунтов нужна активная подписка.</p>
            )}
          </div>
        )}

        <div className="w-full md:max-w-[1066px] bg-zinc-300/10 border-2 md:border-4 border-zinc-400 rounded-sm md:rounded-none overflow-hidden">
          <div className="grid grid-cols-4 text-xs md:text-xl font-bold font-pragmatica text-white bg-zinc-900">
            <div className="py-2 px-2 text-center">UID</div>
            <div className="py-2 px-2 text-center">Тип</div>
            <div className="py-2 px-2 text-center">Прокси</div>
            <div className="py-2 px-2 text-center">Протокол</div>
          </div>

          {accounts.length === 0 ? (
            <div className="py-8 text-center text-zinc-500 text-xs md:text-base font-pragmatica">
              Нет аккаунтов
            </div>
          ) : (
            accounts.map((account) => {
              const proxyData = splitProxy(account.proxy || '')
              const typeMeta = getAccountTypeMeta(account.account_type)
              return (
                <div
                  key={account.id}
                  className="grid grid-cols-4 items-center text-xs md:text-base font-normal font-pragmatica border-b border-zinc-400 last:border-b-0"
                >
                  <div className="py-2 px-2 text-center truncate font-bold text-white" title={account.uid}>
                    {account.uid}
                  </div>

                  <div className="py-2 px-2 text-center">
                    <span className={`inline-flex items-center justify-center min-w-[78px] px-2.5 py-1 rounded-full border text-[10px] md:text-xs font-bold ${typeMeta.badgeClass}`}>
                      {typeMeta.label}
                    </span>
                  </div>

                  <div className="py-2 px-2 text-center text-white truncate" title={proxyData.proxy_host || '—'}>
                    {proxyData.proxy_host || '—'}
                  </div>

                  <div className="py-2 px-2 text-center flex items-center justify-center gap-2">
                    <span className="text-white">{proxyData.proxy_protocol}</span>
                    <button
                      onClick={() => handleOpenEdit(account)}
                      className="text-zinc-500 hover:text-cyan-300 transition-colors"
                      title="Редактировать"
                    >
                      <Pencil className="w-3 h-3 md:w-4 md:h-4" />
                    </button>
                    <button
                      onClick={() => handleDelete(account)}
                      disabled={deletingId === account.id}
                      className="text-zinc-500 hover:text-red-400 transition-colors disabled:opacity-40"
                      title="Удалить"
                    >
                      <Trash2 className="w-3 h-3 md:w-4 md:h-4" />
                    </button>
                  </div>
                </div>
              )
            })
          )}
        </div>

        {/* Кнопки добавить / импорт CSV */}
        <div className="w-full md:max-w-[1066px] flex gap-2">
          <button
            onClick={handleOpen}
            disabled={!canOpenCreateModal}
            className="flex-1 h-9 md:h-12 bg-violet-500/40 hover:bg-violet-500/60 active:scale-[0.99] rounded-sm md:rounded-none border-2 md:border-4 border-zinc-400 text-white text-xs md:text-xl font-bold font-pragmatica transition-all disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-violet-500/40"
          >
            {canOpenCreateModal ? '+ Добавить аккаунт' : 'Лимит аккаунтов достигнут'}
          </button>
          <button
            onClick={handleOpenCsvModal}
            className="h-9 md:h-12 px-3 md:px-5 bg-zinc-700/70 hover:bg-zinc-600/70 active:scale-[0.99] rounded-sm md:rounded-none border-2 md:border-4 border-zinc-400 text-white transition-all flex items-center gap-1.5"
            title="Импорт из CSV"
          >
            <Upload className="w-3.5 h-3.5 md:w-5 md:h-5 shrink-0" />
            <span className="text-xs md:text-base font-bold font-pragmatica">CSV</span>
          </button>
          <input
            ref={csvFileRef}
            type="file"
            accept=".csv,text/csv"
            className="hidden"
            onChange={(e) => { handleCsvFile(e.target.files?.[0]); e.target.value = '' }}
          />
          {accounts.length > 0 && (
            <button
              onClick={handleDeleteAll}
              className="h-9 md:h-12 px-3 md:px-5 bg-red-500/20 hover:bg-red-500/40 active:scale-[0.99] rounded-sm md:rounded-none border-2 md:border-4 border-zinc-400 text-red-300 transition-all flex items-center gap-1.5"
              title="Удалить все аккаунты"
            >
              <Trash2 className="w-3.5 h-3.5 md:w-5 md:h-5 shrink-0" />
            </button>
          )}
        </div>
      </div>

      {/* Модальное окно */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm px-4">
          <div className="w-full max-w-sm bg-zinc-800 border-2 border-zinc-600 rounded-xl p-6 flex flex-col gap-4">
            <div className="flex items-center justify-between">
              <h2 className="text-white text-lg md:text-xl font-bold font-pragmatica">
                {editingAccountId ? 'Редактировать аккаунт' : 'Добавить аккаунт'}
              </h2>
              <button onClick={handleClose} className="text-zinc-400 hover:text-white transition-colors">
                <X className="w-5 h-5" />
              </button>
            </div>

            <div className="flex flex-col gap-3">
              <div>
                <label className="block text-xs text-zinc-400 mb-1 font-pragmatica">MEXC UUID *</label>
                <input
                  type="text"
                  value={form.token}
                  onChange={(event) => handleChange('token', event.target.value)}
                  placeholder={form.account_type === 'master' ? 'UUID главного аккаунта' : 'UUID слейв-аккаунта'}
                  className="w-full px-3 py-2 bg-zinc-700 border border-zinc-500 rounded-lg text-white text-sm placeholder-zinc-500 focus:outline-none focus:border-violet-500"
                />
              </div>

              <div>
                <label className="block text-xs text-zinc-400 mb-1 font-pragmatica">Тип аккаунта</label>
                <div className="grid grid-cols-2 gap-2">
                  {ACCOUNT_TYPE_ORDER.map((type) => {
                    const typeMeta = getAccountTypeMeta(type)
                    const isActive = form.account_type === type
                    const isSlaveType = type === 'slave'
                    const isDisabled = isSlaveType && !canSelectSlaveInForm

                    return (
                      <button
                        key={type}
                        type="button"
                        onClick={() => handleChange('account_type', type)}
                        disabled={isDisabled}
                        className={`px-3 py-2 rounded-lg border text-sm font-bold font-pragmatica transition-all ${
                          isActive
                            ? typeMeta.activeButtonClass
                            : 'bg-zinc-700 text-zinc-300 border-zinc-500 hover:bg-zinc-600'
                        } ${isDisabled ? 'opacity-40 cursor-not-allowed hover:bg-zinc-700' : ''}`}
                      >
                        {typeMeta.label}
                      </button>
                    )
                  })}
                </div>
                {!canSelectSlaveInForm && (
                  <p className="mt-2 text-[11px] text-amber-300 font-pragmatica">
                    {subscriptionActive
                      ? `Достигнут лимит слейв-аккаунтов: ${slaveAccountsCount}/${subscriptionLimit}.`
                      : 'Сначала оформите подписку, чтобы добавлять слейв-аккаунты.'}
                  </p>
                )}
              </div>

              <div>
                <label className="block text-xs text-zinc-400 mb-1 font-pragmatica">Прокси</label>
                <input
                  type="text"
                  value={form.proxy_host}
                  onChange={(event) => handleChange('proxy_host', event.target.value)}
                  placeholder="user:pass@host:port"
                  className="w-full px-3 py-2 bg-zinc-700 border border-zinc-500 rounded-lg text-white text-sm placeholder-zinc-500 focus:outline-none focus:border-violet-500"
                />
              </div>

              <div>
                <label className="block text-xs text-zinc-400 mb-1 font-pragmatica">Протокол</label>
                <select
                  value={form.proxy_protocol}
                  onChange={(event) => handleChange('proxy_protocol', event.target.value)}
                  className="w-full px-3 py-2 bg-zinc-700 border border-zinc-500 rounded-lg text-white text-sm focus:outline-none focus:border-violet-500"
                >
                  <option value="http">http</option>
                  <option value="socks4">socks4</option>
                  <option value="socks5">socks5</option>
                </select>
              </div>
            </div>

            {error && (
              <p className="text-red-400 text-xs font-pragmatica">{error}</p>
            )}

            <div className="flex gap-3 mt-1">
              <button
                onClick={handleClose}
                className="flex-1 h-10 bg-zinc-700 hover:bg-zinc-600 rounded-lg text-white text-sm font-bold font-pragmatica transition-colors"
              >
                Отмена
              </button>
              <button
                onClick={handleSave}
                disabled={loading}
                className="flex-1 h-10 bg-violet-500/60 hover:bg-violet-500/80 rounded-lg text-white text-sm font-bold font-pragmatica transition-colors disabled:opacity-50"
              >
                {loading ? 'Сохранение...' : 'Сохранить'}
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Модальное окно импорта CSV */}
      {showCsvModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm px-4">
          <div className="w-full max-w-lg bg-zinc-800 border-2 border-zinc-600 rounded-xl p-6 flex flex-col gap-4 max-h-[90vh]">
            <div className="flex items-center justify-between">
              <h2 className="text-white text-lg font-bold font-pragmatica">Импорт из CSV</h2>
              <button
                onClick={() => { setShowCsvModal(false); setCsvRows([]); setCsvProgress(null); setCsvPasteText('') }}
                disabled={csvImporting}
                className="text-zinc-400 hover:text-white transition-colors disabled:opacity-40"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {!csvProgress && (
              <>
                <p className="text-zinc-400 text-xs font-pragmatica">
                  Формат: <span className="text-zinc-200 font-mono">uid, proxy</span><br />
                  Все аккаунты добавляются как слейв. proxy — необязательно, протокол берётся из строки.
                </p>

                <div className="flex flex-col gap-2">
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => csvFileRef.current?.click()}
                      className="h-8 px-3 bg-zinc-700 hover:bg-zinc-600 rounded-lg text-white text-xs font-bold font-pragmatica transition-colors flex items-center gap-1.5"
                    >
                      <Upload className="w-3.5 h-3.5" />
                      Загрузить файл
                    </button>
                    <span className="text-zinc-500 text-xs">или вставьте текст ниже</span>
                  </div>
                  <textarea
                    value={csvPasteText}
                    onChange={(e) => handleCsvPasteChange(e.target.value)}
                    placeholder={'uid,proxy\nabc123,http://user:pass@host:3128\ndef456,socks5://user:pass@host:1080\nghi789,'}
                    rows={4}
                    className="w-full px-3 py-2 bg-zinc-700 border border-zinc-500 rounded-lg text-white text-xs font-mono placeholder-zinc-600 focus:outline-none focus:border-violet-500 resize-none"
                  />
                </div>
              </>
            )}

            {/* Превью строк */}
            {csvRows.length > 0 && (
              <div className="overflow-auto flex-1 min-h-0 border border-zinc-700 rounded-lg">
                <table className="w-full text-xs font-pragmatica">
                  <thead className="bg-zinc-900 sticky top-0">
                    <tr>
                      <th className="py-1.5 px-2 text-left text-zinc-400 font-semibold">#</th>
                      <th className="py-1.5 px-2 text-left text-zinc-400 font-semibold">UID</th>
                      <th className="py-1.5 px-2 text-left text-zinc-400 font-semibold">Тип</th>
                      <th className="py-1.5 px-2 text-left text-zinc-400 font-semibold">Прокси</th>
                      <th className="py-1.5 px-2 text-left text-zinc-400 font-semibold">Статус</th>
                    </tr>
                  </thead>
                  <tbody>
                    {csvRows.map((row) => {
                      const resultError = csvProgress?.errors?.[row._row]
                      const isSuccess = csvProgress && !resultError && !row.error
                      return (
                        <tr key={row._row} className="border-t border-zinc-700">
                          <td className="py-1 px-2 text-zinc-500">{row._row}</td>
                          <td className="py-1 px-2 text-white truncate max-w-[100px]" title={row.uid}>{row.uid || '—'}</td>
                          <td className="py-1 px-2 text-zinc-300">{row.account_type}</td>
                          <td className="py-1 px-2 text-zinc-400 truncate max-w-[100px]" title={row.proxy}>{row.proxy || '—'}</td>
                          <td className="py-1 px-2">
                            {row.error ? (
                              <span className="text-red-400">{row.error}</span>
                            ) : resultError ? (
                              <span className="text-red-400 truncate block max-w-[120px]" title={resultError}>{resultError}</span>
                            ) : isSuccess ? (
                              <span className="text-emerald-400">✓</span>
                            ) : (
                              <span className="text-zinc-500">—</span>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {/* Прогресс */}
            {csvProgress && (
              <div className="text-xs font-pragmatica text-zinc-300">
                {csvImporting
                  ? `Загружаем... ${csvProgress.done}/${csvProgress.total}`
                  : `Готово: ${csvProgress.success} успешно, ${csvProgress.failed} ошибок`}
              </div>
            )}

            <div className="flex gap-3">
              <button
                onClick={() => { setShowCsvModal(false); setCsvRows([]); setCsvProgress(null); setCsvPasteText('') }}
                disabled={csvImporting}
                className="flex-1 h-10 bg-zinc-700 hover:bg-zinc-600 rounded-lg text-white text-sm font-bold font-pragmatica transition-colors disabled:opacity-50"
              >
                {csvProgress && !csvImporting ? 'Закрыть' : 'Отмена'}
              </button>
              {!csvProgress && (
                <button
                  onClick={handleCsvImport}
                  disabled={csvImporting || csvRows.filter((r) => !r.error).length === 0}
                  className="flex-1 h-10 bg-violet-500/60 hover:bg-violet-500/80 rounded-lg text-white text-sm font-bold font-pragmatica transition-colors disabled:opacity-50"
                >
                  Импортировать ({csvRows.filter((r) => !r.error).length})
                </button>
              )}
            </div>
          </div>
        </div>
      )}
      {/* Модальное окно подтверждения */}
      {confirmDialog.open && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/70 backdrop-blur-sm px-4">
          <div className="w-full max-w-sm bg-zinc-800 border-2 border-zinc-600 rounded-xl p-6 flex flex-col gap-5">
            <p className="text-white text-sm md:text-base font-pragmatica leading-relaxed">{confirmDialog.message}</p>
            <div className="flex gap-3">
              <button
                onClick={closeConfirm}
                className="flex-1 h-10 bg-zinc-700 hover:bg-zinc-600 rounded-lg text-white text-sm font-bold font-pragmatica transition-colors"
              >
                Отмена
              </button>
              {confirmDialog.onConfirm && (
                <button
                  onClick={() => { closeConfirm(); confirmDialog.onConfirm() }}
                  className="flex-1 h-10 bg-red-500/60 hover:bg-red-500/80 rounded-lg text-white text-sm font-bold font-pragmatica transition-colors"
                >
                  Подтвердить
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default Accounts
