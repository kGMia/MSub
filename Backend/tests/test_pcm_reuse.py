import wave
import pytest
from huz_subtitle import cli


def make_pcm(path, rate=16000):
    data = b'\x01\x02\x03\x04' * 90000
    with wave.open(str(path), 'wb') as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(data)
    return data


def test_native_pcm_avoids_ffmpeg_and_preserves_samples(tmp_path, monkeypatch):
    monkeypatch.setenv("MSUB_AUDIO_PREPROCESS", "0")
    source, target = tmp_path/'source.wav', tmp_path/'target.wav'
    expected = make_pcm(source)
    monkeypatch.setattr(cli, 'require_ffmpeg', lambda: pytest.fail('PCM must not start ffmpeg'))
    progress = []
    cli.extract_audio(source, target, progress_callback=progress.append)
    with wave.open(str(target)) as f:
        assert f.readframes(f.getnframes()) == expected
    assert progress[0] == 0 and progress[-1] == 1
    assert progress == sorted(progress)


def test_default_preprocessing_applies_to_pcm_after_timeline_sync(tmp_path, monkeypatch):
    source = tmp_path / "source.wav"
    make_pcm(source)
    for name in ("PREPROCESS", "PREPROCESS_FILTER", "TIMELINE_SYNC", "SYNC_FILTER"):
        monkeypatch.delenv("MSUB_AUDIO_" + name, raising=False)
    monkeypatch.setattr(cli, "require_ffmpeg", lambda: "ffmpeg")
    commands = []
    monkeypatch.setattr(cli, "tracked_subprocess_run", lambda cmd, **kw: commands.append(cmd))
    cli.extract_audio(source, tmp_path / "output.wav")
    command, = commands
    assert command.count("-af") == 1
    assert command[command.index("-af") + 1].startswith(
        "aresample=async=1000:first_pts=0,highpass=f=80,dynaudnorm="
    )


def test_denoise_applies_custom_speech_filter_once_after_enhancement(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("MSUB_AUDIO_PREPROCESS", "1")
    monkeypatch.setenv("MSUB_AUDIO_PREPROCESS_FILTER", "volume=0.7")
    monkeypatch.setenv("MSUB_AUDIO_TIMELINE_SYNC", "0")
    monkeypatch.setattr(cli, "require_ffmpeg", lambda: "ffmpeg")
    commands = []
    monkeypatch.setattr(cli, "tracked_subprocess_run", lambda cmd, **kw: commands.append(cmd))
    model = SimpleNamespace(enhance_file=lambda src, dst: None)
    monkeypatch.setattr(cli, "load_denoise_model", lambda _: model)
    assert cli.denoise_audio_for_run(tmp_path / "source.mp4", tmp_path / "out.wav", SimpleNamespace())
    before, after = commands
    assert "-af" not in before
    assert after[after.index("-af") + 1] == "volume=0.7"


def test_cancel_copy_removes_partial_output(tmp_path):
    source, target = tmp_path/'source.wav', tmp_path/'target.wav'
    make_pcm(source)
    def checkpoint(fraction):
        if fraction > 0:
            raise RuntimeError('cancelled')
    with pytest.raises(RuntimeError, match='cancelled'):
        cli.copy_ready_pcm_audio(source, target, 16000, checkpoint)
    assert not target.exists()


def test_other_formats_retain_conversion(tmp_path):
    source, target = tmp_path/'source.wav', tmp_path/'target.wav'
    make_pcm(source, rate=44100)
    assert cli.copy_ready_pcm_audio(source, target, 16000) is False
    assert not target.exists()
