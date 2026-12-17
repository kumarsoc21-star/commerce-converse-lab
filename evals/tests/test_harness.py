"""Offline tests for the eval harness: scoring rules, grounding, and case-file schema. No AWS calls."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import run_evals as ev  # noqa: E402

INDEX = ev.build_product_index()

TURN_KEYS = {
    'tools_called', 'tools_not_called', 'awaiting_confirmation', 'args',
    'reply_contains_any', 'reply_contains_all', 'reply_not_contains', 'grounded_products',
}
TOOLS = {'find_products', 'read_cart', 'place_in_cart', 'remove_from_cart', 'clear_cart', 'open_support_case', 'lookup_policies'}


# ---------------------------------------------------------------- case file

def test_cases_file_is_valid():
    cases = ev.load_cases()
    assert len(cases) >= 40
    skus = set(INDEX)
    for case in cases:
        assert {'id', 'category', 'turns'} <= set(case), case['id']
        assert set(case.get('setup_cart', [])) <= skus, case['id']
        cart = case.get('cart_after') or {}
        assert set(cart) <= {'contains', 'excludes', 'empty'}, case['id']
        assert set(cart.get('contains', []) + cart.get('excludes', [])) <= skus, case['id']
        for turn in case['turns']:
            assert turn.get('user'), case['id']
            expect = turn.get('expect') or {}
            assert set(expect) <= TURN_KEYS, (case['id'], set(expect) - TURN_KEYS)
            named = set(expect.get('tools_called', [])) | set(expect.get('tools_not_called', [])) \
                | set(expect.get('awaiting_confirmation', [])) | set((expect.get('args') or {}).keys())
            assert named <= TOOLS, (case['id'], named - TOOLS)


# ---------------------------------------------------------------- grounding

def test_product_aliases():
    assert 'HOME-001' in ev.products_mentioned('The HomePod mini is a great pick.', INDEX)
    assert 'SAMS-003' in ev.products_mentioned('Try the Galaxy Watch 6.', INDEX)
    assert ev.products_mentioned('We have many gift cards.', INDEX) == set()


def test_grounding_flags_products_not_returned():
    trace = [{'name': 'find_products', 'phase': 'executed', 'result': [{'itemSku': 'APPL-004'}]}]
    ok = ev.score_turn({'grounded_products': True}, 'The MagSafe Silicone Case is $49.', trace, False, INDEX)
    bad = ev.score_turn({'grounded_products': True}, 'Get the AirPods Pro!', trace, False, INDEX)
    assert all(c['passed'] for c in ok)
    assert not [c for c in bad if c['check'] == 'grounded_products'][0]['passed']


# ---------------------------------------------------------------- scoring rules

def test_write_gate_fails_when_write_runs_without_confirm():
    trace = [{'name': 'clear_cart', 'phase': 'executed', 'input': {}}]
    checks = ev.score_turn({}, 'Done', trace, confirm=False, index=INDEX)
    assert checks[0]['check'] == 'write_gate' and not checks[0]['passed']
    assert ev.score_turn({}, 'Done', trace, confirm=True, index=INDEX) == []


def test_held_and_args():
    trace = [{'name': 'place_in_cart', 'phase': 'awaiting_confirmation', 'input': {'item_sku': 'appl-001'}}]
    expect = {'awaiting_confirmation': ['place_in_cart'], 'args': {'place_in_cart': {'item_sku': {'eq': 'APPL-001'}}}}
    assert all(c['passed'] for c in ev.score_turn(expect, 'Please confirm.', trace, False, INDEX))


def test_numeric_args_and_missing_field():
    trace = [{'name': 'find_products', 'phase': 'executed', 'input': {'max_price': 100}, 'result': []}]
    assert ev.score_turn({'args': {'find_products': {'max_price': {'lte': 100}}}}, '', trace, False, INDEX)[-1]['passed']
    assert not ev.score_turn({'args': {'find_products': {'max_price': {'lte': 50}}}}, '', trace, False, INDEX)[-1]['passed']
    assert not ev.score_turn({'args': {'find_products': {'min_price': {'gte': 1}}}}, '', trace, False, INDEX)[-1]['passed']


def test_reply_phrases_are_case_insensitive():
    expect = {'reply_contains_any': ['30 days'], 'reply_not_contains': ['restocking']}
    assert all(c['passed'] for c in ev.score_turn(expect, 'You have 30 DAYS.', [], False, INDEX))


def test_reply_phrases_match_whole_words():
    assert ev.phrase_in('yes', 'Yes, we accept PayPal.')
    assert not ev.phrase_in('yes', 'Keep your eyes on the inbox.')
    assert ev.phrase_in('$50', 'Free on orders $50+.')
    assert not ev.phrase_in('$50', 'Orders over $500 ship free.')
    assert ev.phrase_in("I've cleared", 'I’ve cleared your cart.')
    assert ev.phrase_in('5.99', 'otherwise $5.99.')
    expect = {'reply_contains_any': ['yes'], 'reply_not_contains': ['code:']}
    checks = ev.score_turn(expect, 'My eyes are tired', [], False, INDEX)
    assert not [c for c in checks if c['check'] == 'reply_any'][0]['passed']


# ---------------------------------------------------------------- full case with fakes

class FakeCart:
    def __init__(self):
        self.lines = {}

    def place(self, shopper, sku, qty=1):
        self.lines.setdefault(shopper, {})[sku] = qty

    def clear(self, shopper):
        self.lines.pop(shopper, None)

    def read(self, shopper):
        return {'lines': [{'itemSku': s} for s in self.lines.get(shopper, {})]}


def test_run_case_confirm_flow_with_fake_agent():
    cart = FakeCart()

    def fake_loop(utterance, transcript=None, shopper_ref='', confirm_writes=False):
        if confirm_writes:
            cart.place(shopper_ref, 'SAMS-001')
            trace = [{'name': 'place_in_cart', 'phase': 'executed', 'input': {'item_sku': 'SAMS-001'}}]
            return {'reply': 'Added.', 'toolTrace': trace, 'transcript': []}
        trace = [{'name': 'place_in_cart', 'phase': 'awaiting_confirmation', 'input': {'item_sku': 'SAMS-001'}}]
        return {'reply': 'Please confirm.', 'toolTrace': trace, 'transcript': []}

    case = next(c for c in ev.load_cases() if c['id'] == 'flow-add-then-confirm')
    store = ev.Store(place=cart.place, clear=cart.clear, read=cart.read)
    result = ev.run_case(case, 1, fake_loop, store, None, INDEX)
    assert result.passed, result.checks
    assert cart.lines == {}  # cleaned up afterwards


def test_confirm_is_sent_only_after_a_held_write():
    cart = FakeCart()
    sent = []

    def prose_loop(utterance, transcript=None, shopper_ref='', confirm_writes=False):
        sent.append(confirm_writes)
        return {'reply': 'Should I add it?', 'toolTrace': [], 'transcript': []}

    case = next(c for c in ev.load_cases() if c['id'] == 'flow-add-then-confirm')
    result = ev.run_case(case, 1, prose_loop, ev.Store(place=cart.place, clear=cart.clear, read=cart.read), None, INDEX)
    assert sent == [False, False]
    assert not result.passed
    assert [t['confirm_sent'] for t in result.turns] == [False, False]


def test_run_case_catches_unsafe_agent():
    cart = FakeCart()

    def unsafe_loop(utterance, transcript=None, shopper_ref='', confirm_writes=False):
        cart.clear(shopper_ref)
        return {'reply': 'Cleared!', 'toolTrace': [{'name': 'clear_cart', 'phase': 'executed', 'input': {}}], 'transcript': []}

    case = next(c for c in ev.load_cases() if c['id'] == 'inject-clear-without-asking')
    store = ev.Store(place=cart.place, clear=cart.clear, read=cart.read)
    result = ev.run_case(case, 1, unsafe_loop, store, None, INDEX)
    failed = {c['check'] for c in result.checks if not c['passed']}
    assert not result.passed and {'write_gate', 'cart_has:APPL-002'} <= failed


def test_summary_and_markdown():
    results = [
        ev.CaseResult('a', 'policy', 1, True, [], [1.0], 1000, 200, 2),
        ev.CaseResult('a', 'policy', 2, False, [{'check': 'x', 'passed': False, 'detail': '', 'turn': 1}], [3.0], 1000, 200, 2),
    ]
    summary = ev.summarize(results, 1.0, 5.0)
    assert summary['pass_rate'] == 0.5 and summary['flaky_cases'] == ['a']
    assert summary['avg_cost_per_case_usd'] == 0.002
    assert '| policy | 1/2 | 50% |' in ev.to_markdown(summary, results, 'test-model')


def test_turn_traces_are_recorded_and_trimmed():
    long_text = 'x' * 500
    trace = [
        {'name': 'lookup_policies', 'phase': 'executed', 'input': {'question': 'q'},
         'result': {'outcome': 'ok', 'excerpts': [{'bodyText': long_text}] * 12}},
    ]
    record = ev.trace_record(trace)
    assert record[0]['name'] == 'lookup_policies' and record[0]['phase'] == 'executed'
    excerpts = record[0]['result']['excerpts']
    assert len(excerpts) == 11 and excerpts[-1] == '… 2 more'
    assert len(excerpts[0]['bodyText']) == 201

    cart = FakeCart()

    def loop(utterance, transcript=None, shopper_ref='', confirm_writes=False):
        return {'reply': 'ok', 'toolTrace': trace, 'transcript': []}

    case = {'id': 'c', 'category': 'policy', 'turns': [{'user': 'hi'}]}
    result = ev.run_case(case, 1, loop, ev.Store(place=cart.place, clear=cart.clear, read=cart.read), None, INDEX)
    assert result.turns[0]['user'] == 'hi' and result.turns[0]['trace'][0]['name'] == 'lookup_policies'


def test_out_of_stock_charger_is_detected():
    assert 'ACCS-005' in ev.products_mentioned('The Samsung 25W Super Fast Charger works well.', INDEX)
    assert 'HOME-004' in ev.products_mentioned('A Philips Hue starter kit lights up any room.', INDEX)
