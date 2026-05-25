import { useState, useEffect } from 'react'
import { api } from '../../utils/api'

/**
 * Общий PnL-блок: показывает суммарный реализованный PnL (USDT) и ROI%.
 * Используется на Dashboard, Accounts, Statistics, Subscription, Calendar.
 * Обновляется каждые 30 секунд автоматически.
 */
const PnlHeader = () => {
  const [pnl, setPnl] = useState({ realized_pnl: 0, roi_percent: 0 })

  useEffect(() => {
    const load = () => api.get('/api/stats/pnl').then(setPnl).catch(() => {})
    load()
    const interval = setInterval(load, 30_000)
    return () => clearInterval(interval)
  }, [])

  const isPositive = pnl.realized_pnl >= 0

  return (
    <div className="relative mb-6 md:mb-8">
      <h1 className="text-center md:text-left text-xl md:text-4xl font-bold font-pragmatica text-white leading-tight md:leading-[69.40px] mb-4 md:mb-0">
        PNL
      </h1>
      <div className="flex gap-2 md:gap-4 justify-center md:justify-start mt-4 md:mt-0">
        <div className="w-20 h-6 md:w-44 md:h-12 bg-white/40 rounded-full relative flex items-center">
          <div className="text-right text-xs md:text-2xl font-bold font-despair leading-3 md:leading-6 text-white absolute left-[14px] md:left-[28.58px] top-[5px] md:top-[10.21px]">
            {pnl.realized_pnl.toLocaleString('ru-RU', { minimumFractionDigits: 2 })}
          </div>
          <div className="text-right text-[7.15px] md:text-sm font-bold font-despair leading-3 md:leading-6 text-white absolute left-[55px] md:left-[112.27px] top-[6px] md:top-[12.25px]">
            USDT
          </div>
        </div>
        <div className={`w-14 h-6 md:w-28 md:h-12 rounded-full relative flex items-center ${isPositive ? 'bg-green-400/30' : 'bg-red-300/40'}`}>
          <div className="text-right text-xs md:text-2xl font-bold font-despair leading-3 md:leading-6 text-white absolute left-[4px] md:left-[8.17px] top-[5px] md:top-[10.21px]">
            {pnl.roi_percent > 0 ? '+' : ''}{pnl.roi_percent.toLocaleString('ru-RU', { minimumFractionDigits: 2 })}
          </div>
          <div className="text-right text-xs md:text-2xl font-bold font-despair leading-3 md:leading-6 text-white absolute left-[39px] md:left-[79.61px] top-[5px] md:top-[10.21px]">
            %
          </div>
        </div>
      </div>
    </div>
  )
}

export default PnlHeader
