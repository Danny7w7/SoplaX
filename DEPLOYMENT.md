# SoplaX en producción con Docker

El servicio web ejecuta Django con Gunicorn y sirve los estáticos desde la imagen con WhiteNoise. Redis conserva la cola de correo en un volumen. El trabajador procesa esa cola y los videos, miniaturas y vistas previas se sirven desde S3 o Cloudflare R2.

## Configuración

Crea `.env.production` con `DJANGO_ENV=production` y genera la clave para `DJANGO_SECRET_KEY`.

```sh
python -c "from secrets import token_urlsafe; print(token_urlsafe(48))"
```

- Configura `DJANGO_ALLOWED_HOSTS` y `DJANGO_PUBLIC_BASE_URL` con los dominios y el origen HTTPS del despliegue. Retira la clave de Django publicada de todo entorno. La rotación invalida las sesiones y los enlaces firmados con esa clave.
- Define `AWS_STORAGE_BUCKET_NAME` y `AWS_S3_REGION_NAME`. Activa el bloqueo de acceso público y concede a la identidad del contenedor acceso a los prefijos de videos y miniaturas. Si tu plataforma requiere claves, define `AWS_ACCESS_KEY_ID` y `AWS_SECRET_ACCESS_KEY`. Las URLs de lectura se firman por una hora.
- Define `EMAIL_HOST`, `EMAIL_HOST_USER` y `EMAIL_HOST_PASSWORD`. El perfil usa STARTTLS en el puerto 587 por defecto.
- Define `DB_HOST`, `DB_NAME`, `DB_USER` y `DB_PASSWORD`. Con PostgreSQL de Compose, usa `DB_HOST=postgres` y `DB_PORT=5432`. Para una instancia externa, indica su host y puerto.
- Escribe entre comillas simples los valores que contengan `$` para que Compose los lea literalmente.
- Mantén Redis, PostgreSQL y el puerto interno del servicio web en redes privadas. La imagen usa un usuario sin privilegios y excluye los archivos `.env*` de su contexto.

Si usas un archivo distinto de `.env.production`, indica la misma ruta en `--env-file` y `SOPLAX_ENV_FILE`. Compose usa el primero para interpolar los valores de `compose.yaml` y el segundo para cargar el entorno de `web` y `worker`. Puedes definir `SOPLAX_ENV_FILE` dentro del archivo que pases con `--env-file`.

Al ejecutar Django directamente con `DJANGO_ENV=production` en el entorno del proceso, se carga `.env.production`. En ese caso, define también `REDIS_URL` con la conexión a Redis.

## Arranque con PostgreSQL de Compose

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production --profile postgres up -d --wait postgres redis
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --noinput
docker compose --env-file .env.production --profile postgres up -d --no-build --wait web worker preview_worker
```

Si usas PostgreSQL externo, inicia Redis con `docker compose --env-file .env.production up -d --wait redis` y ejecuta la migración y el arranque con los comandos anteriores omitiendo `--profile postgres`. En una base existente, puedes revisar primero el plan con `python manage.py migrate --plan` en el contenedor web. Si el proveedor requiere una CA, monta el certificado en `web` y `worker`. Móntalo también en `seed` cuando importes el catálogo. Apunta `DB_SSL_CA` a la ruta dentro de los contenedores. Django usa esa CA para verificar el certificado y el nombre indicado en `DB_HOST`.

El servicio de Compose guarda los datos de PostgreSQL 18 en el volumen `postgres_data` montado en `/var/lib/postgresql`. Las migraciones de Django crean el esquema en una base nueva con el catálogo vacío. Para crear una cuenta de administración, ejecuta `docker compose --env-file .env.production exec web python manage.py createsuperuser`.

Ejecuta las migraciones y `createsuperuser` únicamente contra la instancia PostgreSQL destinada a SoplaX.

## Metadatos y revisión del catálogo

Los videos, actores, estudios, alias y archivos propios se editan en SoplaX. Las referencias externas guardan su proveedor y su identificador junto a los valores de origen. La migración `0014` traslada las referencias, galerías y marcadores del piloto anterior a este esquema.

La migración `0016` conserva los títulos del catálogo y retira la columna adicional introducida en `0015`. Los valores que hubiera en esa columna quedan en el historial de referencias para poder recuperarlos si se revierte la migración.

En Studio, abre **Metadatos y revisión**. Las fichas de Django Admin gestionan permisos, historial y estados. Los recursos importados llegan como referencias pendientes. Para usar una foto en un perfil, adjunta un archivo propio, registra su autorización y aprueba el recurso y el perfil. Los marcadores se revisan contra la duración medida del video en la administración.

En **Studio → Videos**, puedes añadir marcadores al subir un video y corregirlos al editarlo. Debajo del formulario de edición, **Metadatos del video** abre sus referencias, medios, huellas, revisión de marcadores e importación desde ThePornDB según los permisos de la cuenta. Para automatizar videos y fotos, aplica la migración `0017` al desplegar y consulta la [API de carga](docs/api-ingesta.md).

Las nuevas cargas y los reemplazos de MP4 requieren revisión antes de aparecer en el catálogo. Revisa distribución, mayoría de edad, consentimiento, restricciones y vigencia en **Derechos**. El expediente puede identificarse mediante una referencia interna o un PDF. Los PDF se descargan con permiso de edición de derechos y cada descarga queda en el historial. En S3/R2, conserva privado el prefijo `derechos-privados/` y concede al backend acceso a ese prefijo. Los videos históricos ingresan al control al abrir una revisión o reemplazar su archivo.

### Simular el piloto

Transfiere `seeds/theporndb-piloto.json` a `seeds/` mediante WinSCP, junto al archivo de Compose. Confirma que el destino de la migración es PostgreSQL de SoplaX. Sustituye el ID, el título y el UUID del ejemplo por los del video que vas a revisar.

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production run --rm --no-deps web python manage.py migrate --noinput
docker compose --env-file .env.production run --rm --no-deps \
  -v "$(pwd)/seeds/theporndb-piloto.json:/run/soplax-seed/theporndb-piloto.json:ro" \
  web python manage.py importar_theporndb --dry-run --completar-vacios \
  --video 123 --titulo-esperado "Video de ejemplo" \
  --escena 00000000-0000-4000-8000-000000000001 \
  --archivo /run/soplax-seed/theporndb-piloto.json
```

Revisa la salida de la simulación antes de aplicar datos. El modo `--completar-vacios` incorpora la duración original y completa la descripción, la fecha de estreno y las clasificaciones vacías cuando correspondan. Cada video usa el título de SoplaX que se edita en Studio. Las referencias de origen sirven para consultar la información importada. Las equivalencias se aprueban desde las referencias de etiquetas. Para firmar una aplicación en el historial del video, indica `--usuario` con el usuario administrador autorizado.

