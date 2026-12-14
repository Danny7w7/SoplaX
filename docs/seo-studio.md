# SEO y metadatos de SoplaX Studio

## Arquitectura y alcance

El módulo se administra en `/admin/seo/` dentro de SoplaX Studio. El servicio
`app.seo.metadata.resolve()` resuelve una sola estructura `Metadata` para el
HTML público, la vista previa y los diagnósticos. No usa Django Template Language
para interpretar entradas administrativas, no llama a proveedores SEO y no
genera contenido con IA.

Se reutilizan usuarios, grupos, permisos, navegación, campos y tarjetas de Studio;
la caché de Django/Redis existente; las vistas públicas; `Videos.get_absolute_url()`;
y `PUBLIC_BASE_URL`. No se agrega otra configuración de dominio ni otro sistema
de canonical. No se agregan páginas públicas, datos estructurados, dependencias,
eventos de Analytics ni cambios a publicidad, reproductor, consentimiento o edad.

### Modelos y decisiones

| Modelo | Responsabilidad e integridad |
| --- | --- |
| `SEOSettings` | Configuración global tipada. PK y restricción `id=1` garantizan un singleton. Marca, separador, títulos, descripciones, plantillas globales, imagen, opciones sociales e idioma. Funciona también sin una fila guardada. |
| `SEOTemplate` | Textos y variables por tipo de página, estado, creación, modificación y responsable. Un índice único condicional impide dos plantillas activas para el mismo tipo, también ante concurrencia. |
| `SEOOverride` | Metadatos separados del contenido principal. `OneToOneField` a `Videos` o clave de una página registrada, exactamente uno de los dos. Unicidad por video y por página. La eliminación del video elimina su personalización mediante FK. |
| `SEOChangeLog` | Historial de operaciones, campos, antes/después, fecha, actor y origen. JSON se utiliza únicamente para instantáneas de auditoría de campos conocidos, no para modelar la configuración. |

Los modelos permanecen en la aplicación `app`, definidos en `app/seo_models.py`
e importados por `app/models.py`. Los editables tienen revisión numérica para
detectar formularios desactualizados y atribución de última modificación. Los
usuarios eliminados dejan la atribución en NULL; el historial se conserva.

Se evitan relaciones genéricas: los videos tienen FK real y las páginas admitidas
se declaran en `PAGE_REGISTRY`. Actualmente son Inicio y Privacidad. Categorías,
actores, idiomas y posturas no tienen páginas públicas propias en el proyecto;
no se crean URLs o formularios SEO sin una página correspondiente. La sección
integrada de edición está en el editor de videos existente.

## Resolución e integración pública

Cada campo sigue su propia cadena: personalización activa y no vacía → plantilla
activa del tipo → configuración global → valor predeterminado de la aplicación.
En la configuración global se prueba primero la plantilla dinámica del campo y
luego su texto de respaldo. Una sustitución vacía permite seguir heredando.

Los campos sociales vacíos heredan el título o descripción ya resueltos. La
imagen hereda, por separado, de personalización autorizada, configuración global
autorizada o `static/images/soplax-logo.webp`. Nunca se toma la miniatura del video.

La estructura devuelve valores, origen de cada valor, canonical recibido de la
vista, URL pública, idioma, opciones sociales y advertencias. Sus orígenes son
`custom`, `template`, `global` y `default`. El resultado se genera por petición;
no se materializa en la base de datos.

`base.html` incluye `partials/seo_head.html` solamente cuando recibe un resultado
SEO. Las demás páginas conservan sus bloques y reglas existentes. Se generan
en el HTML inicial título, descripción, canonical cuando ya corresponde, robots,
Open Graph y Twitter Cards. Se escapan mediante el autoescape normal de Django.
La etiqueta literal `rating=adult` permanece fuera de los campos editables y se
emite una sola vez. Los resultados de búsqueda llevan `noindex, follow`. Inicio,
la paginación, los videos y Privacidad usan una canónica por idioma y enlazan sus
versiones mediante `hreflang`. El sitemap de videos incluye `/en/` y `/es/`.

El idioma de la URL determina el idioma de la interfaz pública. El campo de
Studio indica a qué idioma pertenece el texto SEO guardado. Su valor inicial es
`es`. Una versión en otro idioma usa los textos predeterminados de la aplicación
y los datos del catálogo. La marca, las imágenes autorizadas y las opciones
sociales se aplican a ambas versiones. Si el campo se guarda vacío, el texto
guardado puede aplicarse en ambas versiones.

