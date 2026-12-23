"""构造 CSV 验证清洗、关联、重建；集成测试才读取真实构建产物。"""
import importlib.util
from pathlib import Path
import json
import re
import shutil
import sys

import duckdb
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location('build_db', ROOT / 'data/build_db.py')
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


@pytest.fixture
def rules(tmp_path):
    shutil.copytree(ROOT / 'data/rules', tmp_path / 'rules')
    return build.load_rules(tmp_path / 'rules')


@pytest.fixture
def raw_csv(tmp_path):
    frame = pd.DataFrame({
        'year': [2015] * 8, 'make': ['vw', 'Volkswagen', 'Toyota', 'Ford', 'Toyota', 'Toyota', 'Toyota', 'Toyota'],
        'model': ['Golf', 'golf', 'Camry', 'Focus', 'camry', 'Camry', 'Camry', 'Camry'],
        'trim': ['SE', 'se', 'XLE', 'S', 'XLE', 'XLE', 'XLE', 'XLE'],
        'body': ['suv', 'SUV', 'Crew Cab', 'Navitgation', 'Sedan', 'Sedan', 'Sedan', 'Sedan'],
        'transmission': ['automatic', 'sedan'] + ['manual'] * 6,
        'vin': ['same-vin'] * 8, 'state': ['fl', 'pr', 'on', 'ca', 'fl', 'fl', 'fl', 'fl'],
        'condition': [3.5, 42, 1, None, 7, 1.5, 5, 20],
        'odometer': [999999, 0, -1, 100, 200, 300, 400, 500],
        'color': ['—'] + ['White'] * 7, 'interior': ['—'] + ['Black'] * 7,
        'seller': ['nissan-infiniti lt', 'nissan infiniti lt', 'ford motor credit company llc',
                   'lt dealer company', 'salt motors', 'hertz credit', 'fleet cars', 'other seller'],
        'mmr': [100] * 6 + [0, None], 'sellingprice': [1, 100, 150, 50, 100, 200, 1, 3],
        'saledate': ['Tue Dec 16 2014 23:30:00 GMT-0800 (PST)', 'Tue Jul 21 2015 10:00:00 GMT+1200',
                     'Sun Feb 01 2015 10:00:00 GMT-0800', 'Wed Apr 01 2015 10:00:00',
                     'bad', 'Tue Jun 30 2015 10:00:00', 'Tue Jun 30 2015 10:00:00', None],
    })
    path = tmp_path / 'small.csv'
    frame.to_csv(path, index=False)
    return path


def make_tables(raw_csv, rules):
    sales, stats = build.clean_sales(build.load_raw(raw_csv), rules)
    sellers = build.build_sellers(sales, rules)
    sales.attrs['source_file'] = str(raw_csv)
    tables = dict(sales=sales, sellers=sellers, makes=rules['makes'], regions=rules['regions'],
                  body_types=rules['body_type_names'], meta=build.compute_meta(sales))
    return tables, stats


@pytest.fixture
def small_db(tmp_path, raw_csv, rules):
    tables, stats = make_tables(raw_csv, rules)
    path = tmp_path / 'small.duckdb'
    build.write_duckdb(tables, path)
    return path


