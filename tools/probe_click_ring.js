(async () => {
  const all = [...document.querySelectorAll('button,div,span,a')];
  const btn = all.find(e => (e.innerText || '').replace(/\s+/g, '').startsWith('播放声音'));
  if (!btn) return { ok: false, err: 'button not found', sample: all.slice(0, 40).map(e => (e.innerText || '').slice(0, 12)) };
  btn.click();
  await new Promise(r => setTimeout(r, 2500));
  const again = [...document.querySelectorAll('button,div,span,a')].find(e => (e.innerText || '').replace(/\s+/g, '').startsWith('播放声音'));
  return { ok: true, clicked: (btn.innerText || '').replace(/\s+/g, ' '), after: again ? (again.innerText || '').replace(/\s+/g, ' ') : null };
})()