Los términos de búsqueda de visitantes no se interpolan como variables SEO: el
título de búsqueda utiliza «Resultados de búsqueda». Tampoco se incorpora usuario,
correo, sesión, cabeceras, cookies o tokens de visitantes al contexto de metadatos.

## Plantillas y variables

Tipos disponibles: página principal, video individual, catálogo/búsqueda,
paginada, institucional y otra página pública. Para una nueva vista se entrega
un `SEOContext` al mismo servicio; para una página individual administrable se
registra su clave y ruta existente en `PAGE_REGISTRY`. No se inventan URLs.

| Variable | Valor y disponibilidad |
| --- | --- |
| `{{marca}}` | Marca global, todos los tipos. Ejemplo: SoplaX. |
| `{{titulo}}` | Nombre del contenido o título de la página, todos los tipos. Nunca un dato de visitante. |
| `{{descripcion}}` | Descripción del contenido o de la página, todos los tipos. |
| `{{nombre_pagina}}` | Nombre de la página, todos los tipos. Ejemplo: Catálogo. |
| `{{idioma}}` | Idioma de los metadatos, todos los tipos. Ejemplo: es. |
| `{{numero_pagina}}` | Número de página, solo catálogo/búsqueda y paginadas. |
| `{{separador}}` | Separador global, todos los tipos. Ejemplo: ·. |

La interfaz incluye nombres, ejemplos, descripción y disponibilidad. Variables
desconocidas, filtros, expresiones, etiquetas DTL y delimitadores inválidos se
rechazan al validar. La sustitución utiliza una expresión regular limitada y
valores de texto; no ejecuta código. Los segmentos sin valores entre separadores
se omiten para evitar separadores sobrantes. Las personalizaciones usan texto
final, no plantillas.

## Rutas y permisos

Todas las capacidades requieren usuario activo, `is_staff` y `app.view_seo`.
Se asignan desde el formulario existente de Roles y permisos. La ocultación de
botones se complementa con comprobaciones del servidor.

| Capacidad | Permiso |
| --- | --- |
| Consulta y configuración de solo lectura | `app.view_seo` |
| Modificar configuración general | `app.configure_seo` |
| Crear, editar, duplicar y cambiar estado de plantillas | `app.manage_seo_templates` |
| Personalizar registros | `app.personalize_seo` |
| Exportación y operaciones masivas | `app.bulk_seo` |
| Consultar historial | `app.view_seo_history` |
| Restaurar versiones | `app.restore_seo` |

La restauración masiva requiere además `personalize_seo`. Restaurar una versión
requiere `restore_seo`, acceso al historial y la capacidad de modificar el tipo
de destino. Editar SEO desde el formulario de un video requiere también el
permiso existente para editar ese video. Un rol sin capacidad de configuración
puede consultar los valores globales con campos deshabilitados.

| Ruta administrativa, bajo `/admin/seo/` | Función |
| --- | --- |
| `/` | Dashboard con conteos y enlaces filtrados, plantillas activas e inconsistencias de configuración. |
| `configuracion/` | Consulta o edición global. |
| `plantillas/` | Lista, variables y operaciones de plantilla. |
| `plantillas/nueva/` y `plantillas/<id>/` | Crear o editar. |
| `plantillas/<id>/<acción>/` | POST: `duplicate`, `activate`, `deactivate`, `defaults`. |
| `registros/` | Paginación real, búsqueda y filtros por entidad, estado, origen del título e inconsistencias. |
| `registros/video/<id>/` | Personalización de video. |
| `registros/page/<clave>/` | Personalización de Inicio o Privacidad. |
| `vista-previa/` | POST con CSRF y permiso correspondiente; no guarda metadatos. |
| `restaurar-herencia/` | POST con revisión y confirmación de selección. |
| `reporte.csv` | Reporte administrativo completo, streaming UTF-8 y protección contra fórmulas CSV. |
| `historial/` | Historial paginado. |
| `historial/<id>/restaurar/` | Confirmación y restauración como nuevo evento de historial. |

Las respuestas del módulo son privadas, `no-store` y `X-Robots-Tag: noindex,
nofollow`. No se altera la indexación de las demás rutas administrativas.

## Uso

1. Asignar permisos SEO a un rol de Studio y dar acceso al panel a sus miembros.
2. Abrir Configuración. Revisar marca, valores de respaldo, plantillas globales,
   opciones sociales e idioma. La ausencia de configuración no impide navegar.
