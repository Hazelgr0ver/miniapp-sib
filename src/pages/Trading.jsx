import { useEffect, useState } from 'react'

import { api } from '../utils/api'

const DEFAULT_SETTINGS = {
  mode: 'copy',
  leverage: '1',
  amount: '10',
  delay: '1-2',
  delay_enabled: '0',
  delay_min: '1',
  delay_max: '2',
  tpsl: '5',
}

const ROWS = [
  { label: 'Плечо', field: 'leverage', type: 'number', suffix: 'x' },
  { label: 'Сумма входа', field: 'amount', type: 'number', suffix: 'USDT' },
  { label: 'TP/SL', field: 'tpsl', type: 'number', suffix: '%' },
]

const VALID_MODES = new Set(['copy', 'params_current'])

const toBooleanFlag = value => {
  const text = String(value ?? '').trim().toLowerCase()
  return text === '1' || text === 'true' || text === 'yes' || text === 'on'
}

const formatDelayNumber = value => {
  if (!Number.isFinite(value)) return '0'
  const rounded = Math.round(value * 1000) / 1000
  return Number.isInteger(rounded) ? String(rounded) : String(rounded)
}

const normalizeDelaySettings = source => {
  const rawDelay = String(source?.delay ?? '').trim()
  const minRaw = String(source?.delay_min ?? '').trim() || rawDelay || '1'
  const maxRaw = String(source?.delay_max ?? '').trim() || minRaw

  let min = Number.parseFloat(minRaw)
  if (!Number.isFinite(min) || min < 0) min = 0

  let max = Number.parseFloat(maxRaw)
  if (!Number.isFinite(max) || max < 0) max = min
  if (max < min) {
    const tmp = min
    min = max
    max = tmp
  }

  const hasExplicitEnabled =
    source?.delay_enabled !== undefined &&
    source?.delay_enabled !== null &&
    String(source.delay_enabled).trim() !== ''

  const enabled = hasExplicitEnabled
    ? toBooleanFlag(source.delay_enabled)
    : (String(source?.mode ?? '').toLowerCase() === 'params_current' && max > 0)

  const minText = formatDelayNumber(min)
  const maxText = formatDelayNumber(max)

  return {
    ...source,
    delay: minText === maxText ? maxText : `${minText}-${maxText}`,
    delay_enabled: enabled ? '1' : '0',
    delay_min: minText,
    delay_max: maxText,
  }
}

const normalizeCurrentSettings = data => {
  const current = normalizeDelaySettings({ ...DEFAULT_SETTINGS, ...(data?.current || {}) })
  const defaults = normalizeDelaySettings({ ...DEFAULT_SETTINGS, ...(data?.defaults || {}) })

  if (current.mode === 'params_default') {
    return normalizeDelaySettings({ ...defaults, mode: 'params_current' })
  }

  if (!VALID_MODES.has(current.mode)) {
    return normalizeDelaySettings({ ...current, mode: 'copy' })
  }

  return normalizeDelaySettings(current)
}

const normalizeDefaultSettings = data => {
  const defaults = normalizeDelaySettings({ ...DEFAULT_SETTINGS, ...(data?.defaults || {}) })
  if (defaults.mode === 'params_default') {
    return normalizeDelaySettings({ ...defaults, mode: 'params_current' })
  }
  if (!VALID_MODES.has(defaults.mode)) {
    return normalizeDelaySettings({ ...defaults, mode: 'copy' })
  }
  return normalizeDelaySettings(defaults)
}

