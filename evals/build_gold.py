"""只读执行参考程序，失败题不进入输出。"""
import argparse
from collections import Counter
from decimal import Decimal
import importlib
import json
from pathlib import Path
import unicodedata
import duckdb
from evals.schema import Task


def question_key(text):
    return ''.join(c for c in text if not c.isspace() and not unicodedata.category(c).startswith('P'))


def query(sql, db, columns=False, *, dataset='v1'):
    """执行参考 SQL；columns=True 时同时返回列名（小写）。"""
    # 固定聚合的归并顺序，避免并行 AVG 及分组输出随调度变化。
    settings = {'threads': '1', 'enable_external_access': 'false', 'autoinstall_known_extensions': 'false',
                'autoload_known_extensions': 'false', 'lock_configuration': 'true'}
    with duckdb.connect(str(db), read_only=True, config=settings) as conn:
        statements = conn.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise ValueError('只允许单条 SELECT/WITH 查询')
        # 在空目录解析来源，避免实际数据库把视图展开成底层表。
        with duckdb.connect(':memory:', config=settings) as parser:
            tables = parser.get_table_names(sql)
            if dataset == 'v2':
                from dataset.v2_assembler import BUSINESS_TABLES
                if not tables or not tables <= BUSINESS_TABLES:
                    raise ValueError('参考 SQL 只允许查询八张业务表')
            elif dataset != 'v1':
                raise ValueError(f'不支持的数据集：{dataset}')
            elif tables != {'sales_enriched'}:
                raise ValueError('参考 SQL 只允许查询 sales_enriched')
        cursor = conn.execute(sql)
        rows = cursor.fetchall()
        return (rows, [d[0].lower() for d in cursor.description]) if columns else rows


def plain(value):
    # DuckDB 对 `COUNT(*) * 1.0`、小数常量等返回 Decimal，JSON 无法序列化；统一转为 float。
    return float(value) if isinstance(value, Decimal) else value


def split_aliases(value):
    return [a.strip() for a in str(value).split('|') if a.strip()] if value is not None else []


def compute(gold, db, *, dataset='v1'):
    if gold.type == 'composite':
        # v1.19：每个 part 各自执行参考 SQL / Python；任一 part 失败整题进入错误报告。
        parts = []
        for index, part in enumerate(gold.parts, 1):
            try:
                parts.append(compute(part, db, dataset=dataset))
            except Exception as exc:
                raise ValueError(f'part {index}（{part.type}）：{exc}') from exc
        return {'parts': parts}
    if gold.reference_sql:
        raw, columns = query(gold.reference_sql, db, columns=True, dataset=dataset)
        rows = [tuple(plain(v) for v in row) for row in raw]
        if not rows:
            raise ValueError('空结果')
        if gold.type == 'value':
            if len(rows) != 1 or len(rows[0]) != 1 or rows[0][0] is None:
                raise ValueError('value 结果形状须为单行单列非空数值')
            return {'value': rows[0][0]}
        if gold.type == 'values':
            if any(len(row) != 2 or row[1] is None for row in rows):
                raise ValueError('values 结果须为 label、value 两列')
            return {'items': [{'label': str(a), 'value': b} for a, b in rows]}
        # v1.19：label 取 label 列（没有时取第一列）；有 aliases 列时按 '|' 拆分，与手写别名合并去重。
        label_at = columns.index('label') if 'label' in columns else 0
        alias_at = columns.index('aliases') if 'aliases' in columns else None
        written = {i.label: i.aliases for i in gold.items}
        items = []
        for row in rows:
            if row[label_at] is None:
                continue
            label = str(row[label_at])
            found = split_aliases(row[alias_at]) if alias_at is not None else []
            items.append({'label': label, 'aliases': list(dict.fromkeys([*written.get(label, []), *found]))})
        return {'items': items}
    if gold.reference_py:
        module, function = gold.reference_py.split(':', 1)
        result = getattr(importlib.import_module(module), function)(str(db))
        if result is None or result == []:
            raise ValueError('空结果')
        return {'value' if gold.type == 'value' else 'items': result}
    raise ValueError('缺少 reference_sql/reference_py')


