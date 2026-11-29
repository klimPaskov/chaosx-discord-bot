"""/admin event-improvement runs on the direct model path with inlined sources (no Hermes CLI on the host)."""

from pathlib import Path

from chaosx_bot.event_note_ops import build_admin_event_improvement_prompt


def test_direct_prompt_inlines_sources_and_drops_the_crawl(tmp_path: Path):
    note = tmp_path / "167 The Second Coming.md"
    kwargs = dict(event_id=167, note_path=note, existing_note="# The Second Coming\nRough idea.", vault_path=tmp_path)
    agent = build_admin_event_improvement_prompt(**kwargs)
    assert "inspect the standalone Chaos Redux vault" in agent and "## Reference material" not in agent
    direct = build_admin_event_improvement_prompt(**kwargs, reference_context="### Existing event notes\n- 001 X")
    assert "inspect the standalone Chaos Redux vault" not in direct
    assert "This run has no tools" in direct
    assert direct.rstrip().endswith("- 001 X")
    assert "--- BEGIN EXISTING EVENT NOTE ---" in direct and "Rough idea." in direct