const Trading = () => {
  const [isRunning, setIsRunning] = useState(false)
  const [settings, setSettings] = useState(DEFAULT_SETTINGS)
  const [defaultSettings, setDefaultSettings] = useState(DEFAULT_SETTINGS)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [runToggling, setRunToggling] = useState(false)
  const [closeAllLoading, setCloseAllLoading] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [runError, setRunError] = useState('')
  const [closeAllError, setCloseAllError] = useState('')
  const [closeAllInfo, setCloseAllInfo] = useState('')

  useEffect(() => {
    let active = true

    const loadSettings = async () => {
      try {
        const [data, runState] = await Promise.all([
          api.get('/api/trading/settings'),
          api.get('/api/trading/running'),
        ])
        if (!active) return
        setSettings(normalizeCurrentSettings(data))
        setDefaultSettings(normalizeDefaultSettings(data))
        setIsRunning(Boolean(runState?.running))
      } catch {
        if (!active) return
        setSettings(DEFAULT_SETTINGS)
        setDefaultSettings(DEFAULT_SETTINGS)
        setIsRunning(false)
      } finally {
        if (active) setLoading(false)
      }
    }

    loadSettings()
    return () => {
      active = false
    }
  }, [])

  const handleChange = (field, value) => {
    setDirty(true)
    setSettings(prev => ({ ...prev, [field]: value }))
  }

  const persistSettings = async nextSettings => {
    setSaving(true)
    setSaveError('')
    try {
      const data = await api.put('/api/trading/settings', {
        current: nextSettings,
        defaults: defaultSettings,
      })
      setSettings(normalizeCurrentSettings(data))
      setDefaultSettings(normalizeDefaultSettings(data))
      setDirty(false)
      return true
    } catch (err) {
      setSaveError(err.message ?? 'Ошибка сохранения настроек')
      return false
    } finally {
      setSaving(false)
    }
  }

  const handleModeSwitch = async mode => {
    if (loading || saving || settings.mode === mode) return
    const previousMode = settings.mode
    const nextSettings = { ...settings, mode }
    setSettings(nextSettings)
    const ok = await persistSettings(nextSettings)
    if (!ok) {
      setSettings(prev => ({ ...prev, mode: previousMode }))
    }
  }

  const handleStopAll = () => {
    if (loading || saving || runToggling) return
    const nextEnabled = !isRunning

    setRunToggling(true)
    setRunError('')
    api.post('/api/trading/running', { enabled: nextEnabled, source: 'button' })
      .then(result => {
        setIsRunning(Boolean(result?.running))
        if (nextEnabled && !result?.running) {
          setRunError('Не удалось запустить копирование: проверьте master/slave аккаунты.')
        }
      })
      .catch(err => {
        setRunError(err.message ?? 'Ошибка переключения состояния копирования')
      })
      .finally(() => {
        setRunToggling(false)
      })
  }

  const handleSaveParams = async () => {
    if (loading || saving || !dirty) return
    await persistSettings(settings)
  }

  const handleCloseAll = () => {
    if (loading || saving || runToggling || closeAllLoading) return

    setCloseAllLoading(true)
    setCloseAllError('')
    setCloseAllInfo('')

    api.post('/api/trading/close-all', { source: 'button' })
      .then(result => {
        const attempted = Number(result?.attempted ?? 0)
        const closed = Number(result?.closed ?? 0)
        const ok = Boolean(result?.ok)

        if (ok && attempted === 0) {
          setCloseAllInfo('Close All: открытых позиций не найдено.')
        } else if (ok) {
          setCloseAllInfo(`Close All выполнен: закрыто ${closed} из ${attempted}.`)
        } else if (closed === 0) {
          setCloseAllInfo(`Close All не выполнен: закрыто ${closed} из ${attempted}.`)
        } else {
          setCloseAllInfo(`Close All частично выполнен: закрыто ${closed} из ${attempted}.`)
        }

        if (!ok && Array.isArray(result?.wallets)) {
          const firstError = result.wallets
            .flatMap(wallet => (Array.isArray(wallet?.errors) ? wallet.errors : []))
            .find(Boolean)
          if (firstError) setCloseAllError(String(firstError))
        }
      })
      .catch(err => {
        setCloseAllError(err.message ?? 'Ошибка Close All')
      })
      .finally(() => {
        setCloseAllLoading(false)
      })
  }

  const delayEnabled = toBooleanFlag(settings.delay_enabled)

  return (
    <div className="w-full bg-zinc-900">
      <div className="flex justify-center mb-6">
        <div className="flex flex-col gap-3 w-full max-w-[880px]">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-zinc-600 bg-zinc-950/50 p-2">
            <span className="px-2 text-zinc-300 text-xs sm:text-sm font-pragmatica">Текущий режим</span>
            <div className="grid w-full sm:w-auto grid-cols-2 gap-1 rounded-xl border border-zinc-600 bg-zinc-900/50 p-1">
              <button
                onClick={() => handleModeSwitch('copy')}
                disabled={loading || saving}
                className={`w-full px-2 sm:px-4 py-2 rounded-lg text-[11px] sm:text-base leading-tight whitespace-normal sm:whitespace-nowrap font-bold font-pragmatica transition-colors ${
                  settings.mode === 'copy'
                    ? 'bg-cyan-500/30 text-cyan-100 border border-cyan-400/40'
                    : 'text-zinc-300 hover:bg-zinc-800/70'
                } disabled:opacity-60`}
              >
                Копирование
              </button>
              <button
                onClick={() => handleModeSwitch('params_current')}
                disabled={loading || saving}
                className={`w-full px-2 sm:px-4 py-2 rounded-lg text-[11px] sm:text-base leading-tight whitespace-normal sm:whitespace-nowrap font-bold font-pragmatica transition-colors ${
                  settings.mode === 'params_current'
                    ? 'bg-emerald-500/30 text-emerald-100 border border-emerald-400/40'
                    : 'text-zinc-300 hover:bg-zinc-800/70'
                } disabled:opacity-60`}
              >
                С параметрами
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="flex flex-col items-center gap-4 mb-8">
        <div className="flex items-center gap-3 sm:gap-4 flex-wrap justify-center">
          <button
            onClick={handleStopAll}
            disabled={loading || saving || runToggling || closeAllLoading}
            className={`w-28 sm:w-32 md:w-36 h-8 sm:h-10 md:h-12 rounded-lg font-bold font-pragmatica text-white text-base sm:text-lg md:text-xl transition-all active:scale-95 ${
              isRunning
                ? 'bg-red-500/70 ring-2 ring-red-400 shadow-lg shadow-red-500/30 hover:bg-red-500/80'
                : 'bg-emerald-500/70 ring-2 ring-emerald-400 shadow-lg shadow-emerald-500/30 hover:bg-emerald-500/80'
            } disabled:opacity-60`}
          >
            {runToggling ? '...' : isRunning ? 'Stop All' : 'Start'}
          </button>

          <button
            onClick={handleCloseAll}
            disabled={loading || saving || runToggling || closeAllLoading}
            className={`w-28 sm:w-32 md:w-36 h-8 sm:h-10 md:h-12 rounded-lg font-bold font-pragmatica text-white text-base sm:text-lg md:text-xl transition-all active:scale-95 ${
              loading || saving || runToggling || closeAllLoading
                ? 'bg-zinc-700/50 cursor-not-allowed'
                : 'bg-amber-500/70 ring-2 ring-amber-400 shadow-lg shadow-amber-500/30 hover:bg-amber-500/80'
            } disabled:opacity-60`}
          >
            {closeAllLoading ? '...' : 'Close All'}
          </button>
        </div>
      </div>

      <div className="flex justify-center mb-4">
        <div className="w-full max-w-[560px] rounded-lg border border-zinc-600/80 bg-zinc-950/40 px-3 py-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="text-white text-xs sm:text-sm font-bold font-pragmatica">
              Задержка копирования
            </div>

            <div className="inline-flex items-center gap-2">
              <button
                type="button"
                role="switch"
                aria-checked={delayEnabled}
                onClick={() => handleChange('delay_enabled', delayEnabled ? '0' : '1')}
                disabled={loading || saving}
                className={`relative inline-flex h-6 w-11 items-center rounded-full border transition-all duration-200 ${
                  delayEnabled
                    ? 'bg-cyan-500/70 border-cyan-300 shadow-[0_0_14px_rgba(34,211,238,0.35)]'
                    : 'bg-zinc-700/80 border-zinc-500'
                } ${(loading || saving) ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer'}`}
              >
                <span
                  className={`inline-block h-4 w-4 rounded-full bg-white shadow-md transform transition-transform duration-200 ${
                    delayEnabled ? 'translate-x-6' : 'translate-x-1'
                  }`}
                />
              </button>

              <span className={`font-pragmatica text-[11px] sm:text-xs ${delayEnabled ? 'text-cyan-200' : 'text-zinc-300'}`}>
                {delayEnabled ? 'ON' : 'OFF'}
              </span>
            </div>
          </div>

          <div className="mt-2 grid grid-cols-2 gap-2">
            <div className="rounded-md border border-zinc-500/70 bg-zinc-950/20 px-2 py-1.5">
              <div className="text-zinc-400 text-[10px] font-pragmatica mb-1">От, сек</div>
              <input
                type="number"
                min="0"
                step="0.01"
                value={settings.delay_min}
                onChange={event => handleChange('delay_min', event.target.value)}
                disabled={loading || saving}
                className="w-full bg-transparent text-white text-xs sm:text-sm font-pragmatica focus:outline-none"
              />
            </div>

            <div className="rounded-md border border-zinc-500/70 bg-zinc-950/20 px-2 py-1.5">
              <div className="text-zinc-400 text-[10px] font-pragmatica mb-1">До, сек</div>
              <input
                type="number"
                min="0"
                step="0.01"
                value={settings.delay_max}
                onChange={event => handleChange('delay_max', event.target.value)}
                disabled={loading || saving}
                className="w-full bg-transparent text-white text-xs sm:text-sm font-pragmatica focus:outline-none"
              />
            </div>
          </div>

          <div className="mt-2 text-zinc-500 text-[10px] sm:text-[11px] font-pragmatica leading-tight">
            Режим: {delayEnabled ? 'включен' : 'выключен'}.
          </div>
        </div>
      </div>

      <div className="flex justify-center">
        <div className="w-full max-w-[880px] bg-zinc-300/10 border-2 border-zinc-400 rounded-sm overflow-hidden">
          <div className="grid grid-cols-[1.1fr_1.4fr] bg-zinc-900 text-white text-xs sm:text-sm md:text-base font-bold font-pragmatica border-b border-zinc-400">
            <div className="px-4 py-3 border-r border-zinc-400">Параметр</div>
            <div className="px-4 py-3">Текущее значение</div>
          </div>

          {ROWS.map((row, index) => (
            <div
              key={row.field}
              className={`grid grid-cols-[1.1fr_1.4fr] items-center ${index < ROWS.length - 1 ? 'border-b border-zinc-400' : ''}`}
            >
              <div className="px-4 py-3 text-white text-xs sm:text-sm md:text-base font-bold font-pragmatica border-r border-zinc-400">
                {row.label}
              </div>

              <div className="px-3 py-2">
                <div className="flex items-center gap-2 rounded-lg border border-zinc-500/70 bg-zinc-950/20 px-3 py-2">
                  <input
                    type={row.type}
                    value={settings[row.field]}
                    onChange={event => handleChange(row.field, event.target.value)}
                    disabled={loading || settings.mode === 'copy'}
                    className="w-full bg-transparent text-white text-xs sm:text-sm md:text-base font-pragmatica focus:outline-none"
                  />
                  <span className="shrink-0 text-zinc-400 text-[10px] sm:text-xs md:text-sm font-pragmatica">
                    {row.suffix}
                  </span>
                </div>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="mt-3 text-center text-zinc-500 text-xs sm:text-sm font-pragmatica">
        {loading
          ? 'Загружаем сохранённые настройки...'
          : settings.mode === 'copy'
            ? 'Режим копирования: обычное копирование без плеча и своих параметров.'
            : 'Режим с параметрами: используются значения из колонки "Текущее значение".'}
        {` ${delayEnabled ? `Задержка включена: случайно от ${settings.delay_min || '0'} до ${settings.delay_max || '0'} сек.` : 'Задержка выключена.'}`}
        {dirty ? ' Есть несохранённые изменения.' : ''}
        {saving ? ' Сохраняем настройки...' : ''}
      </div>

      {!!saveError && (
        <div className="mt-2 text-center text-red-400 text-xs sm:text-sm font-pragmatica">
          Ошибка сохранения: {saveError}
        </div>
      )}

      {!!runError && (
        <div className="mt-2 text-center text-red-400 text-xs sm:text-sm font-pragmatica">
          Ошибка запуска/остановки: {runError}
        </div>
      )}

      {!!closeAllError && (
        <div className="mt-2 text-center text-red-400 text-xs sm:text-sm font-pragmatica">
          Ошибка Close All: {closeAllError}
        </div>
      )}

      {!!closeAllInfo && (
        <div className="mt-2 text-center text-amber-300 text-xs sm:text-sm font-pragmatica">
          {closeAllInfo}
        </div>
      )}

      <div className="mt-4 mb-2 flex justify-center">
        <button
          onClick={handleSaveParams}
          disabled={loading || saving || !dirty}
          className={`px-6 py-2 rounded-lg font-bold font-pragmatica text-sm sm:text-base transition-all active:scale-95 ${
            loading || saving || !dirty
              ? 'bg-zinc-700/50 text-zinc-400 cursor-not-allowed'
              : 'bg-emerald-500/70 text-emerald-50 hover:bg-emerald-500/90'
          }`}
        >
          Сохранить параметры
        </button>
      </div>
    </div>
  )
}

export default Trading
