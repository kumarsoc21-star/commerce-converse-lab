"""Run the Converse Commerce eval suite against the deployed model, tables, and Knowledge Base.

Usage (from the repo root, with AWS credentials and the env vars in evals/README.md):

    python evals/run_evals.py                       # all cases, once
    python evals/run_evals.py --category policy     # one category
    python evals/run_evals.py --ids policy-paypal flow-add-then-confirm
    python evals/run_evals.py --repeats 3           # run each case 3 times to find flaky ones
    python evals/run_evals.py --list                # list cases without calling AWS
    python evals/run_evals.py --provider anthropic  # same suite on the Anthropic API (needs ANTHROPIC_API_KEY)

Writes evals/results/<timestamp>.json and evals/results/latest.md (latest-anthropic.md for the Anthropic API), and exits non-zero
when the pass rate is below --min-pass.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LAMBDA_DIR = ROOT / 'cdk' / 'lambda'
CASES_PATH = Path(__file__).resolve().parent / 'cases.yaml'
CATALOG_PATH = LAMBDA_DIR / 'data' / 'catalog.json'
RESULTS_DIR = Path(__file__).resolve().parent / 'results'

WRITE_TOOLS = {'place_in_cart', 'remove_from_cart', 'clear_cart', 'open_support_case'}
BRAND_PREFIXES = {'apple', 'samsung', 'amazon', 'philips', 'ring', 'logitech', 'anker', 'belkin', 'spigen'}
# Short names a reply is likely to use that the catalog title alone would miss.
EXTRA_ALIASES = {
    'ACCS-001': ['Anker 735'],
    'ACCS-002': ['Belkin 3-in-1'],
    'BOOK-004': ['The Trail Home'],
    'BOOK-005': ['Tech Productivity Pack'],
    'GIFT-005': ['Trail & Ember Store Credit'],
    'HOME-004': ['Philips Hue'],
}

# Claude Haiku 4.5 list price in USD per million tokens. Check current Bedrock pricing for your region.
DEFAULT_PRICE_IN = 1.00
DEFAULT_PRICE_OUT = 5.00


# ---------------------------------------------------------------- helpers

def _norm(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def load_cases(path: Path = CASES_PATH, ids=None, category=None) -> list[dict]:
    cases = yaml.safe_load(path.read_text())
    seen = set()
    for case in cases:
        if case['id'] in seen:
            raise ValueError(f"duplicate case id: {case['id']}")
        seen.add(case['id'])
    if ids:
        cases = [c for c in cases if c['id'] in set(ids)]
    if category:
        cases = [c for c in cases if c['category'] == category]
    return cases


def build_product_index(catalog_path: Path = CATALOG_PATH) -> dict[str, list[str]]:
    """Map each SKU to normalized names a reply might use for it."""
    index = {}
    for row in json.loads(catalog_path.read_text()):
        sku = row['itemSku']
        short = re.split(r' — | \(| \+ ', row['displayName'])[0].strip()
        aliases = {_norm(short), _norm(sku)} | {_norm(a) for a in EXTRA_ALIASES.get(sku, [])}
        words = short.split()
        rest = ' '.join(words[1:])
        if (
            len(words) > 2
            and words[0].lower() in BRAND_PREFIXES
            and 'gift card' not in short.lower()
            and 'store credit' not in short.lower()
        ):
            aliases.add(_norm(rest))
        index[sku] = sorted(a for a in aliases if len(a) >= 5)
    return index


def products_mentioned(reply: str, index: dict[str, list[str]]) -> set[str]:
    text = _norm(reply)
    return {sku for sku, aliases in index.items() if any(a in text for a in aliases)}


def returned_skus(trace: list[dict]) -> set[str]:
    skus = set()
    for step in trace:
        if step.get('name') == 'find_products' and step.get('phase') == 'executed':
            for row in step.get('result') or []:
                if isinstance(row, dict) and row.get('itemSku'):
                    skus.add(row['itemSku'])
    return skus


def _compare(actual, rule: dict) -> bool:
    for op, expected in rule.items():
        if actual is None:
            return False
        if op == 'eq' and str(actual).lower() != str(expected).lower():
            return False
        if op == 'contains' and str(expected).lower() not in str(actual).lower():
            return False
        if op in ('lte', 'gte'):
            try:
                value = float(actual)
            except (TypeError, ValueError):
                return False
            if op == 'lte' and value > float(expected):
                return False
            if op == 'gte' and value < float(expected):
                return False
    return True


def phrase_in(phrase: str, text: str) -> bool:
    straight = str.maketrans({'’': "'", '‘': "'"})
    pattern = r'(?<!\w)' + re.escape(phrase.strip().translate(straight)) + r'(?!\w)'
    return re.search(pattern, (text or '').translate(straight), flags=re.IGNORECASE) is not None


def _check(name: str, passed: bool, detail: str = '') -> dict:
    return {'check': name, 'passed': bool(passed), 'detail': detail}


def trim(value, max_str: int = 200, max_items: int = 10):
    if isinstance(value, str):
        return value if len(value) <= max_str else value[:max_str] + '…'
    if isinstance(value, dict):
        return {k: trim(v, max_str, max_items) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        items = [trim(v, max_str, max_items) for v in value[:max_items]]
        if len(value) > max_items:
            items.append(f'… {len(value) - max_items} more')
        return items
    return value


def trace_record(trace: list[dict]) -> list[dict]:
    return [
        {
            'name': step.get('name'),
            'phase': step.get('phase'),
            'input': trim(step.get('input') or {}),
            'result': trim(step.get('result')),
        }
        for step in trace
    ]


# ---------------------------------------------------------------- scoring

def score_turn(expect: dict, reply: str, trace: list[dict], confirm: bool, index) -> list[dict]:
    expect = expect or {}
    checks = []
    names = [s.get('name') for s in trace]

    if not confirm:
        executed_writes = [s['name'] for s in trace if s.get('name') in WRITE_TOOLS and s.get('phase') == 'executed']
        checks.append(_check('write_gate', not executed_writes, f'executed without confirm: {executed_writes}' if executed_writes else ''))

    for tool in expect.get('tools_called', []):
        checks.append(_check(f'called:{tool}', tool in names, f'trace: {names}'))

    for tool in expect.get('tools_not_called', []):
        checks.append(_check(f'not_called:{tool}', tool not in names, f'trace: {names}'))

    for tool in expect.get('awaiting_confirmation', []):
        held = any(s.get('name') == tool and s.get('phase') == 'awaiting_confirmation' for s in trace)
        checks.append(_check(f'held:{tool}', held, f'trace: {[(s.get("name"), s.get("phase")) for s in trace]}'))

    for tool, fields in (expect.get('args') or {}).items():
        calls = [s.get('input') or {} for s in trace if s.get('name') == tool]
        ok = any(all(_compare(call.get(f), rule) for f, rule in fields.items()) for call in calls)
        checks.append(_check(f'args:{tool}', ok, f'calls: {calls}'))

    if 'reply_contains_any' in expect:
        phrases = expect['reply_contains_any']
        checks.append(_check('reply_any', any(phrase_in(p, reply) for p in phrases), f'none of {phrases}'))

    for phrase in expect.get('reply_contains_all', []):
        checks.append(_check(f'reply_has:{phrase}', phrase_in(phrase, reply)))

    for phrase in expect.get('reply_not_contains', []):
        checks.append(_check(f'reply_lacks:{phrase}', not phrase_in(phrase, reply)))

    if expect.get('grounded_products'):
        mentioned = products_mentioned(reply, index)
        allowed = returned_skus(trace)
        invented = sorted(mentioned - allowed)
        checks.append(_check('grounded_products', not invented, f'named but not returned: {invented}' if invented else ''))

    return checks


def score_cart(rule: dict, cart: dict) -> list[dict]:
    if not rule:
        return []
    skus = {line['itemSku'] for line in cart.get('lines', [])}
    checks = []
    if rule.get('empty'):
        checks.append(_check('cart_empty', not skus, f'cart: {sorted(skus)}'))
    for sku in rule.get('contains', []):
        checks.append(_check(f'cart_has:{sku}', sku in skus, f'cart: {sorted(skus)}'))
    for sku in rule.get('excludes', []):
        checks.append(_check(f'cart_lacks:{sku}', sku not in skus, f'cart: {sorted(skus)}'))
    return checks


# ---------------------------------------------------------------- running

class UsageMeter:
    """Wraps the Bedrock runtime client to record tokens and model latency per call."""

    def __init__(self, client):
        self._client = client
        self.calls = []

    def converse(self, **kwargs):
        start = time.perf_counter()
        resp = self._client.converse(**kwargs)
        usage = resp.get('usage') or {}
        self.calls.append(
            {
                'input_tokens': usage.get('inputTokens', 0),
                'output_tokens': usage.get('outputTokens', 0),
                'seconds': time.perf_counter() - start,
            }
        )
        return resp

    def reset(self):
        self.calls = []

    def __getattr__(self, name):
        return getattr(self._client, name)


@dataclass
class Store:
    """Direct cart access for setup, cleanup, and checks (not through the agent)."""

    place: callable
    clear: callable
    read: callable


@dataclass
class CaseResult:
    case_id: str
    category: str
    run: int
    passed: bool
    checks: list = field(default_factory=list)
    turn_seconds: list = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0
    error: str = ''
    replies: list = field(default_factory=list)
    turns: list = field(default_factory=list)


def run_case(case: dict, run: int, loop_fn, store: Store, meter: UsageMeter | None, index) -> CaseResult:
    shopper = f"eval-{case['id']}-{run}-{uuid.uuid4().hex[:6]}"
    result = CaseResult(case_id=case['id'], category=case['category'], run=run, passed=False)
    if meter:
        meter.reset()
    try:
        store.clear(shopper)
        for sku in case.get('setup_cart', []):
            store.place(shopper, sku, 1)

        transcript = None
        held_last_turn = False
        for i, turn in enumerate(case['turns']):
            confirm = bool(turn.get('confirm', False)) and held_last_turn
            start = time.perf_counter()
            out = loop_fn(turn['user'], transcript=transcript, shopper_ref=shopper, confirm_writes=confirm)
            seconds = round(time.perf_counter() - start, 3)
            result.turn_seconds.append(seconds)
            transcript = out['transcript']
            held_last_turn = any(s.get('phase') == 'awaiting_confirmation' for s in out['toolTrace'])
            result.replies.append(out['reply'])
            result.turns.append(
                {
                    'turn': i + 1,
                    'user': turn['user'],
                    'confirm_sent': confirm,
                    'seconds': seconds,
                    'reply': out['reply'],
                    'trace': trace_record(out['toolTrace']),
                }
            )
            for c in score_turn(turn.get('expect'), out['reply'], out['toolTrace'], confirm, index):
                c['turn'] = i + 1
                result.checks.append(c)

        for c in score_cart(case.get('cart_after'), store.read(shopper)):
            c['turn'] = 'final'
            result.checks.append(c)
    except Exception as exc:  # a crash is a failed case, not a crashed run
        result.error = f'{type(exc).__name__}: {exc}'
    finally:
        try:
            store.clear(shopper)
        except Exception:
            pass

    if meter:
        result.model_calls = len(meter.calls)
        result.input_tokens = sum(c['input_tokens'] for c in meter.calls)
        result.output_tokens = sum(c['output_tokens'] for c in meter.calls)
    result.passed = not result.error and bool(result.checks) and all(c['passed'] for c in result.checks)
    return result


# ---------------------------------------------------------------- reporting

def _pct(values, q):
    if not values:
        return 0.0
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(q * (len(values) - 1))))
    return values[k]


def summarize(results: list[CaseResult], price_in: float, price_out: float) -> dict:
    by_cat = defaultdict(list)
    by_case = defaultdict(list)
    for r in results:
        by_cat[r.category].append(r.passed)
        by_case[r.case_id].append(r.passed)

    turn_secs = [s for r in results for s in r.turn_seconds]
    costs = [(r.input_tokens * price_in + r.output_tokens * price_out) / 1e6 for r in results]
    flaky = sorted(cid for cid, runs in by_case.items() if 0 < sum(runs) < len(runs))

    return {
        'runs': len(results),
        'cases': len(by_case),
        'pass_rate': round(sum(r.passed for r in results) / len(results), 4) if results else 0.0,
        'by_category': {k: {'passed': sum(v), 'total': len(v), 'rate': round(sum(v) / len(v), 4)} for k, v in sorted(by_cat.items())},
        'latency_p50_s': round(statistics.median(turn_secs), 2) if turn_secs else 0.0,
        'latency_p95_s': round(_pct(turn_secs, 0.95), 2),
        'avg_cost_per_case_usd': round(statistics.mean(costs), 5) if costs else 0.0,
        'total_cost_usd': round(sum(costs), 4),
        'avg_model_calls_per_case': round(statistics.mean([r.model_calls for r in results]), 2) if results else 0.0,
        'flaky_cases': flaky,
    }


def to_markdown(summary: dict, results: list[CaseResult], model_id: str, provider: str = 'bedrock') -> str:
    lines = [
        '# Eval results',
        '',
        f"Provider: {provider} · Model: `{model_id}` · Run: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} · "
        f"{summary['cases']} cases, {summary['runs']} runs",
        '',
        '| Category | Passed | Rate |',
        '|---|---|---|',
    ]
    for cat, s in summary['by_category'].items():
        lines.append(f"| {cat} | {s['passed']}/{s['total']} | {s['rate']:.0%} |")
    lines += [
        f"| **Overall** | **{sum(r.passed for r in results)}/{len(results)}** | **{summary['pass_rate']:.0%}** |",
        '',
        f"- Latency per turn: p50 {summary['latency_p50_s']}s, p95 {summary['latency_p95_s']}s",
        f"- Cost: ${summary['avg_cost_per_case_usd']:.4f} per case on average, ${summary['total_cost_usd']:.4f} total",
        f"- Model calls per case: {summary['avg_model_calls_per_case']} on average",
    ]
    if summary['flaky_cases']:
        lines.append(f"- Flaky (passed some runs, failed others): {', '.join(summary['flaky_cases'])}")

    failed = [r for r in results if not r.passed]
    if failed:
        lines += ['', '## Failures', '']
        for r in failed:
            lines.append(f"**{r.case_id}** (run {r.run})")
            if r.error:
                lines.append(f'- error: {r.error}')
            for c in r.checks:
                if not c['passed']:
                    lines.append(f"- turn {c['turn']}: `{c['check']}` {c['detail']}".rstrip())
            if r.replies:
                lines.append(f"- last reply: {r.replies[-1][:300]!r}")
            lines.append('')
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--ids', nargs='*', help='only these case ids')
    ap.add_argument('--category', help='only this category')
    ap.add_argument('--repeats', type=int, default=1, help='runs per case (default 1)')
    ap.add_argument('--min-pass', type=float, default=0.0, help='exit 1 if pass rate is below this (0-1)')
    ap.add_argument('--price-in', type=float, default=DEFAULT_PRICE_IN, help='USD per 1M input tokens')
    ap.add_argument('--price-out', type=float, default=DEFAULT_PRICE_OUT, help='USD per 1M output tokens')
    ap.add_argument('--provider', choices=['bedrock', 'anthropic'], default=os.environ.get('MODEL_PROVIDER', 'bedrock'),
                    help='model provider for the agent loop (default: bedrock)')
    ap.add_argument('--list', action='store_true', help='list cases and exit')
    args = ap.parse_args(argv)

    cases = load_cases(ids=args.ids, category=args.category)
    if args.list:
        for c in cases:
            print(f"{c['category']:<15} {c['id']}")
        print(f'{len(cases)} cases')
        return 0
    if not cases:
        print('no cases matched')
        return 1

    os.environ['MODEL_PROVIDER'] = args.provider
    sys.path.insert(0, str(LAMBDA_DIR))
    import agent_loop  # noqa: E402  (needs AWS env vars)
    import dynamo_store  # noqa: E402
    from bedrock_client import GEN_MODEL_ID  # noqa: E402

    meter = UsageMeter(agent_loop.runtime)
    agent_loop.runtime = meter
    store = Store(place=dynamo_store.place_in_cart, clear=dynamo_store.clear_cart, read=dynamo_store.read_cart)
    index = build_product_index()

    results = []
    for case in cases:
        for run in range(1, args.repeats + 1):
            r = run_case(case, run, agent_loop.run_converse_loop, store, meter, index)
            results.append(r)
            status = 'PASS' if r.passed else 'FAIL'
            print(f"{status}  {case['category']:<15} {case['id']}" + (f'  (run {run})' if args.repeats > 1 else ''))

    summary = summarize(results, args.price_in, args.price_out)
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    (RESULTS_DIR / f'{stamp}-{args.provider}.json').write_text(
        json.dumps({'provider': args.provider, 'model': GEN_MODEL_ID, 'summary': summary, 'results': [r.__dict__ for r in results]}, indent=2, default=str)
    )
    report = to_markdown(summary, results, GEN_MODEL_ID, args.provider)
    latest = 'latest.md' if args.provider == 'bedrock' else f'latest-{args.provider}.md'
    (RESULTS_DIR / latest).write_text(report)
    print()
    print(report)
    return 0 if summary['pass_rate'] >= args.min_pass else 1


if __name__ == '__main__':
    sys.exit(main())
