"""Render a catalog definition with Graphviz: python -m scripts.render_behavior_diagram NAME."""

import argparse
import subprocess
from collections import defaultdict
from enum import Enum
from html import escape
from json import dumps
from pathlib import Path
from textwrap import wrap

from perception.object_detection import DEFAULT_MODEL
from perception.object_tracks import FRESH_S, LOST_S
from robot_profiles.lamp import lamp_profile


def value_lines(value):
    if isinstance(value, dict):
        return [f"{key}  →  {line}" for key, item in value.items() for line in value_lines(item)] or ["none"]
    if isinstance(value, (tuple, list)):
        return [", ".join(map(str, value)) or "none"]
    if isinstance(value, Enum):
        return [str(value.value)]
    if isinstance(value, bool):
        return [str(value).lower()]
    return [str(value)]


def field_rows(behavior, names):
    rows = []
    for name in names:
        value = getattr(behavior, name)
        if name == "arguments":
            value = "None (caller supplies arguments)" if value is None else dumps(value, ensure_ascii=False)
        lines = [escape(part) for line in value_lines(value)
                 for part in wrap(line, width=43, break_long_words=False, break_on_hyphens=False)]
        label = {"start_modes": "Supported start_modes", "preconditions": "Declared preconditions"}.get(name, name)
        rows.append(f'<TR><TD ALIGN="LEFT" VALIGN="TOP"><FONT COLOR="#42556a">{label}</FONT></TD>'
                    f'<TD ALIGN="LEFT" BALIGN="LEFT">{"<BR/>".join(lines)}</TD></TR>')
    return "".join(rows)


def card(heading, rows, color):
    return ('<<TABLE BORDER="1" COLOR="#a7b9c6" BGCOLOR="white" CELLBORDER="0" '
            'CELLSPACING="0" CELLPADDING="7">'
            f'<TR><TD COLSPAN="2" BGCOLOR="{color}" ALIGN="LEFT">'
            f'<FONT COLOR="white" POINT-SIZE="16"><B>{escape(heading)}</B></FONT></TD></TR>'
            f'{rows}</TABLE>>')


def box(node, title, rows="", color="#285a70"):
    return f'{node} [shape=plain, label={card(title, rows, color)}];'


def note(text):
    return f'<TR><TD COLSPAN="2" ALIGN="LEFT">{escape(text)}</TD></TR>'


def resource_flow(behavior, binding, yieldable, interrupt):
    replace_allowed = interrupt and (behavior.replace or behavior.cancel_existing)
    borrow_allowed = interrupt and behavior.borrow
    names = ["requires", "interrupt_on", "cancel_existing"]
    if not borrow_allowed:
        names.append("borrow")
    if not replace_allowed:
        names.append("replace")
    rows = note("Check every claim before interrupting an owner.") + field_rows(behavior, names)
    if binding.claims != behavior.requires:
        rows += note("Binding claims: " + ", ".join(value_lines(binding.claims)))
    if not binding.claims:
        return [box("claims", "Is another run using this binding?", rows),
                'claims -> grant [label="No"];', 'grant [label="Admit run"];',
                'claims -> occupied [label="Yes"];',
                'occupied [label="Failed\\nALREADY_RUNNING", fillcolor="#fcebe7"];']
    lines = [box("claims", "Can all resource claims be granted?", rows),
             'grant [label="Acquire all claims", fillcolor="#e2f1eb"];',
             'claims -> grant [label="Free or compatible", weight=8];',
             'claims -> busy [label="Any blocker"];',
             'busy [label="Failed\\nRESOURCE_BUSY", fillcolor="#fcebe7"];']
    if yieldable:
        lines.extend([box("yielding", "Stop yielding movement", note(", ".join(yieldable))),
                      'claims -> yielding [label="Owner yields"];', 'yielding -> grant;'])
    if borrow_allowed:
        lines.extend([box("loan", "Borrow from eligible owner", field_rows(behavior, ("borrow",))),
                      'claims -> loan [label="Can borrow"];', 'loan -> grant;'])
    if replace_allowed:
        lines.extend([box("retire", "Cancel eligible runs", field_rows(behavior, ("replace",))),
                      'claims -> retire [label="Can replace"];', 'retire -> grant;'])
    return lines


