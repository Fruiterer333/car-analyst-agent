"""隔离 Judge 输入；权重和通过条件由程序计算。"""
import argparse
import json
import unicodedata
from evals.schema import (Model, CriterionScore, RubricScore, MentionEvidence,
                          CriterionEvidence, CitationFailure, GlobalViolation, read_jsonl)
from evals.prompts import JUDGE


class JudgeCriterion(CriterionScore):
    quotes: list[str]


class JudgeMention(Model):
    item: str
    mentioned: bool
    quotes: list[str]


class JudgeReply(Model):
    criteria: list[JudgeCriterion]
    missing_mentions: list[str]
    violations: list[str]
    mention_evidence: list[JudgeMention]
    global_violations: list[GlobalViolation]


def normalize_quote(text):
    # Preserve numeric separators/signs; only tolerate layout and ordinary punctuation.
    text = unicodedata.normalize('NFKC', text)
    kept = []
    removed = False
    for i, c in enumerate(text):
        numeric_separator = c in '.,' and 0 < i < len(text)-1 and text[i-1].isdigit() and text[i+1].isdigit()
        if not c.isspace() and (not unicodedata.category(c).startswith('P') or c in '-/%%' or numeric_separator):
            # Removing a punctuation/whitespace run must not join separate numbers.
            if removed and kept and kept[-1].isdigit() and c.isdigit():
                kept.append(' ')
            kept.append(c)
            removed = False
        else:
            removed = True
    return ''.join(kept)


def quote_present(quote, sources):
    if '…' in quote or '...' in quote:
        return False
    normalized = normalize_quote(quote)
    return bool(normalized and any(c.isalnum() for c in normalized)
                and any(normalized in normalize_quote(source) for source in sources))


def judge(task, result, llm, model):
    if llm is None or not model:
        raise ValueError('rubric 需要显式指定 Judge')
    gold = task.gold
    answer = result.state.get('answer') or {}
    payload = dict(question=task.question, criteria=[c.model_dump() for c in gold.criteria],
                   must_mention=gold.must_mention, must_not=gold.must_not,
                   conclusion=answer.get('conclusion', ''), caveats=answer.get('caveats', []),
                   evidence=[e.get('description', '') for e in answer.get('evidence', [])],
                   key_numbers=answer.get('key_numbers', []))
    from evals.judge_audit import current_audit
    audit = current_audit.get()
    if audit is not None and audit.previous_error is not None:
        payload['retry_feedback'] = dict(error=audit.previous_error,
            allowed_criterion_ids=[c.id for c in gold.criteria],
            allowed_must_mention=gold.must_mention, allowed_must_not=gold.must_not)
    reply, _ = llm.complete_json(JUDGE, json.dumps(payload, ensure_ascii=False), JudgeReply)
    if audit is not None:
        data = reply.model_dump() if hasattr(reply, "model_dump") else reply
        audit.write(raw_missing_mentions=data.get("missing_mentions"))
    reply = JudgeReply.model_validate(reply)
    ids = [c.id for c in reply.criteria]
    if len(ids) != len(set(ids)) or set(ids) != {c.id for c in gold.criteria}:
        raise ValueError('Judge criterion id 不匹配')
    if not set(reply.missing_mentions) <= set(gold.must_mention) or not set(reply.violations) <= set(gold.must_not):
        raise ValueError('Judge 返回未定义的要点')
    mentions = {m.item: m for m in reply.mention_evidence}
    if len(mentions) != len(reply.mention_evidence) or not set(mentions) <= set(gold.must_mention):
        raise ValueError('Judge mention item 不匹配')
    sources = [payload['conclusion'], *payload['caveats'], *payload['evidence'],
               *(n.get('name', '') for n in payload['key_numbers'])]
    failures = []

    def verify(scope, item, quotes):
        if not quotes:
            failures.append(CitationFailure(scope=scope, item=item, quote='', reason='missing_quote'))
            return False
        valid = True
        for quote in quotes:
            if not quote_present(quote, sources):
                failures.append(CitationFailure(scope=scope, item=item, quote=quote, reason='not_found'))
                valid = False
        return valid

    mention_evidence, missing = [], []
    for item in gold.must_mention:
        mention = mentions.get(item)
        quotes = mention.quotes if mention else []
        mentioned = mention.mentioned if mention else False
        verified = verify('must_mention', item, quotes) if mentioned or quotes else False
        if not mention:
            verify('must_mention', item, [])
        if not mentioned or not verified:
            missing.append(item)
        mention_evidence.append(MentionEvidence(item=item, mentioned=mentioned, quotes=quotes, verified=verified))
    criterion_evidence = [CriterionEvidence(id=c.id, quotes=c.quotes,
        verified=verify('criteria', c.id, c.quotes)) for c in reply.criteria]
    weights = {c.id: c.weight for c in gold.criteria}
    score = sum(c.score * weights[c.id] for c in reply.criteria) / (2 * sum(weights.values()))
    score_ok, mention_ok, not_ok = score >= .6, not missing, not reply.violations
    return RubricScore(score=score, passed=score_ok and mention_ok and not_ok, judge_model=model,
                       criteria=[CriterionScore(id=c.id, score=c.score, reason=c.reason) for c in reply.criteria], score_ok=score_ok, must_mention_ok=mention_ok,
                       missing_mentions=missing, must_not_ok=not_ok, violations=reply.violations,
                       mention_evidence=mention_evidence, criterion_evidence=criterion_evidence,
                       citation_failures=failures, global_violations=reply.global_violations,
                       global_ok=not reply.global_violations)


def agreement(records, labels):
    predictions = {(r['task_id'], r['run_id']): r['scores']['rubric']['passed']
                   for r in records if 'passed' in (r['scores'].get('rubric') or {})}   # 跳过 Judge 失败的记录
    pairs = [(predictions[(r['task_id'], r['run_id'])], r['human_pass']) for r in labels
             if (r['task_id'], r['run_id']) in predictions]
    if not pairs:
        return {'count': 0, 'agreement': None, 'kappa': None}
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    return {'count': n, 'agreement': observed, 'kappa': (observed - expected) / (1 - expected) if expected < 1 else None}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('results')
    p.add_argument('--labels', default='evals/human_labels.jsonl')
    args = p.parse_args()
    print(json.dumps(agreement(read_jsonl(args.results), read_jsonl(args.labels)), ensure_ascii=False))


if __name__ == '__main__':
    main()
