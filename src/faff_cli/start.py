import typer
from collections import defaultdict

from titlecase import titlecase

from faff_cli.ui import FuzzyItem, fuzzy_select

from faff_core import Workspace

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


def _filter_sessions(all_sessions, alias, context=None):
    """Filter sessions by alias, then by context fields, falling back to alias-only if nothing matches."""
    alias_matching = [s for s in all_sessions if getattr(s, 'alias', None) == alias]
    if not context:
        return alias_matching
    matching = [
        s for s in alias_matching
        if all(getattr(s, k, None) == v for k, v in context.items() if v is not None)
    ]
    return matching if matching else alias_matching


def get_alias_choices(all_sessions):
    """Build alias choices from historical sessions, sorted by frequency."""
    alias_counts = defaultdict(int)
    for session in all_sessions:
        alias = getattr(session, 'alias', None)
        if alias:
            alias_counts[alias] += 1

    sorted_aliases = sorted(alias_counts.items(), key=lambda x: x[1], reverse=True)

    choices = []
    for alias, count in sorted_aliases:
        decoration = f"({count})" if count > 0 else None
        choices.append(FuzzyItem(name=alias, value=alias, decoration=decoration))

    return choices


def get_weighted_field_choices(field_name, alias, all_sessions, all_values, context=None):
    """Build weighted FuzzyItem list for a field, conditioned on alias and any previously chosen fields."""
    matching = _filter_sessions(all_sessions, alias, context)

    field_freq = defaultdict(int)
    for session in matching:
        val = getattr(session, field_name, None)
        if val:
            field_freq[val] += 1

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


def get_weighted_tracker_choices(alias, all_sessions, all_tracker_ids, tracker_names, context=None, chosen_trackers=None):
    """Build weighted tracker choices conditioned on alias and previously chosen fields.

    Returns (choices, has_correlated) where has_correlated indicates whether any
    trackers were historically associated with this context.
    """
    matching = _filter_sessions(all_sessions, alias, context)

    tracker_freq = defaultdict(int)
    for session in matching:
        for tracker in (getattr(session, 'trackers', None) or []):
            tracker_freq[tracker] += 1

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


def _prompt_for_session_fields(ws, all_sessions):
    """Interactively prompt for all session fields. Returns (alias, role, objective, action, subject, trackers), or None if aborted."""
    from rich.console import Console
    console = Console()
    date = ws.today()

    # Step 1: Alias
    console.print()
    console.print("[bold]I am doing/making/attending:[/bold]")
    console.print("[dim]e.g. 1:1 with Yan, Monthly Strategy Meeting[/dim]")
    chosen_alias, _ = fuzzy_select(
        prompt="Title:",
        choices=get_alias_choices(all_sessions),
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
        "role", alias, all_sessions,
        list(ws.plans.get_roles(date)),
    ), escapable=True)
    role_val = role.value if role else None

    # Step 3: Impact (objective in data model)
    console.print()
    console.print("[bold]I hope the impact is:[/bold]")
    console.print("[dim]e.g. Career Development, New Revenue[/dim]")
    impact, _ = fuzzy_select("Impact:", get_weighted_field_choices(
        "objective", alias, all_sessions,
        list(ws.plans.get_objectives(date)),
        context={"role": role_val},
    ), escapable=True)
    impact_val = impact.value if impact else None

    # Step 4: Subject
    console.print()
    console.print("[bold]I am mostly focused on:[/bold]")
    console.print("[dim]e.g. John Smith, ACME Corporation[/dim]")
    subject, _ = fuzzy_select("Subject:", get_weighted_field_choices(
        "subject", alias, all_sessions,
        list(ws.plans.get_subjects(date)),
        context={"role": role_val, "objective": impact_val},
    ), escapable=True)
    subject_val = subject.value if subject else None

    # Step 5: Mode (action in data model)
    console.print()
    console.print("[bold]My primary mode is:[/bold]")
    console.print("[dim]e.g. Planning, Meeting, Testing[/dim]")
    mode, _ = fuzzy_select("Mode:", get_weighted_field_choices(
        "action", alias, all_sessions,
        list(ws.plans.get_actions(date)),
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
                alias, all_sessions, all_tracker_ids, tracker_names,
                context=full_context, chosen_trackers=trackers,
            )
            done_label = "[No trackers]" if not trackers else "[Done]"
            done_item = FuzzyItem(name=done_label, value=None, decoration=None)
            choices = weighted + [done_item] if has_correlated else [done_item] + weighted

            picked, _ = fuzzy_select(prompt="Tracker:", choices=choices, escapable=True, create_new=False)
            if picked and picked.value:
                trackers.append(picked.value)
            else:
                break

    return alias, role_val, impact_val, mode_val, subject_val, trackers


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

        # Gather all historical sessions for weighted choices
        all_sessions = []
        for log in ws.logs.list_logs():
            all_sessions.extend(log.timeline)

        result = _prompt_for_session_fields(ws, all_sessions)
        if not result:
            typer.echo("aborting")
            return

        alias, role, objective, action, subject, trackers = result

        note = input("? Note for this session (optional): ")

        ws.logs.start_session(
            alias=alias,
            role=role,
            objective=objective,
            action=action,
            subject=subject,
            trackers=trackers,
            start_time=start_time,
            note=note if note else None,
        )
        typer.echo(f"Started '{alias}' at {start_time.strftime('%H:%M')}")
    except Exception as e:
        typer.echo(f"Error starting session: {e}", err=True)
        raise typer.Exit(1)
