(async () => {
  const getCookie = (n) => {
    const m = document.cookie.match(new RegExp('(?:^|; )' + n + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : null;
  };
  const token = getCookie('serviceToken');
  const cookieNames = document.cookie.split('; ').map(c => c.split('=')[0]);
  const uid = '<YOUR_USER_ID_HEX>';
  const fid = 'phone~<YOUR_FID_HEX>';
  const form = new URLSearchParams();
  form.set('targetUserId', uid);
  form.set('targetFid', fid);
  form.set('targetComponentId', '0');
  form.set('commandType', '7');
  form.set('fromDeviceName', '');
  if (token) form.set('serviceToken', token);
  const r = await fetch('/find/v2/device/command/send', {
    method: 'POST', credentials: 'include',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8' },
    body: form.toString()
  });
  const t = await r.text();
  return {
    hasServiceToken: !!token, tokenLen: token ? token.length : 0,
    tokenSample: token ? token.slice(0, 24) : null,
    cookieNames, stopStatus: r.status, stopBody: t.slice(0, 400)
  };
})()
