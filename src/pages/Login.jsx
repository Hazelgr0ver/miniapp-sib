import { useState, useEffect, useRef } from 'react'
import { useAuth } from '../context/AuthContext'

const RESEND_COOLDOWN = 60  // секунд

const Login = () => {
  const { requestOtp, verifyOtp } = useAuth()

  const [step, setStep]           = useState('id')      // 'id' | 'otp'
  const [telegramId, setTelegramId] = useState('')
  const [otp, setOtp]             = useState('')
  const [error, setError]         = useState('')
  const [info, setInfo]           = useState('')
  const [loading, setLoading]     = useState(false)
  const [countdown, setCountdown] = useState(0)
  const countdownRef              = useRef(null)

  // Если в Telegram WebApp — берём id автоматически
  useEffect(() => {
    const tgId = window.Telegram?.WebApp?.initDataUnsafe?.user?.id
    if (tgId) {
      setTelegramId(String(tgId))
      handleRequestOtp(String(tgId))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const startCountdown = (seconds) => {
    setCountdown(seconds)
    if (countdownRef.current) clearInterval(countdownRef.current)
    countdownRef.current = setInterval(() => {
      setCountdown(prev => {
        if (prev <= 1) {
          clearInterval(countdownRef.current)
          return 0
        }
        return prev - 1
      })
    }, 1000)
  }

  const handleRequestOtp = async (id) => {
    const tid = id ?? telegramId
    if (!tid) { setError('Введите Telegram ID'); return }
    setError('')
    setInfo('')
    setLoading(true)
    try {
      await requestOtp(tid)
      setStep('otp')
      setInfo('Код отправлен в Telegram. Введите его ниже.')
      startCountdown(RESEND_COOLDOWN)
    } catch (err) {
      const msg = err.message ?? ''
      if (msg.includes('int_parsing') || msg.includes('exceeded maximum') || msg.includes('ge=') || msg.includes('le=')) {
        setError('Некорректный Telegram ID. Проверьте правильность ввода.')
      } else {
        setError(msg || 'Не удалось отправить код')
      }
    } finally {
      setLoading(false)
    }
  }

  const handleVerifyOtp = async (e) => {
    e.preventDefault()
    if (!otp || otp.length !== 6) { setError('Введите 6-значный код'); return }
    setError('')
    setLoading(true)
    try {
      await verifyOtp(telegramId, otp)
      // AuthContext обновит user → App перерендерит Layout
    } catch (err) {
      setError(err.message ?? 'Неверный код')
    } finally {
      setLoading(false)
    }
  }

  const handleOtpInput = (e) => {
    const val = e.target.value.replace(/\D/g, '').slice(0, 6)
    setOtp(val)
  }

  return (
    <div className="w-full min-h-screen flex items-center justify-center bg-zinc-900 p-4">
      <div className="w-full max-w-sm bg-zinc-800 rounded-2xl border border-zinc-700 p-6 space-y-5">

        <div>
          <h1 className="text-xl font-bold text-white font-pragmatica">Авторизация</h1>
          <p className="text-zinc-400 text-sm mt-1">
            {step === 'id'
              ? 'Введите ваш Telegram ID — мы отправим код в бот.'
              : 'Проверьте бот — введите полученный код.'}
          </p>
        </div>

        {step === 'id' && (
          <form onSubmit={(e) => { e.preventDefault(); handleRequestOtp() }} className="space-y-3">
            <input
              type="text"
              inputMode="numeric"
              value={telegramId}
              onChange={e => setTelegramId(e.target.value.replace(/\D/g, '').slice(0, 10))}
              placeholder="Telegram ID (числовой)"
              autoFocus
              maxLength={10}
              className="w-full bg-zinc-700 border border-zinc-600 rounded-xl px-4 py-3 text-white placeholder-zinc-400 focus:outline-none focus:border-violet-500 transition-colors"
            />
            <p className="text-zinc-400 text-xs">
              Код придёт в{' '}
              <a
                href="https://t.me/MiniApp_Multi_account_bot"
                target="_blank"
                rel="noopener noreferrer"
                className="text-violet-400 hover:text-violet-300 underline transition-colors"
              >
                @MiniApp_Multi_account_bot
              </a>
              {' '}— запустите его перед входом.
            </p>
            {error && <p className="text-red-400 text-sm">{error}</p>}
            <button
              type="submit"
              disabled={loading}
              className="w-full h-12 rounded-xl bg-violet-500/50 hover:bg-violet-500/70 active:scale-95 transition-all text-white font-bold disabled:opacity-50"
            >
              {loading ? 'Отправляем...' : 'Получить код'}
            </button>
          </form>
        )}

        {step === 'otp' && (
          <form onSubmit={handleVerifyOtp} className="space-y-3">
            {info && <p className="text-emerald-400 text-sm">{info}</p>}

            <input
              type="text"
              inputMode="numeric"
              value={otp}
              onChange={handleOtpInput}
              placeholder="······"
              autoFocus
              maxLength={6}
              className="w-full bg-zinc-700 border border-zinc-600 rounded-xl px-4 py-3 text-white text-center text-2xl tracking-[0.5em] placeholder-zinc-500 focus:outline-none focus:border-violet-500 transition-colors"
            />

            {error && <p className="text-red-400 text-sm">{error}</p>}

            <button
              type="submit"
              disabled={loading || otp.length !== 6}
              className="w-full h-12 rounded-xl bg-violet-500/50 hover:bg-violet-500/70 active:scale-95 transition-all text-white font-bold disabled:opacity-50"
            >
              {loading ? 'Проверяем...' : 'Войти'}
            </button>

            <div className="flex items-center justify-between text-sm">
              <button
                type="button"
                onClick={() => { setStep('id'); setOtp(''); setError(''); setInfo('') }}
                className="text-zinc-400 hover:text-white transition-colors"
              >
                ← Изменить ID
              </button>
              <button
                type="button"
                disabled={countdown > 0 || loading}
                onClick={() => handleRequestOtp()}
                className="text-violet-400 hover:text-violet-300 disabled:text-zinc-500 disabled:cursor-not-allowed transition-colors"
              >
                {countdown > 0 ? `Повторить через ${countdown}с` : 'Отправить снова'}
              </button>
            </div>
          </form>
        )}

      </div>
    </div>
  )
}

export default Login