3. Crear una plantilla del tipo apropiado. Puede previsualizarse antes de activarla.
   Al duplicar se crea una copia inactiva. Una activación que compita con otra
   plantilla activa se rechaza; no se desactiva silenciosamente la anterior.
4. Abrir Metadatos individuales o la sección SEO del editor de video. Completar
   solo los campos que deban personalizarse. Dejar los demás vacíos para heredar.
5. Revisar título, descripción, URL, imagen de marca, metadatos sociales, origen,
   caracteres y advertencias en la vista previa aproximada. Se actualiza con
   debounce y aborta peticiones anteriores. No envía los archivos del formulario
   de video al endpoint de vista previa.
6. Guardar explícitamente. Las ediciones de contenido y SEO desde el editor de
   video comparten transacción: una revisión SEO obsoleta revierte todo el guardado.
7. Usar el historial para revisar cambios y restaurar una versión con confirmación.
   No se recrean videos ni plantillas eliminados.

La vista previa y el diagnóstico advierten longitudes orientativas y posibles
coincidencias; no aplican límites universales de Google ni generan puntuaciones.
Los límites de 512/2000 caracteres son límites técnicos de almacenamiento.
La exactitud editorial y los derechos de las imágenes requieren revisión humana.

Las imágenes personalizadas deben ser PNG/JPEG/WebP del dominio de
`PUBLIC_BASE_URL`, bajo `/static/images/` o `/media/seo/`, sin parámetros,
fragmentos, firmas ni rutas de miniaturas. Requieren confirmar que son de marca,
autorizadas y no explícitas. El módulo no descarga URLs ni incorpora un nuevo
sistema de archivos públicos. Una URL que no sea realmente accesible debe
corregirse; no se publica una miniatura privada como alternativa.

## Operaciones masivas y auditoría

Se pueden seleccionar hasta 250 personalizaciones activas por operación. La
pantalla previa muestra cuántas afectará. La confirmación está firmada, ligada
al usuario, los identificadores y sus revisiones, y caduca en diez minutos.
Se bloquean las filas y se valida toda la selección antes de escribir. Si cambió
una revisión, se rechaza el lote completo. Restaurar herencia desactiva la
personalización y vacía sus valores; conserva las observaciones y el historial.

El reporte exporta metadatos resueltos y sus orígenes para todos los registros.
No exporta usuarios, observaciones internas, solicitudes ni datos de visitantes.
Los prefijos que podrían interpretarse como fórmulas de una hoja de cálculo se
escapan. La paginación del gestor no limita el reporte completo.

`operations.save_record()` valida, comprueba la revisión bajo bloqueo, guarda y
audita dentro de la misma transacción. Registra actor, operación, campos,
instantáneas y origen (`studio`, `video-editor`, `bulk`, `history`). No incluye
los campos de medios del video ni el cuerpo de la petición. Los validadores
rechazan HTML, URLs ejecutables y patrones de credenciales o URLs firmadas.
Las restauraciones generan un evento nuevo, incluso si coinciden con el estado
actual. Los guardados normales sin cambios no generan revisiones artificiales.

Retención recomendada: 365 días, mediante lotes operativos periódicos. El comando
`limpiar_historial_seo` es de solo lectura por defecto y soporta `--dry-run`,
`--days` y `--limit`. La aplicación exige `--aplicar` y `--usuario` con un
superusuario activo con acceso al panel. Nunca se ejecuta automáticamente durante
una petición ni durante una migración. La eliminación del historial antiguo
no modifica metadatos activos.

```sh
docker compose --env-file .env.production exec -T web python manage.py limpiar_historial_seo --dry-run --days 365 --limit 1000
```

## Caché y rendimiento

- La configuración, las plantillas activas y las personalizaciones de páginas
  registradas se leen en un paquete de caché: tres consultas con caché fría y
  ninguna con caché caliente. TTL de seguridad: 120 segundos.
- Se reutiliza el backend Redis con serialización JSON de Django. Los errores
  de caché vuelven a consultas normales; no hacen depender el HTML de Redis.
- Un identificador de generación evita reutilizar paquetes anteriores después
  de invalidar. Guardados y eliminaciones de configuración, plantillas,
  personalizaciones y videos cambian la generación al confirmar la transacción.
  No se publican datos no confirmados en caché.
- La personalización del video se obtiene mediante `select_related`, con un
  JOIN en la consulta existente. No se resuelven metadatos por tarjeta.
