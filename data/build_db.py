"""构建二手车成交数据库；原始 CSV 只读，输出覆盖重建。"""

import argparse
import json
from pathlib import Path
import re
import time

import duckdb
import numpy as np
import pandas as pd


RULE_COLUMNS = {
    'make_aliases': ['alias', 'make'],
    'makes': ['make', 'make_cn', 'make_tier', 'origin'],
    'body_types': ['body_raw', 'body_type'],
    'body_type_names': ['body_type', 'body_type_cn'],
    'seller_type_rules': ['priority', 'keyword', 'seller_type'],
    'regions': ['state', 'state_cn', 'region', 'region_cn', 'country'],
}
# 契约 2.1：匹配顺序 finance → manufacturer → rental → fleet → dealer，都不命中为 other。
SELLER_TYPES = ['finance', 'manufacturer', 'rental', 'fleet', 'dealer', 'other']
SALES_SCHEMA = '''sale_id INTEGER PRIMARY KEY, vin VARCHAR, year INTEGER, car_age INTEGER,
make VARCHAR REFERENCES makes(make), model VARCHAR, trim VARCHAR, body_raw VARCHAR,
body_type VARCHAR REFERENCES body_types(body_type), transmission VARCHAR,
state VARCHAR REFERENCES regions(state), condition DOUBLE, condition_raw DOUBLE,
odometer DOUBLE, color VARCHAR, interior VARCHAR, seller_id INTEGER REFERENCES sellers(seller_id),
mmr DOUBLE, selling_price DOUBLE, sale_date DATE'''
SALES_COLUMNS = [part.strip().split()[0] for part in SALES_SCHEMA.split(',')]
DIM_SCHEMAS = {
    'makes': 'make VARCHAR PRIMARY KEY, make_cn VARCHAR, make_tier VARCHAR, origin VARCHAR',
    'sellers': 'seller_id INTEGER PRIMARY KEY, seller_name VARCHAR, seller_key VARCHAR, seller_type VARCHAR, deal_count INTEGER',
    'regions': 'state VARCHAR PRIMARY KEY, state_cn VARCHAR, region VARCHAR, region_cn VARCHAR, country VARCHAR',
    'body_types': 'body_type VARCHAR PRIMARY KEY, body_type_cn VARCHAR',
    'meta': 'key VARCHAR PRIMARY KEY, value VARCHAR',
}
VIEW_SQL = '''CREATE VIEW sales_enriched AS
SELECT s.*,
       m.make_cn, m.make_tier, m.origin,
       se.seller_name, se.seller_type,
       r.state_cn, r.region, r.region_cn, r.country,
       b.body_type_cn,
       CAST(DATE_TRUNC('month', s.sale_date) AS DATE) AS sale_month,
       CAST(YEAR(s.sale_date) AS VARCHAR) || 'Q' || CAST(QUARTER(s.sale_date) AS VARCHAR) AS sale_quarter,
       CASE WHEN s.car_age <= 3 THEN '0-3'
            WHEN s.car_age <= 6 THEN '4-6'
            WHEN s.car_age <= 10 THEN '7-10'
            ELSE '11+' END AS car_age_bucket,
       CASE WHEN s.mmr > 0 THEN s.selling_price / s.mmr END AS premium_ratio
FROM sales s
LEFT JOIN makes m ON s.make = m.make
LEFT JOIN sellers se ON s.seller_id = se.seller_id
LEFT JOIN regions r ON s.state = r.state
LEFT JOIN body_types b ON s.body_type = b.body_type'''


def load_raw(path):
    return pd.read_csv(path, low_memory=False)


def load_rules(rules_dir):
    rules = {}
    for name, columns in RULE_COLUMNS.items():
        frame = pd.read_csv(Path(rules_dir) / f'{name}.csv')
        if frame.columns.tolist() != columns:
            raise ValueError(f'{name} 列必须为 {columns}')
        key = columns[0]
        if name != 'seller_type_rules' and (frame[key].isna().any() or frame[key].duplicated().any()):
            raise ValueError(f'{name}.{key} 必须非空且唯一')
        rules[name] = frame
    makes = rules['makes']
    if not makes.make_tier.isin(['luxury', 'mainstream', 'other']).all():
        raise ValueError('非法 make_tier')
    if not makes.origin.isin(['us', 'japan', 'korea', 'germany', 'uk', 'sweden', 'italy', 'other']).all():
        raise ValueError('非法 origin')
    _check_mapping(rules['make_aliases'].make, makes.make, '品牌规则目标')
    _check_mapping(rules['body_types'].body_type, rules['body_type_names'].body_type, '车身规则目标')
    _check_mapping(rules['seller_type_rules'].seller_type, SELLER_TYPES, '卖方类型')
    return rules


