# Vistas previas de las miniaturas

Al dejar el cursor un segundo sobre la miniatura de un video, en el inicio o en las recomendaciones de Play, se reproduce un preview corto: unos 10 s, en bucle y sin sonido. Abajo aparece una barra violeta de progreso y la duración sigue visible. Al quitar el cursor vuelve la miniatura.

En pantallas táctiles, arrastrar el dedo al menos 10 píxeles sobre la miniatura inicia el mismo preview, sin esperar un segundo. Funciona tanto horizontal como verticalmente: el arrastre vertical también desplaza la página con normalidad. Al levantar el dedo sigue reproduciéndose hasta que la miniatura sale completamente de pantalla, se inicia otro preview o se oculta la página. Solo se reproduce uno a la vez.

Un toque normal abre el video. El arrastre no abre el enlace por accidente; un nuevo toque deliberado sí lo abre. El gesto también funciona en el destacado del inicio y en las recomendaciones de Play. No se adelanta ni retrocede el preview al arrastrar.

Con «Reducir movimiento», Ahorro de datos o el acceso bloqueado no se activa el preview. Si el navegador rechaza la reproducción o falla el archivo, se conserva la miniatura y el enlace sigue funcionando.

## De dónde sale el preview

El preview es un **archivo propio guardado en S3**, generado una sola vez a partir del video original.

