import re

from django.views.static import serve


BYTE_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})", re.IGNORECASE)


def _read_range(file, length, block_size):
    while length:
        chunk = file.read(min(length, block_size))
        if not chunk:
            break
        length -= len(chunk)
        yield chunk


def serve_local_media(request, path, document_root):
    response = serve(request, path, document_root)
    if response.status_code != 200 or not response["Content-Type"].startswith("video/"):
        return response

    response["Accept-Ranges"] = "bytes"
    if request.method != "GET":
        return response
    if_range = request.headers.get("If-Range")
    if if_range and if_range != response["Last-Modified"]:
        return response
    requested = BYTE_RANGE.fullmatch(request.headers.get("Range", ""))
    if not requested or not any(requested.groups()):
        return response

    size = int(response["Content-Length"])
    first, last = requested.groups()
    if first:
        start = int(first)
        stop = min(size, int(last) + 1) if last else size
    else:
        start = max(0, size - int(last))
        stop = size

    if start >= stop:
        response.status_code = 416
        response["Content-Range"] = f"bytes */{size}"
        response["Content-Length"] = "0"
        response.streaming_content = ()
        return response

    file = response.file_to_stream
    file.seek(start)
    response.streaming_content = _read_range(file, stop - start, response.block_size)
    response.status_code = 206
    response["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    response["Content-Length"] = str(stop - start)
    return response
