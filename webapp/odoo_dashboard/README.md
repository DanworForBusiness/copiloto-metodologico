# Tablero ODOO — integración provisoria AS-IS

Ruta: `/comercial/tablero-odoo/`, Gestión Comercial → CRM → Tablero ODOO.
El documento original se presenta en un iframe same-origin, sin adaptar su UX.
Los cambios de integración están enumerados en PROVENANCE.json; origen intacto.

La cookie `dw_session` y `commercial_access` del Hub son la única autoridad.
La frontera protege página, documento, APIs y assets. Escrituras exigen además
el guard same-origin existente. No hay login, registro, contraseñas, usuarios
administrables ni endpoints para leer/escribir credenciales. No hay CORS '*'.
No se cambian cookies, CSP o MSAL transversales del Hub.

El cliente original conserva requests/JSON-RPC, timeout, encoding y consultas.
Usa las cuatro variables ODOO_URL, ODOO_DB, ODOO_USERNAME y ODOO_API_KEY del
entorno del Hub; nunca van al navegador. Los errores del proveedor se sanitizan.
Los handlers legacy bloqueantes corren secuencialmente fuera del event loop
del Hub. No se agrega servidor, proceso, infraestructura o variable de entorno.

## SQLite EFÍMERO — aceptación expresa del owner

`tempfile.gettempdir()/danwor-tablero-odoo/dashboard.sqlite3`, inicialización
automática. **Objetivos, tareas, preferencias, feedback y archivados pueden
perderse al reiniciar, reciclar o desplegar la aplicación.** No hay backup,
replicación ni adaptación a Spaces. Un reinicio puede conservar el archivo si
el filesystem sigue existiendo: eso NO constituye garantía de durabilidad.

No se copia users.db ni se usan usuarios/passwords legacy. hub_identities solo
relaciona el subject ya autenticado con un ID determinista de 52 bits; una
colisión se rechaza, nunca asigna preferencias ajenas. El ID se mantiene tras
recrear SQLite y las claves de preferencias del navegador quedan por usuario.
Objetivos y archivados mantienen su semántica compartida original; el resto
conserva la separación por usuario. No hay un rol administrador nuevo.

## Homologación

Ingresar por el login normal del Hub con acceso Comercial; abrir la nueva
entrada desde CRM. Probar filtros, gráficos, Odoo, objetivos/orden/tareas y
feedback. Anónimo/expirado requieren sesión; usuario sin Comercial obtiene403
también consultando APIs/assets directamente. Configuración y usuarios legacy
no existen. Regresión del CRM actual y pruebas aisladas en
`tests/webapp/test_odoo_dashboard.py`; no necesitan Odoo ni secretos reales.
Conservar el CRM Danwor existente. Sin push/PR/merge/deploy hasta GO posterior.

## Instancia local de revisión

URL: http://localhost:8137/comercial/tablero-odoo/

Desde este worktree, con el entorno Python existente del Hub:

```powershell
& 'C:\Users\Joe\ArquitectoDanwor\.venv\Scripts\python.exe' -X utf8 -B -m devtools.tablero_odoo_review --port 8137 --hub-env-file 'C:\Users\Joe\ArquitectoDanwor\.env'
```

El launcher lee exclusivamente las claves de identidad/Odoo necesarias del
archivo privado existente, en memoria. No copia secretos ni cambia ese archivo.
Usa el login Microsoft habitual; no crea sesiones sintéticas para la revisión.

Verificación local: 154 pruebas de integración/seguridad satisfactorias.
Regresión Comercial: 1548 pruebas satisfactorias en la primera pasada; la única
expectativa desactualizada era el conteo de entradas de navegación (tres en vez
de cuatro). Corregida esa expectativa, el módulo de navegación completo y las
pruebas de integración finalizaron con 187/187 satisfactorias. No quedan fallos
pendientes de esa selección. JavaScript validado con node --check.
Login real Microsoft, conexión/lectura Odoo y cambio de filtro Pipeline
verificados en navegador, sin escrituras remotas. La homologación final visual
y funcional del owner y la calificación del despliegue siguen pendientes.