1. **Al generarlo.** FFmpeg lee el MP4 original en S3 mediante una URL firmada. No lo descarga completo: solo pide los rangos de bytes de cinco fragmentos de 2 s, tomados del 10 %, 30 %, 50 %, 70 % y 90 % del video. Los videos de menos de 12 s usan un único fragmento de hasta 10 s.
   Si el MP4 original tiene huecos (tramos perdidos en la descarga, donde un fotograma dura varios segundos), el fragmento se mueve al punto más cercano fuera del hueco. Los huecos se leen del índice del MP4 (`moov`), sin descargar el video. Lo mismo pasa con los **saltos** guardados en `Videos.saltos` (ver [Convertir huecos en saltos](#convertir-huecos-en-saltos)): ningún fragmento cruza un salto, para que el preview no muestre el corte.
2. **Lo que produce.** Un MP4 nuevo a 360p, sin audio y con `faststart`, de unos 200–900 KB. Se guarda en `upload/previews/<id>.mp4` y su ruta queda en el campo `Videos.preview`.
3. **Al hacer hover.** El navegador descarga solo ese MP4 pequeño, con una URL firmada igual que las miniaturas. El video original no se toca.

En espacio son unos 0,5 MB por video: 1.000 videos ocupan unos 500 MB más en S3.

## Cuándo se genera

| Caso | Qué pasa |
|---|---|
| Video nuevo (panel o Django Admin) | Se encola automáticamente en la cola `video_previews` y lo procesa el servicio `worker`. |
| Se reemplaza el MP4 | Se retira el preview anterior y se encola uno nuevo. Mientras se genera, la tarjeta muestra solo la miniatura. |
| Se editan otros datos (título, categorías…) | El preview se conserva. |
| Se borra el video | Su preview se borra con el resto de archivos. |
| Videos que ya estaban en el catálogo | **No se generan solos.** Hay que ejecutar `generar_previews_videos` (ver abajo). |

El servicio `worker` atiende primero `account_mail` y después `video_previews`, y ejecuta FFmpeg en un solo hilo con prioridad mínima (`nice` e `ionice`) para cuidar la VPS de 1 núcleo y 1 GB.

## Antes de desplegar: permisos de S3

Si el usuario o rol de AWS de SoplaX tiene permisos limitados por carpeta (por ejemplo, solo `upload/videos/*` y `upload/Miniaturas/*`), añade sobre `upload/previews/*`:

- `s3:PutObject`
- `s3:GetObject`
- `s3:DeleteObject`

Sin esos permisos, la generación falla al guardar. Si el permiso ya cubre todo el bucket, no hay que cambiar nada.

## Despliegue en la VPS

Requiere que estén integradas las migraciones `0009_videos_duracion_segundos` (duración) y `0010_videos_preview` (preview). Si PostgreSQL es externo, omite `--profile postgres` en todos los comandos.

### 1. Simular la reconstrucción y el arranque

```sh
docker compose --env-file .env.production --dry-run build web
docker compose --env-file .env.production --profile postgres --dry-run up -d --no-build --wait web worker
```

### 2. Reconstruir y revisar el plan de migraciones

```sh
docker compose --env-file .env.production build web
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --plan
```

El plan debe listar solo `app.0009_videos_duracion_segundos` y `app.0010_videos_preview`.

### 3. Aplicar la migración y levantar los servicios

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py migrate --noinput
docker compose --env-file .env.production --profile postgres up -d --no-build --wait web worker
```

Desde aquí, los videos nuevos ya generan su preview solos.

### 4. Simular los previews del catálogo existente

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py generar_previews_videos --dry-run
```

`--dry-run` solo lee la duración de cada MP4; no crea archivos ni escribe en la base. Muestra, por cada video, cuántos fragmentos tendrá su preview y los errores de lectura que encuentre. **Revisa esta salida antes de aplicar.**

### 5. Generar los previews por lotes

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py generar_previews_videos --aplicar --limite 50
```

Repite el comando hasta que informe `Aplicado: 0 vistas previas creadas`. `--limite` acota cuántos videos se procesan en cada ejecución, para avanzar por tandas y poder pararlo. Cada video tarda unos segundos, según la red hasta S3.

El comando también completa la duración de los videos que no la tengan, así que no hace falta ejecutar aparte `completar_duraciones_videos`.

Si un video falla, el comando sigue con los demás, muestra el error de cada uno y termina con error. Los que sí se generaron quedan guardados, y una nueva ejecución reintenta solo los pendientes.

## Revisar y rehacer previews dañados

Un preview está dañado si **se queda con la imagen quieta** más de 1 s, porque en el sitio parece que la reproducción se pausó, o si **no dura lo que suman sus fragmentos**: unos 10 s, o la duración del video si es corto. El comando `revisar_previews_videos` revisa cada preview con `freezedetect` de FFmpeg y lee el índice del MP4 original para informar sus huecos.

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py revisar_previews_videos --dry-run
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py revisar_previews_videos --aplicar --limite 50
```

- `--dry-run` no escribe nada. Lista los previews dañados y su motivo, y los MP4 originales con tramos de imagen congelada con el minuto de cada uno. Al final da los **IDs con huecos**, que se reparan con `reparar_huecos_videos`.
- `--aplicar` rehace solo los dañados. Al preview nuevo se le hace la misma revisión antes de guardarlo. **El anterior se borra solo cuando el nuevo pasa la revisión y queda registrado.** Si el nuevo no la pasa, se conserva el anterior y el video aparece como error.
- `--video ID` (repetible) revisa solo esos videos.

Cada preview nuevo, también el de un video recién subido, se revisa igual antes de guardarse. Si el primer intento sale con otra duración, por ejemplo por una lectura cortada desde S3, se repite una vez.

Un MP4 original con huecos también se congela y se queda sin sonido en el reproductor. Rehacer el preview no lo arregla: el MP4 se repara con `reparar_huecos_videos`.

## Convertir huecos en saltos

El origen de los videos pierde segmentos HLS para siempre, y volver a descargarlos no los recupera. Un MP4 armado sin ellos conserva los tiempos originales: la muestra anterior al tramo perdido dura todo ese tramo, y el reproductor deja la imagen quieta y el audio mudo. `reparar_huecos_videos` convierte cada tramo perdido en un **salto**: el video pasa al tramo siguiente como un corte de edición y el audio sigue en sincronía.

### Cómo repara

- Lee solo el índice (`moov`) de cada MP4 en R2 y acorta, en la tabla de tiempos (`stts`) de cada pista, la muestra anterior al hueco. También ajusta las duraciones del índice. El índice no cambia de tamaño y los datos de audio y video (`mdat`) quedan idénticos byte a byte. No se descarga ni se vuelve a codificar el video.
- Solo se salta lo que falta en **todas** las pistas, es decir, un segmento perdido entero. Si falta solo la imagen y el audio sigue, el tramo queda **congelado**. Si falta solo el audio, queda un **silencio**. Los dos se informan, pero no se tocan.
- Escribe una copia reparada en una clave temporal (`<clave>.reparando-…`): sube el primer fragmento con el índice nuevo y copia el resto dentro de R2, en partes de 8 MiB, sin pasar los datos por la VPS. Comprueba la copia, la copia sobre el original, comprueba otra vez y borra la temporal. Si algo falla antes de reemplazar, el original no cambia.
- Guarda los saltos en `Videos.saltos` (`[[inicio, segundos], …]`, posiciones en el video ya reparado) y la duración nueva en `duracion_segundos`. También los anota en los metadatos del objeto en R2 (`x-amz-meta-saltos`). Si la base no se llegó a actualizar, una nueva ejecución los recupera desde ahí.
- Cada video tarda alrededor de 100 s, sobre todo por la copia dentro de R2, y usa poca memoria. Los previews existentes no hace falta rehacerlos: sus fragmentos ya esquivaban los huecos, que ahora son los saltos.

### Video no disfrutable

Un video deja de ser disfrutable cuando supera **cualquiera** de estos límites:

| Límite | Por defecto | Variable de entorno |
|---|---|---|
| Cortes (saltos + tramos congelados + silencios) | más de 10 | `SOPLAX_VIDEO_CORTES_MAXIMOS` |
| Contenido perdido, sobre la duración original | más del 5 % | `SOPLAX_VIDEO_PERDIDA_MAXIMA_PORCENTAJE` |
| Imagen congelada que no se puede saltar | más de 20 s | `SOPLAX_VIDEO_CONGELADO_MAXIMO_SEGUNDOS` |

El comando repara igual los videos no disfrutables, porque saltar es mejor que congelar, pero los marca con `NO DISFRUTABLE` y al final da sus IDs para buscarles otra fuente. El agente de descarga (`backups-videos`) aplica los mismos límites antes de subir un video y avisa de cada uno que descarta.

### Comandos

```sh
docker compose --env-file .env.production --profile postgres run --rm --no-deps web python manage.py reparar_huecos_videos --dry-run
```

`--dry-run` (por defecto) no escribe nada. Por cada video con huecos indica cuántos saltos quedarán, los segundos que se quitan y la duración antes y después, además de los tramos congelados, los silencios y los videos sin pista de audio. Al final da los totales, los **IDs no disfrutables** y los **IDs sin audio**. **Revisa esta salida antes de aplicar.**

En la VPS (1 núcleo, 1 GB), aplica en segundo plano y con prioridad baja, para que el sitio no se resienta:

```sh
docker compose --env-file .env.production --profile postgres run -d --name soplax-saltos --no-deps web sh -c 'echo 1000 > /proc/self/oom_score_adj; exec python manage.py reparar_huecos_videos --aplicar' && docker update --cpu-shares 2 soplax-saltos
docker logs --tail 5 soplax-saltos
```

- `--video ID` (repetible) repara solo esos videos; `--limite N` procesa como máximo N.
- Un video que falla no detiene a los demás. El comando termina con error y una nueva ejecución reintenta solo los que siguen con huecos.
- Repetirlo es seguro: un video ya reparado no tiene huecos y se cuenta como `Sin huecos`.

## Comprobaciones

- **En el sitio:** pasa el cursor sobre varias miniaturas del inicio y de las recomendaciones de Play.
- **Logs del worker:**

  ```sh
  docker compose --env-file .env.production logs --tail 100 worker
  ```

- **Videos pendientes:** vuelve a ejecutar el paso 4; debe mostrar `Simulación: 0 vistas previas por crear`.

## Archivos relacionados

- `app/video_previews.py`: genera el preview, lo guarda y lo encola.
- `app/management/commands/generar_previews_videos.py`: genera los previews del catálogo existente.
- `app/management/commands/revisar_previews_videos.py`: revisa y rehace los previews dañados.
- `app/video_timeline.py`: lee del índice del MP4 los huecos de imagen y audio.
- `app/migrations/0010_videos_preview.py`: campo `Videos.preview`.
- `static/js/app.js` y `static/css/components/cards.css`: reproducción al pasar el cursor.
- `compose.yaml`: servicio `worker` (colas `account_mail` y `video_previews`).
