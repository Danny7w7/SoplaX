# API de carga de SoplaX

La API v1 usa HTTPS y devuelve JSON. Las cargas escriben en el catálogo de SoplaX y pasan por la revisión de Studio.

## Configuración

1. En **Studio → Roles y permisos**, asigna a la cuenta de automatización los permisos que necesita. Para subir videos requiere **Crear videos**. Agrega **Crear marcadores** si quieres enviar marcas de tiempo. Para las fotos requiere **Editar actores** y **Crear recursos de metadatos**. Las consultas necesitan permisos de lectura o edición del catálogo correspondiente.
2. Desde una cuenta administradora, abre **Studio → Metadatos y revisión → Credenciales de API**. Genera un secreto de 32 bytes aleatorios en formato hexadecimal en tu gestor de secretos y registra una credencial para la cuenta activa del equipo.
3. Configura `SOPLAX_API_TOKEN` en el entorno privado de la automatización. Envía `Authorization: Bearer …` en cada solicitud. Puedes desactivar la credencial desde Studio o crear otra para rotar el secreto.

Cada `POST` requiere `Idempotency-Key` con un UUID. Guarda la clave en tu cola y reutilízala al reintentar la misma carga. La primera solicitud aceptada devuelve `201`. Una repetición devuelve `200` con el mismo ID. Usa una clave nueva para cada video o foto.

## Subir un video

`POST /api/v1/videos/` recibe `multipart/form-data`.

| Campo | Contenido |
| --- | --- |
| `video` | Archivo MP4 de hasta 1000 MiB. |
| `miniatura` | Imagen JPG, PNG o WebP de hasta 10 MiB. |
| `metadatos` | Objeto JSON de hasta 64 KiB. |

El objeto requiere `nombre` y `descripcion`. `es_premium` es un booleano y su valor predeterminado es `true`. Puedes enviar `fecha_estreno` como `AAAA-MM-DD`, `duracion_original_segundos`, `idioma` y `estudio`. `actores`, `categorias` y `posturas` reciben listas de hasta 200 IDs de SoplaX por campo. El servidor mide la duración del MP4 al validar la carga.

`marcadores` admite hasta 200 entradas. Cada entrada lleva `titulo`, `inicio` en segundos y `fin` opcional. Un marcador sin final indica un punto. Los intervalos se validan contra la duración medida del archivo.

`saltos` es opcional y lista los tramos que el origen perdió y que el MP4 ya salta, como `[[inicio, segundos], …]`: hasta 500 pares de números, con `inicio` ≥ 0 en la posición del video ya con saltos y `segundos` > 0. Se guarda en el video, la vista previa no los cruza y la consulta del video lo devuelve en `saltos`.

Ejemplo de `metadatos.json`.

```json
{
  "nombre": "Grabación de ejemplo",
  "descripcion": "Descripción del catálogo",
  "es_premium": false,
  "fecha_estreno": "2024-05-20",
  "actores": [12, 27],
  "categorias": [3],
  "estudio": 5,
  "marcadores": [
    { "titulo": "Introducción", "inicio": 0, "fin": 15 },
    { "titulo": "Créditos", "inicio": 180 }
  ]
}
```

```sh
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer ${SOPLAX_API_TOKEN}" \
  -H "Idempotency-Key: ${CLAVE_CARGA}" \
  -F 'video=@video.mp4;type=video/mp4' \
  -F 'miniatura=@miniatura.jpg' \
  -F 'metadatos=<metadatos.json' \
  https://soplax.com/api/v1/videos/
```

```json
{ "id": 41, "estado": "pendiente", "repetida": false }
```

El encabezado `Location` indica la ruta de consulta. Revisa los derechos desde **Studio → Videos → Editar → Derechos** cuando el video esté listo para publicar. Los marcadores se guardan pendientes y se revisan desde el editor del video.

## Consultar el video o los catálogos

`GET /api/v1/videos/41/` devuelve el título, la duración medida, el estado de derechos y si el video está publicado. `vista_previa_disponible` indica si la vista previa ya existe. La respuesta incluye los primeros 200 marcadores para una cuenta con permiso de consultarlos. Con permiso de ver o editar actores, `actores` lista el reparto con `id`, `nombre`, `estado`, `retrato` (si ya tiene una foto propia aprobada) y `theporndb_id` (UUID del perfil vinculado o `null`). Con permiso de ver o editar estudios, `estudio` trae `id`, `nombre`, `estado`, `logo` (si ya tiene un logo propio aprobado) y `theporndb_id`, o `null` si el video no tiene estudio.

`GET /api/v1/catalogo/{tipo}/` admite `actores`, `categorias`, `posturas`, `idiomas` y `estudios`. Usa `q` para buscar por nombre y `pagina` para recorrer el catálogo. Cada página contiene hasta 50 resultados con `id` y `nombre`. El objeto de respuesta lleva `resultados`, `total` y `siguiente`.

