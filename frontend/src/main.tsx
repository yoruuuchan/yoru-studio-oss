import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App.tsx'
import './tokens.css'
import './app.css'
import { initTheme } from './theme'

// akari (light) / yoru (dark). initTheme reads localStorage; if the user
// hasn't chosen yet it follows prefers-color-scheme and listens for OS
// changes. As soon as the user clicks the toggle in the app bar or login
// card, the choice is pinned in localStorage and the OS is ignored.
initTheme()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
