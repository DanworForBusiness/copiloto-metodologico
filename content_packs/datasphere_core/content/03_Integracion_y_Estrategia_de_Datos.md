---
module: "03"
title: "Integración y Estrategia"
nav_label: "03 · Integración y Estrategia de Datos"
tags: ["module:03", "domain:integration", "domain:data-strategy"]
key_topics:
  - id: data_contract
    label: Contratos
    heading: "Contrato de Datos vs. Data Product"
  - id: integracion
    label: Integración
    heading: "Arquitectura de Integración"
  - id: extraccion
    label: Extracción
    heading: "Estrategia de Extracción"
  - id: cds_views
    label: Vistas CDS
    heading: "Tipos de Vistas CDS"
  - id: tablas_remotas
    label: Tablas Remotas
    heading: "Tablas Remotas"
  - id: portabilidad_tipos
    label: Portabilidad de tipos
    heading: "Modelo de Integración Híbrido"
roadmap:
  - stage: "Contrato"
    tagline: "Qué te comprometés a entregar y bajo qué arquitectura"
    sections:
      - "¿Qué es una API?"
      - "Modelo de Integración Danwor"
      - "Contrato de Datos vs. Data Product"
      - "Descubrimiento de contratos SAP"
      - "Arquitectura de Integración"
      - "Integración Legacy vs. Moderna"
  - stage: "Extracción"
    tagline: "Cómo sacás el dato de origen sin romper clean core"
    sections:
      - "Estrategia de Extracción"
      - "Tipos de Vistas CDS"
      - "Extracción vía API Corporativa"
      - "Clean Core aplicado a extracción"
  - stage: "Materialización"
    tagline: "Dónde vive el dato: federar, persistir o híbrido, y por qué conexión"
    sections:
      - "Tablas Remotas"
      - "Federación vs. Persistencia"
      - "Modelo de Integración Híbrido"
      - "Tipos de Conexión"
      - "Integración APIs REST"
  - stage: "Referencia"
    tagline: "Patrones de código y templates listos para bajar"
    optional: true
    sections:
      - "Referencia Técnica"
scope: |
  Cubre extracción e integración desde sistemas origen hacia SAP Datasphere:
  frameworks ODP y ABAP CDS, mecanismos de extracción (Full/Delta/CDC),
  estrategias de integración (federación vs persistencia vs híbrido),
  tipos de conexión (DP Agent, Cloud Connector, SDA), integración mediante APIs REST
  (orquestar la API o ingestar y persistir sus resultados) y clean core aplicado
  a extracción. No cubre modelado dentro de Datasphere ni configuración
  de espacios o conexiones en la UI de Datasphere.
  ODP-SAPI: extractores tradicionales de BW (ej: 0CUSTOMER_ATTR, 0MATERIAL_ATTR)
  reutilizables en Datasphere siempre que estén whitelisteados según nota SAP de
  compatibilidad. Son la API ODP para datasources BW existentes.
  ODP-CDS: vistas CDS ABAP con anotaciones @Analytics.dataExtraction habilitadas,
  enfoque moderno y clean core para integración con Datasphere vía ODP/ABAP_CDS.
  Ambos comparten el framework ODP/ODQ como mecanismo de transporte con soporte delta.
  La estrategia depende del origen y de la versión técnica: ECC vs S/4HANA,
  SAP_BASIS/SAP_ABAP, release S/4HANA (por ejemplo 2020/2021/2023) y nivel FPS
  pueden habilitar, limitar o cambiar las capacidades disponibles.
  En escenarios modernos de S/4HANA, el DP Agent debe evaluarse como patrón legacy
  cuando existen capacidades vía Cloud Connector/SCC, protocolo HTTPS y servicio
  ABAP SQL correctamente configurado; no asumir su eliminación sin validar release,
  conectividad y compatibilidad.
  Para extracción hacia Datasphere, priorizar fuentes liberadas/autorizadas: ODP-SAPI,
  ODP-CDS y CDS Views habilitadas para extracción. La extracción directa de tablas base
  NO es una recomendación Danwor: si el cliente la espera, explicar por qué compromete
  gobernanza, estabilidad, semántica, rendimiento y futuros upgrades, y proponer una
  alternativa equivalente mediante APIs/extractores liberados, CDS o patrones ODP.
guardrails:
  - "DP Agent legacy no significa obsoleto ni inválido: sigue siendo válido cuando el contexto lo requiere, pero no debe elegirse por defecto si existen capacidades nativas modernas vía SCC/HTTPS/ABAP SQL que reduzcan operación, mantenimiento y acoplamiento. El mismo criterio aplica a orígenes que exponen una API REST: primero se distingue si el objetivo es orquestar la API o ingestar y persistir sus resultados (orquestar no es ingestar); para la ingesta persistida en el Object Store, priorizar la capacidad nativa (Custom REST Connection Type + Replication Flow) cuando satisface los requisitos funcionales y no funcionales, sin invalidar Generic HTTP/API Tasks o Integration Suite cuando exista una necesidad acreditada. Los caminos no son universalmente exclusivos ni equivalentes en capacidades. Entre una API sincrónica y una asincrónica no hay preferencia absoluta: la eficiencia de extracción se evalúa junto con la arquitectura completa de integración y persistencia."
  - "Desacoplar y encapsular contratos de integración es una práctica recomendada. El anti-pattern no es desacoplar, sino consumir contratos SAP funcionales directamente sin una capa gobernada/customer-managed, o encapsular sin ownership, versionado y SLA."
  - "La extracción directa de tablas base no debe presentarse como recomendación. Si el cliente la espera, explicar por qué no conviene y ofrecer alternativas gobernadas mediante APIs/extractores liberados, CDS u ODP."
  - "Extracción CDS/ODP: CDS DDIC-based es el baseline productivo por compatibilidad amplia con el framework ODP. La incrementalidad avanzada (CDC con mapping) requiere validar SAP_BASIS >= 7.56 y Nota SAP 3534086 antes de prometerla en Replication Flows; si no se cumple, usar delta byElement con timestamp confiable o full según criticidad, volumen y capacidad de recarga."
  - "Cloud Connector: no dar un procedimiento genérico sin aclarar primero el contexto operativo. Distinguir Cloud Connector administrado por el cliente vs conectividad bajo SAP RISE (que puede requerir Service Request o coordinación con SAP). SCC es túnel seguro y no procesa datos; para federación moderna con S/4HANA validar release, ABAP Platform, FPS y ABAP SQL Service antes de reemplazar DP Agent, y apoyarse en la guía oficial de configuración."
  - "En Replication Flows con CDC, las columnas internas Change_Type/Change_Date que Datasphere agrega a la tabla local NO son un contrato soportado: no construir transformaciones, Data Products ni lógica de negocio que dependa de ellas fuera de Premium Outbound Integration (Notas SAP 3725855 y 3634750)."
