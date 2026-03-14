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


def _filter_sessions(all_sessions, title, context=None):
    """Filter sessions by title, then by context fields, falling back to title-only if nothing matches."""
    title_matching = [s for s in all_sessions if getattr(s, 'title', None) == title]
    if not context:
        return title_matching
    matching = [
        s for s in title_matching
        if all(getattr(s, k, None) == v for k, v in context.items() if v is not None)
    ]
    return matching if matching else title_matching


def get_title_choices(all_sessions):
    """Build title choices from historical sessions, sorted by frequency."""
    title_counts = defaultdict(int)
    for session in all_sessions:
        title = getattr(session, 'title', None)
        if title:
            title_counts[title] += 1

    sorted_titles = sorted(title_counts.items(), key=lambda x: x[1], reverse=True)

    choices = []
    for title, count in sorted_titles:
        decoration = f"({count})" if count > 0 else None
        choices.append(FuzzyItem(name=title, value=title, decoration=decoration))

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

    all_historical = {getattr(s, field_name, None) for s in all_sessions}
    all_historical.discard(None)
    all_known = dict.fromkeys(list(all_values) + sorted(all_historical))  # plan-defined first, preserve order, dedupe
    others = [v for v in all_known if v not in correlated_set]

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

    # Step 1: Title
    console.print()
    console.print("[bold]I am doing/making/attending:[/bold]")
    console.print("[dim]e.g. 1:1 with Yan, Monthly Strategy Meeting[/dim]")
    chosen_title, _ = fuzzy_select(
        prompt="Title:",
        choices=get_title_choices(all_sessions),
        escapable=False,
        slugify_new=False,
    )
    if not chosen_title:
        return None
    title = chosen_title.value

    # Step 2: Role
    console.print()
    console.print("[bold]I am performing the role of:[/bold]")
    console.print("[dim]e.g. Line Manager, Pre-Sales Engineer, Parent[/dim]")
    role, _ = fuzzy_select("Role:", get_weighted_field_choices(
        "role", title, all_sessions,
        list(ws.plans.get_roles(date)),
    ), escapable=True)
    role_val = role.value if role else None

    # Step 3: Impact
    console.print()
    console.print("[bold]I hope the impact is:[/bold]")
    console.print("[dim]e.g. Career Development, New Revenue[/dim]")
    impact, _ = fuzzy_select("Impact:", get_weighted_field_choices(
        "impact", title, all_sessions,
        list(ws.plans.get_impacts(date)),
        context={"role": role_val},
    ), escapable=True)
    impact_val = impact.value if impact else None

    # Step 4: Subject
    console.print()
    console.print("[bold]I am mostly focused on:[/bold]")
    console.print("[dim]e.g. John Smith, ACME Corporation[/dim]")
    subject, _ = fuzzy_select("Subject:", get_weighted_field_choices(
        "subject", title, all_sessions,
        list(ws.plans.get_subjects(date)),
        context={"role": role_val, "impact": impact_val},
    ), escapable=True)
    subject_val = subject.value if subject else None

    # Step 5: Mode
    console.print()
    console.print("[bold]My primary mode is:[/bold]")
    console.print("[dim]e.g. Planning, Meeting, Testing[/dim]")
    mode, _ = fuzzy_select("Mode:", get_weighted_field_choices(
        "mode", title, all_sessions,
        list(ws.plans.get_modes(date)),
        context={"role": role_val, "impact": impact_val, "subject": subject_val},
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

        full_context = {"role": role_val, "impact": impact_val, "subject": subject_val, "mode": mode_val}
        while True:
            if all(t in trackers for t in all_tracker_ids):
                break

            weighted, has_correlated = get_weighted_tracker_choices(
                title, all_sessions, all_tracker_ids, tracker_names,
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

    return title, role_val, impact_val, mode_val, subject_val, trackers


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

        title, role, impact, mode, subject, trackers = result

        note = input("? Note for this session (optional): ")

        ws.logs.start_session(
            title=title,
            role=role,
            impact=impact,
            mode=mode,
            subject=subject,
            trackers=trackers,
            start_time=start_time,
            note=note if note else None,
        )
        typer.echo(f"Started '{title}' at {start_time.strftime('%H:%M')}")
    except Exception as e:
        typer.echo(f"Error starting session: {e}", err=True)
        raise typer.Exit(1)
