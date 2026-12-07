import { originalDocumentUrl } from './chatSources'

export default function DocumentMedia({ source, chatId }) {
  const name = source.name || source.title
  const url = originalDocumentUrl(source.doc_id, { chatId, startMs: source.start_ms, endMs: source.end_ms })
  const medium = source.media_type?.split('/')[0]
  if (medium === 'video') {
    return <video className="document-video" controls preload="none" src={url} aria-label={name} />
  }
  if (medium === 'audio') {
    return <audio className="document-audio" controls preload="none" src={url} aria-label={name} />
  }
  return <a href={url} target="_blank" rel="noopener noreferrer" aria-label={`Apri originale ${name}`}>
    <img className="document-image" src={url} loading="lazy" alt={name} />
  </a>
}
