(async () => {
  const el = document.elementFromPoint(100, 365);
  const chain = [];
  let p = el;
  for (let i = 0; i < 6 && p; i++) { chain.push(p.tagName + '.' + (p.className || '').toString().slice(0, 30)); p = p.parentElement; }
  if (!el) return { ok: false, err: 'no element at point' };
  el.click();
  await new Promise(r => setTimeout(r, 3000));
  const sub = [...document.querySelectorAll('div')].filter(e => (e.innerText || '').trim() === '关闭');
  return { ok: true, chain, subCount: sub.length, subRects: sub.map(e => { const r = e.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y)]; }) };
})()