def test_clean_rules_and_input_unchanged(raw_csv, rules):
    before = raw_csv.read_bytes()
    raw = build.load_raw(raw_csv)
    original = raw.copy(deep=True)
    sales, stats = build.clean_sales(raw, rules)
    assert len(sales) == 6
    assert sales.sale_id.tolist() == list(range(1, 7))
    assert sales.vin.nunique() == 1  # 不按 VIN 去重。
    assert sales.make.iloc[:2].tolist() == ['Volkswagen', 'Volkswagen']
    assert sales.body_type.iloc[:3].tolist() == ['SUV', 'SUV', 'Pickup']
    assert pd.isna(sales.body_type.iloc[3])
    assert sales.condition.iloc[:3].tolist() == [35, 42, 10]
    assert pd.isna(sales.condition.iloc[3])
    assert sales.odometer.iloc[:3].isna().all()
    assert pd.isna(sales.color.iloc[0]) and pd.isna(sales.interior.iloc[0])
    assert pd.isna(sales.transmission.iloc[1])
    assert sales.car_age.iloc[0] == 0
    assert sales.sale_date.iloc[0] == pd.Timestamp('2014-12-16')
    assert sales.model.iloc[:2].tolist() == ['Golf', 'Golf']
    assert sales.trim.iloc[:2].tolist() == ['SE', 'SE']
    assert sales.selling_price.iloc[0] == 1
    assert stats['rules']['1'] == 2
    assert stats['condition_ranges'] == {'<=5': 4, '(5,10)': 0, '>=10': 1}
    assert set(stats['rules']) == {str(n) for n in range(1, 13)}
    pd.testing.assert_frame_equal(raw, original)
    assert raw_csv.read_bytes() == before


def test_seller_merge_ties_priority_and_whole_words(raw_csv, rules):
    tables, _ = make_tables(raw_csv, rules)
    sales, sellers = tables['sales'], tables['sellers']
    assert sales.seller_id.iloc[0] == sales.seller_id.iloc[1]
    nissan = sellers.set_index('seller_key').loc['nissan infiniti lt']
    assert nissan.seller_name == 'nissan infiniti lt'  # 空格的字典序小于连字符。
    assert nissan.seller_type == 'finance'
    types = sellers.set_index('seller_key').seller_type
    assert types['ford motor credit company llc'] == 'finance'
    assert types['lt dealer company'] == 'finance'  # lt 无需在名称末尾。
    assert types['hertz credit'] == 'finance'  # v1.4：finance 优先于 rental。
    assert sellers.deal_count.tolist() == sorted(sellers.deal_count, reverse=True)
    extra = pd.DataFrame({'seller': ['salt motors', 'unmatched', 'FLEET cars', None]})
    result = build.build_sellers(extra, rules).set_index('seller_key')
    assert result.loc['salt motors', 'seller_type'] == 'dealer'  # salt 不能命中 lt。
    assert result.loc['unmatched', 'seller_type'] == 'other'
    assert result.loc['fleet cars', 'seller_type'] == 'fleet'
    assert pd.isna(extra.seller_id.iloc[-1])


def test_foreign_keys_view_and_repeat_build(tmp_path, raw_csv, rules):
    tables, stats = make_tables(raw_csv, rules)
    path = tmp_path / 'repeat.duckdb'
    results = []
    for _ in range(2):
        build.write_duckdb(tables, path)
        with duckdb.connect(str(path)) as con:
            results.append(con.execute('SELECT * FROM sales ORDER BY sale_id').fetchall())
            assert con.execute('SELECT COUNT(*) FROM sales_enriched').fetchone()[0] == len(tables['sales'])
            for key, dim in [('make', 'makes'), ('state', 'regions'), ('body_type', 'body_types'), ('seller_id', 'sellers')]:
                assert con.execute(f'SELECT COUNT(*) FROM sales s LEFT JOIN {dim} d USING ({key}) WHERE s.{key} IS NOT NULL AND d.{key} IS NULL').fetchone()[0] == 0
            assert con.execute("SELECT region, country FROM regions WHERE state='pr'").fetchone() == ('territory', 'US')
            assert con.execute('SELECT premium_ratio FROM sales_enriched WHERE mmr=0').fetchone()[0] is None
            assert [r[0] for r in con.execute('DESCRIBE sales').fetchall()] == build.SALES_COLUMNS
    assert results[0] == results[1]
    report = build.render_build_report(dict(stats, tables=tables))
    for text in ['清洗前：8', '清洗后：6', '前 50', '前 20', 'sparse_periods', 'territory']:
        assert text in report


