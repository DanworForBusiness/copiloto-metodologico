/* Tokens stay in the request context; MSAL interaction belongs to hub_auth.js. */
(function () {
  function rejectionFailure(elt, message, tone = 'punch') {
    const form = elt?.closest('form[data-solicitudes-write-token][hx-post$="/rechazar"]');
    const target = form?.querySelector('[data-rejection-feedback]');
    if (!target) return;
    const block = document.createElement('div');
    block.className = 'callout callout--' + tone + ' callout--feedback';
    block.setAttribute('role', 'alert');
    const copy = document.createElement('p');
    copy.className = 'field-hint';
    copy.textContent = message;
    block.appendChild(copy);
    const path = form.getAttribute('hx-post');
    if (/^\/operaciones\/solicitudes\/\d+\/rechazar$/.test(path)) {
      const link = document.createElement('a');
      link.href = path.replace(/\/rechazar$/, '/editar');
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = 'Consultar el estado vigente en otra pestaña';
      block.appendChild(link);
    }
    target.replaceChildren(block);
  }
  // Error HTTP o de conexión de una escritura de Solicitudes (formulario o botón `data-solicitudes-write-token`, sin swap): mismo aviso en
  // su zona de estado (`hx-target`); el borrador y el listado quedan intactos. Se invoca desde los MISMOS listeners de error (uno por evento).
  function writeFailure(event) {
    const source = event.detail?.elt?.closest?.('[data-solicitudes-write-token]');
    if (!source || (source.getAttribute('hx-post') || '').endsWith('/rechazar')) return;   // Rechazar/Derivar ya tienen su aviso en el diálogo
    const target = typeof document.querySelector === 'function' && document.querySelector(source.getAttribute('hx-target') || '');
    if (!target) return;
    const deleting = (source.getAttribute('hx-post') || '').endsWith('/eliminar');
    const box = document.createElement('div'); box.className = 'callout callout--feedback callout--warn'; box.setAttribute('role', 'alert');
    const body = document.createElement('div'); body.className = 'callout__body'; const p = document.createElement('p');
    p.textContent = deleting ? 'No se pudo eliminar la solicitud. El listado conserva sus datos: revisá la solicitud antes de volver a intentar.'
      : 'No se pudo completar el guardado. Tu texto se conserva: revisá la solicitud antes de volver a intentar.';
    body.appendChild(p); box.appendChild(body); target.replaceChildren(box);
  }
  document.addEventListener('htmx:responseError', event => {
    const code = event.detail?.xhr?.status;
    const message = code === 401 ? 'La sesión o autorización venció. Conservá la justificación y recuperá el acceso antes de volver a intentar.'
      : code === 403 ? 'No tenés permiso para rechazar esta solicitud. La justificación se conserva.'
      : 'No pudimos confirmar el resultado del rechazo (HTTP ' + code + '). La justificación se conserva. Consultá el estado vigente antes de volver a intentar.';
    rejectionFailure(event.detail?.elt, message, code === 401 || code === 403 ? 'warn' : 'punch');
    writeFailure(event);
  });
  for (const name of ['htmx:sendError', 'htmx:timeout', 'htmx:sendAbort']) {
    document.addEventListener(name, event => {
      rejectionFailure(event.detail?.elt,
        'La comunicación se interrumpió y no pudimos confirmar el resultado del rechazo. La justificación se conserva. Consultá el estado vigente antes de volver a intentar; no se reenvió automáticamente.');
      if (name === 'htmx:sendError') writeFailure(event);
    });
  }
  // «Solicitar actualización» desde la EDICIÓN: mismo diálogo, servicio y aviso superior que el landing (`dw-busy-result`). Se permanece en la
  // solicitud (el formulario y su borrador no se tocan) y el historial con su contador se refresca por su propio cargador (`data-sol-update-history`).
  document.addEventListener('solicitudes-deleted', event => {
    if (document.getElementById('solicitudes-list-result') && event.detail?.url === '/operaciones/solicitudes') {
      window.location.assign('/operaciones/solicitudes');
    }
  });
  // Keep the submitted observation stable while Graph is in flight; errors
  // unlock the same controls without replacing their draft.
  const lockedDrafts = new WeakMap();
  document.addEventListener('htmx:beforeRequest', event => {
    const elt = event.detail?.elt;
    if (!elt?.matches('form[data-solicitudes-write-token]')) return;
    const fields = Array.from(elt.querySelectorAll('[data-new-observation], [name=reason]'));
    lockedDrafts.set(elt, fields.map(field => [field, field.readOnly]));
    fields.forEach(field => { field.readOnly = true; });
  });
  document.addEventListener('htmx:afterRequest', event => {
    const elt = event.detail?.elt;
    for (const [field, previous] of lockedDrafts.get(elt) || []) field.readOnly = previous;
    if (elt) lockedDrafts.delete(elt);
  });
  document.addEventListener('htmx:afterSwap', event => {
    const target = event.detail?.target;
    if (!target?.id?.startsWith('solicitudes-save-result')) return;          // también los formularios de Reclasificar (`form_scope`)
    const saved = target.querySelector('[data-solicitudes-saved]');
    const source = event.detail?.requestConfig?.elt;
    if (source?.closest('form[data-solicitudes-write-token][hx-post$="/rechazar"]') &&
        !target.querySelector('[data-solicitudes-rejection]')) {
      const message = 'La respuesta no permitió verificar el rechazo. La justificación se conserva; consultá el estado vigente antes de volver a intentar.';
      rejectionFailure(source, message);
      window.dwNotifyResult?.('punch', message);
      return;
    }
    if (saved) document.querySelectorAll('[data-new-observation]').forEach(field => { field.value = ''; });
    if (target.querySelector('[data-solicitudes-rejection]')) {
      const dialog = document.getElementById('solicitudes-reject-dialog');
      if (!dialog) return;
      // Resultado en el MISMO aviso superior del procesamiento (`dwNotifyResult`, patrón «Solicitar actualización»). Éxito: se limpia la
      // justificación y la solicitud ya se refrescó (héroe e historial fuera de banda). Falla: la justificación y el detalle quedan en el
      // diálogo para reintentar tras consultar el estado vigente (el ETag y la regla «misma decisión» impiden duplicar el movimiento).
      const main = (target.querySelector('[data-solicitudes-rejection] p')?.textContent || '').replace(/\s*·\s*Recargar solicitud\s*$/, '').trim() || '';
      const mail = target.querySelector('[data-solicitudes-notification]');
      if (saved) {
        dialog.close(); dialog.querySelector('[name=reason]').value = '';
        const quiet = ['accepted', 'skipped_closed'].includes(mail?.dataset?.solicitudesNotification);
        window.dwNotifyResult?.(quiet ? 'success' : 'punch', [main, (mail?.textContent || '').trim()].filter(Boolean).join(' '));
      } else {
        dialog.querySelector('[data-rejection-feedback]').innerHTML = target.innerHTML;
        window.dwNotifyResult?.('punch', main + ' La justificación se conserva en «Otras acciones».');
      }
    }
  });
  document.addEventListener('htmx:afterSettle', event => {
    const target = event.detail?.target;
    if (!target || !(target.id.startsWith('solicitudes-save-result') || target.id === 'solicitudes-list-result')) return;
    const feedback = target.querySelector(target.id === 'solicitudes-list-result' ? '.callout' : '[data-solicitudes-saved]');
    if (!feedback) return;
    const rect = feedback.getBoundingClientRect();
    const topbar = document.querySelector('.topbar');
    const top = Math.max(0, topbar?.getBoundingClientRect().bottom || 0);
    if (rect.top >= top && rect.bottom <= window.innerHeight) return;
    feedback.scrollIntoView({
      block: 'center',
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
    });
  });
  const resolved = new WeakMap();
  const preparing = new WeakSet();
  const needsWrite = elt => !!elt?.closest('[data-solicitudes-write-token]');
  document.addEventListener('htmx:confirm', async event => {
    const elt = event.detail?.elt;
    if (!needsWrite(elt)) return;
    event.preventDefault();
    if (preparing.has(elt)) return;
    preparing.add(elt);
    try {
    const form = elt.closest('form[data-solicitudes-admission]');
    let admissionConfirmed = false;
    if (elt === form && form.dataset.solicitudesAdmission === 'Solicitado') {
      const hasDate = ['sol-planned', 'sol-actual'].some(id => {
        const field = form.querySelector('#' + id);
        return field && !!field.value;
      });
      const status = form.querySelector('#sol-status');
      const committed = status && ['Planificado', 'En curso', 'Finalizado'].includes(status.value);
      if (hasDate || committed) {
        admissionConfirmed = await dwConfirm({title: 'Aprobar solicitud',
          message: 'Esta solicitud tiene actividad comprometida por Arquitectura, pero su Funnel continúa en Solicitado. Al guardar, se actualizará a Aprobado para Arquitectura. ¿Continuar?',
          confirmLabel: 'Confirmar y guardar', cancelLabel: 'Cancelar'});
        if (!admissionConfirmed) return;
      }
    }
    const token = await window.dwSolicitudesWriteToken({interactive: false});
    resolved.set(elt, {token, admissionConfirmed});
    if (elt.matches?.('form[hx-post$="/rechazar"]')) document.getElementById('solicitudes-reject-dialog')?.close();   // el aviso superior informa
    try { event.detail.issueRequest(true); } catch (_) {
      resolved.delete(elt);
      rejectionFailure(elt, 'No pudimos confirmar el resultado de la petición. La justificación se conserva; consultá el estado vigente antes de volver a intentar.');
    }
    } catch (_) {
      rejectionFailure(elt, 'No se pudo iniciar el rechazo con la autorización de Microsoft. La justificación se conserva; no se envió la petición de rechazo.', 'warn');
      if (elt.hasAttribute?.('data-dw-busy')) window.dwNotifyResult?.('warn', 'No se pudo iniciar con la autorización de Microsoft; no se envió la petición. La justificación se conserva.');
    } finally { preparing.delete(elt); }
  });
  document.addEventListener('htmx:configRequest', event => {
    const elt = event.detail?.elt;
    if (!needsWrite(elt)) return;
    const acquired = resolved.get(elt);
    event.detail.parameters['graph_token'] = acquired?.token || '';
    if (acquired?.admissionConfirmed) event.detail.parameters['confirm_admission'] = 'yes';
    resolved.delete(elt);
  });
  document.addEventListener('click', async event => {
    const open = event.target.closest('[data-solicitudes-reject-open]');
    if (open) {
      const form = open.closest('form');
      if (window.Alpine.$data(form).dirty) {
        await dwConfirm({title: 'Hay cambios sin guardar',
          message: 'Guardá tus cambios o recargá la solicitud para descartarlos antes de rechazar o derivar. No se guardó ni descartó tu borrador.',
          confirmLabel: 'Entendido'});
        return;
      }
      const dialog = document.getElementById('solicitudes-reject-dialog');
      if (!dialog) return;
      // Misma decisión de admisión, dos acciones («Otras acciones»): el diálogo existente adopta la elegida (valor + textos).
      const decision = open.dataset.decision === 'reject' ? 'reject' : 'derive';
      const field = dialog.querySelector('[data-solicitudes-decision]'); if (field) field.value = decision;
      dialog.querySelectorAll('[data-decision-copy]').forEach(node => { node.hidden = node.dataset.decisionCopy !== decision; });
      dialog.querySelector('form')?.setAttribute('data-dw-busy', decision === 'reject' ? 'Rechazando la solicitud…' : 'Derivando a Operaciones…');
      dialog.showModal();
      return;
    }
    const reclassify = event.target.closest('[data-solicitudes-reclassify-open]');
    if (reclassify) {
      const form = reclassify.closest('form');
      if (form && window.Alpine.$data(form).dirty) {                         // reorganizar la pantalla descartaría la edición en curso
        await dwConfirm({title: 'Hay cambios sin guardar',
          message: 'Guardá tus cambios o recargá la solicitud para descartarlos antes de reclasificar. No se guardó ni descartó tu borrador.',
          confirmLabel: 'Entendido'});
        return;
      }
      if (document.querySelector('[data-solicitudes-reclassify-form].htmx-request')) return;   // ya se está preparando: sin doble ejecución
      document.getElementById('solicitudes-reclassify-dialog')?.showModal();
      return;
    }
    if (event.target.closest('[data-solicitudes-reject-cancel]')) {
      document.getElementById('solicitudes-reject-dialog')?.close();
      return;
    }
    const button = event.target.closest('[data-solicitudes-authorize]');
    if (!button) return;
    button.disabled = true;
    const status = button.parentElement.querySelector('[data-solicitudes-authorize-status]');
    try {
      const token = await window.dwSolicitudesWriteToken({interactive: true});
      status.className = 'callout callout--feedback callout--' + (token ? 'success' : 'warn');
      status.textContent = token ? 'Autorización recuperada. Podés volver a enviar el formulario.' : 'No se pudo autorizar la escritura. Conservá tu borrador y consultá los permisos de Microsoft.';
    } finally { button.disabled = false; }
  });
  // Reclasificar (operación coordinada): la confirmación GLOBAL junta los campos de cada contenedor como `<scope>.<campo>` (los formularios
  // no pueden anidarse); los contenedores ya confirmados están en un `fieldset[disabled]` y no viajan. El servidor admite solo los campos de
  // cada rol. Errores/estados vuelven como evento `solicitudes-reclass-state`: se marca cada contenedor (se expande si hay error) sin tocar
  // lo ingresado; lo confirmado queda bloqueado con su número.
  window.dwReclassValues = () => {
    const out = {reclass_token: document.getElementById('solicitudes-reclass-token')?.value || ''};
    document.querySelectorAll('[data-reclass-form]').forEach(form => {
      new FormData(form).forEach((value, name) => {
        const key = form.dataset.reclassForm + '.' + name;
        out[key] = key in out ? [].concat(out[key], value) : value;
      });
    });
    return out;
  };
  document.addEventListener('solicitudes-reclass-state', event => {
    const {errors = {}, steps = {}} = event.detail || {};
    const done = (key, step) => step && (step.state === 'created' || (key === 'orig' && step.state === 'updated'));
    document.querySelectorAll('[data-reclass-container]').forEach(container => {
      const key = container.dataset.reclassContainer, step = steps[key];
      const message = errors[key] || (step && !done(key, step) ? step.error : '') || '';
      const box = container.querySelector('[data-reclass-error]');
      if (box) { box.hidden = !message; box.querySelector('p').textContent = message; }
      if (message) container.open = true;
      if (step) {
        container.classList.toggle('is-reclass-done', !!done(key, step));
        const fields = container.querySelector('.solicitudes-reclass-fields'); if (fields) fields.disabled = !!done(key, step);
        const label = container.querySelector('[data-reclass-state]');
        if (label) label.textContent = step.state === 'created' ? 'Creada · #' + step.id : done(key, step) ? 'Actualizada' : '';
      }
    });
  });
  // Antes del swap se vacía el panel: la «Solicitud Original» trae los MISMOS ids que el formulario saliente (`sol-project`, `sol-person`…)
  // y el settle de htmx emparejaría ambos y restauraría su `style`, borrando el `display:none` de `x-show` (desplegables abiertos sin uso).
  document.addEventListener('htmx:beforeSwap', event => {
    if (event.detail.shouldSwap && event.detail.requestConfig?.elt?.matches?.('[data-solicitudes-reclassify-form]')) event.detail.target.replaceChildren();
  });
})();
