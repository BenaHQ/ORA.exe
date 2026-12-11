import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter'
import '@fontsource-variable/space-grotesk'
import '@fontsource/jetbrains-mono/400.css'
import '@fontsource/jetbrains-mono/600.css'
import './styles.css'
import { applyAppearance } from './appearance'
import { AppProvider } from './store'
import App from './App'

applyAppearance()

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <AppProvider><App /></AppProvider>
  </StrictMode>,
)
