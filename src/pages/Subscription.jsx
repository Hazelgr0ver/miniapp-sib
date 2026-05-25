import { useState } from 'react'
import { Link } from 'react-router-dom'

const MAX_ACCOUNTS = 250
const SLIDER_STEPS = 1000

// Пiecewise маппинг:
// 0–30% слайдера → 1–15 аккаунтов (линейно, первые 3 метки равноудалены)
// 30–100% слайдера → 15–250 аккаунтов (квадратично, метки расходятся)
function sliderToAccounts(val) {
  const t = val / SLIDER_STEPS
  if (t <= 0.30) {
    return Math.round(1 + (t / 0.30) * 14)
  }
  const s = (t - 0.30) / 0.70
  return Math.round(15 + s * s * 235)
}

function accountsToSlider(n) {
  const clamped = Math.max(1, Math.min(MAX_ACCOUNTS, n))
  if (clamped <= 15) {
    return Math.round(((clamped - 1) / 14) * 0.30 * SLIDER_STEPS)
  }
  return Math.round((0.30 + 0.70 * Math.sqrt((clamped - 15) / 235)) * SLIDER_STEPS)
}

function calculatePrice(n) {
  if (n <= 5) return 90
  if (n <= 10) return 160
  if (n <= 15) return 200
  if (n <= 25) return 300
  if (n <= 50) return 300 + (n - 25) * 18
  if (n <= 100) return 750 + (n - 50) * 11
  return 1300 + (n - 100) * 10
}

function accountsToPlanId(n) {
  if (n <= 5) return 1
  if (n <= 10) return 2
  if (n <= 15) return 3
  if (n <= 25) return 4
  if (n <= 50) return 5
  if (n <= 100) return 6
  return 7
}

function accountsLabel(n) {
  if (n % 10 === 1 && n % 100 !== 11) return `${n} аккаунт`
  if ([2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100)) return `${n} аккаунта`
  return `${n} аккаунтов`
}

// Позиции меток: первые 3 равноудалены (10%, 20%, 30%), остальные по квадратичной кривой
const MARKS = [
  { n: 5,   pct: 0.10 },
  { n: 10,  pct: 0.20 },
  { n: 15,  pct: 0.30 },
  { n: 25,  pct: 0.30 + 0.70 * Math.sqrt(10 / 235) },
  { n: 50,  pct: 0.30 + 0.70 * Math.sqrt(35 / 235) },
  { n: 100, pct: 0.30 + 0.70 * Math.sqrt(85 / 235) },
  { n: 250, pct: 1.00 },
]

const TIERS = [
  { range: '1–5',    price: '$90' },
  { range: '6–10',   price: '$160' },
  { range: '11–15',  price: '$200' },
  { range: '16–25',  price: '$300' },
  { range: '26–50',  price: '$18/акк' },
  { range: '51–100', price: '$11/акк' },
  { range: '101+',   price: '$10/акк' },
]