def verify_database(db):
    """按主键行内容核对车辆拍卖领域八表的冻结参考摘要。"""
    from data.v2.database import TABLE_KEYS
    from data.v2.foundation import table_hash
    root = Path(__file__).resolve().parents[1]
    expected = json.loads((root / 'data/v2/golden_hashes.json').read_text(encoding='utf-8'))['table_hashes']
    with duckdb.connect(str(db), read_only=True, config={'threads': 1}) as conn:
        actual = {name: table_hash(conn.execute(f'SELECT * FROM {name} ORDER BY {key}').fetchdf(), key)
                  for name, key in TABLE_KEYS.items()}
    if actual != expected:
        changed = [name for name in expected if actual.get(name) != expected[name]]
        raise ValueError(f'数据库与 golden 不一致：{", ".join(changed)}')
    return actual


def build_gold(tasks, out, db='data/car_sales.duckdb', reports_dir='reports/gold_build', *, dataset='v1'):
    if dataset == 'v2':
        if reports_dir == 'reports/gold_build':
            reports_dir = 'reports/v2/gold_build'
        root = Path(__file__).resolve().parents[1]
        destination = Path(out).resolve()
        if not any(destination.is_relative_to(root / directory) for directory in ('evals/tasks_v2', 'reports')):
            raise ValueError('多表参考答案输出必须位于 evals/tasks_v2/ 或 reports/ 下')
        verify_database(db)
    elif dataset != 'v1':
        raise ValueError(f'不支持的数据集：{dataset}')
    seen, ids, output, errors = set(), set(), [], []
    categories, tags = Counter(), Counter()
    duplicates = 0
    for index, line in enumerate(Path(tasks).read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip():
            continue
        raw = {}
        try:
            raw = json.loads(line)
            task = Task.model_validate(raw)
            key = question_key(task.question)
            if key in seen or task.task_id in ids:
                duplicates += 1
                raise ValueError('重复题（只保留首次出现）')
            seen.add(key)
            ids.add(task.task_id)
            if task.gold.type == 'composite':
                # 只把每个 part 算出的数值写回原 part，其余字段保持原样。
                for written, computed in zip(raw['gold']['parts'], compute(task.gold, db, dataset=dataset)['parts']):
                    written.update(computed)
            elif task.gold.type not in ('clarify', 'rubric'):
                raw['gold'].update(compute(task.gold, db, dataset=dataset))
            Task.model_validate(raw).ready()
            # 在本题的 try 内先序列化一次：任何无法写入 JSON 的结果只让这一题失败，不影响整批输出。
            line = json.dumps(raw, ensure_ascii=False, allow_nan=False)
            output.append(line)
            categories[task.category] += 1
            tags.update(task.tags)
        except Exception as exc:
            record = raw if isinstance(raw, dict) else {}
            gold = record.get('gold') if isinstance(record.get('gold'), dict) else {}
            parts = gold.get('parts') if isinstance(gold.get('parts'), list) else []
            sql = gold.get('reference_sql') or '\n'.join(f"-- part {i}\n{part.get('reference_sql') or ''}"
                                                           for i, part in enumerate(parts, 1) if isinstance(part, dict))
            errors.append({'task_id': record.get('task_id', f'line:{index}'), 'reason': str(exc), 'sql': sql or None})
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(''.join(line + '\n' for line in output), encoding='utf-8')
    summary = dict(success=len(output), failed=len(errors) - duplicates, duplicates=duplicates,
                   categories=dict(categories), tags=dict(tags))
    directory = Path(reports_dir)
    directory.mkdir(parents=True, exist_ok=True)
    report = '# 参考答案构建\n\n' + json.dumps(summary, ensure_ascii=False) + '\n'
    for error in errors:
        report += f"\n- {error['task_id']}: {error['reason']}\n\n```sql\n{error['sql'] or ''}\n```\n"
    (directory / f'{out.stem}_errors.md').write_text(report, encoding='utf-8')
    return summary


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--tasks', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--db', default='data/car_sales.duckdb')
    p.add_argument('--dataset', choices=['v1', 'v2'], default='v1')
    args = p.parse_args()
    db = 'data/car_auction_v2.duckdb' if args.dataset == 'v2' and args.db == 'data/car_sales.duckdb' else args.db
    print(json.dumps(build_gold(args.tasks, args.out, db, dataset=args.dataset), ensure_ascii=False))


if __name__ == '__main__':
    main()
