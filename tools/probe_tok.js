(() => ({
  url: location.href,
  hasTok: document.cookie.indexOf('serviceToken') >= 0,
  names: document.cookie.split('; ').map(c => c.split('=')[0]),
  tokLen: (document.cookie.match(/serviceToken=([^;]*)/) || [null, ''])[1].length
}))()