def _check_mapping(values, allowed, label):
    unknown = sorted(set(values.dropna()) - set(allowed))
    if unknown:
        raise ValueError(f'{label} 未覆盖取值: {unknown}')


def _changed(before, after):
    equal = before.astype('string').eq(after.astype('string')).fillna(False)
    return int((~(equal | (before.isna() & after.isna()))).sum())


def _canonical(values, keys):
    """先按频次降序，再按原始写法升序选代表，保证并列时稳定。"""
    counts = pd.DataFrame({'key': keys, 'value': values}).dropna()
    counts = counts.groupby(['key', 'value']).size().reset_index(name='count')
    winners = counts.sort_values(['count', 'value'], ascending=[False, True]).drop_duplicates('key')
    return keys.map(winners.set_index('key')['value'])


def clean_sales(df, rules):
    stats = {'before_rows': len(df), 'rules': {}}
    # 规则 1：只提取原字符串的日期部分，忽略时间与时区。
    date_text = df.saledate.astype('string').str.extract(r'^[A-Za-z]{3} ([A-Za-z]{3} \d{1,2} \d{4})\b')[0]
    dates = pd.to_datetime(date_text, format='%b %d %Y', errors='coerce')
    valid = dates.notna()
    stats['rules']['1'] = int((~valid).sum())
    df = df.loc[valid].copy().reset_index(drop=True)
    df['sale_date'] = dates.loc[valid].reset_index(drop=True)
    # 规则 2：未覆盖的非空品牌明确报错，原始缺失保持缺失。
    keys = df.make.astype('string').str.strip().str.lower()
    aliases = rules['make_aliases'].set_index('alias').make
    _check_mapping(keys, aliases.index, 'make')
    normalized = keys.map(aliases)
    stats['rules']['2'] = _changed(df.make, normalized)
    df['make'] = normalized
    # 规则 3：车型、配置按小写组选择众数，字典序打破并列。
    affected = pd.Series(False, index=df.index)
    for column in ['model', 'trim']:
        values = df[column].astype('string').str.strip()
        normalized = _canonical(values, values.str.lower())
        affected |= ~(df[column].astype('string').eq(normalized).fillna(False) | (df[column].isna() & normalized.isna()))
        df[column] = normalized
    stats['rules']['3'] = int(affected.sum())
    # 规则 4：仅映射九类；无法归类的保留 NULL。未收录在 body_types.csv 中的非空车身直接报错。
    df['body_raw'] = df.body.astype('string').str.lower()
    _check_mapping(df.body_raw, rules['body_types'].body_raw, 'body')
    df['body_type'] = df.body_raw.map(rules['body_types'].set_index('body_raw').body_type)
    stats['rules']['4'] = _changed(df.body, df.body_type)
    # 规则 5：只接受 automatic 和 manual。
    normalized = df.transmission.astype('string').str.lower()
    normalized = normalized.where(normalized.isin(['automatic', 'manual']))
    stats['rules']['5'] = _changed(df.transmission, normalized)
    df['transmission'] = normalized
    # 规则 6：州全部保留，遇到未覆盖代码直接报错。
    normalized = df.state.astype('string').str.lower()
    _check_mapping(normalized, rules['regions'].state, 'state')
    stats['rules']['6'] = _changed(df.state, normalized)
    df['state'] = normalized
    # 规则 7：严格按原始分值 <=5 乘十，其余保留。
    df['condition_raw'] = pd.to_numeric(df.condition, errors='raise')
    raw = df.condition_raw
    stats['condition_ranges'] = {'<=5': int(raw.le(5).sum()), '(5,10)': int((raw.gt(5) & raw.lt(10)).sum()), '>=10': int(raw.ge(10).sum())}
    df['condition'] = raw.where(raw.gt(5), raw * 10)
    stats['rules']['7'] = int(raw.le(5).sum())
    # 规则 8：里程单位仍为英里。
    df['odometer'] = pd.to_numeric(df.odometer, errors='raise')
    invalid = df.odometer.eq(999999) | df.odometer.le(0)
    stats['rules']['8'] = int(invalid.sum())
    df.loc[invalid, 'odometer'] = np.nan
    # 规则 9：颜色和内饰只转小写、替换破折号。
    affected = pd.Series(False, index=df.index)
    for column in ['color', 'interior']:
        normalized = df[column].astype('string').str.lower().replace('—', pd.NA)
        affected |= ~(df[column].astype('string').eq(normalized).fillna(False) | (df[column].isna() & normalized.isna()))
        df[column] = normalized
    stats['rules']['9'] = int(affected.sum())
    # 规则 10：价格原值保留，仅重命名数据源字段。
    df = df.rename(columns={'sellingprice': 'selling_price'})
    stats['rules']['10'] = 0
    # 规则 11：年款晚于成交年的车辆车龄为零。
    df['year'] = pd.to_numeric(df.year, errors='raise').astype('Int64')
    df['car_age'] = (df.sale_date.dt.year - df.year).clip(lower=0).astype('Int64')
    stats['rules']['11'] = int(df.car_age.notna().sum())
    # 规则 12：保留输入相对顺序和重复 VIN。
    df['sale_id'] = np.arange(1, len(df) + 1)
    stats['rules']['12'] = len(df)
    stats['after_rows'] = len(df)
    return df, stats


