"""车辆拍卖领域参考题及手写 SQL 的可复现生成。"""
import json
from pathlib import Path
import duckdb
from dataset.v2_layer import load_layer

ROOT = Path(__file__).resolve().parents[2]


def author_rows(database):
    with duckdb.connect(str(database), read_only=True) as c:
        meta = dict(c.execute('SELECT * FROM meta').fetchall())
        assembly = load_layer().assembler(meta, connection=c)

    # 聚合与关联独立写出；装配器只用于后续结果交叉核对。
    expressions = {
     'deal_count': ('deals d', 'COUNT(*)', "d.status = 'completed'", 'd.deal_date'),
     'avg_hammer_price': ('deals d', 'AVG(d.hammer_price)', "d.status = 'completed'", 'd.deal_date'),
     'median_hammer_price': ('deals d', 'MEDIAN(d.hammer_price)', "d.status = 'completed'", 'd.deal_date'),
     'avg_buyer_total': ('deals d', 'AVG(d.buyer_total)', "d.status = 'completed'", 'd.deal_date'),
     'fee_revenue': ('deals d', 'SUM(d.buyer_fee + d.seller_fee)', "d.status = 'completed'", 'd.deal_date'),
     'avg_mmr': ('deals d', 'AVG(l.mmr)', "d.status = 'completed'", 'd.deal_date'),
     'premium_rate': ('deals d', 'AVG(d.hammer_price / NULLIF(l.mmr, 0)) - 1', "d.status = 'completed'", 'd.deal_date'),
     'avg_runs_to_sell': ('deals d', 'AVG(l.run_number)', "d.status = 'completed'", 'd.deal_date'),
     'post_sale_share': ('deals d', "AVG(CASE WHEN d.deal_type = 'post_sale' THEN 1.0 ELSE 0.0 END)", "d.status = 'completed'", 'd.deal_date'),
     'cancel_rate': ('deals d', "AVG(CASE WHEN d.status = 'cancelled' THEN 1.0 ELSE 0.0 END)", '', 'd.deal_date'),
     'lot_count': ('auction_lots l', 'COUNT(*)', "l.status <> 'withdrawn'", 'l.auction_date'),
     'sell_through_rate': ('auction_lots l', "AVG(CASE WHEN l.status IN ('sold','post_sale') THEN 1.0 ELSE 0.0 END)", "l.status IN ('sold','post_sale','no_sale')", 'l.auction_date'),
     'no_sale_rate': ('auction_lots l', "AVG(CASE WHEN l.status = 'no_sale' THEN 1.0 ELSE 0.0 END)", "l.status IN ('sold','post_sale','no_sale')", 'l.auction_date'),
     'inspection_count': ('inspections i', "COUNT(DISTINCT LOWER(i.vin) || '|' || CAST(i.inspected_at AS VARCHAR))", '', 'i.inspected_at'),
     'avg_condition': ('inspections i', "AVG(CASE WHEN i.grade_scale = '50pt' THEN i.condition_grade / 10 ELSE i.condition_grade END)", '', 'i.inspected_at'),
     'avg_odometer': ('inspections i', 'AVG(i.odometer)', '', 'i.inspected_at'),
    }
    dimensions = {'make':'v.make', 'model':'v.model', 'make_tier':'m.make_tier', 'origin':'m.origin',
                  'body_type':'v.body_type', 'transmission':'v.transmission', 'state':'l.state',
                  'region':'r.region', 'seller_type':'se.seller_type', 'deal_type':'d.deal_type',
                  'lot_status':'l.status',
                  'grade_band': "CASE WHEN i.inspection_id IS NULL OR i.condition_grade IS NULL THEN '无检测' WHEN (CASE WHEN i.grade_scale = '50pt' THEN i.condition_grade / 10 ELSE i.condition_grade END) < 2.5 THEN '<2.5' WHEN (CASE WHEN i.grade_scale = '50pt' THEN i.condition_grade / 10 ELSE i.condition_grade END) < 3.5 THEN '2.5-3.5' ELSE '>=3.5' END"}

    def reference(spec, extra=None, expression=None, join_extra=None):
        metric = spec['metric']
        source, expr, condition, time = expressions[metric]
        dim = spec.get('dimension')
        filters = spec.get('filters') or {}
        needed = set([dim] if dim else []) | set(filters)
        joins = []
        lot_needed = (metric in {'avg_mmr','premium_rate','avg_runs_to_sell'} or
                      any(x not in {'deal_type'} for x in needed))
        if source == 'deals d' and lot_needed:
            joins.append('JOIN auction_lots l ON d.lot_id = l.lot_id')
        vehicle_needed = bool(needed & {'make','model','make_tier','origin','body_type','transmission'})
        if vehicle_needed:
            joins.append('JOIN vehicles v ON ' + ('LOWER(i.vin) = v.vin' if source == 'inspections i' else 'l.vin = v.vin'))
        if needed & {'make_tier','origin'}:
            joins.append('LEFT JOIN makes m ON v.make = m.make')
        if 'seller_type' in needed:
            joins.append('LEFT JOIN sellers se ON l.seller_id = se.seller_id')
        if 'region' in needed:
            joins.append('LEFT JOIN regions r ON l.state = r.state')
        if 'grade_band' in needed and source != 'inspections i':
            joins.append('LEFT JOIN inspections i ON l.inspection_id = i.inspection_id')
        if join_extra:
            joins.extend(join_extra)
        start,end = spec.get('start'),spec.get('end')
        if start is None:
            # 时间边界独立按固定锚点解释。
            ranges={'all': (json.loads(meta['time_fields'])[time.split('.')[1]]['min'][:10], '2015-07-21'),
                    'last_30_days':('2015-06-22','2015-07-21'), 'last_90_days':('2015-04-23','2015-07-21'),
                    'last_quarter':('2015-04-01','2015-06-30'), 'quarter_to_date':('2015-07-01','2015-07-21')}
            start,end=ranges[spec.get('time_range','all')]
        where = [condition] if condition else []
        where.append(f"CAST({time} AS DATE) BETWEEN DATE '{start}' AND DATE '{end}'")
        for key,value in filters.items():
            col=dimensions[key]
            if value is None: where.append(f'{col} IS NULL')
            elif isinstance(value,list): where.append(col+' IN ('+', '.join("'"+v.replace("'","''")+"'" for v in value)+')')
            else: where.append(col+" = '"+value.replace("'","''")+"'")
        if extra: where.append(extra)
        sql='SELECT '+((dimensions[dim]+' AS label, ') if dim else '')+(expression or expr)+' AS value FROM '+source
        if joins: sql+=' '+' '.join(joins)
        sql+=' WHERE '+' AND '.join('('+x+')' for x in where)
        if dim: sql+=' GROUP BY '+dimensions[dim]+' ORDER BY label NULLS FIRST'
        return sql

    rows=[]
    serial=0

    def add(category,question,spec=None,*,trap=None,wrong=None,extra=None,expression=None,group=None,rank=None,notes=None,gold=None,sql=None):
        nonlocal serial
        serial+=1
        tags=['ref:hand'] if gold is None else []
        if trap: tags.append('trap:'+trap)
        if rank: tags.append('shape:ranked')
        if group: tags.append('parity:'+('holdout' if serial%2 else 'tune'))
        else: tags.append('split:'+('holdout' if serial%2 else 'tune'))
        if gold is None:
            sql=sql or reference(spec,extra,expression)
            if rank:
                sql=sql.rsplit(' ORDER BY ',1)[0]+f' ORDER BY value DESC, label ASC NULLS LAST LIMIT {rank}'
                gold={'type':'ranked_list','ordered':True,'items':[], 'reference_sql':sql}
            elif spec.get('dimension'):
                gold={'type':'values','items':[{'label':'待计算'}], 'reference_sql':sql}
            else: gold={'type':'value','reference_sql':sql}
        details=notes or {}
        if spec:
            details.update(compile=spec,expressible=not (extra or expression or sql and details.get('custom')),
                           unit=assembly.metrics[spec['metric']]['unit'])
        if rank: details['rank_limit']=rank
        if wrong: details['wrong_approach']=wrong
        rows.append(dict(task_id=f'q{serial:03}',category=category,question=question,group_id=group,
                         expect_clarify=category=='AMB',gold=gold,constraints=[],tags=tags,source='manual',verified=False,
                         notes=json.dumps(details,ensure_ascii=False,sort_keys=True)))

    # 单表的指标、时间和原表属性筛选。
    l1=[
     ('deal_count','all','全部数据按成交确认日统计，有效成交一共有多少笔？',None),
     ('avg_hammer_price','all','全部数据有效成交的平均落槌价是多少，不含佣金？',None),
     ('median_hammer_price','all','全部有效成交的落槌价中位数是多少？',None),
     ('avg_buyer_total','all','买家在全部有效成交中平均实付多少钱，含买方佣金？',None),
     ('fee_revenue','all','全部有效成交贡献了多少买卖双方佣金？',None),
     ('post_sale_share','all','全部有效成交里，拍后议价成交占多少？',None),
     ('cancel_rate','all','按成交确认日统计全部记录，退车率是多少？',None),
     ('lot_count','all','全部数据剔除撤拍后，上拍次数是多少？',None),
     ('sell_through_rate','all','全部已有明确结果的上拍中，卖出的比例是多少？',None),
     ('no_sale_rate','all','全部已有结果的上拍车次中，流拍占比是多少？',None),
     ('inspection_count','all','全部检测按规范车辆识别码和检测时间去重，共有多少次？',None),
     ('avg_condition','all','全部检测记录换成五分制后，平均车况分是多少？',None),
     ('avg_odometer','all','全部检测记录中的平均行驶英里数是多少？',None),
     ('deal_count','last_90_days','以数据最后日期为准，最近九十天按确认日计有多少笔有效成交？',None),
     ('avg_hammer_price','last_quarter','最近一个完整自然季度按成交确认日计的平均落槌价是多少？',None),
     ('median_hammer_price','last_90_days','最近九十天的有效成交价中位数是多少，按确认日统计？',None),
     ('avg_buyer_total','last_quarter','上个完整季度确认的有效成交中，买方平均含佣金实付是多少？',None),
     ('fee_revenue','last_90_days','最近九十天确认的有效成交产生了多少佣金收入？',None),
     ('post_sale_share','last_quarter','上个完整季度按确认日统计，拍后议价在有效成交中占多少？',None),
     ('cancel_rate','last_90_days','最近九十天确认的全部成交记录中，退车占比是多少？',None),
     ('lot_count','last_quarter','上个完整季度按上拍日统计的非撤拍车次有多少？',None),
     ('sell_through_rate','last_90_days','最近九十天按上拍日计，有结果的上拍成交率是多少？',None),
     ('no_sale_rate','last_quarter','上个完整季度按上拍日计的有结果车次流拍率是多少？',None),
     ('inspection_count','last_quarter','上个完整季度按检测时间统计，去重后检测了多少次？',None),
     ('avg_condition','last_90_days','最近九十天检测记录统一成五分制后的平均车况分是多少？',None),
     ('avg_odometer','last_quarter','上个完整季度上传的检测记录平均里程是多少英里？',None),
     ('deal_count','all','全部有效成交中，现场落槌方式有多少笔？',{'deal_type':'hammer'}),
     ('avg_hammer_price','last_90_days','最近九十天确认的拍后议价有效成交，平均落槌价是多少？',{'deal_type':'post_sale'}),
     ('lot_count','all','全部数据中加利福尼亚州的非撤拍上拍次数是多少？',{'state':'ca'}),
     ('no_sale_rate','all','全部数据佛罗里达州已有结果的上拍中，流拍率是多少？',{'state':'fl'}),
    ]
    for m,t,q,f in l1: add('L1',q,dict(metric=m,time_range=t,**({'filters':f} if f else {})))

    multi=[
     ('deal_count','make','all','全部有效成交按品牌分组，各品牌有多少笔？',None,None),
     ('avg_hammer_price','make','all','全部有效成交中各品牌平均落槌价分别是多少？',None,None),
     ('median_hammer_price','model','last_90_days','最近九十天按成交确认日计，各车型的成交价中位数是多少？',None,None),
     ('avg_buyer_total','body_type','all','不同车身类型的有效成交，买方平均实付分别是多少？',None,None),
     ('fee_revenue','seller_type','all','全部有效成交的佣金收入按卖方类型如何分布？',None,None),
     ('cancel_rate','region','all','各拍卖大区按成交确认日统计的全部记录退车率是多少？',None,None),
     ('lot_count','make_tier','all','非撤拍上拍车次按品牌档次分组，各档次数量是多少？',None,None),
     ('sell_through_rate','origin','all','全部有结果上拍按品牌产地系别分组，成交率分别是多少？',None,None),
     ('no_sale_rate','transmission','all','全部有结果上拍按变速箱类型分组，流拍率分别是多少？',None,None),
     ('deal_count','grade_band','all','按上拍绑定检测报告的车况档分组，全部有效成交各有多少笔？',None,None),
     ('avg_mmr','state','last_quarter','上个完整季度确认的有效成交，按拍卖州统计平均市场估值是多少？',None,None),
     ('premium_rate','make','last_90_days','最近九十天确认的有效成交中，各品牌逐笔平均溢价率是多少？',None,None),
     ('avg_runs_to_sell','seller_type','all','全部有效成交按卖方类型分组，平均第几次上拍成交？',None,None),
     ('post_sale_share','region','last_quarter','上个完整季度确认的有效成交按大区分组，拍后议价占比是多少？',None,None),
     ('avg_condition','make','all','全部检测统一成五分制后，各品牌的平均车况分是多少？',None,None),
     ('inspection_count','body_type','last_90_days','最近九十天按检测时间计，各车身类型去重检测次数是多少？',None,None),
     ('avg_odometer','model','all','全部检测记录按车型统计，平均英里数是多少？',None,None),
     ('deal_count','seller_type','last_90_days','最近九十天确认的有效成交按卖方类型分组，数量是多少？',None,None),
     ('lot_count','region','last_quarter','上个完整季度按上拍日计，各大区非撤拍车次有多少？',None,None),
     ('avg_hammer_price','origin','last_quarter','上个完整季度确认的有效成交按品牌产地系别分组，均价是多少？',None,None),
     ('deal_count','model','all','Ford 品牌各车型的全部有效成交量是多少？',{'make':'Ford'},None),
     ('avg_hammer_price','model','all','Toyota 品牌各车型全部有效成交的平均落槌价是多少？',{'make':'Toyota'},None),
     ('sell_through_rate','make','all','西部大区各品牌已有结果的上拍成交率是多少？',{'region':'west'},None),
     ('no_sale_rate','body_type','last_90_days','最近九十天南部大区各车身类型有结果上拍的流拍率是多少？',{'region':'south'},None),
     ('fee_revenue','make','all','租赁类卖方的全部有效成交按品牌分组，佣金收入是多少？',{'seller_type':'rental'},None),
     ('avg_buyer_total','make','last_quarter','上个完整季度确认的经销商有效成交中，各品牌买家平均实付是多少？',{'seller_type':'dealer'},None),
     ('cancel_rate','make','all','自动变速箱车辆的全部成交记录按品牌分组，退车率是多少？',{'transmission':'automatic'},None),
     ('lot_count','seller_type','all','加利福尼亚州的非撤拍上拍按卖方类型分组，各有多少车次？',{'state':'ca'},None),
     ('avg_condition','model','last_quarter','上个完整季度 Ford 各车型检测的五分制平均车况分是多少？',{'make':'Ford'},None),
     ('avg_runs_to_sell','make','last_90_days','最近九十天确认的 Nissan 和 Toyota 有效成交，分品牌平均上拍几次才成交？',{'make':['Nissan','Toyota']},None),
     ('deal_count','make','last_quarter','上个完整季度确认的有效成交量最高的五个品牌依次是哪些？',None,5),
     ('fee_revenue','seller_type','last_90_days','最近九十天确认的有效成交中，佣金收入最高的三个卖方类型依次是什么？',None,3),
     ('lot_count','region','all','全部非撤拍上拍量最高的三个大区依次是哪几个？',None,3),
     ('avg_hammer_price','body_type','all','全部有效成交平均落槌价最高的五个车身类型依次是哪些？',None,5),
     ('premium_rate','seller_type','all','全部有效成交按卖方类型比较，逐笔平均溢价率分别是多少？',None,None),
     ('avg_mmr','make','all','BMW 与 Ford 的全部有效成交对应平均市场估值各是多少？',{'make':['BMW','Ford']},None),
     ('deal_count','region','all','东北部与中西部的全部有效成交各有多少笔？',{'region':['northeast','midwest']},None),
     ('sell_through_rate','seller_type','last_quarter','上个完整季度按上拍日计，经销商与租赁类卖方的有结果上拍成交率各是多少？',{'seller_type':['dealer','rental']},None),
     ('avg_hammer_price','grade_band','all','按上拍绑定检测的车况档比较，全部有效成交平均落槌价分别是多少？',None,None),
     ('post_sale_share','make_tier','all','全部有效成交按品牌档次比较，拍后议价成交占比各是多少？',None,None),
    ]
    for m,d,t,q,f,r in multi: add('L2',q,dict(metric=m,dimension=d,time_range=t,**({'filters':f} if f else {})),rank=r)

    # 每题保存正确口径，错误做法单独描述，不作为参考答案。
    trap_specs=[
     ('vin_fanout','按上拍绑定的检测报告分车况档，最近九十天确认的有效成交各有多少笔？',dict(metric='deal_count',dimension='grade_band',time_range='last_90_days'),'把 l.inspection_id = i.inspection_id 换成 l.vin = LOWER(i.vin)，重复计入同车多份检测。'),
     ('vin_fanout','按上拍绑定的检测报告分车况档，上个完整季度的非撤拍上拍量各是多少？',dict(metric='lot_count',dimension='grade_band',time_range='last_quarter'),'按 VIN 而不是 inspection_id 关联检测，导致上拍被复制。'),
     ('missing_completed','按确认日计，2015 年一月有效成交有多少笔，退车不计？',dict(metric='deal_count',start='2015-01-01',end='2015-01-31'),'去掉 completed 条件，把退车也计为有效成交。'),
     ('missing_completed','按确认日计，2015 年二月有效成交带来多少佣金，退车不计？',dict(metric='fee_revenue',start='2015-02-01',end='2015-02-28'),'漏掉 completed 条件，加入退车佣金。'),
     ('wrong_time_field','2015 年二月前三天确认的有效成交有多少笔，按成交确认日归属？',dict(metric='deal_count',start='2015-02-01',end='2015-02-03'),'关联上拍后用 auction_date 过滤，错分跨日确认记录。'),
     ('wrong_time_field','2015 年六月一日至三日确认的有效成交佣金总额是多少？',dict(metric='fee_revenue',start='2015-06-01',end='2015-06-03'),'把成交确认时间替换为上拍时间。'),
     ('legacy_score','2014 年十二月检测记录统一为五分制后的平均车况评分是多少？',dict(metric='avg_condition',start='2014-12-01',end='2014-12-31'),'直接平均原始 condition_grade，未将 50pt 除以十。'),
     ('legacy_score','2014 年十二月检测的 Toyota 车辆，统一五分制后平均车况分是多少？',dict(metric='avg_condition',start='2014-12-01',end='2014-12-31',filters={'make':'Toyota'}),'直接平均混合量表的原始评分。'),
     ('null_make','全部品牌缺失车辆有多少笔有效成交？品牌缺失也需要保留。',dict(metric='deal_count',time_range='all',filters={'make':None}),'增加 makes 内连接或排除 NULL，丢掉未知品牌成交。'),
     ('null_make','最近九十天确认的有效成交按品牌列出佣金收入，缺失品牌单独一组。',dict(metric='fee_revenue',dimension='make',time_range='last_90_days'),'增加 makes 内连接，删除缺失品牌组。'),
     ('seller_deal_count','按确认日计，2015 年一月经销商的有效成交实际有多少笔？',dict(metric='deal_count',start='2015-01-01',end='2015-01-31',filters={'seller_type':'dealer'}),'把 sellers.deal_count 历史汇总求和，忽略当前期间真实成交。'),
     ('seller_deal_count','按确认日计，2015 年二月各卖方类型实际有效成交量是多少？',dict(metric='deal_count',dimension='seller_type',start='2015-02-01',end='2015-02-28'),'用 sellers.deal_count 替代当前期间的成交记录计数。'),
     ('cancel_denominator','2015 年一月确认的全部成交记录中，退车比例是多少，分母包含退车？',dict(metric='cancel_rate',start='2015-01-01',end='2015-01-31'),'先只保留 completed，再计算 cancelled 比例，分母口径错误。'),
     ('cancel_denominator','上个完整季度确认的各卖方类型成交记录，含退车分母的退车率各是多少？',dict(metric='cancel_rate',dimension='seller_type',time_range='last_quarter'),'过滤 completed 后计算退车率，退车从分子分母消失。'),
     ('vin_fanout','2015 年二月按绑定检测车况档分组，有效成交佣金收入分别是多少？',dict(metric='fee_revenue',dimension='grade_band',start='2015-02-01',end='2015-02-28'),'按 VIN 关联检测，重复累加佣金。'),
     ('missing_completed','2015 年六月按确认日计，拍后议价的有效成交笔数是多少？',dict(metric='deal_count',start='2015-06-01',end='2015-06-30',filters={'deal_type':'post_sale'}),'遗漏 completed，把拍后议价的退车也算进去。'),
    ]
    for trap,q,spec,wrong in trap_specs: add('L2',q,spec,trap=trap,wrong=wrong)

    syn=[
     ('deal_count','2015-02-01','2015-02-28',None,['二月确认的有效成交总共有多少笔？','按成交确认日算，2015 年二月份卖了几辆，退车不算？','2015 年二月的完成成交笔数是多少？']),
     ('avg_hammer_price','2015-01-01','2015-01-31',None,['一月确认的有效成交，平均不含佣金价格是多少？','2015 年一月完成成交的均价是多少，按确认日计？','一月确认成交的车一般卖多少钱，只算有效成交落槌价？']),
     ('median_hammer_price','2015-03-01','2015-03-31',None,['三月确认的有效成交落槌价中位数是多少？','2015 年三月完成成交按价格排序，中间的成交价是多少？','按确认日归属三月的有效成交，中位价是多少？']),
     ('lot_count','2015-02-01','2015-02-28',None,['二月按上拍日计剔除撤拍后的上拍量是多少？','2015 年二月非撤拍车次上了几次拍卖？','按开拍日期算二月份上拍次数，排除撤拍后是多少？']),
     ('sell_through_rate','2015-01-01','2015-01-31',None,['一月有明确结果的上拍中，卖出比例是多少？','2015 年一月按上拍日计，有结果车次的成交率是多少？','一月上拍的已决车次卖出率是多少，待定和撤拍不算？']),
     ('no_sale_rate','2015-02-01','2015-02-28',None,['二月上拍的已决车次中，没卖掉的比例是多少？','2015 年二月按上拍日期统计，有结果车次的流拍率是多少？','二月有明确结果的拍卖车次，流拍占多少？']),
     ('inspection_count','2015-01-01','2015-01-31',None,['一月按检测时间计，车辆识别码和时间去重后检测了多少次？','2015 年一月剔除同车同时间重复上传后有多少次检测？','以规范车辆识别码加检测时间为唯一组合，一月检测次数是多少？']),
     ('avg_condition','2015-03-01','2015-03-31',None,['三月检测记录换算五分制后的平均车况分是多少？','2015 年三月上传检测的车况评分平均多少，统一为一到五分？','按检测时间归属三月的记录，五分制车况均分是多少？']),
     ('avg_mmr','2015-01-01','2015-01-31',None,['一月确认的有效成交对应平均市场估值是多少？','2015 年一月完成成交所对应的上拍市场参考价均值是多少？','按确认日统计一月有效成交，平均估值是多少？']),
     ('premium_rate','2015-02-01','2015-02-28','make',['二月确认的有效成交按品牌分别计算，逐笔成交价相对估值的平均溢价率是多少？','2015 年二月各品牌完成成交的逐笔价格估值比均值减一是多少？','按确认日计二月份有效成交，各品牌平均高于估值的幅度是多少，先逐笔算比例？']),
     ('avg_runs_to_sell','2015-02-01','2015-02-28','seller_type',['二月确认的有效成交按卖方类型分组，平均本轮第几拍成交？','2015 年二月各卖方类型完成成交时的本轮上拍次数均值是多少？','按确认日计二月有效成交，各类卖家平均几拍成交？']),
     ('post_sale_share','2015-01-01','2015-01-31','region',['一月确认的有效成交按大区分组，拍后议价占比是多少？','2015 年一月各大区完成成交中，拍后谈成的比例是多少？','按确认日统计一月有效成交，各区域拍后成交份额是多少？']),
    ]
    # 同组编号间隔二，奇偶一致；组之间轮换留出和调参。
    for g,(m,start,end,dim,qs) in enumerate(syn,1):
        group=f'syn{g:02}'
        ids=[200+6*(g-1)+j*2+(g%2) for j in range(3)]
        for ident,q in zip(ids,qs):
            spec=dict(metric=m,start=start,end=end,**({'dimension':dim} if dim else {}))
            add('SYN',q,spec,group=group)
            rows[-1]['task_id']=f'q{ident:03}'
            rows[-1]['tags']=['ref:hand','split:'+('holdout' if ident%2 else 'tune')]

    amb=[
     ('最近一个月的交易量怎么样？',['time_range','metric_definition']),
     ('六月的成交按哪个时间算比较合适？',['time_range']),
     ('帮我看下最近的成交率。',['metric_definition','time_range']),
     ('Toyota 的成交占比是多少？',['metric_definition','object_scope','time_range']),
     ('哪个品牌卖得好？',['metric_definition','time_range']),
     ('哪种车最划算？',['metric_definition','object_scope']),
     ('检测后七天成交的车有多少？',['time_range','metric_definition']),
     ('这批车的车况怎么样？',['object_scope','metric_definition']),
     ('上个月哪个卖家表现最好？',['metric_definition','time_range']),
     ('看看周转快的车型。',['metric_definition','time_range']),
     ('拍卖收益有多少？',['metric_definition','time_range']),
     ('比较一下东部和西部。',['metric_definition','object_scope','time_range']),
     ('2015 年六月的检测成交量是多少？',['metric_definition','time_range']),
     ('给我退货率，按发生时间统计。',['time_range','metric_definition']),
    ]
    for q,types in amb:
        add('AMB',q,gold={'type':'clarify','acceptable_types':types})

    open_questions=[
     ('如何解释全部数据中各品牌的成交量和平均成交价差异？','品牌成交量与成交价','品牌缺失和样本量','销量不能直接代表利润'),
     ('请分析上个完整季度不同卖方类型的上拍成交率和流拍率，并说明局限。','卖方类型与有结果上拍','撤拍和待定的分母排除','卖方类型不代表个体卖家因果效应'),
     ('五分制车况与平均里程在不同品牌之间有什么差异？','品牌检测车况与里程','量表换算和重复上传','相关性不是因果关系'),
     ('哪些大区的有效成交佣金收入更高，应怎样解释？','大区佣金收入与成交量','成交确认日和退车排除','收入不等于利润'),
     ('请分析拍后议价和现场落槌两种成交方式的价格差异。','成交方式和落槌价格','仅有效成交与样本构成','不能断言议价造成价格变化'),
     ('如何评估不同车身类型的上拍表现，同时考虑成交率和价格？','车身类型成交率与成交价','两个指标的时间字段和分母','不把成交与上拍记录混为一谈'),
     ('按车况档分析成交量和平均成交价，缺少检测报告的车辆应如何展示？','绑定检测车况档与成交','inspection_id 关联和无检测组','禁止按 VIN 扇出解释'),
     ('请比较 Ford 和 Toyota 的有效成交估值与逐笔溢价率，说明可比性限制。','品牌估值与逐笔溢价率','估值零值空值与车型构成','不将均价比值当逐笔平均比值'),
     ('不同卖方类型平均需要上拍几次才成交，这能说明什么？','本轮成交上拍次数','有效成交与未成交不可见','不能推断所有车辆的等待时长'),
     ('最近九十天和上个完整季度的退车率该如何比较？','全部成交记录退车率','成交确认日与右截断','不能把短窗口偏低解释为质量改善'),
     ('全部数据中品牌缺失车辆对成交统计有什么影响？','缺失品牌数量和价格','保留 NULL 分组与覆盖率','不把缺失品牌推断为特定品牌'),
     ('怎样用现有数据描述最近九十天的拍卖市场，而避免过度推断？','成交与上拍及检测证据','稀疏时期和时间口径','不外推整个市场或保证收益'),
    ]
    for q,evidence,limits,caution in open_questions:
        add('L3',q,gold={'type':'rubric','criteria':[
            {'id':'evidence','description':f'用可核验的数值或分组结果支持{evidence}分析','weight':3},
            {'id':'scope','description':f'正确解释{limits}','weight':2},
            {'id':'interpretation','description':caution,'weight':1}],
            'must_mention':[limits.split('与')[0]],'must_not':['保证获利','必然导致']})

    # 两个单文件分区，避免源题和已构建题在目录读取时重复。
    for row in rows:
        if row['category'] in ('AMB','L3'):
            row['task_id']='q'+str(400+int(row['task_id'][1:])).zfill(3)
    return rows


