"""车辆拍卖领域查询矩阵的固定文本摘要。"""

import json
from pathlib import Path

from v2_matrix import digest
from v2_small_db import golden_v2


def test_matrix_digest(golden_v2):
    expected = json.loads((Path(__file__).parent / 'fixtures/v2_matrix/matrix_sha256.json').read_text(encoding='utf-8'))
    assert digest(golden_v2) == expected
    assert expected['count'] == 1130
