import typer
from collections import defaultdict

from titlecase import titlecase

from faff_cli.ui import FuzzyItem, fuzzy_select

from faff_core import Workspace
from faff_core.models import Intent

app = typer.Typer(help="Start a new task or activity.")


def prettify_path_label(path: str) -> str:
    namespace = path.split(":")[0]
    path = path[len(namespace) + 1:] if namespace else path
    parts = path.strip("/").split("/")
    if not parts:
        return ""

    *prefix, raw_name = parts
    name = raw_name.replace("-", " ")
    name = titlecase(name)
    context = "/".join(prefix)

    return f"{name} ({namespace}:{path})" if context else name


def nicer(strings) -> list[FuzzyItem]:
    return [
        FuzzyItem(name=prettify_path_label(s), value=s, decoration=s)
        for s in strings
    ]


def _filter_intents(all_intents, alias, context=None):
    """Filter intents by alias, then by context fields, falling back to alias-only if nothing matches."""
    alias_matching = [i for i in all_intents if i.alias == alias]
    if not context:
        return alias_matching
    matching = [
        i for i in alias_matching
        if all(getattr(i, k, None) == v for k, v in context.items() if v is not None)
    ]
    return matching if matching else alias_matching


def get_alias_choices(intents, session_counts_by_id):
    """Deduplicate intents by alias and sum session counts per alias."""
    alias_totals = defaultdict(int)
    for intent in intents:
        alias_totals[intent.alias] += session_counts_by_id.get(intent.intent_id, 0)

    sorted_aliases = sorted(alias_totals.items(), key=lambda x: x[1], reverse=True)

    choices = []
    for alias, count in sorted_aliases:
        decoration = f"({count})" if count > 0 else None
        choices.append(FuzzyItem(name=alias, value=alias, decoration=decoration))

    return choices


def get_weighted_field_choices(field_name, alias, all_intents, all_values, session_counts_by_id, context=None):
    """Build weighted FuzzyItem list for a field, conditioned on alias and any previously chosen fields."""
    matching = _filter_intents(all_intents, alias, context)

    field_freq = defaultdict(int)
    for intent in matching:
        val = getattr(intent, field_name, None)
        if val:
            field_freq[val] += session_counts_by_id.get(intent.intent_id, 0)

    correlated = sorted(field_freq.items(), key=lambda x: x[1], reverse=True)
    correlated_set = {v for v, _ in correlated}
    others = [v for v in all_values if v not in correlated_set]

    choices = []
    for val, count in correlated:
        name = prettify_path_label(val)
        if not name:
            continue
        decoration = f"{val} ({count})" if count > 0 else val
        choices.append(FuzzyItem(name=name, value=val, decoration=decoration))

    for val in others:
        name = prettify_path_label(val)
        if not name:
            continue
        choices.append(FuzzyItem(name=name, value=val, decoration=val))

    return choices


def get_weighted_tracker_choices(alias, all_intents, all_tracker_ids, tracker_names, session_counts_by_id, context=None, chosen_trackers=None):
    """Build weighted tracker choices conditioned on alias and previously chosen fields.

    Returns (choices, has_correlated) where has_correlated indicates whether any
    trackers were historically associated with this context.
    """
    matching = _filter_intents(all_intents, alias, context)

    tracker_freq = defaultdict(int)
    for intent in matching:
        for tracker in (intent.trackers or []):
            tracker_freq[tracker] += session_counts_by_id.get(intent.intent_id, 0)

    chosen_set = set(chosen_trackers or [])
    remaining = [t for t in all_tracker_ids if t not in chosen_set]

    correlated = sorted(
        [(t, tracker_freq[t]) for t in remaining if t in tracker_freq],
        key=lambda x: x[1], reverse=True
    )
    correlated_set = {t for t, _ in correlated}
    others = [t for t in remaining if t not in correlated_set]

    choices = []
    for tracker_id, count in correlated:
        name = tracker_names.get(tracker_id, tracker_id)
        decoration = f"{tracker_id} ({count})" if count > 0 else tracker_id
        choices.append(FuzzyItem(name=name, value=tracker_id, decoration=decoration))
    for tracker_id in others:
        name = tracker_names.get(tracker_id, tracker_id)
        choices.append(FuzzyItem(name=name, value=tracker_id, decoration=tracker_id))

    return choices, bool(correlated)


def match_or_create_intent(ws, alias, role, objective, action, subject, trackers):
    """Find an existing intent matching all fields, or create and persist a new one."""
    date = ws.today()
    existing_intents = ws.plans.get_intents(date)

    for intent in existing_intents:
        if (intent.alias == alias and
            intent.role == role and
            intent.objective == objective and
            intent.action == action and
            intent.subject == subject and
            sorted(intent.trackers or []) == sorted(trackers or [])):
            return intent

    local_plan = ws.plans.get_local_plan_or_create(date)
    new_intent = Intent(
        alias=alias,
        role=role,
        objective=objective,
        action=action,
        subject=subject,
        trackers=trackers
    )
    new_plan = local_plan.add_intent(new_intent)
    ws.plans.write_plan(new_plan)

    # Get the intent back with its generated ID
    return [i for i in new_plan.intents if i.alias == alias][-1]


