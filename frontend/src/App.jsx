import { useEffect } from 'react'
import { useApp } from './store'
import Sidebar, { MobileSidebarToggle } from './Sidebar'
import Palette from './Palette'
import ChatPage from './ChatPage'
import EnginePage from './EnginePage'
import EngineUpdates from './EngineUpdates'
import ModelsPage from './ModelsPage'
import { KnowledgePage, ProjectPage, SettingsPage, SkillsPage, ToolsPage } from './Pages'
import AppearancePage from './AppearancePage'
import MemoryPage from './MemoryPage'
import SchedulesPage from './SchedulesPage'
import PluginsPage from './PluginsPage'
import LibraryPage from './LibraryPage'
import ConnectorsPage from './ConnectorsPage'
import { AreaTabs } from './areas'
import { TipLayer } from './ui'

export default function App() {
  const { route, setPalette } = useApp()
  useEffect(() => {
    const k = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); setPalette((v) => !v) }
    }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [setPalette])

  let page
  switch (route.page) {
    case 'c': page = <ChatPage key={route.id} chatId={route.id} jump={route.messageId ? route : null} />; break
    case 'p': page = <ProjectPage projectId={route.id} />; break
    case 'models': page = <ModelsPage />; break
    case 'engine': page = <EnginePage key={route.id} modelId={route.id} />; break
    case 'knowledge': page = <KnowledgePage />; break
    case 'memory': page = <MemoryPage key={`${route.id || 'all'}:${route.memoryId || ''}`} projectId={route.id} selectedId={route.memoryId} />; break
    case 'skills': page = <SkillsPage />; break
    case 'tools': page = <ToolsPage />; break
    case 'settings': page = <SettingsPage />; break
    case 'appearance': page = <AppearancePage />; break
    case 'schedules': page = <SchedulesPage />; break
    case 'plugins': page = <PluginsPage />; break
    case 'library': page = <LibraryPage />; break
    case 'connectors': page = <ConnectorsPage />; break
    default: page = <ChatPage key="new-chat" chatId={null} />
  }
  return (
    <>
      <div className="app">
        <Sidebar />
        <main className="main">
          {page.type !== ChatPage && <div className="mobile-sidebar-row"><MobileSidebarToggle /></div>}
          {page.type !== ChatPage && <AreaTabs />}
          {page}
        </main>
        <Palette />
      </div>
      <EngineUpdates />
      <TipLayer />
    </>
  )
}
