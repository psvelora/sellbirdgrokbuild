"""sellbird.local.yaml overlays sellbird.yaml instead of replacing it."""

from sellbird.config import SellbirdConfig, load_config

BASE = {
    "persona": {"name": "H", "company": "A", "role": "B", "email": "e", "linkedin": "", "tone": "t"},
    "product": {"name": "P", "description": "D", "pricing": "$1", "key_benefits": [],
                "objection_responses": {}},
    "icp": {"industries": [], "company_size": "", "titles": [], "geography": []},
}


def test_local_brain_overlay_keeps_template_sections(tmp_path, monkeypatch):
    template = tmp_path / "sellbird.yaml"
    template.write_text(
        __import__("yaml").safe_dump({**BASE, "brain": {"provider": "claude"}}, sort_keys=False)
    )
    local = tmp_path / "sellbird.local.yaml"
    local.write_text(
        __import__("yaml").safe_dump(
            {"brain": {"provider": "grok", "model": "grok-4.7"}}, sort_keys=False
        )
    )
    monkeypatch.chdir(tmp_path)
    cfg = load_config(str(local))
    assert cfg.brain.provider == "grok"
    assert cfg.brain.model == "grok-4.7"
    assert cfg.persona.name == "H"
    assert isinstance(cfg, SellbirdConfig)