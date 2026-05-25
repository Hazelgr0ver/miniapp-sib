import { useEffect, useState } from 'react'
import { useLocation, Link } from 'react-router-dom'
import { Home, TrendingUp, Wallet, BarChart3, Crown, Package, Users, HelpCircle, ArrowLeft, LogOut, ChevronUp, ChevronDown } from 'lucide-react'
import { cn } from '../utils/cn'
import { useAuth } from '../context/AuthContext'
import { api } from '../utils/api'

const Layout = ({ children }) => {
  const location = useLocation()
  const { user, logout } = useAuth()
  const [pnlDay, setPnlDay] = useState({ realized_pnl: 0, roi_percent: 0 })
  const [floatExpanded, setFloatExpanded] = useState(false)

  const menuItems = [
    { path: '/', icon: Home, label: 'Главная' },
    { path: '/trading', icon: TrendingUp, label: 'Торговля' },
    { path: '/accounts', icon: Wallet, label: 'Аккаунты' },
    { path: '/statistics', icon: BarChart3, label: 'Статистика' },
    { path: '/subscription', icon: Crown, label: 'Подписка' },
    { path: '/products', icon: Package, label: 'Доп. товары' },
  ]

  const isActive = (path) => location.pathname === path
  const isHomePage = location.pathname === '/'

  useEffect(() => {
    let active = true

    const loadPnl = () => {
      api.get('/api/stats/pnl')
        .then((data) => {
          if (!active) return
          setPnlDay({
            realized_pnl: Number(data?.realized_pnl || 0),
            roi_percent: Number(data?.roi_percent || 0),
          })
        })
        .catch(() => {})
    }

    loadPnl()
    const interval = setInterval(loadPnl, 30000)

    return () => {
      active = false
      clearInterval(interval)
    }
  }, [])

  const realizedPnlText = pnlDay.realized_pnl.toLocaleString('ru-RU', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  const roiText = pnlDay.roi_percent.toLocaleString('ru-RU', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })

  return (
    <div className="min-h-screen bg-zinc-900 flex overflow-x-hidden">
      {/* Desktop Sidebar (>= 768px) */}
      <aside className="hidden md:flex md:w-96 md:flex-col md:bg-stone-300/10 md:rounded-r-[30px] md:flex-shrink-0">
        <div className="flex flex-col h-full p-6">
          {/* PNL Header */}
          <div className="flex items-center gap-2 mb-6 flex-nowrap">
            <h1 className="text-2xl xl:text-3xl font-bold font-pragmatica text-white whitespace-nowrap shrink-0">
              PNL day
            </h1>
            <div className="flex items-center min-w-0">
              <div className="bg-white/40 rounded-full px-3 py-1">
                <span className="text-white text-base xl:text-lg font-bold font-despair whitespace-nowrap">
                  {realizedPnlText}
                </span>
                <span className="text-white text-xs xl:text-sm font-bold font-despair ml-1 whitespace-nowrap">
                  USDT
                </span>
              </div>
              <div className={cn(
                'rounded-full px-2.5 py-1 ml-1',
                pnlDay.roi_percent >= 0 ? 'bg-green-400/30' : 'bg-red-300/40',
              )}>
                <span className="text-white text-base xl:text-lg font-bold font-despair whitespace-nowrap">
                  {pnlDay.roi_percent > 0 ? '+' : ''}
                  {roiText}%
                </span>
              </div>
            </div>
          </div>
          <nav className="flex-1 relative">
            <ul className="space-y-0">
              {menuItems.map((item) => {
                const Icon = item.icon
                const active = isActive(item.path)
                return (
                  <li key={item.path} className="relative">
                    {active && (
                      <div className="absolute inset-x-2 inset-y-1 bg-violet-500/40 rounded-[24px] z-0" />
                    )}
                    <Link
                      to={item.path}
                      className={cn(
                        'relative z-10 flex items-center gap-4 px-8 py-4 text-xl font-bold font-pragmatica transition-colors',
                        'text-white'
                      )}
                    >
                      <Icon className="w-5 h-5 text-white flex-shrink-0" />
                      <span>{item.label}</span>
                    </Link>
                  </li>
                )
              })}
            </ul>
          </nav>
          <div className="mt-4 px-4 pb-2">
            {user && (
              <div className="flex flex-col gap-1">
                <button
                  onClick={logout}
                  className="flex items-center gap-4 px-8 py-3 text-white/70 hover:text-white font-bold font-pragmatica transition-colors"
                >
                  <LogOut className="w-5 h-5 flex-shrink-0" />
                  <span>Выйти</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-h-screen min-w-0">
        {/* Mobile PNL Header */}
        <div className="md:hidden p-4 pb-2">
          <div className="flex items-center justify-end mb-8 font-bold">
            {!isHomePage && (
              <Link
                to="/"
                className="inline-flex items-center gap-1 text-white text-xs font-bold font-pragmatica"
              >
                <ArrowLeft className="w-3 h-3 text-white" />
                <span>На главную</span>
              </Link>
            )}
          </div>

          <div className="flex items-center justify-center gap-2 flex-wrap">
            <span className="text-white text-sm font-bold font-pragmatica">PNL day</span>

            <div className="bg-white/40 rounded-full px-2 py-0.5">
              <span className="text-white text-sm font-bold font-despair">{realizedPnlText}</span>
              <span className="text-white text-xs font-bold font-despair ml-0.5">USDT</span>
            </div>

            <div className={cn(
              'rounded-full px-2 py-0.5',
              pnlDay.roi_percent >= 0 ? 'bg-green-400/30' : 'bg-red-300/40',
            )}>
              <span className="text-white text-sm font-bold font-despair">
                {pnlDay.roi_percent > 0 ? '+' : ''}
                {roiText}%
              </span>
            </div>
          </div>
        </div>

        {/* Mobile Menu (плиточное меню сверху) */}
        <div className="md:hidden">
          <nav className="p-5 pt-2">
            <div className="grid grid-cols-3 gap-2 mb-2">
              <Link
                to="/trading"
                className={cn(
                  'min-h-12 px-1 py-1 flex flex-col items-center justify-center gap-0.5 rounded-lg text-[10px] leading-tight text-center font-bold font-pragmatica transition-colors overflow-hidden',
                  'sm:h-8 sm:min-h-0 sm:px-2 sm:py-0 sm:flex-row sm:gap-1.5 sm:text-sm',
                  isActive('/trading')
                    ? 'bg-violet-500/60 text-white'
                    : 'bg-neutral-200/40 text-white'
                )}
              >
                <TrendingUp className="w-3.5 h-3.5 sm:w-4 sm:h-4 shrink-0" />
                <span className="max-w-full break-words">Торговля</span>
              </Link>
              <Link
                to="/accounts"
                className={cn(
                  'min-h-12 px-1 py-1 flex flex-col items-center justify-center gap-0.5 rounded-lg text-[10px] leading-tight text-center font-bold font-pragmatica transition-colors overflow-hidden',
                  'sm:h-8 sm:min-h-0 sm:px-2 sm:py-0 sm:flex-row sm:gap-1.5 sm:text-sm',
                  isActive('/accounts')
                    ? 'bg-violet-500/60 text-white'
                    : 'bg-neutral-200/40 text-white'
                )}
              >
                <Wallet className="w-3.5 h-3.5 sm:w-4 sm:h-4 shrink-0" />
                <span className="max-w-full break-words">Аккаунты</span>
              </Link>
              <Link
                to="/statistics"
                className={cn(
                  'min-h-12 px-1 py-1 flex flex-col items-center justify-center gap-0.5 rounded-lg text-[10px] leading-tight text-center font-bold font-pragmatica transition-colors overflow-hidden',
                  'sm:h-8 sm:min-h-0 sm:px-2 sm:py-0 sm:flex-row sm:gap-1.5 sm:text-sm',
                  isActive('/statistics')
                    ? 'bg-violet-500/60 text-white'
                    : 'bg-neutral-200/40 text-white'
                )}
              >
                <BarChart3 className="w-3.5 h-3.5 sm:w-4 sm:h-4 shrink-0" />
                <span className="max-w-full break-words">Статистика</span>
              </Link>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <Link
                to="/subscription"
                className={cn(
                  'min-h-12 px-1 py-1 flex flex-col items-center justify-center gap-0.5 rounded-lg text-[10px] leading-tight text-center font-bold font-pragmatica transition-colors overflow-hidden',
                  'sm:h-8 sm:min-h-0 sm:px-2 sm:py-0 sm:flex-row sm:gap-1.5 sm:text-sm',
                  isActive('/subscription')
                    ? 'bg-violet-500/60 text-white'
                    : 'bg-neutral-200/40 text-white'
                )}
              >
                <Crown className="w-3.5 h-3.5 sm:w-4 sm:h-4 shrink-0" />
                <span className="max-w-full break-words">Подписка</span>
              </Link>
              <Link
                to="/products"
                className={cn(
                  'min-h-12 px-1 py-1 flex flex-col items-center justify-center gap-0.5 rounded-lg text-[10px] leading-tight text-center font-bold font-pragmatica transition-colors overflow-hidden',
                  'sm:h-8 sm:min-h-0 sm:px-2 sm:py-0 sm:flex-row sm:gap-1.5 sm:text-sm',
                  isActive('/products')
                    ? 'bg-violet-500/60 text-white'
                    : 'bg-neutral-200/40 text-white'
                )}
              >
                <Package className="w-3.5 h-3.5 sm:w-4 sm:h-4 shrink-0" />
                <span className="max-w-full break-words">Доп. товары</span>
              </Link>
            </div>
          </nav>
        </div>

        {/* Page Content */}
        <main className="flex-1 p-4 md:p-6 pb-20 md:pb-6 overflow-x-auto">
          {children}
        </main>
      </div>

      {/* Глобальные кнопки: переход в группу и техподдержку */}
      <div className="fixed bottom-4 right-4 flex flex-col items-center gap-3 z-50">
        {floatExpanded && (
          <>
            <a
              href={import.meta.env.VITE_TELEGRAM_GROUP_URL || '#'}
              target="_blank"
              rel="noopener noreferrer"
              className="w-12 h-12 md:w-14 md:h-14 bg-violet-500/50 hover:bg-violet-500/70 rounded-full backdrop-blur-sm flex items-center justify-center transition-colors"
              aria-label="Группа"
            >
              <Users className="w-5 h-5 md:w-6 md:h-6 text-white" />
            </a>
            <a
              href={import.meta.env.VITE_TELEGRAM_SUPPORT_URL || '#'}
              target="_blank"
              rel="noopener noreferrer"
              className="w-12 h-12 md:w-14 md:h-14 bg-violet-500/50 hover:bg-violet-500/70 rounded-full backdrop-blur-sm flex items-center justify-center transition-colors"
              aria-label="Техподдержка"
            >
              <HelpCircle className="w-5 h-5 md:w-6 md:h-6 text-white" />
            </a>
          </>
        )}
        <button
          onClick={() => setFloatExpanded((v) => !v)}
          className="w-12 h-12 md:w-14 md:h-14 bg-violet-500/60 hover:bg-violet-500/80 rounded-full backdrop-blur-sm flex items-center justify-center transition-colors shadow-lg"
          aria-label="Меню"
        >
          {floatExpanded
            ? <ChevronDown className="w-5 h-5 md:w-6 md:h-6 text-white" />
            : <ChevronUp className="w-5 h-5 md:w-6 md:h-6 text-white" />}
        </button>
      </div>
    </div>
  )
}

export default Layout
