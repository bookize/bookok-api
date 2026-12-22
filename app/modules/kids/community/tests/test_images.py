"""이미지 검사·메타데이터 지우기와 올리기·보기 API. GCS는 가짜로 바꿔 끼운다. 가짜 바이트만."""

import struct
import zlib
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.gcs import storage
from app.modules.kids.community import images
from app.modules.kids.community.images import InvalidImage, strip_metadata
from app.modules.kids.conftest import auth

SECRET = b"GPS-37.5665-126.9780"


def segment(marker: int, payload: bytes) -> bytes:
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def exif(orientation: int, little: bool = False) -> bytes:
    order = "<" if little else ">"
    tiff = (b"II*\x00" if little else b"MM\x00*") + struct.pack(order + "I", 8)
    tiff += struct.pack(order + "H", 2)
    tiff += struct.pack(order + "HHIH2x", 0x0112, 3, 1, orientation)
    tiff += struct.pack(order + "HHI4s", 0x8825, 4, 1, b"\x00\x00\x00\x00")  # GPS IFD 자리
    tiff += struct.pack(order + "I", 0) + SECRET
    return b"Exif\x00\x00" + tiff


SCAN = segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\x34\xff\x00\x56" + b"\xff\xd9"
JFIF = segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
ICC = segment(0xE2, b"ICC_PROFILE\x00\x01\x01color")
DQT = segment(0xDB, b"\x00" + bytes(64))


def jpeg(*segments: bytes) -> bytes:
    return b"\xff\xd8" + b"".join(segments) + SCAN


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


PNG = (
    b"\x89PNG\r\n\x1a\n"
    + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    + png_chunk(b"tEXt", b"Comment\x00" + SECRET)
    + png_chunk(b"eXIf", SECRET)
    + png_chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
    + png_chunk(b"IEND", b"")
)


@pytest.mark.parametrize("little", [False, True])
def test_jpeg_drops_metadata_but_keeps_orientation(little):
    data = jpeg(
        JFIF,
        segment(0xE1, exif(6, little)),
        segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + SECRET),  # XMP
        ICC,
        segment(0xED, b"Photoshop 3.0\x00" + SECRET),  # IPTC
        segment(0xFE, SECRET),  # 주석
        DQT,
    )
    cleaned, kind = strip_metadata(data)
    assert kind == "image/jpeg"
    assert SECRET not in cleaned
    assert cleaned.startswith(b"\xff\xd8" + JFIF + b"\xff\xe1")
    assert images._exif_orientation(cleaned[len(JFIF) + 6 :]) == 6
    assert ICC in cleaned
    assert DQT in cleaned
    assert cleaned.endswith(SCAN)


def test_jpeg_without_rotation_gets_no_exif():
    cleaned, _ = strip_metadata(jpeg(JFIF, segment(0xE1, exif(1)), DQT))
    assert cleaned == b"\xff\xd8" + JFIF + DQT + SCAN


def test_jpeg_drops_metadata_between_scans_and_after_eoi():
    """프로그레시브 스캔 사이의 APP1(GPS)과 EOI 뒤의 모션 포토 데이터도 지운다(PR #111 리뷰)."""
    scan1 = segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x12\xff\x00\x34\xff\xd0\x56"
    scan2 = segment(0xDA, b"\x01\x01\x00\x01\x3f\x00") + b"\x78\x9a"
    data = (
        b"\xff\xd8"
        + JFIF
        + DQT
        + scan1
        + segment(0xE1, exif(6) + SECRET)  # 스캔 사이: 회전 정보로 쓰지 않고 버린다
        + segment(0xFE, SECRET)
        + scan2
        + b"\xff\xd9"
        + b"\x00\x00\x00\x18ftypmp42"
        + SECRET  # 모션 포토 동영상
    )
    cleaned, _ = strip_metadata(data)
    assert SECRET not in cleaned
    assert b"ftyp" not in cleaned
    # 압축 데이터 안의 FF00·RST는 그대로 둔다
    assert cleaned == b"\xff\xd8" + JFIF + DQT + scan1 + scan2 + b"\xff\xd9"


def test_jpeg_without_eoi_is_closed():
    data = b"\xff\xd8" + JFIF + DQT + SCAN.removesuffix(b"\xff\xd9")
    cleaned, _ = strip_metadata(data)
    assert cleaned == b"\xff\xd8" + JFIF + DQT + SCAN


def test_png_drops_text_chunks():
    cleaned, kind = strip_metadata(PNG)
    assert kind == "image/png"
    assert SECRET not in cleaned
    assert b"IHDR" in cleaned
    assert b"IDAT" in cleaned
    assert cleaned.endswith(png_chunk(b"IEND", b""))