```sh
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer ${SOPLAX_API_TOKEN}" \
  'https://soplax.com/api/v1/catalogo/actores/?q=perfil&pagina=1'
```

## Listar los videos y editar sus textos

`GET /api/v1/videos/` recorre el catálogo por ID ascendente. Usa `pagina`, `por_pagina` (hasta 100, 50 por omisión) y `publicados=1` para limitarlo a los videos públicos. Cada resultado lleva `id`, `url`, `nombre`, `descripcion`, `nombre_es`, `descripcion_es`, `textos_originales`, `actores` (`id`, `nombre`, `genero`), `estudio`, `categorias`, `posturas`, `duracion_segundos` y `fecha_estreno`. Requiere permiso de ver o editar videos.

`PATCH /api/v1/videos/41/` recibe `application/json` con uno o más de `nombre` (hasta 100 caracteres), `descripcion` (hasta 1000), `nombre_es` y `descripcion_es`. `nombre` y `descripcion` no pueden quedar vacíos; los textos en español sí, y en ese caso `/es/` muestra los ingleses. Requiere **Editar videos** y admite 60 solicitudes por minuto.

La primera edición guarda el título y la descripción anteriores en `textos_originales`; las siguientes no los sobrescriben. Para revertir, envía esos valores en otro `PATCH`. El slug de la URL sale de `nombre` en los dos idiomas: al cambiarlo, la URL anterior redirige con un 301 a la nueva, y la respuesta trae la nueva `url`. El título original sigue en el índice de búsqueda.

```sh
curl --fail-with-body --silent --show-error -X PATCH \
  -H "Authorization: Bearer ${SOPLAX_API_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"nombre": "Título nuevo", "nombre_es": "Título en español"}' \
  https://soplax.com/api/v1/videos/41/
```

## Subir una foto de actor

`POST /api/v1/actores/12/fotos/` recibe un archivo JPG, PNG o WebP de hasta 10 MiB en `archivo`. Puedes enviar `tipo` con `retrato` o `galeria` y `autorizacion` con la referencia interna del permiso de uso. Si aún falta el perfil, créalo desde **Studio → Actores** y consulta su ID en el catálogo.

```sh
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer ${SOPLAX_API_TOKEN}" \
  -H "Idempotency-Key: ${CLAVE_FOTO}" \
  -F 'archivo=@retrato.png' \
  -F 'tipo=retrato' \
  -F 'autorizacion=Expediente interno de ejemplo' \
  https://soplax.com/api/v1/actores/12/fotos/
```

`url_origen` (opcional) indica la URL HTTPS de la que proviene la foto. Si el perfil ya tiene un retrato importado de ThePornDB con esa URL y sin archivo, la carga lo completa en lugar de crear otro recurso. `aprobar=true` publica la foto en el acto: requiere el permiso **Editar recursos de metadatos** y una `autorizacion` no vacía.

La respuesta incluye el ID del recurso. La foto se guarda como WebP y, sin `aprobar`, queda pendiente. Abre **Studio → Actores → Editar perfil → Fotos del perfil** para revisar la autorización y aprobarla. Para sustituir un retrato, aprueba el nuevo y retira el anterior. En el mismo perfil, **Subir foto** permite adjuntar un archivo desde el navegador.

## Subir el logo de un estudio

`POST /api/v1/estudios/{id}/logo/` funciona igual que la foto de actor: multipart con `archivo` (JPG, PNG o WebP; se guarda como WebP y conserva la transparencia), `autorizacion`, `url_origen` y `aprobar`. Requiere los permisos **Editar estudios** y **Crear recursos de metadatos**, además de **Editar recursos de metadatos** para `aprobar=true`. Si el estudio ya tiene un logo importado de ThePornDB con esa `url_origen` y sin archivo, la carga lo completa.

## Errores y reintentos

| Estado | Significado |
| --- | --- |
| `400` | JSON, clave o estructura de metadatos inválidos. |
| `401` | Credencial ausente, inválida o desactivada. |
| `403` | A la cuenta le faltan permisos para la operación. |
| `404` | El registro solicitado no está disponible. |
| `409` | La clave corresponde a otra operación o su resultado se retiró. |
| `413` | La solicitud supera el límite de carga. |
| `415` | La carga de archivos requiere `multipart/form-data`. |
| `422` | Algún campo, archivo, ID o marcador es inválido. Revisa `error.campos`. |
| `429` | Se alcanzó el límite de 12 cargas, 60 ediciones de texto o 120 consultas por minuto por cuenta. Respeta `Retry-After`. |
| `503` | La operación quedó pendiente de reintento. Usa la misma clave. |

Los archivos grandes se reciben con el manejo de archivos temporales de Django. El límite efectivo también depende del proxy, el espacio temporal y el tiempo disponible para subir al almacenamiento configurado. La creación de vistas previas usa la cola de trabajo existente en producción. La migración `0017` crea las credenciales y el registro de cargas repetibles. [Configuración HTTPS para cargas](../DEPLOYMENT.md#proxy-https)
