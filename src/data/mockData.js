// Mock данные для таблиц сделок
export const tradesData = [
  {
    id: 1,
    symbol: 'BTC/USDT',
    type: 'Long',
    entry: 43250.50,
    exit: 43800.00,
    quantity: 0.5,
    profit: 274.75,
    profitPercent: 1.27,
    date: '2024-01-15 14:30:00',
    isProfit: true,
    signalsSuccessCount: 12,
  },
  {
    id: 2,
    symbol: 'ETH/USDT',
    type: 'Short',
    entry: 2650.00,
    exit: 2620.00,
    quantity: 2.0,
    profit: 60.00,
    profitPercent: 1.13,
    date: '2024-01-15 12:15:00',
    isProfit: true,
    signalsSuccessCount: 8,
  },
  {
    id: 3,
    symbol: 'SOL/USDT',
    type: 'Long',
    entry: 98.50,
    exit: 95.20,
    quantity: 10.0,
    profit: -33.00,
    profitPercent: -3.35,
    date: '2024-01-15 10:45:00',
    isProfit: false,
    signalsSuccessCount: 3,
  },
  {
    id: 4,
    symbol: 'BTC/USDT',
    type: 'Short',
    entry: 43500.00,
    exit: 43200.00,
    quantity: 0.3,
    profit: 90.00,
    profitPercent: 0.69,
    date: '2024-01-14 18:20:00',
    isProfit: true,
    signalsSuccessCount: 15,
  },
  {
    id: 5,
    symbol: 'ETH/USDT',
    type: 'Long',
    entry: 2680.00,
    exit: 2650.00,
    quantity: 1.5,
    profit: -45.00,
    profitPercent: -1.12,
    date: '2024-01-14 16:10:00',
    isProfit: false,
    signalsSuccessCount: 2,
  },
  {
    id: 6,
    symbol: 'ADA/USDT',
    type: 'Long',
    entry: 0.52,
    exit: 0.55,
    quantity: 1000.0,
    profit: 30.00,
    profitPercent: 5.77,
    date: '2024-01-14 14:00:00',
    isProfit: true,
    signalsSuccessCount: 10,
  },
  {
    id: 7,
    symbol: 'DOGE/USDT',
    type: 'Short',
    entry: 0.085,
    exit: 0.088,
    quantity: 5000.0,
    profit: -15.00,
    profitPercent: -3.53,
    date: '2024-01-14 11:30:00',
    isProfit: false,
    signalsSuccessCount: 1,
  },
  {
    id: 8,
    symbol: 'BTC/USDT',
    type: 'Long',
    entry: 43000.00,
    exit: 43600.00,
    quantity: 0.4,
    profit: 240.00,
    profitPercent: 1.40,
    date: '2024-01-13 20:15:00',
    isProfit: true,
    signalsSuccessCount: 9,
  },
]

// Mock данные для аккаунтов
export const accountsData = [
  {
    id: 1,
    name: 'Аккаунт 1',
    uid: 'mx467gy78549vPot522utgn430grfd',
    accessKey: 'mx0pglRefNmy8k',
    secretKey: 'ofn345bfj976hvud567ifvey79867ew',
    proxy: 'user39307\nnkpky1c\n128.56.190.44\n7865',
    balance: 234.6,
  },
  {
    id: 2,
    name: 'Аккаунт 2',
    uid: 'mx467gy78549vPot522utgn430grfd',
    accessKey: 'mx0pglRefNmy8k',
    secretKey: 'ofn345bfj976hvud567ifvey79867ew',
    proxy: 'user39307\nnkpky1c\n128.56.190.44\n7865',
    balance: 544.6,
  },
]

// Mock данные для настроек копитрейдинга
export const copytradingSettings = {
  leverage: 10,
  amount: 1000,
  stopLoss: 2.0,
  takeProfit: 5.0,
  delay: 'low',
}

// Mock данные для результатов сделок (Dashboard)
export const dealsResults = [
  {
    id: 1,
    account: 'mx467gy78549vPot522utgn430grfd',
    coin: 'FLOW',
    pnl: 0.87,
    isProfit: true,
  },
  {
    id: 2,
    account: 'mx420py73569vPot522ytiroedl8659',
    coin: 'BTC',
    pnl: -0.07,
    isProfit: false,
  },
  {
    id: 3,
    account: 'mx123ab456cd789ef012gh345ij678kl',
    coin: 'ETH',
    pnl: 2.15,
    isProfit: true,
  },
  {
    id: 4,
    account: 'mx789xy123ab456cd789ef012gh345ij',
    coin: 'SOL',
    pnl: -1.23,
    isProfit: false,
  },
]

// Данные для PNL day
export const pnlDayData = {
  amount: 0,
  percent: 0,
}

// Данные для статистики (график доходов/расходов)
export const statisticsData = {
  total: 23652,
  chartData: [
    { day: 'Пн', profit: 1.5, loss: 0 },
    { day: 'Вт', profit: 24, loss: 0 },
    { day: 'Ср', loss: 16, profit: 0 },
    { day: 'Чт', profit: 32, loss: 0 },
    { day: 'Пт', loss: 7, profit: 0 },
    { day: 'Сб', profit: 60, loss: 0 },
    { day: 'Вс', profit: 80, loss: 0 },
  ],
}

// Данные для подписки (тарифы)
export const subscriptionPlans = [
  { id: 1, accounts: '5 аккаунтов', price: '90$/мес.', pricePerAccount: null },
  { id: 2, accounts: '10 аккаунтов', price: '160$/мес.', pricePerAccount: null },
  { id: 3, accounts: '15 аккаунтов', price: '200$/мес.', pricePerAccount: null },
  { id: 4, accounts: '25 аккаунтов', price: '300$/мес.', pricePerAccount: null },
  { id: 5, accounts: '+ доп. акк', price: '18$/мес.', pricePerAccount: null },
  { id: 6, accounts: '50+ аккаунтов', price: '11$/акк', pricePerAccount: '11$/акк' },
  { id: 7, accounts: '100+ аккаунтов', price: '10$/акк', pricePerAccount: '10$/акк' },
]

