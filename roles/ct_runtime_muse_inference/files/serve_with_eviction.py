"""Run Muse's CUDA server with its built-in idle session eviction policy."""

from pathlib import Path
import sys

from muse_inference.config import Settings, config_overrides, load_settings
from muse_inference.download import default_model
from muse_inference.runtime import resolve_model, serve


def main(config_path):
    overrides = config_overrides(config_path)
    defaults = {}
    if overrides.get("model"):
        path = Path(overrides["model"])
    else:
        selection = default_model()
        if selection is None:
            raise ValueError("No Muse model selected. Run muse-inference pull first.")
        path = selection.path
        # Keep the catalog's tokenizer and CUDA profile. A .pte embeds its draft.
        defaults = selection.model_dump(
            include=set(Settings.model_fields) - {"dflash_draft"}, exclude_none=True
        )
    model = resolve_model(path)
    if model.suffix != ".pte":
        raise ValueError("Idle session eviction in this role requires a CUDA .pte export.")
    settings = load_settings(overrides, model_defaults=defaults)
    # The 0.1.0rc7 standalone CLI does not expose this option. Use the same
    # runtime hook as Muse's agent launcher without starting a client in the CT.
    serve(model, settings, evict_idle_sessions=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
