export const numbers = new Intl.NumberFormat('it-IT', { maximumFractionDigits: 2 })
export const duration = (ms) => ms == null ? '—' : `${numbers.format(ms / 1000)} s`
const rate = (value) => value == null ? '—' : `${numbers.format(value)} tok/s`

export const measurements = [
  { key: 'first_text_ms', label: 'Primo testo', format: duration },
  { key: 'total_ms', label: 'Durata', format: duration },
  { key: 'tokens_per_sec', label: 'Velocità complessiva', format: rate },
]

const fieldLabels = {
  engine: 'Motore', protocol: 'Protocollo', context_tokens: 'Contesto rilevato', api_context_tokens: 'Contesto configurato nell’API',
  ctx_size: 'Contesto richiesto', context: 'Contesto richiesto', kv: 'Cache KV', cache_type_k: 'Cache K', cache_type_v: 'Cache V',
  kv_offload: 'Cache KV su GPU', n_gpu_layers: 'Layer su GPU', parallel: 'Slot paralleli', load_mode: 'Modalità di caricamento',
  flash_attn: 'Flash Attention', cpu_moe: 'Expert su CPU', n_cpu_moe: 'Layer con expert su CPU', moe_cache_mib: 'Cache expert in VRAM',
  batch_size: 'Batch logico', ubatch_size: 'Micro-batch', threads: 'Thread generazione', threads_batch: 'Thread prefill',
  spec_type: 'Decodifica speculativa', spec_draft_n_max: 'Token di draft', mtp: 'MTP', drafting: 'Drafting', vision: 'Visione',
  tune: 'Calibrazione', expert_cache: 'Cache expert', reserve_vram_mib: 'VRAM riservata', vram_elastic: 'VRAM elastica',
  output_limit: 'Budget in uscita', reasoning: 'Ragionamento richiesto', prompt_cache: 'Cache prompt richiesta', custom_flags: 'Opzioni avanzate aggiuntive',
}

function displaySetting(key, value) {
  if ((key === 'context_tokens' || key === 'api_context_tokens') && value == null) return 'Sconosciuto'
  if (value == null || value === '') return 'Predefinito'
  if (key === 'engine' && value === 'llamacpp') return 'llama.cpp'
  if (key === 'engine' && value === 'strata') return 'Strata'
  if (key === 'reasoning' && value === 'provider') return 'Gestito dal provider'
  if ((key === 'reserve_vram_mib' || key === 'moe_cache_mib') && Number.isFinite(Number(value))) return `${numbers.format(value)} MiB`
  if (key === 'custom_flags') return value ? 'Presenti' : 'Assenti'
  if (value === 'on' || value === true) return 'Attivo'
  if (value === 'off' || value === false) return 'Disattivato'
  if (typeof value === 'number') return numbers.format(value)
  return value
}

export function median(attempts, key) {
  const sorted = attempts.map((sample) => sample[key]).filter(Number.isFinite).sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  if (!sorted.length) return null
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2
}

export function commonConfiguration(attempts) {
  const config = attempts[0]?.configuration
  const signatures = new Set(attempts.map(({ configuration }) => JSON.stringify(configuration)))
  return { config: signatures.size === 1 ? config : null, varied: signatures.size > 1 }
}

export function SampleConfiguration({ config }) {
  if (!config) return null
  return <details className="comparison-config">
    <summary>Impostazioni registrate</summary>
    <dl>{Object.entries(fieldLabels).filter(([key]) => Object.hasOwn(config, key)).map(([key, label]) => (
      <div key={key}><dt>{label}</dt><dd>{displaySetting(key, config[key])}</dd></div>
    ))}</dl>
    {config.custom_flags && <p className="tiny muted">Le opzioni avanzate possono sovrascrivere valori del profilo.</p>}
  </details>
}

function successes(report, id) {
  return report.results.filter((sample) => sample.selection === id && sample.status === 'done')
}

export default function ModelComparisonHistory({ reference, current }) {
  const toolMode = current.mode === 'tools'
  if ((reference.mode || 'text') !== (current.mode || 'text')) {
    return <p className="small muted" role="status">Scegli due esecuzioni dello stesso tipo.</p>
  }
  if (toolMode && (reference.suite !== current.suite || reference.seed !== current.seed)) {
    return <p className="small muted" role="status">Le esecuzioni usano casi o varianti diversi. Riusa i casi per confrontare gli stessi dati.</p>
  }
  if (reference.prompt !== current.prompt) return <p className="small muted" role="status">Le due esecuzioni hanno prompt diversi. Scegline una con lo stesso testo per confrontare i tempi.</p>
  const common = current.models.filter((model) => {
    const before = reference.models.find((other) => model.selection === other.selection)
    return before && (model.selection !== 'local' || model.name === before.name)
  })
  if (!common.length) return <p className="small muted" role="status">Le due esecuzioni non hanno modelli in comune.</p>

  return <section className="card pad col" aria-label="Differenze tra esecuzioni">
    <strong>Differenze tra esecuzioni</strong>
    <p className="tiny muted">I valori vanno dal confronto di riferimento a quello selezionato.</p>
    {common.map((model) => {
      const before = successes(reference, model.selection)
      const after = successes(current, model.selection)
      const past = commonConfiguration(before)
      const latest = commonConfiguration(after)
      const usable = past.config && latest.config
      const differences = usable ? Object.entries(fieldLabels).filter(([key]) => !Object.is(past.config[key], latest.config[key])) : []
      return <div key={model.selection} className="comparison-history-row col">
        <strong className="small">{after[0]?.name || before[0]?.name || model.name}</strong>
        {toolMode ? <dl className="comparison-metrics small">
          {current.cases.map((test) => <div key={test.id}>
            <dt>{test.label}</dt>
            <dd>{before.filter((item) => item.case === test.id && item.passed).length}/{reference.repetitions} →{' '}
              {after.filter((item) => item.case === test.id && item.passed).length}/{current.repetitions}</dd>
            <dd className="tiny muted">{duration(median(before.filter((item) => item.case === test.id), 'total_ms'))} →{' '}
              {duration(median(after.filter((item) => item.case === test.id), 'total_ms'))}</dd>
          </div>)}
        </dl> : <span className="tiny muted">Prove riuscite {before.length}/{reference.repetitions} → {after.length}/{current.repetitions}</span>}
        {usable ? <>
          {!toolMode && <dl className="comparison-metrics small">
            {measurements.map(({ key, label, format }) => {
              const from = median(before, key)
              const to = median(after, key)
              const delta = from > 0 && to != null ? ((to - from) / from) * 100 : null
              return <div key={key}><dt>{label}</dt><dd>{format(from)} → {format(to)}</dd>
                {delta != null && <dd className="tiny muted">{delta > 0 ? '+' : ''}{numbers.format(delta)}%</dd>}</div>
            })}
          </dl>}
          {differences.length > 0 ? <dl className="comparison-history-settings">
            {differences.map(([key, label]) => <div key={key}><dt>{label}</dt>
              <dd>{displaySetting(key, past.config[key])} → {displaySetting(key, latest.config[key])}</dd></div>)}
          </dl> : <span className="tiny muted">Stesse impostazioni registrate.</span>}
          {(past.config.custom_flags || latest.config.custom_flags) && <span className="tiny muted">Opzioni avanzate presenti in almeno un’esecuzione.</span>}
        </> : <span className="small muted">{!before.length || !after.length ? 'Servono prove riuscite in entrambe le esecuzioni.'
          : past.varied || latest.varied ? 'La configurazione varia tra le prove.' : 'Impostazioni storiche non disponibili.'}</span>}
      </div>
    })}
  </section>
}
