(async () => {
  const uid = '<YOUR_USER_ID_HEX>';
  const fid = 'phone~<YOUR_FID_HEX>';
  location.href = '/find/fe/' + encodeURIComponent(uid) + '/' + encodeURIComponent(fid) + '/0/detail';
  await new Promise(r => setTimeout(r, 2500));
  return { url: location.href, title: document.title, buttons: [...document.querySelectorAll('button')].map(b => (b.innerText || b.getAttribute('aria-label') || '').trim()).filter(Boolean).slice(0, 25) };
})()
