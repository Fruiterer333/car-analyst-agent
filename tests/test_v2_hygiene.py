"""车辆拍卖领域数据代码的文本读写编码检查。"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_text_io_has_explicit_encoding():
    paths = [
        *ROOT.glob("data/v2/*.py"),
        *ROOT.glob("tests/test_v2_*.py"),
        ROOT / "tests/v2_support.py",
    ]
    missing = []
    for path in sorted(paths):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute):
                name = node.func.attr
                mode_index = 0
            elif isinstance(node.func, ast.Name):
                name = node.func.id
                mode_index = 1
            else:
                continue
            if name not in {"read_text", "write_text", "open"}:
                continue
            if name == "open":
                mode = next((key.value for key in node.keywords if key.arg == "mode"), None)
                if mode is None:
                    mode = node.args[mode_index] if len(node.args) > mode_index else ast.Constant(value="r")
                if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value:
                    continue
            if not any(key.arg == "encoding" for key in node.keywords):
                missing.append(f"{path.relative_to(ROOT)}:{node.lineno}: {name}")
    assert not missing, "文本读写缺少 encoding 参数：\n" + "\n".join(missing)
