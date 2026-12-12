import { duration, median, numbers } from './ModelComparisonHistory'

const problems = { unexpected: 'Chiamata inattesa', arguments: 'Argomenti diversi da quelli attesi' }

export default function ToolBenchmarkResults({ report, target }) {
  const attempts = report.results.filter((sample) => sample.selection === target.selection)
  const passed = attempts.filter((sample) => sample.passed).length
  const total = report.repetitions * report.cases.length

  return <>
    <span className="small">{attempts.length === total && attempts.every((sample) => sample.status === 'unsupported')
      ? 'Strumenti disattivati nel profilo' : `${passed}/${total} casi superati`}</span>
    {report.cases.map((test) => {
      const samples = attempts.filter((sample) => sample.case === test.id)
      const done = samples.filter((sample) => sample.status === 'done')
      return <section className="comparison-tool-case" key={test.id} aria-label={test.label}>
        <div className="row comparison-heading">
          <strong className="small grow">{test.label}</strong>
          <span className="tiny muted">{samples.filter((sample) => sample.passed).length}/{report.repetitions} superate</span>
          {done.length > 1 && <span className="tiny muted">Durata mediana {duration(median(done, 'total_ms'))}</span>}
        </div>
        {samples.map((sample) => <details className="comparison-sample" key={sample.trial}>
          <summary>Prova {sample.trial} · {sample.passed ? 'Superata' : sample.status === 'unsupported' ? 'Non disponibile'
            : sample.status === 'error' ? 'Errore di esecuzione' : 'Fallita'}</summary>
          {sample.error ? <p className="small comparison-detail">{sample.error}</p> : <>
            <p className="small comparison-detail">{sample.case_prompt}</p>
            <dl className="comparison-metrics small">
              <div><dt>Sequenza</dt><dd>{sample.sequence_ok ? 'Corretta' : 'Errata'}</dd></div>
              <div><dt>Argomenti</dt><dd>{sample.arguments_ok ? 'Validi' : 'Non validi'}</dd></div>
              <div><dt>Risposta</dt><dd>{sample.answer_ok ? 'Corretta' : 'Errata'}</dd></div>
            </dl>
            <p className="tiny muted comparison-detail">
              {[`Durata ${duration(sample.total_ms)}`,
                sample.first_tool_ms != null && `Prima chiamata ${duration(sample.first_tool_ms)}`,
                `${sample.rounds} ${sample.rounds === 1 ? 'richiesta' : 'richieste'}`,
                sample.input_tokens != null && `${numbers.format(sample.input_tokens)} token in ingresso`,
                sample.output_tokens != null && `${numbers.format(sample.output_tokens)} token in uscita`,
              ].filter(Boolean).join(' · ')}
            </p>
            <dl className="comparison-tool-detail small">
              <dt>Chiamate attese</dt>
              <dd>{sample.expected_tools.length ? sample.expected_tools.map((call, index) =>
                <code key={index}>{call.name} {JSON.stringify(call.arguments)}</code>) : 'Nessuna'}</dd>
              <dt>Risposta attesa</dt><dd><code>{sample.expected_answer}</code></dd>
              <dt>Risposta del modello</dt><dd>{sample.text || 'Nessuna risposta'}</dd>
            </dl>
            {sample.trace.length > 0 && <ol className="comparison-tool-trace">
              {sample.trace.map((call, index) => <li className="small" key={index}>
                <code>{call.name || 'Strumento senza nome'} {call.arguments}</code>
                <div className="tiny muted">Richiesta {call.round} · {call.issue ? problems[call.issue] : 'Chiamata valida'}</div>
                {!call.issue && <code>{JSON.stringify(call.result)}</code>}
              </li>)}
            </ol>}
          </>}
        </details>)}
      </section>
    })}
  </>
}