def admission_flow(behavior, binding, yieldable):
    """Expand the explicit-request path through Runtime._start and ResourceBoard.acquire."""
    interrupt = "explicit" in behavior.interrupt_on
    early = binding.check_before_admission or (interrupt and (behavior.replace or behavior.cancel_existing))
    lines = [box("request", "Explicit request", field_rows(behavior, ("start_modes", "arguments"))),
             *resource_flow(behavior, binding, yieldable, interrupt)]
    current = "request"
    ready = ""
    if binding.prepare:
        follow = behavior.capability == "follow_object"
        title = "Can the requested target be selected?" if follow else "Prepare arguments"
        details = ""
        if follow:
            details = note(f"Latest scene is at most {FRESH_S:g} s old.")
            details += note("Object selector resolves to one visible track.")
        if not behavior.preconditions:
            details += field_rows(behavior, ("preconditions",))
        lines.extend([box("prepare", title, details), 'request -> prepare [weight=8];',
                      'prepare -> rejected [label="Not met"];',
                      'rejected [label="Failed\\nEXECUTION_FAILED", fillcolor="#fcebe7"];'])
        current = "prepare"
        ready = "Met"
        if interrupt and behavior.cancel_existing and binding.matches_active:
            lines.extend(['prepare -> reuse [label="Met · reusable active target"];',
                          'reuse [label="Continue existing run\\nRetire its replaceable borrowers"];'])
            ready = "Met · needs admission"

    if behavior.preconditions or not binding.prepare:
        title = "Are the preconditions met?" if behavior.preconditions else "Preconditions"
        lines.append(box("checks", title, field_rows(behavior, ("preconditions",))))
        if behavior.preconditions:
            lines.extend(['checks -> unmet [label="Not met"];',
                          'unmet [label="Failed\\nPRECONDITION_FAILED", fillcolor="#fcebe7"];'])
        passed = "Met" if behavior.preconditions else "None declared"
        if behavior.preconditions and not early:
            return [*lines, f'{current} -> claims [label="{ready}", weight=8];',
                    'grant -> checks;', f'checks -> state_running [label="{passed}"];']
        lines.append(f'{current} -> checks [label="{ready}", weight=8];')
        current, ready = "checks", passed
    return [*lines, f'{current} -> claims [label="{ready}", weight=8];',
            'grant -> state_running [label="start", weight=8];']


def diagram_dot(name, profile):
    behavior = profile.behaviors[name]
    binding = profile.bindings[behavior.capability]
    chart = behavior.statechart
    yieldable = [peer for peer, other in profile.behaviors.items()
                 if (set(other.yields) & binding.claims.keys()) - set(behavior.yields)]
    lines = [
        'digraph behavior {',
        'graph [bgcolor="white", pad=".22", nodesep=".30", ranksep=".32", '
        'fontname="DejaVu Sans", fontcolor="#163449", labelloc=t, labeljust=l];',
        f'graph [label=<<FONT POINT-SIZE="22"><B>{escape(name)}</B></FONT><BR ALIGN="LEFT"/>'
        f'<FONT POINT-SIZE="12">Lamp profile · explicit admission path · statechart = {escape(chart.__name__)}</FONT>'
        '<BR ALIGN="LEFT"/>>];',
        'node [fontname="DejaVu Sans", fontsize=11, fontcolor="#182f40", color="#7792a2", '
        'shape=box, style="rounded,filled", fillcolor="#eef4f6", margin="0.12,0.08"];',
        'edge [fontname="DejaVu Sans", fontsize=10, fontcolor="#344f64", color="#537587", arrowsize=.65];',
        *admission_flow(behavior, binding, yieldable),
    ]
    edges = defaultdict(list)
    for state in chart.states:
        if state.id == "acquiring":
            continue  # Expanded into the admission decisions above.
        node = "state_" + state.id
        if state.id == "running":
            rows = field_rows(behavior, ("capability", "cycles", "adjustable_cycles", "continuous",
                                         "lends", "yields", "emits", "handles"))
            lines.append(box(node, "Running", rows, "#19695e"))
        else:
            attrs = 'peripheries=2, fillcolor="#e5f2ee"' if state.final else 'fillcolor="#eef4f6"'
            lines.append(f'{node} [label={dumps(state.id)}, {attrs}];')
        for transition in state.transitions:
            conditions = [str(condition) for condition in transition.cond]
            guard = f"[{' and '.join(conditions)}]" if conditions else ""
            event = str(transition.event)
            if transition.internal:
                event += " (internal)"
            if event == "complete" and behavior.capability == "follow_object":
                event = f"track missing or unseen > {LOST_S:g} s (target_lost)"
            label = " ".join(filter(None, (event, guard))) or "otherwise"
            edges[node, "state_" + transition.target.id].append(label)

    for (source, target), labels in edges.items():
        label = "\n".join(labels)
        lines.append(f'{source} -> {target} [label={dumps(label)}];')
    return "\n".join([*lines, "}"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    profile = lamp_profile(object_model=DEFAULT_MODEL)
    parser.add_argument("name", choices=sorted(profile.behaviors))
    args = parser.parse_args()
    target = Path(__file__).resolve().parents[1] / "docs" / "behavior_diagrams" / f"{args.name}.svg"
    diagram = diagram_dot(args.name, profile)
    result = subprocess.run(["dot", "-Tsvg"], input=diagram.encode(), capture_output=True, check=True)
    target.write_bytes(result.stdout)


if __name__ == "__main__":
    main()
