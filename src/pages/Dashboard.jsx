import { useEffect, useMemo, useState } from 'react'

import { api } from '../utils/api'

const formatTradeTime = (value) => {
  if (!value) return '--'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '--'
  return date.toLocaleString('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

const normalizePair = (value) => {
  const pair = String(value || '--').trim()
  if (!pair) return '--'
  return pair.replace('_', '/')
}

const Dashboard = () => {
  const [rows, setRows] = useState([])

  useEffect(() => {
    let active = true

    const loadRows = async () => {
      try {
        const data = await api.get('/api/stats/positions')
        if (!active) return
        setRows(Array.isArray(data?.rows) ? data.rows : [])
      } catch {
        if (!active) return
        setRows([])
      }
    }

    loadRows()
    return () => {
      active = false
    }
  }, [])

  const successfulByPair = useMemo(() => {
    const map = {}
    rows.forEach((row) => {
      const pair = normalizePair(row?.symbol)
      const pnl = Number(row?.realized_pnl || 0)
      if (pnl > 0) {
        map[pair] = (map[pair] || 0) + 1
      }
    })
    return map
  }, [rows])

  return (
    <div className="w-full bg-zinc-900">
      {/* Таблица текущих операций: время сделки, торговая пара, кол-во успешных сигналов */}
      <div className="w-full flex flex-col items-center">
        <h2 className="md:hidden text-sm font-bold font-pragmatica text-white mb-4">Текущие операции</h2>
        <div className="w-full md:max-w-[1052px] bg-zinc-300/10 border-2 md:border-4 border-zinc-400 rounded-sm md:rounded-none overflow-hidden">
          <div className="grid grid-cols-3 text-xs md:text-xl font-bold font-pragmatica text-white bg-zinc-900">
            <div className="py-2 px-2 text-center">Время сделки</div>
            <div className="py-2 px-2 text-center">Пара</div>
            <div className="py-2 px-2 text-center">Успешных сигналов</div>
          </div>

          {rows.length === 0 ? (
            <div className="py-8 text-center text-zinc-500 text-xs md:text-base font-pragmatica">
              Нет данных
            </div>
          ) : (
            rows.slice(0, 30).map((row) => {
              const pair = normalizePair(row?.symbol)
              return (
                <div
                  key={row?.id || `${pair}-${row?.closed_at || ''}`}
                  className="grid grid-cols-3 text-[11px] md:text-base font-pragmatica text-white border-b border-zinc-400 last:border-b-0"
                >
                  <div className="py-2 px-2 text-center">{formatTradeTime(row?.closed_at)}</div>
                  <div className="py-2 px-2 text-center">{pair}</div>
                  <div className="py-2 px-2 text-center">{successfulByPair[pair] || 0}</div>
                </div>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}

export default Dashboard
