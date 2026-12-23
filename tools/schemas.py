"""单一输入 schema，同时供 OpenAI function 格式及 MCP 使用。"""
from copy import deepcopy
from tools.errors import ToolError


def obj(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


STRING = {'type': 'string'}
TOOLS = {
    'metrics_lookup': {'description': (
        '查询指标、维度和时间口径的标准定义，按名称、中文名和同义词匹配，query 传 "*" 返回全部条目。'
        '问题里出现任何指标说法（如均价、溢价率）或时间说法（如上个季度、最近 90 天）时，先调用它再写 SQL。'
        '写 SQL 时必须原样使用返回定义中的 sql 表达式，时间口径直接使用返回的 start、end 日期。'
        '返回的 data_context 给出数据的日期范围和稀疏区间，比较跨越稀疏区间时要在回答中说明。'), 'input_schema': obj({'query': STRING, 'top_k': {'type': 'integer', 'minimum': 1, 'default': 5}}, ['query'])},
    'describe_schema': {'description': (
        '返回 sales_enriched 视图的全部列名、类型和中文说明，不需要参数。'
        '不确定列名、列类型或某个字段是否存在时调用。'
        '所有查询都只针对 sales_enriched 这一个视图，不要查询其他表。'), 'input_schema': obj({})},
    'run_sql': {'description': (
        '对 sales_enriched 执行一条只读的 SELECT 或 WITH 查询，完整结果保存为 result_ref。'
        '聚合、分组、筛选尽量在 SQL 里完成，不要取整张明细表。'
        'preview 只显示前 max_rows 行（最多 200 行），完整结果用 result_ref 交给 run_python 或 make_chart；'
        '结果最多保存 100000 行，超出时 storage_capped 为 true。'
        '出错时根据报错信息修改 SQL 再试，不要原样重试。'), 'input_schema': obj({'sql': STRING, 'max_rows': {'type': 'integer', 'minimum': 0, 'default': 50}}, ['sql'])},
    'run_python': {'description': (
        '对 result_ref 指向的数据做 SQL 不方便完成的计算，例如回归、分桶后再加工、多步统计。'
        'inputs 列出要用的 result_ref，每个都以 DataFrame 变量 df_<ref> 提供，已导入 pd 和 np。'
        '把结果赋值给变量 result（DataFrame、Series、标量或 dict）即可保存为新的 result_ref，print 的内容会作为 stdout 返回。'
        '代码不能联网，超时 30 秒。'), 'input_schema': obj({'code': STRING, 'inputs': {'type': 'array', 'items': STRING, 'default': []}}, ['code'])},
    'make_chart': {'description': (
        '用 result_ref 指向的数据画柱状图（bar）、折线图（line）或散点图（scatter），输出 PNG 路径。'
        '需要展示对比或趋势时调用，数据先用 run_sql 或 run_python 准备好。'
        'chart_spec 的 x、y（以及非空的 series）必须是结果中已存在的列名，title 可以用中文。'), 'input_schema': obj({'result_ref': STRING, 'chart_spec': obj({'type': {'type': 'string', 'enum': ['bar', 'line', 'scatter']}, 'x': STRING, 'y': STRING, 'title': STRING, 'series': {'type': ['string', 'null']}}, ['type', 'x', 'y', 'title', 'series'])}, ['result_ref', 'chart_spec'])},
}


# 名称与输入定义只维护一份；ALL_TOOLS 同时作为客户端公开接口。
TOOLS = {name: {'name': name, **spec} for name, spec in TOOLS.items()}
ALL_TOOLS = list(TOOLS)

def validate(value, schema):
    types = {'object': dict, 'array': list, 'string': str, 'integer': int, 'null': type(None)}
    choices = schema['type'] if isinstance(schema['type'], list) else [schema['type']]
    if not any(isinstance(value, types[t]) and not (t == 'integer' and isinstance(value, bool)) for t in choices):
        raise ToolError('invalid_input', f"参数类型必须为 {choices}")
    if 'enum' in schema and value not in schema['enum']:
        raise ToolError('invalid_input', '参数枚举值不合法')
    if 'minimum' in schema and value < schema['minimum']:
        raise ToolError('invalid_input', '参数小于允许的最小值')
    if schema['type'] == 'object':
        if set(schema['required']) - value.keys() or value.keys() - schema['properties'].keys():
            raise ToolError('invalid_input', '缺少必填参数或包含未知参数')
        for key, item in value.items():
            validate(item, schema['properties'][key])
    if schema['type'] == 'array':
        for item in value:
            validate(item, schema['items'])


def function_schemas(allowed):
    return [{'type': 'function', 'function': {'name': name, 'description': spec['description'], 'parameters': deepcopy(spec['input_schema'])}} for name, spec in TOOLS.items() if name in allowed]


TOOLS_V2 = deepcopy(TOOLS)
TOOLS_V2['describe_schema']['description'] = '返回车辆拍卖领域八张业务表的字段、粒度、别名、主键、关联与时间口径。'
TOOLS_V2['run_sql']['description'] = '对车辆拍卖领域八张业务表执行单条只读查询，沿声明关联连接；元数据仅允许单表查询。'
TOOLS_V2['metrics_lookup']['description'] = '查询车辆拍卖领域指标、维度和时间定义，返回规范基表、过滤、关联和时间片段。'
TOOLS_V2['compile_metric_sql'] = dict(name='compile_metric_sql', description='按车辆拍卖领域语义定义编译指标 SQL；优先使用此工具取得规范查询。', input_schema=obj({
    'metric': STRING, 'dimension': STRING, 'time_range': STRING, 'start': STRING, 'end': STRING,
    'filters': {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': True},
}, ['metric']))
ALL_TOOLS_V2 = list(TOOLS_V2)


def function_schemas_v2(allowed):
    return [{'type': 'function', 'function': {'name': name, 'description': spec['description'],
            'parameters': deepcopy(spec['input_schema'])}} for name, spec in TOOLS_V2.items() if name in allowed]


def validate_v2(value, schema):
    if schema.get('additionalProperties') is True:
        if not isinstance(value, dict):
            raise ToolError('invalid_input', 'filters 必须为维度名到取值的映射')
        return
    if schema.get('type') == 'object':
        if not isinstance(value, dict) or set(schema['required']) - value.keys() or value.keys() - schema['properties'].keys():
            raise ToolError('invalid_input', '缺少必填参数或包含未知参数')
        for name, item in value.items():
            validate_v2(item, schema['properties'][name])
    else:
        validate(value, schema)
