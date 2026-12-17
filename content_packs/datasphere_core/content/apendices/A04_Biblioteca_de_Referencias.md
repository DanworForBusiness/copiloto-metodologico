---
module: "07"
title: "Biblioteca de Referencias"
nav_label: "07 · Biblioteca de Referencias"
tags: ["module:07", "domain:references"]
scope: |
  Apéndice de referencias, documentación oficial SAP, how-to internos Danwor,
  notas SAP y fuentes de soporte para profundizar conversaciones del copiloto.
  Debe usarse como biblioteca de enlaces cuando la consulta pida documentación,
  guía paso a paso, nota SAP, configuración técnica, troubleshooting inicial,
  conexión, extracción, transporte, BW Bridge, SAC, Power BI, Cloud Connector,
  OpenID, Business Content, Eclipse/BWMT o referencia oficial. No reemplaza el
  marco metodológico de los módulos principales: lo complementa ofreciendo la
  fuente o artefacto más relevante.
intent_assets:
  - keywords: ["aprovisionamiento BDC", "provisionar BDC", "aprovisionar BDC", "desplegar BDC", "instalar BDC", "instalar SAP Business Data Cloud"]
    description: "Guia de aprovisionamiento BDC"
    action_roots: ["aprovision", "provision", "despleg", "desplieg", "instal"]
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/cQoDEExbxj4DS6ebAR2C1f-tEgUDtmkxztN-UuurOKMH2lYVNg"
  - keywords: ["documentación datasphere", "sap datasphere help", "help datasphere", "documentacion oficial datasphere", "sap help datasphere"]
    description: "SAP Help oficial de SAP Datasphere"
    asset: "https://help.sap.com/docs/SAP_DATASPHERE?locale=en-US"
  - keywords: ["expert content", "contenido experto datasphere", "datasphere expert content", "support content datasphere"]
    description: "SAP Datasphere Expert Content"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4181116697.html?locale=en-US"
  - keywords: ["cds views", "sap help cds", "documentación cds", "core data services", "vistas cds"]
    description: "SAP Help CDS Views"
    asset: "https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/ee6ff9b281d8448f96b4fe6c89f2bdc8/8573b810511948c8a99c0672abc159aa.html?locale=en-US"
  - keywords: ["repositorio casos", "casos sap", "casos danwor", "repositorio danwor"]
    description: "Repositorio Danwor de Casos SAP"
    asset: "https://danwor.sharepoint.com/sites/PrcticaAnalytics/Lists/Repositorio%20de%20Casos%20SAP/Explorar%20Casos%20SAP.aspx"
  - keywords: ["sac", "sap analytics cloud", "documentación sac", "help sac"]
    description: "SAP Help SAC"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/1fb1f4ce92f44fc983debc25ac1f2cc9.html?locale=en-US"
  - keywords: ["discovery center", "sap discovery center", "servicios sap btp", "btp services"]
    description: "SAP Discovery Center"
    asset: "https://discovery-center.cloud.sap/viewServices"
  - keywords: ["eclipse", "bwmt", "actualizar eclipse", "actualizar bwmt", "bw modeling tools"]
    description: "How-to Danwor: Eclipse & BWMT Updates"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/ERBQ6TkdufZNpyLJSzmXdJYBHlblTXhuzMEwx-8i096YMQ?e=4Z3Lik"
  - keywords: ["odp cds", "extracción odp cds", "deep dive odp", "cds extraction", "abap cds extracción"]
    description: "Deep dive SAP Learning: Extracción ODP-CDS"
    asset: "https://learning.sap.com/learning-journeys/upgrading-your-sap-bw-skills-to-sap-bw-4hana/working-with-odp-context-cds-view-based-extraction_f01df9a0-0e79-4d76-be38-d2cfac4dde42"
  - keywords: ["troubleshooting datasphere", "herramientas troubleshooting", "tools troubleshooting", "diagnóstico datasphere"]
    description: "SAP Help: Tools for Troubleshooting"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4428871866.html?locale=en-US"
  - keywords: ["initial load stuck", "carga inicial atascada", "replication flow initial load stuck"]
    description: "SAP Help: Initial load stuck | Carga inicial atascada"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5944820003.html"
  - keywords: ["initial load partitioning failed", "partitioning for object failed", "particionamiento carga inicial", "partitioning failed table"]
    description: "SAP Help: Initial load partitioning failed | Falló la partición de carga inicial"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5462922241.html"
  - keywords: ["state partitioning initial load operation 0", "partitioning initial load operation 0", "estado particionamiento initial load"]
    description: "SAP Help: State Partitioning initial load - Operation 0 | Estado de partición de carga inicial - Operación 0"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5944820023.html"
  - keywords: ["abap note manual steps", "nota abap pasos manuales", "manual steps sap note"]
    description: "SAP Help: ABAP Note example - Manual steps | Ejemplo de Nota ABAP - Pasos manuales"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5490122482.html"
  - keywords: ["authorization trace s4hana", "authorization trace on premise", "traza autorizaciones s4hana", "problemas autorizacion s4hana"]
    description: "SAP Help: Authorization trace in S/4HANA On-Premise | Trace de autorización en S/4HANA On-Premise"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4477293158.html"
  - keywords: ["duplicate rows cloud storage", "filas duplicadas cloud storage", "duplicados almacenamiento nube"]
    description: "SAP Help: Duplicate rows in cloud storage | Filas duplicadas en almacenamiento en la nube"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5486357332.html"
  - keywords: ["dhcdcmon", "check dhcdcmon", "dhcdcmon replication flow", "monitor cdc replication flow"]
    description: "SAP Help: Check DHCDCMON for Replication Flow issues | Verificar DHCDCMON para problemas de Replication Flow"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4549335823.html"
  - keywords: ["dhrdbmon", "check dhrdbmon", "dhrdbmon replication flow", "monitor rdb replication flow"]
    description: "SAP Help: Check DHRDBMON for Replication Flow issues | Verificar DHRDBMON para problemas de Replication Flow"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5290578190.html"
  - keywords: ["odqmon", "check odqmon", "odqmon replication flow", "odq replication flow issues"]
    description: "SAP Help: Check ODQMON for Replication Flow issues | Verificar ODQMON para problemas de Replication Flow"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4518531178.html"
  - keywords: ["relevant note corrections abap", "note corrections data flows replication flows", "correcciones notas abap integracion", "notas on premise replication flow"]
    description: "SAP Help: Check relevant ABAP note corrections for Data Flows and Replication Flows | Verificar correcciones de Notas ABAP relevantes"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4457678727.html"
  - keywords: ["sddlar", "check sddlar", "sddlar replication flow", "objetos cds sddlar"]
    description: "SAP Help: Check SDDLAR for Replication Flow issues | Verificar SDDLAR para problemas de Replication Flow"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4518531416.html"
  - keywords: ["slg1 replication flow", "check slg1 replication flow", "errores replication flow slg1", "application log replication flow"]
    description: "SAP Help: Check SLG1 for Replication Flow errors | Verificar SLG1 para errores de Replication Flow"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4445249155.html"
  - keywords: ["stauthtrace su53 slg1", "check stauthtrace", "check su53", "traza autorizaciones abap", "errores autorizacion replication flow"]
    description: "SAP Help: Check STAUTHTRACE, SU53 and SLG1 in SAP ABAP systems | Verificar trazas de autorización ABAP"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4518522125.html"
  - keywords: ["dhbas_breakpoint", "ltbas_breakpoint", "breakpoint interface", "debug replication flow breakpoint"]
    description: "SAP Help: Debug with DHBAS_BREAKPOINT and LTBAS_BREAKPOINT | Depurar con la interfaz de breakpoints"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5391956207.html"
  - keywords: ["sql analyzer plan file", "generate sql analyzer plan", "plan file sql query", "analizar plan sql datasphere"]
    description: "SAP Help: Generate SQL Analyzer Plan File | Generar y visualizar el archivo de plan del analizador SQL"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4518295795.html"
  - keywords: ["sql trace st05", "st05 s4hana", "traza sql s4hana on premise", "analizar sql origen s4"]
    description: "SAP Help: SQL Trace ST05 in S/4HANA On-Premise | Trace SQL ST05 en S/4HANA On-Premise"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4477293127.html"
  - keywords: ["stuck cds views", "cds views atascadas", "vista cds stuck", "cds no responde"]
    description: "SAP Help: Stuck CDS Views | Vistas CDS atascadas"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5625397560.html"
  - keywords: ["bw odp di parquet record tracing", "end2end record tracing", "trazabilidad registros bw odp", "parquet record tracing"]
    description: "SAP Help: BW ODP DI Parquet End-to-End Record Tracing | Guía End-to-End de seguimiento de registros"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5540231008.html"
  - keywords: ["data_not_ready", "data not ready replication flow", "data_not_ready troubleshooting", "datos no listos replication flow"]
    description: "SAP Help: DATA_NOT_READY Troubleshooting in Replication Flows | Resolución de DATA_NOT_READY en flujos de replicación"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/5814383193.html"
  - keywords: ["currency shift replication flow", "desplazamiento moneda replication flow", "currency decimals replication", "importe moneda desplazado"]
    description: "SAP Help: Currency Shift in SAP Replication Flow scenarios | Cambio de moneda en escenarios de Replication Flow"
    asset: "https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/6140463188.html"
  - keywords: ["video tutorial", "tutoriales video", "datasphere tutorials", "videos datasphere"]
    description: "SAP Datasphere Video Tutorials"
    asset: "https://help.sap.com/docs/SAP_DATASPHERE/55b34306f32145359e499c4492fc65eb/9ef88a8d4cd1479cb1272ae0de1eada0.html?locale=en-US&version=LATEST"
  - keywords: ["unsupported data types replication flow", "tipos no soportados replication flow", "decfloat decimal 38,6"]
    description: "SAP Help: Unsupported Data Types in a Replication Flow | Compatibilidad de tipos y publicación hacia BDC"
    asset: "https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/6c770bbebb3c4086b30945fd2ebbfd75.html?locale=en-US"
  - keywords: ["data types local tables file", "tipos soportados local table file", "tipos custom data products"]
    description: "SAP Help: Data Types Supported By Local Tables (File) | Compatibilidad de tipos y publicación hacia BDC"
    asset: "https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/2f39104e5bd847919b8daee1580c4f68.html?locale=en-US"
  - keywords: ["column data types datasphere", "tipos de columna datasphere"]
    description: "SAP Help: Column Data Types | Compatibilidad de tipos y publicación hacia BDC"
    asset: "https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/7b1dc6e0fad147de8e50aa8dc4744aa3.html?locale=en-US"
  - keywords: ["creating data products for sap business data cloud", "crear data product bdc"]
    description: "SAP Help: Creating Data Products for SAP Business Data Cloud | Compatibilidad de tipos y publicación hacia BDC"
    asset: "https://help.sap.com/docs/SAP_DATASPHERE/e4059f908d16406492956e5dbcf142dc/b07e95d07a1e4569b87d9bb57b732bcf.html?locale=en-US"
  - keywords: ["joule in DSP", "joule in sap datasphere", "joule in datasphere", "joule in BDC"]
    description: "Joule in SAP Datasphere"
    asset: "https://help.sap.com/docs/joule/capabilities-guide/joule-in-sap-datasphere?locale=en-US&version=LATEST"
  - keywords: ["instalar bw bridge", "configurar bw bridge", "bw bridge datasphere"]
    description: "How-to Danwor: Instalar y configurar BW Bridge en Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EXRXdwKimLpPvca1zZYKH6sBN3sPyNY9iMi0GOJ6PX2zow?e=dMIGFe"
  - keywords: ["conectar s4hana", "conectar s/4hana", "datasphere s4hana", "conexion s4"]
    description: "How-to Danwor: Conectar Datasphere con S/4HANA"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/Eb85pQsL465BuhrEj4AmpgkBPzcdEQQ7cirBq92AtaK6Ag?e=ILNdwQ"
  - keywords: ["configurar cloud connector", "cloud connector rise", "cloud connector on-prem", "cloud connector on premise", "scc datasphere"]
    description: "How-to Danwor: Configurar Datasphere con Cloud Connector"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQDH0QR69h6MS4nI0CC5z4ijAf9TsJHXhMCRwZkXMs1owV4?e=dxEHcJ"
  - keywords: ["configurar dp agent", "instalar dp agent", "dpa", "data provisioning agent", "dp agent datasphere"]
    description: "How-to Danwor: Instalar y Configurar DP Agent"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQBX2bMaIeFqTroYJER_FKJKAeonRE5glwlSwCvV-dXSEGQ?e=Eyy0ct"
  - keywords: ["importar odp", "importar extractores", "extractores odp datasphere", "odp sapi datasphere"]
    description: "How-to Danwor: Importar extractores ODP a Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EakLSitvsIFGqZl3lXZfp0QBwRPQLq8WrWSMN5dG2pQ27w?e=eSvJk8"
  - keywords: ["particionar tablas remotas", "remote table partition", "partición tablas remotas"]
    description: "How-to Danwor: Particionar Tablas Remotas en Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EUlxrDVZY0FAvd_Uh6IdVV4BpvP9BPZ-UUO-SetOlNdxOA?e=DRNp7R"
  - keywords: ["process chains", "task chains", "integrar process chain", "bw process chain datasphere"]
    description: "How-to Danwor: Integrar BW Process Chains y Task Chains"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EZpzF-Rt8q5NqilkAGlazmcBi86yMnMuQAay7Ja2hIWbbg?e=ef9Xgn"
  - keywords: ["transportar bw bridge", "transportes bw bridge", "transporte bw bridge"]
    description: "How-to Danwor: Transportar desde BW Bridge"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/Ed_7Wmob7xpLtQNw52u0olIBUMTM06YvEPqOqBNrjcKujw?e=i3orzv"
  - keywords: ["transportar datasphere", "transportes datasphere", "transporte datasphere"]
    description: "How-to Danwor: Transportar desde Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EcxDFg2WdwdIotUZ8pMTQ4sB8qMcWXqK1O0ilL-nkqhV3Q?e=rnjAzc"
  - keywords: ["catalogo sql", "funciones sql", "sql datasphere", "catalogo funciones"]
    description: "Catálogo Danwor de Funciones SQL"
    asset: "https://danwor.sharepoint.com/:x:/s/PrcticaAnalytics/ERWvokGY9E9Jo5iY93hMSbsBTOSq4OaDpzjlX85wedLWhA?e=b1uxwT"
  - keywords: ["conectar sac", "sac datasphere", "conexion sac datasphere", "conectar sac y datasphere", "live connection datasphere"]
    description: "How-to Danwor: Conectar SAC con Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EVwZ4LrADDJOkzuK41mhP_kB3suiqyYK2BhyF1sxYwz3fw?e=lUIVjN"
  - keywords: ["power bi", "powerbi", "odbc datasphere", "conectar powerbi datasphere"]
    description: "How-to Danwor: Conectar Power BI con Datasphere ODBC"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EQY8lBQbHUZKmFPXW_okYs8BLS_7PeauIlCMnJ6NDJEJJA?e=hg4FVu"
  - keywords: ["power bi", "powerbi", "odata datasphere", "conectar powerbi odata"]
    description: "How-to Danwor: Conectar Power BI con Datasphere OData"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQBBQb2cJQe3RIPgzDrnsK5yAdSP6E0xMacvO3m-UpxyCRI?e=iJuXA7"
  - keywords: ["business content bw bridge", "activar business content bw bridge"]
    description: "How-to Danwor: Activar Business Content en BW Bridge"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/ESytEyMyaUJEunPxGlrZw9kBuCpsKdrPKXiNlmPygWF96A?e=bOoSwz"
  - keywords: ["business content datasphere", "activar business content datasphere"]
    description: "How-to Danwor: Activar Business Content en Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EZvKNc4VmHxHtJY0RCULX3gBI7ysO_CrcQv0zd6UhilpMw?e=MASv9C"
  - keywords: ["openid datasphere", "configurar openid", "openid"]
    description: "How-to Danwor: Configurar OpenID en Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EUbAI1YVMNhPjWToI2P0jqUBa4QCpFDNCLCLPTDLbXgRTQ?e=br6EWQ"
  - keywords: ["github copilot eclipse", "copilot en eclipse", "instalar copilot eclipse"]
    description: "How-to Danwor: Instalar GitHub Copilot en Eclipse"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EZPXm2VTKOBPm_Sjg_KN8iEBO7_vy1n_qFQJh0D0udNQRQ?e=GFzvIi"
  - keywords: ["email notifications task chain", "notificaciones task chain", "email task chain"]
    description: "How-to Danwor: Configurar Email Notifications en Task Chain"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EV5-PLFGhDRKrpAAczehYikBm7Cr00MXKZd1OBB94JBSdg?e=BdhLru"
  - keywords: ["IBP integration", "Integracion IBP", "Integrated Business Planning"]
    description: "How-to Danwor: Integrar IBP y Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQD5v5je5gIfTq58irVVNTSxAS4n8OBJ2mFQlhnYoD35NJM?e=Uc0GEE"
  - keywords: ["SSFF integration", "Integracion SSFF", "Success Factors integration", "Integracion Success Factors"]
    description: "How-to Danwor: Integrar SuccessFactors y Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQCLvan5B8VFRZhLjOdCCj8iAROq6a3WMEOUxV9W0aQWKcc?e=vPCvmY"
  - keywords: ["SAC metadata", "SAC resources", "Recursos y Modelos SAC", "relevamiento tecnico SAC", "acelerar analisis SAC"]
    description: "How-to Danwor: Guia para acelerar relevamiento tecnico via API metadata & recursos tecnicos SAC"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQDZngIfKT28R42JaCzC1d-KAXJcVbfaTe6vrQcdIFXcP2Q?e=nBoM4r"
  - keywords: ["BW metadata", "BW resources", "estimacion BW", "relevamiento tecnico BW", "acelerar analisis BW"]
    description: "How-to Danwor: Guia para acelerar relevamiento tecnico via metadata & recursos tecnicos BW/4"
    asset: "https://danwor.sharepoint.com/:x:/s/PrcticaAnalytics/IQACMCP05dVHTbcYyOHkziLzAcaUsp2fZCUH7mAFx9iEnqA?e=8wxPOx"
  - keywords: ["CLI datasphere", "command line interface", "interfaz de comando", "interfaz de linea de comando", "datasphere metadata"]
    description: "How-to Danwor: Guia para instalar y operar CLI en SAP Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQCsU_lo4usOS78fIeWBXeu7AVn3an4_a3LxgQtfdmgWAPQ?e=4q7lFj"
  - keywords: ["automatizar alertas", "alertas automaticas", "health-check automatizado", "monitoreo automatizado"]
    description: "How-to Danwor: Guia de automatizacion alerta memoria HANA Datasphere"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQBeg98nVm1FR6k73lLVFdTEASMcDTe0NjkzmUiqEHStHaI?e=uEZUA0"
  - keywords: ["migracion SAC", "SAC private a public", "migracion SAC a BDC", "migrar SAC"]
    description: "How-to Danwor: Guia de migración SAC private a public (BDC)"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQCyHxDjpFDcSbmQ9OG1rFDNAbRTDxbHeowVAAqviDs2WNo?e=1JYLtn"    
  - keywords: ["publicacion SAC", "schedule publication", "schedule publication SAC", "publicar en SAC", "planificar publiacion SAC"]
    description: "How-to Danwor: Guia de configuracion de publicación en SAC (Escenario Datasphere)"
    asset: "https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQAKne9iF9K7TJsxbJIICJXsAVnlhwN1HjEyE9ecjBSRr_g?e=BdtYrc" 
  - keywords: ["nota 3498095", "3498095", "abap on-premise datasphere"]
    description: "Nota SAP 3498095: SAP Datasphere notes on source ABAP-based On-premise"
    asset: "https://me.sap.com/notes/3498095"
  - keywords: ["nota 3100673", "3100673", "usuario servicio abap integration"]
    description: "Nota SAP 3100673: SAP Datasphere - ABAP Integration - Usuario servicio"
    asset: "https://me.sap.com/notes/3100673"
  - keywords: ["nota 3154420", "3154420", "collection notes datasphere bw bridge"]
    description: "Nota SAP 3154420: Collection of relevant Notes for SAP Datasphere, BW Bridge"
    asset: "https://me.sap.com/notes/3154420"
  - keywords: ["nota 3117800", "3117800", "restricciones bw bridge"]
    description: "Nota SAP 3117800: Information/Restrictions for SAP Datasphere, BW Bridge"
    asset: "https://me.sap.com/notes/3117800"
  - keywords: ["nota 3141688", "3141688", "conversion bw datasphere bw bridge"]
    description: "Nota SAP 3141688: Conversion from SAP BW to SAP Datasphere, BW Bridge"
    asset: "https://me.sap.com/notes/3141688"
  - keywords: ["nota 3417440", "3417440", "generated bw bridge objects"]
    description: "Nota SAP 3417440: Verify generated BW bridge objects after conversion/installation"
    asset: "https://me.sap.com/notes/3417440"
  - keywords: ["nota 3579966", "3579966", "latest bwmt", "bwmt latest"]
    description: "Nota SAP 3579966: Update to latest BWMT"
    asset: "https://me.sap.com/notes/3579966"
  - keywords: ["nota 3590400", "3590400", "bw data product generator", "bdc datasphere generator"]
    description: "Nota SAP 3590400: BW Data Product Generator for SAP BDC / Datasphere"
    asset: "https://me.sap.com/notes/3590400"
  - keywords: ["nota 2559981", "2559981", "requerimientos DP agent"]
    description: "Nota SAP 2559981: System requirements for installing Data Provisioning Agent"
    asset: "https://me.sap.com/notes/2559981"
  - keywords: ["nota 3220622", "3220622", "hana cloud release schedule"]
    description: "Nota SAP 3220622: HANA Cloud Release/Schedule for SAP Datasphere"
    asset: "https://me.sap.com/notes/3220622"
  - keywords: ["nota 1732157", "1732157", "diagnosis information hana"]
    description: "Nota SAP 1732157: Collecting diagnosis information for SAP HANA"
    asset: "https://me.sap.com/notes/1732157"
  - keywords: ["nota 2180165", "2180165", "expensive statements trace"]
    description: "Nota SAP 2180165: FAQ SAP HANA Expensive Statements Trace"
    asset: "https://me.sap.com/notes/2180165"
  - keywords: ["nota 3509695", "3509695", "integracion IBP"]
    description: "Nota SAP 3509695: Integracion SAP IBP con Datasphere"
    asset: "https://me.sap.com/notes/3509695"
  - keywords: ["nota 3384164", "3384164", "out of memory", "OOM", "STATEMENT_MEMORY_LIMIT_FROM_GLOBAL_CONFIG"]
    description: "Nota SAP 3384164: Out of Memory errors in SAP Datasphere"
    asset: "https://me.sap.com/notes/3384164"
  - keywords: ["nota 3764217", "3764217", "schedule publication fails", "sac publication", "schedule publicacion sac"]
    description: "Nota SAP 3764217: Schedule Publications failing for story based on SAP Datasphere live connection in SAP Analytics cloud"
    asset: "https://me.sap.com/notes/3764217"
  - keywords: ["manage files folders sac", "administrar archivos sac", "repositorio archivos sac", "file repository sac", "vista system sac"]
    description: "SAP Help SAC: Manage Files and Folders"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/18850a0e13944f53aa8a8b7c094ea29e/0aa4632c98fb453ba2db9ee20813e728.html"
  - keywords: ["configure workspaces sac", "configurar workspaces sac", "workspace administrator", "administrar workspace sac", "workspaces sac"]
    description: "SAP Help SAC: Configure Workspaces"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/aa613f0fc51f401ab1a2cdf47708c0d9.html"
  - keywords: ["share files folders sac", "compartir carpeta sac", "niveles acceso sac", "view edit full control", "herencia permisos sac"]
    description: "SAP Help SAC: Share Files or Folders"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/35b0bdae69254b04b075e09702d8cb56.html"
  - keywords: ["exporting content sac", "exportar contenido sac", "content network sac", "estructura carpetas workspace transporte", "importar exportar tenant sac"]
    description: "SAP Help SAC: Exporting Content"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/fd6086c87a20488a9c85eef0f000c9c8.html"
  - keywords: ["change content owners sac", "cambiar propietario contenido sac", "content owner sac", "carpetas usuarios workspace", "propiedad contenido sac"]
    description: "SAP Help SAC: Change Content Owners"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/8cee0f29934d4500b081dd5969ebc669.html"
  - keywords: ["catalog sac", "find access content catalog", "descubrimiento contenido sac", "catalogo sac", "contenido publicado sac"]
    description: "SAP Help SAC: Find and Access Content in the Catalog"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/ebca8921174240719fe0eeb461019761.html"
  - keywords: ["managing content sac", "gestionar contenido sac", "ciclo de vida contenido sac", "testing produccion sac", "lifecycle sac"]
    description: "SAP Help SAC: Managing Content"
    asset: "https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/8b79d6dd6af04eb88e98b615045aadc6.html"
  - keywords: ["kba 3576331", "3576331", "folders workspace not visible", "contenido privado workspace sac", "carpeta usuario workspace"]
    description: "KBA 3576331: Folders created directly under a workspace are not visible in System -> Workspace"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3576331"
  - keywords: ["kba 3524959", "3524959", "moving content location not reflected", "object id ubicacion destino sac", "mover contenido origen destino sac"]
    description: "KBA 3524959: After moving content in source and transferring to target, the location is not reflected correctly"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3524959"
  - keywords: ["kba 3311985", "3311985", "stories deleted folder transported content network", "colision carpetas mismo nombre distinto id", "folder id transporte sac"]
    description: "KBA 3311985: The stories in a folder were deleted after the folder was transported via Content Network"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3311985"
  - keywords: ["kba 3493600", "3493600", "object failed to be imported content network storage", "deleted files bloquea importacion sac", "resource does not exist import sac"]
    description: "KBA 3493600: A specific object failed to be imported through Content Network Storage (resource does not exist)"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3493600"
  - keywords: ["kba 3460999", "3460999", "object level security teams transport", "seguridad objeto equipos transporte sac"]
    description: "KBA 3460999: Object level security for teams during transports (verificar contenido oficial)"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3460999"
  - keywords: ["kba 3561284", "3561284", "transported access team added not overwritten", "acceso equipo transporte agregado no sobreescrito sac"]
    description: "KBA 3561284: Transported team access may be added to existing target team settings instead of overwriting (verificar contenido oficial)"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3561284"
  - keywords: ["streaming read", "rfc streaming", "activar streaming read abapadapter", "kba 3209242", "3209242"]
    description: "KBA 3209242: How to turn on Streaming Read for ABAPAdapter remote source"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3209242"
  - keywords: ["dialogue mode", "dialog mode abapadapter", "comparacion streaming read dialogo", "kba 3570139", "3570139"]
    description: "KBA 3570139: [ABAPAdapter] Comparison between RFC streaming read and Dialogue mode"
    asset: "https://userapps.support.sap.com/sap/support/knowledge/en/3570139"
