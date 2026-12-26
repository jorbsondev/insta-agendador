"""Inspeção com FFprobe e validação contra os requisitos de Reels da Meta.

Referência: developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
"""

import json
import re
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.services.errors import ServiceError

ALLOWED = {".mp4": "video/mp4", ".mov": "video/quicktime"}
MIN_SECONDS, MAX_SECONDS = 3, 900
MIN_FPS, MAX_FPS = 23, 60
MAX_WIDTH = 1920
MAX_BITRATE = 25_000_000
_CORRUPT = re.compile(r"partial file|invalid|truncat|corrupt|error reading|moov atom not found", re.I)


class InvalidVideo(ServiceError):
    pass


@dataclass(frozen=True)
class VideoInfo:
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    audio_codec: str | None


def check_name_and_type(filename: str, content_type: str | None) -> str:
    """Devolve o MIME canônico da extensão."""
    mime = ALLOWED.get(Path(filename).suffix.lower())
    if not mime:
        raise InvalidVideo("Envie um arquivo .mp4 ou .mov.")
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared not in ("", "application/octet-stream", *ALLOWED.values()):
        raise InvalidVideo(f"O tipo {declared} não é um vídeo MP4 ou MOV.")
    return mime


def _run(command: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError as exc:
        raise ServiceError(f"{command[0]} não está instalado no servidor.") from exc
    except subprocess.TimeoutExpired as exc:
        raise InvalidVideo("A análise do vídeo demorou demais. O arquivo pode estar corrompido.") from exc


def _fraction(value: str | None) -> float:
    try:
        top, _, bottom = (value or "0").partition("/")
        return float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def inspect(path: Path) -> VideoInfo:
    with path.open("rb") as file:
        if file.read(12)[4:8] != b"ftyp":
            raise InvalidVideo("O conteúdo do arquivo não é um vídeo MP4 ou MOV.")
    # protocol_whitelist impede que um arquivo malicioso faça o FFprobe abrir endereços externos.
    probe = _run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_format", "-show_streams",
                  "-of", "json", str(path)], 60)
    try:
        data = json.loads(probe.stdout)
        streams, container = data["streams"], data["format"]
    except (ValueError, KeyError) as exc:
        raise InvalidVideo("O vídeo está corrompido ou incompleto.") from exc
    if probe.returncode or "mp4" not in container.get("format_name", ""):
        raise InvalidVideo("O vídeo está corrompido ou não é MP4/MOV.")

    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not videos:
        raise InvalidVideo("O arquivo não tem imagem de vídeo.")
    video = videos[0]

    problems = []
    if video.get("codec_name") not in ("h264", "hevc"):
        problems.append(f"codec de vídeo {video.get('codec_name')} (use H.264 ou HEVC)")
    if "420" not in video.get("pix_fmt", ""):
        problems.append(f"cor {video.get('pix_fmt')} (use 4:2:0)")
    if video.get("field_order", "progressive") not in ("progressive", "unknown"):
        problems.append("vídeo entrelaçado (use progressivo)")
    if audio:
        if audio.get("codec_name") != "aac":
            problems.append(f"áudio {audio.get('codec_name')} (use AAC)")
        if int(audio.get("sample_rate") or 0) > 48000:
            problems.append("áudio acima de 48 kHz")
        if int(audio.get("channels") or 0) > 2:
            problems.append("áudio com mais de 2 canais")

    duration = float(container.get("duration") or 0)
    if not MIN_SECONDS <= duration <= MAX_SECONDS:
        problems.append(f"duração de {duration:.1f} s (aceito: 3 s a 15 min)")
    fps = _fraction(video.get("avg_frame_rate"))
    # Tolerância para taxas como 59,94 e vídeos de celular com taxa variável.
    if not MIN_FPS - 0.1 <= fps <= MAX_FPS + 0.1:
        problems.append(f"{fps:.1f} quadros por segundo (aceito: 23 a 60)")
    bitrate = int(video.get("bit_rate") or container.get("bit_rate") or 0)
    if bitrate > MAX_BITRATE:
        problems.append(f"taxa de {bitrate / 1e6:.0f} Mbps (máximo: 25)")

    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    rotation = next((s["rotation"] for s in video.get("side_data_list", []) if "rotation" in s), 0)
    if abs(int(rotation)) % 180 == 90:
        width, height = height, width
    if not width or not height:
        raise InvalidVideo("Não foi possível ler as dimensões do vídeo.")
    if width > MAX_WIDTH:
        problems.append(f"largura de {width} px (máximo: 1920)")
    if not 0.01 <= width / height <= 10:
        problems.append("proporção fora do aceito")
    if problems:
        raise InvalidVideo("O Instagram não aceita este vídeo: " + "; ".join(problems) + ".")

    # Percorre todos os pacotes sem decodificar: detecta arquivo truncado.
    check = _run(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe", "-i", str(path),
                  "-map", "0:v:0", "-c", "copy", "-f", "null", "-"], 120)
    if check.returncode or _CORRUPT.search(check.stderr):
        raise InvalidVideo("O vídeo está corrompido ou incompleto. Exporte novamente e tente de novo.")
    return VideoInfo(round(duration, 3), width, height, round(fps, 3), video["codec_name"],
                     audio.get("codec_name") if audio else None)


def moov_at_front(path: Path) -> bool:
    size = path.stat().st_size
    with path.open("rb") as file:
        position = 0
        while position + 8 <= size:
            file.seek(position)
            length, kind = struct.unpack(">I4s", file.read(8))
            if kind == b"moov":
                return True
            if kind == b"mdat":
                return False
            if length == 1:
                length = struct.unpack(">Q", file.read(8))[0]
            if length < 8:
                return False
            position += length
    return False


def move_moov_to_front(path: Path) -> None:
    """Remonta o arquivo sem recodificar, como a Meta exige."""
    output = path.with_name(f"{path.stem}.fast{path.suffix}")
    try:
        result = _run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-protocol_whitelist", "file", "-i", str(path),
                       "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(output)], 300)
        if result.returncode or not output.exists():
            raise InvalidVideo("Não foi possível preparar o vídeo para o Instagram. Exporte novamente em MP4.")
        output.replace(path)
    finally:
        output.unlink(missing_ok=True)


def make_thumbnail(path: Path, output: Path, duration: float) -> None:
    result = _run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-protocol_whitelist", "file",
                   "-ss", f"{min(1.0, duration / 3):.2f}", "-i", str(path), "-frames:v", "1",
                   "-vf", "scale=360:-2", "-q:v", "4", str(output)], 60)
    if result.returncode or not output.exists():
        raise InvalidVideo("Não foi possível decodificar o vídeo. O arquivo pode estar corrompido.")