quick_action_guidance:
  "Guía operativa del módulo":
    context: |
      CONTEXTO EDITORIAL DANWOR PARA ESTA ACCIÓN - MÓDULO 03:
      - La guía operativa debe tratar integración y extracción como decisión arquitectónica de datos, no como lista genérica de conectores.
      - La decisión dominante debe partir de origen, versión/release, SAP_BASIS/SAP_ABAP, FPS, modalidad RISE/on-prem, conectividad disponible y fuente autorizada de extracción.
      - Para S/4HANA moderno, priorizar ODP-CDS / ABAP_CDS con CDS DDIC-based como patrón conservador para extracción hacia Datasphere, porque conserva compatibilidad productiva con ODP y muchas APIs CDS liberadas por SAP siguen este modelo.
      - Mencionar que CDS View Entity es una alternativa más moderna, pero no asumirla como default para ODP/CDS de extracción sin validar release, notas SAP y compatibilidad. Referenciar la sección "Tipos de Vistas CDS" cuando aparezca esta decisión.
      - No reducir DP Agent vs Cloud Connector a "nuevo vs obsoleto": DP Agent es legacy válido si el contexto lo exige; Cloud Connector/SCC + HTTPS + ABAP SQL Service puede reducir operación y acoplamiento si el landscape lo soporta. Referenciar la sección "Integración Legacy vs. Moderna".
      - Incluir readiness técnico: Note Analyzer / CNV_NA_DI, estado de notas SAP, usuario/servicio de integración y compatibilidad ABAP -> Datasphere antes de prometer Replication Flows o conectividad productiva.
      - Para delta, no limitarse a timestamp: diferenciar delta byElement vs CDC con mapping. CDC avanzado depende de release/SAP_BASIS, tipo de CDS y Nota SAP 3534086. Referenciar la sección "Extracción vía API Corporativa".
      - Mantener como guardrail fuerte que la extracción directa de tablas base no es recomendación Danwor; si aparece, ofrecer alternativa gobernada mediante ODP-SAPI, ODP-CDS, CDS Views liberadas o API corporativa.
    prompt: |
      INSTRUCCIÓN ESPECÍFICA PARA MÓDULO 03 - GUÍA OPERATIVA:
      La decisión dominante debe formularse como: elegir el mecanismo de integración/extracción autorizado según origen, release y compatibilidad técnica, priorizando ODP-CDS/CDS DDIC-based como patrón conservador para APIs de extracción hacia Datasphere cuando aplique.

      Incluí obligatoriamente:
      - Validación de origen y versión: ECC, S/4HANA, SAP_BASIS/SAP_ABAP, release/FPS y modalidad RISE/on-prem.
      - Referencia conceptual a "Tipos de Vistas CDS" para explicar DDIC-based vs CDS View Entity y por qué DDIC-based sigue siendo conservador para ODP/CDS de extracción.
      - Validación DP Agent vs Cloud Connector/SCC con ABAP SQL Service, sin llamar obsoleto al DP Agent.
      - Readiness de integración: Note Analyzer / CNV_NA_DI, estado de notas SAP y usuario/servicio de integración.
      - Delta: timestamp/byElement solo como patrón clásico; CDC con mapping como patrón avanzado sujeto a compatibilidad y Nota SAP 3534086.
      - Rechazo explícito de extracción directa de tablas base como recomendación.

      La recomendación Danwor final debe incluir esta idea explícitamente:
      "validando siempre la compatibilidad técnica, estado de Note Analyzer (CNV_NA_DI) y evitando la extracción directa de tablas base."

      Evitá una guía liviana centrada solo en "usar ODP-CDS". La salida debe sonar como criterio operativo de arquitectura de integración.
  "Checklist de implementación":
    context: |
      CONTEXTO EDITORIAL DANWOR PARA ESTA ACCIÓN - MÓDULO 03:
      - El checklist debe confirmar readiness técnico de integración/extracción antes de construir o activar flujos.
      - Debe cubrir origen, release, SAP_BASIS/SAP_ABAP, FPS, modalidad RISE/on-prem y conectividad.
      - Debe validar fuentes autorizadas: ODP-SAPI, ODP-CDS, CDS Views habilitadas para extracción y API corporativa.
      - Debe incluir Note Analyzer / CNV_NA_DI, notas SAP aplicables y usuario/servicio de integración.
      - Debe distinguir DP Agent vs Cloud Connector/SCC + HTTPS + ABAP SQL Service sin tratar DP Agent como obsoleto.
      - Debe incluir delta clásico byElement y CDC con mapping como alternativas sujetas a compatibilidad.
      - Debe rechazar extracción directa de tablas base como práctica recomendada.
    prompt: |
      INSTRUCCIÓN ESPECÍFICA PARA MÓDULO 03 - CHECKLIST DE IMPLEMENTACIÓN:
      Construí un checklist operativo de integración/extracción hacia SAP Datasphere.

      Debe validar:
      - Origen: ECC, S/4HANA, BW o no-SAP.
      - Release/FPS y componentes técnicos SAP_BASIS/SAP_ABAP.
      - Modalidad RISE/on-prem y restricciones de conectividad.
      - Fuente autorizada: ODP-SAPI, ODP-CDS, CDS View liberada o API corporativa.
      - Whitelist/notas SAP aplicables.
      - Note Analyzer / CNV_NA_DI y estado de notas.
      - Usuario/servicio de integración.
      - Cloud Connector/SCC, ABAP SQL Service y protocolo HTTPS cuando aplique.
      - DP Agent solo si el contexto lo requiere.
      - Estrategia delta: FULL, byElement o CDC con mapping.
      - Pruebas de ODQ, Replication Flow/Data Flow y monitoreo.
      - Ownership, versionado y SLA del contrato/API corporativa.

      Si aparece expectativa de extracción directa de tablas base, convertirla en punto de bloqueo y proponer alternativa gobernada.
  "Errores frecuentes":
    context: |
      CONTEXTO EDITORIAL DANWOR PARA ESTA ACCIÓN - MÓDULO 03:
      - Los errores deben centrarse en decisiones de integración/extracción, no en modelado ni reporting.
      - Evitar lenguaje alarmista: DP Agent es legacy, no obsoleto.
      - Tratar la extracción directa de tablas base como anti-pattern fuerte.
      - Incluir errores de compatibilidad de release, Note Analyzer, usuario de servicio, notas SAP y delta/CDC.
      - Tratar desacoplamiento/encapsulación como buena práctica; el error es consumir contratos funcionales SAP sin contrato propio, ownership o versionado.
    prompt: |
      INSTRUCCIÓN ESPECÍFICA PARA MÓDULO 03 - ERRORES FRECUENTES:
      Priorizá estos errores:
      - Extraer tablas base directamente en lugar de fuentes autorizadas.
      - Asumir CDS View Entity como default para ODP/CDS de extracción sin validar compatibilidad.
      - No validar release, SAP_BASIS/SAP_ABAP, FPS o notas SAP.
      - No ejecutar o no resolver Note Analyzer / CNV_NA_DI.
      - Llamar obsoleto al DP Agent o elegirlo por defecto sin evaluar SCC/HTTPS/ABAP SQL.
      - Configurar Cloud Connector sin ABAP SQL Service, usuario de integración o permisos adecuados.
      - Prometer delta avanzado/CDC mapping sin validar compatibilidad técnica y Nota SAP 3534086.
      - Consumir contratos SAP funcionales directamente sin API corporativa/customer-managed cuando el caso requiere encapsulación.
      - Elegir federación o persistencia sin evaluar volumen, latencia, SLA y costo operativo.

      Para cada error, explicá causa raíz, impacto y corrección Danwor.
  "Ejemplos prácticos":
    context: |
      CONTEXTO EDITORIAL DANWOR PARA ESTA ACCIÓN - MÓDULO 03:
      - Los ejemplos deben salir de las secciones del módulo: arquitectura de integración, estrategia de extracción, integración legacy vs moderna, federación vs persistencia y templates CDS/API corporativa.
      - No inventar casos si el módulo ya ofrece escenarios suficientes.
      - Usar apéndices o biblioteca solo como complemento, no como sustituto del criterio del módulo.
    prompt: |
      INSTRUCCIÓN ESPECÍFICA PARA MÓDULO 03 - EJEMPLOS PRÁCTICOS:
      Construí ejemplos concretos de integración/extracción:
      - S/4HANA moderno: ODP-CDS/CDS DDIC-based como API de extracción conservadora, con validación de release y notas.
      - ECC/BW: reutilización ODP-SAPI/ODQ cuando el extractor está liberado/whitelisteado.
      - DP Agent vs Cloud Connector/SCC: cuándo mantener patrón legacy y cuándo evolucionar a HTTPS/ABAP SQL.
      - API corporativa CDS: cuándo encapsular una fuente funcional SAP en contrato propio.
      - Federación vs persistencia: cuándo priorizar acceso remoto y cuándo materializar.

      Para cada ejemplo, indicá fuente interna usada, decisión Danwor, por qué esa y no otra, y riesgo si se elige mal.
out_of_scope_redirect:
  - keywords: ["tipo semantico", "tipos semanticos", "uso semantico", "semantic type",
               "fact", "dimension", "texto dimension", "jerarquia", "capa business",
               "capa consumption", "business layer", "consumption layer",
               "modelado datasphere", "modelo analitico", "vista analitica",
               "entidad de negocio", "business entity", "data access control",
               "espacio datasphere", "space datasphere"]
    module: "04"
    label: "Modelado en SAP Datasphere"
    message: "Ese tema corresponde al módulo 04 · Modelado en SAP Datasphere, que cubre Semantic Types, capas Business/Consumption y modelado analítico."
intent_assets:
  - keywords: ["codigo CDS", "código CDS", "vista CDS", "template CDS", "ejemplo CDS",
               "crear CDS", "escribir CDS", "CDS extracción", "CDS datasphere",
               "ayuda CDS", "CDS view", "ABAP CDS extracción", "DDIC CDS",
               "define view", "sqlViewName", "ODP CDS DDIC"]
    description: "Template CDS DDIC-based para extracción hacia SAP Datasphere"
    asset: "https://danwor.sharepoint.com/:t:/s/PrcticaAnalytics/IQCpgsn98NNWQLd3WDj4SsNkAWEQMUwcLRS0EtKL6Y1oiew?e=n2OdL4"
    language: "abap"
  - keywords: ["codigo CDS", "código CDS", "vista CDS", "template CDS", "ejemplo CDS",
               "crear CDS", "escribir CDS", "CDS view entity", "view entity",
               "define view entity", "CDS entity", "template CDS entity"]
    description: "Template CDS View Entity-based para extracción hacia SAP Datasphere"
    asset: "https://danwor.sharepoint.com/:t:/s/PrcticaAnalytics/IQBVd62iU6Q5RYWiHrFkDxuPAbAfk-hkIFCeAoBmeGUC7Vc?e=cPFjN7"
    language: "abap"