- El diagnóstico recorre filas con `iterator(chunk_size=250)`, sin N+1; conserva
  en caché contadores, hashes e identificadores durante 60 segundos, no copias
  persistidas de los metadatos generados. Los filtros combinan condiciones y la
  lista final se pagina en el servidor. Videos y las dos páginas registradas
  pueden consultarse juntos sin cargar el catálogo completo para paginar.
- Los diagnósticos exactos y filtros por duplicados requieren un recorrido O(N)
  cuando están fríos. Ese coste es administrativo y puede ser perceptible en
  catálogos grandes; no se ejecuta en peticiones públicas. Las importaciones
  externas que utilicen `bulk_create`/`update` deben invalidar explícitamente o
  esperar el TTL de diagnóstico.

Comparación medida en las pruebas: el catálogo tenía dos consultas por página;
mantiene dos con caché caliente y usa cinco con caché fría (tres adicionales).
La prueba existente recorre 1000 videos en 42 páginas y mantiene las dos consultas
por página con la caché SEO caliente. Dentro de una transacción se omite la caché
para evitar mezclar datos pendientes de confirmar; esa condición se prueba aparte.

## Migración, despliegue y reversión

`app/migrations/0012_seo_metadata.py` crea los cuatro modelos, índices y
restricciones. No renombra columnas existentes, no cambia slugs ni reescribe
videos. No inserta configuración obligatoria. Los permisos se crean mediante
el mecanismo `post_migrate` de Django. El módulo funciona antes de configurar
registros, después de aplicar la migración.

El usuario ejecuta los comandos de producción en la VPS. Antes de cualquier
conexión debe comprobar que el destino es exclusivamente la base de SoplaX;
la prohibición de escribir en el SWA se mantiene íntegra. No compartir secretos
ni contenido de `.env.production`.

Primero revisar el plan, con el código disponible en la VPS:

```sh
docker compose --env-file .env.production --dry-run build web
docker compose --env-file .env.production --dry-run run --rm --no-deps web python manage.py migrate app 0012 --plan
docker compose --env-file .env.production --dry-run up -d --no-deps --wait web worker preview_worker
```

Estos comandos de Compose simulan las acciones; no aplican migraciones ni
construyen o despliegan la imagen. Compartir su salida para revisar el plan antes
de indicar la aplicación, conforme a `AGENTS.md`. La secuencia posterior a esa
revisión será: respaldo verificado, construir la imagen nueva, consultar el plan
real de migraciones con esa imagen, aplicar `app.0012` con un contenedor temporal,
y recrear web y trabajadores con la misma imagen. No iniciar el código nuevo
antes de tener el esquema nuevo. No se necesitan seeds, datos privados ni cambios
de Nginx, SSL, Redis o los archivos Docker.

Después: asignar permisos desde Roles, abrir `/admin/seo/`, verificar una página
pública y una búsqueda sin sesión, y revisar una personalización con su historial.

Reversión recomendada: volver a la imagen anterior conservando las tablas nuevas.
El esquema es aditivo y el código anterior puede seguir usando sus modelos. Así
se conservan configuración, personalizaciones e historial para una recuperación
posterior. No ejecutar una migración inversa a `0011` como reversión rutinaria:
eliminaría las tablas SEO y sus datos. Restaurar un respaldo o eliminar esas
tablas requeriría una autorización y revisión independientes.

## Verificación y límites

Se ejecutó la suite de Django en SQLite aislado: 276 pruebas, 275 correctas y una
omitida porque requiere PostgreSQL. Incluye 39 pruebas SEO. También pasaron las
102 pruebas de JavaScript del proyecto, incluidas las nuevas comprobaciones de
CSRF, exclusión de archivos de video y descarte de respuestas obsoletas de la
vista previa. La tanda SEO se volvió a ejecutar con los identificadores malformados
y fuera de rango: 39 correctas.

Chrome DevTools MCP con Opera/Chromium validó configuración global, vista previa
sin guardado, creación y duplicación de plantillas, herencia por campo, búsqueda,
confirmación y aplicación masiva, historial y restauración con un evento nuevo.
Se revisaron escritorio y emulación móvil de 390 y 320 píxeles. Se corrigieron
desbordamientos de áreas de texto y botones largos; después de corregirlos el
contenido no superó el ancho de la pantalla. La consola y las peticiones de los
flujos administrativos finales de la fixture aislada no mostraron errores ni
llamadas externas. Se verificó por HTTP
el HTML inicial de Inicio, paginación y búsqueda, con una sola etiqueta de cada
tipo, canonical conservado y `rating=adult` intacto.

