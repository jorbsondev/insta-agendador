import shutil

import pytest

from app.services import video_validation_service as validation
from app.services.video_validation_service import InvalidVideo


def test_reads_metadata(samples):
    info = validation.inspect(samples("ok.mp4", "-movflags", "+faststart"))
    assert (info.width, info.height, info.video_codec, info.audio_codec) == (180, 320, "h264", "aac")
    assert info.duration == pytest.approx(4, abs=0.1) and info.fps == 30


@pytest.mark.parametrize("name,extra,options,message", [
    ("short.mp4", (), {"seconds": 1}, "duração"),
    ("slow.mp4", (), {"rate": 10}, "quadros"),
    ("wide.mp4", (), {"size": "2560x240"}, "largura"),
    ("mpeg4.mp4", ("-c:v", "mpeg4"), {}, "codec"),
    ("mp3.mp4", ("-c:a", "libmp3lame"), {}, "AAC"),
    ("yuv444.mp4", ("-pix_fmt", "yuv444p"), {}, "4:2:0"),
])
def test_refuses_what_meta_refuses(samples, name, extra, options, message):
    with pytest.raises(InvalidVideo, match=message):
        validation.inspect(samples(name, *extra, **options))


def test_refuses_disguised_file(tmp_path):
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(b"<html>isto nao e um video</html>" * 50)
    with pytest.raises(InvalidVideo, match="não é um vídeo"):
        validation.inspect(fake)


@pytest.mark.parametrize("name,extra", [("ok.mp4", ("-movflags", "+faststart")), ("moov-end.mp4", ())])
def test_refuses_truncated_file(samples, tmp_path, name, extra):
    data = samples(name, *extra).read_bytes()
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(data[: len(data) // 2])
    with pytest.raises(InvalidVideo, match="corrompido"):
        validation.inspect(broken)


def test_moves_moov_without_reencoding(samples, tmp_path):
    path = tmp_path / "video.mp4"
    shutil.copy(samples("moov-end.mp4"), path)
    before = validation.inspect(path)
    assert not validation.moov_at_front(path)
    validation.move_moov_to_front(path)
    after = validation.inspect(path)
    assert validation.moov_at_front(path)
    assert (after.width, after.height, after.video_codec) == (before.width, before.height, before.video_codec)
    assert after.duration == pytest.approx(before.duration, abs=0.1)
    assert [p.name for p in tmp_path.iterdir()] == ["video.mp4"]


def test_rotated_phone_video_uses_display_size(samples, tmp_path):
    import subprocess

    rotated = tmp_path / "rotated.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", samples("moov-end.mp4"), "-c", "copy",
                    str(rotated)], check=True)
    info = validation.inspect(rotated)
    assert (info.width, info.height) == (320, 180)


@pytest.mark.parametrize("name,mime", [("a.avi", "video/mp4"), ("a.mp4", "text/html"), ("mp4", None)])
def test_extension_and_mime(name, mime):
    with pytest.raises(InvalidVideo):
        validation.check_name_and_type(name, mime)
