import { useState } from 'react'
import { LoaderCircle, MessageCircleQuestion } from 'lucide-react'

export default function QuestionCard({ input, onReply }) {
  const [values, setValues] = useState({})
  const [sending, setSending] = useState(false)
  const answers = input.questions.map((question, i) => {
    const value = values[i]
    return typeof value?.choice === 'number' ? question.options[value.choice] : value?.text?.trim()
  })
  const update = (index, patch) => setValues((current) => ({
    ...current, [index]: { ...current[index], ...patch },
  }))
  const reply = async (result) => {
    if (sending) return
    setSending(true)
    try { await onReply(input.id, result) }
    finally { setSending(false) }
  }
  return (
    <form className="card pad col question-card" aria-label="Domande del modello" aria-busy={sending}
      onSubmit={(e) => { e.preventDefault(); if (answers.every(Boolean)) reply(answers) }}>
      <div className="row"><MessageCircleQuestion size={17} /><strong>Domande del modello</strong></div>
      {input.questions.map((item, index) => {
        const name = `${input.id}-${index}`
        const value = values[index]
        const hasOptions = item.options.length > 0
        return (
          <fieldset className="col question-field" key={name} disabled={sending}>
            <legend>{item.question}</legend>
            {item.options.map((option, i) => (
              <label className="row question-choice" key={option}>
                <input type="radio" name={name} checked={value?.choice === i} onChange={() => update(index, { choice: i })} />
                <span>{option}</span>
              </label>
            ))}
            {hasOptions && <label className="row question-choice">
              <input type="radio" name={name} checked={value?.choice === 'custom'} onChange={() => update(index, { choice: 'custom' })} />
              <span>Altra risposta</span>
            </label>}
            {(!hasOptions || value?.choice === 'custom') && <textarea className="textarea" rows={2} maxLength={2000}
              aria-label={`Risposta libera per la domanda ${index + 1}`} placeholder="Scrivi la risposta"
              value={value?.text || ''} onChange={(e) => update(index, { text: e.target.value })} />}
          </fieldset>
        )
      })}
      <div className="row question-actions">
        <button type="submit" className="btn primary sm" disabled={sending || !answers.every(Boolean)}>
          {sending && <LoaderCircle size={14} className="spin" />} Invia risposte
        </button>
        <button type="button" className="btn sm ghost" disabled={sending} onClick={() => reply(null)}>Salta</button>
      </div>
    </form>
  )
}

export function QuestionReceipt({ result }) {
  if (result.status === 'skipped') return <div className="small muted">Richiesta di chiarimento saltata.</div>
  return (
    <div className="card pad col question-card">
      <strong>Risposte ai chiarimenti</strong>
      <dl className="col question-receipt">
        {result.answers.map(({ question, answer }, index) => (
          <div key={index}><dt>{question}</dt><dd>{answer}</dd></div>
        ))}
      </dl>
    </div>
  )
}