def build_sellers(df, rules):
    names = df.seller.astype('string')
    keys = names.str.lower().str.replace(r'[^a-z0-9]', ' ', regex=True).str.replace(r'\s+', ' ', regex=True).str.strip()
    # 缺失卖方保持空外键，不虚构卖方名称。
    representatives = _canonical(names, keys)
    sellers = pd.DataFrame({'seller_key': keys, 'seller_name': representatives}).dropna()
    sellers = sellers.groupby(['seller_key', 'seller_name']).size().reset_index(name='deal_count')
    sellers = sellers.sort_values(['deal_count', 'seller_key'], ascending=[False, True]).reset_index(drop=True)
    sellers['seller_id'] = np.arange(1, len(sellers) + 1)
    sellers['seller_type'] = 'other'
    for rule in rules['seller_type_rules'].sort_values('priority', kind='stable').itertuples():
        # 整词匹配；多词关键词（如 wells fargo）按整词短语匹配，seller_key 中词与词之间只有一个空格。
        matches = sellers.seller_key.str.contains(r'\b' + re.escape(rule.keyword) + r'\b', regex=True)
        sellers.loc[matches & sellers.seller_type.eq('other'), 'seller_type'] = rule.seller_type
    df['seller_id'] = keys.map(sellers.set_index('seller_key').seller_id).astype('Int64')
    return sellers[['seller_id', 'seller_name', 'seller_key', 'seller_type', 'deal_count']]


def compute_meta(df):
    if df.empty:
        raise ValueError('没有有效成交日期，无法建立数据覆盖元信息')
    dates = pd.to_datetime(df.sale_date)
    periods = dates.dt.to_period('W-SUN')
    weeks = pd.period_range(periods.min(), periods.max(), freq='W-SUN')
    counts = periods.value_counts().reindex(weeks, fill_value=0)
    # 契约 3.4（v1.4）：阈值 = 全部周（含 0 行周）行数的 90 分位数 × 10%。
    sparse = counts < counts.quantile(0.9) * 0.1
    intervals = []
    for week in counts.index[sparse]:
        start = max(week.start_time, dates.min()).date()
        end = min(week.end_time.normalize(), dates.max()).date()
        if intervals and start <= pd.Timestamp(intervals[-1]['end']).date() + pd.Timedelta(days=1):
            intervals[-1]['end'] = end.isoformat()
        else:
            intervals.append({'start': start.isoformat(), 'end': end.isoformat()})
    values = {'data_min_date': dates.min().date().isoformat(), 'data_max_date': dates.max().date().isoformat(),
              'sparse_periods': json.dumps(intervals), 'row_count': str(len(df)), 'source_file': df.attrs.get('source_file', '')}
    return pd.DataFrame(list(values.items()), columns=['key', 'value'])


def write_duckdb(tables, db_path):
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 写入前先校验，避免规则错误时删除现有库。
    for column, table, key in [('make', 'makes', 'make'), ('state', 'regions', 'state'),
                                ('body_type', 'body_types', 'body_type'), ('seller_id', 'sellers', 'seller_id')]:
        dim = tables[table]
        if dim[key].isna().any() or dim[key].duplicated().any():
            raise ValueError(f'{table}.{key} 主键不唯一或为空')
        _check_mapping(tables['sales'][column], dim[key], column)
    path.unlink(missing_ok=True)
    with duckdb.connect(str(path)) as con:
        con.begin()
        for name, schema in {**DIM_SCHEMAS, 'sales': SALES_SCHEMA}.items():
            con.execute(f'CREATE TABLE {name} ({schema})')
            frame = tables[name][SALES_COLUMNS] if name == 'sales' else tables[name]
            con.register('input_frame', frame)
            con.execute(f'INSERT INTO {name} SELECT * FROM input_frame')
            con.unregister('input_frame')
        con.execute(VIEW_SQL)
        expected = set(DIM_SCHEMAS) | {'sales', 'sales_enriched'}
        assert expected <= {r[0] for r in con.execute('SHOW TABLES').fetchall()}
        assert con.execute('SELECT COUNT(*) FROM sales_enriched').fetchone()[0] == len(tables['sales'])
        con.commit()


