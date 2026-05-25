const buildTelegramLink = (payload) => {
  const base = import.meta.env.VITE_TELEGRAM_BOT_URL
  if (!base) return '#'
  // Используем start-параметр для передачи типа запрос
  const url = new URL(base)
  if (!url.searchParams.has('start')) url.searchParams.set('start', payload)
  return url.toString()
}

const Products = () => {
  return (
    <div className="w-full bg-zinc-900 min-h-screen flex flex-col items-center py-8">
      <h1 className="text-3xl md:text-5xl font-bold font-pragmatica text-white mb-8">Доп. товары</h1>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-8 w-full max-w-4xl">
        {/* Перелив */}
        <div className="bg-zinc-800 rounded-xl p-6 flex flex-col items-start shadow-lg">
          <h2 className="text-xl md:text-2xl font-bold text-white mb-2">Перелив</h2>
          <p className="text-gray-300 mb-4">Услуга по переливу средств между аккаунтами</p>
          <a href={buildTelegramLink('transfer_service')} target="_blank" rel="noopener noreferrer" className="bg-violet-500 hover:bg-violet-600 text-white font-bold py-2 px-6 rounded-xl transition">Приобрести</a>
        </div>
      </div>
    </div>
  )
}

export default Products

