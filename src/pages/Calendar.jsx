import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, Link } from 'react-router-dom'
import { ArrowLeft, CalendarDays } from 'lucide-react'
import { Button } from '../components/ui/Button'

const DAY_NAMES = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
const TOTAL_MONTHS = 13
const START_OFFSET_MONTHS = 1

const monthLabel = (year, month) => {
  const text = new Date(year, month - 1, 1).toLocaleDateString('ru-RU', {
    month: 'long',
    year: 'numeric',
  })
  return text.charAt(0).toUpperCase() + text.slice(1)
}

const buildMonthOptions = (total = TOTAL_MONTHS) => {
  const now = new Date()
  const anchor = new Date(now.getFullYear(), now.getMonth() + START_OFFSET_MONTHS, 1)
  return Array.from({ length: total }, (_, index) => {
    const date = new Date(anchor.getFullYear(), anchor.getMonth() - index, 1)
    return {
      key: `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`,
      year: date.getFullYear(),
      month: date.getMonth() + 1,
      label: monthLabel(date.getFullYear(), date.getMonth() + 1),
    }
  })
}

const normalizeDate = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate())

const toDateParam = (date) => {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

const formatDate = (date) => {
  const day = String(date.getDate()).padStart(2, '0')
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const year = date.getFullYear()
  return `${day}.${month}.${year}`
}

const getWeekdayIndexMonStart = (date) => {
  const jsDay = date.getDay()
  return jsDay === 0 ? 6 : jsDay - 1
}

const buildMonthDays = (year, month) => {
  const daysInMonth = new Date(year, month, 0).getDate()
  return Array.from({ length: daysInMonth }, (_, index) => new Date(year, month - 1, index + 1))
}

const isSameDay = (left, right) => (
  !!left &&
  !!right &&
  left.getFullYear() === right.getFullYear() &&
  left.getMonth() === right.getMonth() &&
  left.getDate() === right.getDate()
)

const isDayInRange = (day, startDate, endDate) => {
  if (!startDate) return false
  if (!endDate) return isSameDay(day, startDate)
  const ts = day.getTime()
  return ts >= startDate.getTime() && ts <= endDate.getTime()
}

const MonthCard = ({ option, startDate, endDate, onPickDay }) => {
  const firstDay = new Date(option.year, option.month - 1, 1)
  const leadingEmptyCells = getWeekdayIndexMonStart(firstDay)
  const days = buildMonthDays(option.year, option.month)
  const trailingEmptyCells = Math.max(0, 42 - leadingEmptyCells - days.length)
  const today = normalizeDate(new Date())

  return (
    <div className="rounded-xl border border-zinc-600 bg-zinc-900/60 p-3">
      <div className="text-white text-sm md:text-base font-bold font-pragmatica mb-2">
        {option.label}
      </div>

      <div className="grid grid-cols-7 gap-1 mb-1">
        {DAY_NAMES.map((name) => (
          <div
            key={`${option.key}-day-name-${name}`}
            className="text-center text-[10px] md:text-xs text-zinc-400 font-pragmatica"
          >
            {name}
          </div>
        ))}
      </div>

      <div className="grid grid-cols-7 gap-1">
        {Array.from({ length: leadingEmptyCells }).map((_, index) => (
          <div key={`${option.key}-empty-${index}`} />
        ))}

        {days.map((day) => {
          const normalizedDay = normalizeDate(day)
          const inRange = isDayInRange(normalizedDay, startDate, endDate)
          const isStart = isSameDay(normalizedDay, startDate)
          const isEnd = isSameDay(normalizedDay, endDate)
          const isToday = isSameDay(normalizedDay, today)

          let className = 'bg-zinc-700/50 text-zinc-100 hover:bg-zinc-600/70 border border-zinc-600/40'

          if (inRange) {
            className = 'bg-violet-500/30 text-white border border-violet-300/40'
          }
          if (isStart || isEnd) {
            className = 'bg-violet-500/60 text-white border border-violet-200/70 font-bold'
          }
          if (isToday && !inRange && !isStart && !isEnd) {
            className = 'bg-red-500/35 text-white border border-red-300/80 font-bold'
          }
          if (isToday) {
            className = `${className} ring-1 ring-red-300/80`
          }

          return (
            <button
              key={`${option.key}-${day.getDate()}`}
              type="button"
              onClick={() => onPickDay(normalizedDay)}
              className={`h-8 rounded-lg text-xs md:text-sm font-pragmatica transition-colors ${className}`}
            >
              {day.getDate()}
            </button>
          )
        })}

        {Array.from({ length: trailingEmptyCells }).map((_, index) => (
          <div key={`${option.key}-tail-empty-${index}`} />
        ))}
      </div>
    </div>
  )
}

const Calendar = () => {
  const navigate = useNavigate()
  const monthOptions = useMemo(() => buildMonthOptions(), [])
  const monthListRef = useRef(null)

  const [startDate, setStartDate] = useState(null)
  const [endDate, setEndDate] = useState(null)
  const scrollMonths = useMemo(() => [...monthOptions].reverse(), [monthOptions])

  useEffect(() => {
    const node = monthListRef.current
    if (!node) return
    node.scrollTop = node.scrollHeight
  }, [])

  const handlePickDay = (pickedDate) => {
    if (!startDate) {
      setStartDate(pickedDate)
      setEndDate(null)
      return
    }

    if (!endDate) {
      if (pickedDate.getTime() >= startDate.getTime()) {
        setEndDate(pickedDate)
      } else {
        setEndDate(startDate)
        setStartDate(pickedDate)
      }
      return
    }

    setStartDate(pickedDate)
    setEndDate(null)
  }

  const applyFilter = () => {
    const from = startDate || endDate
    const to = endDate || startDate

    if (!from || !to) {
      return
    }

    const normalizedFrom = normalizeDate(from)
    const normalizedTo = normalizeDate(to)
    const rangeStart = normalizedFrom.getTime() <= normalizedTo.getTime() ? normalizedFrom : normalizedTo
    const rangeEnd = normalizedFrom.getTime() <= normalizedTo.getTime() ? normalizedTo : normalizedFrom

    navigate(`/statistics?filter=range&from=${toDateParam(rangeStart)}&to=${toDateParam(rangeEnd)}`)
  }

  const selectedPeriodText = (() => {
    if (!startDate && !endDate) {
      return 'Период не выбран'
    }
    if (startDate && !endDate) {
      return `${formatDate(startDate)} - ${formatDate(startDate)}`
    }
    return `${formatDate(startDate)} - ${formatDate(endDate)}`
  })()

  return (
    <div className="w-full bg-zinc-900">
      <div className="flex justify-end px-4 md:px-6 pt-4">
        <Link to="/statistics" className="inline-flex items-center gap-1 text-white text-sm font-bold font-pragmatica">
          <ArrowLeft className="w-4 h-4" />
          <span>Назад</span>
        </Link>
      </div>

      <div className="px-4 md:px-6 pb-4">
        <div className="flex items-center gap-2 mb-4">
          <CalendarDays className="w-5 h-5 text-violet-300" />
          <h1 className="text-white text-lg md:text-2xl font-bold font-pragmatica">Фильтр статистики</h1>
        </div>

        <div className="rounded-xl border border-zinc-600 bg-zinc-900/60 p-3 md:p-4 mt-4">
          <div className="mb-3">
            <div className="text-zinc-300 text-xs md:text-sm font-pragmatica">
              Календарь ({TOTAL_MONTHS} мес.)
            </div>
            <div className="text-zinc-500 text-[11px] md:text-xs font-pragmatica mt-1">
              Листай вверх, чтобы выбрать прошлые месяцы
            </div>
          </div>

          <div className="text-zinc-400 text-xs md:text-sm font-pragmatica mb-3">
            Текущий выбор: {selectedPeriodText}
          </div>

          <div ref={monthListRef} className="h-[32rem] md:h-[35rem] overflow-y-auto pr-1">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {scrollMonths.map((option) => (
                <MonthCard
                  key={option.key}
                  option={option}
                  startDate={startDate}
                  endDate={endDate}
                  onPickDay={handlePickDay}
                />
              ))}
            </div>
          </div>
        </div>

        <div className="mt-5">
          <Button
            className="w-full md:w-auto disabled:opacity-50 disabled:cursor-not-allowed"
            disabled={!startDate && !endDate}
            onClick={applyFilter}
          >
            Применить фильтр
          </Button>
        </div>
      </div>
    </div>
  )
}

export default Calendar
