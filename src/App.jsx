import { BrowserRouter as Router, Routes, Route } from 'react-router-dom'
import { AuthProvider, useAuth } from './context/AuthContext'
import Layout from './components/Layout'
import Dashboard from './pages/Dashboard'
import Trading from './pages/Trading'
import Accounts from './pages/Accounts'
import Statistics from './pages/Statistics'
import Subscription from './pages/Subscription'
import Products from './pages/Products'
import Settings from './pages/Settings'
import Login from './pages/Login'
import Calendar from './pages/Calendar'
import Payment from './pages/Payment'
import SuccessfulPayment from './pages/SuccessfulPayment'
import FailedPayment from './pages/FailedPayment'

function ProtectedApp() {
  const { user, loading } = useAuth()

  if (loading) return null

  if (!user) return <Login />

  return (
    <Layout>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/trading" element={<Trading />} />
        <Route path="/accounts" element={<Accounts />} />
        <Route path="/statistics" element={<Statistics />} />
        <Route path="/subscription" element={<Subscription />} />
        <Route path="/payment/:planId" element={<Payment />} />
        <Route path="/successful-payment" element={<SuccessfulPayment />} />
        <Route path="/failed-payment" element={<FailedPayment />} />
        <Route path="/products" element={<Products />} />
        <Route path="/settings" element={<Settings />} />
        <Route path="/calendar" element={<Calendar />} />
        <Route path="*" element={<Dashboard />} />
      </Routes>
    </Layout>
  )
}

function App() {
  return (
    <AuthProvider>
      <Router>
        <ProtectedApp />
      </Router>
    </AuthProvider>
  )
}

export default App
