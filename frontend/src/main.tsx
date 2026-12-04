import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
// Self-hosted IBM Plex (SIL OFL 1.1), latin subset only: the weights the UI
// uses. Bundled by Vite and served from 'self', so the CSP needs no change.
import '@fontsource/ibm-plex-sans/latin-400.css'
import '@fontsource/ibm-plex-sans/latin-500.css'
import '@fontsource/ibm-plex-sans/latin-600.css'
import '@fontsource/ibm-plex-mono/latin-400.css'
import './index.css'
import { Root } from './Root.tsx'

// Root renders the app, or the owner's admin page at `#admin` (#185).
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
)
