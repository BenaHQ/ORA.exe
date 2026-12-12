import { BookOpen, ExternalLink, Search } from 'lucide-react'

const providers = { brave: 'Brave Search', ddgs: 'DDGS' }
const periods = { d: 'Ultime 24 ore', w: 'Ultima settimana', m: 'Ultimo mese', y: 'Ultimo anno' }
const outcomes = { denied: 'Non autorizzata', error: 'Errore' }

export function WebSourceLink({ source }) {
  return <a className="act-source-link" href={source.url} target="_blank" rel="noopener noreferrer" title={source.url}>
    <span>{source.title || source.host}</span><ExternalLink size={13} />
  </a>
}

export default function WebResearchHistory({ operations, onExcerpt }) {
  return <ol className="act-web-history">
    {operations.map((operation) => {
      const { id, kind, query, provider, region, period, status, results, requestedUrl, detail } = operation
      const search = kind === 'search'
      const metadata = [providers[provider], region, periods[period]].filter(Boolean).join(' · ')
      return <li className="act-source" key={id}>
        <div className="row tiny muted">
          {search ? <Search size={13} /> : <BookOpen size={13} />}
          <span className="grow">{search ? 'Ricerca web' : 'Lettura pagina'}</span>
          {outcomes[status] && <span className="badge outline">{outcomes[status]}</span>}
        </div>
        {search && query && <div className="act-web-query">{query}</div>}
        {search && metadata && <div className="tiny muted">{metadata}</div>}
        {!search && requestedUrl && !results.some((source) => source.url === requestedUrl) &&
          <div className="tiny muted act-web-query">Indirizzo richiesto · {requestedUrl}</div>}
        {status === 'ok' ? (
          results.length ? <ul className="act-web-results">
            {results.map((source) => <li key={source.url}>
              <WebSourceLink source={source} />
              {source.excerpt && <button className="btn sm ghost" onClick={() => onExcerpt(source)}>Leggi estratto</button>}
            </li>)}
          </ul> : <div className="small muted act-web-query">{search ? 'Nessun risultato' : 'Indirizzo della fonte non disponibile'}</div>
        ) : detail && <div className="small muted act-web-query">{detail}</div>}
      </li>
    })}
  </ol>
}
