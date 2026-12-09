def add_sections(dashboard, sections):
    spec = dashboard["spec"]
    rows = spec["layout"]["spec"]["rows"]
    at = next(i for i, r in enumerate(rows) if r["spec"]["title"] == "Traffic")
    elements = dict(spec["elements"])
    for section in sections:
        elements.update(section["elements"])
    layout = {
        **spec["layout"],
        "spec": {
            **spec["layout"]["spec"],
            "rows": rows[:at] + [s["row"] for s in sections] + rows[at:],
        },
    }
    return {
        **dashboard,
        "spec": {
            **spec,
            "elements": elements,
            "layout": layout,
            "variables": spec["variables"]
            + [v for s in sections for v in s["variables"]],
        },
    }


class FilterModule:
    def filters(self):
        return {"add_sections": add_sections}
