"""Typed finite expressions. No Python evaluation or external calls."""

from itertools import product


def require(condition, message):
    if not condition:
        raise ValueError(message)


def domain(values):
    require(isinstance(values, list) and bool(values), "domain/allowed values must be nonempty")
    require(
        all(type(value) is bool for value in values) or all(type(value) is str and value for value in values),
        "values must be uniformly boolean or nonempty strings",
    )
    require(len(set(values)) == len(values), "duplicate domain values")
    return frozenset(values)


def expression_type(expression, variables, *, depth=0, counter=None):
    counter = [0] if counter is None else counter
    counter[0] += 1
    require(depth <= 32 and counter[0] <= 256, "expression exceeds 32 levels or 256 nodes")
    require(isinstance(expression, dict), "expression must be an object")
    op = expression.get("op")
    fields = {
        "const": {"op", "value"},
        "var": {"op", "name"},
        "and": {"op", "args"},
        "or": {"op", "args"},
        "not": {"op", "arg"},
        "eq": {"op", "left", "right"},
        "in": {"op", "arg", "values"},
        "if": {"op", "test", "then", "else"},
    }
    require(op in fields and set(expression) == fields[op], "unknown expression operator or fields")

    def child(value):
        return expression_type(value, variables, depth=depth + 1, counter=counter)

    boolean = frozenset({False, True})
    if op == "const":
        return domain([expression["value"]]), set()
    if op == "var":
        name = expression["name"]
        require(isinstance(name, str) and name in variables, "unknown expression variable")
        return domain(variables[name]["domain"]), {name}
    if op in {"and", "or"}:
        args = expression["args"]
        require(isinstance(args, list) and 1 <= len(args) <= 256, "boolean operator needs 1..256 arguments")
        items = [child(arg) for arg in args]
        require(all(values <= boolean for values, _ in items), "boolean operator needs boolean inputs")
        return boolean, set().union(*(refs for _, refs in items))
    if op == "not":
        values, refs = child(expression["arg"])
        require(values <= boolean, "not needs a boolean input")
        return boolean, refs
    if op == "eq":
        left, lrefs = child(expression["left"])
        right, rrefs = child(expression["right"])
        require(type(next(iter(left))) is type(next(iter(right))), "eq inputs must have the same type")
        return boolean, lrefs | rrefs
    if op == "in":
        values, refs = child(expression["arg"])
        allowed = domain(expression["values"])
        require(type(next(iter(values))) is type(next(iter(allowed))), "in values must match the input type")
        return boolean, refs
    test, trefs = child(expression["test"])
    left, lrefs = child(expression["then"])
    right, rrefs = child(expression["else"])
    require(test <= boolean, "if test must be boolean")
    require(type(next(iter(left))) is type(next(iter(right))), "if branches must have the same type")
    return left | right, trefs | lrefs | rrefs


def evaluate(expression, values):
    op = expression["op"]
    if op == "const":
        return expression["value"]
    if op == "var":
        return values[expression["name"]]
    if op == "and":
        return all(evaluate(arg, values) for arg in expression["args"])
    if op == "or":
        return any(evaluate(arg, values) for arg in expression["args"])
    if op == "not":
        return not evaluate(expression["arg"], values)
    if op == "eq":
        return evaluate(expression["left"], values) == evaluate(expression["right"], values)
    if op == "in":
        return evaluate(expression["arg"], values) in expression["values"]
    return evaluate(expression["then"] if evaluate(expression["test"], values) else expression["else"], values)


def validate_specification(spec):
    variables = {}
    for variable in spec["variables"]:
        name = variable["id"]
        require(isinstance(name, str) and name and name not in variables, "duplicate/empty variable ID")
        domain(variable["domain"])
        for field in ("meaning", "entity", "time"):
            require(bool(variable[field].strip()), f"variable {field} must explain its definition")
        variables[name] = variable
    require(bool(variables), "specification needs variables")
    choices = {name: [] for name, variable in variables.items() if variable["role"] == "endogenous"}
    require(bool(choices), "specification needs an endogenous variable")
    ids = set()
    for equation in spec["equations"]:
        require(equation["id"] and equation["id"] not in ids, "duplicate/empty equation ID")
        ids.add(equation["id"])
        target = equation["target"]
        require(target in choices, "equation target must be endogenous")
        values, refs = expression_type(equation["expression"], variables)
        require(values <= domain(variables[target]["domain"]), "equation is not total within the target domain")
        require(
            bool(equation.get("evidence_ids") or equation.get("assumption_ids") or equation.get("acceptance_ids")),
            "each equation needs explicit evidence, assumptions, or acceptance records",
        )
        choices[target].append({**equation, "parents": sorted(refs)})
    require(all(choices.values()), "each endogenous variable needs at least one candidate equation")
    return variables, {name: sorted(items, key=lambda item: item["id"]) for name, items in sorted(choices.items())}


def topological(equations):
    remaining = {key: set(equation["parents"]) & equations.keys() for key, equation in equations.items()}
    order = []
    while remaining:
        ready = sorted(key for key, parents in remaining.items() if not parents)
        if not ready:
            return None
        order.extend(ready)
        for key in ready:
            del remaining[key]
        for parents in remaining.values():
            parents.difference_update(ready)
    return order


def model_values(equations, order, background, intervention=None):
    values = dict(background)
    intervention = intervention or {}
    for name in order:
        values[name] = intervention[name] if name in intervention else evaluate(equations[name]["expression"], values)
    return {name: values[name] for name in order}


def backgrounds(variables):
    names = sorted(name for name, item in variables.items() if item["role"] == "background")
    for values in product(*(variables[name]["domain"] for name in names)):
        yield dict(zip(names, values, strict=True))


def validate_constraint(constraint, variables, choices):
    kind, name = constraint["kind"], constraint["variable"]
    require(name in variables, "constraint references unknown variable")
    if kind == "equation":
        require(name in choices, "equation constraint target must be endogenous")
        allowed = {item["id"] for item in choices[name]}
    else:
        expected_role = "background" if kind == "background" else "endogenous"
        require(variables[name]["role"] == expected_role, "constraint variable has the wrong role")
        allowed = domain(variables[name]["domain"])
    require(domain(constraint["allowed"]) <= allowed, "constraint values are outside the declared domain")


def validate_intervention(item, variables):
    for name, value in item["assignments"].items():
        require(
            name in variables and variables[name]["role"] == "endogenous",
            "intervention must target endogenous variables",
        )
        require(domain([value]) <= domain(variables[name]["domain"]), "intervention value outside domain")


def validate_scenario(item, variables):
    require(
        bool(item["horizon"].strip()) and bool(item["verification_indicators"]),
        "scenario needs horizon and verification indicators",
    )
    require(bool(item.get("assumption_ids") or item.get("evidence_ids")), "scenario needs explicit conditions' basis")
    for condition in item["conditions"]:
        name = condition["variable"]
        require(name in variables, "unknown scenario variable")
        require(domain(condition["allowed"]) <= domain(variables[name]["domain"]), "scenario values outside domain")
