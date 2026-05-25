import { useState } from 'react'
import { Input, Select } from '../components/ui/Input'
import { Button } from '../components/ui/Button'
import { Upload, Download } from 'lucide-react'
import { copytradingSettings } from '../data/mockData'

const Settings = () => {
  const [settings, setSettings] = useState(copytradingSettings)
  const [keysCsv, setKeysCsv] = useState([])
  const [proxiesCsv, setProxiesCsv] = useState([])

  const handleInputChange = (field, value) => {
    setSettings(prev => ({ ...prev, [field]: value }))
  }

  const parseCsv = (text) => {
    // Простой CSV парсер: разделитель по запятой или точке с запятой, поддержка новых строк
    const lines = text.trim().split(/\r?\n/)
    return lines.map(line => line.split(/[;,]/).map(cell => cell.trim()))
  }

  const handleCsvUpload = (type, file) => {
    if (!file) return
    const reader = new FileReader()
    reader.onload = (e) => {
      const text = e.target.result
      const rows = parseCsv(text)
      if (type === 'keys') setKeysCsv(rows)
      if (type === 'proxies') setProxiesCsv(rows)
      console.log(`[CSV][${type}]`, rows)
    }
    reader.readAsText(file)
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold font-despair mb-2">Settings</h1>
        <p className="text-gray-400">Настройки копитрейдинга</p>
      </div>

      {/* Настройки копитрейдинга */}
      <div className="bg-gray-800 rounded-lg p-6 border-2 border-border-gray space-y-4">
        <h2 className="text-xl font-semibold mb-4">Копитрейдинг</h2>
        
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="block text-sm text-gray-400 mb-2">Плечо</label>
            <Input
              type="number"
              value={settings.leverage}
              onChange={(e) => handleInputChange('leverage', parseInt(e.target.value))}
              placeholder="Введите плечо"
            />
          </div>

          <div>
            <label className="block text-sm text-gray-400 mb-2">Сумма</label>
            <Input
              type="number"
              value={settings.amount}
              onChange={(e) => handleInputChange('amount', parseInt(e.target.value))}
              placeholder="Введите сумму"
            />
          </div>

          <div>
            <label className="block text-sm text-gray-400 mb-2">Stop Loss (%)</label>
            <Input
              type="number"
              step="0.1"
              value={settings.stopLoss}
              onChange={(e) => handleInputChange('stopLoss', parseFloat(e.target.value))}
              placeholder="Введите SL"
            />
          </div>

          <div>
            <label className="block text-sm text-gray-400 mb-2">Take Profit (%)</label>
            <Input
              type="number"
              step="0.1"
              value={settings.takeProfit}
              onChange={(e) => handleInputChange('takeProfit', parseFloat(e.target.value))}
              placeholder="Введите TP"
            />
          </div>

          <div className="md:col-span-2">
            <label className="block text-sm text-gray-400 mb-2">Задержка</label>
            <Select
              value={settings.delay}
              onChange={(e) => handleInputChange('delay', e.target.value)}
            >
              <option value="low">Низкая</option>
              <option value="medium">Средняя</option>
              <option value="high">Высокая</option>
            </Select>
          </div>
        </div>

        <div className="pt-4">
          <Button>Сохранить настройки</Button>
        </div>
      </div>

      {/* CSV загрузка */}
      <div className="bg-gray-800 rounded-lg p-6 border-2 border-border-gray space-y-4">
        <h2 className="text-xl font-semibold mb-4">CSV файлы</h2>
        
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="space-y-2">
            <label className="block text-sm text-gray-400">Ключи</label>
            <div className="flex gap-2 items-center">
              <label className="flex-1">
                <input
                  type="file"
                  accept=".csv"
                  className="hidden"
                  onChange={(e) => handleCsvUpload('keys', e.target.files?.[0])}
                />
                <span className="block">
                  <Button variant="secondary" className="w-full flex items-center justify-center gap-2">
                    <Upload size={18} />
                    Загрузить ключи
                  </Button>
                </span>
              </label>
              <Button variant="secondary" className="flex items-center justify-center gap-2">
                <Download size={18} />
              </Button>
            </div>
            {keysCsv.length > 0 && (
              <div className="text-xs text-gray-400">Загружено строк: {keysCsv.length}</div>
            )}
          </div>

          <div className="space-y-2">
            <label className="block text-sm text-gray-400">Прокси</label>
            <div className="flex gap-2 items-center">
              <label className="flex-1">
                <input
                  type="file"
                  accept=".csv"
                  className="hidden"
                  onChange={(e) => handleCsvUpload('proxies', e.target.files?.[0])}
                />
                <span className="block">
                  <Button variant="secondary" className="w-full flex items-center justify-center gap-2">
                    <Upload size={18} />
                    Загрузить прокси
                  </Button>
                </span>
              </label>
              <Button variant="secondary" className="flex items-center justify-center gap-2">
                <Download size={18} />
              </Button>
            </div>
            {proxiesCsv.length > 0 && (
              <div className="text-xs text-gray-400">Загружено строк: {proxiesCsv.length}</div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

export default Settings

