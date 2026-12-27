"""Targeted integration checks without downloading weights or running MLX."""
import pytest

import huz_subtitle.web as web

pytestmark = pytest.mark.usefixtures("isolated_models")


def test_japanese_variant_download_registry_and_local_resolution(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "MODELS_DIR", tmp_path)
    def variant():
        qwen = next(m for m in web.model_catalog() if m["engine"] == "qwen3")
        return qwen, next(v for v in qwen["variants"] if v["repo"] == web.QWEN3_JA_MODEL_ID)
    general, ja = variant()
    original_default = general["defaultModel"]
    assert ja["language"] == "ja"
    assert not ja["localModelAvailable"]
    assert any(m["repo"] == ja["repo"] and m["dir"] == web.QWEN3_JA_MODEL_DIR for m in web.MODEL_REGISTRY)
    folder = tmp_path / web.QWEN3_JA_MODEL_DIR
    folder.mkdir()
    (folder / "config.json").write_text('{"model_type":"qwen3_asr"}')
    assert not variant()[1]["localModelAvailable"]
    (folder / "model.safetensors").touch()
    assert not variant()[1]["localModelAvailable"]
    (folder / "model.safetensors").write_bytes(b"weights")
    general, ja = variant()
    assert ja["localModelAvailable"]
    assert ja["localModel"] == str(folder)
    assert general["defaultModel"] == original_default


def test_progress_coalesces_disk_only_and_flushes_boundaries(monkeypatch):
    job_id = "progress-coalescing-fixture"
    monkeypatch.setattr(web, "jobs", {job_id: {"status": "running", "cancelRequested": False}})
    monkeypatch.setattr(web, "job_progress_persisted_at", {})
    monkeypatch.setattr(web, "job_diagnostics", {})
    writes = []
    monkeypatch.setattr(web, "persist_job_status", lambda job: writes.append(dict(job)))
    now = [100.0]
    monkeypatch.setattr(web.time, "monotonic", lambda: now[0])
    for token in range(20):
        web.append_event(job_id, {"event": "chunk_progress", "index": 1, "total": 2, "tokens": token})
    assert len(writes) == 1
    assert web.jobs[job_id]["events"][-1]["tokens"] == 19
    now[0] += 0.25
    web.append_event(job_id, {"event": "chunk_progress", "index": 1, "total": 2})
    assert len(writes) == 2
    web.append_event(job_id, {"event": "chunk_done", "index": 1, "total": 2, "text": "日本語"})
    assert len(writes) == 3
    assert writes[-1]["preview"] == "日本語"
    web.jobs[job_id]["cancelRequested"] = True
    with pytest.raises(web.JobCancelled):
        web.append_event(job_id, {"event": "chunk_progress"})
    web.update_job(job_id, status="cancelled")
    assert writes[-1]["status"] == "cancelled"
    assert job_id not in web.job_progress_persisted_at


def test_japanese_variant_uses_external_download_for_bundled_backend(tmp_path, monkeypatch):
    bundled = tmp_path / "bundle-models"
    external = tmp_path / "downloaded-ja"
    external.mkdir()
    (external / "config.json").write_text('{"model_type":"qwen3_asr"}')
    (external / "model.safetensors").write_bytes(b"weights")
    monkeypatch.setattr(web, "MODELS_DIR", bundled)
    monkeypatch.setenv("MSUB_QWEN3_JA_MODEL", str(external))
    qwen = next(m for m in web.model_catalog() if m["engine"] == "qwen3")
    ja = next(v for v in qwen["variants"] if v["repo"] == web.QWEN3_JA_MODEL_ID)
    assert ja["localModel"] == str(external)
    assert ja["localModelAvailable"]

    entry = next(m for m in web.list_models()["models"] if m["name"] == web.QWEN3_JA_MODEL_DIR)
    assert entry["installed"]
    assert entry["externalPath"] == str(external)
    assert not entry["downloadable"]
    # External weights are not owned by the manager's deletion endpoint.
    web.delete_model(web.QWEN3_JA_MODEL_DIR)
    assert (external / "model.safetensors").exists()


