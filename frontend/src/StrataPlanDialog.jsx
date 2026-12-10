import { useEffect, useState } from 'react'
import { api } from './api'
import { Loading, Modal } from './ui'

const size = (gb) => `${gb.toLocaleString('it-IT', { maximumFractionDigits: 2 })} GB`
const visionLabel = { off: 'Spenta', cpu: 'CPU', gpu: 'GPU', on: 'Accesa' }
const mtpLabel = { on: 'Accesa', off: 'Spenta', auto: 'Automatica' }
const draftingLabel = { auto: 'Automatica', off: 'Spenta', mtp: 'MTP', dflash2: 'DFlash2' }

function PlanDetails({ plan }) {
  const fields = [
    ['Contesto', plan.context > 0 ? `${plan.context.toLocaleString('it-IT')} token` : plan.context],
    ['Cache KV', plan.kv], ['Richieste parallele', plan.parallel || 'Automatiche'],
    ['Visione', visionLabel[plan.vision] || plan.vision], ['MTP', mtpLabel[plan.mtp] || plan.mtp],
    ['Decodifica speculativa', draftingLabel[plan.drafting] || plan.drafting],
    ['VRAM riservata', plan.reserve_vram_mib == null ? 'Gestita da Strata' : `${plan.reserve_vram_mib} MiB`],
  ]
  return <>
    {plan.model && <strong>{plan.model}</strong>}
    <dl className="strata-plan-fields">
      {fields.filter(([, value]) => value != null && value !== '').map(([label, value]) => <div key={label}>
        <dt>{label}</dt><dd>{value}</dd>
      </div>)}
    </dl>
    {plan.drafting_note && <p className="small muted">{plan.drafting_note}</p>}
    <div className="card pad col small">
      <strong>{plan.engine_ready ? 'Motore disponibile' : 'Motore richiesto'}</strong>
      <div>{plan.download_gb > 0 ? `Download stimato · ${size(plan.download_gb)}`
        : plan.download_gb === 0 && !plan.files.length ? 'Nessun download indicato' : 'Stima dei download non disponibile'}</div>
      {!!plan.files.length && <ul className="strata-plan-files">
        {plan.files.map((file, index) => <li key={`${file.kind}-${index}`}>{file.label || file.kind}
          {typeof file.gb === 'number' ? ` · ${size(file.gb)}` : ''}</li>)}
      </ul>}
    </div>
    {!!plan.warnings.length && <ul className="strata-plan-files small" aria-label="Avvisi di Strata">
      {plan.warnings.map((warning, index) => <li key={index}>{warning}</li>)}
    </ul>}
  </>
}

export default function StrataPlanDialog({ request, onClose }) {
  const [plan, setPlan] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api.post('/api/engine/strata-plan', request, { signal: controller.signal })
      .then(setPlan)
      .catch((e) => { if (!controller.signal.aborted) setError(e.message) })
    return () => controller.abort()
  }, [request])
  return <Modal title="Piano di avvio Strata" width={610} className="modal-fixed-actions" onClose={onClose}>
    <p className="small muted">Anteprima con i valori attuali del pannello di tuning.</p>
    {error ? <div role="alert" className="small">{error}</div>
      : plan ? <PlanDetails plan={plan} /> : <Loading text="Lettura del piano di Strata…" />}
  </Modal>
}
