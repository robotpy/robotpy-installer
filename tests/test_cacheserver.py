import io
from http.client import HTTPResponse
from unittest.mock import Mock

import pytest

from robotpy_installer.cacheserver import HTTPHandler


def serve(path, file):
    request = Mock()
    request.makefile.return_value = io.BytesIO(f"GET {path} HTTP/1.0\r\n\r\n".encode())
    output = io.BytesIO()
    request.sendall.side_effect = output.write
    HTTPHandler({path: str(file)}, request, ("127.0.0.1", 0), None)

    request.makefile.return_value = io.BytesIO(output.getvalue())
    response = HTTPResponse(request)
    response.begin()
    return response


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_utf16_requirements(tmp_path, encoding):
    file = tmp_path / "requirements.txt"
    text = "# packages\r\nexample==1.0\r\n"
    file.write_bytes(("\ufeff" + text).encode(encoding))

    response = serve("/requirements/requirements.txt", file)

    # pip uses the HTTP charset, defaulting to Latin-1 for text/plain.
    charset = response.headers.get_content_charset("iso-8859-1")
    assert response.read().decode(charset) == text


@pytest.mark.parametrize("data", [b"example==1.0\n", b"", b"\xff\xfe\x00\x00"])
def test_other_requirements(tmp_path, data):
    file = tmp_path / "requirements.txt"
    file.write_bytes(data)
    response = serve("/requirements/requirements.txt", file)
    assert response.headers["Content-Type"] == "text/plain"
    assert response.read() == file.read_bytes()


def test_binary_mapping(tmp_path):
    file = tmp_path / "example.whl"
    file.write_bytes(b"\xff\xfe\x00\x01")
    response = serve("/extra/example.whl", file)
    assert response.headers.get_content_charset() is None
    assert response.read() == file.read_bytes()
