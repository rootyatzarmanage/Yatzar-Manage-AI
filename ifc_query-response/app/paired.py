"""Run both routes in alternating order, then check them against one fresh IFC read."""
from time import perf_counter
from analytics import LocalIndex
from verify_answer import verify


def prepare(inv):
    inv.reverse = False
    start = perf_counter()
    try:
        inv.local = LocalIndex(inv.model)
    except Exception as error:
        print("Local index unavailable", type(error).__name__, flush=True)
        inv.local = None
    return round(perf_counter() - start, 3)


def compare(engine, inv, path, sha, q, ask):
    def castor():
        return ask(engine, q, inv.facts(q))

    def local():
        if inv.local is None:
            raise RuntimeError("Index unavailable")
        return inv.local.ask(q)

    started = perf_counter()
    routes = {"castor": castor, "local": local}
    order = list(routes)
    if inv.reverse:
        order.reverse()
    inv.reverse = not inv.reverse
    results = {}
    for name in order:
        start = perf_counter()
        try:
            result = routes[name]()
        except Exception as error:
            print(name, type(error).__name__, flush=True)
            result = dict(unavailable=True, answer="Service unavailable. Check the local engine and retry.")
        result["seconds"] = round(perf_counter()-start, 6)
        results[name] = result

    shared = {}
    start = perf_counter()
    for result in results.values():
        result["check"] = verify(path, sha, q, result, shared)
    ms = round((perf_counter()-start)*1000)
    a, b = (results[k]["check"] for k in ("castor", "local"))
    comparison = "Agreement unverified"
    if "values" in a and "values" in b:
        x, y = a["values"], b["values"]
        if x == y:
            comparison = "Same result"
        elif isinstance(x[0], (float, int)) and not isinstance(x[0], bool):
            gap = abs(x[0]-y[0])
            comparison = f"Answers differ by {gap:.8g} {a['unit']}".strip()
            if len(x)>1:
                comparison += f" · missing counts differ by {abs(x[1]-y[1])}"
        else:
            comparison = "Different results"
    return dict(**results, order=order, agreement=comparison, check_ms=ms,
                elapsed=round(perf_counter()-started, 4))
