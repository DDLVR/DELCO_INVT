/**
 * Polling incremental MoreApp (solo MySQL /updates/).
 * No dispara sync; pausa con pestaña oculta; acelera si la pestaña tiene foco.
 */
(function (global) {
  'use strict';

  var BADGE = {
    REVISADO: ['bg-success', 'Revisado'],
    CON_ADVERTENCIA: ['bg-warning text-dark', 'Con advertencia'],
    DESCARTADO: ['delco-badge-muted', 'Descartado'],
    PENDIENTE: ['bg-primary', 'Pendiente']
  };

  function esc(texto) {
    return String(texto == null ? '' : texto)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function badgeHtml(estado, label) {
    var pair = BADGE[estado] || BADGE.PENDIENTE;
    return '<span class="badge ' + pair[0] + '">' + esc(label || pair[1]) + '</span>';
  }

  function envioSegundos(item) {
    var ms = item && item.fecha_envio ? Date.parse(item.fecha_envio) : NaN;
    return isNaN(ms) ? '' : String(Math.floor(ms / 1000));
  }

  function filaHtml(item, nextPath) {
    var href = esc((item.detalle_url || ('/reportes/moreapp/' + item.id + '/')) +
      (nextPath ? ('?next=' + encodeURIComponent(nextPath)) : ''));
    var correlativo = item.correlativo != null ? item.correlativo : item.id;
    var cliente = item.cliente
      ? (esc(item.cliente) + (item.cliente_codigo && item.cliente_codigo !== item.cliente
        ? '<div class="text-muted">' + esc(item.cliente_codigo) + '</div>' : ''))
      : '<span class="text-muted">Sin cliente</span>';
    var alerta = item.alerta_preview
      ? esc(item.alerta_preview)
      : '<span class="text-muted">Sin advertencias</span>';
    return (
      '<tr data-moreapp-id="' + esc(item.id) + '" data-envio="' + esc(envioSegundos(item)) + '" class="delco-moreapp-live-new">' +
        '<td class="delco-cell-wrap">' +
          '<a href="' + href + '" class="fw-bold text-decoration-none js-abrir-informe">' + esc(item.formulario || 'Informe') + '</a>' +
          '<div class="small text-muted">#' + esc(correlativo) + '</div>' +
        '</td>' +
        '<td class="small delco-cell-wrap">' + cliente + '</td>' +
        '<td class="small d-none d-md-table-cell">' + esc(item.tecnico || '—') + '</td>' +
        '<td class="small text-nowrap">' + esc(item.fecha_envio_texto || '—') + '</td>' +
        '<td class="js-estado-cell">' + badgeHtml(item.estado_revision, item.estado_revision_label) + '</td>' +
        '<td class="small d-none d-md-table-cell delco-cell-wrap js-alerta-cell">' + alerta + '</td>' +
        '<td class="text-end text-nowrap">' +
          '<a href="' + href + '" class="btn btn-sm btn-outline-primary js-abrir-informe">Abrir informe</a>' +
        '</td>' +
      '</tr>'
    );
  }

  function start(opts) {
    opts = opts || {};
    var url = opts.url;
    if (!url) return null;

    var since = opts.since || '';
    var afterId = Number(opts.afterId || 0) || 0;
    var inFlight = false;
    var timer = null;
    var stopped = false;
    var intervalFocused = Math.max(3000, Number(opts.intervalFocusedMs || 4000));
    var intervalVisible = Math.max(8000, Number(opts.intervalVisibleMs || 12000));
    var onData = typeof opts.onData === 'function' ? opts.onData : function () {};

    function delayMs() {
      if (document.hidden) return null;
      if (document.hasFocus && document.hasFocus()) return intervalFocused;
      return intervalVisible;
    }

    function schedule() {
      if (stopped) return;
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      var ms = delayMs();
      if (ms == null) return;
      timer = setTimeout(tick, ms);
    }

    function tick() {
      if (stopped || document.hidden || inFlight) {
        schedule();
        return;
      }
      inFlight = true;
      var qs = [];
      if (since) qs.push('since=' + encodeURIComponent(since));
      if (afterId) qs.push('after_id=' + encodeURIComponent(String(afterId)));
      var sep = url.indexOf('?') >= 0 ? '&' : '?';
      fetch(url + (qs.length ? sep + qs.join('&') : ''), {
        credentials: 'same-origin',
        headers: { 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data || !data.ok) return;
          // #region agent log
          fetch('http://127.0.0.1:7785/ingest/b2be8870-b714-4f64-afb2-733d081ee38c',{method:'POST',headers:{'Content-Type':'application/json','X-Debug-Session-Id':'7618a8'},body:JSON.stringify({sessionId:'7618a8',hypothesisId:'H1',location:'delco_moreapp_live.js:tick',message:'live poll ok',data:{nuevos:(data.nuevos||[]).length,cambios:(data.cambios||[]).length,afterId:afterId,por_validar:(data.contadores||{}).por_validar},timestamp:Date.now(),runId:'verify-recepcion'})}).catch(function(){});
          // #endregion
          if (data.next_since) since = data.next_since;
          var nuevos = data.nuevos || [];
          for (var i = 0; i < nuevos.length; i++) {
            var id = Number(nuevos[i].id || 0);
            if (id > afterId) afterId = id;
          }
          onData(data, { filaHtml: filaHtml, badgeHtml: badgeHtml, esc: esc });
        })
        .catch(function (err) {
          // #region agent log
          fetch('http://127.0.0.1:7785/ingest/b2be8870-b714-4f64-afb2-733d081ee38c',{method:'POST',headers:{'Content-Type':'application/json','X-Debug-Session-Id':'7618a8'},body:JSON.stringify({sessionId:'7618a8',hypothesisId:'H1',location:'delco_moreapp_live.js:tick',message:'live poll fail',data:{err:String(err&&err.message||err||'')},timestamp:Date.now(),runId:'verify-recepcion'})}).catch(function(){});
          // #endregion
        })
        .then(function () {
          inFlight = false;
          schedule();
        });
    }

    function onVis() {
      if (document.hidden) {
        if (timer) {
          clearTimeout(timer);
          timer = null;
        }
        return;
      }
      schedule();
    }

    document.addEventListener('visibilitychange', onVis);
    window.addEventListener('focus', schedule);
    window.addEventListener('blur', schedule);
    schedule();

    var api = {
      stop: function () {
        stopped = true;
        if (timer) clearTimeout(timer);
        document.removeEventListener('visibilitychange', onVis);
        window.removeEventListener('focus', schedule);
        window.removeEventListener('blur', schedule);
      },
      poke: function () { tick(); },
      getSince: function () { return since; },
      getAfterId: function () { return afterId; }
    };

    if (typeof window.__delcoPageCleanup !== 'undefined') {
      window.__delcoPageCleanup = window.__delcoPageCleanup || [];
      window.__delcoPageCleanup.push(function () { api.stop(); });
    }
    return api;
  }

  global.DelcoMoreAppLive = {
    start: start,
    filaHtml: filaHtml,
    badgeHtml: badgeHtml,
    esc: esc
  };
})(window);
