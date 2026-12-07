import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_app_notes.py"


def load_script():
    spec = importlib.util.spec_from_file_location("build_app_notes", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_renamed_product_uses_its_product_name_in_the_title(tmp_path):
    notes = load_script()
    root = tmp_path / "HOI4-Mod-Setup"
    root.mkdir()
    (root / "main.rs").write_text('const P: &str = "/usr/bin/node";\n', encoding="utf-8")

    note = notes.build_note("mod-setup", root)

    assert note.splitlines()[0] == "# HOI4 Agentic Setup (repo HOI4-Mod-Setup) — how it actually behaves"
    assert "HOI4 Mod Setup" not in note


def test_other_repos_keep_their_slug_title(tmp_path):
    notes = load_script()
    root = tmp_path / "hoi4-agent-tools"
    root.mkdir()

    assert notes.build_note("agent-tools", root).splitlines()[0] == "# hoi4-agent-tools — how it actually behaves"
