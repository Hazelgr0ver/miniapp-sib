import { createContext, useContext, useState, useEffect } from 'react'
import { api } from '../utils/api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser]       = useState(null)
  const [loading, setLoading] = useState(true)

  const _saveSession = (data) => {
    const userObj = { id: data.user_id }
    // access_token / refresh_token — новый формат
    if (data.access_token) {
      localStorage.setItem('token',         data.access_token)
      localStorage.setItem('refresh_token', data.refresh_token)
    } else if (data.token) {
      // legacy
      localStorage.setItem('token', data.token)
    }
    localStorage.setItem('user', JSON.stringify(userObj))
    setUser(userObj)
  }

  // Шаг 1: запросить OTP (отправляется в Telegram)
  const requestOtp = async (telegramId) => {
    const telegram_id = parseInt(telegramId, 10)
    if (!telegram_id || isNaN(telegram_id)) throw new Error('Некорректный Telegram ID')
    const data = await api.post('/auth/otp/request', { telegram_id })
    return data  // { session_id, expires_in }
  }

  // Шаг 2: подтвердить OTP и получить токены
  const verifyOtp = async (telegramId, otpCode) => {
    const telegram_id = parseInt(telegramId, 10)
    const data = await api.post('/auth/otp/verify', { telegram_id, otp_code: otpCode })
    _saveSession(data)
    return data
  }

  const logout = async () => {
    try { await api.post('/auth/logout', {}) } catch { /* игнорируем */ }
    localStorage.removeItem('token')
    localStorage.removeItem('refresh_token')
    localStorage.removeItem('user')
    setUser(null)
  }

  useEffect(() => {
    const token    = localStorage.getItem('token')
    const userData = localStorage.getItem('user')
    if (token && userData) {
      try { setUser(JSON.parse(userData)) } catch { /* corrupt data */ }
    }
    setLoading(false)
  }, [])

  return (
    <AuthContext.Provider value={{ user, loading, requestOtp, verifyOtp, logout }}>
      {children}
    </AuthContext.Provider>
  )
}

export const useAuth = () => useContext(AuthContext)
