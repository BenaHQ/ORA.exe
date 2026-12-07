import { memo, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import rehypeHighlight from 'rehype-highlight'
import { Check, Code2, Copy, Eye } from 'lucide-react'
import 'katex/dist/katex.min.css'

function textOf(node) {
  if (typeof node === 'string') return node
  if (Array.isArray(node)) return node.map(textOf).join('')
  if (node?.props?.children) return textOf(node.props.children)
  return ''
}

function Pre({ children }) {
  const [copied, setCopied] = useState(false)
  const [preview, setPreview] = useState(false)
  const code = children?.props
  const lang = (code?.className || '').replace(/.*language-(\S+).*/, '$1').replace('hljs', '').trim()
  const src = textOf(code?.children)
  const canPreview = ['html', 'svg', 'xml'].includes(lang) && /<(html|body|div|svg|!doctype|canvas|style|section|main)/i.test(src)
  const copy = () => {
    navigator.clipboard.writeText(src)
    setCopied(true); setTimeout(() => setCopied(false), 1400)
  }
  const doc = lang === 'svg' || /^\s*<svg/i.test(src)
    ? `<html><body style="margin:0;display:flex;align-items:center;justify-content:center;min-height:100vh">${src}</body></html>` : src
  return (
    <pre>
      <div className="code-head"><span>{lang && !lang.includes(' ') ? lang : 'codice'}</span>
        <span className="row" style={{ gap: 4 }}>
          {canPreview && <button className={`btn sm ghost ${preview ? 'on' : ''}`} style={{ height: 22, padding: '0 8px', fontSize: 11.5 }}
            onClick={() => setPreview(!preview)}>{preview ? <><Code2 size={12} /> Codice</> : <><Eye size={12} /> Anteprima</>}</button>}
          <button className="icon-btn sm" onClick={copy}>{copied ? <Check size={13} /> : <Copy size={13} />}</button>
        </span></div>
      {preview ? <iframe title="Anteprima" className="code-preview" sandbox="allow-scripts" srcDoc={doc} /> : children}
    </pre>
  )
}

/** Normalizza le formule \( \) e \[ \] in $ e $$ per remark-math. */
function prep(s) {
  return (s || '')
    .replace(/\\\[([\s\S]+?)\\\]/g, (_, m) => `\n$$\n${m}\n$$\n`)
    .replace(/\\\(([\s\S]+?)\\\)/g, (_, m) => `$${m}$`)
}

const Markdown = memo(function Markdown({ text, streaming, sources, onDocument, skipHtml = false, portable = false }) {
  const components = useMemo(() => ({
    pre: Pre,
    ...(portable ? { img: ({ alt }) => <span>{alt || 'Immagine citata'}</span> } : {}),
    a: ({ node: _, href, children, ...props }) => {
      if (href?.startsWith('#doc-') || href?.startsWith('#file-') || (portable && href?.startsWith('#memory-'))) {
        const source = sources?.get(href)
        return source && onDocument
          ? <button type="button" className="document-citation" onClick={() => onDocument(source)}>{children}</button>
          : <span>{children}</span>
      }
      return <a {...props} href={href} target="_blank" rel="noreferrer">{children}</a>
    },
  }), [sources, onDocument, portable])
  return (
    <div className={`md ${streaming ? 'cursor' : ''}`}>
      <ReactMarkdown
        skipHtml={skipHtml}
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }], [rehypeHighlight, { detect: true, ignoreMissing: true }]]}
        components={components}
      >{prep(text)}</ReactMarkdown>
    </div>
  )
})

export default Markdown
