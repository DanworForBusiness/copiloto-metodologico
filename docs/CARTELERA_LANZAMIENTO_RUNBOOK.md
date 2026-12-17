# Cartelera Virtual — lanzamiento: portada del correo, validación en DigitalOcean y depuración de Comunidad

Runbook operativo. **Nada de esto se ejecuta sin el GO explícito del owner**: ni el envío real de correos ni el borrado de datos productivos.

## 1. Qué cambia

- **Portada del correo por edición** (`mail_cover`). Es la pieza gráfica terminada que entrega Capital Humano.
  - Se confirma en el mismo paso de «Publicar ahora» o «Programar»: se ratifica la portada que ya está, se reemplaza o se sube si falta.
  - La carga reutiliza el mismo servicio multimedia de la Cartelera (`POST /cchh/cartelera/media`, alcance `novedades`). El original va a la carpeta gobernada de SharePoint `Novedades/<mes>`.
  - Es una imagen distinta de la del banner del portal (`cover_image`).
  - Sin portada confirmada, la edición no se publica ni se programa (validación del servidor).
- **Correo**:
  - Asunto fijo: `Danwor | Novedades de Cartelera Virtual`.
  - El cuerpo es solo la portada, embebida como adjunto inline (`cid:`) en JPEG, o en PNG si tiene transparencia. Va alineada a la izquierda, a un ancho máximo de 960 px (como los envíos manuales de CCHH), en su proporción y sin recortes.
  - Toda la imagen enlaza a `https://danwor.com/cchh/cartelera/?edicion=<mes>`.
  - Si el cliente bloquea las imágenes, queda solo el texto alternativo, también enlazado.
  - No lleva título, resumen, botón, cabecera ni pie.
  - Para verlo no hacen falta enlaces públicos ni permisos de SharePoint.
- **Destinatarios**: hay una única fuente, `NOTIFICATIONS_HC_CARTELERA_RECIPIENTS`, que se usa solo como To.
  - El evento no tiene Cc ni Bcc. Ninguna otra variable suma destinatarios; hay un test que lo verifica con el resto de las variables cargadas.
  - Se retira `NOTIFICATIONS_CARTELERA_RECIPIENTS`. Si existía en DO, se puede borrar: el código ya no la lee.
- **Vista previa del correo** en Gestión: `GET /cchh/cartelera/ediciones/<mes>/correo?portada=<id>`. Solo la ve Capital Humano y usa la misma plantilla y el mismo armado que el envío. No envía nada.
- **Idempotencia** (sin cambios): la clave es `<mes>:<published_at>`. Un refresco, un reintento o una nueva pasada del programador no duplican el correo. Una re-publicación tras retirar la edición sí genera un correo nuevo, porque es otra publicación efectiva.

## 2. Configuración en DigitalOcean (la carga el owner)

| Variable | Valor |
|---|---|
| `NOTIFICATIONS_HC_CARTELERA_RECIPIENTS` | las 2 direcciones de los responsables de CCHH + la del owner, separadas por `;` |
| `NOTIFICATIONS_ENABLED` | `true` (ya vigente) |
| `NOTIFICATIONS_CARTELERA_RECIPIENTS` | eliminar si existe (ya no se usa) |

`SPACES_PERSIST_PATHS` debe incluir `notifications`. Ya es requisito vigente: sin eso, un redeploy pierde el registro anti-duplicados.

## 3. Validación productiva controlada (después del deploy y del GO)

1. **Preflight**, sin envío:
   - En el log de arranque debe aparecer `notificaciones por correo: habilitadas` y no debe aparecer ningún error de registro no persistido.
   - En Gestión → Ediciones, abrir la edición de prueba, «Programar» y luego «Cancelar» en el diálogo. Debe verse la vista previa del correo.
2. **Edición de prueba**: un mes futuro sin uso (por ejemplo `2027-02`), con título y contenido mínimo.
3. **Programar a +10 minutos**:
   - En el diálogo, subir la pieza real y verificar la vista previa: proporción, sin recortes.
   - «Confirmar y programar». La edición debe quedar en estado *Programada* y su historial debe decir «Programó la publicación…».
4. **Persistencia**: recargar la página y esperar un redeploy, si coincide. La edición sigue programada con la misma portada (`mail_cover`).
5. **Programador**: corre cada 60 s. A la hora programada, la edición pasa a *Publicada* y el historial muestra «Publicación programada efectiva» con el actor «programador».
6. **Correo**: llega exactamente un correo a los 3 destinatarios.
   - Verificar en Outlook escritorio, en OWA y en el celular: la imagen se ve sin pedir descarga (es inline) y el clic abre la edición.
   - Revisar los encabezados: no hay Cc ni Bcc.
7. **Sin duplicados**:
   - Recargar Gestión y esperar 2 o 3 pasadas del programador: no llega otro correo.
   - El registro `notifications/human_capital_cartelera_published/<hash>.json` debe quedar en estado `accepted` y con `attempts: 1`.
8. **Cierre**: retirar la edición de prueba y eliminarla. Las interacciones se purgan solas.

**Rollback**: vaciar `NOTIFICATIONS_HC_CARTELERA_RECIPIENTS`. El evento queda registrado como «sin destinatarios» y no se envía nada. La publicación en el portal no se ve afectada.

## 4. Depuración excepcional de Comunidad

Se hace con el script `scripts/cartelera_comunidad_cleanup.py`, en la consola del contenedor productivo. Ese contenedor ya tiene los datos restaurados desde Spaces.

```
python scripts/cartelera_comunidad_cleanup.py inventory --json /tmp/inv.json   # solo lectura: conteos, extractos y HUELLA
python scripts/cartelera_comunidad_cleanup.py backup --out /tmp/comunidad_bkp  # zip con manifiesto SHA-256 (no borra)
#   → descargar el zip y guardarlo fuera del contenedor ANTES de seguir
python scripts/cartelera_comunidad_cleanup.py apply --backup /tmp/comunidad_bkp/<zip> --confirm <huella>
```

- **Alcance por defecto (`comunidad`)**:
  - Se borran las publicaciones del muro (encuestas incluidas) con sus votos, reportes y reacciones.
  - Se borran los comentarios y respuestas sobre publicaciones, con sus reacciones.
  - `--scope social` suma las interacciones sobre Novedades y sobre los saludos. Decidirlo según el inventario.
- **Se conserva siempre**:
  - Identidades (`people`) y preferencias (`prefs`).
  - Ediciones, cumpleaños, saludos y configuración (`settings`, que incluye accesos y moderadores).
  - Permisos y el resto de las verticales.
  - El registro de moderación (`modlog`) se conserva salvo `--include-modlog`.
- **Protecciones**:
  - `apply` solo borra si el respaldo coincide exactamente con el estado actual y además se repite la huella.
  - Si alguien publica o reacciona entre el respaldo y el borrado, aborta.
- **Imágenes de Comunidad**: quedan sin referencia, así que el Hub deja de servirlas a terceros. El inventario las lista.
- **Notificaciones de la campana**: se calculan desde estos datos y desaparecen solas.
