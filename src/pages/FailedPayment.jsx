import { useNavigate } from 'react-router-dom'

const FailedPayment = () => {
  const navigate = useNavigate()

  return (
    <div className="w-full bg-zinc-900 text-white rounded-2xl border border-zinc-700/50 p-4 md:p-8">
      <h1 className="text-xl md:text-2xl font-bold font-pragmatica">Оплата не завершена</h1>

      <div className="mt-4 p-3 rounded-xl border border-red-500/40 bg-red-500/10 text-red-200 text-sm">
        Платеж был отменен или не прошел. Попробуйте снова.
      </div>

      <div className="mt-6 flex gap-3">
        <button
          onClick={() => navigate('/subscription')}
          className="px-4 h-10 rounded-xl bg-violet-500/50 hover:bg-violet-500/70 transition-colors"
        >
          Вернуться к тарифам
        </button>
        <button
          onClick={() => navigate('/')}
          className="px-4 h-10 rounded-xl bg-zinc-700/70 hover:bg-zinc-600/70 transition-colors"
        >
          На главную
        </button>
      </div>
    </div>
  )
}

export default FailedPayment