@pytest.mark.parametrize(
    "data",
    [
        b"GIF89a....",
        b"",
        b"\xff\xd8\xff",
        b"\xff\xd8" + DQT,  # 스캔 없이 끝남
        b"\xff\xd8\xff\xdb\x00\xff",  # 길이가 파일보다 김
        b"\xff\xd8\xff\xd9",
        PNG[:30],
        b"\x89PNG\r\n\x1a\n" + png_chunk(b"IDAT", b""),  # IHDR가 처음이 아님
    ],
)
def test_rejects_other_or_broken_files(data):
    with pytest.raises(InvalidImage):
        strip_metadata(data)


class FakeBucket:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.down = False

    async def upload(self, bucket: str, name: str, data: bytes, content_type: str) -> None:
        if self.down:
            raise UpstreamUnavailable("gcs", "down")
        assert bucket == "test-bucket"
        self.objects[name] = (data, content_type)

    async def download(self, bucket: str, name: str) -> tuple[bytes, str] | None:
        assert bucket == "test-bucket"
        return self.objects.get(name)


@pytest.fixture
def bucket(kids_cloudsql, monkeypatch) -> FakeBucket:
    fake = FakeBucket()
    monkeypatch.setattr(settings, "kids_community_bucket", "test-bucket")
    monkeypatch.setattr(storage, "upload", fake.upload)
    monkeypatch.setattr(storage, "download", fake.download)
    return fake


def agree(client, user) -> None:
    client.post(
        "/api/v1/me/consents",
        json={"consentType": "kids_community", "version": "v1", "app": "kids"},
        headers=auth(user),
    )


def upload(client, user, data: bytes, content_type: str = "image/jpeg"):
    return client.post(
        "/api/v1/kids/community/images",
        content=data,
        headers={**auth(user), "Content-Type": content_type},
    )


def test_upload_post_and_view_image(client, parent, bucket):
    data = jpeg(JFIF, segment(0xE1, exif(3)), DQT)
    resp = upload(client, parent, data, content_type="application/octet-stream")
    assert resp.status_code == 201, resp.text
    key = resp.json()["imageKey"]
    assert key.endswith(".jpg")
    stored, content_type = bucket.objects[f"posts/{key}"]
    assert content_type == "image/jpeg"
    assert SECRET not in stored

    agree(client, parent)
    post = client.post(
        "/api/v1/kids/posts",
        json={"category": "자유게시판", "title": "t", "content": "c", "imageKey": key},
        headers=auth(parent),
    ).json()
    assert post["hasImage"] is True
    assert post["imageUrl"] == f"/api/v1/kids/posts/{post['id']}/image"

    reader = uuid4()
    image = client.get(post["imageUrl"], headers=auth(reader))
    assert image.status_code == 200
    assert image.content == stored
    assert image.headers["content-type"] == "image/jpeg"
    assert image.headers["cache-control"] == "private, max-age=86400"

    # 지운 글의 이미지는 더는 주지 않는다
    client.delete(f"/api/v1/kids/posts/{post['id']}", headers=auth(parent))
    assert client.get(post["imageUrl"], headers=auth(reader)).status_code == 404


def test_post_without_image_or_missing_object(client, parent, bucket):
    agree(client, parent)
    url = "/api/v1/kids/posts"
    plain = client.post(
        url, json={"category": "자유게시판", "title": "t", "content": "c"}, headers=auth(parent)
    ).json()
    assert client.get(f"{url}/{plain['id']}/image", headers=auth(parent)).status_code == 404
    gone = client.post(
        url,
        json={
            "category": "자유게시판",
            "title": "t",
            "content": "c",
            "imageKey": "0" * 32 + ".png",
        },
        headers=auth(parent),
    ).json()
    assert client.get(f"{url}/{gone['id']}/image", headers=auth(parent)).status_code == 404


def test_upload_rejects_bad_files(client, parent, bucket, monkeypatch):
    resp = upload(client, parent, b"GIF89a")
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_image"})
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", 10)
    resp = upload(client, parent, PNG)
    assert (resp.status_code, resp.json()) == (413, {"error": "image_too_large"})
    assert bucket.objects == {}


def test_upload_unavailable(client, parent, bucket, monkeypatch):
    bucket.down = True
    assert upload(client, parent, PNG).status_code == 503
    monkeypatch.setattr(settings, "kids_community_bucket", None)
    assert upload(client, parent, PNG).status_code == 503
