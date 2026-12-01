(async () => {
  const uid = '<YOUR_USER_ID_HEX>';
  const fid = 'phone~<YOUR_FID_HEX>';
  const form = new URLSearchParams();
  form.set('targetUserId', uid);
  form.set('targetFid', fid);
  form.set('targetComponentId', '0');
  form.set('commandType', '6');
  const r = await fetch('/find/v2/device/command/send?ts=' + Date.now(), {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
      'X-Requested-With': 'XMLHttpRequest'
    },
    body: form.toString()
  });
  const t = await r.text();
  return { status: r.status, body: t.slice(0, 2000) };
})()
