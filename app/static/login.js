const $ = (id) => document.getElementById(id);
let challenge = null;

async function post(url, body) {
  const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  return { r, j };
}

$('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const err = $('err'); err.textContent = '';
  try {
    const { r, j } = await post('/api/login', { password: $('pw').value });
    if (r.ok && j.ok) { location.href = '/'; return; }
    if (r.ok && j.twofa) {
      // dispositivo nuovo: secondo passaggio con il codice arrivato su Telegram
      challenge = j.challenge;
      $('remember-l').textContent = `Ricorda questo dispositivo per ${j.remember_days} giorni`;
      $('f').hidden = true; $('f2').hidden = false; $('err2').textContent = ''; $('code').value = ''; $('code').focus();
      return;
    }
    err.textContent = j.detail || 'Accesso non riuscito';
  } catch { err.textContent = 'Dashboard non raggiungibile'; }
});

$('f2').addEventListener('submit', async (e) => {
  e.preventDefault();
  const err = $('err2'); err.textContent = '';
  try {
    const { r, j } = await post('/api/login/verify', { challenge, code: $('code').value, remember: $('remember').checked });
    if (r.ok) { location.href = '/'; return; }
    err.textContent = j.detail || 'Codice non valido';
    if (r.status === 410) setTimeout(back, 2500);       // scaduto o troppi tentativi: si ricomincia dalla password
  } catch { err.textContent = 'Dashboard non raggiungibile'; }
});

// il codice si invia da solo appena ha 6 cifre (anche quando lo incolla il telefono)
$('code').addEventListener('input', () => {
  if ($('code').value.replace(/\D/g, '').length !== 6) return;
  const f = $('f2');
  if (f.requestSubmit) f.requestSubmit(); else f.dispatchEvent(new Event('submit', { cancelable: true }));   // Safari vecchi
});

$('resend').addEventListener('click', async () => {
  const err = $('err2');
  const { r, j } = await post('/api/login/resend', { challenge }).catch(() => ({ r: { ok: false }, j: {} }));
  err.textContent = r.ok ? 'Nuovo codice inviato.' : (j.detail || 'Non riesco a mandare un altro codice');
});

function back() { challenge = null; $('f2').hidden = true; $('f').hidden = false; $('pw').value = ''; $('pw').focus(); }
$('back').addEventListener('click', back);
