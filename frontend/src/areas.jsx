import { BookOpen, Palette as PaletteIcon, Settings, Boxes, Brain, Cable, CalendarClock, Files, Plug, Puzzle, SlidersHorizontal, Sparkles, Workflow, LibraryBig, Blocks } from 'lucide-react'
import { useApp } from './store'

/** Le quattro aree dello Studio: ogni pagina di configurazione appartiene a una sola. */
export const AREAS = [
  { id: 'models', label: 'Modelli ed engine', icon: Boxes, hidden: true, pages: [
    { page: 'models', label: 'Libreria modelli', icon: Boxes },
    { page: 'engine', label: 'Engine e tuning', icon: SlidersHorizontal },
  ] },
  { id: 'knowledge', label: 'Conoscenza', icon: LibraryBig, pages: [
    { page: 'knowledge', label: 'Documenti', icon: BookOpen },
    { page: 'memory', label: 'Memoria', icon: Brain },
    { page: 'library', label: 'Documenti creati', icon: Files },
  ] },
  { id: 'extensions', label: 'Estensioni', icon: Blocks, pages: [
    { page: 'skills', label: 'Skill', icon: Sparkles },
    { page: 'plugins', label: 'Plugin', icon: Puzzle },
    { page: 'tools', label: 'Tool e MCP', icon: Plug },
    { page: 'connectors', label: 'Connettori', icon: Cable },
  ] },
  { id: 'settings', label: 'Impostazioni', icon: Settings, hidden: true, pages: [
    { page: 'settings', label: 'Generali', icon: Settings },
    { page: 'appearance', label: 'Aspetto', icon: PaletteIcon },
  ] },
  { id: 'automations', label: 'Automazioni', icon: Workflow, pages: [
    { page: 'schedules', label: 'Attività pianificate', icon: CalendarClock },
  ] },
]

export function areaOf(page) {
  return AREAS.find((area) => area.pages.some((p) => p.page === page))
}

const LAST_KEY = 'lumen-area-last'

export function lastPageOf(area) {
  try {
    const page = JSON.parse(localStorage.getItem(LAST_KEY) || '{}')[area.id]
    if (area.pages.some((p) => p.page === page)) return page
  } catch { /* empty */ }
  return area.pages[0].page
}

function remember(area, page) {
  try {
    const all = JSON.parse(localStorage.getItem(LAST_KEY) || '{}')
    localStorage.setItem(LAST_KEY, JSON.stringify({ ...all, [area.id]: page }))
  } catch { /* empty */ }
}

/** Schede in cima alle pagine di un'area con più sezioni. */
export function AreaTabs() {
  const { route, nav } = useApp()
  const area = areaOf(route.page)
  if (!area) return null
  remember(area, route.page)
  return (
    <div className="area-bar">
      <span className="area-title"><area.icon size={16} /> {area.label}</span>
      {area.pages.length > 1 && <nav className="area-tabs" aria-label={area.label}>
        {area.pages.map(({ page, label, icon: Icon }) => (
          <button key={page} className={route.page === page ? 'on' : ''} aria-current={route.page === page ? 'page' : undefined}
            onClick={() => route.page !== page && nav(`/${page}`)}>
            <Icon size={14} /> {label}
          </button>
        ))}
      </nav>}
    </div>
  )
}
