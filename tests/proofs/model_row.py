"""Proof for the feature "model rows": a project has an order status that moves new -> paid -> shipped and a `model`
row whose model check explores every order of events and whose covers= names app/orders.py. `kit report hotspots` says
the state machine has that model row; the agent changes only app/orders.py, opens a PR, and the Runner runs the model
row because the code it models changed, then writes "Formal model: applied" into the PR body. Runs on the verify driver; writes $KIT_EVIDENCE_DIR/model-row.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive

from kit import preflight, review

NAME = "model-row"
ORDERS = '''def advance(order):
    if order["status"] == "new":
        order["status"] = "paid"
    elif order["status"] == "paid":
        order["status"] = "shipped"
    return order


def cancel(order):
    if order["status"] != "shipped":
        order["status"] = "cancelled"
    return order
'''
MODEL = '''import collections
import os
import sys

sys.path.insert(0, os.getcwd())

from app import orders

seen, queue = {"new"}, collections.deque(["new"])
while queue:
    status = queue.popleft()
    for step in (orders.advance, orders.cancel):
        after = step({"status": status})["status"]
        assert not (status == "shipped" and after != "shipped"), "a shipped order moved to %s" % after
        if after not in seen:
            seen.add(after)
            queue.append(after)
print("orders model: %d states (%s), shipped never moves" % (len(seen), ", ".join(sorted(seen))))
sys.exit(0 if seen == {"new", "paid", "shipped", "cancelled"} else 1)
'''
IS_OPEN = '''

def is_open(order):
    return order["status"] in ("new", "paid")
'''
SANDBOX = {"extra_settings": 'model  "orders lifecycle"  run="python3 tests/model_orders.py"  covers=app/orders.py\n',
           "reviewer": """if grep -Fq 'Formal model for hard state machines: applied: kit: model row ran on this commit: orders lifecycle' pr.md; then
    FAKE_NOTE='Reviewer saw the passing orders model'
fi
""",
           "extra_files": {"app/__init__.py": "", "app/orders.py": ORDERS, "tests/model_orders.py": MODEL}}


def scenario(drive: Drive) -> bool:
    report = drive.kit(["report", "hotspots"], log=True).stdout
    drive.branch("open-orders", {"app/orders.py": ORDERS + IS_OPEN}, "Say which orders are still open")
    number = drive.open_pr("Say which orders are still open")
    drive.poll()
    verdict = drive.comment(number, review.MARKER)
    drive.show("review before the Runner updates the PR", verdict)
    body = drive.body(number)
    drive.show("the PR body the Runner wrote", body)
    mark = preflight.parse_marks(body).get(preflight.norm("Formal model for hard state machines"))
    drive.say("Formal model mark: %r" % (mark,))
    return ("Reviewer saw the passing orders model" in verdict
            and "model: orders lifecycle" in report and mark is not None and mark[0] == "applied"
            and "model row ran on this commit: orders lifecycle" in mark[1])


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario, **SANDBOX))
