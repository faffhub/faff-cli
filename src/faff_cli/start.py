import typer
from typing import Sequence, List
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


def nicer(strings: Sequence[str]) -> list[str | FuzzyItem]:
    return [
        FuzzyItem(name=prettify_path_label(s), value=s, decoration=s)
        for s in strings
    ]

def nicer_tracker(strings: Sequence[str], ws: Workspace) -> list[str | FuzzyItem]:
    trackers = ws.plans.get_trackers(ws.today())
    return [
        FuzzyItem(name=trackers.get(s, ''), value=s, decoration=s)
        for s in strings
    ]

def print_sentence(role=None, impact=None, subject=None, mode=None):
    """Print the intent sentence with filled/unfilled parts."""
    role_str = f"[bold cyan]{prettify_path_label(role)}[/bold cyan]" if role else "[dim]________[/dim]"
    mode_str = f"[bold cyan]{prettify_path_label(mode)}[/bold cyan]" if mode else "[dim]________[/dim]"
    impact_str = f"[bold cyan]{prettify_path_label(impact)}[/bold cyan]" if impact else "[dim]________[/dim]"
    subject_str = f"[bold cyan]{prettify_path_label(subject)}[/bold cyan]" if subject else "[dim]________[/dim]"

    from rich.console import Console
    console = Console()

    sentence = f"  [dim]\u2192[/dim] As a {role_str}, I am {mode_str} to achieve {impact_str}, focused on {subject_str}."
    console.print(f"\n{sentence}\n")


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


def get_weighted_field_choices(field_name, alias, all_intents, all_values, session_counts_by_id):
    """Build weighted FuzzyItem list for a field, with alias-correlated values first."""
    matching = [i for i in all_intents if i.alias == alias]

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
        decoration = f"({count})" if count > 0 else None
        choices.append(FuzzyItem(name=prettify_path_label(val), value=val, decoration=decoration))

    for val in others:
        choices.append(FuzzyItem(name=prettify_path_label(val), value=val, decoration=None))

    return choices


def match_or_create_intent(ws, alias, role, objective, action, subject, trackers):
    """Find an existing intent matching all fields, or create a new one."""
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

    # Create new intent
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

    # Get the intent back with generated ID
    intent_with_id = [i for i in new_plan.intents if i.alias == alias][-1]
    return intent_with_id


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

        # Determine start time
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

        # Compute session counts once upfront
        session_counts = defaultdict(int)
        for log in ws.logs.list_logs():
            for session in log.timeline:
                session_counts[session.intent.intent_id] += 1

        existing_intents = ws.plans.get_intents(date)

        from rich.console import Console
        console = Console()

        # Step 1: Alias selection
        console.print()
        console.print("[bold]I am doing/making/attending:[/bold]")
        console.print("[dim]Name this activity as you'd name a calendar entry[/dim]")
        console.print()

        alias_choices = get_alias_choices(existing_intents, session_counts)
        chosen_alias, _ = fuzzy_select(
            prompt="Activity:",
            choices=alias_choices,
            escapable=False,
            slugify_new=False,
        )

        if not chosen_alias:
            typer.echo("aborting")
            return

        alias = chosen_alias.value

        # Step 2: Role
        console.print("[bold]What role are you performing?[/bold]")
        console.print("[dim]e.g. Line Manager, Pre-Sales Engineer, Parent[/dim]")
        role_choices = get_weighted_field_choices(
            "role", alias, existing_intents,
            list(ws.plans.get_roles(date)), session_counts
        )
        role, _ = fuzzy_select("Role:", role_choices, escapable=True)
        role_val = role.value if role else None
        print_sentence(role=role_val)

        # Step 3: Impact (maps to objective in data model)
        console.print("[bold]What outcome are you aiming for?[/bold]")
        console.print("[dim]e.g. Career Development, New Revenue[/dim]")
        impact_choices = get_weighted_field_choices(
            "objective", alias, existing_intents,
            list(ws.plans.get_objectives(date)), session_counts
        )
        impact, _ = fuzzy_select("Impact:", impact_choices, escapable=True)
        impact_val = impact.value if impact else None
        print_sentence(role=role_val, impact=impact_val)

        # Step 4: Subject
        console.print("[bold]Who or what are you focused on?[/bold]")
        console.print("[dim]e.g. John Smith, ACME Corporation[/dim]")
        subject_choices = get_weighted_field_choices(
            "subject", alias, existing_intents,
            list(ws.plans.get_subjects(date)), session_counts
        )
        subject, _ = fuzzy_select("Subject:", subject_choices, escapable=True)
        subject_val = subject.value if subject else None
        print_sentence(role=role_val, impact=impact_val, subject=subject_val)

        # Step 5: Mode (maps to action in data model)
        console.print("[bold]What are you doing?[/bold]")
        console.print("[dim]e.g. Planning, Attending a Scheduled Meeting[/dim]")
        mode_choices = get_weighted_field_choices(
            "action", alias, existing_intents,
            list(ws.plans.get_actions(date)), session_counts
        )
        mode, _ = fuzzy_select("Mode:", mode_choices, escapable=True)
        mode_val = mode.value if mode else None
        print_sentence(role=role_val, impact=impact_val, subject=subject_val, mode=mode_val)

        # Step 6: Trackers
        trackers: List[str] = []
        all_trackers = list(ws.plans.get_trackers(date))

        if all_trackers:
            console.print("[bold]Add remote trackers?[/bold]")
            console.print("[dim]Select trackers or press Enter on empty line to finish.[/dim]")

            ingesting_trackers = True
            while ingesting_trackers:
                remaining = [x for x in all_trackers if x not in trackers]
                if not remaining:
                    break

                choices = [FuzzyItem(name="[Done]", value=None, decoration="")] + nicer_tracker(remaining, ws)

                tracker_id, _ = fuzzy_select(
                    prompt="Tracker:",
                    choices=choices,
                    escapable=True,
                    create_new=False
                )
                if tracker_id and tracker_id.value:
                    trackers.append(tracker_id.value)
                else:
                    ingesting_trackers = False

        # Step 7: Match or create intent
        intent = match_or_create_intent(
            ws, alias, role_val, impact_val, mode_val, subject_val, trackers
        )

        # Step 8: Note + start session
        note = input("? Note for this session (optional): ")

        ws.logs.start_intent(intent, start_time, note if note else None)
        typer.echo(f"Started '{intent.alias}' at {start_time.strftime('%H:%M')}")
    except Exception as e:
        typer.echo(f"Error starting session: {e}", err=True)
        raise typer.Exit(1)
