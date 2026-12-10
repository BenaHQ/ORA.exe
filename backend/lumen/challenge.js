// Rilevatore delle verifiche anti-bot, condiviso dal motore Playwright e dalla vista nativa.
// Valuta lo stato attuale della pagina, senza listener né modifiche al DOM:
//   interstitial: la pagina intera è una verifica (Cloudflare "Just a moment", Google /sorry/, ...)
//   blocking:     una verifica visibile e non risolta aspetta l'utente (modulo o contenuto bloccato)
//   widget:       un widget c'è ma non blocca (risolto, invisibile, nascosto)
//   none:         nessuna verifica
// Lo stato va confermato da due valutazioni consecutive prima di mostrare un avviso: un widget che si
// risolve da solo nel primo secondo non deve produrre avvisi.
() => {
  const SRC = /challenges\.cloudflare\.com|google\.com\/recaptcha|recaptcha\.net\/recaptcha|hcaptcha\.com|captcha-delivery\.com|arkoselabs\.com|funcaptcha\.com/i
  const RESPONSE = 'input[name="cf-turnstile-response"], textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"]'
  const CONTAINER = '.cf-turnstile, .g-recaptcha, .h-captcha, [data-sitekey]'
  const title = (document.title || '').trim()
  const path = location.pathname

  // 1. Pagine di verifica intere
  if (/^(just a moment|un momento|attention required|verify you are human|checking your browser|please verify you are a human)/i.test(title)
      || path.startsWith('/sorry/') || path.startsWith('/cdn-cgi/challenge-platform/')
      || document.querySelector('#challenge-form, #challenge-stage, #cf-challenge-running, form[action*="validateCaptcha"]')) {
    return { state: 'interstitial', reason: 'pagina di verifica' }
  }

  const shown = (el) => {
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const cs = getComputedStyle(e)
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse' || Number(cs.opacity) < 0.1) return false
    }
    const r = el.getBoundingClientRect()
    if (r.width < 120 || r.height < 50) return false
    // fuori dal documento (es. il popup di reCAPTCHA parcheggiato a top:-10000px)
    return r.bottom + scrollY > 0 && r.right + scrollX > 0 && r.top + scrollY < document.documentElement.scrollHeight
  }
  const solved = (root) => {
    const field = root && (root.matches?.(RESPONSE) ? root : root.querySelector?.(RESPONSE))
    return !!field && (field.value || '').length > 20
  }

  // 2. Un modale di verifica visibile sopra la pagina (es. DuckDuckGo)
  const modal = document.querySelector('.anomaly-modal__modal')
  if (modal && shown(modal)) return { state: 'blocking', reason: 'finestra di verifica' }

  // 3. Popup delle immagini di reCAPTCHA / hCaptcha aperto
  for (const f of document.querySelectorAll('iframe')) {
    const src = f.src || ''
    if (/recaptcha\/api2\/bframe|recaptcha\/enterprise\/bframe|hcaptcha\.com.*#frame=challenge/i.test(src) && shown(f)) {
      return { state: 'blocking', reason: 'sfida a immagini aperta' }
    }
  }

  // 4. Widget nei moduli: contenitori con il campo di risposta (anche se l'iframe è in uno shadow root) e iframe noti
  const candidates = new Set()
  document.querySelectorAll(RESPONSE).forEach((input) => candidates.add(input.closest(CONTAINER) || input.parentElement))
  document.querySelectorAll(CONTAINER).forEach((c) => candidates.add(c))
  document.querySelectorAll('iframe').forEach((f) => {
    if (SRC.test(f.src || '') && !/bframe|size=invisible/i.test(f.src || '')) candidates.add(f.closest(CONTAINER) || f)
  })
  let seen = false
  for (const c of candidates) {
    if (!c) continue
    seen = true
    if (c.matches?.('[data-size="invisible"], .grecaptcha-badge') || c.closest?.('.grecaptcha-badge')) continue
    if (!shown(c)) continue
    const form = c.closest('form')
    if (solved(c) || (form && solved(form))) continue
    // Visibile, non risolto e nella parte di pagina mostrata: aspetta l'utente (blocca un modulo o il contenuto).
    // Un widget che si risolve da solo esce da qui entro la conferma (due valutazioni consecutive).
    const r = c.getBoundingClientRect()
    if (r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth) {
      const submit = form?.querySelector('button[type="submit"], button:not([type]), input[type="submit"]')
      return { state: 'blocking', reason: submit?.disabled ? 'invio del modulo bloccato dalla verifica' : 'verifica da completare' }
    }
  }
  if (seen || document.querySelector('.grecaptcha-badge')) return { state: 'widget', reason: 'widget non bloccante' }
  return { state: 'none', reason: '' }
}