def test_full_pipeline_twice_from_csv_is_identical(tmp_path, raw_csv, rules):
    # 验收 10：从同一 CSV 完整清洗、归并、写库两次，所有表逐行相同（不只是同一份内存表写两次）。
    contents = []
    for run in range(2):
        tables, _ = make_tables(raw_csv, rules)
        path = tmp_path / f'run{run}.duckdb'
        build.write_duckdb(tables, path)
        with duckdb.connect(str(path)) as con:
            contents.append({name: con.execute(f'SELECT * FROM {name} ORDER BY ALL').fetchall()
                             for name in ['sales', 'sellers', 'makes', 'regions', 'body_types', 'meta']})
    assert contents[0] == contents[1]


@pytest.mark.parametrize('counts,expected', [
    # 验收 11：正常周中间夹两周只有 1 行（或 0 行），合并为一个稀疏区间。
    ([100, 100, 1, 1, 100, 100], [{'start': '2015-01-19', 'end': '2015-02-01'}]),
    ([100, 100, 0, 0, 100, 100], [{'start': '2015-01-19', 'end': '2015-02-01'}]),
    # 稀疏周多时：旧规则（非空周中位数 60 × 5% = 3）只能标出 1 行的周；
    # 新规则（全部周 90 分位数 1000 × 10% = 100）把 60 行的周也标出来，合并成一段。
    ([1000, 1000, 1, 1, 1, 1, 60, 60, 1000], [{'start': '2015-01-19', 'end': '2015-03-01'}]),
])
def test_sparse_weeks_use_p90_threshold(counts, expected):
    weeks = pd.date_range('2015-01-05', periods=len(counts), freq='W-MON')
    df = pd.DataFrame({'sale_date': [day for day, count in zip(weeks, counts) for _ in range(count)]})
    meta = dict(build.compute_meta(df).itertuples(index=False, name=None))
    assert json.loads(meta['sparse_periods']) == expected


def test_sparse_period_endpoints_clipped_to_data_range():
    # 数据从周三开始、到周二结束：首尾稀疏周的端点截断到 [data_min_date, T]。
    days = (['2015-01-07'] + ['2015-01-12'] * 100 + ['2015-01-19'] * 100 + ['2015-01-27'])
    meta = dict(build.compute_meta(pd.DataFrame({'sale_date': pd.to_datetime(days)})).itertuples(index=False, name=None))
    assert json.loads(meta['sparse_periods']) == [{'start': '2015-01-07', 'end': '2015-01-11'},
                                                  {'start': '2015-01-26', 'end': '2015-01-27'}]


@pytest.mark.parametrize('name,expected', [
    ('pnc bank national association', 'finance'),        # 同时含 national 和 bank，finance 优先
    ('wells fargo dealer services', 'finance'),          # 多词关键词 wells fargo
    ('chrysler capital', 'finance'),
    ('tdaf remarketing', 'finance'),
    ('ford motor credit company llc', 'finance'),        # 含 motor，但 credit 先命中
    ('kia motors america  inc', 'manufacturer'),
    ('nissan north america inc.', 'manufacturer'),
    ('toyota motor sales usa inc/program', 'manufacturer'),
    ('gm remarketing', 'manufacturer'),
    ('the hertz corporation', 'rental'),
    ('ge fleet services for itself/servicer', 'fleet'),
    ('r hollenshead auto sales inc', 'dealer'),
    ('wells dealer services', 'dealer'),                 # 只有 wells、没有 fargo，不能命中短语
    ('capital auto auction', 'dealer'),                  # 单独的 capital 不再是 finance 关键词
    ('capital chrysler jeep dodge llc', 'other'),        # 含 capital 和 chrysler，但不是短语 chrysler capital
    ('capital one auto finance', 'finance'),
    ('par north america', 'other'),                      # 只有 nissan north america 才算厂商
    ('mazda motors of america inc.', 'dealer'),          # motors of america 不是短语 motors america
    ('hyundai motor america', 'manufacturer'),
    ('dtg operations inc', 'rental'),
    ('u-haul', 'rental'),                                # 归并键为 u haul
    ('ari', 'fleet'),
    ('wheels exchange llc', 'fleet'),
    ('automobiles paille inc', 'dealer'),
])
def test_seller_type_priority_and_phrases(rules, name, expected):
    frame = pd.DataFrame({'seller': [name]})
    assert build.build_sellers(frame, rules).seller_type.iloc[0] == expected