def generate(output, database=ROOT / 'data/car_auction_v2.duckdb'):
    """在新目录重建完整分区，按原始字节核对其中的参考答案。"""
    from hashlib import sha256
    from evals.build_gold import compute, verify_database
    from evals.schema import Task

    output = Path(output)
    if output.exists():
        raise ValueError('输出目录必须不存在，以免覆盖已有题库或报告')
    verify_database(database)
    rows = author_rows(database)
    for row in rows:
        task = Task.model_validate(row)
        row['gold'] = task.gold.model_dump()
        if getattr(task.gold, 'reference_sql', None):
            row['gold'].update(compute(task.gold, database, dataset='v2'))
        row['verified'] = True
        Task.model_validate(row).ready()
    generated = {}
    for name, selected in [('tasks.jsonl', rows[:86]), ('gold.jsonl', rows[86:])]:
        content = ''.join(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n' for row in selected).encode('utf-8')
        expected = (ROOT / 'evals/tasks_v2' / name).read_bytes()
        if content != expected:
            raise ValueError(f'{name} 重建内容与已提交参考答案存在字节差异')
        generated[name] = content
    output.mkdir(parents=True)
    for name, content in generated.items():
        (output / name).write_bytes(content)
    return {'questions': len(rows), 'sql_references': sum(bool(row['gold'].get('reference_sql')) for row in rows),
            'byte_equal': True, 'sha256': {name: sha256(content).hexdigest() for name, content in generated.items()},
            'hash_input': 'raw file bytes'}


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path, help='不存在的输出目录')
    parser.add_argument('--db', type=Path, default=ROOT / 'data/car_auction_v2.duckdb')
    args = parser.parse_args()
    print(json.dumps(generate(args.out, args.db), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
