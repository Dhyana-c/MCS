"""Keep the design guide's offline walkthrough executable."""

import runpy
from pathlib import Path


def test_offline_design_walkthrough(capsys, monkeypatch):
    monkeypatch.setenv("MCS_NO_DOTENV", "1")
    example = Path(__file__).resolve().parents[1] / "examples" / "inspect_memory.py"
    runpy.run_path(str(example), run_name="__main__")
    output = capsys.readouterr().out
    assert "实体 3，事实 3，事件 1，待补 1" in output
    assert "周岚在航运部任职" in output
    assert "航运部隶属云港公司" in output
    assert "2025-06-12" in output
    assert "重复写入跳过 True" in output