La colección con páginas y videos mostró 25 registros en la primera página,
incluyendo las dos páginas registradas, sin materializar el catálogo completo.
Se reutiliza también el componente de paginación existente de Studio, que conserva
los filtros y sustituye el parámetro de página en lugar de duplicarlo.

La recopilación local de recursos estáticos con manifest también pasó.
`makemigrations --check --dry-run` confirmó que modelos y migración coinciden.
No se utilizó la base local habitual, producción, S3 ni datos reales para la QA.

Se validan resolución, herencia independiente, plantillas, variables, vacíos,
escape/XSS, integridad, permisos, CSRF, operaciones masivas y conflictos,
auditoría, restauraciones, retención, invalidación de caché, tolerancia a fallos,
conteos de consultas, HTML único, clasificación adulta, canonical, búsquedas y
paginación. El editor de video se prueba con guardado y rollback por revisión
SEO obsoleta, y con errores AJAX asociados al nombre prefijado del campo.

Para repetir las comprobaciones desde PowerShell con el entorno virtual del
proyecto, estas variables fuerzan desarrollo y una ruta SQLite nueva, ajena a
la base local habitual y a los archivos `.env`:

```powershell
$seoTestDir = Join-Path $env:TEMP ("soplax-seo-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $seoTestDir | Out-Null
$env:PYTHON_DOTENV_DISABLED = '1'
$env:DJANGO_ENV = 'development'
$env:DJANGO_SETTINGS_MODULE = 'project.settings'
$env:DJANGO_SECRET_KEY = & .\venv\Scripts\python.exe -c 'import secrets; print(secrets.token_urlsafe(64))'
$env:DJANGO_USE_S3 = '0'
$env:DJANGO_ALLOWED_HOSTS = 'localhost,127.0.0.1,testserver'
$env:DJANGO_PUBLIC_BASE_URL = 'http://127.0.0.1:8000'
$env:DJANGO_SQLITE_PATH = Join-Path $seoTestDir 'unused.sqlite3'
& .\venv\Scripts\python.exe manage.py test app --noinput
$seoNodeTests = (Get-ChildItem -LiteralPath app/tests -Filter 'test_*.cjs').FullName
node --test @seoNodeTests
```

La suite de Django crea y destruye su propia base de pruebas. El nombre de ruta
anterior no se debe sustituir por una base de producción ni por una conexión al SWA.

Limitaciones reales: Docker/PostgreSQL no estuvo disponible en el equipo. Los
bloqueos y carreras entre conexiones deben validarse en PostgreSQL aislado antes
del despliegue; SQLite no valida su comportamiento real. Tampoco se ejecutó una
compilación Docker ni PageSpeed sobre una versión desplegada del módulo. La
exactitud editorial de títulos, derechos de imágenes y accesibilidad real de
una URL de imagen no se pueden certificar mediante sustitución de variables.

Referencias: [restricciones de Django](https://docs.djangoproject.com/en/5.2/ref/models/constraints/),
[acciones al confirmar transacciones](https://docs.djangoproject.com/en/5.2/topics/db/transactions/#performing-actions-after-commit)
y [clasificación de contenido explícito de Google](https://developers.google.com/search/docs/specialty/explicit/guidelines).

## Archivos

Nuevos:

- `app/seo_models.py` y `app/migrations/0012_seo_metadata.py`.
- `app/seo/{__init__,rules,metadata,signals,forms,operations,reports,views,urls}.py`.
- `app/templates/partials/seo_head.html`.
- `app/templates/studio/seo/{base,dashboard,form,preview,variables,templates,records,confirm,history}.html`.
- `static/css/pages/seo.css` y `static/js/seo-preview.js`.
- `app/management/commands/limpiar_historial_seo.py`, `app/tests/test_seo.py`,
  `app/tests/test_seo_preview_frontend.cjs` y este documento.

Modificados:

- `app/models.py`, `app/apps.py`, `app/views.py`, `app/privacy.py`, `app/video_uploads.py`
  (reutiliza el mismo contrato JSON de validación para los campos SEO prefijados).
- `app/studio.py`, `app/templatetags/studio.py`, `project/urls.py`.
- `app/templates/base.html`, `app/templates/video_manager_form.html`,
  `app/templates/studio/role_form.html`.
- `app/tests/test_catalog_pagination.py`, para medir la paginación con caché caliente
  como en las peticiones públicas en autocommit.
