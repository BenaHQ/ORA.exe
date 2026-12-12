import { Eye, Monitor, Moon, RotateCcw, Sun, Type } from 'lucide-react'
import { useApp } from './store'
import { Seg, Switch } from './ui'
import { DEFAULTS, OPTIONS, resetAppearance, setAppearance, useAppearance } from './appearance'

function Row({ title, desc, children }) {
  return (
    <div className="list-row">
      <div className="grow"><div style={{ fontWeight: 500 }}>{title}</div>{desc && <div className="tiny muted">{desc}</div>}</div>
      {children}
    </div>
  )
}

/** Impostazioni > Aspetto: regolazioni di leggibilità, valide su questo dispositivo. */
export default function AppearancePage() {
  const { theme, setTheme } = useApp()
  const a = useAppearance()
  const changed = Object.keys(DEFAULTS).some((k) => k !== 'followSystem' && a[k] !== DEFAULTS[k])
  const themeValue = a.followSystem ? 'system' : theme
  const pickTheme = (v) => {
    if (v === 'system') setAppearance({ followSystem: true })
    else setTheme(v)
  }
  return (
    <div className="page"><div className="page-inner" style={{ maxWidth: 900 }}>
      <div className="page-h1">Aspetto</div>
      <p className="page-sub">Regola leggibilità e comodità. Le scelte valgono su questo dispositivo e si applicano subito.</p>

      <div className="section-title"><Monitor size={15} /> Interfaccia</div>
      <div className="card" style={{ overflow: 'hidden' }}>
        <Row title="Tema">
          <Seg value={themeValue} onChange={pickTheme} options={[
            { value: 'dark', label: 'Scuro', icon: <Moon size={13} /> }, { value: 'light', label: 'Chiaro', icon: <Sun size={13} /> },
            { value: 'system', label: 'Come Windows', icon: <Monitor size={13} /> }]} />
        </Row>
        <Row title="Scala dell'interfaccia" desc="Ingrandisce o rimpicciolisce tutta l'app: testi, pulsanti e pannelli.">
          <Seg value={a.scale} onChange={(v) => setAppearance({ scale: v })} options={OPTIONS.scale.map((v) => ({ value: v, label: `${v}%` }))} />
        </Row>
        <Row title="Carattere" desc="Inter è quello di Lumen; quello di sistema è il Segoe UI di Windows.">
          <Seg value={a.font} onChange={(v) => setAppearance({ font: v })} options={OPTIONS.font} />
        </Row>
        <Row title="Contrasto elevato" desc="Testi secondari, icone e bordi più marcati.">
          <Switch on={a.contrast === 'high'} onChange={(v) => setAppearance({ contrast: v ? 'high' : 'normal' })} />
        </Row>
        <Row title="Riduci le animazioni" desc="Niente dissolvenze e movimenti. Vale anche se le animazioni sono spente in Windows.">
          <Switch on={a.motion === 'reduced'} onChange={(v) => setAppearance({ motion: v ? 'reduced' : 'normal' })} />
        </Row>
      </div>

      <div className="section-title"><Type size={15} /> Conversazione</div>
      <div className="card" style={{ overflow: 'hidden' }}>
        <Row title="Dimensione del testo" desc="Messaggi e campo di scrittura; il resto dell'app segue la scala.">
          <Seg value={a.textSize} onChange={(v) => setAppearance({ textSize: v })} options={OPTIONS.textSize} />
        </Row>
        <Row title="Interlinea">
          <Seg value={a.lineHeight} onChange={(v) => setAppearance({ lineHeight: v })} options={OPTIONS.lineHeight} />
        </Row>
        <Row title="Larghezza della conversazione" desc="Quanto si allargano messaggi e campo di scrittura negli schermi ampi.">
          <Seg value={a.width} onChange={(v) => setAppearance({ width: v })} options={OPTIONS.width} />
        </Row>
      </div>

      <div className="section-title"><Eye size={15} /> Anteprima</div>
      <div className="appearance-preview">
        <div className="bubble">Mi riassumi il documento in tre punti?</div>
        <div className="md">
          <p>Certo, ecco i punti principali:</p>
          <ol><li>Il progetto parte a gennaio con un budget di <strong>120.000 €</strong>.</li>
            <li>Le prove sul prototipo si chiudono entro marzo.</li>
            <li>Il rilascio è previsto per giugno, con il comando <code>lumen deploy</code>.</li></ol>
        </div>
      </div>

      <button className="btn sm" style={{ marginTop: 14 }} disabled={!changed} onClick={resetAppearance}>
        <RotateCcw size={13} /> Ripristina i valori predefiniti
      </button>
    </div></div>
  )
}
