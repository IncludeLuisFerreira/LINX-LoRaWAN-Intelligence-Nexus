function handler(event) {
  var request = event.request;
  var uri = request.uri;

  if (uri === '/') {
    request.uri = '/index.html';
    return request;
  }

  if (uri === '/about' || uri === '/about/') {
    request.uri = '/about/index.html';
    return request;
  }

  if (uri === '/index.html' || uri === '/404.html') {
    return request;
  }

  // Arquivos estáticos conhecidos seguem para o S3.
  var dot = uri.lastIndexOf('.');
  if (dot !== -1) {
    var ext = uri.slice(dot + 1).toLowerCase();
    var assetExtensions = [
      'css',
      'js',
      'mjs',
      'map',
      'svg',
      'ico',
      'png',
      'jpg',
      'jpeg',
      'webp',
      'gif',
      'woff',
      'woff2',
      'ttf',
      'txt',
      'xml',
      'json',
    ];
    if (assetExtensions.indexOf(ext) !== -1) {
      return request;
    }
  }

  // Qualquer outra rota do site (inclusive com ponto, ex.: /blog/v1.0)
  // recebe 404 no edge, sem encaminhar para o S3 e sem afetar /api/*.
  return {
    statusCode: 404,
    statusDescription: 'Not Found',
    headers: {
      'content-type': { value: 'text/html; charset=utf-8' },
      'cache-control': { value: 'no-store' },
    },
    body:
      '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">' +
      '<meta name="viewport" content="width=device-width, initial-scale=1">' +
      '<title>Página não encontrada — LINX</title></head><body ' +
      'style="font-family:system-ui,sans-serif;background:#f8fafc;color:#0b1f33;' +
      'display:grid;place-items:center;min-height:100vh;margin:0">' +
      '<main style="text-align:center;padding:2rem"><p style="letter-spacing:.2em;' +
      'text-transform:uppercase;color:#0f766e;font-weight:700">404</p>' +
      '<h1>Página não encontrada</h1><p>O endereço acessado não existe ou foi ' +
      'movido.</p><p><a href="/" style="color:#0f766e;font-weight:700">' +
      'Voltar para a home</a></p></main></body></html>',
  };
}