def _table(frame):
    def cell(value):
        return str(value).replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')
    rows = ['| ' + ' | '.join(frame.columns) + ' |', '| ' + ' | '.join(['---'] * len(frame.columns)) + ' |']
    rows += ['| ' + ' | '.join(cell(v) for v in row) + ' |' for row in frame.itertuples(index=False, name=None)]
    return '\n'.join(rows)


def _distribution(values, labels):
    counts = values.value_counts(dropna=False)
    rows = [(label, int(counts.get(label, 0))) for label in labels]
    rows.append(('NULL', int(values.isna().sum())))
    return pd.DataFrame(rows, columns=['类别', '成交行数'])


def render_build_report(stats):
    tables = stats['tables']
    sales = tables['sales']
    sellers = tables['sellers']
    makes = tables['makes']
    regions = tables['regions']
    seller_counts = sellers.groupby('seller_type').agg(成交行数=('deal_count', 'sum'), 卖方数=('seller_id', 'count')).reindex(SELLER_TYPES, fill_value=0).reset_index()
    tiers = sales.make.map(makes.set_index('make').make_tier)
    region = sales.state.map(regions.set_index('state').region)
    top_makes = sales.make.value_counts().head(20).rename_axis('make').reset_index(name='deal_count').merge(makes[['make', 'make_tier']], on='make')
    sections = ['# 数据构建报告', f"清洗前：{stats['before_rows']} 行；清洗后：{stats['after_rows']} 行。",
                '## 清洗规则影响行数', '规则 1 计丢弃行；规则 2–9 计值改变行（新建 body_type 与原 body 比较）；规则 10 不改价格；规则 11–12 计新增有效字段行。各规则在前序清洗结果上统计，不能相加作为去重总数。',
                _table(pd.DataFrame(stats['rules'].items(), columns=['规则', '影响行数'])),
                '## 原始车况分段', _table(pd.DataFrame(stats['condition_ranges'].items(), columns=['condition_raw', '行数'])),
                '## 车身类型', _table(_distribution(sales.body_type, tables['body_types'].body_type)),
                '## 卖方类型', _table(seller_counts), f"缺失卖方成交行数：{int(sales.seller_id.isna().sum())}",
                '## 成交量前 50 卖方', _table(sellers.head(50)[['seller_name', 'seller_type', 'deal_count']]),
                '## 品牌档次', _table(_distribution(tiers, ['luxury', 'mainstream', 'other'])),
                '## 成交量前 20 品牌', _table(top_makes),
                '## 大区', _table(_distribution(region, ['northeast', 'midwest', 'south', 'west', 'canada', 'territory'])),
                '## 加拿大州/省（规则覆盖，含本次成交行数）',
                _table(regions.loc[regions.country.eq('CA')].assign(deal_count=lambda x: x.state.map(sales.state.value_counts()).fillna(0).astype(int))),
                '## 全部 meta', _table(tables['meta'])]
    return '\n\n'.join(sections) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', default='data/raw/car_prices.csv')
    parser.add_argument('--db', default='data/car_sales.duckdb')
    args = parser.parse_args()
    started = time.perf_counter()
    rules = load_rules(Path(__file__).resolve().parent / 'rules')
    df, stats = clean_sales(load_raw(args.input), rules)
    sellers = build_sellers(df, rules)
    # 契约 2.1（v1.5）：source_file 只记文件名，不含本机路径。
    df.attrs['source_file'] = Path(args.input).name
    tables = {'sales': df, 'sellers': sellers, 'makes': rules['makes'], 'regions': rules['regions'],
              'body_types': rules['body_type_names'], 'meta': compute_meta(df)}
    write_duckdb(tables, args.db)
    stats['tables'] = tables
    output = Path('reports/build_report.md')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_build_report(stats), encoding='utf-8')
    print(f"构建完成：{len(df)} 行，耗时 {time.perf_counter() - started:.2f} 秒，数据库 {args.db}，报告 {output}")


if __name__ == '__main__':
    main()
