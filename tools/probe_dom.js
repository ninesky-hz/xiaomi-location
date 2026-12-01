(() => {
  const out = [];
  for (const e of document.querySelectorAll('*')) {
    const t = (e.innerText || '').trim();
    if (t === '播放声音' || t === '关闭' || t === '路线') {
      const r = e.getBoundingClientRect();
      out.push({
        tag: e.tagName, cls: (e.className || '').toString().slice(0, 40),
        text: t, rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
        depth: (() => { let d = 0, p = e; while (p.parentElement) { d++; p = p.parentElement; } return d; })()
      });
    }
  }
  return out;
})()
