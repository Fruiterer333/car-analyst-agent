"""只读归档覆盖率；输出不写入 runs。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.followup import PREDICATE, parse_time, snapshot


def inspect(archive, bounds):
    rows = []
    for path in sorted(Path(archive).rglob('tool_calls.jsonl')):
        for line_number, line in enumerate(path.read_text().splitlines(), 1):
            item = json.loads(line)
            sql = item.get('args', {}).get('sql', '')
            if item.get('tool') != 'run_sql' or item.get('ok') is not True or not PREDICATE.search(sql):
                continue
            interval, reason, _ = parse_time(sql, bounds)
            state = dict(data_context=bounds, steps=[dict(item, phase='execute', index=line_number)],
                         draft={}, answer={})
            unverified = snapshot('preview', '', state)['time'] is None if reason else False
            rows.append(dict(path=str(path), line=line_number, sql=sql, interval=interval,
                             reason=reason, failure_unverified=unverified))
    counts = Counter(row['reason'] or 'parsed' for row in rows)
    failed = [r for r in rows if r['reason']]
    return dict(total=len(rows), parsed=counts['parsed'], coverage=counts['parsed']/len(rows),
                failures=dict(counts), failed_unverified=sum(r['failure_unverified'] for r in failed),
                failed_total=len(failed), rows=rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive'); parser.add_argument('output')
    args = parser.parse_args()
    result = inspect(args.archive, dict(data_min_date='2014-01-01', data_max_date='2015-07-21'))
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='rows'}, ensure_ascii=False, indent=2))
