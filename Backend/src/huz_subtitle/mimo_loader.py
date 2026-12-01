"""Isolated MiMo adapter; leaves the installed mlx_audio and other engines intact."""
import json
import os
from pathlib import Path


def resolve_mimo_path(model_id, models_dir):
    """Resolve known catalog IDs locally; never silently download a second model."""
    variants = {
        "carloshuang1224/MiMo-V2.5-ASR-MLX-BF16": ("MSUB_MIMO_BF16_MODEL", "MiMo-V2.5-ASR-MLX-BF16"),
        "mlx-community/MiMo-V2.5-ASR-MLX-4bit": ("MSUB_MIMO_MODEL", "MiMo-V2.5-ASR-MLX-4bit"),
    }
    if str(model_id) in variants:
        key, name = variants[str(model_id)]
        path = Path(os.environ.get(key) or Path(models_dir) / name).expanduser()
        if not path.is_dir():
            raise FileNotFoundError(f"Local MiMo model unavailable: {path}. Select and authorize its models folder in MSub.")
        return path
    return Path(model_id).expanduser()


def load_mimo(model_path):
    path = Path(model_path).expanduser().resolve()
    config = json.loads((path / 'config.json').read_text())
    if config.get('architectures') != ['MiMoV2ASRForCausalLM']:
        raise ValueError('Not a supported MiMo ASR checkpoint')
    tokenizer = path.parent / 'MiMo-Audio-Tokenizer'
    try:
        # Probe before allocating the 16 GB ASR model. Metadata visibility alone
        # does not establish read permission in the macOS app sandbox.
        (tokenizer / 'config.json').read_bytes()
    except PermissionError as exc:
        raise PermissionError(
            f'MiMo audio tokenizer is not readable: {tokenizer}. '
            'Authorize the models folder containing both the ASR model and '
            'MiMo-Audio-Tokenizer in MSub, then restart the backend.'
        ) from exc
    except FileNotFoundError as exc:
        raise FileNotFoundError('Install MiMo-Audio-Tokenizer beside the ASR model') from exc

    import mlx.core as mx
    from .vendor.mimo_v2_asr import Model, ModelConfig

    class LocalModel(Model):
        @staticmethod
        def _resolve_audio_tokenizer_dir(_):
            return tokenizer

    model = LocalModel(ModelConfig.from_dict(config))
    if config.get('quantization') or config.get('quantization_config'):
        model.load_weights_from_path(path, config=config)
    else:
        weights = {}
        for shard in sorted(path.glob('model*.safetensors')):
            weights.update(mx.load(str(shard)))
        if not weights:
            raise ValueError('MiMo weights missing')
        model.model.load_weights(list(weights.items()), strict=True)
        del weights
        mx.eval(model.model.parameters())
    model = LocalModel.post_load_hook(model, path)
    model.eval()
    return model