key_topics:
  - id: links
    label: Links
    heading: "Links SAP"
  - id: notas
    label: Notas
    heading: "Notas SAP"
  - id: kbas
    label: KBAs
    heading: "KBAs SAP"
---
# 07 Biblioteca de Referencias

## {dw-black}Links {dw-gold}SAP
{{section_meta: keywords="links sap, documentación oficial, sap help, datasphere help, expert content, cds views, sac, discovery center, bwmt, odp cds, troubleshooting, video tutorials, fuentes oficiales sap, documentación sap datasphere"}}

- 💡 SAP Datasphere | [Link](https://help.sap.com/docs/SAP_DATASPHERE?locale=en-US)
- 🆕 SAP Datasphere Expert Content | [Link](https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4181116697.html?locale=en-US)
- 💡SAP Help CDS Views | [Link](https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/ee6ff9b281d8448f96b4fe6c89f2bdc8/8573b810511948c8a99c0672abc159aa.html?locale=en-US)
- 🤝 Repositorio Danwor Casos SAP | [Link](https://danwor.sharepoint.com/sites/PrcticaAnalytics/Lists/Repositorio%20de%20Casos%20SAP/Explorar%20Casos%20SAP.aspx)
- 📊 SAP Help SAC | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/1fb1f4ce92f44fc983debc25ac1f2cc9.html?locale=en-US)
- 📊 SAC · Manage Files and Folders | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/18850a0e13944f53aa8a8b7c094ea29e/0aa4632c98fb453ba2db9ee20813e728.html)
- 📊 SAC · Configure Workspaces | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/aa613f0fc51f401ab1a2cdf47708c0d9.html)
- 📊 SAC · Share Files or Folders | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/35b0bdae69254b04b075e09702d8cb56.html)
- 📊 SAC · Exporting Content | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/fd6086c87a20488a9c85eef0f000c9c8.html)
- 📊 SAC · Change Content Owners | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/8cee0f29934d4500b081dd5969ebc669.html)
- 📊 SAC · Find and Access Content in the Catalog | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/ebca8921174240719fe0eeb461019761.html)
- 📊 SAC · Managing Content | [Link](https://help.sap.com/docs/SAP_ANALYTICS_CLOUD/00f68c2e08b941f081002fd3691d86a7/8b79d6dd6af04eb88e98b615045aadc6.html)
- 🔎 SAP Discovery Center | [Link](https://discovery-center.cloud.sap/viewServices)
- 🌒 Eclipse & BWMT Updates | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/ERBQ6TkdufZNpyLJSzmXdJYBHlblTXhuzMEwx-8i096YMQ?e=4Z3Lik)
- 🆕 Deep dive Extracción ODP-CDS | [Link](https://learning.sap.com/learning-journeys/upgrading-your-sap-bw-skills-to-sap-bw-4hana/working-with-odp-context-cds-view-based-extraction_f01df9a0-0e79-4d76-be38-d2cfac4dde42)
- 🛠️ Tools for Troubleshooting | [Link](https://help.sap.com/docs/SUPPORT_CONTENT/datasphere/4428871866.html?locale=en-US)
- 🧬 Unsupported Data Types in a Replication Flow | [Link](https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/6c770bbebb3c4086b30945fd2ebbfd75.html?locale=en-US)
- 🧬 Data Types Supported By Local Tables (File) | [Link](https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/2f39104e5bd847919b8daee1580c4f68.html?locale=en-US)
- 🧬 Column Data Types | [Link](https://help.sap.com/docs/SAP_DATASPHERE/c8a54ee704e94e15926551293243fd1d/7b1dc6e0fad147de8e50aa8dc4744aa3.html?locale=en-US)
- 🧬 Creating Data Products for SAP Business Data Cloud | [Link](https://help.sap.com/docs/SAP_DATASPHERE/e4059f908d16406492956e5dbcf142dc/b07e95d07a1e4569b87d9bb57b732bcf.html?locale=en-US)
- ▶️ Video Tutorials | [Link](https://help.sap.com/docs/SAP_DATASPHERE/55b34306f32145359e499c4492fc65eb/9ef88a8d4cd1479cb1272ae0de1eada0.html?locale=en-US&version=LATEST)

## {dw-black}Colección {dw-gold}How-To
{{section_meta: keywords="how-to, guía paso a paso, procedimiento danwor, configurar datasphere, instalar bw bridge, conectar s4hana, cloud connector, importar odp, particionar tablas remotas, task chains, transportar datasphere, transportar bw bridge, catalogo sql, conectar sac, conectar power bi, business content, openid, github copilot eclipse, email notifications, aprovisionamiento BDC, provisionar BDC, aprovisionar BDC, desplegar BDC, instalar BDC, instalar SAP Business Data Cloud"}}
{{subtitle: no-gap}}
>Nos retroalimentamos para crecer.

- Guia de aprovisionamiento BDC | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/cQoDEExbxj4DS6ebAR2C1f-tEgUDtmkxztN-UuurOKMH2lYVNg)
- Instalar y configurar BW Bridge en Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EXRXdwKimLpPvca1zZYKH6sBN3sPyNY9iMi0GOJ6PX2zow?e=dMIGFe)
- Conectar Datasphere con S/4HANA | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/Eb85pQsL465BuhrEj4AmpgkBPzcdEQQ7cirBq92AtaK6Ag?e=ILNdwQ)
- Configurar Datasphere con Cloud Connector | [RISE](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQDH0QR69h6MS4nI0CC5z4ijAf9TsJHXhMCRwZkXMs1owV4?e=dxEHcJ) | [On-Prem](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQC-LogGAQl0QqNKEFlTuifFAayzvRQGu3dsi80C-DgEdew?e=n5idZP)
- Instalar y configurar DP Agent | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQBX2bMaIeFqTroYJER_FKJKAeonRE5glwlSwCvV-dXSEGQ?e=Eyy0ct)
- Importar extractores ODP a Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EakLSitvsIFGqZl3lXZfp0QBwRPQLq8WrWSMN5dG2pQ27w?e=eSvJk8)
- Particionar Tablas Remotas en Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EUlxrDVZY0FAvd_Uh6IdVV4BpvP9BPZ-UUO-SetOlNdxOA?e=DRNp7R)
- Integrar BW Process Chains y Task Chains | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EZpzF-Rt8q5NqilkAGlazmcBi86yMnMuQAay7Ja2hIWbbg?e=ef9Xgn)
- Transportar desde BW Bridge | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/Ed_7Wmob7xpLtQNw52u0olIBUMTM06YvEPqOqBNrjcKujw?e=i3orzv)
- Transportar desde Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EcxDFg2WdwdIotUZ8pMTQ4sB8qMcWXqK1O0ilL-nkqhV3Q?e=rnjAzc)
- Catalogo de Funciones SQL | [Link](https://danwor.sharepoint.com/:x:/s/PrcticaAnalytics/ERWvokGY9E9Jo5iY93hMSbsBTOSq4OaDpzjlX85wedLWhA?e=b1uxwT)
- Conectar SAC con Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EVwZ4LrADDJOkzuK41mhP_kB3suiqyYK2BhyF1sxYwz3fw?e=lUIVjN)
- Conectar PowerBI con Datasphere | [ODBC](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EQY8lBQbHUZKmFPXW_okYs8BLS_7PeauIlCMnJ6NDJEJJA?e=hg4FVu) | [OData](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQBBQb2cJQe3RIPgzDrnsK5yAdSP6E0xMacvO3m-UpxyCRI?e=iJuXA7)
- Activar Business Content en BW Bridge | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/ESytEyMyaUJEunPxGlrZw9kBuCpsKdrPKXiNlmPygWF96A?e=bOoSwz)
- Activar Business Content en Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EZvKNc4VmHxHtJY0RCULX3gBI7ysO_CrcQv0zd6UhilpMw?e=MASv9C)
- Configurar OpenID en Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EUbAI1YVMNhPjWToI2P0jqUBa4QCpFDNCLCLPTDLbXgRTQ?e=br6EWQ)
- Instalar GitHub Copilot en Eclipse | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EZPXm2VTKOBPm_Sjg_KN8iEBO7_vy1n_qFQJh0D0udNQRQ?e=GFzvIi)
- Actualizar Eclipse & BWMT | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/ERBQ6TkdufZNpyLJSzmXdJYBHlblTXhuzMEwx-8i096YMQ?e=5i0SFX)
- Configurar Email Notifications en Task Chain | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/EV5-PLFGhDRKrpAAczehYikBm7Cr00MXKZd1OBB94JBSdg?e=BdhLru)
- Integrar SAP Business Integrated Planning y Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQD5v5je5gIfTq58irVVNTSxAS4n8OBJ2mFQlhnYoD35NJM?e=la8GrL)
- Integrar SAP Success Factors y Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQCLvan5B8VFRZhLjOdCCj8iAROq6a3WMEOUxV9W0aQWKcc?e=vPCvmY)
- Acelerador de relevamiento tecnico SAC via API metadata & recursos tecnicos | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQDZngIfKT28R42JaCzC1d-KAXJcVbfaTe6vrQcdIFXcP2Q?e=nBoM4r)
- Acelerador de relevamiento tecnico BW via metadata & recursos tecnicos | [Link](https://danwor.sharepoint.com/:x:/s/PrcticaAnalytics/IQACMCP05dVHTbcYyOHkziLzAcaUsp2fZCUH7mAFx9iEnqA?e=8wxPOx)
- Instalar y operar CLI en Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQCsU_lo4usOS78fIeWBXeu7AVn3an4_a3LxgQtfdmgWAPQ?e=4q7lFj)
- Guia de automatizacion alerta memoria HANA Datasphere | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQBeg98nVm1FR6k73lLVFdTEASMcDTe0NjkzmUiqEHStHaI?e=uEZUA0)
- Guia para migrar SAC private a public (BDC) | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQCyHxDjpFDcSbmQ9OG1rFDNAbRTDxbHeowVAAqviDs2WNo?e=1JYLtn)
- Guia para configurar publicación en SAC (Escenario Datasphere) | [Link](https://danwor.sharepoint.com/:w:/s/PrcticaAnalytics/IQAKne9iF9K7TJsxbJIICJXsAVnlhwN1HjEyE9ecjBSRr_g?e=BdtYrc)

## {dw-black}Notas {dw-gold}SAP
{{section_meta: keywords="notas sap, sap notes, kba, nota 3498095, nota 3100673, nota 3154420, nota 3117800, nota 3141688, nota 3417440, nota 3579966, nota 3590400, nota 3220622, nota 1732157, nota 2180165, restricciones datasphere, bw bridge notes, hana troubleshooting, expensive statements, release schedule hana cloud"}}
{{subtitle: no-gap}}
>Estas son las notas principales y más relevantes para tu primer experiencia Datasphere

| Nota | Descripción | Alcance |
|---|---|---|
| **3498095** | SAP Datasphere notes on source ABAP-based On-premise | Técnico / Informativo |
| **3100673** | SAP Datasphere - ABAP Integration – Usuario servicio | Técnico / Informativo |
| **3154420** | Collection of all relevant Notes for SAP Datasphere, BW Bridge | Técnico / Informativo |
| **3117800** | Information/Restrictions for SAP Datasphere, BW Bridge | Técnico / Informativo |
| **3141688** | Conversion from SAP BW to SAP Datasphere, BW Bridge | Técnico / Informativo |
| **3417440** | Verify generated BW bridge objects after conversion/installation | Técnico / Informativo |
| **3579966** | Update to latest BWMT (Modeling Tools for SAP BW) | Técnico / Informativo |
| **3590400** | BW Data Product Generator for SAP BDC / Datasphere | Técnico / Informativo |
| **2559981** | Data Provisioning Agent - System Requirements | Tenant / Admin |
| **3220622** | HANA Cloud Release/Schedule for SAP Datasphere | Tenant / Admin |
| **1732157** | Collecting diagnosis information for SAP HANA | Tenant / Admin |
| **2180165** | FAQ: SAP HANA Expensive Statements Trace | Tenant / Admin |

{{subtitle: no-gap}}
>Otras notas que puedan servirte a futuro

| Nota | Descripción | Alcance |
|---|---|---|
| **3509695** | Conectar SAP Integrated Business Planning (IBP) con Datasphere | Integración |
| **3384164** | Out of Memory errors in SAP Datasphere | Técnico / Performance |
| **3764217** | Schedule Publications failing for story based on SAP Datasphere live connecton | Técnico / Compatibilidad |

## {dw-black}KBAs {dw-gold}SAP
{{section_meta: keywords="kba sap, knowledge base article, kbas sac, kba 3576331, kba 3524959, kba 3311985, kba 3493600, kba 3460999, kba 3561284, gobierno contenido sac kba, transporte sac kba, deleted files sac, object id sac, workspace sac kba, kba 3209242, kba 3570139, streaming read, rfc streaming, dialogue mode, abapadapter"}}
{{subtitle: no-gap}}
>KBAs puntuales para troubleshooting/configuración — de gobierno y ciclo de vida de contenido en SAP Analytics Cloud, y de conectividad ABAP/DPA (ABAPAdapter) en SAP Datasphere. A diferencia de las Notas SAP, las KBAs se acceden por el portal de knowledge (requiere login SAP); el preview público solo muestra el síntoma, nunca la causa/resolución completa.

- 🗂️ KBA 3576331 · Folders created directly under a workspace are not visible in System → Workspace | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3576331)
- 🔀 KBA 3524959 · After moving content in source and transferring to target, the location is not reflected correctly | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3524959)
- ⚠️ KBA 3311985 · The stories in a folder were deleted after the folder was transported via Content Network | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3311985)
- 🧹 KBA 3493600 · A specific object failed to be imported through Content Network Storage (resource does not exist) | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3493600)
- 🔐 KBA 3460999 · Object level security for teams during transports | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3460999)
- 🔐 KBA 3561284 · Transported team access may be added to existing target team settings instead of overwriting | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3561284)
- 🌊 KBA 3209242 · How to turn on Streaming Read for ABAPAdapter remote source | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3209242)
- ⚖️ KBA 3570139 · [ABAPAdapter] Comparison between RFC streaming read and Dialogue mode | [Link](https://userapps.support.sap.com/sap/support/knowledge/en/3570139)
