"""Proof for the feature "hotspots report": in a project with an order parser, a render/read pair and an order status
that moves new -> paid -> shipped, `kit report hotspots` lists all three as uncovered; once a `property` row tests them,
the report says which row covers each. Runs on the verify driver; writes $KIT_EVIDENCE_DIR/hotspots.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive

NAME = "hotspots"
ORDERS = '''import json

STATUS_LINE = "status: %s"


def parse_order(text):
    return json.loads(text)


def render_status(order):
    return STATUS_LINE % order["status"]


def read_status(line):
    return line[len(STATUS_LINE) - 2:]


def advance(order):
    if order["status"] == "new":
        order["status"] = "paid"
    elif order["status"] == "paid":
        order["status"] = "shipped"
    return order
'''
PROPERTY = '''import json
import os
import random

from app import orders

rng = random.Random(int(os.environ.get("KIT_SEED", "1")))
for _ in range(int(os.environ.get("KIT_RUNS", "50"))):
    order = {"status": rng.choice(["new", "paid", "shipped"])}
    assert orders.parse_order(json.dumps(order)) == order
    assert orders.read_status(orders.render_status(order)) == order["status"]
'''
ROW = 'property  "orders round trip"  run="python3 tests/prop_orders.py"\n'


def scenario(drive: Drive) -> bool:
    drive.branch("orders", {"app/orders.py": ORDERS}, "Add orders")
    before = drive.kit(["report", "hotspots"], log=True).stdout
    with open(os.path.join(drive.sb.agent, "kit-settings"), "a", encoding="utf-8") as handle:
        handle.write(ROW)
    drive.commit({"tests/prop_orders.py": PROPERTY}, "Test orders with a property row")
    drive.say("the agent adds a property row: " + ROW.strip(), "")
    after = drive.kit(["report", "hotspots"], log=True).stdout
    found = drive.kit(["report", "hotspots", "--json"]).stdout
    uncovered = ["`parse_order` (parser)" in before, "`render_status \u2194 read_status` (round trip)" in before,
                 "`status` (state machine): moves between new, paid, shipped" in before, before.count("no property row") >= 3]
    covered = ["`parse_order` (parser): named parse_order; property: orders round trip" in after,
               "read_status` (round trip): writer and reader share STATUS_LINE; property: orders round trip" in after,
               "property: orders round trip" in after.split("## State machines")[1], '"covered_by"' in found]
    drive.say("uncovered before: %s; covered after: %s" % (uncovered, covered))
    return all(uncovered) and all(covered)


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario))