def test_mimo_bf16_requires_all_shards(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(web, 'MODELS_DIR', tmp_path)
    folder = tmp_path / 'MiMo-V2.5-ASR-MLX-BF16'
    folder.mkdir()
    (folder/'config.json').write_text('{}')
    (folder/'model-00001-of-00002.safetensors').write_bytes(b'partial')
    assert not web.is_valid_mlx_stt_model(folder)
    (folder/'model.safetensors.index.json').write_text('{"weight_map":[]}')
    assert not web.is_valid_mlx_stt_model(folder)
    (folder/'model.safetensors.index.json').write_text(json.dumps({'weight_map':{'a':'model-1.safetensors','b':'model-2.safetensors'}}))
    (folder/'model-1.safetensors').write_bytes(b'placeholder')
    assert not web.is_valid_mlx_stt_model(folder)
    (folder/'model-2.safetensors').write_bytes(b'placeholder')
    assert web.is_valid_mlx_stt_model(folder)
    mimo = next(m for m in web.model_catalog() if m['engine']=='mimo')
    variant = next(v for v in mimo['variants'] if 'carloshuang1224/' in v['repo'])
    assert variant['localModelAvailable']
    assert any(m['repo']==variant['repo'] for m in web.MODEL_REGISTRY)
    assert mimo['defaultModel'] != str(folder)


def test_catalog_matches_manager_across_model_locations(tmp_path, monkeypatch):
    name = "Qwen3-ASR-1.7B-8bit"
    monkeypatch.setenv("MSUB_WORKSPACE", str(tmp_path / "external"))
    monkeypatch.setenv("MSUB_QWEN3_MODEL", str(tmp_path / "configured"))
    # Add sources in increasing priority. No live downloads or environment paths.
    for folder in (
        tmp_path / "hub" / f"models--mlx-community--{name}" / "snapshots" / "revision",
        tmp_path / "external" / "models" / name,
        tmp_path / "configured",
        web.MODELS_DIR / name,
    ):
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}")
        (folder / "model.safetensors").write_bytes(b"weights")
        entry = next(m for m in web.list_models()["models"] if m["name"] == name)
        model = next(m for m in web.model_catalog() if m["engine"] == "qwen3")
        assert entry["installed"] and model["localModelAvailable"]
        assert model["localModel"] == model["defaultModel"] == str(folder)
        assert web.default_model_for_engine("qwen3") == str(folder)
        assert entry["externalPath"] == (None if folder.parent == web.MODELS_DIR else str(folder))


def test_mimo_external_variant_for_bundled_app(tmp_path, monkeypatch):
    external = tmp_path / 'external' / 'MiMo-V2.5-ASR-MLX-BF16'
    external.mkdir(parents=True)
    (external / 'config.json').write_text('{}')
    (external / 'model.safetensors').write_bytes(b'fixture')
    monkeypatch.setattr(web, 'MODELS_DIR', tmp_path / 'bundle')
    monkeypatch.setenv('MSUB_MIMO_BF16_MODEL', str(external))
    mimo = next(m for m in web.model_catalog() if m['engine'] == 'mimo')
    variant = next(v for v in mimo['variants'] if 'BF16' in v['repo'])
    assert variant['localModel'] == str(external)
    assert variant['localModelAvailable']
    entry = next(m for m in web.list_models()['models'] if m['name'] == external.name)
    assert entry['installed'] and not entry['downloadable']
    assert entry['externalPath'] == str(external)
    web.delete_model(external.name)
    assert (external / 'model.safetensors').exists()


def test_unpaired_mimo_cache_keeps_local_download_available(tmp_path):
    name = "MiMo-V2.5-ASR-MLX-4bit"
    folder = tmp_path / "hub" / f"models--mlx-community--{name}" / "snapshots" / "revision"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")
    (folder / "model.safetensors").write_bytes(b"weights")
    entry = next(m for m in web.list_models()["models"] if m["name"] == name)
    model = next(m for m in web.model_catalog() if m["engine"] == "mimo")
    assert entry["downloadable"] and not entry["installed"]
    assert not model["localModelAvailable"]


def test_mimo_tokenizer_permission_checked_before_gpu_load(tmp_path, monkeypatch):
    from pathlib import Path
    from huz_subtitle.mimo_loader import load_mimo
    model = tmp_path / 'MiMo-V2.5-ASR-MLX-BF16'
    model.mkdir()
    (model / 'config.json').write_text('{"architectures":["MiMoV2ASRForCausalLM"]}')
    original = Path.read_bytes
    def denied(path):
        if path.parent.name == 'MiMo-Audio-Tokenizer':
            raise PermissionError('sandbox denied')
        return original(path)
    monkeypatch.setattr(Path, 'read_bytes', denied)
    with pytest.raises(PermissionError, match='Authorize the models folder'):
        load_mimo(model)


def test_mimo_repo_selection_resolves_external_local_model(tmp_path, monkeypatch):
    from huz_subtitle.mimo_loader import resolve_mimo_path
    repo = 'carloshuang1224/MiMo-V2.5-ASR-MLX-BF16'
    external = tmp_path / 'downloaded-model'
    external.mkdir()
    monkeypatch.setenv('MSUB_MIMO_BF16_MODEL', str(external))
    assert resolve_mimo_path(repo, tmp_path / 'bundle') == external
    monkeypatch.delenv('MSUB_MIMO_BF16_MODEL')
    with pytest.raises(FileNotFoundError, match='Select and authorize'):
        resolve_mimo_path(repo, tmp_path / 'bundle')
    local = tmp_path / 'MiMo-V2.5-ASR-MLX-BF16'
    local.mkdir()
    assert resolve_mimo_path(repo, tmp_path) == local
