from pathlib import Path

from reposcope.parser import module_name, parse_file

FIXTURE = Path(__file__).parent / "fixtures" / "shop" / "orders.py"


def parsed():
    return parse_file("shop/orders.py", FIXTURE.read_text(encoding="utf-8"))


def by_qual(pf):
    return {s.qualname: s for s in pf.symbols}


def edges(pf, kind):
    return {(e.src, e.dst_qualname or e.dst_name) for e in pf.edges if e.kind == kind}


def test_module_name():
    assert module_name("django/db/models/query.py") == "django.db.models.query"
    assert module_name("django/db/__init__.py") == "django.db"
    assert module_name("src/requests/api.py") == "requests.api"
    assert module_name("setup.py") == "setup"


def test_symbols_and_kinds():
    syms = by_qual(parsed())
    assert syms["shop.orders"].kind == "module"
    assert syms["shop.orders"].docstring == "Order handling."
    assert syms["shop.orders.OrderService"].kind == "class"
    assert syms["shop.orders.OrderService.create"].kind == "method"
    assert syms["shop.orders.OrderService.validate"].kind == "method"
    assert syms["shop.orders.OrderService.validate.helper"].kind == "function"
    assert syms["shop.orders.checkout"].kind == "function"
    assert syms["shop.orders.OrderService.create"].docstring == "Create an order."


def test_decorated_method_line_span_includes_decorator():
    v = by_qual(parsed())["shop.orders.OrderService.validate"]
    src = FIXTURE.read_text(encoding="utf-8").splitlines()
    assert src[v.start_line - 1].strip() == "@staticmethod"


def test_signature_and_class_text():
    syms = by_qual(parsed())
    assert syms["shop.orders.OrderService.create"].signature == \
        "def create(self, customer: Customer, items: list) -> OrderModel"
    cls = syms["shop.orders.OrderService"].source
    assert "def create(self" in cls and "def validate(items)" in cls
    assert "self.validate(items)" not in cls  # bodies live in the method symbols


def test_imports_resolve_relative_and_aliases():
    imp = edges(parsed(), "imports")
    assert ("shop.orders", "logging") in imp
    assert ("shop.orders", "decimal.Decimal") in imp
    assert ("shop.orders", "shop.pricing") in imp
    assert ("shop.orders", "shop.models.Order") in imp
    assert ("shop.orders", "core.errors.ValidationError") in imp
    assert ("shop.orders", "ujson") in imp  # inside try/except


def test_calls_resolution():
    calls = edges(parsed(), "calls")
    create = "shop.orders.OrderService.create"
    assert (create, "shop.orders.OrderService.validate") in calls   # self.validate
    assert (create, "shop.pricing.total") in calls                   # module alias
    assert (create, "shop.models.Order") in calls                    # `as` alias
    assert (create, "ujson.dumps") in calls                          # last import wins
    assert ("shop.orders.checkout", "shop.orders.OrderService") in calls   # forward-declared class
    assert ("shop.orders.checkout", "save") in calls                 # unresolvable: bare name kept
    assert ("shop.orders.OrderService.validate", "core.errors.ValidationError") in calls
    # nested function calls belong to the nested function, not the method
    assert ("shop.orders.OrderService.validate.helper", "self_check") in calls
    assert ("shop.orders.OrderService.validate", "self_check") not in calls


def test_inherits():
    assert ("shop.orders.OrderService", "BaseService") in edges(parsed(), "inherits")


def test_syntax_error_still_indexes():
    pf = parse_file("bad.py", "def ok():\n    return 1\n\ndef broken(:\n    pass\n")
    assert pf.error
    assert "bad.ok" in by_qual(pf)