---

# 03 Integracion y Estrategia

## {dw-black}¿Qué es una {dw-gold}API?

Una API (Application Programming Interface) es una **interfaz de acceso**: un contrato técnico que define *qué* datos u operaciones expone un sistema y *cómo* consumirlos, sin que quien consume necesite conocer la implementación interna. Su valor es **desacoplar**: el origen puede cambiar por dentro mientras el contrato se mantiene estable para quien lo usa.

En SAP, «API» abarca mecanismos distintos, no un único estilo técnico: una CDS View liberada para extracción, un extractor ODP-SAPI, un servicio OData o una API REST son todas interfaces de origen, con contratos y capacidades diferentes. No todas son REST ni OData, y un extractor ODP-SAPI **no es** una API REST: cada una tiene su protocolo, su semántica y sus condiciones de delta. Para cómo se resuelve el contrato en SAP, ver [Extracción vía API Corporativa](#extraccion-via-api-corporativa); para orígenes que exponen una API REST, ver [Integración APIs REST](#integracion-apis-rest); para elegir la interfaz de extracción según el caso, usá el árbol:

{{tree_button: Opciones de Extracción}}

## {dw-black}Modelo de Integración {dw-gold}Danwor
{{section_meta: keywords="API extracción, API corporativa, data product, contrato de datos"}}
{{subtitle: no-gap}}
> La integración se define por el contrato de datos, no por la tecnología.

  - Toda integración se expone como una API
  - Nunca se consumen tablas como contrato
  - Se separa API funcional SAP (interfaz estándar autorizada, p. ej. CDS estándar u ODP-SAPI) de API Corporativa (contrato propio del cliente, habitualmente una CDS de integración)
  - El contrato de datos tiene un dueño. Ese dueño define su alcance, ciclo de vida y compatibilidad:

{{html_embed: ../assets/danwor-modelo-integracion-dataproduct.html height=650 default_mode=modelo}}

{{subtitle: no-gap}}
> Una API de integración no siempre debe resolver todo: Puede cubrir uno o más de estos roles:

  - Extracción (delta / CDC)
  - Contrato de datos
  - Enriquecimiento

{{callout: title="Contrato Propio" tone="punch" icon="🛡️"}}
La API Corporativa es el momento en que el dato pasa de pertenecer a SAP a pertenecer al cliente.
{{/callout}}

## {dw-black}Contrato de Datos vs. {dw-gold}Data Product
{{section_meta: keywords="API extracción, API corporativa, data product, contrato de datos"}}
{{subtitle: no-gap}}
{{support: SAP Help Data Products BDC="https://help.sap.com/docs/SAP_DATASPHERE/e4059f908d16406492956e5dbcf142dc/b07e95d07a1e4569b87d9bb57b732bcf.html?locale=en-US"}}
> En el modelo Danwor, ambos conceptos se utilizan de forma equivalente en el contexto de consumo.

  - El contrato de datos define estructura, semantica y reglas de acceso. Responde a **¿Qué prometemos entregar?**
  - El Data Product representa su materialización lista para ser consumida. Responde a **¿Cómo lo entregamos?**

### Data Products:
{{subtitle: no-gap}}
> El resultado del modelo de integración es la construcción de Data Products gobernados, reutilizables y orientados a negocio
{{html_embed: ../assets/danwor-modelo-integracion-dataproduct.html height=420 default_mode=dp}}

El contrato de extracción no necesariamente resuelve todo el contrato de negocio. Una CDS estándar y un extractor ODP-SAPI pueden constituir fuentes igualmente válidas, aunque aporten distintos grados de semántica funcional según el objeto concreto. La semántica que el origen no resuelve —o que requiere adaptación a las definiciones corporativas— debe completarse en la capa de Armonización (2*) de Datasphere, antes de publicar un modelo gobernado y reutilizable.

{{callout: title="Contrato Propio" tone="punch" icon="🤝"}}
En la práctica, el Data Product es el contrato de datos expuesto al negocio.
{{/callout}}

Cuando el Data Product se publica en BDC como **Delta Share**, el destino fija condiciones sobre el contrato: se agregan tablas locales de un espacio HDLF (no vistas), sin filtrar columnas ni filas, y solo con tipos soportados. Qué tipos requieren una decisión de contrato y dónde conviene tomarla se explica en [Del tipo del runtime al tipo del contrato](/modules/03_Integracion_y_Estrategia_de_Datos?pack={{pack}}#modelo-de-integracion-hibrido).


{{tree_button: Resolución de Contrato}}

## {dw-black}Descubrimiento de {dw-gold}contratos SAP
{{section_meta: keywords="SAP Business Accelerator Hub, api.sap.com, API Business Hub, descubrir APIs SAP, contratos estándar SAP, buscar CDS estándar, catálogo de APIs SAP, data products SAP, contrato estándar antes de desarrollar"}}
{{support: SAP Business Accelerator Hub="https://api.sap.com/"}}
{{subtitle: no-gap}}
> Antes de desarrollar una interfaz propia, explorá los contratos estándar que SAP ya publica y evaluá si son idóneos técnica y funcionalmente para tu caso.

{{callout_row}}
{{callout: title="APIs" tone="note" icon="🔌"}}
Interfaces estándar para integración de procesos y datos.

<link url="https://api.sap.com/content-type/API">Explorar APIs ↗</link>
{{/callout}}
{{callout: title="CDS Views" tone="note" icon="🧩"}}
Vistas CDS y contratos semánticos estándar del modelo de datos de SAP.

<link url="https://api.sap.com/content-type/CDSViews">Explorar CDS Views ↗</link>
{{/callout}}
{{callout: title="Data Products" tone="note" icon="📦"}}
Productos de datos reutilizables que SAP publica listos para consumo.

<link url="https://api.sap.com/dataproducts">Explorar Data Products ↗</link>
{{/callout}}
{{/callout_row}}

{{callout: title="Descubrir no es habilitar" tone="punch" icon="🔎"}}
Que un activo figure en Business Accelerator Hub no demuestra por sí solo:
- compatibilidad con el release del sistema SAP del cliente
- habilitación para extracción o consumo desde Datasphere
- capacidad incremental o CDC
- autorización de consumo o derechos sobre un Data Product

**Es el punto de partida del contrato: la decisión de extracción se valida con evidencia en la etapa siguiente.**
{{/callout}}

## {dw-black}Arquitectura de {dw-gold}Integración
{{section_meta: keywords="arquitectura integración, arquitectura de integración, diagrama integración, componentes integración, flujo integración, cómo integra datasphere, landscape integración, visión general integración"}}
{{semantic_summary}}
La Arquitectura de Integración muestra cómo SAP Datasphere se conecta con sistemas origen SAP mediante capacidades modernas y legacy. Para S/4HANA moderno se prioriza el acceso desacoplado vía Cloud Connector/SCC, HTTPS y servicio ABAP SQL cuando el release y FPS lo soportan. Para escenarios ECC, S/4HANA con restricciones de versión, o casos donde el DP Agent sigue siendo requerido, se valida el patrón legacy antes de reemplazarlo. Legacy no significa obsoleto: el riesgo es elegir DP Agent por defecto cuando existen capacidades nativas que resuelven el mismo objetivo con menor operación y acoplamiento. La decisión depende de origen, release, SAP_BASIS/SAP_ABAP, conectividad, protocolo disponible, compatibilidad de extracción y necesidad de federación, replicación o persistencia. Desacoplar y encapsular contratos de integración es deseable; el anti-pattern es consumir contratos SAP funcionales directamente sin capa customer-managed o encapsular sin ownership, versionado y SLA. Las fuentes recomendadas para extracción gobernada son ODP-SAPI, ODP-CDS y CDS Views habilitadas para extracción. La extracción directa de tablas base no debe presentarse como recomendación: ante esa expectativa, explicar por qué no conviene y ofrecer alternativas gobernadas que cumplan el mismo objetivo sin comprometer escalabilidad, gobernanza ni upgrades.
{{/semantic_summary}}

{{support: SAP Help DP Agent="https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4576253840.html?locale=en-US&version=LATEST" SAP Help Cloud Connector="https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4576253846.html?locale=en-US&version=LATEST"}}

> En escenarios de origen S/4HANA (*) donde no solo se elimina el DP Agent, se desacopla el canal y el procesamiento. Para escenarios de origen ECC o cuando el DP Agent cumple un rol de integración crítico o única opción → ver slide legacy.

{{html_embed: ../assets/danwor-arquitectura-integracion.html height=780}}

{{callout_row}}
{{callout: title="Federación via Cloud Connector" tone="punch" icon="🔗"}}
Esta capacidad requiere ABAP 2021 FPS01 o superior, donde el servicio ABAP SQL se encuentra disponible de acuerdo a la nota SAP 3691070
{{/callout}}
{{callout: title="Federación via DP Agent" tone="punch" icon="🖥️"}}
El movimiento de datos puede resolverse tanto on-premise (donde el cliente provisiona un servidor propio) como RISE (donde lo provisiona SAP si existe un acuerdo comercial/instancia en el contrato)
{{/callout}}
{{/callout_row}}

## {dw-black}Integración Legacy vs. {dw-gold}Moderna
{{section_meta: keywords="DP agent, cloud connector, diferencia DP agent cloud connector, DP agent vs cloud connector, qué es DP agent, qué es cloud connector, cuándo usar DP agent, cuándo usar cloud connector, configurar cloud connector, configuración cloud connector, cloud connector datasphere, cloud connector on premise, cloud connector RISE, SAP RISE cloud connector, ABAP SQL service, cloud to on premise, tipos conexión datasphere, conexión segura datasphere, ETL datasphere, tunnel SAP"}}
{{support: SAP Help DP Agent="https://help.sap.com/docs/SAP_DATASPHERE/9f804b8efa8043539289f42f372c4862/f1a39d1a763e48c8872f45c110a5a4e2.html?locale=es-ES&q=DP+Agent&version=LATEST" SAP Help Cloud Connector="https://help.sap.com/docs/SAP_DATASPHERE/9f804b8efa8043539289f42f372c4862/35141e7668774958b5e59495f7a7828e.html?locale=es-ES&q=DP+Agent&version=LATEST" Config Cloud Connector="https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4576253846.html?locale=en-US&version=LATEST"}}

{{subtitle: no-gap}}
> Comparación de propósito, despliegue y alcance en SAP Datasphere

| Característica | DP Agent | Cloud Connector |
|---|---|---|
| **Propósito Principal** | Proveer datos desde sistemas fuente hacia SAP Datasphere | Habilitar comunicación segura entre sistemas locales y la nube |
| **Manejo de Datos** | Extracción, transformación y carga (ETL) | No procesa datos (*), solo comunicación segura |
| **Despliegue** | Se instala en la red del sistema fuente para ejecutar integración y ETL. En SAP on RISE esto lo hace SAP vía Service Request | Se instala en la red corporativa como “túnel seguro” hacia la nube, sin procesar datos |
| **Protocolos de Conexión** | Soporta ODP, RFC, SOAP para la extracción de datos | Soporta HTTP/HTTPS (ABAP SQL Service), RFC para la comunicación segura |
| **Alcance** | Integración de datos, operaciones ETL | Seguridad y comunicación para integración entre nube y sistemas locales |

(*) acceso federado vía servicios ABAP (HTTPS) requiere S/4HANA (ABAP Platform 2021 FPS01 o superior)

## {dw-black}Estrategia de {dw-gold}Extracción
{{section_meta: keywords="ODP, ODP-SAPI, ODP-CDS, extractores BW, extractores estándar, extractor SAP, SAPI, CDS extracción, mecanismo extracción, opciones extracción, whitelisteo, whitelist extractores, nota SAP compatibilidad, 0CUSTOMER_ATTR, 0MATERIAL_ATTR, datasource BW, BW extractor, ODP framework, ODQ, Operational Delta Queue, diferencia SAPI CDS, qué es ODP, cómo extrae ODP, ECC extracción, S4HANA extracción, BW modernización, origen datos SAP"}}

La estrategia de integración no es la misma si el origen de los datos es ECC, S/4HANA o si el proyecto en el que estamos trabajando busca modernizar un BW existente. Te ayudamos a identificar los distintos mecanismos de extracción y su implementación a través de un **árbol determinístico** de decisión guiada.
{{tree_button: Opciones de Extracción}}

## {dw-black}Tipos de {dw-gold}Vistas CDS
{{section_meta: keywords="tipos vistas CDS, vista CDS estándar, vista CDS custom, API Funcional SAP, wrapper, core-data services, core data services, CDS Views, DDL, DDIC, CDS, vista CDS, CDS view, CDS DDIC, DDIC-based CDS, CDS view entity, define view entity, define view, diferencia DDIC entity, DDIC vs entity, código CDS, crear CDS, escribir CDS, ayuda CDS, ejemplo CDS, CDS extracción, CDS datasphere, CDS S4HANA, ABAP CDS, anotaciones CDS, @Analytics, dataExtraction, vista extracción, cómo crear CDS, patrón CDS, referencia CDS, CDS FULL, CDS delta, CDC CDS, CDS change data capture, CDS timestamp, ODP CDS, CDS ODP extracción, CDS para datasphere, CDS hacia datasphere, estructura CDS, código extracción SAP, vista ABAP extracción"}}

{{support: SAP Help CDS Entity="https://help.sap.com/docs/ABAP_PLATFORM_NEW/f2e545608079437ab165c105649b89db/7c078765ec6d4e6b88b71bdaf8a2bd9f.html?locale=en-US&version=LATEST" SAP Help CDS DDIC-based="https://help.sap.com/docs/ABAP_PLATFORM_NEW/f2e545608079437ab165c105649b89db/7c078765ec6d4e6b88b71bdaf8a2bd9f.html?locale=en-US&version=LATEST#loioe3a611dc5f25472481a9cf4ad5066ba4" CDS para Extraccion="https://help.sap.com/docs/SAP_S4HANA_CLOUD/c0c54048d35849128be8e872df5bea6d/870d66c6bfc44d6c9f128c888f0c7957.html?utm_source=chatgpt.com&locale=en-US&version=LATEST"}}

{{subtitle: no-gap}}
>Desde ABAP 7.55 existen dos generaciones de vistas CDS, y si bien es la evolución natural de SAP (modernización por sobre legado), hay consideraciones importantes en nuestro contexto metodológico de cara a la extracción y framework ODP por los cuales inclusive SAP continúa apoyándose en CDS DDIC-based para sus propias API de extracción liberadas.

| Aspecto | CDS View Entity<br>(DDL Moderno) | CDS DDIC-based View<br>(DDIC Clásico) |
|---|---|---|
| **Naturaleza** | Modelo moderno ABAP CDS | Modelo clásico basado en DDIC |
| **SQL View** | ❌ No requiere | ✅ Requiere (`@AbapCatalog.sqlViewName`) |
| **Integración ABAP** | Alta (RAP, OData, Fiori) | Alta (frameworks legacy/estables) |
| **Capacidad DDL** |Avanzadas | Estándar |
| **Dependencia DDIC** | Baja | Alta |
| **Uso típico SAP** | Desarrollo moderno | Extracción / integración |
| **Compatibilidad** | Depende del release | Amplia entre releases |

{{subtitle: no-gap}}
>El tipo de vista no es una decisión de modernidad, sino de propósito. Elegir mal tiene consecuencias en compatibilidad ODP diseño SAP.

| Propósito Técnico | Tipo de Vista CDS |
|---|---|
| RAP/OData/Fiori | View Entity |
| Virtual Data Model (VDM) | View Entity |
| Integración Técnica | DDIC-based |
| Extracción de Datos | DDIC-based |

{{callout: title="Señal Arquitectónica" tone="punch" icon="💡"}}
SAP no migró sus propias APIs de extracción a View Entity. Ni omisión, ni olvido: sino una decisión técnica deliberada.
{{/callout}}

{{subtitle: no-gap}}
> Postura Danwor: para extractores ODP-CDS orientados a Datasphere, usar CDS DDIC-based como patrón conservador por compatibilidad amplia y porque muchas CDS estándar liberadas para extracción siguen ese modelo. Usar `define view entity` solo si el release ABAP/SAP, la nota aplicable y el mecanismo de consumo confirman soporte para ese escenario.

## {dw-black}Extracción vía {dw-gold}API Corporativa
{{section_meta: keywords="template extracción, template CDS, API corporativa, CDS extracción, anotaciones extracción, @Analytics.dataExtraction, delta byElement, change data capture, CDC mapping, SAP_BASIS 7.56, nota SAP 3534086, compatibilidad CDC, delta avanzado, extractor CDS, ABAP CDS Datasphere"}}
{{support: Template CDS DDIC="https://danwor.sharepoint.com/:t:/s/PrcticaAnalytics/IQCpgsn98NNWQLd3WDj4SsNkAWEQMUwcLRS0EtKL6Y1oiew?e=n2OdL4" Template CDS View Entity="https://danwor.sharepoint.com/:t:/s/PrcticaAnalytics/IQBVd62iU6Q5RYWiHrFkDxuPAbAfk-hkIFCeAoBmeGUC7Vc?e=cPFjN7" SAP Help CDS Annotations="https://help.sap.com/docs/ABAP_PLATFORM_BW4HANA/cc0c305d2fab47bd808adcad3ca7ee9d/630ce9b386b84e80bfade96779fbaeec.html?locale=en-US&version=LATEST" Nota SAP="https://me.sap.com/notes/3534086"}}
{{subtitle: no-gap}}
> Una vez identificada y validada la fuente de extracción según los criterios de evaluación, se implementa una CDS como API corporativa hacia Datasphere, utilizando CDS DDIC-based como mecanismo alineado al stack SAP y el marco ODP.

| Anotación | Proposito |
|---|---|
| **@Analytics.dataExtraction.enabled** | Habilita la vista CDS para extracción vía ODP |
| **@Analytics.dataExtraction.delta.byElement** | Define el campo lógico como puntero delta (extractor clásico) (usar solo si no se implementa CDC) (*1) | 
| **@Analytics.dataExtraction.delta.changeDataCapture** | Habilita CDC automático o manual (sujeto a compatibilidad de release y tipo de CDS) (*1) | 
| **@AccessControl.authorizationCheck:** | #NOT_REQUIRED > El control de acceso se gestiona desde Datasphere | 
| **@Analytics.dataCategory: #XXX** | Define el tipo semántico de objetos transaccionales o dimensionales (#FACT, #DIMENSION). ODP genera sufijos: $F \| $P |
| **@ObjectModel.dataCategory: #X** | Define el tipo semántico de objetos de texto o jerarquía (#TEXT, #HIERARCHY). ODP genera sufijos: $T \| $H |
| **@ObjectModel.supportedCapabilities:** | #EXTRACTION_DATA_SOURCE > No habilita funcionalidad, sino metadata declarativa/capability |
| **@ObjectModel.usageType.sizeCategory** | Define la categoría de tamaño del objeto: #S (<1000), #M (<100,000), #L (<10,000,000), #XL (<100,000,000), #XXL (>= 100M) |
| **@OData.publish: false** | Desactiva servicios Odata (no requeridos para uso en SAP Datasphere) (*2) |

>📌Tip! No forma parte del template, pero en casos donde NO se quiera heredar anotaciones de las capas inferiores: @Metadata.ignorePropagatedAnnotations: true

Del lado del Replication Flow que consume esta CDS: en modo Initial + Delta, Datasphere agrega dos columnas internas a la tabla local (`Change_Type` — L=carga inicial, A=upsert, D=delete — y `Change_Date`) para representar el ciclo de vida del registro. Son un objeto interno, no un contrato: no conviene construir transformaciones ni Data Products que dependan de ellas fuera de Premium Outbound Integration (Notas SAP 3725855, 3634750). La frecuencia con la que el flujo reintenta el delta también es configurable — default 1 hora, bajable a minutos o a modo near-real-time con 0/0 — conviene ajustarla al SLA real de consumo en vez de dejarla por inercia.

**La capacidad incremental no garantiza por sí sola la integridad del resultado.** Sea la fuente una CDS o un extractor ODP-SAPI, conviene distinguir tres planos:

1. **Capacidad:** si el mecanismo soporta delta (CDC, `delta.byElement` o la cola delta del extractor) en el release y la conexión disponibles.
2. **Semántica:** qué representa cada cambio entregado — el estado actualizado de un registro, un movimiento aditivo, una reversa o una eliminación.
3. **Persistencia:** cómo interpreta y persiste esos cambios el proceso de replicación en el destino.

La estrategia debe contemplar claves, actualizaciones, movimientos aditivos, reversas y eliminaciones según la semántica real del extractor y las capacidades del destino. SAP documenta escenarios condicionados de replicación incremental para objetos ODP sin clave primaria declarada, con destino a un espacio estándar de SAP Datasphere, mediante configuración de columnas clave (🔗[SAP Help](https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/3f70579c92434f4f88471bba2bd70893.html?locale=en-US&version=LATEST)). Su aplicabilidad debe verificarse según origen, conexión, versión y destino, garantizando unicidad, ausencia de nulos y consistencia del resultado.

{{callout: title="CDC Avanzado" tone="punch" icon="💡"}}
El soporte de delta avanzado (Change Data Capture con mapping) depende del SAP_BASIS (>= 7.56) y no está garantizado en todos los escenarios de extracción. Para mas información ver Nota SAP 3534086
{{/callout}}

## Clean Core aplicado a extracción
{{section_meta: keywords="clean core, qué es clean core, clean core sap, clean core extracción, principio clean core, clean core datasphere, apis liberadas, ODP clean core, CDS clean core, extensiones permitidas, evitar lógica SAP, exits simples, clean core integración"}}
{{section_exclude: "codigo, código, vista CDS, ejemplo CDS, crear CDS, escribir CDS, anotaciones CDS, patrón CDS, implementar CDS, template CDS, ayuda codigo, ayuda código"}}
{{support: CDS para Extraccion="https://help.sap.com/docs/SAP_S4HANA_CLOUD/c0c54048d35849128be8e872df5bea6d/870d66c6bfc44d6c9f128c888f0c7957.html?utm_source=chatgpt.com&locale=en-US&version=LATEST" Nota SAP ODP-SAPI="https://me.sap.com/notes/2232584"}}

> Clean core no significa eliminar extractores SAP, sino apoyarse en mecanismos liberados (ODP/CDS) y mantener la lógica fuera del core.

  - APIs liberadas: ODP_SAPI, ODP_CDS
  - Extensiones: Exits simples
  - Evitar: lógica de negocio y cálculos complejos en SAP

{{callout_row}}
{{callout: title="Operational Data Provisioning" tone="punch" icon="💡"}}
ODP es un mecanismo estándar para extracción con colas delta, compatible con Datasphere de forma nativa, sin violar el principio clean core: estás consumiendo una API liberada.
{{/callout}}
{{callout: title="Principio Clean Core" tone="success" icon="🌿"}}
- Usar APIs liberadas (CDS u ODP) como contrato
- Evitar lógica compleja en SAP
- Centralizar transformaciones en Datasphere
{{/callout}}
{{/callout_row}}

## {dw-black}Tablas {dw-gold}Remotas
{{section_meta: keywords="tabla remota, remote table, SDA, SDI, smart data access, smart data integration, acceso federado, replicar tabla remota, replicación tabla remota, filtros estáticos, filtro tabla remota, storage disco memoria, in-memory tabla, diferencia tabla remota tabla local, puente acceso federado, tabla virtual datasphere"}}
{{section_exclude: "tipo semántico, tipo semantico, uso semántico, uso semantico, fact o dimension, fact o dimensión, semantic usage, qué tipo semántico"}}
{{support: Importar Tablas Remotas="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/fd04efbac29c44fb8cfeaf2166b3d882.html" Replicar Datos de Tabla Remota="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/7e258a7554f84bf386c1bb029df5413f.html" Restringir Cargas="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/bd1ece5c9f78444c87708ef11eed0a31.html" Propiedades de Tabla="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/75cea7b1cbeb4c9dba0ac13605c527b3.html"}}

> Una tabla remota es el artefacto en Datasphere que materializa la federación: actúa como un objeto virtual que expone datos del sistema origen sin copiarlos. Existen dos adaptadores primarios para tablas remotas (SDA/SDI), explicados gráficamente y tooltips en [Arquitectura de Integración →](#arquitectura-de-integracion) si querés profundizar.

Una misma tabla remota puede vivir en cualquiera de estos tres estados — se cambia desde el editor, sin necesidad de recrear el objeto:

| Estado | Qué significa |
|---|---|
| **Remoto** | Federado: se lee la tabla virtual, los datos nunca salen del origen (predeterminado al importar) |
| **Replicado (Snapshot)** | Los datos se copian una vez (o por schedule) a una tabla de réplica en Datasphere — no se actualizan solos |
| **Replicado (Real-time)** | Los datos se copian y se mantienen sincronizados en tiempo real |

{{callout: title="Replicar la tabla remota vs. Replication Flow" tone="warn" icon="🔀"}}
La gestión de "Replicado" en una tabla remota (vía SDI) es el mecanismo inicial del producto — previo flujos de replicación. Se gestiona una tabla a la vez, sin las capacidades de Replication Flow (como carga masiva de objetos, conectores, recuperación desde el punto donde falló, etc.). Para traer datos con delta hacia Datasphere, recomendamos te apoyes en Replication Flows. El toggle de la tabla remota sigue vigente para casos puntuales o legados, no como opción preferencial.
{{/callout}}

### Controlar volumen y performance

- **Filtros estáticos**: reducen lo que se carga a la tabla remota — solo admiten condiciones *Igual a* y *Entre* (nada dinámico como "últimos 3 años"), y qué columnas se pueden filtrar depende del tipo de fuente (por ejemplo, con conexiones CDI solo se filtra sobre NVARCHAR, Date, Boolean, Integer, BigInt). Un registro con valor nulo en una columna filtrada nunca se replica. No es buena práctica abusar de esta capacidad: el dato debe gobernarse desde su contrato, no desde un filtro escondido en la capa de conectividad.
- **Storage — Disco vs. En Memoria**: por default los datos viven en disco; pasar a En Memoria mejora performance de lectura a costa de consumo de memoria del espacio — mismo toggle que ya se ve como "HANA DB Disk | In-Memory" en los diagramas de arquitectura.
- **Uso semántico**: una tabla remota se clasifica igual que cualquier otro artefacto de modelado (Relacional, Fact, Dimensión, Jerarquía, Texto) — ver [Modelado y Desarrollo →](/modules/04_Modelado_y_Desarrollo?pack={{pack}}#artefactos-y-uso-semantico)

{{callout: title="Tabla Remota vs. Tabla Local" tone="punch" icon="🔲"}}
La Tabla Remota es el artefacto de **Ingesta federada**: apunta al origen, con la opción de replicarse. La Tabla Local es el resultado de **persistir** — ya sea por Replication Flow, Transformation Flow o Data Flow (ver [Modelado y Desarrollo →](/modules/04_Modelado_y_Desarrollo?pack={{pack}}#flujos-de-datos)). Una vez replicada, una tabla remota deja de comportarse como tal — en el sentido estricto — pero el objeto sigue siendo el mismo, con su vínculo al origen. 
{{/callout}}

### Streaming Read — Remote Tables vía DPA/ABAPAdapter
{{section_meta: keywords="streaming read, rfc streaming, non-rfc streaming, dialog mode, dialogue mode, abapadapter, dp agent memoria, memoria dp agent, gateway host, gateway port, gateway service, rfc destination, batch size, out of memory dp agent, oom abapadapter, oom data provisioning agent, streaming read on off, sm59 abapadapter, ecc dialog mode timeout"}}
{{support: SAP ABAP Connections="https://help.sap.com/docs/SAP_DATASPHERE/be5967d099974c69b77f4549425ca4c0/a75c1aacf951449ba3b740c7e46da3a9.html" Prerequisites for ABAP RFC Streaming="https://help.sap.com/docs/SAP_DATASPHERE/9f804b8efa8043539289f42f372c4862/62adb440e4214c53a3028a4fdb5e1156.html" Using RFC Streaming with Tables="https://help.sap.com/docs/HANA_SMART_DATA_INTEGRATION/7952ef28a6914997abc01745fef1b607/960a1e7197a94da7ae379caf305bdbc7.html" SAP ABAP Adapter Remote Source Configuration="https://help.sap.com/docs/HANA_SMART_DATA_INTEGRATION/7952ef28a6914997abc01745fef1b607/8575941eb7a344abadc21721418e28cb.html"}}

> **Alcance**: esto describe el parámetro *Streaming Read* de una tabla remota cuando el **Data Provisioning Option** de la conexión ABAP/S4HANA es **Data Provisioning Agent** (SAP HANA SDI, vía **ABAPAdapter**) — no es una propiedad genérica de "una conexión S/4HANA". Remote Tables vía **Cloud Connector / ABAP SQL Service** son otro stack tecnológico (SDA) y no tienen este parámetro, y tampoco aplica a **Replication Flows**. Que una conexión tenga Cloud Connector configurado para otra capacidad (por ejemplo ABAP SQL Service o Replication Flows) no implica que el ABAPAdapter o su RFC Streaming estén participando: son mecanismos independientes. Regla general: identificar primero el mecanismo técnico efectivo de acceso/provisión, nunca inferirlo por el nombre lógico de la conexión.

**Off no significa ausencia de streaming:** SAP denomina este modo *non-RFC streaming*.

| | Streaming Read = Off (non-RFC streaming) | Streaming Read = On (RFC Streaming Read) |
|---|---|---|
| **Transferencia** | El recordset objetivo se extrae completo, como un único batch | Transferencia progresiva en paquetes (*Batch Size*, configurable) vía callback RFC hacia el ABAPAdapter/DPA |
| **Ejecución en el origen** | Corre en modo *dialog* de ABAP/ECC — sujeto a sus límites (por ejemplo, timeout de dialog mode) | Requiere registrar un server RFC (Gateway Host, Gateway Port/Gateway Service, RFC Destination vía SM59) |
| **Configuración adicional** | Ninguna | Gateway Host/Port, RFC Destination — ver *Prerequisites for ABAP RFC Streaming* |
| **Memoria en DPA** | Debe sostener el recordset completo — depende de volumen, ancho de registro y concurrencia; SAP publica una referencia orientativa (no una fórmula de sizing) de ~1 GB de RAM por millón de registros | Acotada al paquete en tránsito; SAP documenta una referencia aproximada de ~2× el Batch Size configurado para ese proceso puntual — tampoco es una fórmula de sizing total del DPA |

{{callout_row}}
{{callout: title="FACT — documentado por SAP" tone="punch" icon="📖"}}
La diferencia entre extraer el recordset completo con Off y transferirlo por paquetes con On, así como las referencias de memoria de la fila **Memoria en DPA** de arriba, están documentadas por SAP — no son supuestos de arquitectura Danwor.
{{/callout}}
{{callout: title="Interpretación arquitectónica Danwor" tone="success" icon="🌿"}}
RFC Streaming reduce la presión de memoria de una lectura puntual al procesar el resultado en paquetes. Encontrar Streaming Read = Off puede ser consistente con mayor presión de memoria, pero no demuestra que sea la causa de un OOM. Si la carga es pesada, recurrente o altamente concurrente, además de revisar esta configuración conviene cuestionar si debe seguir federada o requiere materialización o un diseño híbrido.
{{/callout}}
{{/callout_row}}

La documentación actual de Datasphere marca la opción *Data Provisioning Agent* (SDI ABAPAdapter) como **legacy** — sigue soportada, no deprecada ni obsoleta — y para escenarios nuevos orienta hacia **ABAP SQL Service** para federación (cuando esté disponible) y **Replication Flows** para replicación. RFC Streaming Read sigue siendo relevante para landscapes que ya usan DPA/ABAPAdapter; para decisiones nuevas, el mecanismo apropiado se evalúa por federación vs. replicación, capacidades/versión del origen (ODP/CDS/Dictionary), delta, volumen, latencia, operación y restricciones — nunca por el nombre lógico de la conexión.

{{callout: title="Regla Danwor" tone="success" icon="🌿"}}
No inferir comportamiento por el nombre lógico de la conexión. Identificar primero el mecanismo técnico efectivo de acceso/provisión.
{{/callout}}

## {dw-black}Federación vs. {dw-gold}Persistencia
{{section_meta: keywords="federación, persistencia, federación vs persistencia, tablas remotas, tablas locales, replicación datos, tiempo real datasphere, cuándo federar, cuándo persistir, remote tables, local tables, estrategia datos datasphere, federo, persisto, federo o persisto, federar o persistir, conviene federar o persistir"}}

{{subtitle: no-gap}}
> La mecánica de cada una ya la vimos en Tablas Remotas — acá el foco es cuándo conviene una sobre la otra: empezar con vistas federadas y complementar con persistencia según volumen y rendimiento

| Federación | Persistencia |
|---|---|
| ✅ Siempre actualizado (consulta en vivo, sin latencia de sincronización) | ✅ Performance (ya no golpean al origen, corren en Datasphere) |
| ✅ No-Redundancia de datos  | ✅ Escalabilidad |
| ✅ Costos (Licenciamiento Datapshere a través de CU) | ✅ Pre-agregación y modelado (optimizados para reporting) | 
| ❌ Performance (depende de los recursos en el sistema fuente) | ❌ Redundancia |
| ❌ Escalabilidad limitada para escenarios complejos de analitica | ❌ Costos (por almacenamiento) |

{{callout: title="Híbrido" tone="punch" icon="💡"}}
Es fundamental no verlas como alternativas (una u otra), sino que coexisten y trabajen en conjunto para una mejor solución de escalabilidad, performance y flexibilidad a través del uso de método Hibrido.
{{/callout}}

## {dw-black}Modelo de Integración {dw-gold}Híbrido
{{section_meta: keywords="modelo híbrido, integración híbrida, híbrido federación persistencia, tablas remotas locales combinadas, evolución integración, remote tables local tables, data flow replication flow, cuándo usar híbrido"}}

{{subtitle: no-gap}}
{{support: SAP Help Tipos Replication Flow="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/6c770bbebb3c4086b30945fd2ebbfd75.html?locale=en-US" SAP Help Tipos Local Table File="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/2f39104e5bd847919b8daee1580c4f68.html?locale=en-US" SAP Help Column Data Types="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/7b1dc6e0fad147de8e50aa8dc4744aa3.html?locale=en-US"}}
> La decisión entre federar y persistir no cambia el modelo de integración, sino el modo de consumo del Data Product.

| Aspecto | Federacion / Tablas Remotas | Persistencia / Tablas Locales | Object Store / HDLF
|---|---|---|---|
| **Definición** | Tablas virtuales que acceden a datos en tiempo real desde sistemas origen (Ej.: CDS Views). | Tablas persistidas en Datasphere mediante flujos de datos o replicación. | Archivos físicos (Parquet + transaction log) persistidos en HANA Data Lake Files mediante Replication o Transformation Flows |
| **Propósito** | Evitar replicar datos innecesarios y mantenerlos en el sistema origen para garantizar consistencia. | Centralizar datos para un acceso más rápido y personalizado en Datasphere. | Almacenar grandes volúmenes de datos históricos a bajo costo, habilitando procesamiento Spark y consumo analítico vía SQL on Files o HANA Space | 
| **Casos de Uso Típicos** | Acceso en tiempo real. Datos cambiantes. Evitar costos de replicacion | Análisis de alto volumen. Combinar múltiples fuentes. Disponibilidad independiente del origen. | Alto volumen de datos históricos. Procesamiento medallion (Bronze/Silver/Gold). Datos compartidos vía Delta Sharing (BDC). Casos donde el costo HANA in-memory no se justifica |
| **Ventajas** | Datos siempre actualizados. Reducción de costos de almacenamiento. | Rendimiento optimizado para análisis. Menor latencia en consultas. Personalización de datos según los modelos analíticos | Costo de storage significativamente menor. Escalabilidad sin impacto en memoria HANA. Procesamiento distribuido con Spark. Compatibilidad nativa con ecosistemas lakehouse (Databricks, Delta Sharing) |
| **Limitaciones** | Dependencia del sistema origen (latencia, disponibilidad). Limitaciones en las transformaciones y uniones. Consultas complejas pueden ser lentas. | Almacenamiento (Licenciamiento/Capacity Units). Necesidad de sincronización y monitoreo. Potencial consistencia si los datos cambian rápidamente. | Requiere mínimo 128GB de memoria HANA habilitados (Nota SAP 3648786). Sin separación de ambientes DEV/QA/PRD en el storage (el lifecycle se gestiona desde los flujos). Mayor latencia que HANA in-memory para consultas analíticas frecuentes. El ciclo de vida del dato depende del flujo que lo genera, no del objeto en sí. Los datos transferidos quedan disponibles recién después del merge (ver [Coexistencia de Paradigmas](/modules/01_Arquitectura_y_Conectividad?pack={{pack}}#coexistencia-de-paradigmas)) |
| **Role en Danwor** | Acceso al Dato | Construccion del Data Product | Lakehouse / Aterrizaje BDC-ready |

### Del tipo del runtime al tipo del contrato
{{section_meta: keywords="portabilidad de tipos, DecimalFloat, DECIMAL(38,6), tipo válido en Datasphere, Local Table File, Custom Data Product, Delta Sharing tipos, tipos soportados HDLF, conversión de tipos publicación, contrato portable, cast contractual, Parquet decimal, replication flow tipos no soportados, adaptar tipo antes de publicar, cuándo convertir tipos"}}

La compatibilidad de tipos depende del mecanismo de persistencia o publicación. Un tipo válido en SAP Datasphere no necesariamente forma parte del conjunto admitido por Local Table (File), HDLF o determinados contratos de Data Products: el tipo pertenece al runtime donde vive la tabla, y cada destino admite su propio conjunto.

`DecimalFloat` es el ejemplo concreto. **SAP documenta** que un Replication Flow hacia una Local Table (File) convierte `decfloat16`/`decfloat34` a `decimal(38,6)`; en cambio, `DecimalFloat` no figura en la matriz de tipos soportados de Local Table (File) ni en la de Custom Data Products, y que no figure no equivale a que esté prohibido. **Nuestra experiencia** con HDLF (campos monetarios publicados con Transformation Flow, traducidos a `String(10)`) también evidenció la necesidad de adaptar el tipo, pero es una observación empírica de Danwor: no está verificada para otros mecanismos y no debe generalizarse.

Cuando hace falta convertir, conviene validar el impacto en precisión, escala y rango: `DECIMAL(38,6)` fija la escala en 6 (los valores con más decimales se redondean), reemplaza el rango de un decimal flotante, y las sumas sobre valores redondeados pueden no conciliar con las del origen. Son implicancias derivadas del tipo, no documentadas por SAP.

La decisión es validar la compatibilidad con el destino previsto y definir las adaptaciones necesarias. En qué capa corresponde cada una se resuelve con los criterios de [Arquitectura por Capas](/modules/04_Modelado_y_Desarrollo?pack={{pack}}#arquitectura-por-capas-guia-operativa) del módulo 04; el Assessment muestra qué restricciones aplican al modelo analizado.

Te ayudamos a identificar el enfoque de Integración en SAP Datasphere a través de un **árbol determinístico** de decisión guiada.
{{tree_button: Federación vs Persistencia vs Híbrido}}

## {dw-black}Tipos de {dw-gold}Conexión
{{section_meta: keywords="tipos de conexiones, qué conexión usar, conexión datasphere, DP agent cloud connector SDA, SQL service RFC, conexión SAP datasphere, cómo conectar datasphere, árbol conexiones"}}
{{support: SAP Help="https://help.sap.com/docs/SAP_DATASPHERE/be5967d099974c69b77f4549425ca4c0/94562426f30c475286f50a1e2b45e743.html?locale=en-US"}}
La elección del **tipo de conexión** (DP Agent, Cloud Connector, SDA, ABAP SQL service, RFC) depende de compatibilidades y limitaciones técnicas según origen, release y modalidad. La matriz oficial de tipos de conexión soportados está en el 🔗[SAP Help](https://help.sap.com/docs/SAP_DATASPHERE/be5967d099974c69b77f4549425ca4c0/94562426f30c475286f50a1e2b45e743.html?locale=en-US). Para orígenes SAP, el **mecanismo de extracción** asociado se decide con el árbol de la sección *Estrategia de Extracción*. Un parámetro puntual de una tabla remota (por ejemplo, *Streaming Read* del ABAPAdapter, ver [Tablas Remotas →](#tablas-remotas)) depende siempre del mecanismo de provisión efectivamente elegido, nunca del nombre lógico de la conexión.

{{tree_button: Opciones de Extracción}}

Cuando el origen expone una API REST, la conexión no es la primera decisión: antes hay que definir si el objetivo es **orquestar la API o ingestar y persistir sus resultados** — ver [Integración APIs REST](#integracion-apis-rest).

## {dw-black}Integración {dw-gold}APIs REST
{{section_meta: keywords="API REST, REST API, integrar API REST, ingesta REST, ingestar API, SaaS, origen SaaS, SAP Ariba, Ariba, custom connection type, custom REST connection type, conexión REST, generic HTTP, API task, tarea API, task chain API, orquestar API, invocar API, integration suite, API sincrónica, API asincrónica, REST object store, REST replication flow, REST HDLF, respuesta JSON, paginación API, cuotas API, filtro temporal API, lastRunTime"}}
{{support: Custom Connection Type="https://help.sap.com/docs/SAP_DATASPHERE/be5967d099974c69b77f4549425ca4c0/9c582ca295164a538cb61b7e7beb6719.html?locale=en-US" Replication Flows="https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/cc0fad818e9b4d409c43969195d3fd82.html?locale=en-US" Placeholders dinámicos="https://help.sap.com/docs/SAP_DATASPHERE/be5967d099974c69b77f4549425ca4c0/1e05f8338caf48c29c2a3440530f8255.html?locale=en-US"}}

{{subtitle: no-gap}}
> Cuando el origen expone una API REST —por ejemplo, una aplicación SaaS—, la decisión parte del objetivo y no del conector: orquestar la API o ingestar y persistir sus resultados.

{{callout: title="Orquestar no es ingestar" tone="punch" icon="🔌"}}
Que Datasphere pueda invocar una API no significa que disponga de una ingesta persistida de sus resultados. Orquestar es invocar la API, seguir su ejecución y encadenarla con otras tareas; ingestar es transferir la respuesta, persistirla y dejarla disponible para su consumo gobernado.
{{/callout}}

| Objetivo | Mecanismo nativo | Qué resuelve | Qué validar |
|---|---|---|---|
| **Orquestar la API** | Generic HTTP + API Tasks en Task Chains (escenario evaluado en un espacio HANA) | Invocación de la API, seguimiento de trabajos asincrónicos y encadenamiento con el resto de la operación | Invocar no persiste: si el resultado debe quedar como dato (por ejemplo, un archivo comprimido), persistirlo es un paso aparte que se resuelve y acredita |
| **Ingestar y persistir sus resultados** | Custom REST Connection Type + Replication Flow hacia el Object Store (HDLF) | Replicación recurrente de la respuesta JSON a Local Tables (File) de un espacio de archivos | Contrato de la API, modo de carga, filtro temporal, nombre del destino generado y disponibilidad tras el merge |

Los dos caminos no son universalmente exclusivos ni equivalentes en sus capacidades: responden a objetivos distintos, pueden convivir en una misma solución y su disponibilidad depende del tipo de espacio, del tenant y del contrato de la API. Entre una API **sincrónica** y una **asincrónica** tampoco hay preferencia absoluta: la asincrónica puede rendir más con grandes volúmenes, pero exigir orquestación, descompresión y persistencia adicionales; la sincrónica suele ser más simple y nativa, pero queda limitada por el tamaño de página, las cuotas de consumo y las ventanas de procesamiento. La eficiencia de extracción se evalúa junto con la arquitectura completa de integración y persistencia, según el contrato y los requisitos operativos.

**El contrato de la API se valida antes de construir.** Autenticación, estructura y claves de la respuesta JSON, semántica de los filtros y sus valores por defecto (por ejemplo, si el filtro temporal opera sobre la fecha de alta o sobre la de modificación), formato de los parámetros, paginación, volumetría y cuotas de consumo ([Descubrimiento de contratos SAP](#descubrimiento-de-contratos-sap)). Conviene acreditarlo antes de crear la conexión, el Replication Flow y la tabla destino, porque varios de esos artefactos no se pueden modificar después de desplegados.

**Ingesta persistida: lo que SAP documenta para el Replication Flow con origen REST.**

- Un único modo de carga, *Initial and Delta*, y solo hacia Local Tables (File). La incrementalidad depende de un filtro de la API que use el placeholder `${lastRunTime}`: en la primera ejecución toma un valor del año 2000, así que la carga inicial trae todo el histórico que el filtro admita; sin ese filtro, cada ejecución vuelve a procesar todos los registros disponibles.
- Activar *Initial and Delta* no garantiza que el origen entregue solo registros nuevos o modificados: eso lo acredita el contrato de la API, no el monitor del flujo.
- La tabla destino se nombra `<conexión>_<acción>_<entidad>`, trunca la conexión a 15 caracteres y no admite renombrarse ni mapearse a una tabla existente: el nombre técnico de la conexión se cuida desde [Configuración de Espacios](/modules/01_Arquitectura_y_Conectividad?pack={{pack}}#configuracion-de-espacios) y el destino conserva su responsabilidad de capa 1 ([Convención de Nombres](/modules/04_Modelado_y_Desarrollo?pack={{pack}}#convencion-de-nombres)).
- No admite pausar, reanudar ni reintentar objetos individuales: el arranque, la detención y la recuperación se definen en la estrategia operativa del flujo ([Flujos de Datos](/modules/04_Modelado_y_Desarrollo?pack={{pack}}#flujos-de-datos)).
- Lo transferido queda disponible recién después del merge de la tabla, cuya frecuencia es una decisión de diseño ([Coexistencia de Paradigmas](/modules/01_Arquitectura_y_Conectividad?pack={{pack}}#coexistencia-de-paradigmas)).

**Alternativas complementarias.** Cuando el mecanismo nativo no cubre el requisito —por formato de respuesta, transformación previa, orquestación entre sistemas o contenido estándar adoptado—, Integration Suite u otro componente de integración puede complementarlo. Aplica el criterio de [Integración Legacy vs. Moderna](#integracion-legacy-vs-moderna): priorizar la capacidad nativa cuando satisface los requisitos funcionales y no funcionales, y sumar un componente cuando existe una necesidad acreditada, asumiendo su operación y acoplamiento.

{{callout: title="Caso homologado: SAP Ariba" tone="note" icon="🧭"}}
El patrón se homologó con SAP Ariba como origen SaaS. Sus cuotas, filtros y ventanas temporales pertenecen a su contrato: no se trasladan como regla a otros orígenes REST, que se validan con su propio contrato.
{{/callout}}

## {dw-black}Referencia {dw-gold}Técnica
Las vistas CDS habilitadas para extracción son una API estándar clean core para integrar S/4HANA con SAP Datasphere vía ODP/ABAP_CDS. Lo primero es decidir **qué patrón** aplica según la tabla origen; el código es referencia ilustrativa que baja del template mantenido.

### Cuándo usar cada patrón

| Escenario | Patrón recomendado |
|---|---|
| Tabla sin campo de cambio confiable | Full únicamente |
| Tabla con `changed_at` o `last_changed_at` | Delta byElement |
| Vista con joins entre tablas | CDC con mapping |
| Volumen bajo, sin requisito de incremental | Full |

Los **templates versionados** (DDIC-based y CDS View Entity) viven en SharePoint y son la fuente autoritativa: se mantienen una sola vez y el asistente te los ofrece cuando pedís código CDS. Los ejemplos de abajo son ilustrativos para entender la anatomía de cada patrón.

{{support: Template CDS DDIC="https://danwor.sharepoint.com/:t:/s/PrcticaAnalytics/IQCpgsn98NNWQLd3WDj4SsNkAWEQMUwcLRS0EtKL6Y1oiew?e=n2OdL4" Template CDS View Entity="https://danwor.sharepoint.com/:t:/s/PrcticaAnalytics/IQBVd62iU6Q5RYWiHrFkDxuPAbAfk-hkIFCeAoBmeGUC7Vc?e=cPFjN7"}}

{{collapsible: title="Ver los 3 patrones de código (referencia ilustrativa)"}}

#### Patrón 1 — Extracción FULL
```abap
@EndUserText.label: 'Ventas para Datasphere - Full'
@AbapCatalog.sqlViewName: 'ZDSVTAFULL'
@AccessControl.authorizationCheck: #NOT_REQUIRED
@Analytics.dataCategory: #FACT
@Analytics.dataExtraction.enabled: true

define view ZI_DS_VENTAS
  as select from zsales_hdr as H
{
  key H.mandt          as Client,
  key H.sales_doc      as SalesDocument,
      H.sales_org      as SalesOrg,
      H.customer       as Customer,
      H.doc_date       as DocumentDate,
      H.net_amount     as NetAmount,
      H.currency       as Currency
}
```

#### Patrón 2 — Extracción FULL + Delta por campo timestamp
Requiere un campo `last_changed_at` confiable que se actualice en cada modificación del registro.

```abap
@EndUserText.label: 'Ventas para Datasphere - Delta'
@AbapCatalog.sqlViewName: 'ZDSVTADELTA'
@AccessControl.authorizationCheck: #NOT_REQUIRED
@Analytics.dataCategory: #FACT
@Analytics.dataExtraction.enabled: true
@Analytics.dataExtraction.delta.byElement.name: 'LastChangedAt'
@Analytics.dataExtraction.delta.byElement.maxDelayInSeconds: 60
@Analytics.dataExtraction.delta.byElement.detectDeletedRecords: false

define view ZI_DS_VENTAS_DELTA
  as select from zsales_hdr as H
{
  key H.mandt          as Client,
  key H.sales_doc      as SalesDocument,
      H.sales_org      as SalesOrg,
      H.customer       as Customer,
      H.net_amount     as NetAmount,
      H.currency       as Currency,

      @Semantics.systemDateTime.lastChangedAt: true
      H.changed_at     as LastChangedAt
}
```

#### Patrón 3 — CDC con join (Change Data Capture)

Para vistas con joins, el delta se configura con mapeo explícito de tablas base.

```abap
@EndUserText.label: 'Ventas + Cliente para Datasphere - CDC'
@AbapCatalog.sqlViewName: 'ZDSVTACDC'
@AccessControl.authorizationCheck: #NOT_REQUIRED
@Analytics.dataCategory: #FACT
@Analytics.dataExtraction.enabled: true
@Analytics.dataExtraction.delta.changeDataCapture.mapping: [
  {
    table        : 'ZSALES_HDR',
    role         : #MAIN,
    viewElement  : [ 'Client', 'SalesDocument' ],
    tableElement : [ 'MANDT', 'SALES_DOC' ]
  }
]

define view ZI_DS_VENTAS_CDC
  as select from zsales_hdr as H
    left outer join zcustomer as C
      on  C.mandt = H.mandt
      and C.kunnr = H.customer
{
  key H.mandt          as Client,
  key H.sales_doc      as SalesDocument,
      H.customer       as Customer,
      C.name1          as CustomerName,
      H.net_amount     as NetAmount,
      H.changed_at     as LastChangedAt
}
```

{{/collapsible}}

{{subtitle: no-gap}}
> La elección entre Full y Delta impacta directamente en la estrategia de replicación en Datasphere (Replication Flow vs Data Flow) y en la capacidad de mantener datos actualizados sin recargas completas.