def _prompt_for_intent(ws, existing_intents, session_counts):
    """Interactively prompt for all intent fields. Returns the matched/created Intent, or None if aborted."""
    from rich.console import Console
    console = Console()
    date = ws.today()

    # Step 1: Alias
    console.print()
    console.print("[bold]I am doing/making/attending:[/bold]")
    console.print("[dim]e.g. 1:1 with Yan, Monthly Strategy Meeting[/dim]")
    chosen_alias, _ = fuzzy_select(
        prompt="Title:",
        choices=get_alias_choices(existing_intents, session_counts),
        escapable=False,
        slugify_new=False,
    )
    if not chosen_alias:
        return None
    alias = chosen_alias.value

    # Step 2: Role
    console.print()
    console.print("[bold]I am performing the role of:[/bold]")
    console.print("[dim]e.g. Line Manager, Pre-Sales Engineer, Parent[/dim]")
    role, _ = fuzzy_select("Role:", get_weighted_field_choices(
        "role", alias, existing_intents,
        list(ws.plans.get_roles(date)), session_counts,
    ), escapable=True)
    role_val = role.value if role else None

    # Step 3: Impact (objective in data model)
    console.print()
    console.print("[bold]I hope the impact is:[/bold]")
    console.print("[dim]e.g. Career Development, New Revenue[/dim]")
    impact, _ = fuzzy_select("Impact:", get_weighted_field_choices(
        "objective", alias, existing_intents,
        list(ws.plans.get_objectives(date)), session_counts,
        context={"role": role_val},
    ), escapable=True)
    impact_val = impact.value if impact else None

    # Step 4: Subject
    console.print()
    console.print("[bold]I am mostly focused on:[/bold]")
    console.print("[dim]e.g. John Smith, ACME Corporation[/dim]")
    subject, _ = fuzzy_select("Subject:", get_weighted_field_choices(
        "subject", alias, existing_intents,
        list(ws.plans.get_subjects(date)), session_counts,
        context={"role": role_val, "objective": impact_val},
    ), escapable=True)
    subject_val = subject.value if subject else None

    # Step 5: Mode (action in data model)
    console.print()
    console.print("[bold]My primary mode is:[/bold]")
    console.print("[dim]e.g. Planning, Meeting, Testing[/dim]")
    mode, _ = fuzzy_select("Mode:", get_weighted_field_choices(
        "action", alias, existing_intents,
        list(ws.plans.get_actions(date)), session_counts,
        context={"role": role_val, "objective": impact_val, "subject": subject_val},
    ), escapable=True)
    mode_val = mode.value if mode else None

    # Step 6: Trackers
    trackers: list[str] = []
    tracker_names = ws.plans.get_trackers(date)
    all_tracker_ids = list(tracker_names.keys())

    if all_tracker_ids:
        console.print()
        console.print("[bold]Time spent in this session should be logged to:[/bold]")
        console.print("[dim]e.g. PROJ-123, Billable: ACME[/dim]")

        full_context = {"role": role_val, "objective": impact_val, "subject": subject_val, "action": mode_val}
        while True:
            if all(t in trackers for t in all_tracker_ids):
                break

            weighted, has_correlated = get_weighted_tracker_choices(
                alias, existing_intents, all_tracker_ids, tracker_names,
                session_counts, context=full_context, chosen_trackers=trackers,
            )
            done_label = "[No trackers]" if not trackers else "[Done]"
            done_item = FuzzyItem(name=done_label, value=None, decoration=None)
            choices = weighted + [done_item] if has_correlated else [done_item] + weighted

            picked, _ = fuzzy_select(prompt="Tracker:", choices=choices, escapable=True, create_new=False)
            if picked and picked.value:
                trackers.append(picked.value)
            else:
                break

    return match_or_create_intent(ws, alias, role_val, impact_val, mode_val, subject_val, trackers)


@app.callback(invoke_without_command=True)
def start(
    ctx: typer.Context,
    since: str = typer.Option(None, "--since", help="Start time (e.g., '14:30', 'now')"),
    continue_from_last: bool = typer.Option(False, "--continue", "-c", help="Start at the end of the previous session"),
):
    """Start a new task or activity."""
    try:
        ws: Workspace = ctx.obj
        date = ws.today()

        if continue_from_last:
            log = ws.logs.get_log(date)
            if not log.timeline:
                typer.echo("No previous session found to continue from", err=True)
                raise typer.Exit(1)
            last_session = log.timeline[-1]
            if last_session.end is None:
                typer.echo("Previous session is still active", err=True)
                raise typer.Exit(1)
            start_time = last_session.end
        elif since:
            start_time = ws.parse_natural_datetime(since)
        else:
            start_time = ws.now()

        session_counts = defaultdict(int)
        for log in ws.logs.list_logs():
            for session in log.timeline:
                session_counts[session.intent.intent_id] += 1

        existing_intents = ws.plans.get_intents(date)

        intent = _prompt_for_intent(ws, existing_intents, session_counts)
        if not intent:
            typer.echo("aborting")
            return

        note = input("? Note for this session (optional): ")

        ws.logs.start_intent(intent, start_time, note if note else None)
        typer.echo(f"Started '{intent.alias}' at {start_time.strftime('%H:%M')}")
    except Exception as e:
        typer.echo(f"Error starting session: {e}", err=True)
        raise typer.Exit(1)