El token `THEPORNDB_API_TOKEN` es opcional y se configura en el entorno privado del servicio. Con el token, **Importar desde ThePornDB** en Studio permite simular y confirmar el mismo plan. En la CLI consulta la API al omitir `--archivo` y su volumen. Antes de activar el acceso remoto, revisa los términos aplicables a tu cuenta y el uso previsto de los datos. [Contrato oficial de la API](https://api.theporndb.net/specs?openapi.json=)

### Fichas de actores

En Studio, entra a **Clasificación → Actores → Gestionar perfiles**. Selecciona las fichas verificadas que quieras habilitar y usa **Publicar fichas básicas de actores con videos públicos**. La acción habilita los perfiles pendientes con créditos públicos y sin biografía ni años de carrera guardados. Para revisar una ficha con esos campos, ábrela y guarda su estado como **Aprobado**. El reparto del video enlaza las fichas aprobadas.

Dentro de la ficha, **ThePornDB** permite elegir un resultado por nombre o UUID. También muestra las propuestas ya recibidas mediante una importación de escena. **Preparar los campos vacíos para editar** carga la biografía y los años disponibles en el formulario de SoplaX para revisarlos antes de guardar. El nombre y la filmografía salen del catálogo local.

En **Fotos del perfil**, puedes adjuntar un archivo autorizado o copiar un retrato pendiente del CDN de ThePornDB. Para copiarlo, activa **Copiar el retrato de ThePornDB al almacenamiento de SoplaX**, registra la autorización y guarda el recurso como **Aprobado**. La ficha muestra el archivo propio cuando el modo seguro está desactivado.

Para copiar de una vez los retratos pendientes de todos los perfiles sin foto, simula y después aplica `python manage.py copiar_retratos_theporndb --dry-run` y `--aplicar`. El comando prefiere la imagen principal y usa la miniatura si la primera falla. Guarda cada retrato como WebP y lo aprueba con la referencia `ThePornDB · <UUID del perfil>`. `--actor ID` y `--limite N` acotan el lote.

Los estudios siguen la misma receta con `python manage.py copiar_logos_theporndb --dry-run` y `--aplicar`: copian el logo de ThePornDB que la importación dejó pendiente, lo guardan como WebP (con transparencia) y lo aprueban con la referencia `ThePornDB · <UUID del estudio>`. El directorio de estudios y la ficha de cada estudio muestran ese logo, también con el modo seguro activo. `--estudio ID` y `--limite N` acotan el lote.

## Copiar los medios de S3 a Cloudflare R2

El cambio conserva las claves de los objetos (`upload/videos/`, `upload/Miniaturas/`, `upload/previews/` y las rutas heredadas dentro de `upload/`). No reescribe referencias del catálogo ni agrega migraciones de base de datos. S3 sigue siendo el proveedor predeterminado hasta seleccionar R2 explícitamente.

### Preparar el entorno e inventariar

Crea el bucket privado en R2, con almacenamiento Standard y sin acceso público por `r2.dev` ni dominio público. Crea credenciales S3 de R2 con Object Read & Write limitado al bucket. El par Access Key ID / Secret Access Key es suficiente; la URL del endpoint no es un token. Las URLs privadas firmadas no necesitan un dominio propio. Consulta [boto3 con R2](https://developers.cloudflare.com/r2/examples/aws/boto3/) y [URLs firmadas](https://developers.cloudflare.com/r2/api/s3/presigned-urls/).

Guarda estas variables únicamente en `.env.production`, usando una clave nueva si la anterior se compartió en un chat. Conserva las variables `AWS_*` actuales: identifican el origen de la copia. No reemplaces sus claves por las de R2.

```dotenv
SOPLAX_MEDIA_STORAGE=s3
R2_BUCKET_NAME=soplax
R2_ENDPOINT_URL=https://<ACCOUNT_ID>.r2.cloudflarestorage.com
R2_ACCESS_KEY_ID=<clave-de-acceso-R2>
R2_SECRET_ACCESS_KEY=<clave-secreta-R2>
```

El endpoint no debe incluir `/soplax`: el bucket se pasa por separado. Para el origen basta una identidad AWS de lectura con ListBucket y GetObject sobre los medios (y descifrado, si lo requiere su cifrado). El comando distingue ambos destinos y nunca envía escrituras a AWS. Las credenciales permanecen fuera del código, de Git y de los argumentos de los comandos.

Con el código actualizado en la VPS, reconstruye la imagen sin recrear los servicios activos y ejecuta el inventario:

```sh
docker compose --env-file .env.production build web

docker compose --env-file .env.production run --rm --no-deps web python manage.py migrar_medios_r2 --dry-run
```

Comparte la salida para revisar el plan antes de indicar la aplicación. También se simula si omites el flag. El comando lista el prefijo `upload/` y consulta metadatos en ambos buckets; muestra cantidad, bytes, GiB y cada clave que copiaría, reutilizaría o marcaría como conflicto. No descarga videos ni escribe archivos, auditorías, colas o registros de base de datos. Las consultas de almacenamiento pueden tener cargos por operaciones. No necesita que PostgreSQL o Redis estén activos.

### Copia y verificación después de revisar el plan

El modo `--aplicar` debe ejecutarse solo después de revisar el inventario. Detén nuevas cargas, reemplazos, borrados y generación de previews durante la copia final y el cambio de proveedor. Pausa también los trabajos del `preview_worker` y las tareas programadas que modifiquen medios; la navegación de lectura puede continuar. No cambies todavía `SOPLAX_MEDIA_STORAGE`.

La copia usa un archivo temporal por objeto: la VPS necesita espacio libre para el archivo más grande. Conserva nombres, bytes, metadatos y encabezados HTTP de contenido. Calcula SHA-256 del origen y relee R2 para comparar el contenido completo. Los videos grandes se envían por partes. Las escrituras condicionales evitan sobrescribir una clave creada por otro proceso. Si falla un multipart se intenta cancelar únicamente esa carga incompleta.

Antes de crear objetos se revisa el inventario completo. Cualquier conflicto impide comenzar la copia; un archivo existente sin las marcas de esta migración también es un conflicto, aunque tenga el mismo tamaño. Una segunda aplicación verifica y reutiliza las copias terminadas sin volver a escribirlas. Si el origen cambia, se detiene. Ante un fallo se conservan las copias completas para reanudar; los buckets no admiten una transacción global y no se eliminan objetos como supuesto rollback. Nunca se borran los originales ni se sincronizan eliminaciones. Los objetos ajenos a `upload/` quedan fuera del alcance.

El comando copia la versión actual de cada objeto; no traslada versiones históricas, etiquetas, ACL, políticas IAM ni configuración del bucket. Revisa por separado cualquier retención o requisito de versionado del origen. La descarga inicial puede generar cargos de salida en AWS.

Después de la copia, el modo de solo lectura `--verificar` confirma que todas las claves del origen están presentes con sus marcas, metadatos y SHA-256 en R2. Al terminar la copia o la verificación se repite el inventario para detectar archivos añadidos, borrados o cambiados durante el proceso. Un inventario vacío no se acepta como migración completa. Relee R2 completo, sin descargar otra vez los videos de AWS:

```sh
docker compose --env-file .env.production run --rm --no-deps web python manage.py migrar_medios_r2 --verificar
```

Mantén detenidas las escrituras mientras se revisa la verificación final. Solo entonces cambia `SOPLAX_MEDIA_STORAGE=r2` en el archivo privado y revisa el plan de recreación de los tres servicios con la nueva configuración:

```sh
docker compose --env-file .env.production --dry-run up -d --no-build --no-deps --wait web worker preview_worker
```

Comparte ese plan antes de recrearlos. Verifica después catálogo, miniaturas, previews, reproducción y salto de posición del video, además de una carga sintética y la generación de su preview. Las URLs deben usar el host R2, incluir una firma que vence en una hora y devolver 403 al retirar la firma. No publiques URLs firmadas en los logs compartidos.

Conserva S3 mientras se valida el despliegue. Antes de reabrir las cargas, volver a `SOPLAX_MEDIA_STORAGE=s3` y recrear los servicios permite regresar al origen. Después de admitir cargas en R2, una vuelta a S3 requiere copiar primero esos archivos nuevos; el comando de este procedimiento solo copia de S3 a R2.

## Importar el catálogo de videos

En el equipo que tiene el catálogo local, activa el entorno virtual y genera el archivo desde SQLite con PowerShell.

```powershell
$env:DJANGO_ENV = "development"
New-Item -ItemType Directory -Path seeds -Force | Out-Null
python -X utf8 manage.py dumpdata app.actor app.categoria app.idioma app.postura app.videos --indent 2 --output seeds/catalogo.json
```

Django usa `db.sqlite3` salvo que hayas definido `DJANGO_SQLITE_PATH`. El archivo contiene metadatos, clasificaciones y claves de los videos y miniaturas en S3. Colócalo en `seeds/catalogo.json` junto a `compose.yaml` en el servidor, con permisos de lectura para el usuario del contenedor.

Ejecuta las migraciones y el seed únicamente contra el PostgreSQL asignado a SoplaX. Verifica el destino en `DB_HOST` y `DB_NAME`, y usa el bucket que ya contiene los videos y miniaturas en `AWS_STORAGE_BUCKET_NAME`. Con PostgreSQL en marcha, reconstruye la imagen, aplica las migraciones y simula la importación.

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --noinput
docker compose --env-file .env.production --profile postgres run --rm --no-deps seed
```

La simulación valida el archivo, consulta el catálogo y muestra cuántos videos insertaría y cuántos ya existen. Cuando el resultado sea el esperado, aplica la importación.

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps seed --aplicar
```

El seed usa la clave del objeto de S3 para identificar los videos, conserva los registros y las visitas existentes y enlaza las clasificaciones de los videos nuevos por nombre. Después de aplicar, repite la simulación y verifica que indica cero videos y cero clasificaciones por insertar.

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps seed
```

Con PostgreSQL externo, omite `--profile postgres`. Si el despliegue usa otro archivo de entorno, conserva su ruta en `--env-file` y `SOPLAX_ENV_FILE`.

## Organizar miniaturas en S3

Las miniaturas nuevas solo aceptan WebP y se guardan en `upload/Miniaturas/Premium/` o `upload/Miniaturas/NoPremium/`. La migración `0008_segmentar_miniaturas_premium` cambia la ruta de futuras cargas, pero no mueve archivos ni reescribe las claves que ya están guardadas. Para corregir referencias antiguas como `upload/photos/...`, el comando `convertir_miniaturas_webp --solo-legadas` crea las WebP segmentadas, actualiza las referencias de `Videos.miniatura` y retira las fuentes de S3 solo cuando ningún video las usa.

Antes de migrar, confirma que `DB_HOST` y `DB_NAME` apuntan exclusivamente al catálogo de SoplaX y que `AWS_STORAGE_BUCKET_NAME` es su bucket de medios. No ejecutes este procedimiento contra la base de producción del SWA.

Reconstruye la imagen, aplica las migraciones pendientes y genera el plan de solo lectura. Estos comandos consultan la base de datos y descargan los archivos desde S3 para inspeccionarlos; `--dry-run` no escribe en la base ni en S3.

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --noinput
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py convertir_miniaturas_webp --solo-legadas --dry-run
```

El plan muestra cada ID, clave origen y destino exacto, tamaño, referencias compartidas y fuentes que retiraría. Convierte imágenes JPG/PNG antiguas, conserva WebP válidas y retira las claves `upload/photos/...` solo cuando ya no están referenciadas por un video o una miniatura. Comparte la salida completa del `--dry-run` para revisar las claves y los objetos que se retirarían antes de indicar la aplicación.

Después de revisar y aprobar el plan para el catálogo correcto, aplica la reubicación y vuelve a simular para confirmar que no quedan referencias a la ruta heredada:

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py convertir_miniaturas_webp --solo-legadas --aplicar
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py convertir_miniaturas_webp --solo-legadas --dry-run
```

La segunda simulación debe mostrar cero referencias por reubicar. Si PostgreSQL es externo, omite `--profile postgres`. No ejecutes `--aplicar` contra la base de producción del SWA.

### Publicar nombres legibles para las WebP del catálogo

Transfiere el mapa privado `seeds/miniaturas_webp.json` por WinSCP a la misma ruta junto a `compose.yaml` en la VPS. Contiene la clave de cada video, sus referencias anteriores, la WebP con hash y el nombre nuevo. El mapa se mantiene fuera de Git.

Verifica que `DB_HOST=postgres` y `DB_NAME` identifiquen el PostgreSQL de Compose de SoplaX y que el bucket configurado sea el de sus medios. Con el código actualizado en la VPS, reconstruye la imagen y simula el plan.

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production --profile postgres run --rm --no-deps \
  -v "$PWD/seeds/miniaturas_webp.json:/run/soplax-miniaturas.json:ro" \
  web python manage.py normalizar_rutas_miniaturas /run/soplax-miniaturas.json --dry-run
```

Comparte el resultado para revisar el plan antes de aplicar. El comando valida el contenido de las WebP, crea los nombres que faltan y actualiza las referencias del catálogo en una transacción. Las claves con hash quedan disponibles mientras se actualiza y verifica el catálogo local. Si una copia quedó publicada después de un fallo, el siguiente intento la reutiliza tras comprobar su contenido.

Cuando estén publicados los nombres en S3, abre PowerShell desde el proyecto local con el perfil de desarrollo y S3 habilitado para usar las mismas claves.

```powershell
.\venv\Scripts\python.exe manage.py normalizar_rutas_miniaturas seeds/miniaturas_webp.json --dry-run
.\venv\Scripts\python.exe manage.py normalizar_rutas_miniaturas seeds/miniaturas_webp.json --aplicar
```

## Vistas previas de las miniaturas

Al dejar el cursor un segundo sobre una miniatura, el catálogo reproduce en bucle una vista previa sin sonido. Es un MP4 de unos 10 s a 360p, guardado en `upload/previews/` y armado con FFmpeg a partir de cinco fragmentos de 2 s tomados del 10 %, 30 %, 50 %, 70 % y 90 % del video. Los videos de menos de 12 s usan un solo fragmento.

Cada carga o reemplazo de un MP4, desde el panel o desde Django Admin, encola la vista previa en la cola `video_previews`. El servicio `preview_worker` la procesa aparte del de correo. Al reemplazar el MP4, la vista previa anterior se retira y la nueva aparece cuando termina el trabajo. Mientras tanto, la tarjeta muestra solo la miniatura.

Para crear las vistas previas del catálogo existente, aplica la migración, levanta el worker y simula el plan. `--dry-run` solo lee la duración de cada MP4; no crea archivos ni escribe en la base.

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --plan
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --noinput
docker compose --env-file .env.production --profile postgres up -d --no-build --wait web worker preview_worker
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py generar_previews_videos --dry-run
```

Revisa la salida y luego aplica por lotes. `--limite` acota cuántos videos se procesan en cada ejecución. Una segunda ejecución con `--aplicar` debe informar cero vistas previas creadas.

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py generar_previews_videos --aplicar --limite 50
```

Si PostgreSQL es externo, omite `--profile postgres`. El paso a paso completo, con los permisos de S3 necesarios, está en [Vistas previas de las miniaturas](docs/README-vistas-previas.md).

## Portadas del directorio de categorías

Cada tarjeta de `/categories/` muestra una portada que rota cada día sin repetirse en la página. Se elige en este orden:

1. **Portadas aprobadas.** Si la categoría tiene alguna aprobada en Studio, solo se usan esas. Las elegidas en Studio, sea un fotograma o la miniatura de un video, quedan aprobadas al agregarlas.
2. **Fotogramas automáticos por verificar.** Salen de los marcadores aprobados cuyo título coincide con la categoría o con sus *marcadores asociados* de Studio. Se usan mientras la categoría no tenga portadas aprobadas.
3. **Miniatura de respaldo.** Sin ninguna de las anteriores, se usa la miniatura de uno de sus videos públicos.

Se extraen tres fotogramas por marcador, repartidos en su tramo. Se guardan como WebP de 540 px de alto en `upload/portadas-categorias/`, con el mismo almacenamiento público de las miniaturas. FFmpeg extrae un fotograma a la vez, con un solo hilo y con prioridad mínima de CPU y disco (`nice` e `ionice`). Así el sitio conserva sus recursos mientras corre el comando o el `preview_worker`.

Aprobar un marcador encola sus fotogramas en `video_previews`, y el `preview_worker` los procesa. Agregar o restaurar una portada en Studio también los encola. Si se reemplaza el MP4, sus fotogramas se regeneran. Los descartados en Studio no se vuelven a generar.

Para el catálogo existente, aplica la migración y simula el plan. `--dry-run` solo consulta la base; no ejecuta FFmpeg ni escribe archivos.

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py generar_portadas_categorias --dry-run
```

Revisa la salida y aplica. `--video ID` y `--limite N` acotan el lote. Una segunda ejecución debe informar cero fotogramas por extraer.

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py generar_portadas_categorias --aplicar
```

El listado de categorías de Studio avisa cuántas categorías tienen fotogramas por verificar y cuántas tienen videos públicos pero ningún fotograma; cada aviso filtra el listado. La columna *Portada* muestra el estado de cada una.

En Studio, la edición de cada categoría permite:

- aprobar, descartar o restaurar cada portada, o aprobar de una vez las que están por verificar;
- elegir un fotograma por video y minuto (por ejemplo, `12:34`) o la miniatura de un video, con vista previa antes de guardar;
- partir de los *momentos sugeridos*: los marcadores de los videos de la categoría, primero los que coinciden con ella;
- escribir los títulos de marcadores asociados, como `Missionary, Doggystyle` para *Hardcore*, o agregar con un clic los *marcadores parecidos* que propone.

La migración `app.0023_portadas_miniatura_y_verificacion` marca como aprobadas las portadas elegidas antes en Studio. Los fotogramas automáticos existentes quedan por verificar.

## Espacios publicitarios

Las zonas públicas de ExoClick están definidas en `project/ad_zones.py` y se usan por defecto. Para sustituir la configuración de banners y native del catálogo o de Play, define `SOPLAX_HOME_ADS` o `SOPLAX_PLAY_ADS` con un objeto JSON por posición y dispositivo, con los campos `enabled`, `format` y `url`. Una variable con `{}` desactiva esos anuncios de la página; el video pre-roll tiene una opción independiente.

`SOPLAX_ADS_ENABLED` es el interruptor general: `0` omite toda la publicidad y sus documentos VAST, incluidos banners, native, pre-roll, pausa y popunder. Por defecto vale `1` en producción y `0` en desarrollo. Encenderlo no modifica las opciones específicas ni las exclusiones existentes.

`SOPLAX_SFW_ENABLED=1` (predeterminado) habilita la protección visual automática para administradores activos y para cualquier visitante en desarrollo local. El botón SFW guarda una preferencia funcional por navegador durante un año; no cambia datos ni archivos originales. SFW activo difumina imágenes de contenido y bloquea reproducción, previews, enlaces a originales y publicidad, incluso con `SOPLAX_ADS_ENABLED=1`. `SOPLAX_SFW_ENABLED=0` deshabilita la función y el botón. Los visitantes normales de producción conservan la experiencia pública habitual. Consulta la tabla completa de switches y sus valores iniciales en [README.md](README.md#modo-sfw-y-switches-de-entorno).

No hay migraciones nuevas para esta funcionalidad. Tras integrar el código, el usuario revisa primero el plan de reconstrucción de la imagen y recreación del servicio en la VPS:

```sh
docker compose --env-file .env.production --dry-run up -d --build web
```

Comparte la salida para revisarla antes de aplicar. Si usas otro archivo de entorno, conserva la ruta y `SOPLAX_ENV_FILE` de tu despliegue. Para cambios posteriores solo de variables, también se debe recrear `web`; un simple reinicio no vuelve a cargar el archivo de entorno.

| Clave | Dispositivo | Formato | Zone ID existente | Ubicación |
| --- | --- | --- | --- | --- |
| `HOME_TOP_BANNER` | `desktop` | `728x90` | `6112656` | Debajo del destacado y encima del catálogo |
| `HOME_TOP_BANNER` | `mobile` | `300x250` | `6112658` | Debajo del destacado y encima del catálogo |
| `HOME_FEED_AD` | `desktop` | `native` (1×1, imagen 16:9) | `6116096` | Entre tarjetas del catálogo |
| `HOME_FEED_AD` | `mobile` | `300x250` | `6112662` | Entre tarjetas del catálogo |
| `HOME_SIDE_LEFT` | `desktop` | `160x600` | `6131218` | Lateral izquierdo de Explore, Populares y Recientes (desde 105 rem) |
| `HOME_SIDE_RIGHT` | `desktop` | `160x600` | `6131228` | Lateral derecho de Explore, Populares y Recientes (desde 105 rem) |
| `PLAY_TOP_BANNER` | `desktop` | `728x90` o `970x90` | `6112582` | Debajo de la cabecera |
| `PLAY_TOP_BANNER` | `mobile` | `300x100` | `6116114` | Debajo de la cabecera |
| `PLAY_SIDEBAR_AD_1` | `desktop` | `300x500`, `300x250` o `300x600` | `6112600` | A la derecha del reproductor |
| `PLAY_SIDEBAR_AD_1` | `mobile` | `300x250` | `6112606` | Entre videos recomendados |
| `PLAY_BOTTOM_AD_1` | `desktop` | `300x250` | `6112602` | Debajo de los recomendados |
| `PLAY_BOTTOM_AD_1` | `mobile` | `300x250` | `6112604` | Debajo de los recomendados |
| `PLAY_BOTTOM_AD_2` | `desktop` | `300x250` | `6116104` | Segundo rectángulo inferior |
| `PLAY_BOTTOM_AD_3` | `desktop` | `300x250` | `6116106` | Tercer rectángulo inferior |

Usa `enabled: false` para desactivar una variante. La zona native de Home sustituye al banner de escritorio `6112660`. Configura en ExoClick el widget 1×1, imagen 16:9 y pega el contenido de `static/css/providers/exoclick-native.css` en Custom CSS. Ese estilo reserva 76 px para título y marca, en correspondencia con el cargador local. El native de Play sigue pendiente de una zona propia.

Home muestra el banner superior y un banner entre tarjetas después del sexto video de cada página. En Play los recomendados siguen al reproductor y sus datos. Después aparecen tres rectángulos inferiores en fila en escritorio (desde 70 rem), o un inferior en móvil, y la descripción. Play conserva el superior y el lateral de escritorio, añade un superior 300×100 en móvil y un banner después del tercer recomendado en móvil. El superior móvil se oculta por debajo de 332 px de pantalla para respetar los márgenes y el tamaño del creativo. Se omite el banner entre tarjetas cuando la lista tiene menos elementos que el punto de inserción. La búsqueda interna omite la publicidad. Los laterales `HOME_SIDE_LEFT` y `HOME_SIDE_RIGHT` usan la configuración de `SOPLAX_HOME_ADS`: en Home empiezan en Explore, después del destacado, y en Populares y Recientes acompañan al listado. Quedan fijos bajo la cabecera al desplazarse y solo aparecen desde 105 rem (1680 px) de pantalla, donde caben fuera del contenedor; por debajo no se cargan. Si producción define `SOPLAX_HOME_ADS`, agrega ahí las dos claves para activarlos.

El Video Slider de ExoClick (zona `6131258`, `SOPLAX_VIDEO_SLIDER_ZONE_ID`; `0` lo apaga) solo se entrega con `ad-provider.js`. SoplaX nunca ejecuta ese script en sus páginas: `/ads/slider/` lo carga en un documento propio, con su política de seguridad, que la página inserta en un iframe con `sandbox` sin `allow-same-origin` ni navegación del documento superior, de modo que no puede leer SoplaX, sus cookies o su almacenamiento, ni redirigir la página. El iframe queda invisible y sin capturar clics hasta que aparece el creativo, se ajusta a su tamaño y añade un botón propio para cerrar; se retira si en 20 s no llega nada o cuando ExoClick lo cierra. Aparece en Home, Populares y Recientes, solo en escritorio (desde 70 rem), 4 s después de la verificación de edad, una vez cada 30 minutos por navegador, nunca en búsqueda, en Play ni con SFW. Al no tener almacenamiento propio dentro del iframe, el script de ExoClick podría no servir anuncios: si en producción no aparece, apágalo con `SOPLAX_VIDEO_SLIDER_ZONE_ID=0` y recrea `web`.

Cada iframe se crea al acercarse a la vista, una vez aceptado el aviso de edad y si hay espacio para sus dimensiones. El creativo debe admitir un iframe con sandbox. La política de seguridad autoriza los orígenes de las variantes seleccionadas para la página.

### Video pre-roll

La zona VAST 3.0 `6116126` está definida en `project/ad_zones.py`. `SOPLAX_PREROLL_VAST_URL` permite sustituir su URL; un valor vacío desactiva el pre-roll. No requiere subir el `.env` local. El modo `SOPLAX_PLAY_AD_PREVIEW=1` también lo desactiva.

Se solicita al pulsar Play, después del aviso de edad y del acceso al sitio. El reproductor conserva su video y controles; un documento local separado reproduce únicamente medios compatibles, resuelve hasta tres wrappers y registra impresión, progreso, omisión y finalización con VAST Client JS 6.5.0 (MIT, alojado localmente). No ejecuta VPAID ni scripts de anunciantes. Solo ese documento permite conexiones, medios y píxeles HTTPS de los anunciantes; la política de la página de contenido sigue restringida.

El botón de omitir respeta el `skipoffset` entregado por el anuncio (configurar 5 s en ExoClick). El límite local es un anuncio cada 15 minutos por navegador, registrado al empezar realmente la reproducción y compartido entre pestañas mediante almacenamiento local cuando está disponible. Una página intenta servirlo solo una vez. Una respuesta vacía, un error o más de 8 s hasta comenzar liberan el video; durante la reproducción, una espera de medios de 6 s también lo libera. Si el navegador móvil exige un gesto adicional, muestra «Reproducir anuncio»; al terminar puede requerir otro toque para iniciar el contenido.

El pre-roll comparte los estilos de los controles con el reproductor normal y conserva la identificación «Publicidad». La imagen y el enlace «Ver anunciante» abren el destino del anunciante en otra pestaña y registran el clic VAST. Pausa, reproducción, sonido, volumen, pantalla completa y omitir mantienen su función. La barra del anuncio muestra el progreso y no permite adelantarlo.

Con `DJANGO_ENV=development` y `SOPLAX_PLAY_AD_PREVIEW=1`, Play muestra variantes de prueba. En el catálogo, las zonas con URL válida cargan su iframe y las zonas pendientes muestran vistas de prueba. Para validar la carga sin producir impresiones en ExoClick, configura URLs de prueba en un entorno local aislado.

### Popunder de escritorio

La zona `6116456` se activa en las miniaturas del catálogo, la imagen del video destacado y su botón «Reproducir», después de aceptar el aviso de edad, con un máximo compartido de un anuncio cada 30 minutos. Los títulos del catálogo, la búsqueda, los recomendados de Play, los formularios y los controles del reproductor quedan excluidos. Solo se inicializa en escritorio con puntero preciso; móvil y usuarios staff quedan excluidos. Se identifica su comportamiento junto al destacado y al catálogo antes de activar los enlaces.

`SOPLAX_POPUNDER_ENABLED=0` lo desactiva. En desarrollo, `SOPLAX_POPUNDER_PREVIEW` sigue por defecto el modo de vista previa de Play, pero puede configurarse por separado. Para probar el popunder en local, usa `SOPLAX_ADS_ENABLED=1`, `SOPLAX_POPUNDER_ENABLED=1` y `SOPLAX_POPUNDER_PREVIEW=0`, sin cambiar `SOPLAX_PLAY_AD_PREVIEW`. Reinicia Django o recrea el contenedor local para recoger las variables, desactiva SFW con el botón y prueba el catálogo sin sesión de administrador. La zona está en el código; no requiere subir el `.env` local. Docker local deja la publicidad apagada por defecto y permite controlarla mediante `.env.docker.local`.

El adaptador local de PopMagic v21 conserva la comprobación de tráfico y las integraciones TCF/AGEGO si están presentes. El cargador usa `cookieconsent: false`: no genera un permiso publicitario afirmativo a partir de la elección de Analytics. El límite de frecuencia se controla localmente. El módulo usa `soplax-popunder-trigger` y un único `window.open` nativo: abre el video solicitado en una pestaña nueva y navega la pestaña anterior al anuncio. Si el navegador rechaza la apertura, el enlace sigue su navegación normal y no registra una apertura. No usa Force Pop-Up, Fallback, clics sintéticos ni cambios de foco. El navegador decide qué pestaña recibe el foco.

No se ejecutan scripts remotos ni inline: únicamente el Home con popunder habilita la conexión HTTPS a `s.pemsrv.com`. El almacenamiento local comparte el límite del popunder entre páginas. Si no está disponible, se mantiene un límite en memoria durante esa página. Se respetan también las cookies de frecuencia anteriores mientras existan.

## Comprobación de bloqueadores y DevTools

Las protecciones públicas se activan por defecto en producción y se desactivan por defecto en desarrollo. Se pueden configurar por separado en el archivo de entorno:

```dotenv
SOPLAX_ACCESS_GATE_ENABLED=1
SOPLAX_DEVTOOLS_GUARD_ENABLED=1
```

Usa `0` en cualquiera de ellas para desactivar esa protección. No hay nuevas migraciones ni comandos que modifiquen el catálogo para esta funcionalidad. Para publicar el código y los estáticos nuevos desde la VPS:

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production up -d --no-build --wait web worker preview_worker
```

Django entrega el catálogo y las páginas de video completos desde la primera respuesta HTTP, sin depender de JavaScript, cookies ni del resultado del Anti-AdBlock. Las plantillas renderizan títulos, miniaturas, descripciones, enlaces, categorías, etiquetas y metadatos. El modal existente permanece cerrado durante el renderizado inicial. Se retiraron la pantalla de catálogo simulado, el endpoint de concesión de acceso y su cookie; las cookies antiguas no condicionan el HTML.

La detección comienza de forma asíncrona después del primer renderizado. Usa tres estados, expuestos en `data-access-state`: `pending` (pendiente o indeterminado), `detected` y `not-detected`. Solo `detected` bloquea la interacción mediante el modal. Comprueba varios señuelos por clase, identificador y tipo de elemento, frente a un control neutro, y los iframes publicitarios reales. Confirma el mismo elemento oculto en dos muestras separadas antes de bloquear. Los iframes solo cuentan si su contenedor sigue visible y conserva dimensiones; no cuentan las variantes ocultas por el diseño responsive ni la ausencia de anuncios.

Si el control también queda oculto, hay un error, falta conexión o el script local `static/ads/advertisement.js` agota su timeout, el resultado es indeterminado y se permite navegar. Un error del script se reintenta una vez; ni el error repetido ni el timeout confirman AdBlock. Hay dos revisiones adicionales al segundo y a los tres segundos de entrar, además de las revisiones cada minuto y al volver a una pestaña. Un observador de las zonas publicitarias adelanta la revisión cuando se agregan iframes o cambian sus estilos, sin sondeos a Django ni consultas a la base de datos.

Para cubrir bloqueadores que solo cancelan solicitudes, el usuario autorizó una comprobación de red reforzada. Tras superar el script local, se comprueban `https://a.magsrv.com/` y `https://ads.trafficjunky.net/`. Si ambos fallan, se exige que respondan un control local y dos controles externos (`https://www.gstatic.com/generate_204` y `https://cdnjs.cloudflare.com/`), y se repite toda la comparación. Solo dos fallos publicitarios en ambas rondas, con todos los controles correctos en ambas, se clasifican como bloqueo selectivo. Un proveedor aislado, un control fallido, una restricción CSP, un timeout de 3,5 segundos o la falta de conexión dejan el estado indeterminado. Una respuesta HTTP, aunque sea opaca, vacía o de error, demuestra accesibilidad y no cuenta como bloqueo.

Las comprobaciones externas usan HEAD sin credenciales, cookies, referencia, scripts externos ni identificadores de zona; no solicitan creativos ni producen impresiones publicitarias. La CSP permite conectar únicamente a los cuatro orígenes necesarios y solo en páginas con Anti-AdBlock activo. Es una heurística: una caída selectiva simultánea de ambos proveedores puede producir un falso positivo aunque los controles respondan. Este riesgo fue aceptado por el usuario para priorizar el bloqueo de navegadores como Opera. Se validó con su bloqueador integrado y se mantiene el reintento manual sin recargar la página.

Al detectar un bloqueador se pausa el contenido multimedia y se impide reanudarlo detrás del modal. No se ocultan ni eliminan elementos del catálogo, iframes, URLs publicitarias, miniaturas ni fuentes del reproductor. El botón «Ya permití los anuncios» repite la comprobación y cierra el modal en cuanto el resultado deja de ser positivo, sin recargas ni redirecciones. Si la verificación de edad seguía pendiente, permanece debajo del modal y vuelve a estar disponible al cerrarlo. Se conservan las zonas publicitarias y los controles legales.

La administración, el inicio de sesión, la recuperación de cuentas, `healthz`, robots y los sitemaps siguen disponibles. Los usuarios activos con acceso staff pueden depurar las páginas públicas sin estas restricciones. Para probar el comportamiento de visitantes, usa una ventana privada sin iniciar sesión como staff.

La disuasión de DevTools se aplica a las páginas de reproducción. Compara el coste de mostrar una tabla en la consola con el de registrar el mismo objeto para detectar también inspectores desacoplados; requiere dos resultados consecutivos y conserva el tamaño del panel como señal complementaria. Mantiene el MP4 sin cargar mientras confirma una señal inicial y, al detectar DevTools, detiene el video y redirige al inicio. La comprobación de consola se limita a una cada 1,5 segundos en pestañas visibles y reutiliza sus datos. No usa instrucciones `debugger`, bloqueos de teclado, limpieza de consola ni paquetes adicionales; la adaptación de `devtools-detector` conserva su licencia MIT en `static/licenses/devtools-detector.txt`. Los navegadores no ofrecen una API fiable para saber si DevTools está abierto: las mediciones dependen del navegador y de la configuración de la consola, pueden fallar o causar falsos positivos, y no protegen las URL de los medios. Valida tanto la reproducción con el inspector cerrado como la redirección con él abierto. Si causa falsos positivos, desactiva solo `SOPLAX_DEVTOOLS_GUARD_ENABLED`.

Estas medidas son disuasorias y el cliente puede eludirlas. Algunos filtros selectivos pueden permitir las pruebas y seguir bloqueando creativos concretos. Los errores de red por sí solos no permiten confirmar esos filtros. Los medios ya descargados y las URLs firmadas que sigan vigentes no se revocan con JavaScript. Conserva el bloqueo de acceso público del bucket y las URLs de lectura firmadas de S3. CloudFront privado y sus URLs o cookies firmadas pueden añadirse cuando el servicio esté disponible, pero tampoco impiden copiar un video que ya se puede reproducir.

El HTML inicial conserva todo el contenido indexable, no solo título, descripción y canonical; las páginas públicas no se marcan como `noindex` salvo la búsqueda interna. No hay excepciones basadas en User-Agent. Tras desplegar, revisa una URL con la inspección de Google Search Console para comprobar el rastreo y renderizado reales.

## Información durante la carga de videos

Studio y Django Admin muestran una notificación en la esquina superior derecha al seleccionar archivos o enviar el formulario. Su resumen conserva el progreso visible; al pulsarla se despliegan nombres y tamaños, bytes enviados y pendientes, velocidad en KB/s o MB/s, tiempo transcurrido y estimación del tiempo restante de transferencia. Puede minimizarse durante el envío sin interrumpirlo. Los errores abren los detalles automáticamente y conservan los archivos seleccionados. Los valores incluyen los archivos y los datos del formulario multipart.

El porcentaje mide la transferencia del navegador al servidor web. Al terminar muestra «Envío 100 %» y cambia al estado de validación y guardado; el video solo se confirma como guardado cuando Django responde con éxito. La escritura posterior a S3 y el procesamiento no tienen un porcentaje medido. Con un proxy que almacene temporalmente el cuerpo de la petición, el 100 % puede indicar que el proxy ya lo recibió mientras Django todavía lo está procesando.

Durante la carga se evita el doble envío y se avisa al intentar abandonar la página. Los errores de validación permiten corregir el formulario conservando los archivos elegidos. Una pérdida de conexión muestra que el resultado no está confirmado y pide comprobar la biblioteca antes de reintentar; no hay reintentos automáticos que puedan publicar duplicados. Cerrar la pestaña no garantiza cancelar una operación que el servidor ya recibió.

Para validar cambios localmente, usa SQLite aislada y S3 deshabilitado. Las pruebas frontend utilizan el módulo de pruebas incluido en Node, sin dependencias nuevas:

```powershell
$env:DJANGO_ENV = 'development'
$env:DJANGO_USE_S3 = '0'
$env:DJANGO_SQLITE_PATH = ':memory:'
.\venv\Scripts\python.exe manage.py test --noinput
node --test app/tests/test_video_upload_frontend.cjs app/tests/test_access_gate_frontend.cjs
```

La prueba manual de una carga completa requiere FFmpeg/ffprobe; la imagen Docker ya los incluye. Mantén las pruebas de archivos y los datos sintéticos en un entorno separado de la base local y del bucket de producción.

## Medición de reproducciones

Una reproducción válida se registra al alcanzar cinco segundos de reproducción efectiva del video principal. Para clips de menos de cinco segundos se exige llegar al final y reproducir al menos el 90 % del contenido. Los anuncios y las vistas previas de tarjetas quedan fuera de la medición.

La migración `app.0011_reproducciones_validas` conserva `Videos.visitas` como aperturas históricas. El catálogo muestra los nuevos totales y Studio muestra el histórico, la fecha del primer registro y el ranking de los últimos 30 días UTC. El orden de los recomendados usa todavía el histórico como señal de popularidad.

Con la instancia PostgreSQL de SoplaX ya en marcha, aplica este orden en la VPS.

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production run --rm web python manage.py migrate --plan
docker compose --env-file .env.production run --rm web python manage.py migrate
docker compose --env-file .env.production up -d --no-build --wait web worker preview_worker
docker compose --env-file .env.production exec -T web python manage.py limpiar_intentos_reproduccion --dry-run
```

Después del despliegue, abre un video sin reproducir y actualiza la ficha para comprobar el total. Reproduce el contenido durante al menos cinco segundos y vuelve a actualizar. Studio debe reflejar el incremento de la reproducción válida.

Revisa la salida de la simulación antes de programar la limpieza diaria en la VPS. Ejecuta el comando con `--aplicar` desde el directorio de despliegue. Solo elimina comprobantes vencidos y conserva los totales diarios.

```sh
docker compose --env-file .env.production exec -T web python manage.py limpiar_intentos_reproduccion --aplicar
```

### Clics y panel de rendimiento

`Videos.visitas` vuelve a funcionar como contador de **clics**. Suma uno cada vez que alguien abre la ficha de un video en un navegador, después de aceptar la verificación de edad. El reproductor lo envía una sola vez por apertura, con el mismo token firmado y el mismo límite de peticiones que la reproducción. Su comprobante se guarda en `IntentoReproduccion` y `limpiar_intentos_reproduccion` lo elimina al vencer. Las peticiones de bots sin JavaScript, la precarga y el modo SFW del equipo no cuentan.

Cada clic también se suma al día en `ReproduccionesDiarias.aperturas` (migración `app.0024_clics_diarios`, que solo agrega la columna con valor 0). Los clics por día empiezan a registrarse con el despliegue; los días anteriores aparecen como «sin datos», no como cero.

Studio › **Rendimiento** (`/admin/rendimiento/`) muestra:

- las reproducciones válidas de 7, 30 o 90 días UTC y su variación frente al período anterior;
- las de hoy, la media diaria y los videos con reproducciones;
- el total histórico, los clics y la tasa de clics que terminan en reproducción válida;
- una gráfica diaria con las reproducciones válidas en barras y los clics en línea, con un tooltip por día y su tabla de datos;
- todos los videos publicados, con búsqueda, orden y paginación.

Cada video tiene su propia página con:

- su puesto en el período y su porcentaje del total;
- la comparación con la media del catálogo;
- el mejor día y el récord;
- los días con reproducciones;
- las medias, los clics y su gráfica diaria.

Mientras estuvo congelado, el contador quedó por debajo de las reproducciones válidas. Toda reproducción válida implica al menos una apertura, así que `reconstruir_clics` le suma a cada video las reproducciones válidas registradas. No requiere migración. Ejecútalo justo después de desplegar el contador, en el mismo directorio de despliegue. Primero la simulación, que muestra video por video el valor actual, el nuevo y la diferencia:

```sh
docker compose --env-file .env.production exec -T web python manage.py reconstruir_clics --dry-run
```

Revisa la salida y aplica:

```sh
docker compose --env-file .env.production exec -T web python manage.py reconstruir_clics --aplicar
```

El comando se aplica una sola vez: deja un comprobante permanente y rechaza una segunda ejecución con `--aplicar`. Las reproducciones del día del despliegue que ya tengan su clic quedan contadas dos veces; es un margen mínimo.

## Indexación de páginas de video

La raíz redirige con `301` a `/en/`. Las fichas de video usan rutas como `/en/watch/titulo-del-video-5/` y `/es/watch/titulo-del-video-5/`. Las antiguas fichas `/videos/`, los enlaces `/play/<id>/` y las variantes sin prefijo de idioma o con títulos anteriores redirigen con `301` a la ficha canónica. Los enlaces canónicos, las alternativas `hreflang`, el índice `/sitemap.xml` y su referencia en `/robots.txt` usan el origen de `DJANGO_PUBLIC_BASE_URL`.

El catálogo sirve hasta 24 videos por página. Cada idioma usa su propia canónica, por ejemplo `/en/` y `/en/?page=2`. Los resultados de búsqueda interna llevan `noindex`. El sitemap incluye ambas versiones del catálogo y de las fichas.

Tras desplegar, abre `/robots.txt` y `/sitemap.xml` desde el dominio público. Envía el índice en Google Search Console e inspecciona una URL anterior y su destino canónico. El sitemap lista las páginas de reproducción y se actualiza con el catálogo.

## Base de datos con contenido

Para pasar de MySQL a PostgreSQL, exporta los datos desde una copia de MySQL e impórtalos a una base PostgreSQL separada con el esquema de Django ya migrado. Valida la transferencia en pruebas antes del corte.

Si otro proceso está poblando la base, espera a que finalice y restaura una copia en un entorno de pruebas. Revisa `showmigrations` y `migrate --plan` contra esa copia. Compara las columnas, índices y relaciones de las tablas de SoplaX con la migración `0001_initial`, así como su historial en `django_migrations`. Usa `migrate --fake-initial` únicamente si la migración inicial no figura como aplicada y el esquema completo y las dependencias coinciden. Ante un historial incompatible, importa el contenido a un esquema nuevo ya migrado. Conserva los identificadores y hashes de usuarios, permisos y rutas de los objetos de S3.

Durante el corte, detén escrituras y toma una copia antes de migrar. La migración de correo se detiene ante duplicados. Resuélvelos en la copia identificando al titular de cada dirección. La migración elimina las contraseñas temporales y respeta el estado activo o suspendido de cada usuario.

## Proxy HTTPS

Compose publica el puerto en `127.0.0.1:8080`. Usa `DJANGO_TRUST_PROXY=1` cuando el acceso a Gunicorn esté limitado al proxy y este establezca las cabeceras. En el bloque HTTPS de Nginx, el ejemplo limita el cuerpo de las rutas públicas a 3 MiB. Sustituye `10.8.0.0/24` por la red de administración o aplica un control de acceso equivalente antes de admitir cargas grandes.

```nginx
proxy_set_header Host $host;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Real-IP $remote_addr;

location ^~ /admin/ {
    allow 10.8.0.0/24;
    deny all;
    client_max_body_size 1g;
    proxy_read_timeout 300s;
    proxy_pass http://127.0.0.1:8080;
}

location ^~ /api/v1/ {
    allow 10.8.0.0/24;
    deny all;
    client_max_body_size 1g;
    proxy_read_timeout 300s;
    proxy_pass http://127.0.0.1:8080;
}

location / {
    client_max_body_size 3m;
    proxy_pass http://127.0.0.1:8080;
}
```

Si cambias `SOPLAX_WEB_PORT`, usa el mismo puerto en `proxy_pass`. La ruta `/healthz/` comprueba que Django puede consultar PostgreSQL.

Si usas Cloudflare, configura [TLS Full (strict)](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict/) y [restringe el origen](https://developers.cloudflare.com/fundamentals/security/protect-your-origin-server/) con el firewall y la autenticación del proxy. Restaura la IP del visitante en Nginx únicamente para conexiones de una red confiable de Cloudflare. Añade [límites WAF](https://developers.cloudflare.com/waf/rate-limiting-rules/) en las rutas de cuentas y administración según el plan de la zona. [Habilita caché solo para estáticos](https://developers.cloudflare.com/cache/troubleshooting/dynamic-content-and-login-issues/). Las [cargas grandes](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413/) pueden requerir un canal de administración a S3 separado del tráfico de Cloudflare.

## Cloudflare Web Analytics

Cloudflare inyecta en el borde su baliza de Web Analytics (configuración
automática del sitio en el panel). Mide visitas de navegadores que ejecutan
JavaScript, sin cookies, así que no depende del consentimiento de analítica. La
política CSP de todas las páginas HTML autoriza `https://static.cloudflareinsights.com`
en `script-src` y `https://cloudflareinsights.com` en `connect-src`; sin esos
permisos el navegador bloquea la baliza y el panel queda en cero. Los documentos
de anuncios (`preroll_ad`, `pause_ad`) no la autorizan.

## Google Analytics con Tag Manager

El catálogo y las páginas canónicas de video cargan el contenedor `GTM-MQN22C98`
solo después de aceptar la categoría Analítica. La función está habilitada por
defecto en producción y deshabilitada en desarrollo. Las
visitas del personal, las cuentas, la recuperación de contraseñas, Studio y Django
Admin no cargan la etiqueta. Para desactivarla, define
`SOPLAX_GOOGLE_TAG_MANAGER_ENABLED=0` en el archivo de entorno y recrea `web`.
Para una comprobación local puntual, usa `SOPLAX_GOOGLE_TAG_MANAGER_ENABLED=1`;
esas visitas pueden llegar a la propiedad real.

La inicialización de `dataLayer` se sirve desde un archivo estático antes de cargar
el contenedor asíncrono. La política CSP autoriza los destinos de Google Analytics
sin funciones publicitarias y conserva la restricción de scripts inline y `eval`.
Otras etiquetas añadidas al contenedor pueden requerir revisar esa política y
sus permisos de consentimiento. El contenedor se reserva para analítica;
la publicidad de ExoClick no concede permisos de publicidad a Google.

## Consentimiento de cookies y privacidad

El aviso aparece después de la confirmación de mayoría de edad. Ofrece
«Aceptar solo necesarias», «Aceptar todas» y una configuración para Google Analytics.
La analítica está denegada por defecto; las cookies ausentes, malformadas,
caducadas o de otra versión no la autorizan. La versión `v2` de la preferencia
solo guarda analítica; una preferencia anterior vuelve a mostrar el aviso.
La elección se conserva durante 180 días en `soplax_consent`, con `Path=/`,
`SameSite=Lax` y `Secure` en HTTPS. Es una preferencia del navegador, no un
permiso de acceso ni un historial de autorizaciones guardado en la base de datos.

Se usa Consent Mode básico: sin permiso de analítica no se descarga el
contenedor de Google ni se envían pings de medición. Tras aceptarlo se autoriza
solo `analytics_storage`; los permisos publicitarios de Google permanecen
denegados. La medición mejorada sigue siendo una opción del flujo de GA4 y no
se cambia desde este código.

Los anuncios se cargan independientemente de esta elección: banners, popunder,
pre-roll y anuncios de pausa mantienen sus ajustes, formatos, límites de frecuencia
y condiciones de dispositivo, ruta y edad. Los documentos publicitarios directos
no requieren la cookie de analítica. Las comprobaciones del bloqueador y de
DevTools mantienen su configuración independiente. No hay un interruptor
publicitario en el panel. «Aceptar solo necesarias» mantiene Analytics apagado;
no bloquea los anuncios ni controla las cookies de los proveedores publicitarios.
El cargador del popunder no comunica consentimiento publicitario afirmativo a
partir de esta elección (`cookieconsent: false`); el control local de frecuencia
sigue siendo independiente. Esto no garantiza un modo sin cookies para todos
los formatos de terceros.

Al guardar se recarga la página para sincronizar el HTML y la CSP con la elección.
La retirada desactiva GA y elimina las cookies analíticas propias gestionables.
Los anuncios y sus controles de frecuencia se conservan. Las otras
pestañas se sincronizan mediante un evento de almacenamiento y se comprueba
la elección al recuperar foco y al restaurar una página. Las cookies de dominios
de terceros solo pueden eliminarse desde el navegador o por su proveedor.

La política está en `/en/privacy/` y `/es/privacidad/`, accesible sin confirmar edad, con contacto
`contact@soplax.com`. Se puede cambiar mediante `SOPLAX_PRIVACY_CONTACT_EMAIL`.
El texto describe el funcionamiento implementado; los datos legales del
responsable y los plazos operativos de conservación deben completarse conforme
a la identidad y configuración real del sitio. Este desarrollo no genera una
cadena IAB TCF ni sustituye una CMP certificada si un proveedor la exige.

La publicidad restaurada usa las zonas existentes; este cambio no implementa
el modo limitado de ExoClick ni certifica el consentimiento de sus proveedores.
Referencias para una futura integración: [anuncios limitados](https://www.exoclick.com/tcf/)
y [TCF de ExoClick](https://docs.exoclick.com/exoclick-docs/iab-tcf).

Para verificar el despliegue en una sesión sin preferencias:

- Antes de elegir y después de «Aceptar solo necesarias», comprobar anuncios
  configurados y ausencia de solicitudes a Google Analytics y Tag Manager.
- Permitir Analítica debe cargar una sola vez el contenedor y enviar eventos
  al flujo `G-RYM2H98KM0`, manteniendo los anuncios.
- Desde el pie de página, retirar analítica debe limpiar sus cookies propias,
  recargar las otras pestañas abiertas y detener Google, manteniendo los anuncios
  y sus límites de frecuencia.
- Verificar teclado, escritorio, móvil, acceso al texto de privacidad y la opción
  de preferencias dentro del panel del bloqueador.

Consulta la documentación de [Consent Mode básico](https://developers.google.com/tag-platform/security/concepts/consent-mode).

La instalación del contenedor no confirma por sí sola la recepción de visitas.
Comprueba en Google Tag Manager que la etiqueta de Google esté vinculada a la
propiedad de GA4 y publicada. Tras desplegar la imagen, verifica el sitio con
Tag Assistant y el informe de tiempo real de Analytics. Consulta las guías de
[instalación](https://support.google.com/tagmanager/answer/14847097?hl=es) y
[configuración de la etiqueta de Google](https://support.google.com/tagmanager/answer/14842872?hl=es).
Este cambio no requiere migraciones ni importaciones de datos.

Con esta versión del código disponible en la VPS, revisa primero el plan de
reconstrucción de la imagen y recreación de `web`:

```sh
docker compose --env-file .env.production --dry-run up -d --build --no-deps --wait web
```

Comparte la salida del dry run para revisar el plan antes de ejecutar la
aplicación. Los servicios de base de datos y los trabajadores no necesitan
recrearse para este cambio. Consulta el [modo dry run de Docker Compose](https://docs.docker.com/reference/cli/docker/compose/#use-dry-run-mode-to-test-your-command).

## Verificación y mantenimiento

Ejecuta `python manage.py check --deploy` con la configuración de producción. Activa HSTS para subdominios cuando todos sirvan HTTPS. El aviso sobre preload es esperado si el dominio aún no adopta esa política.

En pruebas, confirma que el navegador recibe cookies `Secure`, que el trabajador entrega enlaces cuando corresponde, que una cuenta de personal solo accede a los módulos asignados y que S3 permite reproducir un video con su URL firmada. Supervisa los códigos 429 y 503 y los fallos de correo. Configura los registros del proxy y de Gunicorn para omitir los tokens de confirmación y recuperación.

Programa `python manage.py clear_expired_registrations` y `python manage.py clearsessions` a diario en el contenedor web.
