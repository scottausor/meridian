"""Drive the `commodex eq ...` CLI against a temp database and a fake feed.

Verifies the argument wiring, that the equities group does not disturb
the commodity parser, and that every subcommand renders without a GUI.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from finalterminal.cli import build_parser
from finalterminal.equities import cli as eqcli, provider, store as eqstore
from test_equities import FakeBackend

TMP = Path(__file__).parent / "equities_cli_test.duckdb"
if TMP.exists():
    TMP.unlink()

# Point the store at a scratch file and the provider at the fake feed.
eqstore.EQUITIES_DB_PATH = TMP
_real_open = eqstore.open_equity_store


def open_scratch(path=None, read_only=False):
    return _real_open(TMP, read_only=False)


eqstore.open_equity_store = open_scratch
eqcli.open_equity_store = open_scratch

_real_provider = provider.YahooProvider


class FakeProvider(_real_provider):
    def __init__(self, *a, **k):
        super().__init__(backend=FakeBackend(), workers=6)


provider.YahooProvider = FakeProvider
eqcli.YahooProvider = FakeProvider
sys.modules["finalterminal.equities.service"].YahooProvider = FakeProvider

PASS, FAIL = [], []


def run(argv, expect=0):
    parser = build_parser()
    args = parser.parse_args(argv)
    handler_ok = args.action == "eq"
    code = eqcli.main(args) if handler_ok else None
    ok = handler_ok and code == expect
    (PASS if ok else FAIL).append(" ".join(argv))
    print(f"\n{'ok  ' if ok else 'FAIL'} $ commodex {' '.join(argv)}"
          f"   -> exit {code}")
    return code


def check(name, condition):
    (PASS if condition else FAIL).append(name)
    print(f"  {'ok  ' if condition else 'FAIL'} {name}")


print("=" * 70)
print("argument parsing")
print("=" * 70)
parser = build_parser()
a = parser.parse_args(["eq", "refresh", "NVDA", "--period", "1y"])
check("eq refresh parses", (a.action, a.eq_action, a.symbols, a.period)
      == ("eq", "refresh", ["NVDA"], "1y"))
a = parser.parse_args(["eq", "quote", "AAPL", "--range", "5Y"])
check("eq quote parses", (a.eq_action, a.symbol, a.range) == ("quote", "AAPL", "5Y"))
a = parser.parse_args(["eq"])
check("bare eq parses", a.eq_action is None)

# The commodity side of the parser must be untouched by the new group.
a = parser.parse_args(["render", "API4 CRV GO", "--width", "120"])
check("commodity render intact",
      (a.action, a.command, a.width) == ("render", "API4 CRV GO", 120))
for name in ("gui", "tui", "migrate", "status", "refresh"):
    check(f"commodity `{name}` intact",
          parser.parse_args([name]).action == name)

print()
print("=" * 70)
print("subcommands")
print("=" * 70)

run(["eq", "status"], expect=1)          # empty cache
run(["eq", "dash"], expect=1)            # empty cache
run(["eq", "refresh", "--period", "1y"])
run(["eq", "status"])
run(["eq", "dash"])
run(["eq", "quote", "NVDA"])
run(["eq", "quote", "^GSPC", "--range", "6M"])
run(["eq", "quote", "SPCX"], expect=1)   # never-listed ticker
run(["eq", "refresh", "MSFT"])
run(["eq", "check"])

store = open_scratch()
try:
    check("bars cached", store.count("equity_bars") > 9000)
    check("quotes cached", store.count("equity_quotes") >= 38)
    check("profile cached for the deep refresh", store.count("equity_profile") == 1)
    check("SPCX has no bars", store.bars("SPCX").empty)
    check("SPCX quote row recorded",
          not store.latest_quotes(["SPCX"]).empty)
    covered = set(store.coverage()["symbol"])
    check("37 of 38 symbols covered", len(covered) == 37)
finally:
    store.close()

TMP.unlink(missing_ok=True)
for suffix in (".wal",):
    Path(str(TMP) + suffix).unlink(missing_ok=True)

print()
print("=" * 70)
print(f"{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    for name in FAIL:
        print("  FAILED:", name)
    sys.exit(1)

