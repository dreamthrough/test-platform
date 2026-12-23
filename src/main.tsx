import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './styles.css'
import './readability.css'
import './case-workbench.css'

import './reference/tokens.css'
import './reference/app.css'
import './reference/pages.css'
import './reference/platform.css'
import './platform-polish.css'
import './agent-dock.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
