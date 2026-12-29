/* Búsqueda instantánea como la de Inventario: cada lista con [data-delco-busqueda]
   se actualiza mientras se escribe, sin recargar la página ni perder el cursor. */
(function () {
  var ESPERA_MS = 300;
  // Lo escrito antes de cambiar la lista; null cuando no hay búsqueda en camino.
  var pendiente = null;

  function caja() {
    return document.querySelector('[data-delco-busqueda]');
  }

  function entrada(box) {
    return box && (box.matches('input') ? box : box.querySelector('input'));
  }

  function parametro(box) {
    return box.getAttribute('data-param') || 'q';
  }

  function textoEnUrl(box) {
    return new URLSearchParams(window.location.search).get(parametro(box)) || '';
  }

  function buscar(box) {
    var input = entrada(box);
    var texto = input.value.trim();
    var actual = textoEnUrl(box);
    if (texto === actual) return;
    // Una sola letra traería casi todo: se espera a la segunda, salvo para deshacer una búsqueda.
    if (texto.length === 1 && !actual) return;
    var url = new URL(window.location.href);
    if (texto) url.searchParams.set(parametro(box), texto); else url.searchParams.delete(parametro(box));
    url.searchParams.delete('page');
    if (typeof window.delcoVisit !== 'function') {
      window.location.assign(url.pathname + url.search);
      return;
    }
    pendiente = { valor: input.value, inicio: input.selectionStart, fin: input.selectionEnd };
    // #region agent log
    fetch('http://127.0.0.1:7785/ingest/b2be8870-b714-4f64-afb2-733d081ee38c',{method:'POST',headers:{'Content-Type':'application/json','X-Debug-Session-Id':'7618a8'},body:JSON.stringify({sessionId:'7618a8',hypothesisId:'C',location:'delco_busqueda.js:buscar',message:'busqueda iniciada',data:{largo:texto.length,url:url.pathname},timestamp:Date.now()})}).catch(()=>{});
    // #endregion
    var estado = box.matches('input') ? null : box.querySelector('.js-busqueda-estado');
    if (estado) estado.classList.remove('d-none');
    window.delcoVisit(url.pathname + url.search, {
      history: 'replace',
      quiet: true,
      alTerminar: function (ok) {
        // #region agent log
        fetch('http://127.0.0.1:7785/ingest/b2be8870-b714-4f64-afb2-733d081ee38c',{method:'POST',headers:{'Content-Type':'application/json','X-Debug-Session-Id':'7618a8'},body:JSON.stringify({sessionId:'7618a8',hypothesisId:'D',location:'delco_busqueda.js:alTerminar',message:'busqueda termino',data:{ok:!!ok,pendiente:!!pendiente},timestamp:Date.now()})}).catch(()=>{});
        // #endregion
        pendiente = null;
        var nueva = caja();
        var nuevoEstado = nueva && !nueva.matches('input') ? nueva.querySelector('.js-busqueda-estado') : null;
        if (nuevoEstado) nuevoEstado.classList.add('d-none');
        // Si falló, sigue la lista anterior: el buscador vuelve a decir lo que muestra.
        if (!ok && nueva) entrada(nueva).value = textoEnUrl(nueva);
      }
    });
  }

  // La lista nueva trae otro buscador: se le devuelve lo escrito, el cursor y el foco.
  window.addEventListener('delco:page-ready', function () {
    var box = caja();
    var input = entrada(box);
    // #region agent log
    fetch('http://127.0.0.1:7785/ingest/b2be8870-b714-4f64-afb2-733d081ee38c',{method:'POST',headers:{'Content-Type':'application/json','X-Debug-Session-Id':'7618a8'},body:JSON.stringify({sessionId:'7618a8',hypothesisId:'C',location:'delco_busqueda.js:page-ready',message:'restaurar busqueda',data:{hayPendiente:!!pendiente,hayCaja:!!input,valorActual:(input&&input.value)||'',pendienteValor:pendiente?pendiente.valor:'',url:window.location.pathname},timestamp:Date.now()})}).catch(()=>{});
    // #endregion
    if (!pendiente || !input) return;
    input.value = pendiente.valor;
    input.focus({ preventScroll: true });
    try { input.setSelectionRange(pendiente.inicio, pendiente.fin); } catch (e) { /* navegador antiguo */ }
    pendiente = null;
    conectar(box);
    // Se siguió escribiendo mientras llegaba la lista: se busca otra vez con lo último.
    if (input.value.trim() !== textoEnUrl(box)) input.dispatchEvent(new Event('input', { bubbles: true }));
  });

  function conectar(box) {
    if (!box || box.getAttribute('data-busqueda-lista') === '1') return;
    var input = entrada(box);
    if (!input) return;
    box.setAttribute('data-busqueda-lista', '1');
    input.setAttribute('autocomplete', 'off');
    var espera = null;
    input.addEventListener('input', function () {
      window.clearTimeout(espera);
      espera = window.setTimeout(function () { buscar(box); }, ESPERA_MS);
    });
    input.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      ev.preventDefault();
      window.clearTimeout(espera);
      buscar(box);
    });
    window.__delcoPageCleanup = window.__delcoPageCleanup || [];
    window.__delcoPageCleanup.push(function () { window.clearTimeout(espera); });
  }

  function boot() {
    conectar(caja());
  }

  boot();
  window.addEventListener('delco:page-ready', boot);
})();
