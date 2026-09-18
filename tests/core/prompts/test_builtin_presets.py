from __future__ import annotations

import pytest

from austere.core.prompts.presets import BUILTIN_PROMPT_PRESETS
from austere.core.prompts.profiles import contract_layer_violations, custom_profile


@pytest.mark.parametrize("name", ["security", "intelligence"])
def test_shipped_persona_is_readable_and_keeps_framework_contracts(name):
    preset = BUILTIN_PROMPT_PRESETS[name]
    content = preset.path.read_text(encoding="utf-8")
    profile = custom_profile(content, name=name, source=str(preset.path))

    assert preset.description.strip()
    assert content.strip()
    assert profile.name == name
    assert profile.layers[1].content == content
    assert contract_layer_violations(profile) == ()


def test_shipped_catalog_does_not_publish_optional_security_ultra():
    assert set(BUILTIN_PROMPT_PRESETS) == {"security", "intelligence"}
