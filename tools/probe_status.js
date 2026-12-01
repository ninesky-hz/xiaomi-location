(async () => {
  const uid = '<YOUR_USER_ID_HEX>';
  const fid = 'phone~<YOUR_FID_HEX>';
  const url = '/find/v3/device/status?targetUserId=' + encodeURIComponent(uid)
    + '&targetFid=' + encodeURIComponent(fid) + '&syncMode=2';
  const r = await fetch(url, { credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
  const t = await r.text();
  return { status: r.status, body: t.slice(0, 5000) };
})()