def test_unknown_body_fails_loudly(raw_csv, rules):
    raw = build.load_raw(raw_csv)
    raw.loc[0, 'body'] = 'Hovercraft'
    with pytest.raises(ValueError, match='hovercraft'):
        build.clean_sales(raw, rules)


def test_unknown_seller_type_in_rules_fails(tmp_path):
    shutil.copytree(ROOT / 'data/rules', tmp_path / 'rules')
    path = tmp_path / 'rules/seller_type_rules.csv'
    path.write_text(path.read_text(encoding='utf-8') + '60,broker,broker\n', encoding='utf-8')
    with pytest.raises(ValueError, match='broker'):
        build.load_rules(tmp_path / 'rules')


@pytest.mark.parametrize('column,value', [('make', 'unknown brand'), ('state', 'zz')])
def test_unknown_mapping_fails_loudly(raw_csv, rules, column, value):
    raw = build.load_raw(raw_csv)
    raw.loc[0, column] = value
    with pytest.raises(ValueError, match=value):
        build.clean_sales(raw, rules)


def test_main(tmp_path, raw_csv, monkeypatch):
    path = tmp_path / 'nested/db.duckdb'
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['build_db.py', '--input', str(raw_csv), '--db', str(path)])
    build.main()
    assert path.is_file()
    assert (tmp_path / 'reports/build_report.md').is_file()
    with duckdb.connect(str(path), read_only=True) as con:
        # 契约 v1.5：source_file 只记文件名。
        assert con.execute("SELECT value FROM meta WHERE key = 'source_file'").fetchone()[0] == 'small.csv'


def reference_queries():
    text = (ROOT / 'evals/reference/m0_l1.sql').read_text(encoding='utf-8')
    parts = re.split(r'-- (L1-\d{2})\n', text)[1:]
    return list(zip(parts[::2], parts[1::2]))


@pytest.mark.parametrize('conditions,expected', [([10, 30, None], 0.5), ([None, None], None), ([20, 19, None], 0.5)])
def test_l1_07_excludes_null_denominator(conditions, expected):
    query = dict(reference_queries())['L1-07']
    frame = pd.DataFrame({'condition': conditions}, dtype=float)
    with duckdb.connect() as con:
        con.register('sales_enriched', frame)
        assert con.execute(query).fetchone()[0] == expected


@pytest.mark.integration
def test_m0_l1_real_database():
    path = ROOT / 'data/car_sales.duckdb'
    if not path.exists():
        pytest.skip('真实构建数据库不存在')
    sections = ['# M0 L1 参考 SQL 执行结果']
    queries = reference_queries()
    assert [name for name, _ in queries] == [f'L1-{n:02}' for n in range(1, 9)]
    with duckdb.connect(str(path), read_only=True) as con:
        for name, query in queries:
            result = con.execute(query).fetchdf()
            assert not result.empty, name
            assert result.notna().any().any(), name
            sections.extend([f'## {name}', '```sql\n' + query.strip() + '\n```', build._table(result)])
    output = ROOT / 'reports/m0_l1_results.md'
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text('\n\n'.join(sections) + '\n', encoding='utf-8')


@pytest.mark.integration
def test_real_sparse_periods():
    path = ROOT / 'data/car_sales.duckdb'
    if not path.exists():
        pytest.skip('真实构建数据库不存在')
    with duckdb.connect(str(path), read_only=True) as con:
        value = con.execute("SELECT value FROM meta WHERE key = 'sparse_periods'").fetchone()[0]
    assert json.loads(value) == [
        {'start': '2014-01-01', 'end': '2014-12-14'},
        {'start': '2015-03-16', 'end': '2015-05-17'},
        {'start': '2015-06-22', 'end': '2015-07-21'},
    ]