const Subscription = () => {
  const [sliderVal, setSliderVal] = useState(0)
  const [inputStr, setInputStr] = useState('1')

  const accounts = sliderToAccounts(sliderVal)
  const price = calculatePrice(accounts)
  const thumbPct = sliderVal / SLIDER_STEPS

  const handleSliderChange = e => {
    const val = Number(e.target.value)
    setSliderVal(val)
    setInputStr(String(sliderToAccounts(val)))
  }

  const handleInputChange = e => {
    const raw = e.target.value
    setInputStr(raw)
    const n = parseInt(raw, 10)
    if (!isNaN(n) && n >= 1 && n <= MAX_ACCOUNTS) {
      setSliderVal(accountsToSlider(n))
    }
  }

  return (
    <div className="w-full bg-zinc-900 px-4 pt-6">

      {/* Slider + Price box */}
      <div className="flex items-center gap-4">

        {/* Horizontal slider with tooltip and tick marks */}
        <div className="flex-1 relative pt-9">
          {/* Tooltip above thumb */}
          <div
            className="absolute top-0 bg-violet-600 text-white text-xs font-bold px-2 py-0.5 rounded-md pointer-events-none z-10 -translate-x-1/2 whitespace-nowrap"
            style={{ left: `clamp(14px, ${thumbPct * 100}%, calc(100% - 14px))` }}
          >
            {accounts}
            <div
              className="absolute left-1/2 -translate-x-1/2 top-full w-0 h-0"
              style={{
                borderLeft: '4px solid transparent',
                borderRight: '4px solid transparent',
                borderTop: '4px solid #7c3aed',
              }}
            />
          </div>

          <input
            type="range"
            min={0}
            max={SLIDER_STEPS}
            value={sliderVal}
            onChange={handleSliderChange}
            className="w-full"
            style={{ accentColor: '#8b5cf6', cursor: 'pointer' }}
          />

          {/* Tick marks */}
          <div className="relative w-full" style={{ height: 28 }}>
            {MARKS.map(mark => {
              const active = accounts >= mark.n
              const color = active ? '#a78bfa' : '#52525b'
              return (
                <div
                  key={mark.n}
                  className="absolute flex flex-col items-center"
                  style={{ left: `${mark.pct * 100}%`, transform: 'translateX(-50%)', top: 0 }}
                >
                  <div style={{ width: 1, height: 6, backgroundColor: color }} />
                  <span style={{ fontSize: 8, color, whiteSpace: 'nowrap', marginTop: 2 }}>
                    {mark.n}
                  </span>
                </div>
              )
            })}
          </div>
        </div>

        {/* Price box */}
        <div className="w-36 h-36 bg-zinc-800 rounded-2xl border border-zinc-700 flex flex-col items-center justify-center gap-1.5 flex-shrink-0">
          <span className="text-zinc-400 text-xs">в месяц</span>
          <span className="text-white text-4xl font-bold leading-none">${price}</span>
          <span className="text-zinc-500 text-xs mt-1">{accountsLabel(accounts)}</span>
        </div>
      </div>

      {/* Manual account input */}
      <div className="mt-3 flex items-center gap-3">
        <span className="text-zinc-400 text-sm">Количество аккаунтов:</span>
        <input
          type="number"
          min={1}
          max={MAX_ACCOUNTS}
          value={inputStr}
          onChange={handleInputChange}
          className="w-20 bg-zinc-800 border border-zinc-600 rounded-lg px-2 py-1 text-white text-sm text-center focus:outline-none focus:border-violet-500 transition-colors"
        />
      </div>

      {/* Disclaimer */}
      <p className="mt-3 text-zinc-500 text-xs leading-relaxed">
        * Итоговая цена зависит от количества аккаунтов и рассчитывается по тарифной сетке ниже.
      </p>

      {/* Pricing table */}
      <div className="mt-3 rounded-xl overflow-hidden border border-zinc-700">
        <div
          className="grid border-b border-zinc-700 bg-zinc-800"
          style={{ gridTemplateColumns: `repeat(${TIERS.length}, 1fr)` }}
        >
          {TIERS.map(t => (
            <div
              key={t.range}
              className="text-center text-white font-bold py-3 border-r border-zinc-700 last:border-r-0 text-[9px] xs:text-xs"
            >
              {t.range}
            </div>
          ))}
        </div>
        <div
          className="grid"
          style={{ gridTemplateColumns: `repeat(${TIERS.length}, 1fr)` }}
        >
          {TIERS.map(t => (
            <div
              key={t.range}
              className="text-center text-violet-400 font-semibold py-3 border-r border-zinc-700 last:border-r-0 text-[9px] xs:text-xs"
            >
              {t.price}
            </div>
          ))}
        </div>
      </div>

      {/* Purchase button */}
      <Link
        to={`/payment/custom?accounts=${accounts}&price=${price}&planId=${accountsToPlanId(accounts)}`}
        className="mt-5 mb-2 flex items-center justify-center w-full h-12 bg-violet-500/40 hover:bg-violet-500/60 active:scale-95 transition-all rounded-2xl"
      >
        <span className="text-white font-bold text-base font-pragmatica">
          Приобрести — ${price}/мес.
        </span>
      </Link>

    </div>
  )
}

export default Subscription
