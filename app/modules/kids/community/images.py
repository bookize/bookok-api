"""커뮤니티 이미지 검사와 메타데이터 지우기(#50 7번).

JPEG·PNG만 받는다. 형식은 요청 헤더가 아니라 파일 앞부분으로 정한다.
사진에 들어 있는 촬영 위치(GPS)·기기·시각 같은 메타데이터는 지우고 저장한다(아이 사진이
올라올 수 있다). JPEG는 회전 정보(Orientation)만
남겨 돌아간 사진으로 보이지 않게 하고, 색 정보(ICC)·Adobe 표시는 개인 정보가 아니라 남긴다.
픽셀 데이터는 다시 인코딩하지 않는다.
"""

import struct

MAX_IMAGE_BYTES = 5 * 1024 * 1024

JPEG = "image/jpeg"
PNG = "image/png"
EXTENSIONS = {JPEG: "jpg", PNG: "png"}

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# 텍스트(작성자·설명 등)·EXIF·수정 시각 청크는 버린다
_PNG_DROP = {b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME"}
_ORIENTATION_TAG = 0x0112


class InvalidImage(ValueError):
    """JPEG·PNG가 아니거나 깨졌다(400 invalid_image)."""


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return JPEG
    if data.startswith(_PNG_SIGNATURE):
        return PNG
    return None


def strip_metadata(data: bytes) -> tuple[bytes, str]:
    """(메타데이터를 지운 내용, Content-Type). 받을 수 없는 파일은 InvalidImage."""
    kind = sniff(data)
    if kind == JPEG:
        return _strip_jpeg(data), JPEG
    if kind == PNG:
        return _strip_png(data), PNG
    raise InvalidImage("JPEG·PNG만 올릴 수 있습니다.")


def _exif_orientation(payload: bytes) -> int | None:
    """APP1 Exif에서 IFD0의 Orientation 값(1~8). 없거나 읽을 수 없으면 None."""
    if not payload.startswith(b"Exif\x00\x00"):
        return None
    tiff = payload[6:]
    try:
        order = {b"II": "<", b"MM": ">"}[tiff[:2]]
        (ifd,) = struct.unpack_from(order + "I", tiff, 4)
        (count,) = struct.unpack_from(order + "H", tiff, ifd)
        for i in range(count):
            tag, typ, _n, value = struct.unpack_from(order + "HHI4s", tiff, ifd + 2 + i * 12)
            if tag == _ORIENTATION_TAG and typ == 3:  # SHORT
                (orientation,) = struct.unpack_from(order + "H", value)
                return orientation if 1 <= orientation <= 8 else None
    except (KeyError, struct.error):
        return None
    return None


def _orientation_segment(orientation: int) -> bytes:
    """Orientation 하나만 든 최소 Exif APP1(빅 엔디언 TIFF, IFD0 항목 1개)."""
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8)
    tiff += struct.pack(">H", 1) + struct.pack(">HHIH2x", _ORIENTATION_TAG, 3, 1, orientation)
    tiff += struct.pack(">I", 0)
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def _keep_jpeg_segment(marker: int, payload: bytes) -> bool:
    if marker == 0xE0:  # APP0 JFIF
        return True
    if marker == 0xE2:  # APP2: 색 프로필만
        return payload.startswith(b"ICC_PROFILE\x00")
    if marker == 0xEE:  # APP14: Adobe 색 변환 표시
        return payload.startswith(b"Adobe")
    return not (0xE1 <= marker <= 0xEF or marker == 0xFE)  # 나머지 APPn·주석은 버린다


def _strip_jpeg(data: bytes) -> bytes:
    """남길 세그먼트만 모은다. 회전 정보는 JFIF(APP0) 바로 뒤에 새 Exif로 넣는다."""
    jfif = b""
    out = bytearray()
    orientation: int | None = None
    pos = 2
    while True:
        # 마커 앞의 채움 바이트(0xFF)는 건너뛴다
        if pos >= len(data) or data[pos] != 0xFF:
            raise InvalidImage("깨진 JPEG입니다.")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            raise InvalidImage("깨진 JPEG입니다.")
        marker = data[pos]
        pos += 1
        if marker == 0xD9 or 0xD0 <= marker <= 0xD7 or marker == 0x01:  # 길이 없는 마커
            if marker == 0xD9:  # 스캔 없이 끝난 파일
                raise InvalidImage("깨진 JPEG입니다.")
            out += bytes((0xFF, marker))
            continue
        if pos + 2 > len(data):
            raise InvalidImage("깨진 JPEG입니다.")
        (length,) = struct.unpack_from(">H", data, pos)
        end = pos + length
        if length < 2 or end > len(data):
            raise InvalidImage("깨진 JPEG입니다.")
        payload = data[pos + 2 : end]
        if marker == 0xE1 and orientation is None:
            orientation = _exif_orientation(payload)
        if marker == 0xDA:  # 스캔 시작: 여기부터 끝까지 픽셀 데이터
            exif = _orientation_segment(orientation) if orientation not in (None, 1) else b""
            return b"\xff\xd8" + jfif + exif + bytes(out) + b"\xff\xda" + data[pos:]
        if marker == 0xE0 and not jfif and not out:
            jfif = b"\xff\xe0" + data[pos:end]
        elif _keep_jpeg_segment(marker, payload):
            out += bytes((0xFF, marker)) + data[pos:end]
        pos = end


def _strip_png(data: bytes) -> bytes:
    out = bytearray(_PNG_SIGNATURE)
    pos = len(_PNG_SIGNATURE)
    first = True
    while pos + 12 <= len(data):
        (length,) = struct.unpack_from(">I", data, pos)
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data) or (first and kind != b"IHDR"):
            raise InvalidImage("깨진 PNG입니다.")
        first = False
        if kind not in _PNG_DROP:
            out += data[pos:end]
        pos = end
        if kind == b"IEND":
            return bytes(out)
    raise InvalidImage("깨진 PNG입니다.")
